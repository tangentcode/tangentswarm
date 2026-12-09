"""tangentswarm #475 (platform #864): a PR stuck on its worker's /exit menu held the
one-at-a-time Staging place for 15 hours.

1. ps gives the pid as a str, and livestate.procs() keys the process table by int: the /exit
   menu answer never fired and busy() saw no child process. The pid is an int now, and a live
   Claude that is not in the table is a bug: one alert, no retry loop.
2. One park rule for every park path (parking.hold_reason): never park, and never type /exit
   at, a worker whose PR holds the Staging place with an open worker job, or whose Claude has a
   test-slot run in flight. On the /exit menu it gets Esc ('Stay').
4. The worker text names the tangentswarm MCP tools when report_status is missing (a session
   that swarm-resume brought back).
The progress limit of the place (3) is in tests/test_place_jobwait_matrix.py.
No network, no real tmux."""
import pytest

from tangentswarm import agents, board, exitmenu, parking, registry, runners, slots, stagingplace as S
from tangentswarm import panewatch as pw

from test_exitmenu import MENU, WATCHER, WORK, MenuOps
from test_parking import FakeOps, open_lock

PLATFORM = 'tangentcode/platform'
PS = ' 3491514 Ss   -bash\n 4193860 Sl+  claude --dangerously-skip-permissions\n'


def git_worktree(tmp_path, name='platform.fix-864', branch='fix-864', repo=PLATFORM):
    """A worktree with the .git files sanity.git_info reads (no git process)."""
    wt = tmp_path / 'ver' / name
    (wt / '.git').mkdir(parents=True)
    (wt / '.git' / 'HEAD').write_text(f'ref: refs/heads/{branch}\n')
    (wt / '.git' / 'config').write_text(f'[remote "origin"]\n\turl = git@github.com:{repo}.git\n')
    return str(wt)


def hold_place(n=864, repo=PLATFORM, branch='fix-864', jobs=('shots', 'body')):
    S.save({'waiting': {}, 'current': {'pr': n, 'head': 'a' * 40, 'step': 'gate', 'started': 0, 'gate_at': 0,
                                       'jobs': list(jobs), 'repo': repo, 'branch': branch}})


# -- 1. the pid is an int ----------------------------------------------------------------------

def test_the_real_ps_row_shape_gives_an_int_pid_that_the_process_table_has(monkeypatch):
    monkeypatch.setattr(agents, '_run', lambda argv: PS)
    rows = agents.foreground_processes('pts/9')
    assert rows[1][0] == '4193860'                       # ps gives a str: the bug of #864
    agent, pid = registry.agent_from_processes(rows)
    assert (agent, pid) == ('claude', 4193860)
    table = {4193860: dict(ppid=1, comm='claude', cmd='claude')}
    table.update({k + 4193860 - 4100: dict(v, ppid=v['ppid'] + 4193860 - 4100 if v['ppid'] != 1 else 1)
                  for k, v in WORK.items() if k != 4100})
    assert exitmenu.NOT_IN_TABLE not in (exitmenu.problem(table, pid) or '')
    assert 'python' in exitmenu.problem(table, pid)      # its real work is seen now


def test_a_str_pid_still_finds_its_table_row_and_its_children():
    assert exitmenu.problem(WATCHER, '4100') is None
    assert 'python' in exitmenu.problem(WORK, '4100')
    _, other = parking.split_children(WORK, '4100')
    assert 4400 in other
    ops = FakeOps(procs=dict(WORK))
    assert 'busy' in parking.busy(ops, '%55', '4100', raw='blank')


class LostPidOps(MenuOps):
    """The Claude is alive, but its pid is not in the process table (the #864 bug)."""

    def procs(self):
        return {}


def test_a_live_claude_missing_from_the_table_is_one_alert_and_no_retry_loop(tmp_path, monkeypatch):
    sent = []
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None, **k: sent.append(key) or True)
    ops = LostPidOps(cwd=str(tmp_path))
    ok, note = parking.park('%630', repo=PLATFORM, pr=864, ops=ops, wait=3600, settle=0, lock=open_lock)
    assert not ok and exitmenu.NOT_IN_TABLE in note and 'swarm bug' in note
    assert ops.slept == [] and ops.keys == []            # no 5 s retry for hours, no key
    parking.park('%630', repo=PLATFORM, pr=864, ops=ops, wait=3600, settle=0, lock=open_lock)
    assert sent == ['park-pid-bug:%630:4100'] * 2        # one key: alerts.alert sends it once


def test_a_gone_claude_missing_from_the_table_is_not_a_bug(tmp_path, monkeypatch):
    sent = []
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'alert', lambda *a, **k: sent.append(a))
    ops = LostPidOps(cwd=str(tmp_path))
    ops.alive = lambda pid: False
    ok, note = parking.park('%630', ops=ops, wait=0, settle=0, lock=open_lock)
    assert not ok and sent == []


# -- 2. the one park rule ----------------------------------------------------------------------

