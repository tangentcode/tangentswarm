"""swarm-deploy: deploy tangentswarm main to the live checkout after a merge (tangentswarm #113).

Michal 2026-11-17: every merge into tangentswarm main goes live on its own, tests first,
with a rollback when the units do not come back right. Triggers:
  merge   swarm-webhook: a tangentcode/tangentswarm PR merged into main (action 'deploy')
  pass    swarm-promoted, every PASS_EVERY s: origin main is not live and no deploy of it
          was tried (a merge event lost during a restart, or never sent)

Both call start(sha): a transient user unit (systemd-run, unit deploy-tangentswarm-<sha12>)
runs `python -m tangentswarm.deploy run --sha SHA`. It is not inside any swarm unit, so the
restart of swarm-webhook or swarm-promoted cannot kill it. One deploy runs at a time (LOCK).

The run, on the live checkout ($SWARM_FLOW_LIVE, default ~/ver/tangentswarm.flow-live):
  1. git fetch origin main (again after a ref-lock race: fetchretry, #916). The target is
     origin/main; it must contain the merged sha. When the live HEAD already contains the
     target: nothing to do. A live checkout with local changes is never touched (a failure,
     reported).
  2. The test suite runs on the target in a scratch worktree (git worktree add --detach),
     not in the live checkout, so the services keep the old code. It runs with no service
     setting and with the non-default TEST_KNOBS (#360, #321). A failure: no deploy,
     the services stay on the old sha, one report. It is the fixed unit set (suiteparts, #1026) in
     parallel parts (#1003). The hourly run of main (hourlyci) runs every test. A tree that passed
     before the merge is not tested again. One suite runs at a time on the host: the run waits for
     the serial test lock (testslot.serial, #1025), and that wait is not in its timeouts. The log
     row's 'suite' has the set, the seconds and the 50 slowest tests.
  3. Pass: the live checkout goes to the target (git checkout --detach), the four UNITS are
     restarted, and after SETTLE s each must be active and swarm-unit-check must pass.
  4. Either fails: the live checkout goes back to the previous sha, the UNITS are restarted
     again and checked again, and one report names the failing sha. When only the old
     checkout's swarm-unit-check fails after the rollback, the target's own check is run on
     the units too; when it passes, the rollback counts (tangentswarm #323: a check bug that
     the target fixes must not report rollback-failed).
  5. Every run is one JSON line in LOG: time, sha, previous sha, test result, unit-check
     result, result.
  6. After a 'deployed' result, the web/ step (webdeploy, tangentswarm #401) builds and
     publishes the swarm status page and restarts its server when the bundle changed. Its
     outcome is the row's 'web' part; a web/ failure never rolls back the swarm deploy.

Reports go to swarmbot (alerts.wake_swarmbot: deduped by key, one per sha). A sha that LOG
already has a final result for is not deployed again by start(), so a failing merge is
reported once and stays undeployed until the next merge.

Hangs (tangentswarm #470): the suite runs in its own session (run_watched). It is stopped when
it passes TEST_TIMEOUT s, or when one test (tests/testwatch.py writes the running test to a file)
runs past PER_TEST_TIMEOUT s. Its stacks are dumped first, then every process of the run is
killed, also a forked child that left the group. The row is not-deployed with tests 'timeout'
and the test's name, and MethBot is woken. A timeout is a flaky hang, not a result: the next
pass tries the sha again, until TIMEOUT_TRIES of its runs timed out. tangentswarm #604: a run
whose one failure is a child process past its own timeout (subprocess.TimeoutExpired, a nested
pytest on a loaded box) counts as a timeout too (child_timeout), not as a final failure.

GitHub events during the restart: swarm-webhook writes each delivery to its inbox before it
answers 200, and its worker handles the inbox at start, so a delivery that was received is
handled after the restart (an inbox file is removed only after it was handled). A delivery
GitHub could not send while the port was closed is not sent again by GitHub; the regular
board passes of swarm-promoted (BOARD_EVERY, and PASS_EVERY for the deploy) pick up its
effect from the board state.

Signals (tangentswarm #1025): a suite that a signal ended (something outside the suite killed it)
has its own count, SIGNAL_TRIES, and does not use up the tries of a hang.

By hand (tangentswarm #1025): --skip-tests deploys SHA with no test run, also when it has no
automatic try left. SHA must be origin/main. The unit check and the rollback stay. It does not wait
for a deploy that waits for the test lock: only the switch of the live checkout has a lock of its own
(SWITCH_LOCK). The row has tests 'skipped'. The hourly run (hourlyci) still runs every test of main.

    swarm-deploy run --sha SHA [--pr N] [--skip-tests]     the deploy, in this process
    swarm-deploy start --sha SHA [--pr N] [--skip-tests]   the deploy, in its own transient unit
    swarm-deploy log [-n 20] [--slow]       the last deploys; --slow: with their slowest tests
"""
import argparse
from concurrent import futures
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from xml.etree import ElementTree

from . import fetchretry, localcfg, suiteparts, testslot
from .proc import signal_group

