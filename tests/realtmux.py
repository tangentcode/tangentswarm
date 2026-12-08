"""tangentswarm #365: private tmux servers for the real-tmux tests, never left running.

A real-tmux test starts its own tmux server (TMUX_TMPDIR=tmp_path). tmux daemonizes the
server, so it is not a child of pytest. When pytest dies before its teardown (the hung
watcher sends TERM, then KILL, to pytest and its children only), the server and its panes (a
fake claude, a bash) keep running with a working directory in the worktree, and
merge-cleanup sees the worktree as busy. Three guards:

1. teardown: the tmux_server fixture (conftest) kills the server, pass or fail;
2. TERM, HUP or a normal exit of pytest: kill_all kills every server still registered;
3. KILL: each server has an owner file with the pid and start time of its pytest. The next
   run kills each server whose owner is gone (reap_orphans). A server of a live run in
   another worktree is never touched.
"""
import atexit
import glob
import os
import signal
import subprocess
import time
from pathlib import Path

OWNER = 'swarm-test-owner'
LIVE = set()


def _start_time(pid):
    """The start time of pid (field 22 of /proc/<pid>/stat), or None when it is gone."""
    try:
        with open(f'/proc/{pid}/stat') as f:
            return f.read().rsplit(')', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def _exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def owner_id(pid=None):
    """'<pid> <start time>' of pid (default: this process). The start time makes a reused pid
    a different owner."""
    pid = os.getpid() if pid is None else pid
    return f'{pid} {_start_time(pid) or ""}'.strip()


def owner_alive(owner):
    parts = owner.split()
    try:
        pid = int(parts[0])
    except (IndexError, ValueError):
        return False
    if len(parts) > 1:
        return _start_time(pid) == parts[1]
    return _exists(pid)


def socket_path(tmux_tmpdir):
    return Path(tmux_tmpdir) / f'tmux-{os.getuid()}' / 'default'


def register(tmux_tmpdir):
    """Claim the server under TMUX_TMPDIR=tmux_tmpdir for this pytest. Call it before the
    server starts, so no moment exists where the server runs without an owner."""
    sock = socket_path(tmux_tmpdir)
    sock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    (sock.parent / OWNER).write_text(owner_id() + '\n')
    LIVE.add(str(sock))
    return sock


def _tmux(sock, *args):
    try:
        return subprocess.run(['tmux', '-S', str(sock), *args], capture_output=True, text=True,
                              timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def kill(sock, grace=2.0):
    """Kill the server at sock and every pane process of it. A pane process that outlives
    kill-server (it ignores SIGHUP) gets SIGKILL after grace seconds, but only while it is the
    same process (pid and start time). Returns True when the server is gone. Only then does it
    drop the owner file, so a failed kill is tried again by the next run's reap_orphans."""
    sock = str(sock)
    procs = []
    if os.path.exists(sock):
        out = _tmux(sock, 'list-panes', '-a', '-F', '#{pane_pid}') + _tmux(sock, 'display-message', '-p', '#{pid}')
        procs = [(int(p), _start_time(int(p))) for p in out.split() if p.isdigit()]
        procs = [(p, t) for p, t in procs if t is not None]
        _tmux(sock, 'kill-server')
    deadline = time.monotonic() + grace
    while procs:
        procs = [(p, t) for p, t in procs if _start_time(p) == t and _not_zombie(p)]
        if not procs or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    for p, t in procs:
        if _start_time(p) == t:
            try:
                os.kill(p, signal.SIGKILL)
            except OSError:
                pass
    if server_running(sock):
        return False
    LIVE.discard(sock)
    try:
        os.unlink(os.path.join(os.path.dirname(sock), OWNER))
    except OSError:
        pass
    return True


def server_running(sock):
    if not os.path.exists(sock):
        return False
    try:
        return subprocess.run(['tmux', '-S', str(sock), 'list-sessions'], capture_output=True,
                              timeout=10).returncode == 0
    except subprocess.TimeoutExpired:
        return True                                         # it is there, but hung
    except OSError:
        return False


def _not_zombie(pid):
    try:
        with open(f'/proc/{pid}/stat') as f:
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except (OSError, IndexError):
        return False


def kill_all():
    for sock in list(LIVE):
        kill(sock)


def _on_signal(sig, frame):
    kill_all()
    prev = _PREVIOUS.get(sig, signal.SIG_DFL)
    if callable(prev):
        prev(sig, frame)
        return
    signal.signal(sig, signal.SIG_DFL if prev is None else prev)
    os.kill(os.getpid(), sig)


_PREVIOUS = {}


def install():
    """Kill the registered servers when pytest exits or gets TERM or HUP. Main thread only."""
    atexit.register(kill_all)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        if sig not in _PREVIOUS:
            _PREVIOUS[sig] = signal.signal(sig, _on_signal)


def pytest_root(basetemp):
    """/tmp/pytest-of-<user> for a default basetemp, else basetemp itself."""
    for p in (Path(basetemp), *Path(basetemp).parents):
        if p.name.startswith('pytest-of-'):
            return p
    return Path(basetemp)


def reap_orphans(root):
    """Kill each server under root whose owner pytest is gone, and return their sockets. It
    looks at root/<dir>/<test dir>/ (a default basetemp), root/<test dir>/ (a --basetemp) and
    root/<dir>/popen-gw<n>/<test dir>/ (xdist) only: a deeper walk reads every file of every
    test dir. The <name>current symlinks of pytest are seen once."""
    killed, seen = [], set()
    base, tail = glob.escape(str(root)), (f'tmux-{os.getuid()}', OWNER)
    for mid in (['*'], ['*', '*'], ['*', 'popen-gw*', '*']):
        for owner in sorted(glob.glob(os.path.join(base, *mid, *tail))):
            real = os.path.realpath(owner)
            if real in seen:
                continue
            seen.add(real)
            try:
                who = Path(real).read_text().strip()
            except OSError:
                continue
            if owner_alive(who):
                continue
            sock = os.path.join(os.path.dirname(real), 'default')
            if kill(sock):
                killed.append(sock)
    return killed
