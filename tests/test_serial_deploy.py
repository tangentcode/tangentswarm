"""tangentswarm #1025: test-slot jobs take the serial test lock, a deploy whose suite a signal ended is
tried again, and a deploy by hand can skip the tests. Fake commands, no network."""
import contextlib
import fcntl
import sys
from pathlib import Path

import pytest

from tangentswarm import deploy as D
from tangentswarm import testslot as T
from test_deploy import LIVE, MERGED, NEW, OLD, Fake

THIRD = 'd' * 40


# -- test-slot ---------------------------------------------------------------------------------------

@pytest.fixture
def cache(monkeypatch):
    monkeypatch.setenv('TEST_SLOT_NO_SCOPE', '1')
    monkeypatch.setenv('TEST_SLOTS', '2')  # the serial mode wins over the slot counts
    for name in ('TMUX_PANE', T.PRIORITY_ENV, T.HOLD_ENV):
        monkeypatch.delenv(name, raising=False)
    T.slot_dir().mkdir(parents=True, exist_ok=True)
    return T.slot_dir()


@contextlib.contextmanager
def held(path):
    with open(path, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def free(path):
    with open(path, 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def serial_off():
    off = Path.home() / T.SERIAL_OFF
    off.parent.mkdir(parents=True, exist_ok=True)
    off.write_text('')


@pytest.mark.parametrize('name', ['serial.lock', 'slot-0.lock', 'slot-1.lock'])
def test_no_slot_while_another_process_holds_the_serial_lock_or_a_slot(cache, name):
    with held(cache / name):
        assert T.acquire(cache, 2) is None
        others = {'serial.lock', 'slot-0.lock'} - {name}
        assert all(free(cache / n) for n in others)  # a try that failed keeps nothing
    slot, lock = T.acquire(cache, 2)
    assert slot == 0 and not free(cache / 'serial.lock') and not free(cache / 'slot-0.lock')
    assert T.acquire(cache, 2) is None  # one job on the host, whatever the slot count is
    lock.close()
    assert free(cache / 'serial.lock') and free(cache / 'slot-0.lock')


def test_a_worker_leaves_the_serial_lock_to_a_merging_waiter(cache):
    assert T.acquire(cache, 2, reserve=1) is None and free(cache / 'serial.lock')


def test_no_serial_lock_when_the_mode_is_off(cache):
    serial_off()
    with held(cache / 'serial.lock'):
        slot, lock = T.acquire(cache, 2)
        assert slot == 0 and len(lock.fds) == 1
        lock.close()


def test_a_job_waits_for_a_suite_and_holds_the_serial_lock_itself(cache, monkeypatch, tmp_path):
    """The real job: it has both locks open, and they are free after it."""
    suite = contextlib.ExitStack()
    suite.enter_context(T.serial())
    waits = []

    def sleep(s):
        waits.append(s)
        assert not (tmp_path / 'out').exists()
        suite.close()
    real = T.run_capped

    def run(command, env, fds, *a):
        assert len(fds) == 2
        code = f"import os; [os.fstat(n) for n in {list(fds)}]; open({str(tmp_path / 'out')!r}, 'w').write('open')"
        monkeypatch.setattr(T.time, 'sleep', wait)
        return real([sys.executable, '-c', code], env, fds, *a)
    wait = T.time.sleep
    monkeypatch.setattr(T.time, 'sleep', sleep)
    assert T.main(['true'], run=run) == 0
    assert waits and (tmp_path / 'out').read_text() == 'open'
    assert free(cache / 'serial.lock') and free(cache / 'slot-0.lock')


def test_a_job_that_fails_gives_the_serial_lock_back(cache):
    def run(*a):
        raise RuntimeError('boom')
    with pytest.raises(RuntimeError):
        T.main(['true'], run=run)
    assert free(cache / 'serial.lock') and free(cache / 'slot-0.lock')


# -- a suite that a signal ended ---------------------------------------------------------------------

class Ends(Fake):
    """pytest ends with rc (a negative one is a signal)."""

    def __init__(self, rc, **kw):
        super().__init__(**kw)
        self.rc = rc

    def __call__(self, argv, cwd=None, env=None, timeout=None, watch=None):
        if [str(a) for a in argv][1:3] == ['-m', 'pytest'] and self.rc:
            Path(watch['current']).write_text('tests/test_x.py::test_y')
            return self.rc, '....'
        return super().__call__(argv, cwd=cwd, env=env, timeout=timeout, watch=watch)


def deploy(fake, tmp_path, sha=MERGED, **kw):
    reports = []
    d = D.Deploy(sha, live=LIVE, run=fake, sleep=lambda s: None, python='/venv/python', scratch=tmp_path / 'scratch',
                 report=lambda why, key, pr: reports.append((why, key)), **kw)
    return d.run(), reports


def passes(tmp_path, monkeypatch):
    """What the next regular pass starts."""
    began = []
    monkeypatch.setattr(D, 'live_path', lambda: str(tmp_path))
    D.pass_check(run=lambda argv, **k: (0, f'{NEW}\trefs/heads/main') if 'ls-remote' in argv else (0, OLD),
                 begin=began.append)
    return began


def test_the_pass_starts_a_sha_again_after_more_signals_than_hang_tries(tmp_path, monkeypatch):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 2)
    monkeypatch.setattr(D, 'SIGNAL_TRIES', 4)
    keys = []
    for n in range(3):
        row, ((why, key),) = deploy(Ends(-15), tmp_path)
        assert row['signal'] and row['tests'] == 'timeout' and 'tries it once more' in why
        keys.append(key)
        assert passes(tmp_path, monkeypatch) == [NEW]
    assert len(set(keys)) == 3  # no report is deduped away
    assert D.timeouts(NEW) == 0 and D.timeouts(NEW, signal=True) == 3
    row, _ = deploy(Ends(0), tmp_path)
    assert row['result'] == 'deployed'


def test_signals_and_hangs_have_separate_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 2)
    monkeypatch.setattr(D, 'SIGNAL_TRIES', 2)
    deploy(Ends(-15), tmp_path)
    deploy(Ends(124), tmp_path)
    assert not D.tried(NEW)
    _, ((why, _),) = deploy(Ends(-15), tmp_path)
    assert D.tried(NEW) and 'no more automatic tries' in why  # never without end


