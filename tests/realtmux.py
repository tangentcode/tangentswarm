"""tangentswarm #365: private tmux servers for the real-tmux tests, never left running.

A real-tmux test starts its own tmux server (TMUX_TMPDIR=tmp_path). tmux daemonizes the
server, so it is not a child of pytest. When pytest dies before its teardown (the hung
watcher sends TERM, then KILL, to pytest and its children only), the server and its panes (a
fake claude, a bash) keep running with a working directory in the worktree, and
merge-cleanup sees the worktree as busy. Three guards:

1. teardown: the tmux_server fixture (conftest) kills the server, pass or fail;
2. TERM, HUP or a normal exit of pytest: kill_all kills every server still registered;
3. KILL: each server has an entry in one per-user index (INDEX) with its socket and the pid
   and start time of its pytest. At pytest_configure, before pytest makes or deletes any
   basetemp, each run kills the servers whose owner is gone (reap_orphans). The index finds
   a server in any tmp layout (a --basetemp, xdist, a child pytest inside a test). A server
   of a live run in another worktree is never touched.
"""
import atexit
import hashlib
import os
import signal
import subprocess
import time
from pathlib import Path

LIVE = set()


def default_index():
    """$REALTMUX_INDEX, else <tmp>/swarm-test-tmux-<uid>: outside every pytest basetemp, so
    pytest never deletes it."""
    import tempfile
    return Path(os.environ.get('REALTMUX_INDEX') or Path(tempfile.gettempdir()) / f'swarm-test-tmux-{os.getuid()}')


INDEX = default_index()
# s a pane process gets to end after kill-server, before SIGKILL. The inner runs of
# tests/test_realtmux.py use less: their pane ignores SIGHUP, so each of its ends takes all of it (#1003).
GRACE = float(os.environ.get('REALTMUX_GRACE', '2.0'))


def _entry(sock, index=None):
    return Path(index or INDEX) / hashlib.sha1(str(sock).encode()).hexdigest()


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
    write_entry(sock, owner_id())
    LIVE.add(str(sock))
    return sock


def write_entry(sock, owner, index=None):
    """Index entry of sock: '<owner>\n<socket>\n', written atomically (temp file and rename)."""
    entry = _entry(sock, index)
    entry.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = entry.with_name(f'{entry.name}.{os.getpid()}.tmp')
    tmp.write_text(f'{owner}\n{sock}\n')
    os.replace(tmp, entry)


def _tmux(sock, *args):
    try:
        return subprocess.run(['tmux', '-S', str(sock), *args], capture_output=True, text=True,
                              timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def kill(sock, grace=None, index=None):
    """Kill the server at sock and every pane process of it. A pane process that outlives
    kill-server (it ignores SIGHUP) gets SIGKILL after grace seconds, but only while it is the
    same process (pid and start time). Returns True when the server is gone. Only then does it
    drop the index entry, so a failed kill is tried again by the next run's reap_orphans."""
    sock = str(sock)
    procs = []
    if os.path.exists(sock):
        out = _tmux(sock, 'list-panes', '-a', '-F', '#{pane_pid}') + _tmux(sock, 'display-message', '-p', '#{pid}')
        procs = [(int(p), _start_time(int(p))) for p in out.split() if p.isdigit()]
        procs = [(p, t) for p, t in procs if t is not None]
        _tmux(sock, 'kill-server')
    deadline = time.monotonic() + (GRACE if grace is None else grace)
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
        os.unlink(_entry(sock, index))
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


def reap_orphans(index=None):
    """Kill each indexed server whose owner pytest is gone, and return their sockets. An
    entry whose socket is gone (its directory was deleted) is dropped."""
    killed, index = [], Path(index or INDEX)
    try:
        names = sorted(os.listdir(index))
    except OSError:
        return killed
    for name in names:
        if name.endswith('.tmp'):
            continue
        try:
            owner, sock = (index / name).read_text().splitlines()[:2]
        except (OSError, ValueError):
            continue
        if owner_alive(owner):
            continue
        existed = os.path.exists(sock)
        if kill(sock, index=index) and existed:
            killed.append(sock)
    return killed
