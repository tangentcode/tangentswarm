"""tangentswarm #779: the merge-queue tmux window, its follower and the runner status."""
import json
import os
import subprocess
import threading
import time

import pytest

from tangentswarm import advance, localtests, mergequeue as mq, panewatch, parking, promoted, slots, stagingplace
from tangentswarm import tmux_status

HEAD = 'a' * 40
HEAD2 = 'b' * 40


@pytest.fixture
def window(monkeypatch):
    """The window name as configured (conftest sets '' so no daemon test makes a real window)."""
    monkeypatch.setattr(mq, 'WINDOW', 'merge-queue')
    return mq.WINDOW


def place(current=None, waiting=None, left=None):
    d = {'current': current, 'waiting': waiting or {}}
    if left:
        d['left'] = left
    stagingplace.save(d)
    return d


def run_record(head=HEAD, pr=7, log=None, **kw):
    st = dict(repo=advance.REPO, pr=pr, head=head, status='running', started=1000, groups=[],
              current_group='vitest', log=str(log or ''), **kw)
    localtests.repo_dir(advance.REPO).mkdir(parents=True, exist_ok=True)
    localtests.write_state(advance.REPO, head, st)
    return st


# -- the status ---------------------------------------------------------------------------------

def test_empty_place_and_queue_is_the_ok_state():
    st = mq.derive({'current': None, 'waiting': {}, 'left': {'pr': 5, 'to': 'Ready', 'at': 900}})
    assert (st['state'], st['icon'], st['text'], st['since']) == ('empty', 'ok', 'empty', 900)
    assert '#5' in st['note']


def test_a_pr_in_the_place_shows_its_number_and_step():
    for step in ('tests', 'deploy', 'served', 'gate'):
        cur = {'pr': 1163, 'head': HEAD, 'step': step, 'changed': 500, 'note': f'place: #1163 {step} note'}
        st = mq.derive({'current': cur, 'waiting': {}})
        assert (st['state'], st['icon'], st['text'], st['since']) == ('running', 'working', f'#1163 {step}', 500)
        assert st['note'].startswith(f'place: #1163 {step} note')


def test_the_age_is_the_later_of_the_step_change_and_the_run_progress():
    cur = {'pr': 7, 'head': HEAD, 'step': 'tests', 'changed': 500}
    run = {'head': HEAD, 'status': 'running', 'current_group': 'pytest'}
    assert mq.derive({'current': cur}, run, run_at=800)['since'] == 800
    assert mq.derive({'current': cur}, run, run_at=300)['since'] == 500
    assert 'group pytest' in mq.derive({'current': cur}, run, 800)['note']


def test_a_run_of_an_old_head_is_not_the_run_of_the_place():
    """Class 5: a run record of another head (an older push) gives no progress time."""
    cur = {'pr': 7, 'head': HEAD, 'step': 'tests', 'changed': 500}
    st = mq.derive({'current': cur}, {'head': HEAD2, 'status': 'fail'}, run_at=900)
    assert (st['since'], st['icon']) == (500, 'working')


def test_a_failed_local_run_shows_the_error_icon():
    cur = {'pr': 7, 'head': HEAD, 'step': 'tests', 'changed': 500}
    assert mq.derive({'current': cur}, {'head': HEAD, 'status': 'fail'}, 600)['icon'] == 'error'


def test_waiting_prs_with_an_empty_place_are_waiting_not_empty():
    d = {'current': None, 'waiting': {'12': {'head': HEAD, 'since': 700}, '9': {'head': HEAD2, 'since': 650}},
         'left': {'pr': 3, 'at': 600}}
    st = mq.derive(d)
    assert (st['state'], st['icon'], st['text'], st['since']) == ('waiting', 'idle', '2 waiting', 700)
    assert st['waiting'] == [9, 12] and '#9, #12' in st['note']


def test_waiting_age_counts_from_the_last_pr_that_left_when_it_is_later():
    d = {'current': None, 'waiting': {'12': {'since': 700}}, 'left': {'pr': 3, 'at': 950}}
    assert mq.derive(d)['since'] == 950


def test_a_legacy_or_broken_place_record_is_read_as_empty():
    """Item 3 (legacy state): an older record with no 'left', or junk, never raises."""
    assert mq.derive({})['state'] == 'empty'
    assert mq.derive(None)['state'] == 'empty'
    assert mq.derive({'current': 'x', 'waiting': []})['state'] == 'empty'
    assert mq.derive({'current': None, 'waiting': {'x': 1}})['state'] == 'empty'


def test_status_reads_the_place_and_the_run_of_its_head(tmp_path):
    log = tmp_path / 'run.log'
    log.write_text('line\n')
    os.utime(log, (5000, 5000))
    place(current={'pr': 7, 'head': HEAD, 'step': 'tests', 'changed': 1200})
    run_record(log=log)
    st = mq.status()
    assert (st['state'], st['text'], st['since']) == ('running', '#7 tests', 5000)


def test_status_never_raises(monkeypatch):
    monkeypatch.setattr(stagingplace, 'load', lambda: 1 / 0)
    assert mq.status()['state'] == 'unknown'


