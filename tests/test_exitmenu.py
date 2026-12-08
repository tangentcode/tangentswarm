"""tangentswarm #366: workers stuck on Claude's /exit menu 'Background work is running'.

On 2026-12-07 six Project 6 workers sat on this menu for about 3.5 hours. The rules:
(1) tmux_status, livestate and the sanity check show the menu as blocked, not idle; (2) the
park step (and so the close step and the backup pass) answers 'Exit and stop tasks' when the
Claude runs only watchers, and records the session for swarm-resume; (3) the board owner gets
one alert when a worker sits on it for exitmenu.ALERT_AFTER s or more.

The pane fixture tests/fixtures/claude_exit_menu.ansi is the menu as the issue gives it (the
three options of Claude Code's menu), with the escapes and layout of the other Claude fixtures.
No network, no real tmux."""
from pathlib import Path

import pytest

from tangentswarm import agent_report as R
from tangentswarm import agents, agents_view, exitmenu, livestate, parking, sanity, slots
from tangentswarm import tmux_status as ts

from test_agent_report import ExitHost
from test_parking import SID, FakeOps, IdleOps, open_lock, worktree

MENU = (Path(__file__).parent / 'fixtures' / 'claude_exit_menu.ansi').read_text()
PLAIN = agents.strip_ansi(MENU)
ON_STAY = PLAIN.replace(' ❯ 1. Exit', '   1. Exit').replace('   3. Stay', ' ❯ 3. Stay')
BAR = '─' * 60
PROMPT = '\n'.join(['● Done.', BAR, '❯ ', BAR, '  ⏵⏵ auto mode on'])
WATCHER = {4100: dict(ppid=1, comm='claude', cmd='claude'),
           4200: dict(ppid=4100, comm='bash', cmd='bash -c until gh pr view 305; do sleep 60; done'),
           4201: dict(ppid=4200, comm='sleep', cmd='sleep 60'),
           4300: dict(ppid=4100, comm='node', cmd='node /x/swarm-mcp --stdio')}
WORK = {**WATCHER, 4400: dict(ppid=4100, comm='python', cmd='python -m pytest')}


# -- the fixture ---------------------------------------------------------------------------------

def test_the_captured_menu_is_the_exit_menu_and_its_exit_line_is_found():
    assert exitmenu.on_menu(MENU) and exitmenu.on_menu(PLAIN)
    assert agents.blocking_screen(PLAIN, 'claude')['kind'] == 'exit_menu'
    assert exitmenu.keys(MENU) == 'Enter'                   # the cursor is on 'Exit and stop tasks'
    assert exitmenu.keys(ON_STAY) == '1'                    # else its digit
    assert not exitmenu.on_menu(PROMPT) and exitmenu.keys(PROMPT) is None
    quoted = PLAIN + '\n' + BAR + '\n❯ \n' + BAR + '\n'     # quoted above a live input box
    assert not exitmenu.on_menu(quoted)


def test_only_watchers_may_be_stopped():
    assert exitmenu.problem(WATCHER, 4100) is None          # bash, sleep; the MCP server is left out
    assert 'python' in exitmenu.problem(WORK, 4100)
    assert exitmenu.problem({}, 4100)                       # gone: never answered blind


# -- (1) blocked, not idle --------------------------------------------------------------------------

def test_tmux_status_shows_the_menu_as_blocked_not_idle():
    assert ts.classify('claude', PLAIN) == 'blocked'
    assert ts.classify('node', PLAIN) == 'blocked'          # a node install: no input box on the menu
    assert ts.classify('claude', PROMPT) == 'idle'
    panes = [dict(window_index=1, window_name='swarm-305-fix', pane_id='%7', pane_index=0, current_command='claude',
                  active=True)]
    rows = ts.window_rows(panes, {'%7': PLAIN})
    assert rows[0].cls == 'blocked' and rows[0].activity.startswith('exit_menu: ')
    v = ts.View(windows=rows)
    assert v.visible() == rows                              # shown in the default (Claude) view
    text = '\n'.join(line for line, _ in v.render(200, 20))
    assert '1 BLOCKED, 0 idle' in text and 'BLOCKED' in text.split('\n')[1]