def test_the_rows_of_f47ac4f9_count_as_signals(monkeypatch):
    """Rows from before #1025 have no 'signal', and an 'already-tried' row is no result of its own."""
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 2)
    monkeypatch.setattr(D, 'SIGNAL_TRIES', 3)
    row = {'sha': MERGED, 'target': NEW, 'result': 'not-deployed', 'tests': 'timeout',
           'detail': 'the test run was ended by a signal in tests/test_x.py::test_y: the suite got signal 15 (SIGTERM)'}
    for r in (row, row, dict(row, tests=None, result='already-tried', detail='')):
        D.write_log(r)
    assert not D.tried(NEW) and not D.tried(MERGED)
    D.write_log({'sha': THIRD, 'target': NEW, 'result': 'already-tried'})
    assert not D.tried(THIRD)
    D.write_log(dict(row, tests='fail', detail='tests failed'))
    assert D.tried(NEW) and D.tried(THIRD)  # the merge of THIRD is in a target that has its result


# -- a deploy by hand --------------------------------------------------------------------------------

def test_skip_tests_deploys_a_sha_with_no_tries_left_and_runs_no_test(tmp_path):
    D.write_log({'sha': NEW, 'target': NEW, 'result': 'not-deployed', 'tests': 'fail'})
    f = Fake()
    with T.serial():  # and it does not wait for the test lock
        row, reports = deploy(f, tmp_path, sha=NEW, skip_tests=True)
    assert row['result'] == 'deployed' and row['tests'] == 'skipped' and row['unit_check'] == 'pass'
    assert f.head == NEW and not reports and not [c for c in f.calls if c[1:3] == ['-m', 'pytest']]


def test_skip_tests_rolls_back_when_the_unit_check_fails(tmp_path):
    f = Fake(check=(False, True))
    row, reports = deploy(f, tmp_path, sha=NEW, skip_tests=True)
    assert row['result'] == 'rolled-back' and f.head == OLD and len(reports) == 1


def test_skip_tests_never_deploys_a_newer_main_that_nobody_named(tmp_path):
    f = Fake()
    row, _ = deploy(f, tmp_path, sha=MERGED, skip_tests=True)
    assert row['result'] == 'error' and NEW in row['detail'] and f.head == OLD and not D.tried(NEW)


def test_skip_tests_goes_on_while_a_deploy_waits_and_that_one_then_changes_nothing(tmp_path, monkeypatch):
    f = Fake()
    hand = []

    def tests(self, target):  # the automatic deploy waits here, with the deploy lock
        with monkeypatch.context() as m:
            m.setattr(D.Deploy, 'tests', None)
            hand.append(D.run(NEW, live=LIVE, run=f, sleep=lambda s: None, python='/venv/python',
                              web=None, skip_tests=True))
        return True, '', None, False
    monkeypatch.setattr(D.Deploy, 'tests', tests)
    with D.lock():
        row, reports = deploy(f, tmp_path)
    assert hand[0]['result'] == 'deployed' and row['result'] == 'already-live' and not reports
    assert f.git('checkout') == [['checkout', '--quiet', '--detach', NEW]]  # one switch


def test_a_target_that_a_deploy_by_hand_rolled_back_is_not_deployed_after_the_wait(tmp_path, monkeypatch):
    f = Fake()

    def tests(self, target):
        D.write_log({'sha': NEW, 'target': NEW, 'result': 'rolled-back', 'tests': 'skipped'})
        return True, '', None, False
    monkeypatch.setattr(D.Deploy, 'tests', tests)
    row, _ = deploy(f, tmp_path)
    assert row['result'] == 'already-tried' and not f.git('checkout')