# -- the window ---------------------------------------------------------------------------------

class FakeTmux:
    """A tmux with one session; windows are (name, pane, dead). gap: a pause inside list-panes,
    so two callers interleave between the look and the make."""

    def __init__(self, windows=(), session=True, fail_new=False, gap=0.0):
        self.windows = list(windows)
        self.session = session
        self.fail_new = fail_new
        self.gap = gap
        self.calls = []
        self.n = 10

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        sub = argv[1]
        if sub == 'list-panes':
            if not self.session:
                return subprocess.CompletedProcess(argv, 1, '', "can't find session")
            rows = list(self.windows)
            time.sleep(self.gap)
            out = ''.join(f"{n}\t{p}\t{'1' if d else '0'}\n" for n, p, d in rows)
            return subprocess.CompletedProcess(argv, 0, out, '')
        if sub == 'new-window':
            if self.fail_new:
                return subprocess.CompletedProcess(argv, 1, '', 'no space for new pane')
            self.n += 1
            self.windows.append((argv[argv.index('-n') + 1], f'%{self.n}', False))
            return subprocess.CompletedProcess(argv, 0, f'@{self.n}\n', '')
        return subprocess.CompletedProcess(argv, 0, '', '')

    def made(self):
        return [c for c in self.calls if c[1] == 'new-window']


def test_the_window_is_made_when_missing(window, tmp_path):
    t = FakeTmux(windows=[('imp-12', '%1', False)])
    assert mq.ensure_window('agents', run=t) == 'made'
    (argv,) = t.made()
    assert argv[argv.index('-t') + 1] == 'agents:' and argv[argv.index('-n') + 1] == window
    assert argv[argv.index('-c') + 1] == str(localtests.STATE_ROOT)  # never a worktree
    assert argv[-4:] == mq.follow_cmd()
    assert any(a.startswith('PYTHONPATH=') for a in argv)
    assert ['tmux', 'set-option', '-w', '-t', '@11', 'automatic-rename', 'off'] in t.calls
    assert mq.find_window('agents', run=t) == (True, '%11', False)


def test_a_window_that_is_there_is_left_alone(window):
    t = FakeTmux(windows=[(window, '%4', False)])
    assert mq.ensure_window('agents', run=t) == 'ok'
    assert not t.made()


def test_no_session_makes_no_window(window):
    t = FakeTmux(session=False)
    assert mq.ensure_window('agents', run=t) == 'no session'
    assert not t.made()


def test_no_window_name_makes_no_window(monkeypatch):
    monkeypatch.setattr(mq, 'WINDOW', '')
    t = FakeTmux()
    assert mq.ensure_window('agents', run=t) == 'off' and t.calls == []


def test_a_dead_pane_is_started_again_in_place(window):
    t = FakeTmux(windows=[(window, '%4', True)])
    assert mq.ensure_window('agents', run=t) == 'restarted'
    assert not t.made()
    (re,) = [c for c in t.calls if c[1] == 'respawn-pane']
    assert re[re.index('-t') + 1] == '%4' and re[-4:] == mq.follow_cmd()


def test_a_failed_make_is_not_ok_and_the_next_pass_tries_again(window):
    """Item 1 / class 3: a failed new-window is reported, and the next call makes it."""
    t = FakeTmux(fail_new=True)
    got = mq.ensure_window('agents', run=t)
    assert got.startswith('new-window failed') and 'no space' in got
    t.fail_new = False
    assert mq.ensure_window('agents', run=t) == 'made'
    assert len(t.windows) == 1


