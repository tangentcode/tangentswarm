"""tangentswarm #1013: the tmux server or its agents session is gone. swarm-promoted makes it again
and keeps a wake for each worker that ended with it. Fake tmux, no network, no real pane.

STATE_MATRIX (rule #243). The changed board-flow code (Promoter.each_second, Promoter.keep_tmux)
reads no column, no label, no Project number and no feature flag except SWARM_TMUX_RECOVER. So the
column cells, the head of Ready and the other flags all take the same path. The axes it can reach:
  - tmux: up; no server; a server without the session; a new server that a person made; no answer;
  - the worker: live at the end; parked before it; running again; its worktree gone; no PR;
  - the board of the worker: platform (Project 4: the revive queue), Project 6 (a held wake);
  - the boot unit (#1023, tmuxrecover.start): before the first check, at the same time, failed;
  - SWARM_TMUX_RECOVER on and off; the GitHub pause on (test_ghpause_matrix: OTHER_LOOPS)."""
import fcntl
import types
from pathlib import Path

import pytest

from tangentswarm import parking, promoted as P, slots, tmux, tmuxrecover as R

pytestmark = pytest.mark.usefixtures('swarm_made_trees')

SID = '7bd79ab1-f436-4339-aabc-e54143da8653'
SID2 = 'd6f26f77-3cef-449b-82fe-df09485e7de4'
TS = 'tangentcode/tangentswarm'
T0 = 2_000_000_000
NO_SERVER = 'no server running on /tmp/tmux-1/default'


class Tmux:
    """The tmux server: sessions (None: no server), its pid, start time and session time."""

    def __init__(self):
        self.sessions, self.pid, self.start, self.made = ['0', 'agents'], 100, T0 - 1000, T0 - 1000
        self.calls, self.error, self.broken, self.now = [], '', False, T0

    def die(self):
        self.sessions = None

    def restart(self, now):
        self.sessions, self.pid, self.start, self.made = ['agents'], self.pid + 1, int(now), int(now)

    def __call__(self, argv):
        self.calls.append(argv)
        res = lambda rc, out='', err='': types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)  # noqa: E731
        if self.error:
            return res(1, err=self.error)
        if 'list-sessions' in argv:
            return res(1, err=NO_SERVER) if self.sessions is None else res(0, '\n'.join(self.sessions) + '\n')
        if 'display-message' in argv:
            return res(0, f'{self.pid} {self.start} {self.made}\n')
        assert 'new-session' in argv
        if self.broken:
            return res(1, err='Failed to connect to bus')
        if self.sessions is None:
            self.restart(self.now)
        else:
            self.sessions, self.made = [*self.sessions, 'agents'], int(self.now)
        return res(0)

    def made_with(self):
        return [a for a in self.calls if 'new-session' in a]


class Ops:
    """The panes of the agents session: {pane: dict(window, cwd, session)}, each with a Claude."""

    def __init__(self):
        self.panes, self.second = {}, {}

    def tmux(self, *args):
        return ''.join(f"agents\t{p['window']}\t{k}\t0\t1\t0\n" for k, p in self.panes.items())

    def show(self, pane, fmt):
        assert fmt == '#{pane_current_path}'
        return self.panes[pane]['cwd']

    def agent(self, pane):
        return 'claude', int(pane[1:])

    def session_of(self, pid, cwd):
        return self.panes[f'%{pid}']['session']

    def procs(self):
        return {}

    def second_claude(self, cwd):
        return self.second.get(cwd)


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.tmux, self.ops, self.said = tmp_path, Tmux(), Ops(), []
        self.repos = {}
        monkeypatch.setattr(parking, '_repo_of', lambda cwd: self.repos.get(str(cwd), ''))
        from tangentswarm import board, sanity
        monkeypatch.setattr(sanity, 'worktree_root', lambda cwd: cwd)
        monkeypatch.setattr(sanity, 'git_info', lambda cwd: (self.repos.get(cwd), str(cwd).split('.')[-1]))
        monkeypatch.setattr(board, 'window_code', lambda repo: 'mn' if repo == slots.REPO else 'swarm')

    def worker(self, branch='fix-x', repo=TS, pr=73, sid=SID, pane='%7', window=None):
        """A worker Claude that runs in pane; its worktree and its transcript exist."""
        wt = self.tmp / 'ver' / f'{repo.split("/")[1]}.{branch}'
        wt.mkdir(parents=True)
        t = parking.transcript(str(wt), sid)
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text('{}\n')
        self.repos[str(wt)] = repo
        code = 'mn' if repo == slots.REPO else 'swarm'
        self.ops.panes[pane] = dict(window=window or f'{code}-{pr}-{branch}', cwd=str(wt), session=sid)
        return str(wt)

    def check(self, now=T0):
        self.tmux.now = now
        return R.check(run=self.tmux, ops=self.ops, out=self.said.append, now=now)

    def outage(self):
        """One good check, then tmux and every worker end."""
        assert self.check(T0) == 'recovered'  # the first check has no record yet
        assert self.check(T0) == 'ok'
        self.tmux.die()
        self.ops.panes = {}


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# -- tmux: up, gone, without the session, made by a person, no answer ------------------------------

