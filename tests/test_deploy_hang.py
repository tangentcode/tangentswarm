"""tangentswarm #470: the deploy's test run hung for 3 hours (Dec 9, 742e5145). The run now has a
per-test and a hard timeout, names the test that hung, kills every process of the run, and the
sha is tried again after a timeout (TIMEOUT_TRIES runs in all). Real child processes, no network."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import innerpytest
from tangentswarm import deploy as D
from test_deploy import MERGED, NEW, OLD, Fake, deploy

HUNG = 'tests/test_x.py::test_hangs'
NESTED_WAIT = 900  # s for a nested pytest run: generous, so a loaded box never fails it (#604)


CHILD = 'tests/test_realcalls.py::test_a_child_process_that_calls_gh_fails_its_test'
TIMEOUT_MSG = ("subprocess.TimeoutExpired: Command '['/home/u/.venvs/v/bin/python', '-m', 'pytest']' "
               "timed out after 120 seconds")


def junit(*cases):
    """A pytest JUnit XML report: cases are (classname, name, kind, message), kind is
    'failure', 'error' or None (passed)."""
    from xml.sax.saxutils import quoteattr
    body = ''.join(f"<testcase classname={quoteattr(c)} name={quoteattr(n)}>"
                   + (f"<{k} message={quoteattr(m)}>trace</{k}>" if k else '') + '</testcase>'
                   for c, n, k, m in cases)
    return f'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">{body}</testsuite></testsuites>'


CHILD_CASE = ('tests.test_realcalls', 'test_a_child_process_that_calls_gh_fails_its_test', 'failure', TIMEOUT_MSG)
PASSED_CASE = ('tests.test_x', 'test_ok', None, '')
CHILD_RUNS = {  # the JUnit report of a run that failed (rc 1)
    'child': junit(PASSED_CASE, CHILD_CASE),  # the #604 deploy run: one nested pytest past its timeout
    'child+fail': junit(CHILD_CASE, ('tests.test_x', 'test_y', 'failure', 'AssertionError: no')),
    'child+error': junit(CHILD_CASE, ('tests.test_x', 'test_y', 'error', 'failed on setup')),
    'fail': junit(('tests.test_realcalls', CHILD_CASE[1], 'failure', 'AssertionError: TimeoutExpired in text')),
    'noreport': None,  # pytest died before it wrote the report
}


class HangFake(Fake):
    """pytest times out (rc 124) while HUNG runs, as run_watched reports it."""

    def __init__(self, runs=('timeout',), **kw):
        super().__init__(**kw)
        self.runs, self.watches, self.reports = list(runs), [], []

    def __call__(self, argv, cwd=None, env=None, timeout=None, watch=None):
        if [str(a) for a in argv][1:3] == ['-m', 'pytest']:
            self.watches.append(watch)
            what = self.runs.pop(0) if len(self.runs) > 1 else self.runs[0]
            if what == 'timeout':
                Path(watch['current']).write_text(HUNG + '\n')
                return 124, f"....\ntimed out: {HUNG} ran past the per-test timeout of {watch['per_test']}s"
            if what in CHILD_RUNS:
                (report,) = [a[len('--junitxml='):] for a in map(str, argv) if a.startswith('--junitxml=')]
                if CHILD_RUNS[what] is not None:
                    Path(report).write_text(CHILD_RUNS[what])
                self.reports.append(report)
                return 1, 'x' * 3000 + '\nFAILED tests/test_realcalls.py::test_a_child_process_th...\n1 failed'
            if what == 'fail':
                self.reports.append(None)
            return (0, '5 passed') if what == 'pass' else (1, 'FAILED tests/test_x.py::test_y')
        return super().__call__(argv, cwd=cwd, env=env, timeout=timeout, watch=watch)


def test_the_suite_runs_watched_with_the_configured_limits(tmp_path):
    f = HangFake(runs=('pass',))
    row, _ = deploy(f, tmp_path=tmp_path)
    assert row['result'] == 'deployed'
    (watch,) = f.watches  # one test run
    assert watch['per_test'] == D.PER_TEST_TIMEOUT
    assert watch['current'].startswith(str(tmp_path / 'scratch')) and not Path(watch['current']).exists()


def test_a_timeout_names_the_test_wakes_methbot_and_is_not_a_final_result(tmp_path):
    f = HangFake()
    row, reports = deploy(f, tmp_path=tmp_path)
    assert row['result'] == 'not-deployed' and row['tests'] == 'timeout' and row['hung'] == HUNG
    assert HUNG in row['detail'] and f.git('checkout') == [] and f.did('systemctl') == []
    (why, key, pr), = reports
    assert HUNG in why and 'timed out' in why and key.startswith(f"deploy:{MERGED}")
    assert D.timeouts(NEW) == 1
    assert (not D.tried(NEW)) == (D.TIMEOUT_TRIES > 1)  # tried again while tries are left


@pytest.mark.parametrize('tries', [1, 2, 3])
def test_a_sha_is_tried_again_after_a_timeout_until_its_tries_are_used(tmp_path, monkeypatch, tries):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', tries)
    keys = []
    for i in range(tries):
        assert not D.tried(NEW) and not D.tried(MERGED)
        row, reports = deploy(HangFake(), tmp_path=tmp_path)
        assert row['tests'] == 'timeout'
        keys.append(reports[0][1])
        last = 'no more automatic tries' in reports[0][0]
        assert last == (i == tries - 1)
    assert len(set(keys)) == tries  # each timeout wakes MethBot: no report deduped away
    assert D.tried(NEW) and D.tried(MERGED)
    row, reports = deploy(HangFake(runs=('pass',)), tmp_path=tmp_path)
    assert row['result'] == 'already-tried' and reports == []  # checked again under the lock


def test_a_retry_after_a_timeout_that_passes_deploys(tmp_path, monkeypatch):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 2)
    deploy(HangFake(), tmp_path=tmp_path)
    started = []
    run = lambda argv, **kw: (0, f"{NEW}\trefs/heads/main") if 'ls-remote' in argv else (0, OLD)  # noqa: E731
    monkeypatch.setattr(D, 'live_path', lambda: str(tmp_path))
    assert D.pass_check(run=run, begin=started.append) is None and started == [NEW]  # the pass starts it again
    f = HangFake(runs=('pass',))
    row, _ = deploy(f, tmp_path=tmp_path)
    assert row['result'] == 'deployed' and f.head == NEW


def test_a_failure_that_is_not_a_timeout_is_still_final(tmp_path, monkeypatch):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 5)
    row, _ = deploy(HangFake(runs=('fail',)), tmp_path=tmp_path)
    assert row['tests'] == 'fail' and D.tried(NEW)


def test_a_timeout_after_a_real_failure_does_not_reopen_the_sha(tmp_path, monkeypatch):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 5)
    D.write_log({'sha': MERGED, 'target': NEW, 'result': 'not-deployed', 'tests': 'fail'})
    D.write_log({'sha': MERGED, 'target': NEW, 'result': 'not-deployed', 'tests': 'timeout'})
    assert D.tried(NEW)


def test_a_child_process_past_its_timeout_is_a_timeout_not_a_final_failure(tmp_path, monkeypatch):
    """tangentswarm #604: the deploy of 03228ae1 failed one test only: its nested pytest ran past
    the test's own subprocess timeout on the loaded box. That is a hang, tried again."""
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 2)
    row, reports = deploy(HangFake(runs=('child',)), tmp_path=tmp_path)
    assert row['result'] == 'not-deployed' and row['tests'] == 'timeout'
    assert row['hung'] == CHILD and row['child_timeout'] is True
    assert f"a child process of {CHILD}" in row['detail']
    (why, key, pr), = reports
    assert f"timed out in a child process of {CHILD}" in why and 'tries it once more' in why
    assert key == f"deploy:{MERGED}:timeout:1"
    assert not D.tried(NEW) and not D.tried(MERGED)  # the next pass tries it again
    f = HangFake(runs=('pass',))
    row, _ = deploy(f, tmp_path=tmp_path)
    assert row['result'] == 'deployed' and f.head == NEW


