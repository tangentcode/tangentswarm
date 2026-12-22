"""Private infra config: ~/.config/tangentswarm/config.toml (or $TANGENTSWARM_CONFIG).

Project node ids, the Status option ids, staging hosts and secret file paths are not in
the code (Michal 2026-11-15 2:04 PM ET). config.example.toml in the repo has the shape with
placeholders (tangentswarm/config.example.toml, package data); the tests run with it. With no config file the example is used and a warning
goes to stderr once, so a missing file shows instead of failing in silence.
"""
import os
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10: the tomli backport (a dependency there only)
    import tomli as tomllib

DEFAULT_DISPLAY_TIMEZONE = 'America/New_York'  # tangentswarm #855
EXAMPLE = Path(__file__).resolve().parent / 'config.example.toml'  # package data: in the wheel too
_cache = {}
_stamps = {}   # path: the stamp of the file that _cache holds (tangentswarm #851)
SETTLE = 2.0   # s: a config file changed more recently than this may be half written


def path():
    env = os.environ.get('TANGENTSWARM_CONFIG')
    if env:
        return Path(env).expanduser()
    from . import paths
    return paths.config_dir() / 'config.toml'


def _stamp(p):
    """What changes when the file changes, or None when there is no file."""
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


class Settling(Exception):
    """The config file is new, but it may be half written: read it a moment later."""


def changed(now=time.time):
    """tangentswarm #851: (data, stamp) of the config file when it is not the one in the cache,
    else None (None also when nothing was loaded yet). The cache is not touched: the caller
    checks data, then calls keep(). A new file that is not used yet is never None, so the
    caller can wait for it: Settling while it changed less than SETTLE s ago or during the
    read, FileNotFoundError when the loaded file is gone (an editor may be replacing it; the
    placeholders never replace a real config), and the TOML error of a bad file."""
    p = path()
    stamp = _stamp(p)
    if p not in _cache or stamp == _stamps.get(p):
        return None
    if stamp is None:
        raise FileNotFoundError(f'{p.name} is gone')
    if 0 <= now() - stamp[0] / 1e9 < SETTLE:
        raise Settling(p.name)
    with open(p, 'rb') as f:
        data = tomllib.load(f)
    if _stamp(p) != stamp:
        raise Settling(p.name)
    return data, stamp


def keep(data, stamp):
    """Make data (from changed()) the config that get() reads."""
    p = path()
    _cache[p], _stamps[p] = data, stamp


def load():
    p = path()
    if p in _cache:
        return _cache[p]
    src = p if p.exists() else EXAMPLE
    if src == EXAMPLE and p != EXAMPLE:
        print(f"tangentswarm: no config at {p}: using the placeholders in {EXAMPLE.name}", file=sys.stderr)
    _stamps[p] = _stamp(p)  # before the read: a later change always shows
    with open(src, 'rb') as f:
        _cache[p] = tomllib.load(f)
    return _cache[p]


def get(*keys, default=None):
    d = load()
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def display_timezone():
    """The IANA time zone of the times on the status page: [web] display_timezone (#855).

    Unset or empty: DEFAULT_DISPLAY_TIMEZONE. A name that is not a time zone also gives the
    default, with a warning on stderr, so a typo does not stop the page."""
    v = get('web', 'display_timezone')
    if v is None or v == '':
        return DEFAULT_DISPLAY_TIMEZONE
    try:
        return ZoneInfo(v.strip()).key
    except (AttributeError, ValueError, OSError, ZoneInfoNotFoundError):
        print(f'tangentswarm: [web] display_timezone {v!r} is not a time zone: using '
              f'{DEFAULT_DISPLAY_TIMEZONE}', file=sys.stderr)
        return DEFAULT_DISPLAY_TIMEZONE


def files(*keys):
    """A list of paths from the config, with "~" expanded."""
    return [Path(os.path.expanduser(str(x))) for x in get(*keys, default=[]) or []]
