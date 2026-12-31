"""tangentswarm #803: test-slot runs Staging jobs in their own slice, at normal priority, with
more vitest workers and a Staging-only slot; worker jobs stay as they were.

Edge cases (AGENTS.md classes):
  1 failure and rollback (class 6): a Staging job that fails in the Staging slot releases its
    lock and its lease (test_a_failed_job_in_the_staging_slot_releases_it).
  2 stale state (class 1): a hold that wants 2 slots and holds 1 still makes a worker yield
    (test_a_hold_that_wants_two_slots_*); the hold count is read on every pass.
  3 legacy state: a hold file written before #803 has no 'want' and wants 1
    (test_a_legacy_hold_file_wants_one_slot).
  4 concurrent callers: two worker jobs never run together, also with the Staging slot free
    (test_a_worker_never_takes_the_staging_slot).
"""
import fcntl
import json
import os
import time

import pytest

from tangentswarm import testslot


@pytest.fixture
def cache(monkeypatch):
    monkeypatch.setenv('TEST_SLOT_NO_SCOPE', '1')
    monkeypatch.setenv('TEST_SLOTS', '1')
    monkeypatch.setenv(testslot.STAGING_SLOTS_ENV, '1')
    monkeypatch.delenv('TMUX_PANE', raising=False)
    monkeypatch.delenv(testslot.PRIORITY_ENV, raising=False)
    monkeypatch.delenv(testslot.HOLD_ENV, raising=False)
    off = testslot.Path.home() / testslot.SERIAL_OFF  # the serial mode (#1025) has one job: tests/test_serial_deploy.py
    off.parent.mkdir(parents=True, exist_ok=True)
    off.write_text('')
    c = testslot.slot_dir()
    c.mkdir(parents=True, exist_ok=True)
    return c


def hold_slot(cache, slot=0):
    f = open(cache / f'slot-{slot}.lock', 'a')
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def free(f):
    fcntl.flock(f, fcntl.LOCK_UN)
    f.close()


# -- the slice, priority and limits of a job --------------------------------------------------

def test_job_profile_worker_and_staging():
    sl, prefix, weights = testslot.job_profile({})
    assert sl == testslot.SLICE and prefix[:3] == ['nice', '-n', '10'] and 'CPUWeight=20' in weights
    sl, prefix, weights = testslot.job_profile({testslot.PRIORITY_ENV: 'high'})
    assert sl == testslot.STAGING_SLICE != testslot.SLICE and prefix == [] and weights == []


class FakePopen:
    seen = []

    def __init__(self, argv, env=None, pass_fds=()):
        FakePopen.seen.append((argv, env))
        self.pid = 0

    def wait(self, timeout=None):
        return 0

    def send_signal(self, sig):
        pass


@pytest.mark.parametrize('staging', [False, True])
def test_run_capped_puts_the_job_in_its_slice(monkeypatch, staging):
    """The scope argv: a Staging job in the Staging slice with no nice and no low weight; a
    worker job in the worker slice with nice 10 and weight 20. The cap is the one passed."""
    FakePopen.seen = []
    monkeypatch.setattr(testslot.subprocess, 'Popen', FakePopen)
    env = {'PATH': os.environ['PATH'], 'VITEST_MAX_WORKERS': '4'}
    if staging:
        env[testslot.PRIORITY_ENV] = 'high'
    cap = '3G' if staging else '2G'
    testslot.run_capped(['true'], env, 0, cap, testslot.parse_size(cap), 'swarm-test-x', True, 60,
                        kill=lambda *a, **k: None)
    [(argv, got_env)] = FakePopen.seen
    assert f'--slice={testslot.STAGING_SLICE if staging else testslot.SLICE}' in argv
    assert f'MemoryMax={cap}' in argv
    inner = argv[argv.index('--') + 1:]
    if staging:
        assert inner == ['true'] and 'CPUWeight=20' not in argv
        assert got_env['VITEST_MAX_WORKERS'] == '4'  # the Staging caller's own value
    else:
        assert inner[:3] == ['nice', '-n', '10'] and 'CPUWeight=20' in argv and 'IOWeight=20' in argv
        assert got_env['VITEST_MAX_WORKERS'] == got_env['VITEST_MAX_THREADS'] == '1'


@pytest.mark.parametrize('n', [2, 3])
def test_a_staging_vitest_gets_its_workers_and_file_parallelism(n):
    env = {testslot.PRIORITY_ENV: 'high', 'VITEST_MAX_WORKERS': str(n)}
    w = testslot.vitest_workers(env)
    assert w == n
    cmd = testslot.vitest_limits(['npx', 'vitest', 'run', 'a.test.ts'], w)
    assert f'--maxWorkers={n}' in cmd and '--no-file-parallelism' not in cmd


def test_a_worker_vitest_keeps_one_worker_whatever_its_env():
    env = {'VITEST_MAX_WORKERS': '4'}
    assert testslot.vitest_workers(env) == 1
    cmd = testslot.vitest_limits(['npx', 'vitest', 'run'], testslot.vitest_workers(env))
    assert '--maxWorkers=1' in cmd and '--no-file-parallelism' in cmd