def test_hold_reason_matches_the_place_by_repo_and_number_or_by_worktree(tmp_path):
    assert parking.hold_reason(PLATFORM, 864) is None    # the place waits on no job
    hold_place()
    assert 'holds the Staging place' in parking.hold_reason(PLATFORM, 864)
    assert 'shots, body' in parking.hold_reason(PLATFORM, '864')
    # class 4: the same number in another repo is another PR
    assert parking.hold_reason('tangentcode/methodology', 864) is None
    assert parking.hold_reason('', 864) is None
    wt = git_worktree(tmp_path)
    assert parking.hold_reason(cwd=wt)                   # found by the repo and branch of its worktree
    assert parking.hold_reason(cwd=lambda: wt)
    other = git_worktree(tmp_path, 'methodology.fix-864', repo='tangentcode/methodology')
    assert parking.hold_reason(cwd=other) is None
    S.save({'waiting': {}, 'current': {'pr': 864, 'head': 'a' * 40, 'step': 'gate', 'started': 0}})
    assert parking.hold_reason(PLATFORM, 864, cwd=wt) is None   # no open job: no hold


def test_hold_reason_sees_a_test_slot_run_under_the_claude():
    table = {10: dict(ppid=1, comm='bash', cmd='-bash'), 4100: dict(ppid=10, comm='claude', cmd='claude'),
             4200: dict(ppid=4100, comm='bash', cmd='bash -c ~/bin/test-slot npm run e2e'),
             4201: dict(ppid=4200, comm='sh', cmd='/bin/sh /home/m/bin/test-slot npm run e2e')}
    assert 'test-slot run' in parking.hold_reason(table=table, root=10)
    assert 'test-slot run' in parking.hold_reason(table=table, root='4100')
    table.pop(4200), table.pop(4201)
    assert parking.hold_reason(table=table, root=10) is None


def test_park_keeps_a_worker_whose_pr_waits_on_its_jobs_in_the_place(tmp_path):
    wt = git_worktree(tmp_path)
    hold_place()
    ops = FakeOps(cwd=wt)
    ok, note = parking.park('%630', ops=ops, wait=600, settle=0, lock=open_lock)   # no pr: by its worktree
    assert not ok and 'holds the Staging place' in note and ops.told == [] and ops.slept == []
    ok, note = parking.park('%630', repo=PLATFORM, pr=864, ops=FakeOps(cwd=str(tmp_path)), settle=0,
                            lock=open_lock)
    assert not ok and 'holds the Staging place' in note
    assert 'holds the Staging place' in parking.busy(ops, '%630', 4100, raw='blank')


def test_the_park_presses_esc_on_the_menu_of_a_place_job_worker_and_never_answers_it(tmp_path):
    wt = git_worktree(tmp_path)
    hold_place()
    ops = MenuOps(cwd=wt, procs=dict(WATCHER))           # only watchers: the menu would be answered
    ok, note = parking.park('%630', ops=ops, wait=0, settle=0, lock=open_lock)
    assert not ok and 'Esc' in note and ops.keys == []
    assert ('send-keys', '-t', '%630', 'Escape') in ops.calls
    assert 'holds the Staging place' in parking.menu_problem(ops, '%630', 4100)


def test_esc_reads_the_screen_again_and_sends_nothing_once_the_menu_is_gone():
    """Class 1: the menu can close between the check and the key."""
    ops = MenuOps()
    ops.screen = 'blank'
    assert parking.stay(ops, '%630') == 'it left the /exit menu already'
    assert not any(c[0] == 'send-keys' for c in ops.calls)


def test_the_idle_backup_pass_presses_esc_for_a_place_job_worker(tmp_path, monkeypatch):
    from test_parking import IdleOps
    wt = git_worktree(tmp_path)
    hold_place()
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-864-fix', '%630', now - 3600)], cwd=wt, screen=MENU, procs=dict(WATCHER))
    parked = []
    out = []
    parking.idle_pass(ops=ops, out=out.append, state_path=tmp_path / 'idle.json', now=now, excludes=[], hz=100,
                      park_fn=lambda pane, **k: parked.append(pane) or (True, 'parked'), sample=0)
    assert parked == []
    assert any(c[:1] == ('send-keys',) and c[-1] == 'Escape' for c in ops.calls)
    assert any('holds the Staging place' in line for line in out)


def test_the_pane_watcher_sends_no_exit_to_a_held_worker():
    told = []
    w = pw.PaneWatch(tell=lambda pane, text: told.append(text), shell_root=lambda pid: True,
                     held=lambda p, n: 'its PR tangentcode/platform#864 holds the Staging place' if n == 864 else None,
                     st=_St())
    p = dict(id='%630', window='w864', pane_pid='100', pr=864)
    line = w.exit(p, '#864 ', '%630 w864', 'card in Staging')
    assert told == [] and 'not closed' in line and 'holds the Staging place' in line
    assert w.exit(p, '#864 ', '%630 w864', 'card in Staging') is None     # one line per spell
    w.exit(dict(p, pr=865), '#865 ', '%631 w865', 'card in Ready')
    assert told == ['/exit']