def test_two_callers_at_once_make_one_window(window):
    """Item 4 / classes 2 and 4: the look and the make hold one lock."""
    t = FakeTmux(gap=0.2)
    got = []
    threads = [threading.Thread(target=lambda: got.append(mq.ensure_window('agents', run=t))) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(got) == ['made', 'ok'] and len(t.made()) == 1


def test_ensure_window_never_raises(window):
    def boom(argv, **kw):
        raise RuntimeError('tmux broke')
    assert mq.ensure_window('agents', run=boom) == 'RuntimeError: tmux broke'

    def gone(argv, **kw):
        raise OSError('no tmux')
    assert mq.ensure_window('agents', run=gone) == 'no session'


def test_the_daemon_says_a_change_of_the_window_once(monkeypatch):
    said = []
    monkeypatch.setattr(promoted, 'say', said.append)
    monkeypatch.setitem(promoted._QUEUE_WINDOW, 'last', None)
    outs = iter(['no session', 'no session', 'made', 'ok', 'ok'])
    for _ in range(5):
        promoted.keep_queue_window(ensure=lambda: next(outs))
    assert said == ['merge-queue window: no session', 'merge-queue window: made']
    assert promoted.keep_queue_window(ensure=lambda: 1 / 0).startswith('ZeroDivisionError')


def test_the_window_with_a_real_tmux(window, tmux_server, tmp_path):
    """A real tmux: the window is made once, keeps its name while its program runs, and comes
    back when it is closed. The program is a sleep here, so the test reads no live state."""
    subprocess.run(['tmux', 'new-session', '-d', '-s', 'agents', '-n', 'imp-1', 'sleep 300'], check=True)
    cmd = ['sleep', '300']
    assert mq.ensure_window('agents', cmd=cmd) == 'made'
    assert mq.ensure_window('agents', cmd=cmd) == 'ok'
    names = subprocess.run(['tmux', 'list-windows', '-t', 'agents', '-F', '#{window_name}'],
                           capture_output=True, text=True).stdout.split()
    assert names == ['imp-1', window]
    found, pane, dead = mq.find_window('agents')
    assert found and pane.startswith('%') and not dead
    subprocess.run(['tmux', 'kill-window', '-t', f'agents:{window}'], check=True)
    assert mq.find_window('agents')[0] is False
    assert mq.ensure_window('agents', cmd=cmd) == 'made'


# -- not a worker -------------------------------------------------------------------------------

def test_the_window_is_not_a_worker_window(window):
    """No ticket, no worker worktree, no Claude: no slot count, park, pane watch or cleanup."""
    assert tmux_status.TICKET_RE.match(window) is None and tmux_status.ticket(window) == ''
    root = str(localtests.STATE_ROOT)
    assert not slots.is_platform_worktree(root) and parking._repo_of(root) == ''
    assert not panewatch.is_worker({'window': window, 'path': root, 'wt': {'top': root}})
    assert tmux_status.classify('python3', 'place: #7 tests\n') not in tmux_status.CLAUDE_CLASSES


def test_the_claude_counts_are_the_same_with_and_without_the_window(window, tmp_path):
    sessions = tmp_path / 'sessions'
    sessions.mkdir()
    wt = slots.WORKTREE_PARENT / 'platform.x'
    (sessions / '101.json').write_text(json.dumps({'pid': 101, 'cwd': str(wt), 'status': 'busy'}))
    alive = lambda pid: True  # noqa: E731
    before = slots.claude_counts(sessions, alive)
    assert mq.ensure_window('agents', run=FakeTmux()) == 'made'
    assert slots.claude_counts(sessions, alive) == before == (1, 1)


# -- the follower -------------------------------------------------------------------------------

def test_the_follower_prints_place_lines_and_follows_the_run_log(tmp_path):
    log1, log2 = tmp_path / 'r1.log', tmp_path / 'r2.log'
    advance.CASCADE_LOG.write_text(''.join(f'x place: old {i}\n' for i in range(30)) + 'fill: not a place line\n')
    log1.write_text('setup\n')
    place(current={'pr': 7, 'head': HEAD, 'step': 'tests', 'changed': 1})
    run_record(log=log1)
    out = []
    f = mq.Follower(out=out.append, now=lambda: 0)
    f.step()
    assert [ln for ln in out if 'old' in ln] == [f'x place: old {i}' for i in range(10, 30)]
    assert not any('fill:' in ln for ln in out)
    assert any(str(log1) in ln for ln in out) and 'setup' in out and any('merge queue: #7 tests' in ln for ln in out)
    out.clear()
    with open(log1, 'a') as fh:
        fh.write('vitest 1/3\n')
    with open(advance.CASCADE_LOG, 'a') as fh:
        fh.write('y place: #7 tests still running\n')
    f.step()
    assert out == ['y place: #7 tests still running', 'vitest 1/3']
    # a new head: the follower switches to its run log
    out.clear()
    log2.write_text('new head starts\n')
    place(current={'pr': 8, 'head': HEAD2, 'step': 'tests', 'changed': 2})
    run_record(head=HEAD2, pr=8, log=log2)
    f.step()
    assert any(str(log2) in ln for ln in out) and 'new head starts' in out
    assert any('merge queue: #8 tests' in ln for ln in out)


def test_the_follower_says_idle_once_and_survives_a_rotated_log(tmp_path):
    advance.CASCADE_LOG.write_text('a place: one\n')
    place()
    out = []
    f = mq.Follower(out=out.append, now=lambda: 0)
    f.step()
    f.step()
    idle = [ln for ln in out if 'idle' in ln]
    assert len(idle) == 1 and idle[0].endswith('merge queue: empty - idle, waiting for the next PR')
    new = advance.CASCADE_LOG.with_name('cascade.new')
    new.write_text('b place: two\n')  # rotated: a new file of the same size
    os.replace(new, advance.CASCADE_LOG)
    out.clear()
    f.step()
    assert out == ['b place: two']
    advance.CASCADE_LOG.write_text('c\n')  # cut in place: shorter than before
    f.step()
    with open(advance.CASCADE_LOG, 'a') as fh:
        fh.write('d place: three\n')
    out.clear()
    f.step()
    assert out == ['d place: three']


def test_the_follow_loop_keeps_going_after_an_error(monkeypatch):
    out = []
    steps = iter([RuntimeError('bad read'), None])

    def step(self):
        e = next(steps)
        if e:
            raise e
        raise SystemExit  # end the test loop
    monkeypatch.setattr(mq.Follower, 'step', step)
    with pytest.raises(SystemExit):
        mq.follow(out=out.append, poll=1, sleep=lambda s: None)
    assert 'follower error: RuntimeError: bad read' in out
