"""tangentswarm #552: the processes a dead worker left in its scope are killed, and nothing of
a live worker is."""
import signal

import pytest

from procfake import SYSTEMD, FakeProc
from tangentswarm import scopereap as R


@pytest.fixture
def fp(tmp_path):
    return FakeProc(tmp_path)


def no_sleep(s):
    pass


def sweep(fp, **kw):
    return R.sweep(fp.root, signal_fn=fp.kill, sleep=no_sleep, env={}, **kw)


def test_unit_of_names_only_a_swarm_scope_in_the_worker_slice():
    base = '0::/user.slice/user-1.slice/user@1.service'
    assert R.unit_of(f'{base}/swarm.slice/swarm-workers.slice/swarm-mn-1-x-ab12.scope\n') == 'swarm-mn-1-x-ab12.scope'
    assert R.unit_of(f'{base}/swarm.slice/swarm-workers.slice/swarm-test-ff.scope/sub\n') == 'swarm-test-ff.scope'
    assert R.unit_of(f'{base}/app.slice/swarm-tmux-server-5931.scope\n') is None
    assert R.unit_of(f'{base}/swarm.slice/swarm-workers.slice/tmux-spawn-1.scope\n') is None
    assert R.unit_of(f'{base}/swarm.slice/swarm-promoted.service\n') is None
    assert R.unit_of('') is None


def test_a_live_worker_and_everything_under_it_is_attached(fp):
    a, b = fp.worker(pane=100, claude=200)
    fp.add(300, 200, 'bash', 'bash .mna-tmp/drive.sh avo 5400', unit=b)
    fp.add(301, 300, 'node', 'node driver.mjs', unit=b)
    fp.add(302, SYSTEMD, 'node', 'node vite --port 5380', unit=b)   # it daemonized, but Claude lives
    fp.add(400, 200, 'python', 'python -m tangentswarm.testslot npm run shots', unit=b)
    fp.add(401, 400, 'node', 'npm run shots', unit='swarm-test-ffff.scope')
    assert R.orphaned(R.table(fp.root)) == {}
    assert sweep(fp) == ([], []) and fp.sent == []


def test_the_drivers_of_a_dead_worker_are_killed_and_its_shell_stays(fp):
    """The Dec 13 case: Claude is gone, the pane's shell stays, the drivers went to systemd."""
    a, b = fp.worker(pane=100)
    fp.add(300, SYSTEMD, 'bash', 'bash .mna-tmp/drive.sh avo 5400', unit=b)
    fp.add(301, 300, 'node', 'node driver.mjs', unit=b)
    fp.add(302, 301, 'chrome', 'chrome --headless', unit=b, start=140)
    assert R.orphaned(R.table(fp.root)) == {b: [300, 301, 302]}
    reaped, failed = sweep(fp)
    assert failed == [] and [r['unit'] for r in reaped] == [b]
    assert [pid for pid, _ in reaped[0]['procs']] == [300, 301, 302] and reaped[0]['left'] == []
    assert reaped[0]['procs'][0][1] == 'bash .mna-tmp/drive.sh avo 5400'
    assert 100 in fp.pids() and not {300, 301, 302} & set(fp.pids())
    assert {s for _, s in fp.sent} == {signal.SIGTERM}


def test_a_process_under_init_is_orphaned_too(fp):
    fp.add(300, 1, 'node', 'node driver.mjs', unit='swarm-avo-1-x-cccccccccc.scope')
    assert list(R.orphaned(R.table(fp.root))) == ['swarm-avo-1-x-cccccccccc.scope']


def test_a_test_slot_job_is_orphaned_only_when_its_wrapper_is(fp):
    a, b = fp.worker(pane=100)
    fp.add(400, SYSTEMD, 'python', 'python -m tangentswarm.testslot npm run shots', unit=b)
    fp.add(401, 400, 'node', 'npm run shots', unit='swarm-test-ffff.scope')
    assert sorted(R.orphaned(R.table(fp.root))) == sorted([b, 'swarm-test-ffff.scope'])
    # a job that a daemon outside the slice started is attached
    fp.add(500, SYSTEMD, 'python', 'python -m tangentswarm.promoted')
    fp.add(501, 500, 'python', 'python -m tangentswarm.testslot pytest')
    fp.add(502, 501, 'python', 'pytest', unit='swarm-test-eeee.scope')
    assert 'swarm-test-eeee.scope' not in R.orphaned(R.table(fp.root))


def test_a_job_whose_wrapper_is_gone_is_reaped_with_no_worker_scope_left(fp):
    fp.worker(pane=100, claude=200)
    fp.add(401, SYSTEMD, 'node', 'npm run shots', unit='swarm-test-ffff.scope')
    reaped, _ = sweep(fp)
    assert [r['unit'] for r in reaped] == ['swarm-test-ffff.scope'] and 200 in fp.pids()


@pytest.mark.parametrize('comm,cmd', [('claude', '/home/u/.npm-global/bin/claude --continue'),
                                      ('tmux: server', 'tmux new-session'), ('node', 'node /x/bin/codex.js')])