def test_a_child_timeout_uses_the_same_tries_as_a_hang(tmp_path, monkeypatch):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 2)
    deploy(HangFake(runs=('child',)), tmp_path=tmp_path)
    row, reports = deploy(HangFake(runs=('timeout',)), tmp_path=tmp_path)
    assert row['tests'] == 'timeout' and 'no more automatic tries' in reports[0][0]
    assert D.tried(NEW)


@pytest.mark.parametrize('what', ['child+fail', 'child+error', 'fail', 'noreport'])
def test_a_child_timeout_with_another_failure_or_none_is_final(tmp_path, monkeypatch, what):
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 5)
    row, _ = deploy(HangFake(runs=(what,)), tmp_path=tmp_path)
    assert row['tests'] == 'fail' and 'child_timeout' not in row and D.tried(NEW)


def test_the_report_of_a_run_is_its_own_and_goes_after_it(tmp_path, monkeypatch):
    """A report left from an earlier run of the same target is never read: it is removed first.
    The report of a run is removed after it."""
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 5)
    f = HangFake(runs=('child',))
    row, _ = deploy(f, tmp_path=tmp_path)
    assert row['tests'] == 'timeout' and f.reports and not Path(f.reports[0]).exists()
    Path(f.reports[0]).write_text(CHILD_RUNS['child'])  # a stale report of the same target
    row, _ = deploy(HangFake(runs=('noreport',)), tmp_path=tmp_path)
    assert row['tests'] == 'fail' and 'child_timeout' not in row