def test_livestate_and_the_agents_screen_show_the_menu_as_blocked():
    w = livestate.PaneWatch(capture=lambda pane: PLAIN)
    w.screen('%7', 0)
    assert w.blocked('%7') == 'exit_menu'
    assert livestate.state_of(4100, {'status': 'idle'}, None, blocked=w.blocked('%7')) == 'blocked'
    assert livestate.state_of(4100, {'status': 'idle'}, None) == 'idle'
    table = {10: dict(ppid=1, comm='bash', cmd='bash', rss=1), 4100: dict(ppid=10, comm='claude', cmd='claude', rss=1)}
    pane = dict(pane='%7', index=1, window='swarm-305-fix', pid=10, cwd='/w')
    rows = livestate.agent_rows([pane], table, {}, {}, screen=w.screen, now=0, branch=lambda c: '',
                                repo=lambda c: None, blocked=w.blocked)
    assert rows[0]['state'] == 'blocked' and rows[0]['blocked'] == 'exit_menu'
    line = agents_view.row(dict(rows[0], cpu=None))
    assert 'BLOCKED' in line and 'on exit_menu' in line


def empty():
    from boardfake import gql

    from tangentswarm import boardcache
    g = gql([])
    return {'gql': g}, boardcache.snapshot(g, max_age=0)


def test_the_sanity_check_reports_a_claude_on_the_menu():
    g, snap = empty()
    menus = [dict(pane='%7', window='swarm-305-fix', cwd='/w/a', repo='tangentcode/tangentswarm', branch='fix'),
             dict(pane='%8', window='swarm-305-fix', cwd='/w/b', repo='tangentcode/methodology', branch='fix')]
    found = sanity.gather(g, snap, 0, claudes=[], units=[], parked=[], menus=menus, failed={})
    menu = [f for f in found if f['rule'] == 'exit-menu']
    assert len(menu) == 2 and len({f['key'] for f in menu}) == 2   # one per pane, never merged
    assert 'tangentcode/tangentswarm fix' in menu[0]['text'] and 'blocked, not idle' in menu[0]['text']
    assert sanity.gather(g, snap, 0, claudes=[], units=[], parked=[], menus=[], failed={}) == []


def test_a_failed_tmux_read_keeps_the_menu_findings(monkeypatch):
    def boom(ops=None):
        raise OSError('no tmux server')
    monkeypatch.setattr(exitmenu, 'on_menu_panes', boom)
    g, snap = empty()
    failed = {}
    assert sanity.gather(g, snap, 0, claudes=[], units=[], parked=[], failed=failed) == []
    assert sanity.MENUS in failed
    f = sanity.menu_findings([dict(pane='%7', window='w')])[0]
    assert f['board'] == sanity.MENUS                       # report() keeps it while tmux is unread


def test_on_menu_panes_reads_only_claudes_on_the_menu(tmp_path):
    ops = IdleOps([('agents', 'swarm-305-fix', '%55', 0), ('other', 'x', '%60', 0)], cwd=str(tmp_path),
                  screen=MENU)
    got = exitmenu.REAL_ON_MENU_PANES(ops)
    assert [(m['pane'], m['window']) for m in got] == [('%55', 'swarm-305-fix')]
    ops.screen = PROMPT
    assert exitmenu.REAL_ON_MENU_PANES(ops) == []


# -- (2) the park step answers the menu ---------------------------------------------------------------

class MenuOps(FakeOps):
    """A Claude on the /exit menu: a menu key ends it (when ends is True)."""

    def __init__(self, ends=True, **kw):
        kw.setdefault('screen', MENU)
        kw.setdefault('procs', dict(WATCHER))
        super().__init__(**kw)
        self.ends, self.keys = ends, []

    def tmux(self, *args):
        if args[0] == 'send-keys' and not self.gone and args[3:] in (('Enter',), ('1',)):
            self.keys.append(args[3])
            self.gone = self.ends
            return ''
        return super().tmux(*args)


def test_park_answers_exit_and_stop_tasks_records_the_session_and_prints_the_hint(tmp_path):
    wt = worktree(tmp_path)
    ops = MenuOps(cwd=wt)
    ok, note = parking.park('%55', repo='tangentcode/tangentswarm', pr=305, why='by hand', ops=ops, settle=1,
                            lock=open_lock)
    assert ok, note
    assert ops.keys == ['Enter'] and ops.told == []         # the menu is answered; /exit is not typed
    rec = parking.find(pane='%55')                          # swarm-resume (parking.wake) has the session
    assert rec['session'] == SID and rec['pr'] == '305' and 'Exit and stop tasks' in rec['note']
    assert ops.ran == [parking.hint_command(SID)]


