"""tangentswarm #530: no test may write the live swarm state.

A test run wrote its fake board (item ISSUEITEM, platform#412, title "t", in Backlog) into the
live board snapshot (~/.cache/swarm-board-snapshot.json). The web board read it and showed a
phantom card. The path: a test called monkeypatch.undo(). That undid the autouse isolation of
tests/conftest.py too (boardcache.PATH, eventdb.PATH, slots.STATE ... came back to the real
paths), and the rest of the test wrote there.

This guard is an audit hook (sys.addaudithook). While a test runs (install, then on()), each
write under the real home directory of the run is refused: open for write, rename and replace,
remove, mkdir of a new directory, sqlite3.connect (not read-only), and a few more. The refused
write raises PermissionError and is recorded; the conftest fails the test that made it
(new_failure). Writes in the checkout, the Python prefix, the temp dir and the deploy's
test-watch file are allowed.

tangentswarm #952: a run also never reads the real config.toml (deny_reads). That guard is on
from the start of tests/conftest.py, also while the test modules are imported.

tangentswarm #1013: a run also never signals every process of the user (kill(-1), killpg(1): a
mocked Popen has pid 1) or the user's systemd. On 2026-12-29 such a signal stopped the user manager,
the tmux server and every worker. That guard is on from the first import too. Signal 0 only looks.

It sees only this process. A child process gets HOME from the test (tmp_path/home), so its
default paths are not the live ones.
"""
import os
import sys
import tempfile

REFUSED = []        # (nodeid, event, path) of each refused write
CURRENT = ['']      # the node id of the running test
ACTIVE = [False]
HOME = [None]       # the real home dir of the run (realpath, with a trailing os.sep)
ALLOW = []          # dirs under HOME that a test may write in
ALLOW_FILES = []    # files a test may write, with any suffix (the test-watch file: .stack, .<pid>.tmp)
DENY_READ = []      # the real config files: no open at all, during a test or outside one
_installed = [False]

WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# event -> the indexes of its path arguments
PATH_ARGS = {
    'os.rename': (0, 1), 'os.link': (0, 1), 'os.symlink': (1,), 'os.remove': (0,), 'os.rmdir': (0,),
    'os.mkdir': (0,), 'os.truncate': (0,), 'os.chmod': (0,), 'os.chown': (0,), 'os.utime': (0,),
    'shutil.rmtree': (0,), 'shutil.copyfile': (1,), 'shutil.move': (1,),
}
READ_CONFIG = 'read of the real config'  # the event name of a refused open of DENY_READ
SIGNAL_EVENTS = ('os.kill', 'os.killpg')
MANAGERS = set()    # the pids of the user's systemd (user_managers), set with the hook
EVENTS = frozenset(PATH_ARGS) | {'open', 'sqlite3.connect'}


def _real(p):
    if isinstance(p, int) or p is None:
        return None
    try:
        return os.path.realpath(os.path.abspath(os.fsdecode(p)))
    except (TypeError, ValueError):
        return None


def live(path):
    """True when a test may not write path: it is under the real home and not allowed."""
    rp = _real(path)
    if rp is None or HOME[0] is None:
        return False
    if not (rp + os.sep).startswith(HOME[0]):
        return False
    return not (any(rp == a or rp.startswith(a + os.sep) for a in ALLOW)
                or any(rp.startswith(f) for f in ALLOW_FILES))


def _writes(event, args):
    """The paths that event writes (empty for a read)."""
    if event == 'open':
        path, mode, flags = (list(args) + [None, None, None])[:3]
        if isinstance(mode, str):
            w = any(c in mode for c in 'wax+')
        else:
            w = bool((flags or 0) & WRITE_FLAGS)
        return [path] if w else []
    if event == 'sqlite3.connect':
        db = args[0] if args else None
        s = os.fsdecode(db) if isinstance(db, (str, bytes, os.PathLike)) else ''
        if not s or s == ':memory:' or 'mode=ro' in s:
            return []
        return [s[5:].split('?')[0] if s.startswith('file:') else s]
    paths = [args[i] for i in PATH_ARGS[event] if i < len(args)]
    if event == 'os.mkdir':  # Path.mkdir(exist_ok=True) of a dir that is there changes nothing
        return [p for p in paths if isinstance(p, int) or not os.path.isdir(p)]
    return paths


def _denied_read(args):
    """The real path of a file of DENY_READ that this open names, else None."""
    if not DENY_READ or not args or isinstance(args[0], int):
        return None
    rp = _real(args[0])
    return rp if rp in DENY_READ else None


def user_managers(proc='/proc', uid=None):
    """The pids of the systemd processes that run as this user (systemd --user)."""
    uid, out = os.getuid() if uid is None else uid, set()
    for name in os.listdir(proc) if os.path.isdir(proc) else ():
        if name.isdigit():
            try:
                with open(os.path.join(proc, name, 'comm')) as f:
                    if f.read().strip() == 'systemd' and os.stat(os.path.join(proc, name)).st_uid == uid:
                        out.add(int(name))
            except OSError:
                pass
    return out


