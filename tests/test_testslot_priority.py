"""tangentswarm #738: Merging priority, holds across runs, and wait diagnostics of test-slot."""
import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tangentswarm import testslot

SHIM = Path(__file__).resolve().parent.parent / 'bin' / 'test-slot'


@pytest.fixture
def fallback(monkeypatch):
    """Run test-slot jobs without a systemd scope (the /proc fallback), with one slot."""
    monkeypatch.setenv('TEST_SLOT_NO_SCOPE', '1')
    monkeypatch.setenv('TEST_SLOTS', '1')
    monkeypatch.setenv(testslot.STAGING_SLOTS_ENV, '0')  # #803: one pool; Staging slots: test_staging_slice.py
    monkeypatch.delenv('TMUX_PANE', raising=False)
    monkeypatch.delenv(testslot.PRIORITY_ENV, raising=False)
    monkeypatch.delenv(testslot.HOLD_ENV, raising=False)
    cache = testslot.slot_dir()
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def hold_slot(cache, slot=0):
    f = open(cache / f'slot-{slot}.lock', 'a')
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def free(f):
    fcntl.flock(f, fcntl.LOCK_UN)
    f.close()


def wait_for(pred, limit=20.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def slots_only():
    """The serial mode off (#1025): the slot counts decide how many jobs run."""
    off = Path.home() / testslot.SERIAL_OFF
    off.parent.mkdir(parents=True, exist_ok=True)
    off.write_text('')


def no_priority_files(cache):
    return list(cache.glob('priority-*')) + list(cache.glob('.priority-*')) == []


# -- the priority hold ------------------------------------------------------------------------

def test_a_live_hold_is_seen_and_its_file_goes_on_exit(fallback):
    with testslot.priority_hold(fallback, cmd='staging') as hold:
        assert testslot.live_holds(fallback) == [hold]
        assert json.loads(testslot.priority_path(fallback, hold).read_text())['pid'] == os.getpid()
    assert testslot.live_holds(fallback) == []
    assert no_priority_files(fallback)


def test_a_crashed_holder_leaves_no_live_hold(fallback):
    """Edge case 3 (state left by a dead holder): an unlocked hold file, and an unlocked temp
    file of a holder that died before the rename, are removed by the next reader."""
    testslot.priority_path(fallback, 'dead').write_text('{}')
    tmp = fallback / '.priority-dead2.tmp'
    tmp.write_text('{}')
    past = time.time() - testslot.STALE_TMP - 1
    os.utime(tmp, (past, past))
    assert testslot.live_holds(fallback) == []
    assert no_priority_files(fallback)


def test_a_young_temp_file_is_left_alone(fallback):
    """Edge case 4: a holder between its open and its flock has an unlocked temp file; a
    reader must not remove it, or the holder's rename fails."""
    tmp = fallback / '.priority-young.tmp'
    tmp.write_text('')
    assert testslot.live_holds(fallback) == [] and tmp.exists()


def test_a_crashed_holder_process_frees_its_hold(fallback, tmp_path):
    """A holder killed with SIGKILL runs no cleanup; its lock goes with it."""
    code = ("import sys, time\nfrom tangentswarm import testslot\n"
            "with testslot.priority_hold():\n    print('up', flush=True)\n    time.sleep(60)\n")
    p = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True,
                         env=dict(os.environ, PYTHONPATH=str(SHIM.parent.parent)))
    try:
        assert p.stdout.readline().strip() == 'up'
        assert len(testslot.live_holds(fallback)) == 1
    finally:
        p.kill()
        p.wait()
    assert testslot.live_holds(fallback) == []
    assert no_priority_files(fallback)


def test_a_failed_rename_leaves_no_hold_file(fallback, monkeypatch):
    """Edge case 1: the hold could not be published; no temp file and no lock stay."""
    def boom(a, b):
        raise OSError('disk full')
    with monkeypatch.context() as m:
        m.setattr(testslot.os, 'replace', boom)
        with pytest.raises(OSError):
            with testslot.priority_hold(fallback):
                pass
    assert no_priority_files(fallback)