def test_park_picks_the_exit_line_by_its_digit_when_the_cursor_is_elsewhere(tmp_path):
    ops = MenuOps(cwd=worktree(tmp_path), screen=ON_STAY)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok, note
    assert ops.keys == ['1']


class CursorOps(MenuOps):
    """The digit only moves the menu cursor to 'Exit and stop tasks'; Enter then picks it.
    work_after_digit: a watcher shell starts real work right after the digit."""

    def __init__(self, work_after_digit=False, **kw):
        super().__init__(screen=ON_STAY, **kw)
        self.work_after_digit = work_after_digit

    def tmux(self, *args):
        if args[0] == 'send-keys' and not self.gone and args[3:] == ('1',):
            self.keys.append('1')
            self.screen = MENU                              # the cursor is on the exit line now
            if self.work_after_digit:
                self.table = dict(WORK)
            return ''
        return super().tmux(*args)


def test_the_confirming_enter_follows_the_digit_when_the_digit_only_moves_the_cursor(tmp_path):
    ops = CursorOps(cwd=worktree(tmp_path))
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok, note
    assert ops.keys == ['1', 'Enter']


def test_real_work_started_after_the_digit_stops_the_confirming_enter(tmp_path):
    """Codex on PR #393 (class 1): every menu key, the confirming Enter too, is sent only
    after the screen and the process table are read again."""
    ops = CursorOps(cwd=worktree(tmp_path), work_after_digit=True)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'no confirming Enter' in note and 'python' in note and 'still runs' in note
    assert ops.keys == ['1'] and not ops.gone               # no Enter: the test keeps running
    assert [r['event'] for r in parking.read_rows()] == ['park', 'live'] and parking.active() == {}


class ShutdownOps(MenuOps):
    """The digit picks the exit option: the menu closes at once, and Claude ends a few checks
    later (gone_after: how many alive() reads still see it)."""

    def __init__(self, gone_after, **kw):
        super().__init__(screen=ON_STAY, **kw)
        self.gone_after, self.closing = gone_after, False

    def tmux(self, *args):
        if args[0] == 'send-keys' and not self.gone and args[3:] == ('1',):
            self.keys.append('1')
            self.screen, self.closing = '', True            # the menu is gone; Claude shuts down
            return ''
        return super().tmux(*args)

    def alive(self, pid):
        if self.closing and not self.gone:
            self.gone_after -= 1
            self.gone = self.gone_after < 0
        return not self.gone


@pytest.mark.parametrize('gone_after', [0, 1, 3])
def test_a_digit_that_ends_claude_is_judged_by_the_process_not_the_menu(tmp_path, gone_after):
    """Codex on PR #393 (class 3): after the digit, the menu can be gone before Claude ends
    (gone_after 1, 3) or Claude can end before the next read (0). No Enter follows, and the
    park stands once Claude ended: the session stays findable for swarm-resume."""
    wt = worktree(tmp_path)
    ops = ShutdownOps(gone_after, cwd=wt)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok, note
    assert ops.keys == ['1']
    assert [r['event'] for r in parking.read_rows()] == ['park'] and parking.find(pane='%55')['session'] == SID
    assert ops.ran == [parking.hint_command(SID)]


def test_park_never_answers_the_menu_over_real_work(tmp_path):
    ops = MenuOps(cwd=worktree(tmp_path), procs=dict(WORK))
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'python' in note and 'not a watcher' in note
    assert ops.keys == [] and ops.told == [] and parking.read_rows() == []


def test_the_menu_is_read_again_right_before_the_key(tmp_path):
    """Class 1: the menu is gone (someone picked Stay) between the check and the key."""
    ops = MenuOps(cwd=worktree(tmp_path))
    reads = iter([MENU, MENU, PROMPT])
    ops.raw = lambda pane: next(reads, PROMPT)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'menu not answered' in note and "left Claude's /exit menu" in note
    assert ops.keys == []
    assert [r['event'] for r in parking.read_rows()] == ['park', 'live'] and parking.active() == {}