def test_an_agent_or_tmux_is_never_reaped_even_under_systemd(fp, comm, cmd):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(200, SYSTEMD, comm, cmd, unit=unit)
    fp.add(300, 200, 'node', 'node driver.mjs', unit=unit)
    fp.add(301, SYSTEMD, 'node', 'node vite', unit=unit)
    assert R.kept(R.table(fp.root)[200])
    assert sweep(fp) == ([], []) and fp.sent == []


def test_a_parent_that_cannot_be_read_keeps_the_scope(fp):
    fp.add(300, 999, 'node', 'node driver.mjs', unit='swarm-mn-1-x-bbbbbbbbbb.scope')
    assert R.orphaned(R.table(fp.root)) == {}


def test_a_zombie_is_no_member_and_no_parent(fp):
    a, b = fp.worker(pane=100)
    fp.add(200, 100, 'claude', 'claude', unit=b, state='Z')
    fp.add(300, 200, 'node', 'node driver.mjs', unit=b)
    assert R.orphaned(R.table(fp.root)) == {}       # its parent is gone from the table: unknown
    fp.add(300, SYSTEMD, 'node', 'node driver.mjs', unit=b)
    assert R.orphaned(R.table(fp.root)) == {b: [300]}


def test_processes_outside_the_slice_are_never_touched(fp):
    fp.add(300, SYSTEMD, 'node', 'node server.js')
    fp.add(301, SYSTEMD, 'node', 'node x', where='/user.slice/user-1.slice/user@1.service/app.slice/swarm-x.scope')
    assert sweep(fp) == ([], []) and fp.sent == []


# -- class 1: the state is read again right before each action ---------------------------------

def test_a_scope_that_gets_attached_after_the_first_read_is_not_killed(fp, monkeypatch):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'node', 'node driver.mjs', unit=unit)
    real, calls = R.table, []

    def table(proc):
        tab = real(proc)
        calls.append(1)
        if len(calls) == 1:      # after the sweep's read: an agent starts in the scope
            fp.add(200, 100, 'claude', 'claude', unit=unit)
            fp.add(100, 60, 'bash', 'bash -l', unit='swarm-mn-1-x-aaaaaaaaaaaa.scope')
        return tab
    monkeypatch.setattr(R, 'table', table)
    assert sweep(fp) == ([], []) and fp.sent == []
    assert len(calls) >= 2


def test_a_pid_that_was_reused_since_the_read_gets_no_signal(fp, monkeypatch):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'node', 'node driver.mjs', unit=unit)
    fp.add(301, SYSTEMD, 'node', 'node other.mjs', unit=unit)
    real = R.orphaned

    def orphaned(tab):
        out = real(tab)
        if 300 in fp.pids() and 300 in out.get(unit, []):
            fp.add(300, SYSTEMD, 'postgres', 'postgres', start=999)   # the pid now names another process
        return out
    monkeypatch.setattr(R, 'orphaned', orphaned)
    reaped, failed = sweep(fp)
    assert 300 not in [pid for pid, _ in fp.sent] and 300 in fp.pids()
    assert (301, signal.SIGTERM) in fp.sent and [r['unit'] for r in reaped] == [unit]


def test_a_scope_that_gets_attached_during_the_shutdown_gets_no_kill(fp):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'node', 'node driver.mjs', unit=unit)
    fp.deaf.add(300)

    def on_signal(pid, sig):
        if sig == signal.SIGTERM:
            fp.add(200, SYSTEMD, 'claude', 'claude', unit=unit)
    fp.on_signal = on_signal
    reaped, failed = sweep(fp, grace=0.4)
    assert reaped == [] and [r['left'] for r in failed] == [[200, 300]]
    assert signal.SIGKILL not in [s for _, s in fp.sent]


# -- class 3: reaped is the outcome, not the attempt -------------------------------------------

def test_a_process_that_ignores_term_gets_kill_after_the_configured_grace(fp, monkeypatch):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'node', 'node driver.mjs', unit=unit)
    fp.deaf.add(300)
    monkeypatch.setattr(R, 'GRACE', R.GRACE + 1.0)
    slept = []
    reaped, failed = R.sweep(fp.root, signal_fn=fp.kill, sleep=slept.append, env={})
    assert fp.sent == [(300, signal.SIGTERM), (300, signal.SIGKILL)]
    assert [r['unit'] for r in reaped] == [unit] and failed == []
    before_kill = sum(slept[:-1])
    assert R.GRACE <= before_kill < R.GRACE + 0.5


def test_a_child_started_during_the_shutdown_is_killed_too(fp):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'bash', 'bash drive.sh', unit=unit)

    def on_signal(pid, sig):
        if pid == 300 and sig == signal.SIGTERM:
            fp.add(310, SYSTEMD, 'node', 'node retry.mjs', unit=unit, start=500)
    fp.on_signal = on_signal
    reaped, failed = sweep(fp, grace=0.4)
    assert failed == [] and 310 not in fp.pids()
    assert [pid for pid, _ in reaped[0]['procs']] == [300, 310]