TMUX = [
    # (name, what happened, a session is made, in a new server, the workers are woken)
    ('up', lambda t: None, False, False, False),
    ('no server', lambda t: t.die(), True, True, True),
    ('no agents session', lambda t: t.sessions.remove('agents'), True, False, True),
    ('a person made a new server', lambda t: t.restart(T0 + 5), False, False, True),
]


@pytest.mark.parametrize('name,event,made,server,woken', TMUX, ids=[r[0] for r in TMUX])
def test_the_session_is_made_again_and_its_workers_are_woken(w, name, event, made, server, woken):
    wt = w.worker()
    w.check(T0)
    event(w.tmux)
    if name != 'up':
        w.ops.panes = {}
    assert w.check(T0 + 10) == ('recovered' if woken else 'ok')
    assert 'agents' in w.tmux.sessions and len(w.tmux.made_with()) == int(made)
    assert [('systemd-run' in a[:3]) for a in w.tmux.made_with()] == [server] * int(made)
    held = parking.pending()
    assert list(held) == ([f'{TS}#73'] if woken else [])
    if woken:
        assert held[f'{TS}#73']['branch'] == 'fix-x' and held[f'{TS}#73']['texts'][0]['text'] == R.TEXT
        rec = parking.find(cwd=wt)
        assert rec['session'] == SID and rec['pane'].startswith(R.GONE) and rec['pr'] == '73'
    assert w.check(T0 + 25) == 'ok' and len(parking.read_rows()) == int(woken)  # once


def test_the_new_server_runs_in_its_own_scope_with_no_setting_of_the_daemon(w, monkeypatch):
    monkeypatch.setenv('SWARM_WAKE_KEY', 'secret')
    w.tmux.die()
    w.check()
    (argv,) = w.tmux.made_with()
    i, j = argv.index('--'), argv.index('tmux')
    assert '--scope' in argv[:i] and any(a.startswith('--unit=swarm-tmux-server-') for a in argv[:i])
    assert argv[i + 1:i + 3] == ['/usr/bin/env', '-i'] and 'SWARM_WAKE_KEY=secret' not in argv
    assert any(a.startswith('XDG_RUNTIME_DIR=') for a in argv[i:j])
    assert f'--slice={tmux.SLICE}' in argv[j:]  # its first pane starts the slice again


def test_an_unclear_answer_makes_no_session(w):
    w.tmux.error = 'lost server'
    with pytest.raises(RuntimeError, match='lost server'):
        w.check()
    assert not w.tmux.made_with() and not R.STATE.exists()


def test_a_session_that_cannot_be_made_loses_no_worker(w):
    """Class 3: the user bus is not up yet. Nothing is recorded, and a later check does it all."""
    w.worker()
    w.outage()
    w.tmux.broken = True
    with pytest.raises(RuntimeError, match='Failed to connect to bus'):
        w.check(T0 + 10)
    assert not parking.pending()
    w.tmux.broken = False
    assert w.check(T0 + 500) == 'recovered' and list(parking.pending()) == [f'{TS}#73']