class AtUnlock:
    """deploy.lock, with a step that runs right after the nth release of the switch lock: the first
    moment at which a waiting deploy can go on."""

    def __init__(self, monkeypatch, nth, step):
        self.real, self.left, self.step = D.lock, nth, step
        monkeypatch.setattr(D, 'lock', self)

    @contextlib.contextmanager
    def __call__(self, name='deploy.lock'):
        with self.real(name):
            yield
        if name == D.SWITCH_LOCK:
            self.left -= 1
            if self.left == 0:
                self.step()


@pytest.mark.parametrize('ends', ['rolled-back', 'rollback-failed', 'error'])
def test_the_row_of_a_switch_is_in_the_log_when_its_lock_is_free(tmp_path, monkeypatch, ends):
    class F(Fake):
        def __call__(self, argv, **kw):
            if ends == 'error' and argv[0] == 'systemctl':
                raise RuntimeError('boom')
            return super().__call__(argv, **kw)
    seen = []
    AtUnlock(monkeypatch, 2, lambda: seen.extend(r['result'] for r in D.read_log()))
    row, _ = deploy(F(check=(False, ends == 'rolled-back')), tmp_path, sha=NEW, skip_tests=True)
    assert row['result'] == ends and seen == [ends]
    assert len(D.read_log()) == 1  # and only once


@pytest.mark.parametrize('waiter_by_hand', [False, True])
def test_a_deploy_that_waits_for_a_switch_that_rolls_back_does_not_deploy_the_target(tmp_path, monkeypatch,
                                                                                     waiter_by_hand):
    """Codex on PR #1036: the waiter gets the lock in the first moment after the rollback."""
    f, row = Fake(check=(False, True)), {'sha': NEW, 'target': NEW, 'result': None, 'detail': ''}
    waiter = D.Deploy(NEW, live=LIVE, run=f, sleep=lambda s: None, report=lambda *a: None, skip_tests=waiter_by_hand)
    AtUnlock(monkeypatch, 2, lambda: waiter.switch(row, NEW, OLD, 0))  # it read HEAD and the log before
    first, _ = deploy(f, tmp_path, sha=NEW, skip_tests=not waiter_by_hand)
    assert first['result'] == 'rolled-back' and row['result'] == 'already-tried' and f.head == OLD
    assert f.git('checkout') == [['checkout', '--quiet', '--detach', x] for x in (NEW, OLD)]


def test_a_new_deploy_by_hand_after_a_rollback_is_done(tmp_path):
    D.write_log({'sha': NEW, 'target': NEW, 'result': 'rolled-back', 'tests': 'pass'})
    row, _ = deploy(Fake(), tmp_path, sha=NEW, skip_tests=True)
    assert row['result'] == 'deployed'


def test_the_first_look_at_head_is_under_the_switch_lock(tmp_path):
    """HEAD is the target while another switch can still roll back: that is not 'already-live'."""
    looks = []

    class F(Fake):
        def __call__(self, argv, **kw):
            if argv[-1] == 'HEAD^{commit}':
                looks.append(free(D.state_dir() / D.SWITCH_LOCK))
            return super().__call__(argv, **kw)
    deploy(F(), tmp_path)
    assert looks == [False, False]


def test_the_switch_lock_is_free_after_a_failure(tmp_path):
    class Broken(Fake):
        def __call__(self, argv, **kw):
            if argv[0] == 'systemctl':
                raise RuntimeError('boom')
            return super().__call__(argv, **kw)
    row, _ = deploy(Broken(), tmp_path)
    assert row['result'] == 'error' and free(D.state_dir() / D.SWITCH_LOCK)


def test_start_with_skip_tests_has_its_own_unit(monkeypatch):
    D.write_log({'sha': NEW, 'target': NEW, 'result': 'not-deployed', 'tests': 'fail'})
    calls = []
    note = D.REAL_START(NEW, run=lambda argv, **k: calls.append(argv) or (0, ''), skip_tests=True)
    (argv,) = calls
    unit = f'{D.UNIT_PREFIX}{NEW[:12]}-now'  # the automatic deploy of the sha can still wait in its own
    assert f'--unit={unit}' in argv and argv[-1] == '--skip-tests' and unit in note


def test_the_command_passes_skip_tests_on(monkeypatch):
    seen = []
    monkeypatch.setattr(D, 'run', lambda sha, pr, **kw: seen.append((sha, kw)) or {'result': 'deployed'})
    monkeypatch.setattr(D, 'start', lambda sha, pr, **kw: seen.append((sha, kw)) or 'started')
    for argv, skip in ((['run'], False), (['run', '--skip-tests'], True), (['start', '--skip-tests'], True)):
        assert D.main([*argv, '--sha', NEW]) == 0 and seen.pop() == (NEW, {'skip_tests': skip})
