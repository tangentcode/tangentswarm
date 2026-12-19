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
_installed = [False]

WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# event -> the indexes of its path arguments
PATH_ARGS = {
    'os.rename': (0, 1), 'os.link': (0, 1), 'os.symlink': (1,), 'os.remove': (0,), 'os.rmdir': (0,),
    'os.mkdir': (0,), 'os.truncate': (0,), 'os.chmod': (0,), 'os.chown': (0,), 'os.utime': (0,),
    'shutil.rmtree': (0,), 'shutil.copyfile': (1,), 'shutil.move': (1,),
}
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


def _hook(event, args):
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
    if not _installed[0]:
        sys.addaudithook(_hook)
        _installed[0] = True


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
    return ("tangentswarm #530: this test wrote the live swarm state (refused). Keep its paths in "
            "tmp_path (tests/conftest.py isolated_state), and never call monkeypatch.undo(): it "
            "undoes that isolation too.\n" + '\n'.join(lines))