def test_a_test_started_before_the_key_stops_the_answer(tmp_path):
    """Class 1: the process table is read again right before the key."""
    ops = MenuOps(cwd=worktree(tmp_path))
    tables = iter([dict(WATCHER), dict(WATCHER), dict(WORK)])
    ops.procs = lambda: next(tables, dict(WORK))
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'python' in note and ops.keys == [] and parking.active() == {}


def test_an_answer_that_does_not_end_claude_is_not_recorded_as_parked(tmp_path):
    """Class 3: the park row is ended again by a live row when Claude still runs."""
    ops = MenuOps(cwd=worktree(tmp_path), ends=False)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'still runs' in note and 'answered the /exit menu' in note
    assert [r['event'] for r in parking.read_rows()] == ['park', 'live'] and parking.active() == {}


def test_the_close_step_hands_a_claude_on_the_menu_to_the_park_step(monkeypatch):
    calls = []

    def park(pane, **kw):
        calls.append((pane, kw.get('pr')))
        return True, f'{pane} parked'
    monkeypatch.setattr(parking, 'park', park)
    host = ExitHost([PLAIN])
    monkeypatch.setattr(slots, 'parking', lambda: object())
    monkeypatch.setattr(slots, 'make_host', lambda sp: host)
    assert R.exit_idle(dict(pane='%5', pr=305), print, sleep=lambda s: None) is None
    assert calls == [('%5', '305')] and host.told == []    # no /exit typed into the menu
    monkeypatch.setattr(parking, 'park', lambda pane, **kw: (False, f'{pane}: not parked: on the menu: python'))
    assert 'python' in R.exit_idle(dict(pane='%5', pr=305), print, sleep=lambda s: None)
    assert R.close_menu(dict(pane='%5'), PROMPT) is False


# -- (3) the backup pass answers it, and tells the owner ------------------------------------------------

def menu_pass(ops, now, sent, park_fn=None):
    out = []
    done = parking.idle_pass(ops=ops, now=now, out=out.append, sample=0, hz=100, excludes=[],
                             park_fn=park_fn or (lambda pane, **kw: (False, f'{pane}: not parked')),
                             alert=sent)
    return done, out


class Sent(list):
    ok = True

    def __call__(self, text, key, pr=None, now=None, kind='stall'):
        self.append(dict(text=text, key=key, kind=kind))
        return self.ok, 'sent' if self.ok else 'the POST failed'


def test_the_backup_answers_a_menu_that_stayed_menu_wait(tmp_path):
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-305-fix', '%55', now)], cwd=worktree(tmp_path), screen=MENU,
                  procs=dict(WATCHER))
    parked, sent = [], Sent()

    def park_fn(pane, **kw):
        parked.append((pane, kw['why']))
        return True, f'{pane} parked'
    done, out = menu_pass(ops, now, sent, park_fn)
    assert done == [] and parked == [] and any('exit menu for 0.0 min' in l.replace('/exit', 'exit') for l in out)
    done, out = menu_pass(ops, now + exitmenu.MENU_WAIT, sent, park_fn)
    assert done == ['%55'] and 'only watchers' in parked[0][1]
    assert sent == []                                       # answered: no alert


def test_the_owner_is_told_once_per_spell_and_a_failed_alert_is_tried_again(tmp_path):
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-305-fix', '%55', now)], cwd=worktree(tmp_path), screen=MENU,
                  procs=dict(WORK))
    sent = Sent()
    menu_pass(ops, now, sent)
    menu_pass(ops, now + exitmenu.ALERT_AFTER - 1, sent)
    assert sent == []                                       # not yet a few minutes
    sent.ok = False
    menu_pass(ops, now + exitmenu.ALERT_AFTER, sent)
    assert len(sent) == 1                                   # it failed: not recorded as told
    sent.ok = True
    _, out = menu_pass(ops, now + exitmenu.ALERT_AFTER + 300, sent)
    assert len(sent) == 2 and any('owner told' in l for l in out)
    menu_pass(ops, now + exitmenu.ALERT_AFTER + 600, sent)
    assert len(sent) == 2                                   # once per spell
    a = sent[-1]
    assert a['kind'] == 'exit-menu' and a['text'].isascii() and 'tmux pane %55' in a['text']
    assert 'python' in a['text'] and 'Exit and stop tasks' in a['text']
    ops.screen = PROMPT                                     # it left the menu: the spell ends
    menu_pass(ops, now + exitmenu.ALERT_AFTER + 900, sent)
    ops.screen = MENU
    menu_pass(ops, now + exitmenu.ALERT_AFTER + 1200, sent)
    menu_pass(ops, now + 2 * exitmenu.ALERT_AFTER + 1200, sent)
    assert len(sent) == 3                                   # a new spell: told again