REPO = localcfg.SWARM_REPO
UNITS = ('swarm-mcp-apikey', 'swarm-mcp-oauth', 'swarm-promoted', 'swarm-webhook')
SETTLE = int(os.environ.get('SWARM_DEPLOY_SETTLE', '10'))       # s after a restart before the checks
TEST_TIMEOUT = int(os.environ.get('SWARM_DEPLOY_TEST_TIMEOUT', '900'))  # s for the whole suite (#470)
PER_TEST_TIMEOUT = int(os.environ.get('SWARM_DEPLOY_PER_TEST_TIMEOUT', '300'))  # s for one test (#470)
TIMEOUT_TRIES = int(os.environ.get('SWARM_DEPLOY_TIMEOUT_TRIES', '2'))  # test runs of a sha that may time out
SIGNAL_TRIES = int(os.environ.get('SWARM_DEPLOY_SIGNAL_TRIES', '5'))  # test runs of a sha that a signal may end (#1025)
SWITCH_LOCK = 'deploy-switch.lock'  # held while the live checkout moves and the units restart
CANCELED = 125  # run_watched's exit code of a part that was stopped because another part failed
WATCH_POLL = 5.0  # s between the looks at the running suite
CURRENT_ENV = 'TANGENTSWARM_TEST_CURRENT'  # tests/testwatch.py writes the running test's node id there
DUMP_SIGNAL = signal.SIGUSR2  # tests/testwatch.py: faulthandler dumps every thread's stack on it
STACK_SUFFIX = '.stack'  # tests/testwatch.py: the dump goes to the current file's path + this
TAG_ENV = 'DEPLOY_TEST_RUN_TAG'  # every process of one test run carries it (no SWARM_ prefix: kept by conftest)
PASS_EVERY = int(os.environ.get('SWARM_DEPLOY_PASS_EVERY', '300'))  # s between swarm-promoted's checks
UNIT_PREFIX = 'deploy-tangentswarm-'  # not swarm*: swarm-unit-check does not check the deploy itself
FINAL = ('deployed', 'not-deployed', 'rolled-back', 'rollback-failed', 'already-live', 'already-tried')
FORWARD = ('SWARM_', 'TANGENTSWARM_')  # env prefixes the deploy unit gets from its caller (Codex on PR #123)


def live_path():
    return os.path.realpath(os.path.expanduser(
        os.environ.get('SWARM_FLOW_LIVE') or str(localcfg.live_checkout())))


def state_dir():
    return Path(os.environ.get('SWARM_DEPLOY_STATE') or (Path.home() / '.local' / 'state' / 'swarm-flow'))


def log_path():
    return state_dir() / 'deploy.log'


def et_now(t=None):
    from .alerts import et_stamp
    return et_stamp(time.time() if t is None else t)


def read_log(path=None):
    """The deploy log rows (oldest first); a bad line is skipped."""
    out = []
    try:
        lines = Path(path or log_path()).read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def timed_out(row):
    """True for a run whose test run timed out (tangentswarm #470): a hang, not a failure."""
    return row.get('result') == 'not-deployed' and row.get('tests') == 'timeout'


SIGNALED = 'the test run was ended by a signal'  # the detail of such a row


def signaled(row):
    """True for a timed_out() run that a signal ended (#1025). A row from before has no 'signal'."""
    return timed_out(row) and bool(row.get('signal') or (row.get('detail') or '').startswith(SIGNALED))


def timeouts(sha, path=None, signal=False):
    """The number of runs of sha whose test run timed out, or with signal: that a signal ended."""
    return sum(1 for r in read_log(path)
               if sha in (r.get('sha'), r.get('target')) and timed_out(r) and signaled(r) == signal)


def tried(sha, path=None):
    """True when the log has a final result for sha, as the merged sha or as the fetched
    target (Codex on PR #123: a later merge can make the target differ from the merged sha,
    and the pass checks the target). tangentswarm #470: a test run that timed out is a flaky
    hang, not a result: the sha is tried again until TIMEOUT_TRIES of its runs timed out, or a
    signal ended SIGNAL_TRIES of them (#1025). An 'already-tried' row is no result of its own: it
    counts only while its target is tried."""
    rows = [r for r in read_log(path) if sha in (r.get('sha'), r.get('target')) and r.get('result') in FINAL]
    skipped = [r for r in rows if r['result'] == 'already-tried']
    return (any(not timed_out(r) for r in rows if r not in skipped)
            or timeouts(sha, path) >= TIMEOUT_TRIES or timeouts(sha, path, signal=True) >= SIGNAL_TRIES
            or any(tried(t, path) for t in {r.get('target') for r in skipped} - {sha, None}))


def rollbacks(sha, path=None):
    """The number of deploys of target sha that failed the unit check."""
    return sum(1 for r in read_log(path)
               if r.get('target') == sha and r.get('result') in ('rolled-back', 'rollback-failed'))


