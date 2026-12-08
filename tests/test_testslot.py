"""test-slot (tangentswarm #405): the job ends with its command, a lease has a max, the
watchdog releases a stale lease, and the sanity check reports one. No network. The real-process
tests run with TEST_SLOT_NO_SCOPE (no systemd) under the test HOME, never the host's slots."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tangentswarm import sanity, testslot, watchdog

T0 = 1_000_000.0


def wait_dead(pid, limit=5.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not testslot.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def fallback(monkeypatch):
    """Run test-slot jobs without a systemd scope (the /proc fallback)."""
    monkeypatch.setenv('TEST_SLOT_NO_SCOPE', '1')
    monkeypatch.setenv('TEST_SLOTS', '1')
    monkeypatch.delenv('TMUX_PANE', raising=False)
    return testslot.slot_dir()


DAEMON = """
import os, sys, time
if os.fork():
    sys.exit(0)
os.setsid()
if os.fork():
    os._exit(0)
for fd in (0, 1, 2):
    os.close(fd)
with open(sys.argv[1], 'w') as f:
    f.write(str(os.getpid()))
time.sleep(60)
"""


def test_finished_command_kills_its_daemonized_children(fallback, tmp_path):
    # rule 1: a dev server that daemonized out of the job's tree dies when the command ends
    pidfile = tmp_path / 'daemon.pid'
    script = tmp_path / 'daemon.py'
    script.write_text(DAEMON)
    code = f"import subprocess, sys, time, pathlib\n" \
           f"subprocess.run([sys.executable, {str(script)!r}, {str(pidfile)!r}])\n" \
           f"p = pathlib.Path({str(pidfile)!r})\n" \
           f"end = time.time() + 5\n" \
           f"while not p.exists() and time.time() < end: time.sleep(0.02)\n"
    assert testslot.main([sys.executable, '-c', code]) == 0
    pid = int(pidfile.read_text())
    try:
        assert wait_dead(pid), f"daemonized child {pid} still runs after test-slot returned"
    finally:
        if testslot.pid_alive(pid):
            os.kill(pid, 9)
    assert testslot.held_slots(fallback) == set()
    assert list(fallback.glob('slot-*.lease')) == []


def test_max_runtime_kills_the_job_and_releases_the_slot(fallback, monkeypatch, capsys):
    # rule 2: at the max the job is killed, the slot is free and the worker is told on stderr
    monkeypatch.setenv('TEST_SLOT_MAX_SECONDS', '1')
    start = time.monotonic()
    rc = testslot.main(['sleep', '60'])
    elapsed = time.monotonic() - start
    assert rc == testslot.EXPIRED
    assert elapsed < 30
    err = capsys.readouterr().err
    assert f"max of {testslot.max_seconds()} s" in err and 'released the slot' in err
    assert testslot.held_slots(fallback) == set()
    assert list(fallback.glob('slot-*.lease')) == []


def test_bad_max_is_refused(fallback, monkeypatch):
    monkeypatch.setenv('TEST_SLOT_MAX_SECONDS', '0')
    assert testslot.main(['true']) == 2


def test_lease_records_owner_and_max_while_held(fallback, monkeypatch):
    monkeypatch.setenv('TMUX_PANE', '%77')
    monkeypatch.setenv('TEST_SLOT_MAX_SECONDS', '123')
    seen = {}

    def run(command, env, fd, memtext, mem, unit, use_scope, max_s):
        seen['rows'] = testslot.leases(fallback)
        seen['unit'], seen['max'], seen['tag'] = unit, max_s, env.get(testslot.TAG)
        return 0, False, False

    assert testslot.main(['true'], run=run) == 0
    [lease] = seen['rows']
    assert lease['held'] and lease['pane'] == '%77' and lease['unit'] == seen['unit']
    assert lease['max'] == seen['max'] == testslot.max_seconds({'TEST_SLOT_MAX_SECONDS': '123'})
    assert lease['pid'] == os.getpid() and lease['cmd'] == 'true'
    assert list(fallback.glob('slot-*.lease')) == []  # dropped at the end
    assert testslot.held_slots(fallback) == set()


def test_failed_run_drops_lease_and_releases_slot(fallback):
    # class 3: a job that fails leaves no lease behind and the slot free
    def run(*a):
        raise RuntimeError('boom')

    with pytest.raises(RuntimeError):
        testslot.main(['true'], run=run)
    assert list(fallback.glob('slot-*.lease')) == []
    assert testslot.held_slots(fallback) == set()


def test_run_capped_kills_job_after_normal_exit(monkeypatch):
    calls = []
    status, oom, expired = testslot.run_capped(['true'], dict(os.environ), os.open(os.devnull, os.O_RDONLY),
                                               '2G', 2 << 30, 'swarm-test-x', False, 30,
                                               kill=lambda unit, scope, env=None: calls.append((unit, scope)))
    assert (status, oom, expired) == (0, False, False)
    assert calls == [('swarm-test-x', False)]


def test_kill_job_stops_the_scope_and_tagged_processes(tmp_path):
    proc = tmp_path / 'proc'
    for pid, env in ((11, b'A=1\0TEST_SLOT_LEASE=u1\0'), (12, b'TEST_SLOT_LEASE=u2\0'), (13, b'TEST_SLOT_LEASE=u1')):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / 'environ').write_bytes(env)
    ran, sent = [], []

    def run(argv, **kw):
        ran.append(argv)

    def signal_fn(pid, sig):
        sent.append((pid, sig))
        import shutil
        shutil.rmtree(proc / str(pid), ignore_errors=True)

    pids = testslot.kill_job('u1', True, proc=proc, run=run, signal_fn=signal_fn, sleep=lambda s: None)
    assert sorted(pids) == [11, 13]
    assert ran == [['systemctl', '--user', 'stop', 'u1.scope']]
    assert sorted(p for p, _ in sent) == [11, 13]  # u2 is another job: left alone


def test_kill_job_without_scope_does_not_call_systemctl(tmp_path):
    ran = []
    testslot.kill_job('u1', False, proc=tmp_path, run=lambda argv, **kw: ran.append(argv), sleep=lambda s: None)
    assert ran == []


def test_live_panes():
    def fake(rc, out='', err=''):
        return lambda argv, **kw: subprocess.CompletedProcess(argv, rc, out, err)
    assert testslot.live_panes(fake(0, '%1\n%2\n')) == {'%1', '%2'}
    assert testslot.live_panes(fake(1, err='no server running on /tmp/tmux-1/default')) == set()
    assert testslot.live_panes(fake(1, err='something else')) is None


def test_held_slots_reads_proc_locks(tmp_path):
    (tmp_path / 'slot-0.lock').write_text('')
    (tmp_path / 'slot-1.lock').write_text('')
    keys = testslot.lock_keys(tmp_path)
    locks = f"1: FLOCK  ADVISORY  WRITE 4242 {keys[1]} 0 EOF\n2: FLOCK  ADVISORY  WRITE 4243 ff:ff:1 0 EOF\n"
    assert testslot.held_slots(tmp_path, locks) == {1}


def test_drop_lease_keeps_a_newer_lease(tmp_path):
    # class 5: a late drop from an old job does not remove the next job's lease
    testslot.write_lease(tmp_path, dict(slot=0, unit='new', started=T0, max=60))
    testslot.drop_lease(tmp_path, 0, 'old')
    assert json.loads(testslot.lease_path(tmp_path, 0).read_text())['unit'] == 'new'
    testslot.drop_lease(tmp_path, 0, 'new')
    assert not testslot.lease_path(tmp_path, 0).exists()


def lease(slot=0, unit='u0', pane='%5', age=100, max_s=60, pid=4242):
    return dict(slot=slot, unit=unit, pane=pane, pid=pid, scope=True, started=T0 - age, max=max_s,
                cmd='npm run shots', cwd='/w/x')


def test_sweep_waits_for_the_write_lock(tmp_path):
    # class 2: a lease write that comes during the sweep waits for it, and survives it
    testslot.write_lease(tmp_path, lease())
    held = {0}
    writer = {}

    def kill(unit, scope):
        def write():
            testslot.write_lease(tmp_path, lease(unit='next', age=0))
            writer['done'] = time.monotonic()
        writer['t'] = threading.Thread(target=write)
        writer['t'].start()
        time.sleep(0.2)
        assert 'done' not in writer  # blocked on leases.lock
        held.discard(0)

    released, failed = testslot.sweep(T0, tmp_path, panes=set(), held=lambda c: set(held), kill=kill,
                                      alive=lambda p: False, sleep=lambda s: None)
    writer['t'].join(5)
    assert [l['unit'] for l in released] == ['u0'] and failed == []
    assert json.loads(testslot.lease_path(tmp_path, 0).read_text())['unit'] == 'next'


def test_sweep_terms_only_a_live_test_slot_wrapper(tmp_path):
    testslot.write_lease(tmp_path, lease())
    held, sent = {0}, []

    def kill(unit, scope):
        held.discard(0)

    testslot.sweep(T0, tmp_path, panes=set(), held=lambda c: set(held), kill=kill, alive=lambda p: True,
                   wrapper=lambda p: False, signal_fn=lambda p, s: sent.append(p), sleep=lambda s: None)
    assert sent == []  # pid 4242 was reused by another process
    testslot.write_lease(tmp_path, lease())
    held.add(0)
    testslot.sweep(T0, tmp_path, panes=set(), held=lambda c: set(held), kill=kill, alive=lambda p: True,
                   wrapper=lambda p: True, signal_fn=lambda p, s: sent.append(p), sleep=lambda s: None)
    assert sent == [4242]


@pytest.mark.parametrize('row,panes,want', [
    (lease(age=100, max_s=60), {'%5'}, ['longer than its max of 1 min']),
    (lease(age=10, max_s=60), set(), ['but its owner pane is gone']),
    (lease(age=100, max_s=60), set(), ['longer than its max of 1 min', 'and its owner pane is gone']),
    (lease(age=10, max_s=60), {'%5'}, None),
])
def test_findings_rules(tmp_path, row, panes, want):
    testslot.write_lease(tmp_path, row)
    got = testslot.findings(T0, tmp_path, panes=panes, held={0})
    assert ([why for _, why in got] or [None]) == [want]


def test_findings_skip_a_free_slot_and_raise_on_unknown_panes(tmp_path, monkeypatch):
    testslot.write_lease(tmp_path, lease())
    assert testslot.findings(T0, tmp_path, panes=set(), held=set()) == []
    monkeypatch.setattr(testslot, 'live_panes', lambda run=None: None)
    with pytest.raises(RuntimeError):
        testslot.findings(T0, tmp_path, held={0})


def test_sanity_gather_reports_and_keeps_on_unread(monkeypatch):
    row = dict(lease(), held=True)
    monkeypatch.setattr(sanity, 'check', lambda *a, **k: [])
    monkeypatch.setattr(sanity, 'cards_from_snap', lambda snap: [])
    monkeypatch.setattr(sanity.board, 'BOARDS', sanity.board.BOARDS[:1])
    monkeypatch.setattr(sanity, 'needs_input_seen', lambda *a, **k: set())
    found = sanity.gather({'gql': None}, {}, T0, claudes=[], units=[], parked=[], menus=[], failed={},
                          testslots=[(row, ['longer than its max of 1 min'])])
    assert [(f['rule'], f['key']) for f in found] == [('test-slot', 'test-slot:slot-0:u0')]
    assert 'tmux pane %5' in found[0]['text']

    def boom(now=None):
        raise RuntimeError('tmux list-panes failed')
    monkeypatch.setattr(testslot, 'findings', boom)
    failed = {}
    assert sanity.gather({'gql': None}, {}, T0, claudes=[], units=[], parked=[], menus=[], failed=failed) == []
    assert sanity.SLOTS in failed


def watch(sweep, dry=False):
    woke, filed = [], []
    w = watchdog.Watchdog(g={}, dry=dry, st={}, panes=object(), alert=lambda *a, **k: None,
                          wake=lambda what, key, **k: woke.append(key),
                          incident=lambda key, *a, **k: filed.append(key), slot_sweep=sweep)
    return w, woke, filed


def test_watchdog_slot_pass_tells_once_per_released_lease():
    released = dict(lease(), held=True)
    stuck = dict(lease(slot=1, unit='u1'), held=True)
    w, woke, filed = watch(lambda now, dry=False: ([released], [stuck]))
    lines = w.slot_pass(T0)
    assert woke == filed == ['test-slot:u0']  # the failed release records nothing
    assert any(l.startswith('released test slot 0') for l in lines)
    assert any(l.startswith('could not release test slot 1') for l in lines)


def test_watchdog_slot_pass_dry_run_acts_on_nothing():
    calls = []

    def sweep(now, dry=False):
        calls.append(dry)
        return [dict(lease(), held=True)], []
    w, woke, filed = watch(sweep, dry=True)
    assert w.slot_pass(T0)[0].startswith('would release test slot 0')
    assert calls == [True] and woke == filed == []


def test_bin_shim_runs_the_module():
    shim = Path(__file__).resolve().parent.parent / 'bin' / 'test-slot'
    assert os.access(shim, os.X_OK)
    assert '-m tangentswarm.testslot' in shim.read_text()


TERM_SPAWNS = """
import os, signal, subprocess, sys, time
def on_term(*a):
    p = subprocess.Popen(['sleep', '60'], start_new_session=True)
    open(sys.argv[1], 'w').write(str(p.pid))
    os._exit(0)