def test_a_menu_left_before_the_alert_is_not_told(tmp_path):
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-305-fix', '%55', now)], cwd=worktree(tmp_path), screen=MENU,
                  procs=dict(WORK))
    sent = Sent()
    menu_pass(ops, now, sent)
    reads = iter([MENU])                                    # the pass sees the menu, then it is gone
    ops.raw = lambda pane: next(reads, PROMPT)
    menu_pass(ops, now + exitmenu.ALERT_AFTER, sent)
    assert sent == []


# -- tangentswarm #406: a non-watcher left over after a finished handoff ---------------------------------
# Panes %405 and %438 sat for 7 hours on the menu over a test run queued for the test slot. When the
# worktree is clean and its HEAD is pushed, the work is committed: the park answers the menu, stops
# that run and names it in the note. A dirty or unpushed worktree still needs a person.

GIT = ('git', '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'init.defaultBranch=main',
       '-c', 'commit.gpgsign=false')


def git(cwd, *args):
    import subprocess
    return subprocess.run([*GIT, '-C', str(cwd), *args], check=True, capture_output=True, text=True).stdout


def pushed(tmp_path, name='tangentswarm.fix-x'):
    """A worker worktree (tests/test_parking.worktree) that is a git clone on branch fix-x, all pushed
    to a local bare origin (no network)."""
    wt = Path(worktree(tmp_path, name=name))
    origin = tmp_path / f'{name}.origin.git'
    git(tmp_path, 'init', '-q', '--bare', str(origin))
    git(wt, 'init', '-q')
    git(wt, 'checkout', '-q', '-b', 'fix-x')
    (wt / 'a.py').write_text('x = 1\n')
    git(wt, 'add', 'a.py')
    git(wt, 'commit', '-q', '-m', 'work')
    git(wt, 'remote', 'add', 'origin', str(origin))
    git(wt, 'push', '-q', '-u', 'origin', 'fix-x')
    return wt


def test_unpushed_is_none_only_for_a_clean_and_pushed_worktree(tmp_path):
    wt = pushed(tmp_path)
    assert exitmenu.unpushed(str(wt)) is None
    (wt / 'a.py').write_text('x = 2\n')
    assert 'uncommitted' in exitmenu.unpushed(str(wt))
    git(wt, 'checkout', '-q', '--', 'a.py')
    (wt / 'new.txt').write_text('n\n')                       # an untracked file is not committed work
    assert 'uncommitted' in exitmenu.unpushed(str(wt))
    git(wt, 'add', 'new.txt')
    git(wt, 'commit', '-q', '-m', 'more')
    assert 'not pushed' in exitmenu.unpushed(str(wt))
    git(wt, 'push', '-q')
    assert exitmenu.unpushed(str(wt)) is None
    git(wt, 'checkout', '-q', '-b', 'local-only')
    assert 'never pushed' in exitmenu.unpushed(str(wt))
    git(wt, 'checkout', '-q', '--detach')
    assert 'not on a branch' in exitmenu.unpushed(str(wt))
    plain = tmp_path / 'plain'
    plain.mkdir()
    assert 'not a git worktree' in exitmenu.unpushed(str(plain))


def test_unpushed_uses_origin_branch_when_no_upstream_is_set(tmp_path):
    wt = pushed(tmp_path)
    git(wt, 'branch', '-q', '--unset-upstream')
    assert exitmenu.unpushed(str(wt)) is None


