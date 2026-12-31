"""tangentswarm #1003, #1026, #1025: the fixed unit set of the check before a merge and of the deploy, the
parallel parts, the passes that are used again, and the serial test lock."""
import contextlib
import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tangentswarm import deploy as D
from tangentswarm import mergesuite as M
from tangentswarm import suiteparts as S
from tangentswarm import testslot as T

ROOT = Path(__file__).resolve().parents[1]
UNIT = ['tests/sub/test_deep.py', 'tests/test_a.py', 'tests/test_b.py', 'tests/test_c.py']
HEAVY = 'tests/test_heavy.py'


# -- the two sets -----------------------------------------------------------------------------------

def test_the_checked_in_list_has_only_files_that_exist_and_a_reason_to_be_short():
    listed, every = S.full_only(ROOT), S.test_files(ROOT)
    assert listed and listed <= set(every)
    assert set(S.files(ROOT)) == set(every) - listed and S.files(ROOT, full=True) == every
    assert {'tests/test_realtmux.py', 'tests/test_tmux_actions.py'} <= listed
    assert Path(__file__).relative_to(ROOT).as_posix() in S.files(ROOT)  # a new file is in the unit set
    assert len(listed) < len(every) / 10


def test_a_new_file_is_in_the_unit_set_and_a_tree_with_no_list_has_every_file(tmp_path):
    for name in ('test_a.py', 'late_test.py', 'sub/test_n.py', 'helper.py', 'conftest.py'):
        (tmp_path / 'tests' / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / 'tests' / name).write_text('')
    every = ['tests/late_test.py', 'tests/sub/test_n.py', 'tests/test_a.py']
    assert S.files(tmp_path) == every
    (tmp_path / S.FULL_ONLY).write_text('# a comment\n\ntests/test_a.py   # why\ntests/test_gone.py\n')
    assert S.files(tmp_path) == every[:2] and S.files(tmp_path, full=True) == every


# -- the parts --------------------------------------------------------------------------------------

def test_the_parts_have_each_file_once_and_about_the_same_time():
    secs = {f't{i}': s for i, s in enumerate([90, 50, 40, 30, 20, 10])}
    got = S.parts(list(secs), secs, limit=3)
    assert sorted(t for p in got for t in p) == sorted(secs)
    assert max(sum(secs[t] for t in p) for p in got) == 90


def test_little_work_little_memory_or_no_file_is_one_part():
    secs = {'a': 1.0, 'b': 1.0, 'c': S.SHARD_MIN * 9}
    assert len(S.parts(['a', 'b'], secs, limit=3)) == 1
    assert len(S.parts(list(secs), secs, limit=3, mem=2 * S.SHARD_MEM)) == 2
    assert len(S.parts(list(secs), secs, limit=3, mem=0)) == 1
    assert S.parts([], {}, limit=3) == [[]]


def test_the_times_of_a_run_are_kept_for_the_next_one(tmp_path):
    (tmp_path / 'tests').mkdir()
    for n in 'abc':
        (tmp_path / 'tests' / f'test_{n}.py').write_text('')
    S.learn(tmp_path, [(1.0, 'tests/test_a.py::x'), (2.0, 'tests/test_a.py::y'), (9.0, 'tests/test_gone.py::x')], tmp_path)
    S.learn(tmp_path, [(5.0, 'tests/test_b.py::x')], tmp_path)  # another run does not lose the first times
    got = S.seconds(tmp_path, tmp_path, ['tests/test_a.py', 'tests/test_b.py', 'tests/test_c.py'])
    assert got['tests/test_a.py'] == 3.0 and got['tests/test_b.py'] == 5.0 and got['tests/test_c.py'] < 1
    assert 'tests/test_gone.py' not in json.loads((tmp_path / 'suite-times.json').read_text())
    (tmp_path / 'suite-times.json').write_text('{')  # a broken file is no time
    assert S.seconds(tmp_path, tmp_path, ['tests/test_a.py'])['tests/test_a.py'] < 1


# -- the passes ------------------------------------------------------------------------------------

def test_a_pass_counts_only_for_its_tree_and_digest_and_goes_when_unused(tmp_path):
    a, b, dig = 'a' * 40, 'b' * 40, S.digest('/venv/bin/python', 'K=1')
    S.save(tmp_path, a, dig, {'mode': 'unit'})
    assert S.passed(tmp_path, a, dig) and not S.passed(tmp_path, b, dig) and not S.passed(tmp_path, None, dig)
    assert S.digest('/venv/bin/python3', 'K=1') == dig  # one venv, two names
    for other in (S.digest('/venv/bin/python', 'K=2'), S.digest('/other/bin/python', 'K=1')):
        assert S.passed(tmp_path, a, other) is None
    S.record_path(tmp_path, a).write_text('{')  # a broken file is no pass
    assert S.passed(tmp_path, a, dig) is None
    old = time.time() - S.KEEP - 60
    os.utime(S.record_path(tmp_path, a), (old, old))
    S.save(tmp_path, b, dig, {'mode': 'full'})
    assert not S.record_path(tmp_path, a).exists() and S.passed(tmp_path, b, dig)  # a full pass has the unit set