def test_child_timeout_reads_the_junit_report(tmp_path):
    def read(text, tree=None):
        p = tmp_path / 'r.xml'
        p.write_text(text)
        return D.child_timeout(p, tree)
    assert read(CHILD_RUNS['child']) == CHILD
    for what in ('child+fail', 'child+error', 'fail'):
        assert read(CHILD_RUNS[what]) is None, what
    assert read(junit(('tests.test_x', 'test_t', 'failure', 'TimeoutExpired: x'))) == 'tests/test_x.py::test_t'
    assert read(junit(('tests.test_x.TestC', 'test_t', 'failure', TIMEOUT_MSG))) == 'tests/test_x.py::TestC::test_t'
    assert read('not xml') is None and D.child_timeout(tmp_path / 'none.xml') is None
    tree = tmp_path / 'tree'
    (tree / 'tests').mkdir(parents=True)
    (tree / 'tests' / 'test_x.py').write_text('')
    assert read(junit(('tests.test_x.TestC', 'test_t[a.b]', 'failure', TIMEOUT_MSG)), tree) == \
        'tests/test_x.py::TestC::test_t[a.b]'


LOUD_CHILD = """
import subprocess, sys, warnings
def test_ok():
    pass
def test_loud_child_times_out():
    print('x' * 4400)
    for i in range(25):
        warnings.warn(f"warning {i} " * 20)
    subprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'], timeout=0.5)
"""


def test_a_real_child_timeout_is_found_past_long_output_and_warnings(tmp_path):
    """Codex on PR #605: long captured output and a long warnings summary push the traceback out
    of the output tail. The JUnit report of a real pytest run still names the child timeout."""
    d = tmp_path / 'tree'
    (d / 'tests').mkdir(parents=True)
    (d / 'tests' / 'test_loud.py').write_text(LOUD_CHILD)
    report = tmp_path / 'r.xml'
    rc, out = D.run_watched([sys.executable, '-m', 'pytest', '-q', '-x', '-p', 'no:cacheprovider',
                             '--rootdir', str(d), f"--junitxml={report}", 'tests'],
                            cwd=str(d), env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'),
                            timeout=NESTED_WAIT, per_test=0, current=None)
    assert rc == 1, out
    assert D.child_timeout(report, d) == 'tests/test_loud.py::test_loud_child_times_out'