def test_a_second_check_at_the_same_time_does_nothing(w):
    """Class 2: two daemons."""
    w.tmux.die()
    R.STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(R.STATE.with_name(R.STATE.name + '.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert w.check() == 'busy'
    assert not w.tmux.calls


# -- the worker ------------------------------------------------------------------------------------

def test_a_platform_worker_goes_to_the_revive_queue_and_a_waiting_revive_is_kept(w):
    w.worker(branch='b9', repo=slots.REPO, pr=9)
    w.worker(branch='b10', repo=slots.REPO, pr=10, sid=SID2, pane='%8')
    w.outage()
    slots.queue_revive(10, 'Codex: fix the lock', 'held', branch='b10')
    w.check(T0 + 10)
    q = slots.load()['queued']
    assert q['9']['text'] == R.TEXT and q['9']['branch'] == 'b9'
    assert q['10']['text'] == 'Codex: fix the lock' and not parking.pending()


@pytest.mark.parametrize('repo', [slots.REPO, TS])
def test_feedback_that_comes_during_the_recovery_is_kept(w, monkeypatch, repo):
    """Class 2 (Codex P1 on PR #1016): a relay is queued just before the write of the recovery, after
    all its looks. Project 6 keeps PENDING_TEXTS relays: the recovery text pushes none out."""
    w.worker(repo=repo)
    w.outage()
    relays = [f'relay {i}' for i in range(parking.PENDING_TEXTS)]
    mod, name = (slots, 'queue_revive') if repo == slots.REPO else (parking, 'hold_wake')
    real = getattr(mod, name)

    def late(*a, **k):  # the recovery writes: each relay is there first
        for t in relays[:1] if repo == slots.REPO else relays:
            if repo == slots.REPO:
                real(73, t, 'held', branch='fix-x', relay='/r.md')
            else:
                real(repo, 73, 'fix-x', text=t)
        return real(*a, **k)
    monkeypatch.setattr(mod, name, late)
    assert w.check(T0 + 10) == 'recovered'
    if repo == slots.REPO:
        q = slots.load()['queued']['73']
        assert q['text'] == relays[0] and q['relay'] == '/r.md'
    else:
        assert [t['text'] for t in parking.pending()[f'{TS}#73']['texts']] == relays


@pytest.mark.parametrize('event', ['live', 'drop'])
def test_a_worker_resumed_or_removed_during_the_recovery_gets_no_park_row(w, event):
    """Class 1: another process writes its row after the looks of wake_later."""
    wt = w.worker()
    w.outage()

    def second(cwd):  # the last look before the write
        parking.append(event, session=SID, cwd=wt, branch='fix-x', repo=TS)
    w.ops.second_claude = second
    assert w.check(T0 + 10) == 'recovered'
    assert parking.find(cwd=wt) is None and not parking.pending()


def test_the_same_pr_number_in_two_repos_gives_two_wakes(w):
    """Class 4."""
    w.worker()
    w.worker(repo='tangentcode/methodology', sid=SID2, pane='%8')
    w.outage()
    w.check(T0 + 10)
    assert sorted(parking.pending()) == ['tangentcode/methodology#73', f'{TS}#73']


def test_a_worker_that_was_parked_stays_parked(w):
    """It was seen at a check, then parked, and then the server ended."""
    wt = w.worker()
    w.outage()
    parking.append('park', session=SID, pane='%7', window='swarm-73-fix-x', cwd=wt, branch='fix-x', repo=TS,
                   pr='73', note='idle 10s at its prompt (fast pass)', at='2033-05-18 03:33:20 UTC')
    w.check(T0 + 10)
    assert not parking.pending() and parking.find(cwd=wt)['note'].startswith('idle 10s')


@pytest.mark.parametrize('what', ['it runs again', 'its transcript is gone', 'its window names no PR'])
def test_a_worker_that_cannot_or_need_not_be_woken(w, what):
    wt = w.worker(window='fix-x' if what == 'its window names no PR' else None)
    w.outage()
    if what == 'it runs again':
        w.ops.second[wt] = 'another Claude is live in the worktree'
    if what == 'its transcript is gone':
        parking.transcript(wt, SID).unlink()
    assert w.check(T0 + 10) == 'recovered'
    assert not parking.pending() and bool(parking.find(cwd=wt)) == (what == 'its window names no PR')


def test_a_check_between_the_end_of_the_claudes_and_of_the_server_loses_no_worker(w):
    """Class 5: the Claudes end first. A check then sees a server with no worker."""
    w.worker()
    w.check(T0)
    w.ops.panes = {}
    w.check(T0 + R.KEEP / 2)
    w.tmux.die()
    w.check(T0 + R.KEEP)
    assert list(parking.pending()) == [f'{TS}#73']


def test_a_worker_that_ended_long_before_is_not_woken(w):
    w.worker()
    w.check(T0)
    w.ops.panes = {}
    w.check(T0 + R.KEEP + 1)
    w.tmux.die()
    w.check(T0 + R.KEEP + 10)
    assert not parking.pending()


def test_a_wake_that_cannot_be_kept_is_tried_again_and_then_given_up(w, monkeypatch):
    """Classes 3 and 6: the park row is there, the wake is not. The next check keeps the wake."""
    w.worker()
    w.outage()
    real = parking.hold_wake

    def full(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(parking, 'hold_wake', full)
    assert w.check(T0 + 10) == 'retry'
    monkeypatch.setattr(parking, 'hold_wake', real)
    assert w.check(T0 + 25) == 'recovered' and list(parking.pending()) == [f'{TS}#73']
    assert len(parking.read_rows()) == 1
    parking.PENDING.unlink()
    w.tmux.die()
    R.save(dict(R.load(), workers={k: dict(session=SID, window='x', branch='fix-x', repo=TS, pr=73, seen=T0)
                                   for k in w.repos}))
    monkeypatch.setattr(parking, 'hold_wake', full)
    assert [w.check(T0 + 40 + i) for i in range(R.TRIES)] == ['retry'] * (R.TRIES - 1) + ['recovered']


# -- the pane ids of an older server ------------------------------------------------------------------

def test_an_old_pane_id_never_names_the_pane_of_another_worker(w):
    """The new server counts from %0 again: %7 was worker A, and now it is worker B. The rows of A
    get a pane id that no tmux has; a row of the new server and a later row are not touched."""
    a, b, c = (w.worker(branch=x, pr=n, sid=SID, pane=p) for x, n, p in (('a', 1, '%7'), ('b', 2, '%8'), ('c', 3, '%9')))
    w.ops.panes = {}
    old, new = '2026-12-29 21:00:00 UTC', '2033-05-18 04:00:00 UTC'  # new: after T0
    for wt, branch, at in ((a, 'a', old), (b, 'b', new), (c, 'c', old)):
        parking.append('park', session=SID, pane='%7', window=branch, cwd=wt, branch=branch, repo=TS, at=at, note='idle')
    parking.mark_live(c, 'resumed')
    w.tmux.restart(T0)
    w.check(T0 + 1)
    assert parking.find(pane='%7')['cwd'] == b
    rec = parking.find(cwd=a)
    assert rec['pane'] == R.GONE + SID and rec['at'] == old and rec['note'] == 'idle'
    assert parking.find(cwd=c) is None  # it runs: no park row again
    rows = len(parking.read_rows())
    assert R.free_panes(T0) == 0 and len(parking.read_rows()) == rows
    assert not parking.pending()


def test_a_row_that_another_process_adds_meanwhile_stays_the_last(w):
    """Class 1: the worker was resumed between the read and the write of free_panes."""
    wt = w.worker()
    old = parking.append('park', session=SID, pane='%7', cwd=wt, branch='fix-x', repo=TS, at='2026-12-29 21:00:00 UTC')
    parking.mark_live(wt, 'resumed')
    parking.append('park', at=old['at'], **parking._carry(old, pane=R.GONE + SID))  # the late write
    assert parking.find(cwd=wt) is None


def test_the_held_wake_opens_a_new_window(w):
    """parking.wake on the pane id of a dead server: the way of a gone pane (#408)."""
    import test_parking as TP
    wt = w.worker()
    w.outage()
    w.check(T0 + 10)
    ops = TP.GoneOps(cwd=wt)
    ops.gone = True
    sp = TP.NewShellSP()
    ok, note = parking.wake(parking.find(cwd=wt)['pane'], ops=ops, sp=sp, host=TP.FakeHost(ops))
    assert ok and 'new pane %77' in note and [s[1] for s in sp.shells] == [wt]


# -- at boot: swarm-tmux.service (tangentswarm #1023) ------------------------------------------------

BOOT = [
    # (name, what happened, a session is made, in a new server)
    ('no server', lambda t: t.die(), True, True),
    ('no agents session', lambda t: t.sessions.remove('agents'), True, False),
    ('up', lambda t: None, False, False),
]


@pytest.mark.parametrize('name,event,made,server', BOOT, ids=[r[0] for r in BOOT])
def test_the_boot_unit_makes_what_is_missing_once(w, name, event, made, server):
    event(w.tmux)
    for _ in range(2):  # a second start changes nothing
        R.start(run=w.tmux, out=w.said.append)
    assert 'agents' in w.tmux.sessions and len(w.tmux.made_with()) == len(w.said) == int(made)
    assert [('systemd-run' in a[:3]) for a in w.tmux.made_with()] == [server] * int(made)


@pytest.mark.parametrize('repo', [slots.REPO, TS])
def test_the_first_check_after_the_boot_unit_wakes_the_workers(w, repo):
    """The boot unit leaves the record of the old server, so check() still sees a new one."""
    wt = w.worker(repo=repo)
    w.outage()
    w.tmux.now = T0 + 60
    R.start(run=w.tmux, out=w.said.append)
    assert not parking.pending() and not slots.load().get('queued')
    assert w.check(T0 + 75) == 'recovered' and len(w.tmux.made_with()) == 1
    assert parking.find(cwd=wt)['session'] == SID
    assert list(slots.load()['queued'] if repo == slots.REPO else parking.pending()) == \
        (['73'] if repo == slots.REPO else [f'{TS}#73'])


def test_the_boot_unit_frees_the_old_pane_ids_before_any_wake(w):
    """Class 1: a wake can come between the boot unit and the first check. A start that made the
    session and then failed does it at its next run."""
    wt = w.worker()
    parking.append('park', session=SID, pane='%0', cwd=wt, branch='fix-x', repo=TS, at='2026-12-29 21:00:00 UTC')
    w.tmux.restart(T0)  # the session is there already
    R.start(run=w.tmux, out=w.said.append)
    assert parking.find(pane='%0') is None and parking.find(cwd=wt)['pane'] == R.GONE + SID


def test_a_boot_unit_that_fails_exits_1_and_the_next_start_does_it(w, monkeypatch, capsys):
    """Classes 3 and 6: nothing is recorded, and the lock is free again."""
    monkeypatch.setattr(R.start, '__defaults__', (w.tmux, *R.start.__defaults__[1:]))
    w.tmux.die()
    w.tmux.broken = True
    assert R.main() == 1 and 'Failed to connect to bus' in capsys.readouterr().err
    assert not R.STATE.exists()
    w.tmux.broken = False
    assert R.main() == 0 and w.tmux.sessions == ['agents']


@pytest.mark.parametrize('ends', [True, False])
def test_the_boot_unit_waits_for_a_check_that_runs(w, monkeypatch, ends):
    """Class 2: the daemon makes the session at the same time. The boot unit makes no second one."""
    monkeypatch.setattr(R, 'LOCK_WAIT', 3)
    w.tmux.die()
    R.STATE.parent.mkdir(parents=True, exist_ok=True)
    t = [0.0]
    with open(R.STATE.with_name(R.STATE.name + '.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)

        def sleep(s):
            assert not w.tmux.calls
            t[0] += s
            if ends and t[0] >= 1:
                w.tmux.restart(T0)
                fcntl.flock(f, fcntl.LOCK_UN)
        go = lambda: R.start(run=w.tmux, out=w.said.append, sleep=sleep, clock=lambda: t[0])  # noqa: E731
        if ends:
            go()
        else:
            with pytest.raises(RuntimeError, match='another check holds'):
                go()
    assert not w.tmux.made_with()


def test_the_units_start_the_slice_and_tmux_with_the_user_manager_before_the_daemon():
    deploy = Path(R.__file__).parents[1] / 'deploy'
    lines = (deploy / 'swarm-tmux.service').read_text().splitlines()
    assert {f'Wants={tmux.SLICE}', f'After={tmux.SLICE}', 'WantedBy=default.target', 'Type=oneshot'} <= set(lines)
    assert any(x.startswith('Before=') and 'swarm-promoted.service' in x for x in lines)
    assert any(x.startswith('ExecStart=') and x.endswith(f'-m {R.__name__}') for x in lines)
    assert '[Slice]' in (deploy / tmux.SLICE).read_text().splitlines()


# -- the daemon -----------------------------------------------------------------------------------

@pytest.mark.parametrize('on', [True, False])
def test_the_daemon_checks_every_few_seconds_and_says_an_error_once(on, monkeypatch):
    monkeypatch.setattr(R, 'ENABLED', on)
    monkeypatch.setattr(R, 'EVERY', 15)
    said, ran = [], []
    monkeypatch.setattr(P, 'say', said.append)
    p = P.Promoter(g={}, dry_run=False)

    def check(out):
        ran.append(1)
        raise RuntimeError('no bus')
    for now in (T0, T0 + 5, T0 + 15, T0 + 30):
        p.keep_tmux(now=now, check=check, thread=False)
    assert len(ran) == (3 if on else 0) and said == (['tmux: RuntimeError: no bus'] if on else [])
