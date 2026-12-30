"""tangentswarm #470: no test reaches the real gh, minbot or sudo, and no test leaves a thread
running. The #459 deploy test made 76 real `minbot api` calls per run (the each-second test ran
a real blocked sweep), and leftover hub threads made every later fork a fork of a threaded
process."""
import os
import shutil
import subprocess
import sys
import threading

import pytest

import realcalls
import threadguard
from tangentswarm import promoted as P

CHILD_WAIT = 600  # s for a tiny child: generous, so a loaded box never fails it (#604)


def fake_real(tmp_path, monkeypatch, name='gh'):
    """A program that the guard counts as the real one, and a scratch refused-call log."""
    d = tmp_path / 'realbin'
    d.mkdir()
    prog = d / name
    prog.write_text('#!/bin/sh\necho REAL RAN\n')
    prog.chmod(0o755)
    monkeypatch.setattr(realcalls, 'REAL', {os.path.realpath(prog)})
    monkeypatch.setattr(realcalls, 'LOG', tmp_path / 'refused.log')
    realcalls.LOG.touch()
    return prog


def test_the_guard_is_on_in_this_run():
    assert realcalls.DIR is not None and os.environ['PATH'].split(os.pathsep)[0] == str(realcalls.DIR)
    for name in realcalls.NAMES:
        assert (realcalls.DIR / name).exists()