# -- run_watched, with real processes ---------------------------------------------------------

HANG = """
import os, sys, time
open(sys.argv[1], 'w').write(sys.argv[2] + '\\n')
print('started', flush=True)
time.sleep(60)
"""


def script(tmp_path, body, name='s.py'):
    p = tmp_path / name
    p.write_text(body)
    return p


def gone(pid, wait=5.0):
    end = time.time() + wait
    while time.time() < end:
        try:
            state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
        except OSError:
            return True
        if state == 'Z':
            return True
        time.sleep(0.05)
    return False


def test_a_test_past_the_per_test_limit_is_stopped_and_named(tmp_path):
    cur = tmp_path / 'current'
    s = script(tmp_path, HANG)
    t0 = time.monotonic()
    rc, out = D.run_watched([sys.executable, s, cur, HUNG], timeout=60, per_test=1, current=str(cur), poll=0.2)
    assert rc == 124 and time.monotonic() - t0 < 20
    assert 'started' in out and out.splitlines()[-1] == f"timed out: {HUNG} ran past the per-test timeout of 1s"


def test_the_whole_run_past_its_timeout_is_stopped(tmp_path):
    s = script(tmp_path, 'import time\nprint("up", flush=True)\ntime.sleep(60)\n')
    rc, out = D.run_watched([sys.executable, s], timeout=1, per_test=0, current=None, poll=0.2)
    assert rc == 124 and 'passed its timeout of 1s' in out.splitlines()[-1]


DAEMON = """
import os, sys, time
if os.fork() == 0:
    os.setsid()  # leaves the process group of the run
    for fd in (0, 1, 2):
        os.close(fd)
    open(sys.argv[1], 'w').write(str(os.getpid()))
    time.sleep(60)
    os._exit(0)
end = time.time() + 5
while not os.path.exists(sys.argv[1]) and time.time() < end:
    time.sleep(0.02)
print('parent done', flush=True)
"""


def test_a_forked_child_left_after_the_run_is_killed(tmp_path):
    """The Dec 9 hang: a pytest process stayed in do_wait for 3 hours after the run ended."""
    pidfile = tmp_path / 'child.pid'
    s = script(tmp_path, DAEMON)
    rc, out = D.run_watched([sys.executable, s, pidfile], timeout=60, per_test=0, current=None, poll=0.2)
    pid = int(pidfile.read_text())
    assert rc == 0 and 'parent done' in out and f'[{pid}]' in out
    assert gone(pid)


def test_a_hung_child_that_left_the_group_is_killed_on_a_timeout(tmp_path):
    pidfile = tmp_path / 'child.pid'
    s = script(tmp_path, DAEMON.replace("print('parent done', flush=True)", "time.sleep(60)"))
    rc, out = D.run_watched([sys.executable, s, pidfile], timeout=1, per_test=0, current=None, poll=0.2)
    assert rc == 124 and gone(int(pidfile.read_text()))