# -- the Staging slot -------------------------------------------------------------------------

def leases_of(cache, unit):
    return [l['slot'] for l in testslot.leases(cache) if l['unit'] == unit]


def test_staging_takes_the_shared_slot_first(cache, monkeypatch):
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    monkeypatch.setattr(testslot.time, 'sleep', lambda s: pytest.fail('waited'))
    seen = []

    def run(command, env, fd, memtext, mem, unit, use_scope, max_s):
        seen.append(leases_of(cache, unit))
        return 0, False, False
    assert testslot.main(['true'], run=run) == 0
    assert seen == [[0]]


def test_staging_takes_the_staging_slot_while_the_shared_one_is_held(cache, monkeypatch):
    """Two Staging groups at once: the second one runs in the Staging slot, with no wait."""
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    monkeypatch.setattr(testslot.time, 'sleep', lambda s: pytest.fail('waited'))
    lock = hold_slot(cache, 0)
    try:
        seen = []

        def run(command, env, fd, memtext, mem, unit, use_scope, max_s):
            seen.append(leases_of(cache, unit))
            return 0, False, False
        assert testslot.main(['true'], run=run) == 0
        assert seen == [[int(os.environ['TEST_SLOTS'])]]
    finally:
        free(lock)


class Waited(Exception):
    pass


def test_a_worker_never_takes_the_staging_slot(cache, monkeypatch):
    """Edge case 4: the shared slot is held and the Staging slot is free: a worker waits."""
    lock = hold_slot(cache, 0)
    try:
        def sleep(s):
            raise Waited()
        monkeypatch.setattr(testslot.time, 'sleep', sleep)
        with pytest.raises(Waited):
            testslot.main(['true'], run=lambda *a: pytest.fail('ran'))
        assert testslot.held_slots(cache) == {0}
    finally:
        free(lock)


def test_no_staging_slots_means_one_pool(cache, monkeypatch):
    monkeypatch.setenv(testslot.STAGING_SLOTS_ENV, '0')
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    lock = hold_slot(cache, 0)
    try:
        monkeypatch.setattr(testslot.time, 'sleep', lambda s: (_ for _ in ()).throw(Waited()))
        with pytest.raises(Waited):
            testslot.main(['true'], run=lambda *a: pytest.fail('ran'))
    finally:
        free(lock)


@pytest.mark.parametrize('value', ['-1', 'x'])
def test_a_bad_staging_slot_count_is_refused(cache, monkeypatch, value):
    monkeypatch.setenv(testslot.STAGING_SLOTS_ENV, value)
    assert testslot.main(['true'], run=lambda *a: pytest.fail('ran')) == 2


def test_a_failed_job_in_the_staging_slot_releases_it(cache, monkeypatch):
    """Edge case 1 (class 6): the job fails after it took the Staging slot."""
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    lock = hold_slot(cache, 0)
    try:
        def run(*a):
            raise RuntimeError('boom')
        with pytest.raises(RuntimeError):
            testslot.main(['true'], run=run)
        assert testslot.held_slots(cache) == {0}
        assert list(cache.glob('slot-*.lease')) == []
    finally:
        free(lock)


# -- a hold that wants more than one slot -----------------------------------------------------

def test_a_hold_that_wants_two_slots_waits_until_both_are_covered(cache):
    with testslot.priority_hold(cache, want=2) as h:
        assert json.loads(testslot.priority_path(cache, h).read_text())['want'] == 2
        assert testslot.waiting_holds(cache, []) == [h, h]
        one = [dict(slot=0, held=True, hold=h)]
        assert testslot.waiting_holds(cache, one) == [h]
        two = one + [dict(slot=1, held=True, hold=h)]
        assert testslot.waiting_holds(cache, two) == []


def test_a_legacy_hold_file_wants_one_slot(cache):
    """Edge case 3: a hold file written before #803 has no 'want'."""
    with testslot.priority_hold(cache) as h:
        p = testslot.priority_path(cache, h)
        d = json.loads(p.read_text())
        d.pop('want')
        with open(p, 'r+') as f:  # rewrite in place: the holder keeps its lock on this inode
            f.truncate(0)
            f.write(json.dumps(d))
        assert testslot.hold_want(cache, h) == 1
        assert testslot.waiting_holds(cache, [dict(slot=0, held=True, hold=h)]) == []


def test_a_hold_that_wants_two_slots_keeps_the_shared_slot_from_a_worker(cache, monkeypatch):
    """Edge case 2 (class 1): one Staging group runs in the Staging slot and the next is about to
    start; the hold wants 2 and is covered once, so a worker does not take the free shared slot
    between them."""
    with testslot.priority_hold(cache, want=2) as h:
        lock = hold_slot(cache, 1)
        try:
            testslot.write_lease(cache, dict(slot=1, unit='u1', pid=os.getpid(), hold=h,
                                             priority=True, started=time.time(), max=60))
            monkeypatch.setattr(testslot.time, 'sleep', lambda s: (_ for _ in ()).throw(Waited()))
            with pytest.raises(Waited):
                testslot.main(['true'], run=lambda *a: pytest.fail('ran'))
        finally:
            free(lock)