# -- the serial lock ---------------------------------------------------------------------------------

def free(name):
    with open(T.slot_dir() / name, 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


@contextlib.contextmanager
def held(name):
    T.slot_dir().mkdir(parents=True, exist_ok=True)
    with open(T.slot_dir() / name, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def turn_off():
    (Path.home() / T.SERIAL_OFF).parent.mkdir(parents=True, exist_ok=True)
    (Path.home() / T.SERIAL_OFF).write_text('')


def test_the_serial_lock_has_each_slot_and_is_released_also_after_an_error():
    T.slot_dir().mkdir(parents=True)
    (T.slot_dir() / 'slot-3.lock').write_text('')
    names = ('serial.lock', 'slot-0.lock', 'slot-3.lock')
    with pytest.raises(ZeroDivisionError):
        with T.serial() as fds:
            assert len(fds) == 3 and not any(free(n) for n in names)
            1 / 0
    assert all(free(n) for n in names) and not list(T.slot_dir().glob('waiter-*'))


@pytest.mark.parametrize('name', ['serial.lock', 'slot-0.lock'])
def test_a_run_waits_for_the_lock_and_shows_that_it_waits(name):
    seen = []
    with contextlib.ExitStack() as other:
        other.enter_context(held(name))

        def sleep(s):
            (w,) = T.slot_dir().glob('waiter-*.want')
            assert json.loads(w.read_text())['pid'] == os.getpid() and not free(w.name)  # as test-slot's own file
            seen.append(s)
            if len(seen) == 3:
                other.close()
        with T.serial(sleep=sleep) as fds:
            assert fds and len(seen) == 3 and not list(T.slot_dir().glob('waiter-*'))


def test_a_wait_past_the_limit_takes_nothing():
    clock = iter([0, 5, 11])
    with held('slot-0.lock'), pytest.raises(T.SlotTimeout):
        with T.serial(limit=10, clock=lambda: next(clock), sleep=lambda s: None):
            pass
    assert free('serial.lock') and not list(T.slot_dir().glob('waiter-*'))


def test_no_lock_is_taken_when_the_serial_mode_is_off_also_during_the_wait():
    with held('serial.lock'):
        with T.serial(sleep=lambda s: turn_off()) as fds:
            assert fds == ()
        with T.serial() as fds:
            assert fds == ()


def test_the_hourly_run_lets_a_waiting_merging_run_go_first(monkeypatch):
    holds = [['m'], ['m'], []]
    monkeypatch.setattr(T, 'live_holds', lambda cache: holds.pop(0))
    looks = []
    with T.serial(polite=True, sleep=lambda s: looks.append(free('serial.lock'))) as fds:
        assert fds and looks == [True, True]


# -- the deploy ----------------------------------------------------------------------------------------

@pytest.fixture
def repo(tmp_path):
    path = tmp_path / 'repo'

    def git(*a):
        r = subprocess.run(['git', '-C', str(path), '-c', 'user.name=t', '-c', 'user.email=t@localhost', *a],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def commit():
        git('add', '-A')
        git('commit', '-q', '--allow-empty', '-m', 'x')
        return git('rev-parse', 'HEAD')
    for name in [*UNIT, HEAVY]:
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text('x = 1\n' * 40000)  # the guess of its time is worth a part
    (path / S.FULL_ONLY).write_text(HEAVY + '\n')
    git('init', '-q', '-b', 'main')
    return type('Repo', (), {'path': path, 'git': staticmethod(git), 'commit': staticmethod(commit), 'base': commit()})


class Runner:
    """deploy._run with real git in the repo and a fake pytest. fail, hang, dead: the file that does it."""

    def __init__(self, fail=(), hang=None, dead=None):
        self.fail, self.hang, self.dead, self.ran, self.argv, self.lock = fail, hang, dead, [], [], threading.Lock()

    def __call__(self, argv, cwd=None, env=None, timeout=None, watch=None):
        if argv[0] == 'git':
            r = subprocess.run(argv, capture_output=True, text=True)
            return r.returncode, (r.stdout + r.stderr).strip()
        assert argv[1:3] == ['-m', 'pytest'], argv
        files = [a for a in argv if a.startswith('tests/')]
        with self.lock:
            self.ran.append(files)
            self.argv.append(argv)
        assert watch['fds'] and not free('serial.lock')  # the suite holds the test lock too
        for name, rc in ((self.hang, 124), (self.dead, -15)):
            if name in files:
                Path(watch['current']).write_text(f'{name}::test_x\n')
                return rc, 'no end'
        red = [f for f in files if f in self.fail]
        if (self.fail or self.hang or self.dead) and not red and '-x' in argv:
            assert watch['cancel'].wait(30), 'the other part was not told to stop'
            return D.CANCELED, 'stopped'
        (report,) = [a.split('=', 1)[1] for a in argv if a.startswith('--junitxml=')]
        cases = ''.join(f'<testcase classname="{f[:-3].replace("/", ".")}" name="test_x" time="{i + 1}">'
                        + ('<failure message="no"/>' if f in red else '') + '</testcase>' for i, f in enumerate(files))
        Path(report).write_text(f'<testsuites><testsuite>{cases}</testsuite></testsuites>')
        return (1, '\n'.join(f'FAILED {f}::test_x' for f in red)) if red else (0, 'passed')


@pytest.fixture
def ship(repo, tmp_path, monkeypatch):
    """ship(sha, runner, ...) -> (result of Deploy.tests, its suite part)."""
    monkeypatch.setattr(S, 'SHARDS', 3)
    from tangentswarm import localtests
    monkeypatch.setattr(localtests, 'mem_available', lambda: 64 << 30)

    def go(sha, runner, python='/venv/bin/python', **kw):
        d = D.Deploy(sha, live=str(repo.path), run=runner, python=python, scratch=tmp_path / 'scratch')
        try:
            return d.tests(sha, **kw), d.suite
        finally:
            assert not list((tmp_path / 'scratch').glob('*'))  # no scratch file or tree stays
            assert free('serial.lock') and free('slot-0.lock')  # and no lock
    return go


def test_the_unit_set_runs_once_for_a_tree_whatever_changed(repo, ship):
    r = Runner()
    res, suite = ship(repo.base, r)
    assert res[0] and suite['mode'] == 'unit' and suite['parts'] == len(r.ran) > 1
    assert sorted(f for part in r.ran for f in part) == UNIT  # nothing of the full-only list
    assert suite['files'] == len(UNIT) and suite['all'] == len(UNIT) + 1 and suite['slowest']
    # the deploy after the merge: another commit with the same tree, by the other name of the Python
    again, r = repo.commit(), Runner()
    res, suite = ship(again, r, python='/venv/bin/python3')
    assert again != repo.base and res[0] and r.ran == [] and suite['mode'] == 'reused' and suite['of']['mode'] == 'unit'
    # a change of one file runs the whole unit set
    (repo.path / 'docs.md').write_text('x')
    r = Runner()
    ship(repo.commit(), r)
    assert sorted(f for part in r.ran for f in part) == UNIT


def test_a_full_run_has_every_test_and_goes_on_after_a_failure(repo, ship):
    ship(repo.base, Runner())
    r = Runner(fail=('tests/test_a.py', HEAVY))
    res, suite = ship(repo.base, r, full=True)  # never an old result
    assert not res[0] and res[2] is None and suite['mode'] == 'full'
    assert sorted(f for part in r.ran for f in part) == sorted([*UNIT, HEAVY]) and not any('-x' in a for a in r.argv)
    assert sorted(suite['failed']) == ['tests/test_a.py::test_x', f'{HEAVY}::test_x']


def test_a_failure_stops_the_other_parts_and_leaves_no_pass(repo, ship):
    res, _ = ship(repo.base, Runner(fail=('tests/test_a.py',)))
    assert res == (False, 'FAILED tests/test_a.py::test_x', None, False)
    r = Runner()
    assert ship(repo.base, r)[0][0] and r.ran  # the next run of the tree runs the tests again


@pytest.mark.parametrize('how', ['hang', 'dead'])
def test_a_hang_or_a_signal_in_one_part_names_its_test(repo, ship, how):
    res, _ = ship(repo.base, Runner(**{how: 'tests/test_a.py'}))
    assert res[0] is False and res[2] == 'tests/test_a.py::test_x' and not res[3]
    assert res[1].startswith(D.DIED) == (how == 'dead')


def test_a_failure_wins_over_a_hang_and_a_stopped_part_is_no_result():
    fail, hang, stop, ok = (1, 'F', None, False), (124, 'h', 't', False), (D.CANCELED, 's', None, False), (0, 'ok', None, False)
    assert D.Deploy.verdict([hang, stop, fail]) == (False, 'F', None, False)
    assert D.Deploy.verdict([stop, hang, ok]) == (False, 'h', 't', False)
    assert D.Deploy.verdict([ok, ok])[0] and not D.Deploy.verdict([ok, stop])[0]


def test_a_tree_that_passes_during_the_wait_is_not_run_again(repo, ship, monkeypatch):
    @contextlib.contextmanager
    def wait(polite=False):
        S.save(D.state_dir(), S.tree_of(repo.path, repo.base), S.digest('/venv/bin/python', D.TEST_KNOBS), {'mode': 'unit'})
        yield (1,)
    T.slot_dir().mkdir(parents=True)
    monkeypatch.setattr(T, 'serial', wait)
    r = Runner()
    res, suite = ship(repo.base, r)
    assert res[0] and not r.ran and suite['mode'] == 'reused'


def test_a_lock_that_is_never_free_is_no_test_result(repo, ship, monkeypatch):
    monkeypatch.setenv('TEST_SLOT_SERIAL_WAIT', '0')
    r = Runner()
    d = D.Deploy(repo.base, live=str(repo.path), run=r, python='/venv/bin/python')
    with held('serial.lock'), pytest.raises(D.NotStarted):
        d.tests(repo.base)
    assert not r.ran


def test_the_check_before_a_merge_reads_main_after_the_wait(monkeypatch):
    order = []

    class Suite:
        suite = None

        @contextlib.contextmanager
        def turn(self):
            order.append('lock')
            yield
            order.append('free')

        def tests(self, commit):
            order.append('tests')
            return True, '', None, False
    monkeypatch.setattr(M, 'merged_commit', lambda d, n, head: order.append('main') or ('c' * 40, 'm' * 40, ''))
    monkeypatch.setattr(M, 'wake_sweep', lambda repo: None)
    assert M.run('acme/tool', 7, 'a' * 40, d=Suite())['status'] == 'pass'
    assert order == ['lock', 'main', 'tests', 'free']


def test_a_live_checkout_that_moved_during_the_tests_is_not_touched(tmp_path, monkeypatch):
    from test_deploy import MERGED, NEW, Fake, deploy
    f = Fake()
    third = 'd' * 40

    def tests(self, target):  # someone deployed by hand while this run waited for the lock
        f.head = third
        return True, '', None, False
    monkeypatch.setattr(D.Deploy, 'tests', tests)
    row, reports = deploy(f, sha=MERGED, tmp_path=tmp_path)
    assert row['result'] == 'error' and 'moved' in row['detail'] and f.head == third and len(reports) == 1
    assert not f.git('checkout') and not f.did('systemctl') and not D.tried(NEW)


def test_the_suite_holds_the_lock_when_its_parent_dies(tmp_path):
    """The files of the lock go to the child (pass_fds)."""
    with T.serial() as fds:
        code = f'import os; [os.fstat(n) for n in {list(fds)}]; print("open")'
        rc, out = D.run_watched([sys.executable, '-c', code], timeout=60, per_test=0, poll=0.05, fds=fds)
    assert (rc, out) == (0, 'open')


def test_a_run_is_stopped_when_another_part_failed():
    stop = threading.Event()
    stop.set()
    rc, out = D.run_watched([sys.executable, '-c', 'import time; time.sleep(60)'], timeout=50, per_test=0, poll=0.05, cancel=stop)
    assert rc == D.CANCELED and 'another part' in out


def test_the_deploy_log_shows_the_set_the_time_and_the_slowest_tests(capsys):
    suite = {'mode': 'unit', 'seconds': 41, 'files': 12, 'all': 334, 'parts': 2, 'slowest': [[3.5, 'tests/test_x.py::test_y']]}
    D.write_log({'at': 'T1', 'sha': 'a' * 40, 'tests': 'pass', 'result': 'deployed', 'suite': suite})
    D.write_log({'at': 'T2', 'sha': 'b' * 40, 'tests': 'pass', 'result': 'deployed', 'suite': {'mode': 'reused', 'seconds': 0, 'of': suite}})
    D.write_log({'at': 'T3', 'sha': 'c' * 40, 'tests': 'pass', 'result': 'deployed'})  # a row of an older version
    assert D.main(['log']) == 0
    one, two, three = capsys.readouterr().out.splitlines()
    assert 'tests=pass (41s unit 12/334 files in 2 parts)' in one
    assert 'tests=pass (reused (41s unit 12/334 files in 2 parts))' in two and 'tests=pass unit_check' in three
    assert D.main(['log', '--slow']) == 0
    assert capsys.readouterr().out.count('3.50s tests/test_x.py::test_y') == 2


def test_the_slowest_list_has_the_configured_length():
    got = S.slowest([(float(i), f't{i}') for i in range(S.SLOWEST + 5)])
    assert len(got) == S.SLOWEST and got[0] == [float(S.SLOWEST + 4), f't{S.SLOWEST + 4}']