def test_another_process_is_never_killed(tmp_path):
    """Only the tagged processes of this run are killed, not a process outside it."""
    other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        s = script(tmp_path, 'print("ok")\n')
        rc, out = D.run_watched([sys.executable, s], timeout=60, per_test=0, current=None, poll=0.2)
        assert rc == 0 and 'killed' not in out and other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_a_hang_in_a_real_suite_is_named_with_its_stack(tmp_path):
    """End to end: this suite's conftest writes the running test, the deploy's watch stops the
    run past the per-test limit, and faulthandler shows where the test hung."""
    f = innerpytest.write(tmp_path, (
        "import time\n"
        "def test_fine():\n"
        "    pass\n"
        "def test_hangs_here():\n"
        "    time.sleep(120)\n"))
    cur = tmp_path / 'current'
    rc, out = D.run_watched(innerpytest.argv(f), cwd=str(f.parent), env=innerpytest.env(), timeout=NESTED_WAIT,
                            per_test=2, current=str(cur), poll=0.3)
    assert rc == 124, out
    assert out.splitlines()[-1] == 'timed out: test_inner.py::test_hangs_here ran past the per-test timeout of 2s'
    stack = out[out.index('the stacks at the timeout'):]
    assert 'test_inner.py", line 5 in test_hangs_here' in stack  # the dump shows where it hung
    assert not Path(f"{cur}{D.STACK_SUFFIX}").exists()
    assert D.current_test(cur)[0] == 'test_inner.py::test_hangs_here'


def test_a_missing_program_is_rc_127(tmp_path):
    rc, out = D.run_watched([str(tmp_path / 'nope')], timeout=5, per_test=0, current=None)
    assert rc == 127


def test_run_cmd_uses_the_watch_only_when_asked(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(D, 'run_watched', lambda argv, **kw: seen.append(kw) or (0, 'w'))
    assert D.run_cmd(['true'], timeout=5) == (0, '')
    assert D.run_cmd(['true'], timeout=5, watch={'per_test': 3, 'current': 'c'}) == (0, 'w')
    assert seen == [{'cwd': None, 'env': None, 'timeout': 5, 'per_test': 3, 'current': 'c'}]


def test_the_suite_env_keeps_no_live_setting_but_gets_the_watch_file(tmp_path, monkeypatch):
    monkeypatch.setenv('TANGENTSWARM_TEST_CURRENT', '/live/elsewhere')
    env = D.test_env()
    assert D.CURRENT_ENV not in env  # the live value never reaches the suite
    s = script(tmp_path, 'import os\nprint(os.environ.get("TANGENTSWARM_TEST_CURRENT"), os.environ.get("DEPLOY_TEST_RUN_TAG"))\n')
    before = dict(env)
    rc, out = D.run_watched([sys.executable, s], env=env, timeout=10, per_test=0, current=str(tmp_path / 'c'), poll=0.2)
    cur, tag = out.split()
    assert tag != os.environ.get(D.TAG_ENV)  # its own tag, also inside a tagged run
    assert rc == 0 and cur == str(tmp_path / 'c') and len(tag) == 32
    assert env == before  # the caller's env is not changed
    assert not Path(f"{tmp_path / 'c'}{D.STACK_SUFFIX}").exists()  # no stack file is left


def test_a_suite_that_a_signal_ended_is_no_red_main_and_has_a_limit_of_tries(tmp_path, monkeypatch):
    """tangentswarm #1013: no 'tests failed' for a run that has no result. Nothing is deployed."""
    from tangentswarm import mergesuite

    class Killed(Fake):
        def __call__(self, argv, cwd=None, env=None, timeout=None, watch=None):
            if [str(a) for a in argv][1:3] == ['-m', 'pytest']:
                Path(watch['current']).write_text(HUNG + '\n')
                return -9, '....'
            return super().__call__(argv, cwd=cwd, env=env, timeout=timeout, watch=watch)
    monkeypatch.setattr(D, 'TIMEOUT_TRIES', 1)
    monkeypatch.setattr(D, 'SIGNAL_TRIES', 2)  # #1025: a signal has its own count
    fake = Killed()
    row, reports = deploy(fake, tmp_path=tmp_path)
    assert row['tests'] == 'timeout' and fake.head == OLD
    assert 'SIGKILL' in row['detail'] and HUNG in row['detail'] and len(reports) == 1
    assert row in D.read_log() and not mergesuite.main_red(NEW)
    assert not D.tried(NEW)
    deploy(fake, tmp_path=tmp_path)
    assert D.tried(NEW)  # not again and again
