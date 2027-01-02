"""Settings of the web/ pages: the [web] table of the tangentswarm config.

The config is ~/.config/tangentswarm/config.toml (or $TANGENTSWARM_CONFIG), read with
tangentswarm.config, like the rest of the swarm. tangentswarm/config.example.toml shows the
[web] keys. Paths that the package already owns come from the package:
  board snapshot  tangentswarm.boardcache.PATH  ($SWARM_BOARD_SNAPSHOT)
  GraphQL log     tangentswarm.gqlmeter.LOG     ($SWARM_GQL_LOG)
  tmux session    tangentswarm.tmux_status.SESSION ($SWARM_TMUX_SESSION)
  parked screens  tangentswarm.parking.SCREENS  ($SWARM_PARK_SCREENS), unless [web] parked_dir
                  names another directory (tangentswarm #510)

The tangentswarm package is imported from $TANGENTSWARM_SRC when it is set, else from the
checkout that holds this file (web/ is in the tangentswarm repo).
"""
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = os.environ.get('TANGENTSWARM_SRC') or str(REPO)
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from tangentswarm import config as _config  # noqa: E402
from tangentswarm import paths as _paths  # noqa: E402

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8781
# The cookie login of the site (tangentswarm #554, web/server/site-auth.mts).
DEFAULT_SITE_SESSION_DAYS = 30
SITE_PIN_FILE = 'site-login-pin'            # in the config directory, mode 0600
SITE_SECRET_FILE = 'site-session-secret'    # in the config directory, mode 0600

# The short label of each board on the Boards grid, keyed "owner/number" (a project number is
# not unique across owners), is [web] board_labels (tangentswarm #512, #874). A board with no
# label shows a slug of its GitHub title.

# The ticket prefix of a repo, keyed "owner/repo" (tangentswarm #770, Michal 2026-12-20). The
# Table view ID of a row of such a repo is this prefix and its number (mb-5), not the label of
# its board (meth-5). They are [web] repo_prefixes; an empty entry is no prefix.

# The tmux windows that are no agent (tangentswarm #895). [web] utility_windows replaces the list.
DEFAULT_UTILITY_WINDOWS = ('claude-swarm-shells',)

# The short title of each bar of the usage strip, in the order of the strip (#1076), keyed by
# account (tangentswarm #661,
# Michal 2026-12-17). [web] bar_labels replaces any of them; an empty or unknown entry is ignored.
DEFAULT_BAR_LABELS = {
    'claude': 'Claude',
    'codex': 'Codex',
    'grok': 'Grok',
    'muse': 'Muse',
    'gemini': 'Gemini',
    'gh': 'GitHub',
    'minbot': 'minbot',
    'talk': 'Talk',
}


def get(key, default=None):
    """One [web] value, or default when it is not set."""
    v = _config.get('web', key, default=None)
    return default if v in (None, '') else v


def path(key, default=None):
    """A [web] path with "~" expanded, or default (also expanded) when it is not set."""
    v = get(key, default)
    return os.path.expanduser(str(v)) if v not in (None, '') else None


def parked_dir():
    """The directory of the saved screens of parked workers.

    [web] parked_dir when it is set, else the directory the swarm writes them to
    (parking.SCREENS). So the Parked section needs no config key (tangentswarm #510).
    """
    from tangentswarm import parking
    return path('parked_dir', str(parking.SCREENS))


def _labels(key):
    """The [web] table key as {lower-case name: label}, with no empty label. {} for no table."""
    table = _config.get('web', key, default=None)
    out = {str(k).strip().lower(): v.strip() for k, v in (table.items() if isinstance(table, dict) else ())
           if isinstance(v, str)}
    return {k: v for k, v in out.items() if v}


def board_labels():
    """{"owner/number": label}: [web] board_labels. Keys are lower case."""
    return _labels('board_labels')


def repo_prefixes():
    """{"owner/repo": prefix}: [web] repo_prefixes. Keys are lower case."""
    return _labels('repo_prefixes')