def test_a_hold_covered_by_a_held_lease_does_not_wait(monkeypatch):
    rows = [dict(slot=0, held=True, hold='h1'), dict(slot=1, held=False, hold='h2')]
    monkeypatch.setattr(testslot, 'live_holds', lambda cache: ['h1', 'h2', 'h3'])
    assert testslot.waiting_holds('/nowhere', rows) == ['h2', 'h3']


# -- acquire: a normal waiter leaves slots for the priority waiters ---------------------------

@pytest.mark.parametrize('slots,held,reserve,want', [
    (1, [], 0, 0),          # no Staging waits: the free slot is taken
    (1, [], 1, None),       # Staging waits: the one free slot is left for it
    (2, [], 1, 0),          # two free, one Staging waiter: take one, leave one
    (2, [0], 1, None),      # one free, one Staging waiter: leave it
    (2, [0], 0, 1),         # one free, nobody waits: take it
    (2, [0, 1], 0, None),   # all held
])
def test_acquire_reserves_slots_for_priority(fallback, slots_only, slots, held, reserve, want):
    locks = [hold_slot(fallback, s) for s in held]
    try:
        got = testslot.acquire(fallback, slots, reserve)
        assert (got[0] if got else None) == want
        if got:
            free(got[1])
        # the extra locks taken to count free slots were given back
        assert testslot.held_slots(fallback) == set(held)
    finally:
        for f in locks:
            free(f)


# -- main -------------------------------------------------------------------------------------

def test_a_normal_job_yields_to_a_live_hold_and_runs_after_it(fallback, monkeypatch):
    """The slot is free, but a Staging hold waits: the normal job waits; when the hold ends it
    runs (edge case 2: the hold is read again on every pass)."""
    ran = []
    with testslot.priority_hold(fallback) as hold:
        calls = []

        def sleep(s):
            calls.append(s)
            if len(calls) == 3:
                testslot.priority_path(fallback, hold).unlink()  # the Staging caller is done
        monkeypatch.setattr(testslot.time, 'sleep', sleep)
        assert testslot.main(['true'], run=lambda *a: ran.append(1) or (0, False, False)) == 0
    assert len(calls) == 3 and ran == [1]


def test_a_priority_job_takes_the_slot_despite_other_holds(fallback, monkeypatch):
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    seen = {}

    def run(command, env, fd, memtext, mem, unit, use_scope, max_s):
        seen['rows'] = testslot.leases(fallback)
        return 0, False, False

    with testslot.priority_hold(fallback):
        assert testslot.main(['true'], run=run) == 0
    [lease] = seen['rows']
    assert lease['priority'] is True and lease['hold'] is None and lease['waited'] >= 0


def test_a_waiting_priority_job_keeps_its_own_hold_and_drops_it(fallback, monkeypatch):
    """While it waits it keeps a hold; once it has the slot the hold is gone."""
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    lock = hold_slot(fallback)
    seen = {}

    def sleep(s):
        seen.setdefault('holds', testslot.live_holds(fallback))
        if lock and not lock.closed:
            free(lock)
    monkeypatch.setattr(testslot.time, 'sleep', sleep)

    def run(*a):
        seen['during'] = testslot.live_holds(fallback)
        return 0, False, False
    assert testslot.main(['true'], run=run) == 0
    assert len(seen['holds']) == 1 and seen['during'] == []
    assert no_priority_files(fallback)


def test_an_interrupted_priority_wait_releases_its_hold(fallback, monkeypatch):
    """Edge case 1: a waiter that is stopped while it waits leaves no hold behind."""
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    lock = hold_slot(fallback)
    try:
        def sleep(s):
            assert len(testslot.live_holds(fallback)) == 1
            raise KeyboardInterrupt
        monkeypatch.setattr(testslot.time, 'sleep', sleep)
        with pytest.raises(KeyboardInterrupt):
            testslot.main(['true'], run=lambda *a: pytest.fail('ran'))
    finally:
        free(lock)
    assert testslot.live_holds(fallback) == [] and no_priority_files(fallback)