def write_log(row, path=None):
    path = Path(path or log_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        f.write(json.dumps(row) + '\n')


SCRUB_PREFIXES = ('SWARM_', 'TANGENTSWARM_')
# tangentswarm #321: no test may hardcode a config value. The deploy's test run sets these knobs
# to values that are neither the defaults nor the live ones (tests/conftest.py reads them from
# TANGENTSWARM_TEST_KNOBS before any import), so a test that assumes a default fails here, at
# review time on the PR's own run, and not on the next config change on the host.
# A local run (pytest with no knobs) keeps the defaults, so both sides are run.
TEST_KNOBS = os.environ.get('SWARM_DEPLOY_TEST_KNOBS', ','.join([
    'SWARM_P6_LIVE_TARGET=7', 'SWARM_MAX_CLAUDES=13', 'SWARM_CONFLICT_MAX_CLAUDES=12',
    'SWARM_CONFLICT_AVAIL_MIN_GB=2.5', 'SWARM_NEW_SLOTS=5', 'SWARM_NEW_SLOTS_SHORT=6',
    'SWARM_REWORK_SLOTS=4', 'SWARM_READY_TARGET=8', 'SWARM_STAGING_FLOOR=3',
    'SWARM_LOAD_PER_CPU=2.5', 'SWARM_CURSOR_MAX=3',
    'SWARM_CURSOR_MODEL=deploy-test-model',
    'SWARM_P6_FAIL_BACKOFF=1500', 'SWARM_P6_FAIL_BACKOFF_MAX=9000', 'SWARM_P6_FAIL_WINDOW=600',  # #420
    'SWARM_SECONDARY_WAIT=95', 'SWARM_SPOOL_HOLD_MAX=7300', 'SWARM_DRAFT_HOLD_MAX=7400',  # #452
    'SWARM_LIMITQ_SLACK=9', 'SWARM_LIMITQ_CHECK=7', 'SWARM_LIMITQ_PROBE=75', 'SWARM_LIMITQ_MAX_AGE=20000',  # #520
    'SWARM_GH_PAUSE_SLACK=8', 'SWARM_GH_PAUSE_MAX=4100',  # #551
    'SWARM_PLACE_JOB_RECHECK=420', 'SWARM_PLACE_JOB_WAIT=1500', 'SWARM_PLACE_JOB_TIMEOUT=5400',  # #475
    'SWARM_PREMERGE_EVERY=45',  # #795
    'SWARM_NUDGE_WAIT=660', 'SWARM_BUSY_WAIT=1900',  # #479
    'SWARM_RESUME_FULL_MAX_TOKENS=123456',  # #476
    'SWARM_QUEUE_RETRY=70', 'SWARM_QUEUE_REFUSALS=4',  # #498
    'SWARM_NEW_ISSUE_GRACE=17',  # #502
    'SWARM_BOARDS_TTL=140',  # #558
    'SWARM_P6_BACKLOG_TTL=130', 'SWARM_BOARD_STORE_EVERY=45', 'SWARM_BOARD_STORE_RECONCILE=70000',
    'SWARM_BOARD_STORE_RETRY=1700',  # #902
    'SWARM_PR_CACHE_TTL=40', 'SWARM_GQL_BUDGET=1300',  # #568
    'SWARM_CODEX_ROUND_FLAG=3',  # #583
    'SWARM_SPOOL_TRANSIENT_WAIT=47',  # #751
    'SWARM_REPO_DEPLOY_TRIES=4',  # #689
    'SWARM_CLEANUP_RETRY=70', 'SWARM_CLEANUP_BACKOFF_MAX=5000', 'SWARM_CLEANUP_GIVE_UP=90000',  # #714
    'SWARM_MINBOT_LOST_AFTER=420', 'SWARM_GATE_CLAIM_MAX_AGE=2400',  # #754
    'SWARM_START_FAIL_N=4', 'SWARM_START_FAIL_REMIND=9000',  # #868
    'SWARM_MERGE_SUITE_TRIES=3', 'SWARM_MERGE_SUITE_RETRY=2100',  # #977
    'SWARM_DEPLOY_SIGNAL_TRIES=4',  # #1025
    'SWARM_SAME_ROUNDS=4',  # #1068
]))


def test_env(environ=None, knobs=None):
    """tangentswarm #360: the environment for the deploy's test run. The live service settings
    (SWARM_CURSOR_MODEL, SWARM_P6_LIVE_TARGET, the state paths ...) must not reach the suite, so
    every SWARM_* and TANGENTSWARM_* variable is dropped. The rest (PATH, HOME ...) stays.
    tangentswarm #321: TANGENTSWARM_TEST_KNOBS carries the non-default knobs (TEST_KNOBS)."""
    environ = os.environ if environ is None else environ
    env = {k: v for k, v in environ.items() if not k.startswith(SCRUB_PREFIXES)}
    knobs = TEST_KNOBS if knobs is None else knobs
    if knobs:
        env['TANGENTSWARM_TEST_KNOBS'] = knobs
    return env


def run_cmd(argv, cwd=None, env=None, timeout=300, watch=None):
    """(returncode, output tail). Never raises: a timeout or a missing program is rc 124/127.
    watch: dict(per_test=s, current=path) runs a test suite with run_watched instead."""
    if watch:
        return run_watched(argv, cwd=cwd, env=env, timeout=timeout, **watch)
    try:
        r = subprocess.run([str(a) for a in argv], cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    except OSError as e:
        return 127, f"{type(e).__name__}: {e}"
    return r.returncode, ((r.stdout or '') + (r.stderr or '')).strip()[-2000:]


class NotStarted(RuntimeError):
    """The test suite did not start for a reason of the host: no test ran (tangentswarm #985)."""


DIED = 'the suite got signal '


def died(rc, test, out):
    """The output of a run that a signal ended (tangentswarm #1013): the signal and the test that
    ran then, before the end of the output."""
    try:
        name = signal.Signals(-rc).name
    except ValueError:
        name = 'unknown'
    return f"{DIED}{-rc} ({name}) and ended in {test or 'an unknown test'}: no result. {out[-200:]}"


NO_PYTEST = re.compile(r'\S+: No module named pytest\b.*')  # the whole output of `python -m pytest` then


def not_started(rc, out):
    """True when a test command ended before pytest ran: no such program (run_watched's 127), or
    a Python with no pytest. The whole output must say so: a test can print the same line."""
    return rc == 127 or (rc == 1 and NO_PYTEST.fullmatch(out.strip()) is not None)


def suite_python():
    """A Python that has pytest, whichever process asks (tangentswarm #985: a Ready sweep ran as
    /usr/bin/python3, which has none), or None. $TANGENTSWARM_PYTHON, then the services' Python
    ([swarm] python), then the Python of this process."""
    for py in dict.fromkeys((os.environ.get('TANGENTSWARM_PYTHON'), str(localcfg.swarm_python()), sys.executable)):
        # no PYTHONPATH of the caller: the suite does not get it
        if py and run_cmd([py, '-c', 'import pytest'], cwd='/', env=dict(test_env(), PYTHONPATH=''), timeout=30)[0] == 0:
            return py
    return None


def tagged(tag, proc=Path('/proc')):
    """The pids whose environment carries TAG_ENV=tag: every process of one test run, also one
    that left the process group (setsid) or was forked from pytest."""
    want, out = f"{TAG_ENV}={tag}".encode(), []
    try:
        entries = list(proc.iterdir())
    except OSError:
        return out
    for d in entries:
        if not d.name.isdigit():
            continue
        try:
            if want in (d / 'environ').read_bytes().split(b'\0'):
                out.append(int(d.name))
        except OSError:
            continue
    return out


def child_timeout(report, tree=None):
    """tangentswarm #604: the node id of the one failed test when its only failure is a child
    process that ran past its own timeout (subprocess.TimeoutExpired), else None. Such a run is
    a hang of a loaded box, like a run past the per-test timeout: the deploy tries the sha again
    (TIMEOUT_TRIES), it is not a final failure. A run with another failure or an error stays
    final. It reads pytest's JUnit XML report (report), never the output tail: long captured
    output or a long warnings summary can push the traceback out of the tail (Codex on PR #605).
    No report, or one that does not parse, is None."""
    try:
        root = ElementTree.parse(report).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    failed, errors = [], 0
    for case in root.iter('testcase'):
        errors += len(case.findall('error'))
        failed += [(case, f) for f in case.findall('failure')]
    if errors or len(failed) != 1:
        return None
    case, failure = failed[0]
    if not (failure.get('message') or '').startswith(('subprocess.TimeoutExpired:', 'TimeoutExpired:')):
        return None
    return node_id(case.get('classname') or '', case.get('name') or '', tree)


def node_id(classname, name, tree=None):
    """The pytest node id of a JUnit test case: tests.test_x.TestC + test_y is
    tests/test_x.py::TestC::test_y. The module is the longest prefix that is a file in tree."""
    parts = classname.split('.')
    for i in range(len(parts), 0, -1):
        path = '/'.join(parts[:i]) + '.py'
        if tree is not None and Path(tree, path).is_file():
            return '::'.join([path, *parts[i:], name])
    i = len(parts)  # no tree to look in: the classes are the parts that start upper case
    while i > 1 and parts[i - 1][:1].isupper():
        i -= 1
    return '::'.join(['/'.join(parts[:i]) + '.py', *parts[i:], name])


def current_test(path):
    """(node id, seconds since it started) of the running test, from tests/testwatch.py's file;
    (None, None) when there is none."""
    try:
        st = os.stat(path)
        with open(path) as f:
            return f.read().strip() or None, time.time() - st.st_mtime
    except (OSError, TypeError):
        return None, None


def run_watched(argv, cwd=None, env=None, timeout=TEST_TIMEOUT, per_test=PER_TEST_TIMEOUT, current=None,
                poll=None, proc=Path('/proc'), kill=os.kill, killpg=signal_group, clock=time.monotonic,
                cancel=None, fds=()):
    """tangentswarm #470: run the test suite with a hard timeout and a per-test timeout.
    The suite runs in its own session, and each of its processes carries a TAG_ENV tag. When the
    whole run passes timeout s, or one test (the `current` file of tests/testwatch.py) runs past
    per_test s, the pytest process gets DUMP_SIGNAL (its stacks go to the output), then the
    process group and every tagged process are killed: rc 124, the last line names the test.
    After any run, a tagged process that is still alive (a forked child that hangs on) is killed.
    cancel: a threading.Event that stops the run (rc CANCELED): another part of the suite failed.
    fds: the files of the serial test lock, which the suite holds too. (rc, output tail)."""
    tag = uuid.uuid4().hex
    env = dict(os.environ if env is None else env, **{TAG_ENV: tag})
    if current:
        env[CURRENT_ENV] = str(current)
    try:
        p = subprocess.Popen([str(a) for a in argv], cwd=cwd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True, pass_fds=tuple(fds))
    except OSError as e:
        return 127, f"{type(e).__name__}: {e}"
    start, chunks, why = clock(), [], None
    while True:
        try:
            out, _ = p.communicate(timeout=poll or WATCH_POLL)
            chunks.append(out or '')
            break
        except subprocess.TimeoutExpired:
            pass
        if cancel is not None and cancel.is_set():
            _kill_run(p, tag, proc, kill, killpg, dump=False)
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
            _read_stack(current)
            return CANCELED, 'stopped: another part of the suite failed'
        test, age = current_test(current) if current else (None, None)
        if clock() - start > timeout:
            why = f"the test run passed its timeout of {timeout}s (running: {test or 'unknown test'})"
        elif per_test and age is not None and age > per_test and test and not test.startswith('('):
            why = f"{test} ran past the per-test timeout of {per_test}s"
        if why:
            break
    left = _kill_run(p, tag, proc, kill, killpg, dump=why is not None)
    if why:
        try:
            out, _ = p.communicate(timeout=10)
            chunks.append(out or '')
        except subprocess.TimeoutExpired as e:  # a process that left the group holds the pipe
            chunks.append(e.output.decode(errors='replace') if isinstance(e.output, bytes) else (e.output or ''))
            p.kill()
        text = ''.join(chunks).strip()[-1500:]
        stack = _read_stack(current)
        if stack:
            text += f"\nthe stacks at the timeout (newest frame first):\n{stack[:2500]}"
        return 124, f"{text}\ntimed out: {why}"
    _read_stack(current)  # no timeout: the (empty) stack file goes
    text = ''.join(chunks).strip()
    if left:
        text += f"\nkilled {len(left)} process(es) of the test run that were still alive after it: {left}"
    return p.returncode, text[-2000:]


def _read_stack(current):
    """The faulthandler dump of tests/testwatch.py for current, or ''. The file is removed."""
    if not current:
        return ''
    path = f"{current}{STACK_SUFFIX}"
    try:
        text = Path(path).read_text(errors='replace').strip()
        os.unlink(path)
    except OSError:
        return ''
    return text


def _kill_run(p, tag, proc, kill, killpg, dump):
    """Kill what is left of one test run. dump: first ask pytest for its stacks (DUMP_SIGNAL).
    Returns the tagged pids that were killed."""
    if dump and p.poll() is None:
        try:
            kill(p.pid, DUMP_SIGNAL)
        except OSError:
            pass
        try:
            p.wait(3)  # the stacks are written; pytest does not exit on the signal
        except subprocess.TimeoutExpired:
            pass
    if p.poll() is None:  # the group still has its leader: its pid cannot be reused yet
        try:
            killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
    left = [pid for pid in tagged(tag, proc) if pid != p.pid]
    for pid in left:
        try:
            kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return left


class Deploy:
    """One deploy of one merged sha. Every side effect is an injected callable or a method,
    so the tests run with no git, systemd or network.
      run(argv, cwd=None, env=None, timeout=...) -> (rc, output)
      report(why, key, pr) -> a note line"""

    def __init__(self, sha, pr=None, live=None, run=run_cmd, report=None, sleep=time.sleep, now=time.time,
                 log=None, python=None, scratch=None, web=None, skip_tests=False):
        self.sha, self.pr = sha, pr
        self.skip_tests = skip_tests  # a deploy by hand with no test run (#1025)
        self.live = live or live_path()
        self._run, self.sleep, self.now = run, sleep, now
        self._report = report
        self.log = log
        self.python = python or sys.executable
        self.scratch = Path(scratch) if scratch else state_dir() / 'deploy-test'
        self.notes = []
        self.suite = None  # how the last tests() ran: the 'suite' part of the log row (#1003)
        self.fds = None  # the files of the serial test lock while turn() holds it
        self.saved = False  # the log has the row of this deploy
        self.waited = 0  # s that turn() waited for it
        self.check_failed = False  # the last restart() failed only at swarm-unit-check
        self.web = web  # a webdeploy.WebDeploy, or None: no web/ step (the tests' default)

    def git(self, *args, timeout=300):
        return self._run(['git', '-C', self.live, *args], timeout=timeout)

    def rev(self, ref):
        rc, out = self.git('rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}')
        return out.strip().splitlines()[-1] if rc == 0 and out.strip() else None

    def contains(self, new, old):
        """True when commit new contains commit old (old is an ancestor of new, or the same)."""
        return new == old or self.git('merge-base', '--is-ancestor', old, new)[0] == 0

    def report(self, why, key=None):
        key = key or f"deploy:{self.sha}"
        if self._report:
            return self._report(why, key, self.pr)
        from . import alerts, webhook
        note = alerts.wake_swarmbot(why, key, pr=self.pr, kind='deploy')
        webhook.drain_posts(60)
        return note

    # -- the steps --------------------------------------------------------------------------
    @contextlib.contextmanager
    def turn(self, polite=False):
        """Hold the serial test lock (testslot.serial). A caller that reads main or a PR head for its
        run takes it first: the wait can be long. Inside it, tests() does not take it again."""
        if self.fds is not None:
            yield
            return
        t0 = time.monotonic()
        with testslot.serial(polite=polite) as fds:
            self.fds, self.waited = fds, round(time.monotonic() - t0)
            try:
                yield
            finally:
                self.fds = None

    def tests(self, target, full=False, timeout=None):
        """(passed, output, hung, child) of the unit set on target, in a scratch worktree. hung
        is None, or the node id of the test that ran when the run timed out ('' when unknown).
        child: hung is the one failed test, failed by a child process past its own timeout
        (child_timeout, tangentswarm #604). Raises NotStarted when no test could run.
        A suite that a signal ended (tangentswarm #1013) has no result: it counts as hung.
        full: every test, also after a failure, and never an old result (hourlyci). self.suite tells
        what ran. The wait for the serial test lock is before the run, so no timeout has it."""
        self.suite = None
        dig = suiteparts.digest(self.python, TEST_KNOBS)
        tree = suiteparts.tree_of(self.live, target)
        try:
            if full or not self.reuse(tree, dig):
                with self.turn():
                    if full or not self.reuse(tree, dig):  # again: a run of this tree can end in the wait
                        return self.run_suite(target, tree, dig, full, timeout or TEST_TIMEOUT)
        except testslot.SlotTimeout as e:
            raise NotStarted(str(e)) from None
        return True, f"the tree {tree[:12]} passed before", None, False

    def reuse(self, tree, dig):
        """True when this tree passed before."""
        known = suiteparts.passed(state_dir(), tree, dig)
        if known:
            self.suite = {'mode': 'reused', 'seconds': 0, 'of': known}
        return known is not None

    def run_suite(self, target, sha, dig, full, timeout):
        """tests(), under the lock. sha: the git tree of target."""
        from .localtests import mem_available
        tree = self.scratch / target[:12]
        self.drop_tree(tree)
        tree.parent.mkdir(parents=True, exist_ok=True)
        rc, out = self.git('worktree', 'add', '--detach', str(tree), target)
        if rc:
            return False, f"git worktree add failed: {out[-300:]}", None, False
        left = []
        try:
            picked = suiteparts.files(tree, full)
            if not picked and tree.is_dir():  # pytest with no file name would run every test
                return False, 'the tree has no test file for this run', None, False
            groups = suiteparts.parts(picked, suiteparts.seconds(state_dir(), tree, picked), mem=mem_available())
            begun = time.monotonic()
            results, ran = self.run_parts(target, tree, groups, left, full, timeout)
            times = [(s, node) for s, node, _ in ran]
            self.suite = {'mode': 'full' if full else 'unit', 'seconds': round(time.monotonic() - begun),
                          'waited': self.waited, 'parts': len(groups), 'files': len(picked),
                          'all': len(suiteparts.test_files(tree)), 'tests': len(ran),
                          'failed': [node for _, node, ok in ran if not ok], 'slowest': suiteparts.slowest(times)}
            passed, out, hung, child = self.verdict(results)
            try:
                suiteparts.learn(state_dir(), times, tree)
                if passed and sha:
                    suiteparts.save(state_dir(), sha, dig, self.suite)
            except OSError as e:  # no record: the next run of this tree runs the tests again
                self.suite['record'] = f'not saved: {e}'
            return passed, out, hung, child
        finally:
            self.drop_tree(tree)
            for path in left:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def run_parts(self, target, tree, groups, left, full, timeout):
        """Run each group of test files in its own pytest, all at the same time. The first part that
        fails stops the others, but not in a full run. Returns ([(rc, output, hung, child)],
        [(seconds, test, passed)]). left gets each file that the parts write."""
        stop = threading.Event()

        def part(i, group):
            stem = self.scratch / (target[:12] if len(groups) == 1 else f"{target[:12]}.{i}")
            current, report = Path(f"{stem}.current"), Path(f"{stem}.junit.xml")
            left.extend((current, report))
            for path in (current, report):
                path.unlink(missing_ok=True)  # never the file of an earlier run
            env = dict(test_env(), PYTHONPATH=str(tree), PYTHONDONTWRITEBYTECODE='1')
            rc = None
            try:
                rc, out = self._run([self.python, '-m', 'pytest', '-q', *([] if full else ['-x']), '-p', 'no:cacheprovider',
                                     f"--junitxml={report}", *group], cwd=str(tree), env=env, timeout=timeout,
                                    watch=dict(per_test=PER_TEST_TIMEOUT, current=str(current), cancel=stop,
                                               fds=self.fds or ()))
            finally:
                if rc != 0 and not full:  # also when it raised
                    stop.set()
            if not_started(rc, out):
                raise NotStarted(f"the test suite did not start with {self.python}: {out[-300:]}")
            hung = (current_test(current)[0] or '') if rc == 124 or rc < 0 else None
            if rc < 0:
                out = died(rc, hung, out)
            child = None if rc in (0, 124, CANCELED) or rc < 0 else child_timeout(report, tree)
            return ((rc, out, hung if child is None else child, child is not None),
                    suiteparts.cases(report, lambda c, n: node_id(c, n, tree)))
        with futures.ThreadPoolExecutor(len(groups)) as pool:
            jobs = [pool.submit(part, i, g) for i, g in enumerate(groups)]
            try:
                done = [j.result() for j in jobs]
            except BaseException:  # a stop of this process too: no part stays behind
                stop.set()
                raise
        return [d[0] for d in done], [c for d in done for c in d[1]]

    @staticmethod
    def verdict(results):
        """(passed, output, hung, child) of all parts. A real failure wins over a hang: the sha is
        then final. A stopped part says nothing about the tree."""
        bad = [r for r in results if r[0] not in (0, CANCELED)]
        if not bad:
            return all(r[0] == 0 for r in results), results[-1][1], None, False
        rc, out, hung, child = min(bad, key=lambda r: r[2] is not None)
        return False, out, hung, child

    def drop_tree(self, tree):
        self.git('worktree', 'remove', '--force', str(tree))
        if Path(tree).exists():
            shutil.rmtree(tree, ignore_errors=True)
        self.git('worktree', 'prune')

    def restart(self):
        """(ok, why): restart the UNITS; after SETTLE s each is active and swarm-unit-check passes."""
        rc, out = self._run(['systemctl', '--user', 'restart', *UNITS], timeout=120)
        if rc:
            return False, f"systemctl restart failed: {out[-300:]}"
        self.sleep(SETTLE)
        rc, out = self._run(['systemctl', '--user', 'is-active', *UNITS], timeout=60)
        states = out.split()
        down = [f"{u} {s}" for u, s in zip(UNITS, states) if s != 'active']
        if rc or down or len(states) != len(UNITS):
            return False, 'not active: ' + (', '.join(down) or out[-200:] or f"is-active exit {rc}")
        env = dict(os.environ, TANGENTSWARM_PYTHON=self.python, SWARM_FLOW_LIVE=self.live)
        rc, out = self._run([os.path.join(self.live, 'bin', 'swarm-unit-check')], env=env, timeout=120)
        if rc:
            self.check_failed = True
            return False, f"swarm-unit-check failed (exit {rc}): {out[-600:]}"
        return True, 'units active, swarm-unit-check ok'

    def target_check(self, target):
        """(passed, output) of the unit check of target, on the units as they run now. After a
        rollback the live checkout holds the old check again: a check bug that target fixes
        (tangentswarm #323: an inactive transient unit) must not make the rollback fail."""
        tree = self.scratch / f"{target[:12]}-check"
        self.drop_tree(tree)
        tree.parent.mkdir(parents=True, exist_ok=True)
        rc, out = self.git('worktree', 'add', '--detach', str(tree), target)
        if rc:
            return False, f"git worktree add failed: {out[-300:]}"
        try:
            env = dict(os.environ, PYTHONPATH=str(tree), PYTHONDONTWRITEBYTECODE='1', SWARM_FLOW_LIVE=self.live)
            rc, out = self._run([self.python, '-m', 'tangentswarm.unitcheck'], cwd=str(tree), env=env, timeout=120)
            return rc == 0, out
        finally:
            self.drop_tree(tree)

    def run(self):
        """The deploy. Returns the log row."""
        row = {'at': et_now(self.now()), 'sha': self.sha, 'pr': self.pr, 'target': None, 'prev': None,
               'tests': None, 'unit_check': None, 'result': None, 'detail': ''}
        try:
            self.steps(row)
        except Exception as e:
            self.broke(row, e)
        if not self.saved:
            self.save(row)
        return row

    def broke(self, row, e):
        row['result'] = row['result'] or 'error'
        row['detail'] = f"{row['detail']}; {type(e).__name__}: {str(e)[:300]}".strip('; ')
        self.report(f"tangentswarm deploy of {self.sha[:8]} failed: {row['detail']}")

    def save(self, row):
        row['done_at'] = et_now(self.now())
        write_log(row, self.log)
        self.saved = True

    def steps(self, row):
        # tangentswarm #916: another worktree's fetch can hold or move origin/main at the same time
        rc, out = fetchretry.retry(lambda: self.git('fetch', '--quiet', 'origin', 'main', timeout=120),
                                   lambda r: r[1] if r[0] else '', self.sleep)
        if rc:
            raise RuntimeError(f"git fetch failed: {out[-300:]}")
        target = self.rev('FETCH_HEAD')
        with lock(SWITCH_LOCK):  # never the HEAD of a switch that can still roll back
            prev, rolled = self.rev('HEAD'), rollbacks(target, self.log)
        row['target'], row['prev'] = target, prev
        if not target or not prev:
            raise RuntimeError(f"cannot read the shas (origin main {target}, live HEAD {prev})")
        if not self.contains(target, self.sha):
            raise RuntimeError(f"origin main {target[:8]} does not contain {self.sha[:8]}")
        if self.contains(prev, target):
            row['result'] = 'already-live'
            row['detail'] = f"the live HEAD {prev[:8]} already contains {target[:8]}"
            return
        if self.skip_tests and target != self.sha:  # no commit goes live untested that nobody named
            raise RuntimeError(f"--skip-tests deploys only origin main, which is {target}, not {self.sha}")
        if not self.skip_tests and tried(target, self.log):  # checked under the lock: a queued job never repeats a failed target
            row['result'] = 'already-tried'
            row['detail'] = f"a deploy of {target[:8]} already ran (see {self.log or log_path()}): not again"
            return
        rc, out = self.git('status', '--porcelain', '--untracked-files=no')
        if rc or out.strip():
            row['result'] = 'not-deployed'
            row['detail'] = f"the live checkout {self.live} has local changes: not touched"
            self.report(f"tangentswarm deploy of {target[:8]} not done: {row['detail']}")
            return
        if self.skip_tests:
            row['tests'] = 'skipped'
            self.switch(row, target, prev, rolled)
            return
        ok, out, hung, child = self.tests(target)
        row['suite'] = self.suite
        row['tests'] = 'pass' if ok else 'timeout' if hung is not None else 'fail'
        if hung is not None:
            # tangentswarm #470: a hang is not a test failure: name the test, and let the next
            # pass try the sha again until TIMEOUT_TRIES of its runs timed out. #1025: a signal
            # comes from outside the suite, so those runs have a count of their own
            row['result'] = 'not-deployed'
            row['hung'] = hung or None
            # tangentswarm #604: or the one failure was a child process of hung past its own timeout
            if child:
                row['child_timeout'] = True
            where = f"a child process of {hung}" if child else (hung or 'an unknown test')
            row['signal'] = sig = out.startswith(DIED)
            how = 'was ended by a signal' if sig else 'timed out'
            row['detail'] = f"{SIGNALED if sig else 'the test run timed out'} in {where}: " + out[-800:]
            n = timeouts(target, self.log, signal=sig) + 1  # this run is not in the log yet
            again = n < (SIGNAL_TRIES if sig else TIMEOUT_TRIES)
            self.report(f"tangentswarm main {target[:8]}: the test run {how} in {where}: "
                        f"not deployed, the services stay on {prev[:8]}. "
                        + ('The next deploy pass tries it once more. ' if again else
                           f"{n} runs had no result: no more automatic tries. ") + out[-400:],
                        key=f"deploy:{self.sha}:{'signal' if sig else 'timeout'}:{n}")  # each timeout wakes MethBot: not deduped away
            return
        if not ok:
            row['result'] = 'not-deployed'
            row['detail'] = 'tests failed: ' + out[-800:]
            self.report(f"tangentswarm main {target[:8]} failed its tests: not deployed, the services stay on "
                        f"{prev[:8]}. {out[-600:]}")
            return
        self.switch(row, target, prev, rolled)

    def switch(self, row, target, prev, rolled):
        """Move the live checkout to target, restart and check the units, roll back on a failure.
        One switch at a time: a deploy by hand does not hold the deploy lock (run). The row is in the
        log before the lock is free, so the next holder sees how this one ended. rolled: rollbacks()
        of target at the start."""
        with lock(SWITCH_LOCK):
            try:
                self._switch(row, target, prev, rolled)
            except Exception as e:
                self.broke(row, e)
            self.save(row)

    def _switch(self, row, target, prev, rolled):
        if rollbacks(target, self.log) > rolled:  # also for a deploy by hand: it was asked for before that
            row['result'] = 'already-tried'
            row['detail'] = f"another deploy of {target[:8]} failed its unit check meanwhile: not again"
            return
        now = self.rev('HEAD')  # again: the wait for the test lock can take hours
        if now and now != prev and self.contains(now, target):
            row['result'] = 'already-live'
            row['detail'] = f"another deploy made {now[:8]} live, which contains {target[:8]}"
            return
        if not self.skip_tests and tried(target, self.log):
            row['result'] = 'already-tried'
            row['detail'] = f"another deploy of {target[:8]} ended during the tests: not again"
            return
        if now != prev:
            raise RuntimeError(f"the live checkout moved from {prev[:8]} to {now} during the tests: not touched")
        rc, out = self.git('checkout', '--quiet', '--detach', target)
        if rc:
            raise RuntimeError(f"git checkout {target[:8]} failed: {out[-300:]}")
        ok, why = self.restart()
        row['unit_check'] = 'pass' if ok else 'fail'
        if ok:
            row['result'] = 'deployed'
            row['detail'] = why
            if self.web:
                row['web'] = self.web.step(self, target)
            return
        self.rollback(row, target, prev, why)

    def rollback(self, row, target, prev, why):
        rc, out = self.git('checkout', '--quiet', '--detach', prev)
        if rc:
            row['result'] = 'rollback-failed'
            row['detail'] = f"{why}; git checkout {prev[:8]} failed: {out[-300:]}"
        else:
            self.check_failed = False
            ok, back = self.restart()
            if not ok and self.check_failed:
                # only the old checkout's unit check failed: ask target's check (tangentswarm #323)
                ok, out = self.target_check(target)
                back = (f"{back}; the unit check of {target[:8]} passes" if ok
                        else f"{back}; the unit check of {target[:8]} fails too: {out[-300:]}")
            row['rollback_check'] = 'pass' if ok else 'fail'
            row['result'] = 'rolled-back' if ok else 'rollback-failed'
            row['detail'] = f"{why}; after the rollback to {prev[:8]}: {back}"
        self.report(f"tangentswarm main {target[:8]} failed the unit check after its restart ({why}). "
                    f"Rolled back to {prev[:8]}: {row['result']}.")


def lock(name='deploy.lock'):
    path = state_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, 'a')
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def run(sha, pr=None, **kw):
    """One deploy under the deploy lock. Returns the log row. A deploy with skip_tests does not take
    that lock: its holder can wait hours for the test lock. Deploy.switch has a lock for both."""
    with contextlib.nullcontext() if kw.get('skip_tests') else lock():
        if 'web' not in kw:
            from . import webdeploy
            kw['web'] = webdeploy.from_env(state_dir())
        return Deploy(sha, pr, **kw).run()


def start(sha, pr=None, run=run_cmd, log=None, skip_tests=False):
    """Start the deploy of sha in its own transient user unit. Returns a note line."""
    if not sha or len(sha) != 40:
        return f"no deploy: a full sha is needed (got {sha!r})"
    if not skip_tests and tried(sha, log):
        return f"no deploy: {sha[:8]} was already tried (see {log or log_path()})"
    live = live_path()
    # Codex on PR #123: the unit gets the caller's environment from the user manager, not from
    # this process, so the settings this process resolved (the live checkout, the log and lock
    # dir) and every SWARM_* / TANGENTSWARM_* setting are passed on explicitly
    from .gatelock import detached_env
    env = detached_env(os.environ, FORWARD)  # never a lock-held marker (Codex on PR #229)
    env.update(PYTHONPATH=live, PATH=os.environ.get('PATH', '/usr/bin:/bin'), SWARM_FLOW_LIVE=live,
               SWARM_DEPLOY_STATE=str(Path(log).parent if log else state_dir()))
    unit = f"{UNIT_PREFIX}{sha[:12]}" + ('-now' if skip_tests else '')  # the automatic one can wait for the test lock
    argv = ['systemd-run', '--user', '--quiet', '--collect', f'--unit={unit}',
            f'--working-directory={live}', *(f'--setenv={k}={v}' for k, v in sorted(env.items())),
            sys.executable, '-m', 'tangentswarm.deploy', 'run', '--sha', sha]
    if pr:
        argv += ['--pr', str(pr)]
    if skip_tests:
        argv.append('--skip-tests')
    rc, out = run(argv, timeout=60)
    if rc:
        if 'already' in out:
            return f"a deploy of {sha[:8]} is already running"
        return f"the deploy of {sha[:8]} did not start: {out[-200:]}"
    return f"deploy of {sha[:8]} started (unit {unit}; log {log or log_path()})"


def is_live(sha, run=run_cmd):
    """True when the live HEAD already contains sha (tangentswarm #308: a replayed merge event
    never starts a deploy of a sha that is live). A local git read: False when it cannot tell."""
    live = live_path()
    if not sha or len(sha) != 40 or not os.path.isdir(live):
        return False
    rc, _ = run(['git', '-C', live, 'merge-base', '--is-ancestor', sha, 'HEAD'], timeout=30)
    return rc == 0


def pass_check(run=run_cmd, begin=None, log=None):
    """swarm-promoted's regular pass: when origin main is not in the live HEAD and no deploy
    of it was tried, start one. git ls-remote only: no API quota. Returns a note or None."""
    live = live_path()
    if not os.path.isdir(live):
        return None
    rc, out = run(['git', '-C', live, 'ls-remote', 'origin', 'refs/heads/main'], timeout=60)
    main = out.split()[0] if rc == 0 and out.strip() else ''
    if len(main) != 40:
        return None
    rc, head = run(['git', '-C', live, 'rev-parse', 'HEAD'], timeout=30)
    if rc == 0 and head.strip() == main:
        return None
    if tried(main, log):
        return None
    return (begin or start)(main)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-deploy', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['run', 'start', 'log'])
    ap.add_argument('--sha')
    ap.add_argument('--pr', type=int)
    ap.add_argument('-n', type=int, default=20)
    ap.add_argument('--slow', action='store_true', help='log: also the slowest tests of each run')
    ap.add_argument('--skip-tests', action='store_true',
                    help='run, start: deploy origin main by hand with no test run; the unit check and the rollback stay')
    a = ap.parse_args(argv)
    if a.cmd == 'log':
        for r in read_log()[-a.n:]:
            web = r.get('web') or {}
            web = f" web={web.get('result')}@{(web.get('served') or '-')[:8]}" if web else ''
            suite = r.get('suite') or {}
            ran = f" ({suiteparts.line(suite)})" if suite else ''
            print(f"{r.get('at')} {(r.get('sha') or '')[:8]} tests={r.get('tests') or '-'}{ran} "
                  f"unit_check={r.get('unit_check') or '-'}{web} {r.get('result')}: {(r.get('detail') or '')[:160]}")
            for s, test in (suite.get('slowest') or (suite.get('of') or {}).get('slowest') or ()) if a.slow else ():
                print(f"    {s:8.2f}s {test}")
        return 0
    if not a.sha:
        ap.error('--sha is needed')
    if a.cmd == 'start':
        print(start(a.sha, a.pr, skip_tests=a.skip_tests))
        return 0
    from . import alerts, eventdb, webhook  # noqa: F401  loaded now: the run changes the code on disk
    eventdb.set_source('deploy')
    row = run(a.sha, a.pr, skip_tests=a.skip_tests)
    print(json.dumps(row))
    return 0 if row.get('result') in ('deployed', 'already-live') else 1


if __name__ == '__main__':
    sys.exit(main())