def broadcast(event, args):
    """What a signal of os.kill or os.killpg reaches that no test may signal, or None."""
    target, sig = args[0], args[1]
    if sig == 0:
        return None
    group = -target if event == 'os.kill' and target < -1 else target if event == 'os.killpg' else None
    if target == -1 or (group is not None and group <= 1):
        return f"every process of the user ({target}, signal {int(sig)})"
    if target in MANAGERS or group in MANAGERS:
        return f"the user's systemd ({target}, signal {int(sig)})"
    return None


def _hook(event, args):
    if event in SIGNAL_EVENTS:
        what = broadcast(event, args)
        if what:
            REFUSED.append((CURRENT[0], event, what))
            raise PermissionError(f"tangentswarm #1013: a test signalled {what}")
        return
    if event == 'open':
        path = _denied_read(args)
        if path:
            REFUSED.append((CURRENT[0], READ_CONFIG, path))
            raise PermissionError(f"tangentswarm #952: the test run opened the real config: {path}")
    if not ACTIVE[0] or event not in EVENTS:
        return
    try:
        bad = [p for p in _writes(event, args) if live(p)]
    except Exception:  # the guard itself never breaks a test by a bug of its own
        return
    if bad:
        path = _real(bad[0])
        REFUSED.append((CURRENT[0], event, path))
        raise PermissionError(f"tangentswarm #530: a test wrote the live state: {event} {path}")


def install(home, allow=(), allow_files=()):
    """Set the real home and what a test may write under it; add the hook once (a hook cannot
    be removed)."""
    real = os.path.realpath(home) if home else os.sep
    HOME[0] = None if real == os.sep else real + os.sep  # no home (a service with HOME=/): no guard
    ALLOW[:] = [os.path.realpath(a) for a in allow if a]
    ALLOW_FILES[:] = [os.path.realpath(f) for f in allow_files if f]
    _add_hook()


def _add_hook():
    if not _installed[0]:
        MANAGERS.update(user_managers())
        sys.addaudithook(_hook)
        _installed[0] = True


def real_configs(home, env, checkout):
    """The config.toml files that a tangentswarm process of the caller would read
    (tangentswarm.config.path): the default one under home, and the ones that the caller's
    variables name. A file in the checkout (config.example.toml) is not a real config."""
    found = [os.path.join(home, '.config', 'tangentswarm', 'config.toml')]
    if env.get('XDG_CONFIG_HOME'):
        found.append(os.path.join(env['XDG_CONFIG_HOME'], 'tangentswarm', 'config.toml'))
    if env.get('TANGENTSWARM_CONFIG_DIR'):
        found.append(os.path.join(env['TANGENTSWARM_CONFIG_DIR'], 'config.toml'))
    if env.get('TANGENTSWARM_CONFIG'):
        found.append(os.path.expanduser(env['TANGENTSWARM_CONFIG']))
    root = os.path.realpath(checkout) + os.sep
    return [p for p in dict.fromkeys(_real(f) for f in found) if p and not p.startswith(root)]


def deny_reads(paths):
    """Refuse each open of these files from now on, also outside a test."""
    DENY_READ[:] = [_real(p) for p in paths]
    _add_hook()


def default_allow(checkout):
    """The dirs a test may write in under the real home: the checkout, the Python prefixes and
    the temp dir."""
    return [checkout, sys.prefix, sys.base_prefix, sys.exec_prefix, tempfile.gettempdir()]


def on(nodeid):
    CURRENT[0] = nodeid
    ACTIVE[0] = True


def off():
    ACTIVE[0] = False


def new_failure(seen):
    """The failure text for the writes refused since seen[0] (moves seen on), or None."""
    new = REFUSED[seen[0]:]
    seen[0] = len(REFUSED)
    if not new:
        return None
    lines = [f"  {ev} {p}" for _, ev, p in new[:20]]
    if all(ev == READ_CONFIG for _, ev, _ in new):
        return ("tangentswarm #952: this test run opened the real config.toml (refused). A test uses "
                "config.example.toml (tests/conftest.py), or writes its own with the cfg fixture.\n"
                + '\n'.join(lines))
    if any(ev in SIGNAL_EVENTS for _, ev, _ in new):
        return ("tangentswarm #1013: this test signalled every process of the user, or the user's systemd "
                "(refused). Fake os.kill and os.killpg, and give a fake Popen a real pid.\n" + '\n'.join(lines))
    return ("tangentswarm #530: this test wrote the live swarm state (refused). Keep its paths in "
            "tmp_path (tests/conftest.py isolated_state), and never call monkeypatch.undo(): it "
            "undoes that isolation too.\n" + '\n'.join(lines))