def test_the_pane_watcher_default_rule_reads_the_place_and_test_slot(monkeypatch):
    from tangentswarm import livestate
    hold_place()
    monkeypatch.setattr(livestate, 'procs', lambda: {})
    p = dict(id='%630', window='w864', pane_pid='100', path='/nowhere')
    assert 'holds the Staging place' in pw.PaneWatch._held(p, 864)
    assert pw.PaneWatch._held(p, 865) is None
    monkeypatch.setattr(livestate, 'procs', lambda: {100: dict(ppid=1, comm='bash', cmd='bash'),
                                                     101: dict(ppid=100, comm='test-slot', cmd='test-slot x')})
    assert 'test-slot' in pw.PaneWatch._held(p, 865)


class _St:
    def __init__(self):
        self.d = set()

    def done(self, k):
        return k in self.d

    def mark(self, k):
        self.d.add(k)


def test_the_flow_park_keeps_a_place_job_worker(monkeypatch):
    hold_place()
    parked = []
    claudes = [dict(pr=864, pane='%630', session='s' * 36, cwd='/w', pid=4100, status='idle'),
               dict(pr=865, pane='%631', session='t' * 36, cwd='/v', pid=4101, status='idle')]
    monkeypatch.setattr(slots, 'attach_prs', lambda c, prs: c)
    prs = {864: dict(state='OPEN', head='a' * 40), 865: dict(state='OPEN', head='b' * 40)}
    cols = {board.STAGING: [dict(number=864)], board.READY: [dict(number=865)]}
    out = []
    got = slots.park_ready(prs, cols, out=out.append, claudes=claudes,
                           park=lambda c, o: parked.append(c['pr']) or None)
    assert parked == [865] and got == [865]
    assert any('#864' in line and 'holds the Staging place' in line for line in out)


# -- 4. a resumed worker is told which tools it has ---------------------------------------------

def test_the_report_rule_names_the_tangentswarm_tools_when_report_status_is_missing():
    assert 'swarm-resume' in runners.REPORT_RULE
    assert 'needs_input(pr, question)' in runners.REPORT_RULE and 'handoff' in runners.REPORT_RULE
    from tangentswarm import webhook
    assert 'or handoff of the tangentswarm MCP server' in webhook.ROOT_CAUSE


@pytest.fixture(autouse=True)
def _no_events(monkeypatch):
    monkeypatch.setattr(parking, '_event', lambda *a, **k: None)


# -- Codex on PR #481: the test-slot rule on every park path ----------------------------------

SLOT = {**WATCHER, 4500: dict(ppid=4100, comm='bash', cmd='bash -c ~/bin/test-slot npm run e2e'),
        4501: dict(ppid=4500, comm='node', cmd='node e2e.js')}


def test_a_menu_with_a_test_slot_run_is_not_answered_even_when_its_work_is_pushed(tmp_path, monkeypatch):
    monkeypatch.setattr(exitmenu, 'unpushed', lambda cwd: None)   # clean and pushed: #406 would answer
    ops = MenuOps(cwd=str(tmp_path), procs=dict(SLOT))
    assert 'test-slot run' in parking.menu_problem(ops, '%630', 4100)
    ok, note = parking.park('%630', ops=ops, wait=0, settle=0, lock=open_lock)
    assert not ok and 'test-slot run' in note and ops.keys == []          # never 'Exit and stop tasks'
    assert ('send-keys', '-t', '%630', 'Escape') in ops.calls              # Stay: it reads its run
    ops2 = MenuOps(cwd=str(tmp_path), procs=dict(WORK))                    # a plain pytest: #406 stays
    assert parking.menu_problem(ops2, '%630', 4100) is None


def test_the_idle_backup_pass_presses_esc_for_a_test_slot_run(tmp_path, monkeypatch):
    from test_parking import IdleOps
    monkeypatch.setattr(exitmenu, 'unpushed', lambda cwd: None)
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-864-fix', '%630', now - 3600)], cwd=str(tmp_path), screen=MENU,
                  procs=dict(SLOT))
    parked = []
    parking.idle_pass(ops=ops, out=lambda line: None, state_path=tmp_path / 'idle.json', now=now, excludes=[],
                      hz=100, park_fn=lambda pane, **k: parked.append(pane) or (True, 'parked'), sample=0)
    assert parked == [] and any(c[:1] == ('send-keys',) and c[-1] == 'Escape' for c in ops.calls)


def test_the_flow_park_keeps_a_worker_with_a_test_slot_run(monkeypatch):
    parked = []
    claudes = [dict(pr=865, pane='%631', session='t' * 36, cwd='/v', pid=4100, status='idle'),
               dict(pr=866, pane='%632', session='u' * 36, cwd='/u', pid=7000, status='idle')]
    monkeypatch.setattr(slots, 'attach_prs', lambda c, prs: c)
    prs = {865: dict(state='OPEN', head='b' * 40), 866: dict(state='OPEN', head='c' * 40)}
    out = []
    slots.park_ready(prs, {board.READY: [dict(number=865), dict(number=866)]}, out=out.append, claudes=claudes,
                     park=lambda c, o: parked.append(c['pr']) or None, table=dict(SLOT))
    assert parked == [866] and any('#865' in line and 'test-slot run' in line for line in out)
