"""tangentswarm #365: a real-tmux test never leaves its tmux server (and the fake claude or
bash in it) running: not when the test fails, not when pytest gets TERM, and not after a KILL
(the next run reaps it). See tests/realtmux.py."""
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import realtmux

ROOT = Path(__file__).resolve().parent.parent
INNER = Path(__file__).parent / 'fixtures' / 'realtmux_inner.py'

pytestmark = pytest.mark.skipif(not shutil.which('tmux'), reason='tmux not installed')


def server_up(sock):
    return subprocess.run(['tmux', '-S', str(sock), 'has-session'], capture_output=True).returncode == 0


def gone(pid, wait=5.0):
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not realtmux._not_zombie(pid):
            return True
        time.sleep(0.05)
    return False


def run_inner(tmp_path, mode):
    """Run the inner test in a child pytest. Returns (exit code, socket, pane pid)."""
    info = tmp_path / 'info'
    env = {**os.environ, 'REALTMUX_MODE': mode, 'REALTMUX_INFO': str(info)}
    env.pop('TMUX_TMPDIR', None)
    proc = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                           '--basetemp', str(tmp_path / 'bt'), str(INNER)],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    sock, pid = info.read_text().split()
    return proc.returncode, Path(sock), int(pid)


@pytest.fixture
def reap_after(tmp_path):
    """Kill what an inner run left behind, even when this test fails."""
    yield
    realtmux.reap_orphans(tmp_path / 'bt')


def test_a_failing_test_kills_its_server_and_a_pane_that_ignores_hup(tmp_path, reap_after):
    code, sock, pid = run_inner(tmp_path, 'fail')
    assert code == 1                                       # the inner test failed
    assert not server_up(sock) and gone(pid)


def test_sigterm_to_pytest_kills_the_server(tmp_path, reap_after):
    code, sock, pid = run_inner(tmp_path, 'term')
    assert code == -signal.SIGTERM                          # pytest still dies of the TERM
    assert not server_up(sock) and gone(pid)


def test_after_sigkill_the_next_run_reaps_the_orphan(tmp_path, reap_after):
    code, sock, pid = run_inner(tmp_path, 'kill')
    assert code == -signal.SIGKILL
    assert server_up(sock) and not gone(pid, wait=0.2)     # no teardown ran: the leak of #365
    assert realtmux.reap_orphans(tmp_path / 'bt') == [str(sock)]
    assert not server_up(sock) and gone(pid)
    assert realtmux.reap_orphans(tmp_path / 'bt') == []     # a second pass is a no-op


def start(tmux_tmpdir, owner):
    sock = realtmux.register(tmux_tmpdir)
    (sock.parent / realtmux.OWNER).write_text(owner + '\n')
    realtmux.LIVE.discard(str(sock))
    subprocess.run(['tmux', '-S', str(sock), '-f', '/dev/null', 'new-session', '-d', 'sleep 300'], check=True)
    return sock


def test_a_server_of_a_live_run_is_never_reaped(tmp_path):
    """Another worktree's pytest is running now: its servers stay."""
    sock = start(tmp_path / 'other' / 'test_x0', realtmux.owner_id())
    try:
        assert realtmux.reap_orphans(tmp_path / 'other') == []
        assert server_up(sock)
    finally:
        realtmux.kill(sock)
    assert not server_up(sock)


def test_a_reused_owner_pid_is_not_the_owner(tmp_path):
    """The owner pid is alive but is another process now (other start time): reap it."""
    sock = start(tmp_path / 'old' / 'test_x0', f'{os.getpid()} 1')
    try:
        assert realtmux.reap_orphans(tmp_path / 'old') == [str(sock)]
        assert not server_up(sock)
    finally:
        realtmux.kill(sock)


def test_the_fixture_kills_its_server_at_teardown(tmux_server):
    """The normal path: the tmux_server teardown runs kill (checked by the inner 'fail' run
    too). Here: kill of a live, registered server removes it from LIVE."""
    subprocess.run(['tmux', '-f', '/dev/null', 'new-session', '-d', 'sleep 300'], check=True)
    assert server_up(tmux_server) and str(tmux_server) in realtmux.LIVE
    realtmux.kill(tmux_server)
    assert not server_up(tmux_server) and str(tmux_server) not in realtmux.LIVE


def test_pytest_root_finds_the_user_dir():
    assert realtmux.pytest_root('/tmp/pytest-of-u/pytest-7/popen-gw0') == Path('/tmp/pytest-of-u')
    assert realtmux.pytest_root('/x/bt') == Path('/x/bt')


def test_a_failed_kill_keeps_the_owner_file_for_the_next_run(tmp_path, monkeypatch):
    """Record the outcome: when kill-server does not take, the owner file stays, the reap
    reports nothing, and a later pass kills the server."""
    sock = start(tmp_path / 'old' / 'test_x0', f'{os.getpid()} 1')
    owner = sock.parent / realtmux.OWNER
    real_tmux = realtmux._tmux
    monkeypatch.setattr(realtmux, '_tmux', lambda s, *a: '')       # every tmux call fails
    try:
        assert realtmux.reap_orphans(tmp_path / 'old') == []
        assert server_up(sock) and owner.exists()
        monkeypatch.setattr(realtmux, '_tmux', real_tmux)
        assert realtmux.reap_orphans(tmp_path / 'old') == [str(sock)]
        assert not server_up(sock) and not owner.exists()
    finally:
        realtmux.kill(sock)