def ci_badge_labels():
    """{"owner/repo": label} of the CI buttons in the header (tangentswarm #1071): MN for the platform
    and swarm for the swarm's own repo, then [web] ci_badge_label on top. Keys are lower case. An empty
    label keeps the default, because a button needs a name."""
    from tangentswarm import localcfg
    return {localcfg.MAIN_REPO.lower(): 'MN', localcfg.SWARM_REPO.lower(): 'swarm', **_labels('ci_badge_label')}


def utility_windows():
    """The tmux windows that are no agent (tangentswarm #895), so the Table view never shows them
    as an interactive session: [web] utility_windows (DEFAULT_UTILITY_WINDOWS when it is no
    list), and always the window of the Merge Queue runner."""
    from tangentswarm import mergequeue
    names = get('utility_windows')
    names = names if isinstance(names, list) else DEFAULT_UTILITY_WINDOWS
    return {n.strip() for n in names if isinstance(n, str) and n.strip()} | ({mergequeue.WINDOW} - {''})


def web_root():
    """The directory that nginx serves the page from. It holds the version.json of the served
    build (tangentswarm #528).

    $SWARM_WEB_ROOT (the setting of the deploy), else [web] web_root, else the deploy's default
    (webdeploy.DEFAULT_ROOT). 'off' in $SWARM_WEB_ROOT turns only the deploy step off."""
    from tangentswarm import webdeploy
    env = os.environ.get('SWARM_WEB_ROOT', '').strip()
    if env and env.lower() != 'off':
        return os.path.expanduser(env)
    return path('web_root', webdeploy.DEFAULT_ROOT)


def site_pin_file():
    """The file with the scrypt hash of the login PIN (set_site_pin.py writes it)."""
    return path('site_pin_file', str(_paths.config_dir() / SITE_PIN_FILE))


def site_secret_file():
    """The file with the secret that signs the session cookie. The server makes it."""
    return path('site_secret_file', str(_paths.config_dir() / SITE_SECRET_FILE))


def site_session_days():
    """How many days a session cookie lasts after its last refresh. At least 1."""
    days = float(get('site_session_days', DEFAULT_SITE_SESSION_DAYS))
    if not 1 <= days <= 3650:
        raise ValueError(f'[web] site_session_days must be from 1 to 3650, not {days:g}')
    return days


def settings():
    """What the Node server needs, as plain JSON values."""
    from tangentswarm import boardcache, gqlmeter, p6cap, tmux_status
    return {
        'host': str(get('host', DEFAULT_HOST)),
        'port': int(get('port', DEFAULT_PORT)),
        'parked_dir': parked_dir(),
        'claude_projects': path('claude_projects', '~/.claude/projects'),
        'board_snapshot': str(boardcache.PATH),
        'gql_log': str(gqlmeter.LOG),
        'boards_cache': path('boards_cache', str(_paths.state_dir() / 'web' / 'boards-cache.json')),
        # tangentswarm #854: the header load. The limit is the 1-minute load rule of the start gate.
        'load_history': path('load_history', str(_paths.state_dir() / 'web' / 'load-history.json')),
        'load_per_cpu': p6cap.LOAD_PER_CPU,
        # tangentswarm #1044: the RAM and disk samples of the header bars.
        'host_history': path('host_history', str(_paths.state_dir() / 'web' / 'host-history.json')),
        'tmux_session': tmux_status.SESSION,
        'web_root': web_root(),
        'site_pin_file': site_pin_file(),
        'site_secret_file': site_secret_file(),
        'site_session_days': site_session_days(),
        'display_timezone': _config.display_timezone(),
    }


def bar_labels():
    """{account: short title}: DEFAULT_BAR_LABELS, then the [web] bar_labels table on top.

    Keys are lower case. Only the accounts of DEFAULT_BAR_LABELS take a label. An empty label
    keeps the default, because every bar needs a title."""
    out = dict(DEFAULT_BAR_LABELS)
    table = _config.get('web', 'bar_labels', default=None)
    for k, v in (table.items() if isinstance(table, dict) else ()):
        key, label = str(k).strip().lower(), v.strip() if isinstance(v, str) else ''
        if key in out and label:
            out[key] = label
    return out