signal.signal(signal.SIGTERM, on_term)
open(sys.argv[2], 'w').write('up')
time.sleep(60)
"""


def test_finished_command_kills_a_child_started_by_a_term_handler(fallback, tmp_path):
    # Codex on PR #417: a TERM handler that starts a detached child during cleanup
    pidfile, up, script = tmp_path / 'late.pid', tmp_path / 'up', tmp_path / 'term.py'
    script.write_text(TERM_SPAWNS)
    code = f"import subprocess, sys, time, pathlib\n" \
           f"subprocess.Popen([sys.executable, {str(script)!r}, {str(pidfile)!r}, {str(up)!r}], start_new_session=True)\n" \
           f"end = time.time() + 5\n" \
           f"while not pathlib.Path({str(up)!r}).exists() and time.time() < end: time.sleep(0.02)\n"
    assert testslot.main([sys.executable, '-c', code]) == 0
    assert pidfile.exists(), 'the TERM handler did not run'
    pid = int(pidfile.read_text())
    try:
        assert wait_dead(pid), f"child {pid} started during cleanup still runs"
    finally:
        if testslot.pid_alive(pid):
            os.kill(pid, 9)


def test_kill_job_rescans_for_processes_started_during_shutdown(tmp_path):
    import shutil
    proc = tmp_path / 'proc'

    def spawn(pid):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / 'environ').write_bytes(b'TEST_SLOT_LEASE=u1\0')

    spawn(11)
    sent = []

    def signal_fn(pid, sig):
        sent.append((pid, sig))
        if pid == 11 and sig == testslot.signal.SIGTERM:
            spawn(14)  # its TERM handler starts a new tagged child
        shutil.rmtree(proc / str(pid), ignore_errors=True)

    assert testslot.kill_job('u1', False, proc=proc, signal_fn=signal_fn, sleep=lambda s: None) == [11, 14]
    assert (14, testslot.signal.SIGTERM) in sent


def test_kill_job_kills_a_child_that_ignores_term(tmp_path):
    proc = tmp_path / 'proc'
    (proc / '11').mkdir(parents=True)
    (proc / '11' / 'environ').write_bytes(b'TEST_SLOT_LEASE=u1\0')
    sent = []

    def signal_fn(pid, sig):
        sent.append(sig)
        if sig == testslot.signal.SIGKILL:
            import shutil
            shutil.rmtree(proc / str(pid))

    testslot.kill_job('u1', False, proc=proc, signal_fn=signal_fn, sleep=lambda s: None, grace=0.3)
    assert sent == [testslot.signal.SIGTERM, testslot.signal.SIGKILL]


def test_sweep_lets_a_live_wrapper_drop_its_lease_and_unlock(tmp_path):
    # Codex on PR #417: the wrapper drops its lease (under leases.lock) before it unlocks its slot
    testslot.write_lease(tmp_path, lease())
    held, threads = {0}, []

    def wrapper_cleanup():
        testslot.drop_lease(tmp_path, 0, 'u0')  # blocks while the sweep holds leases.lock
        held.discard(0)

    def kill(unit, scope):
        t = threading.Thread(target=wrapper_cleanup)
        t.start()
        threads.append(t)

    released, failed = testslot.sweep(T0, tmp_path, panes=set(), held=lambda c: set(held), kill=kill,
                                      alive=lambda p: False, sleep=time.sleep, settle=3.0)
    threads[0].join(5)
    assert [l['unit'] for l in released] == ['u0'] and failed == []
    assert not testslot.lease_path(tmp_path, 0).exists()


def test_sweep_counts_a_slot_taken_by_the_next_job_as_released(tmp_path):
    # the slot is held again, but by a newer lease: the old one is released, the new one stays
    testslot.write_lease(tmp_path, lease())

    def kill(unit, scope):
        def next_job():
            testslot.write_lease(tmp_path, lease(unit='next', age=0))
        threading.Thread(target=next_job).start()

    released, failed = testslot.sweep(T0, tmp_path, panes=set(), held=lambda c: {0}, kill=kill,
                                      alive=lambda p: False, sleep=time.sleep, settle=3.0)
    assert [l['unit'] for l in released] == ['u0'] and failed == []
    assert json.loads(testslot.lease_path(tmp_path, 0).read_text())['unit'] == 'next'


def test_failed_release_keeps_the_lease_for_the_next_pass(tmp_path):
    # class 3: the wrapper dropped its lease, but a process still holds the slot
    testslot.write_lease(tmp_path, lease())

    def kill(unit, scope):
        threading.Thread(target=lambda: testslot.drop_lease(tmp_path, 0, 'u0')).start()

    released, failed = testslot.sweep(T0, tmp_path, panes=set(), held=lambda c: {0}, kill=kill,
                                      alive=lambda p: False, sleep=time.sleep, settle=0.6)
    assert released == [] and [l['unit'] for l in failed] == ['u0']
    kept = json.loads(testslot.lease_path(tmp_path, 0).read_text())
    assert kept['unit'] == 'u0' and 'held' not in kept