def test_problem_lets_real_work_go_only_with_a_clean_pushed_worktree(tmp_path):
    wt = pushed(tmp_path)
    assert exitmenu.problem(WORK, 4100, cwd=str(wt)) is None
    assert 'its worktree is unknown' in exitmenu.problem(WORK, 4100)
    (wt / 'a.py').write_text('x = 3\n')
    why = exitmenu.problem(WORK, 4100, cwd=str(wt))
    assert 'python' in why and 'uncommitted' in why
    assert exitmenu.problem({}, 4100, cwd=str(wt))           # gone: never answered blind


def test_park_answers_the_menu_over_a_queued_test_run_when_the_work_is_pushed(tmp_path):
    wt = pushed(tmp_path)
    ops = MenuOps(cwd=str(wt), procs=dict(WORK))
    ok, note = parking.park('%55', repo='tangentcode/tangentswarm', pr=305, why='the close', ops=ops, settle=1,
                            lock=open_lock)
    assert ok, note
    assert ops.keys == ['Enter'] and ops.told == []
    rec = parking.find(pane='%55')
    assert rec['session'] == SID and 'Exit and stop tasks' in rec['note']
    assert 'stopped: ' in rec['note'] and 'python' in rec['note'].split('stopped: ')[1]   # logged


@pytest.mark.parametrize('spoil', ['dirty', 'unpushed'])
def test_park_leaves_the_menu_to_a_person_when_the_work_is_not_pushed(tmp_path, spoil):
    """Class 3: no answer, no park row, when the work is not safe on the remote."""
    wt = pushed(tmp_path)
    (wt / 'a.py').write_text('x = 4\n')
    if spoil == 'unpushed':
        git(wt, 'commit', '-q', '-am', 'local')
    ops = MenuOps(cwd=str(wt), procs=dict(WORK))
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'python' in note and ('uncommitted' in note or 'not pushed' in note)
    assert ops.keys == [] and parking.read_rows() == []


def test_a_change_made_right_before_the_key_stops_the_answer(tmp_path):
    """Class 1: the worktree is read again right before the menu key. Here the worker writes a
    file after the park checks passed (while the last screen is saved)."""
    wt = pushed(tmp_path)
    ops = MenuOps(cwd=str(wt), procs=dict(WORK))
    history = ops.history

    def spoil(pane):
        (wt / 'late.py').write_text('y = 1\n')
        return history(pane)
    ops.history = spoil
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'menu not answered' in note and 'uncommitted' in note
    assert ops.keys == [] and not ops.gone and parking.active() == {}


def test_the_backup_answers_a_menu_over_real_work_when_the_work_is_pushed(tmp_path):
    now = 1_800_000_000
    wt = pushed(tmp_path)
    ops = IdleOps([('agents', 'swarm-305-fix', '%55', now)], cwd=str(wt), screen=MENU, procs=dict(WORK))
    parked, sent = [], Sent()

    def park_fn(pane, **kw):
        parked.append(pane)
        return True, f'{pane} parked'
    menu_pass(ops, now, sent, park_fn)
    done, _ = menu_pass(ops, now + exitmenu.MENU_WAIT, sent, park_fn)
    assert done == ['%55'] and sent == []
    (wt / 'a.py').write_text('x = 5\n')                     # dirty: kept, and the owner is told later
    parked.clear()
    menu_pass(ops, now + exitmenu.MENU_WAIT + 1, sent, park_fn)
    done, out = menu_pass(ops, now + exitmenu.MENU_WAIT + 2, sent, park_fn)
    assert done == [] and parked == [] and any('uncommitted' in l for l in out)


@pytest.mark.parametrize('config', [('status.showUntrackedFiles', 'no'), ('diff.ignoreSubmodules', 'all')])
def test_no_git_config_hides_unfinished_work_from_the_clean_check(tmp_path, config):
    """Codex on PR #421: git config must not change what counts as clean. Neighbors: an untracked
    file hidden by status.showUntrackedFiles=no, and a changed file under a config that ignores
    submodules (the flags are explicit for both)."""
    wt = pushed(tmp_path)
    git(wt, 'config', *config)
    assert exitmenu.unpushed(str(wt)) is None
    (wt / 'in-progress.py').write_text('z = 1\n')
    assert 'uncommitted' in exitmenu.unpushed(str(wt))
    ops = MenuOps(cwd=str(wt), procs=dict(WORK))
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'uncommitted' in note and ops.keys == []