@pytest.mark.parametrize('error', [RuntimeError('boom'), FileNotFoundError])
def test_a_failed_priority_job_leaves_no_hold_lease_or_lock(fallback, monkeypatch, error):
    """Edge case 1: the job fails after the slot is taken."""
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    lock = hold_slot(fallback)
    monkeypatch.setattr(testslot.time, 'sleep', lambda s: lock.closed or free(lock))

    def run(*a):
        raise error
    if isinstance(error, RuntimeError):
        with pytest.raises(RuntimeError):
            testslot.main(['true'], run=run)
    else:
        assert testslot.main(['no-such-command-738']) == 127
    assert no_priority_files(fallback)
    assert list(fallback.glob('slot-*.lease')) == [] and testslot.held_slots(fallback) == set()


def test_a_job_under_a_live_parent_hold_makes_no_own_hold_and_covers_it(fallback, monkeypatch):
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    lock = hold_slot(fallback)
    seen = {}
    with testslot.priority_hold(fallback) as parent:
        monkeypatch.setenv(testslot.HOLD_ENV, parent)

        def sleep(s):
            seen['holds'] = testslot.live_holds(fallback)
            if not lock.closed:
                free(lock)
        monkeypatch.setattr(testslot.time, 'sleep', sleep)

        def run(*a):
            rows = testslot.leases(fallback)
            seen['hold'] = rows[0]['hold']
            seen['waiting'] = testslot.waiting_holds(fallback, rows)
            return 0, False, False
        assert testslot.main(['true'], run=run) == 0
        assert seen['holds'] == [parent]  # no second hold while it waited
        assert seen['hold'] == parent and seen['waiting'] == []  # covered while it runs
        assert testslot.waiting_holds(fallback) == [parent]  # between runs: it waits again


def test_two_slots_one_held_by_a_covered_hold_lets_a_worker_in(fallback, slots_only, monkeypatch):
    """Edge case 4 (two callers): Staging runs a group in slot 0 under its hold; a worker takes
    the other slot instead of waiting for nothing."""
    monkeypatch.setenv('TEST_SLOTS', '2')
    with testslot.priority_hold(fallback) as parent:
        lock = hold_slot(fallback, 0)
        try:
            testslot.write_lease(fallback, dict(slot=0, unit='u0', pid=os.getpid(), hold=parent,
                                                priority=True, started=time.time(), max=60))
            monkeypatch.setattr(testslot.time, 'sleep', lambda s: pytest.fail('waited'))
            seen = []

            def run(command, env, fd, memtext, mem, unit, use_scope, max_s):
                seen.append([l['slot'] for l in testslot.leases(fallback) if l['unit'] == unit])
                return 0, False, False
            assert testslot.main(['true'], run=run) == 0
            assert seen == [[1]]
        finally:
            free(lock)


def test_the_wait_is_logged_with_the_holder(fallback, monkeypatch, capsys):
    """Diagnostics: past TEST_SLOT_WAIT_LOG the waiter names who holds the slot."""
    monkeypatch.setenv('TEST_SLOT_WAIT_LOG', '0')
    lock = hold_slot(fallback)
    testslot.write_lease(fallback, dict(slot=0, unit='u-hog', pid=4242, pane='%9', cwd='/w/hog',
                                        cmd='npx vitest run hog', started=time.time() - 120, max=1800))
    monkeypatch.setattr(testslot.time, 'sleep', lambda s: lock.closed or free(lock))
    assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
    err = capsys.readouterr().err
    assert 'waited 0 s for a slot' in err and 'npx vitest run hog' in err
    assert 'pid 4242' in err and 'tmux pane %9' in err and 'got slot 0 after' in err


def test_the_wait_log_names_the_hold_a_worker_yields_to(fallback, monkeypatch, capsys):
    monkeypatch.setenv('TEST_SLOT_WAIT_LOG', '0')
    with testslot.priority_hold(fallback, cmd='localtests tangentcode/platform#1171') as hold:
        def sleep(s):
            testslot.priority_path(fallback, hold).unlink(missing_ok=True)
        monkeypatch.setattr(testslot.time, 'sleep', sleep)
        assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
    err = capsys.readouterr().err
    assert f'yielding to Merging priority hold {hold}' in err and 'platform#1171' in err