def test_a_scope_that_still_holds_a_process_is_failed_not_reaped(fp):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'node', 'node driver.mjs', unit=unit)
    fp.add(301, SYSTEMD, 'node', 'node stuck.mjs', unit=unit)
    fp.immortal.add(301)
    reaped, failed = sweep(fp, grace=0.4)
    assert reaped == [] and [(r['unit'], r['left']) for r in failed] == [(unit, [301])]
    # the next pass tries again, and reports it once the process is gone
    fp.immortal.clear()
    reaped, failed = sweep(fp, grace=0.4)
    assert [r['unit'] for r in reaped] == [unit] and failed == []


def test_two_dead_workers_are_reaped_by_their_own_scope(fp):
    """Class 4: the key is the scope unit, which carries the repo code and a random part."""
    u1, u2 = 'swarm-mn-7-x-bbbbbbbbbb.scope', 'swarm-swarm-7-x-cccccccccc.scope'
    fp.add(300, SYSTEMD, 'node', 'node a.mjs', unit=u1)
    fp.add(301, SYSTEMD, 'node', 'node b.mjs', unit=u2)
    fp.immortal.add(301)
    reaped, failed = sweep(fp, grace=0.4)
    assert [r['unit'] for r in reaped] == [u1] and [r['unit'] for r in failed] == [u2]


def test_the_sweep_never_signals_its_own_process(fp, monkeypatch):
    unit = 'swarm-mn-1-x-bbbbbbbbbb.scope'
    fp.add(300, SYSTEMD, 'python', 'python -m tangentswarm.watchdog --once', unit=unit)
    monkeypatch.setattr(R.os, 'getpid', lambda: 300)
    sweep(fp, grace=0.4)
    assert fp.sent == []


def test_describe_names_the_unit_and_the_commands():
    line = R.describe(dict(unit='swarm-avo-1.scope', procs=[(n, f'node d{n}.mjs') for n in range(7)], left=[]))
    assert line.startswith('swarm-avo-1.scope: 7 process(es): pid 0 (node d0.mjs)') and line.endswith('and 2 more')


# -- the watchdog pass and the brief rule ------------------------------------------------------

def rig(sweep_fn, dry=False):
    from tangentswarm import watchdog as WD
    return WD.Watchdog(g={'gql': lambda q, **v: {}}, dry=dry, scope_sweep=sweep_fn, out=lambda line: None,
                       panes=type('P', (), {'latest': {}, 'once': lambda s, prs, now: []})())


def test_the_watchdog_records_a_reap_only_for_a_scope_with_nothing_left(monkeypatch):
    from tangentswarm import alerts
    rows = []
    monkeypatch.setattr(alerts, 'record', lambda kind, text, **kw: rows.append((kind, text, kw.get('key'))))
    ok = dict(unit='swarm-avo-1.scope', procs=[(300, 'node driver.mjs')], left=[])
    bad = dict(unit='swarm-avo-2.scope', procs=[(301, 'node stuck.mjs')], left=[301])
    lines = rig(lambda dry=False: ([ok], [bad])).reap_pass()
    assert [k for _, _, k in rows] == ['reap:swarm-avo-1.scope'] and rows[0][0] == 'reap'
    assert lines[0].startswith('reaped swarm-avo-1.scope') and 'node driver.mjs' in lines[0]
    assert lines[1].startswith('could not reap swarm-avo-2.scope') and '[301]' in lines[1]


def test_a_dry_watchdog_pass_only_names_what_it_would_reap(monkeypatch):
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'record', lambda *a, **k: pytest.fail('a dry pass records nothing'))
    seen = []
    ok = dict(unit='swarm-avo-1.scope', procs=[(300, 'node driver.mjs')], left=[])
    lines = rig(lambda dry=False: seen.append(dry) or ([ok], []), dry=True).reap_pass()
    assert seen == [True] and lines[0].startswith('would reap swarm-avo-1.scope')


def test_the_watchdog_runs_the_reap_pass_each_minute(monkeypatch):
    from tangentswarm import boardcache, watchdog as WD
    calls = []
    w = rig(lambda dry=False: calls.append(1) or ([], []))
    monkeypatch.setattr(boardcache, 'snapshot', lambda gql, age: {})
    monkeypatch.setattr(WD.Watchdog, 'step', lambda self, name, fn, *a: fn(*a) if name == 'reap' else None)
    w.once(now=1000.0)
    w.once(now=1060.0)
    assert calls == [1, 1]


def test_every_brief_carries_the_driver_time_limit_rule(brief_path):
    from tangentswarm import launcher, launches
    from tangentswarm.gatechecks import DRIVER_RULE
    assert 'timeout -k' in DRIVER_RULE and 'test-slot' not in DRIVER_RULE   # a cloud worker has no test-slot
    assert DRIVER_RULE.isascii() and '\n' not in DRIVER_RULE
    assert DRIVER_RULE in launches.brief_line(brief_path)
    assert DRIVER_RULE in launcher.brief_text(64, 'T', 'b', 93)
