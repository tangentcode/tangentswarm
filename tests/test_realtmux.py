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
REAL_INDEX = realtmux.INDEX
GRACE = 0.3  # s: the inner pane ignores SIGHUP, so a kill always waits this long and then sends SIGKILL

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


@pytest.fixture
def index(tmp_path, monkeypatch):
    """A private index for this test and its child pytests, so the asserts see only their
    servers."""
    idx = tmp_path / 'index'
    monkeypatch.setattr(realtmux, 'INDEX', idx)
    monkeypatch.setattr(realtmux, 'GRACE', GRACE)
    return idx


@pytest.fixture
def inner(tmp_path, index):
    """run(mode, basetemp='bt') runs the inner test in a child pytest and returns (exit code,
    socket, pane pid). Before the child starts, the inner socket gets a guard entry in the real
    index, owned by this pytest: when this pytest is killed, the next run reaps the child's
    server too, wherever its basetemp is. Teardown kills what the child left."""
    socks = []

    def run(mode, basetemp='bt'):
        info = tmp_path / 'info'
        sock = realtmux.socket_path(tmp_path / basetemp / 'test_inner0')
        realtmux.write_entry(sock, realtmux.owner_id(), REAL_INDEX)
        socks.append(sock)
        env = {**os.environ, 'REALTMUX_MODE': mode, 'REALTMUX_INFO': str(info), 'REALTMUX_INDEX': str(index),
               'REALTMUX_GRACE': str(GRACE)}
        env.pop('TMUX_TMPDIR', None)
        proc = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
                               '--basetemp', str(tmp_path / basetemp), str(INNER)],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        got, pid = info.read_text().split()
        assert got == str(sock), proc.stdout
        return proc.returncode, sock, int(pid)
    yield run
    for sock in socks:
        realtmux.kill(sock)
        realtmux.kill(sock, index=REAL_INDEX)


def test_a_failing_test_kills_its_server_and_a_pane_that_ignores_hup(inner, index):
    code, sock, pid = inner('fail')
    assert code == 1                                       # the inner test failed
    assert not server_up(sock) and gone(pid)
    assert os.listdir(index) == []                         # the entry goes with the server


def test_sigterm_to_pytest_kills_the_server(inner):
    code, sock, pid = inner('term')
    assert code == -signal.SIGTERM                          # pytest still dies of the TERM
    assert not server_up(sock) and gone(pid)


def test_after_sigkill_the_next_run_reaps_the_orphan(inner):
    code, sock, pid = inner('kill')
    assert code == -signal.SIGKILL
    assert server_up(sock) and not gone(pid, wait=0.2)     # no teardown ran: the leak of #365
    assert realtmux.reap_orphans() == [str(sock)]
    assert not server_up(sock) and gone(pid)
    assert realtmux.reap_orphans() == []                    # a second pass is a no-op


def test_a_rerun_with_the_same_basetemp_reaps_before_pytest_deletes_it(inner):
    """Codex P2: pytest deletes a --basetemp dir (and old pytest-N dirs) when it makes its
    basetemp. The reap runs at pytest_configure, before that, so the orphan is still found."""
    code, sock, pid = inner('kill')
    assert code == -signal.SIGKILL and not gone(pid, wait=0.2)
    code2, sock2, pid2 = inner('fail')                      # same --basetemp, same socket path
    assert code2 == 1 and sock2 == sock
    assert gone(pid) and gone(pid2) and not server_up(sock)


def start(tmux_tmpdir, owner, index):
    sock = realtmux.socket_path(tmux_tmpdir)
    sock.parent.mkdir(mode=0o700, parents=True)
    realtmux.write_entry(sock, owner, index)
    subprocess.run(['tmux', '-S', str(sock), '-f', '/dev/null', 'new-session', '-d', 'sleep 300'], check=True)
    return sock


def test_any_tmp_layout_is_found(tmp_path, index):
    """Codex P2: a child pytest's server deep inside a test dir (pytest-N/<test>/bt/<inner
    test>/) is found: the index holds the socket path, no fixed-depth glob."""
    sock = start(tmp_path / 'p9' / 't0' / 'bt' / 'ti0', '999999999 1', index)
    try:
        assert realtmux.reap_orphans() == [str(sock)]
        assert not server_up(sock)
    finally:
        realtmux.kill(sock)


def test_the_guard_entry_is_owned_by_the_outer_pytest(inner, tmp_path):
    """If this pytest is killed while a child runs, its guard entry has a dead owner then,
    and the next run reaps the child's server."""
    sock = realtmux.socket_path(tmp_path / 'bt' / 'test_inner0')
    inner('fail')
    owner, path = realtmux._entry(sock, REAL_INDEX).read_text().splitlines()
    assert owner == realtmux.owner_id() and path == str(sock)


def test_a_server_of_a_live_run_is_never_reaped(tmp_path, index):
    """Another worktree's pytest is running now: its servers stay."""
    sock = start(tmp_path / 'other' / 'test_x0', realtmux.owner_id(), index)
    try:
        assert realtmux.reap_orphans() == []
        assert server_up(sock)
    finally:
        realtmux.kill(sock)
    assert not server_up(sock)


def test_a_reused_owner_pid_is_not_the_owner(tmp_path, index):
    """The owner pid is alive but is another process now (other start time): reap it."""
    sock = start(tmp_path / 'old' / 'test_x0', f'{os.getpid()} 1', index)
    try:
        assert realtmux.reap_orphans() == [str(sock)]
        assert not server_up(sock)
    finally:
        realtmux.kill(sock)


def test_a_failed_kill_keeps_the_entry_for_the_next_run(tmp_path, index, monkeypatch):
    """Record the outcome: when kill-server does not take, the entry stays, the reap reports
    nothing, and a later pass kills the server."""
    sock = start(tmp_path / 'old' / 'test_x0', f'{os.getpid()} 1', index)
    entry = realtmux._entry(sock)
    real_tmux = realtmux._tmux
    monkeypatch.setattr(realtmux, '_tmux', lambda s, *a: '')       # every tmux call fails
    try:
        assert realtmux.reap_orphans() == []
        assert server_up(sock) and entry.exists()
        monkeypatch.setattr(realtmux, '_tmux', real_tmux)
        assert realtmux.reap_orphans() == [str(sock)]
        assert not server_up(sock) and not entry.exists()
    finally:
        realtmux.kill(sock)


def test_an_entry_whose_socket_is_gone_is_dropped(tmp_path, index):
    realtmux.write_entry(tmp_path / 'deleted' / 'default', '999999999 1', index)
    assert realtmux.reap_orphans() == [] and os.listdir(index) == []


def test_the_fixture_kills_its_server_at_teardown(tmux_server):
    """The normal path: the tmux_server teardown runs kill (checked by the inner 'fail' run
    too). Here: kill of a live, registered server removes it from LIVE and from the index."""
    subprocess.run(['tmux', '-f', '/dev/null', 'new-session', '-d', 'sleep 300'], check=True)
    assert server_up(tmux_server) and str(tmux_server) in realtmux.LIVE
    assert realtmux._entry(tmux_server).exists()
    realtmux.kill(tmux_server)
    assert not server_up(tmux_server) and str(tmux_server) not in realtmux.LIVE
    assert not realtmux._entry(tmux_server).exists()
