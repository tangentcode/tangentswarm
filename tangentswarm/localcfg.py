"""The details of the local setup, read from config.toml (tangentswarm #874).

The code names no repository, GitHub login, host, bot account or local path of one
installation. They are in the config (config.py has the file, config.example.toml documents
each key), or they are derived from it. The other modules take them from here.

The values are read once, when a process starts: restart the services after a change. Only the
[[boards]] and [project] repos are read again while a service runs (board.reload, #851).

A key that is not set never gets the value of another installation. A list is then empty and
a name is '' or a neutral word. `missing()` names the keys the swarm daemons cannot work
without; they refuse to start then (require()), so an old config file is a clear error and
not a swarm that ignores its maintainer's answers.
"""
import os
import re
import socket
import sys
from pathlib import Path

from . import config

NOBODY = 'the maintainer'  # the name in the messages when [human] name is not set
NO_LOGIN = '(not set)'     # no GitHub login has this form: a key that is not set matches no account, also not a missing author


def text(*keys, default=''):
    """A string of the config, stripped; default when it is not set or empty."""
    v = config.get(*keys)
    return str(v).strip() or default if v is not None else default


def words(*keys, default=()):
    """A tuple of strings: a TOML list, or one string with spaces between the words. A wrong
    shape raises: a typo must not silently turn a protection off."""
    v = config.get(*keys)
    if v is None:
        return tuple(default)
    if isinstance(v, str):
        return tuple(v.split())
    if isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v):
        return tuple(x for x in v if x)
    raise ValueError(f"[{'.'.join(keys[:-1])}] {keys[-1]} must be a list of strings (got {v!r})")


def table(*keys):
    """A table of the config as a new dict, {} when it is not set. A wrong shape raises."""
    v = config.get(*keys, default={})
    if not isinstance(v, dict):
        raise ValueError(f"[{'.'.join(keys)}] must be a table (got {v!r})")
    return dict(v)


def path(*keys, default):
    """A path of the config with "~" expanded, else default."""
    return Path(os.path.expanduser(text(*keys) or str(default)))


def env_or(env, *keys, default=''):
    """The environment variable env when it is set, else the config value, else default."""
    v = os.environ.get(env)
    return v if v is not None else text(*keys, default=default)


def env_words(env, *keys, default=()):
    """env_or for a list: the variable holds the words with spaces between them."""
    v = os.environ.get(env)
    return tuple(v.split()) if v is not None else words(*keys, default=default)


def worktrees():
    """[host] worktrees: the directory of the clones and the worker trees. Read at call time, for
    the callers that must follow a changed HOME (the tests)."""
    return path('host', 'worktrees', default=Path.home() / 'ver')


def live_checkout():
    """[swarm] live_checkout: the checkout that the services run from. Read at call time."""
    return path('swarm', 'live_checkout', default=worktrees() / 'tangentswarm.flow-live')


def swarm_python():
    """[swarm] python: the Python of the services' venv. It has the test packages too. Read at
    call time. The links are kept: a resolved link of a venv is the Python with no packages."""
    return path('swarm', 'python', default=Path.home() / '.venvs' / 'swarm-tmux' / 'bin' / 'python')


def _all_repos():
    out = list(config.get('project', 'repos', default=[]) or [])
    for b in config.get('boards', default=[]) or []:
        out += b.get('repos') or []
    return out


def _main_repo():
    """The repo of the staging cascade: the first repo that [project] staging names, else the
    first of [project] repos. '' with no [project] repos."""
    staging = config.get('project', 'staging')
    if isinstance(staging, (list, tuple)) and staging:
        return str(staging[0])
    return str(next(iter(config.get('project', 'repos', default=[]) or []), ''))


def _swarm_repo():
    """[swarm] repo, else the board repo with the name of this package."""
    return text('swarm', 'repo') or next((r for r in _all_repos() if r.split('/')[-1] == 'tangentswarm'), '')


MAIN_REPO = _main_repo()                          # owner/name
MAIN_OWNER, _, MAIN_NAME = MAIN_REPO.partition('/')
OWNER = text('project', 'owner') or MAIN_OWNER    # the owner of a board that names none
SWARM_REPO = _swarm_repo()
HUMAN = text('human', 'name', default=NOBODY)
HUMAN_RE = re.escape(HUMAN)                       # the name in a regex (those ignore the case)
HUMAN_LOGIN = text('human', 'login', default=NO_LOGIN).lower()      # also the gh identity of the workers
HOST = text('host', 'name') or socket.gethostname().split('.')[0]
WORKTREES = worktrees()
WORKTREES_TEXT = text('host', 'worktrees', default='~/ver')  # with the "~", for a later expanduser
MAIN_CLONE = WORKTREES / (MAIN_NAME or 'main')
MAIN_TREE_PREFIX = f"{MAIN_NAME or 'main'}."      # a worker tree is <WORKTREES>/<name>.<slug>
MINBOT_LOGIN = text('minbot', 'login', default=NO_LOGIN).lower()    # the GitHub App of minbot, without "[bot]"


def is_human(login):
    """True when login is the maintainer's. Never true with no [human] login."""
    return (login or '').lower() == HUMAN_LOGIN


REQUIRED = (('project', 'number'), ('project', 'repos'), ('human', 'name'), ('human', 'login'))


def missing():
    """The required keys that the config does not set, as "[table] key"."""
    return [f"[{t}] {k}" for t, k in REQUIRED if not config.get(t, k)]


def require(prog):
    """Stop a daemon whose config lacks a required key (exit status 2)."""
    lost = missing()
    if lost:
        print(f"{prog}: {config.path()} does not set {', '.join(lost)}; config.example.toml "
              f"documents each key", file=sys.stderr)
        raise SystemExit(2)
