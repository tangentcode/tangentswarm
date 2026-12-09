"""tangentswarm #470: no test reaches the real gh, minbot or sudo, and no test leaves a thread
running. The #459 deploy test made 76 real `minbot api` calls per run (the each-second test ran
a real blocked sweep), and leftover hub threads made every later fork a fork of a threaded
process."""
import os
import subprocess

import pytest

import innerpytest
import realcalls
from tangentswarm import promoted as P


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


def test_a_child_process_that_calls_gh_fails_its_test(tmp_path):
    """A python child does not get the conftest monkeypatches: the PATH shim stops it."""
    f = innerpytest.write(tmp_path, (
        "import subprocess, sys\n"
        "def test_child_calls_gh():\n"
        "    subprocess.run([sys.executable, '-c', 'import os; os.execvp(\"gh\", [\"gh\", \"api\", \"user\"])'])\n"))
    r = subprocess.run(innerpytest.argv(f), cwd=f.parent, env=innerpytest.env(), capture_output=True, text=True,
                       timeout=120)
    assert r.returncode != 0, r.stdout
    assert 'a test called the real gh/minbot/sudo' in r.stdout and 'test_child_calls_gh' in r.stdout


def test_a_test_that_leaves_a_thread_running_fails(tmp_path):
    f = innerpytest.write(tmp_path, (
        "import threading\n"
        "STOP = threading.Event()\n"
        "def test_leaves_a_thread():\n"
        "    threading.Thread(target=STOP.wait, name='left-behind', daemon=True).start()\n"
        "def test_ends_its_thread():\n"
        "    t = threading.Thread(target=lambda: None, name='ends')\n"
        "    t.start()\n"))
    r = subprocess.run(innerpytest.argv(f), cwd=f.parent, env=innerpytest.env(), capture_output=True, text=True,
                       timeout=120)
    assert 'the test left threads running' in r.stdout and 'left-behind' in r.stdout
    assert '2 passed, 1 error' in r.stdout  # the error is test_leaves_a_thread's teardown


def test_the_each_second_test_fakes_every_pass_that_each_second_calls():
    """The test of each_second (test_refill) must fake every pass it calls: a new pass that is
    not in its list would run for real there (the blocked sweep did, against the live API)."""
    import inspect
    import re
    import test_refill
    called = re.findall(r'self\.(\w+)\(\)', inspect.getsource(P.Promoter.each_second))
    assert [c for c in called if c != 'deploy_watch'] == list(test_refill.EACH_SECOND_PASSES)