def test_popen_refuses_the_real_program_by_path_and_by_name(tmp_path, monkeypatch):
    prog = fake_real(tmp_path, monkeypatch)
    with pytest.raises(realcalls.RealCallError):
        subprocess.run([str(prog), 'api', 'graphql'], capture_output=True)
    monkeypatch.setenv('PATH', f"{prog.parent}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(realcalls.RealCallError):
        subprocess.run(['gh', 'api', 'x'], capture_output=True)
    lines = realcalls.LOG.read_text().splitlines()
    assert len(lines) == 2 and all(line.startswith('tests/test_realcalls.py::test_popen_refuses') for line in lines)


def test_a_fake_gh_that_a_test_writes_still_runs(tmp_path, monkeypatch):
    fake_real(tmp_path, monkeypatch)  # the real one is elsewhere
    fake = tmp_path / 'fakebin' / 'gh'
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\necho fake gh "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    r = subprocess.run(['gh', 'pr', 'view'], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == 'fake gh pr view'
    assert realcalls.LOG.read_text() == ''


def test_the_shim_fails_and_logs_the_test(tmp_path, monkeypatch):
    log = tmp_path / 'shim.log'
    shim = tmp_path / 'minbot'
    shim.write_text(realcalls.SHIM.format(name='minbot', log=log, rc=realcalls.RC))
    shim.chmod(0o755)
    r = subprocess.run([str(shim), 'api', '--paginate', 'x'], capture_output=True, text=True)
    assert r.returncode == realcalls.RC and 'a test called the real minbot' in r.stderr
    (line,) = log.read_text().splitlines()
    test, name, args = line.split('\t')
    assert test.startswith('tests/test_realcalls.py::test_the_shim_fails') and name == 'minbot'
    assert args == 'api --paginate x'


def test_a_child_process_that_calls_gh_fails_its_test(tmp_path, monkeypatch):
    """A python child does not get the conftest monkeypatches: the PATH shim stops it, and the
    no_real_calls check fails the test. tangentswarm #604: in-process, with no nested pytest (a
    nested pytest under the load of the deploy's full run did not finish in time)."""
    log = tmp_path / 'refused.log'
    shims = tmp_path / 'shims'
    shims.mkdir()
    shim = shims / 'gh'
    shim.write_text(realcalls.SHIM.format(name='gh', log=log, rc=realcalls.RC))
    shim.chmod(0o755)
    monkeypatch.setenv('PATH', f"{shims}{os.pathsep}{os.environ['PATH']}")
    r = subprocess.run([sys.executable, '-c', 'import os; os.execvp("gh", ["gh", "api", "user"])'],
                       capture_output=True, text=True, timeout=CHILD_WAIT)
    assert r.returncode == realcalls.RC and 'a test called the real gh' in r.stderr
    seen = [0]
    why = realcalls.new_calls_failure(log, seen)
    assert why.startswith('a test called the real gh/minbot/sudo')
    assert 'tests/test_realcalls.py::test_a_child_process_that_calls_gh_fails_its_test' in why
    assert '\tgh\tapi user' in why
    assert seen == [1] and realcalls.new_calls_failure(log, seen) == ''  # one call fails one test


def test_the_installed_shims_are_what_a_child_finds_first():
    """The shims of this run come first on the PATH that a child process inherits."""
    for name in realcalls.NAMES:
        assert shutil.which(name) == str(realcalls.DIR / name)


def test_no_new_call_is_no_failure(tmp_path):
    log = tmp_path / 'refused.log'
    assert realcalls.new_calls_failure(log, [0]) == ''  # no log yet
    log.write_text('t1\tgh\tapi x\n')
    seen = [1]
    assert realcalls.new_calls_failure(log, seen) == '' and seen == [1]


def test_a_test_that_leaves_a_thread_running_fails():
    """tangentswarm #604: the thread check in-process, with no nested pytest."""
    stop = threading.Event()
    before = threadguard.snapshot()
    left_behind = threading.Thread(target=stop.wait, name='left-behind', daemon=True)
    left_behind.start()
    ends = threading.Thread(target=lambda: None, name='ends')
    ends.start()
    try:
        assert threadguard.left_threads(before, 0.2) == [left_behind]
        why = threadguard.left_failure(before, 0.2)
        assert why.startswith('the test left threads running') and 'left-behind' in why and 'ends' not in why
    finally:
        stop.set()
        left_behind.join()
    assert threadguard.left_failure(before, 0.2) == ''


def test_a_thread_that_ends_within_the_grace_passes():
    stop = threading.Event()
    before = threadguard.snapshot()
    t = threading.Thread(target=stop.wait, name='slow-end')
    t.start()
    threading.Timer(0.1, stop.set).start()
    assert threadguard.left_threads(before, 30) == []
    assert not t.is_alive()


def test_the_each_second_test_fakes_every_pass_that_each_second_calls():
    """The test of each_second (test_refill) must fake every pass it calls: a new pass that is
    not in its list would run for real there (the blocked sweep did, against the live API)."""
    import inspect
    import re
    import test_refill
    called = re.findall(r'self\.(\w+)\(\)', inspect.getsource(P.Promoter.each_second))
    assert [c for c in called if c != 'deploy_watch'] == list(test_refill.EACH_SECOND_PASSES)


STOPS = [('systemctl', '--user', 'exit'), ('systemctl', '--user', 'kill', '-s', 'TERM', 'x.service'),
         ('systemctl', '--user', 'start', 'exit.target'), ('loginctl', 'terminate-user', 'me')]


@pytest.mark.parametrize('argv', STOPS, ids=[' '.join(a) for a in STOPS])
def test_no_test_can_stop_the_user_manager(tmp_path, monkeypatch, argv):
    """tangentswarm #1013. Fakes stand for the real programs: nothing real runs if the guard fails."""
    real = fake_real(tmp_path, monkeypatch, name=argv[0])
    monkeypatch.setattr(realcalls, 'REAL', set())
    monkeypatch.setattr(realcalls, 'EXTRA_DIRS', (str(real.parent),))
    with pytest.raises(realcalls.RealCallError):  # by its path
        subprocess.run([str(real), *argv[1:]])
    shim = tmp_path / argv[0]
    shim.write_text(realcalls.STOP_SHIM.format(name=argv[0], words='|'.join(realcalls.STOPPERS[argv[0]]),
                                               log=realcalls.LOG, rc=realcalls.RC, real=real))
    shim.chmod(0o755)
    r = subprocess.run(['sh', '-c', '"$0" "$@"', str(shim), *argv[1:]], capture_output=True, text=True)  # in a child
    assert r.returncode == realcalls.RC and 'REAL RAN' not in r.stdout and len(realcalls.lines()) == 2
    for ok in ([str(shim), '--user', 'show', 'x.slice'], [str(real), '--user', 'stop', 'x.scope']):
        assert 'REAL RAN' in subprocess.run(ok, capture_output=True, text=True).stdout


def test_the_stop_shims_are_first_on_the_path_of_a_child():
    for name in realcalls.STOPPERS:
        assert shutil.which(name) in (None, str(realcalls.DIR / name))