def test_no_wait_log_before_the_threshold(fallback, monkeypatch, capsys):
    monkeypatch.setenv('TEST_SLOT_WAIT_LOG', '3600')
    lock = hold_slot(fallback)
    monkeypatch.setattr(testslot.time, 'sleep', lambda s: lock.closed or free(lock))
    assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
    err = capsys.readouterr().err
    assert 'waiting for one of' in err and 'waited' not in err and 'got slot' not in err


def test_bad_wait_log_is_refused(fallback, monkeypatch):
    monkeypatch.setenv('TEST_SLOT_WAIT_LOG', 'soon')
    assert testslot.main(['true']) == 2


# -- the real wrapper: ordering between processes ---------------------------------------------

def test_staging_gets_the_slot_before_a_worker_that_waited_longer(fallback, tmp_path):
    """bin/test-slot end to end: a worker job waits first, a Staging job waits second; when the
    slot is released, Staging runs first and the worker runs after it."""
    order = tmp_path / 'order'
    env = dict(os.environ, TANGENTSWARM_PYTHON=sys.executable)
    env.pop('PYTHONPATH', None)
    lock = hold_slot(fallback)
    procs = []
    try:
        worker_err = open(tmp_path / 'worker.err', 'w')
        procs.append(subprocess.Popen([str(SHIM), 'sh', '-c', f'echo worker >> {order}'],
                                      env=env, stderr=worker_err))
        assert wait_for(lambda: 'waiting for one of' in (tmp_path / 'worker.err').read_text())
        procs.append(subprocess.Popen([str(SHIM), 'sh', '-c', f'echo staging >> {order}'],
                                      env=dict(env, **{testslot.PRIORITY_ENV: 'high'})))
        assert wait_for(lambda: testslot.live_holds(fallback) != [])
    finally:
        free(lock)
    for p in procs:
        assert p.wait(timeout=60) == 0
    assert order.read_text().split() == ['staging', 'worker']
    assert no_priority_files(fallback) and testslot.held_slots(fallback) == set()


def test_a_worker_rechecks_the_holds_after_it_takes_the_lock(fallback, monkeypatch):
    """Codex on PR #740 (edge case 2, stale read): the worker reads the holds while a Staging
    group still holds the slot (hold covered), then the group drops its lease and unlocks
    before acquire. The worker must give the slot back to Staging, not run on the stale read."""
    with testslot.priority_hold(fallback) as parent:
        lock = hold_slot(fallback, 0)
        testslot.write_lease(fallback, dict(slot=0, unit='u0', pid=os.getpid(), hold=parent,
                                            priority=True, started=time.time(), max=60))
        real = testslot.acquire
        calls = []

        def acquire(cache, slots, reserve=0):
            calls.append(reserve)
            if len(calls) == 1:  # the Staging group ends between the read and acquire
                testslot.drop_lease(cache, 0, 'u0')
                free(lock)
            return real(cache, slots, reserve)
        monkeypatch.setattr(testslot, 'acquire', acquire)
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            testslot.priority_path(fallback, parent).unlink(missing_ok=True)  # Staging is done
        monkeypatch.setattr(testslot.time, 'sleep', sleep)
        ran = []

        def run(*a):
            ran.append(testslot.priority_path(fallback, parent).exists())
            return 0, False, False
        assert testslot.main(['true'], run=run) == 0
    assert calls[0] == 0 and sleeps  # it gave the slot back and waited
    assert ran == [False]  # it ran only after the Staging hold ended
    assert testslot.held_slots(fallback) == set()


def test_a_priority_job_does_not_give_back_the_slot(fallback, monkeypatch):
    """Neighbor: the recheck is for workers only; a Staging job keeps the slot it took even
    while another uncovered hold exists."""
    monkeypatch.setenv(testslot.PRIORITY_ENV, 'high')
    monkeypatch.setattr(testslot.time, 'sleep', lambda s: pytest.fail('waited'))
    with testslot.priority_hold(fallback):
        assert testslot.main(['true'], run=lambda *a: (0, False, False)) == 0
