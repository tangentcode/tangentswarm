"""Read-only client of the swarm status page's loopback API (tangentswarm #900).

The board and status tools of swarm-mcp (tangentswarm.mcp_server) use it. The status page server
(web/server/server.mts, 127.0.0.1:8781) already caches the boards, the windows, the limits and the
events, so a read here makes no GitHub GraphQL call of its own. This module only sends GET
requests, and only to the paths in TIMEOUTS.

The functions here shape the answers for an agent: they filter, join and cap them, because the
raw answers are big (the boards are more than 1 MB). Cards and windows are always matched by repo
AND number: a number alone is not unique across repos.

The address: $SWARM_STATUS_URL, else [web] host and port of the config, else 127.0.0.1:8781.
"""
import html
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

DEFAULT_HOST = '127.0.0.1'   # as web/server/webconfig.py
DEFAULT_PORT = 8781
# The paths this client may read, each with its timeout in seconds. A cold read of the server can
# be slow: limits asks each account (the server gives it 75 s), boards may read GitHub.
TIMEOUTS = {'health': 5, 'boards': 60, 'merge-queue': 30, 'why': 30, 'windows': 30, 'limits': 80,
            'transcript': 30, 'parked-screen': 30, 'touched': 30, 'issue-events': 30, 'merged': 30}
CLOSED_COLUMNS = ('done', 'canceled')
WAITING_COLUMNS = ('needs input', 'blocked')
QUEUE_COLUMNS = ('Ready', 'Pre-Merge', 'Merge Queue', 'Merging')
MAX_CARDS = 500
MAX_WHY_REFS = 10      # as WHY_MAX_REFS in web/server/why.mts
MAX_EVENT_REFS = 40    # as MAX_REFS in web/server/issue-events.mts
MAX_ENTRIES = 300      # transcript entries in one page
REPO_RE = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')

# The host is loopback: never send these requests through an http_proxy of the environment.
urlopen = urllib.request.build_opener(urllib.request.ProxyHandler({})).open   # tests replace it


class StatusError(RuntimeError):
    """The status page is down or refused the read. data: its JSON answer, when it gave one."""

    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data if isinstance(data, dict) else {}


def base_url():
    env = os.environ.get('SWARM_STATUS_URL', '').strip()
    if env:
        return env.rstrip('/')
    host = str(config.get('web', 'host') or DEFAULT_HOST)
    host = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host)
    return f"http://{f'[{host}]' if ':' in host else host}:{int(config.get('web', 'port') or DEFAULT_PORT)}"


def _json(raw):
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def get(name, **params):
    """The JSON answer of GET /status/api/<name>. Raises StatusError when the page is down, or
    when the answer is not ok."""
    timeout = TIMEOUTS[name]
    base = base_url()
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f'{base}/status/api/{name}' + (f'?{query}' if query else '')
    try:
        with urlopen(url, timeout=timeout) as r:
            data = _json(r.read())
    except urllib.error.HTTPError as e:   # it is up, and it says why it refused
        with e:
            try:
                data = _json(e.read()) or {}
            except (OSError, http.client.HTTPException):
                data = {}
        why = data.get('error') or '; '.join(map(str, data.get('errors') or [])) or f'HTTP {e.code}'
        raise StatusError(f'the swarm status page could not answer {name}: {why}', data) from e
    except (OSError, http.client.HTTPException) as e:
        reason = getattr(e, 'reason', None) or e
        if isinstance(reason, TimeoutError):
            raise StatusError(f'the swarm status page at {base} did not answer {name} in {timeout} s') from e
        raise StatusError(f'the swarm status page is not reachable at {base} ({reason or type(e).__name__}). '
                          'Its service may be down.') from e
    if data is None:
        raise StatusError(f'the swarm status page gave an answer to {name} that is not a JSON object')
    if data.get('ok') is False:
        raise StatusError(f"the swarm status page could not answer {name}: {data.get('error') or 'not ok'}", data)
    return data


def health():
    """Never raises for a page that is down: that is the answer."""
    try:
        return {**get('health'), 'url': base_url()}
    except StatusError as e:
        return {'ok': False, 'error': str(e), 'url': base_url()}


# ---------------------------------------------------------------------------
# helpers

def _low(s):
    return str(s or '').strip().lower()


def _clamp(n, low, high):
    return max(low, min(int(n), high))


def _ref(repo, number):
    """'owner/name#n', lower case, as the server keys its refs."""
    repo = str(repo or '').strip()
    if not REPO_RE.fullmatch(repo):
        raise ValueError(f'repo must be owner/name, not {repo!r}')
    if int(number) < 1:
        raise ValueError(f'number must be an issue or PR number, not {number}')
    return f'{repo.lower()}#{int(number)}'


def _repo_is(have, want):
    """want is owner/name, or only the name."""
    have, want = _low(have), _low(want)
    return bool(have) and (have == want if '/' in want else have.rpartition('/')[2] == want)


def _card_ref(c):
    return f"{_low(c.get('repo'))}#{c.get('number')}"


def _linked(items):
    """The refs of a closes list (texts) or a closedBy list ({ref, ...})."""
    return [_low(i.get('ref') if isinstance(i, dict) else i) for i in items or []]


def _compact(d):
    """d without its empty values. False and 0 stay."""
    return {k: v for k, v in d.items() if v not in (None, '', [], {})}


def _boards():
    d = get('boards', board='all')
    return d, d.get('boards') or []


def _pick_boards(boards, want):
    """The boards that want names: a project number, owner/number, the label or the title."""
    if want is None or _low(want) in ('', 'all'):
        return boards
    w = _low(want)
    out = [b for b in boards if w in (str(b.get('number')), _low(b.get('key')), _low(b.get('label')), _low(b.get('title')))]
    if not out:
        names = ', '.join(f"{b.get('key')} ({b.get('label')}, {b.get('title')})" for b in boards)
        raise ValueError(f'no board {want!r}. The boards: {names or "none"}')
    return out


def _column(c):
    return c.get('status') or '(no column)'


def _columns(b, cards):
    """The columns of a board in board order, then any other column that one of the cards has."""
    return list(dict.fromkeys([*(b.get('columns') or []), *map(_column, cards)]))


def _freshness(d):
    """How old the board data can be."""
    return {'generated_at': d.get('generated_at'), 'github_paused_until': d.get('paused_until')}


def _board_head(b):
    return {**{k: b.get(k) for k in ('key', 'label', 'title', 'fetched_at')},
            **_compact({'error': b.get('error')})}


# ---------------------------------------------------------------------------
# boards

def list_boards():
    d, boards = _boards()
    out = []
    for b in boards:
        cards = b.get('cards') or []
        counts = dict.fromkeys(_columns(b, cards), 0)
        for c in cards:
            counts[_column(c)] += 1
        out.append({**_board_head(b), 'number': b.get('number'), 'url': b.get('url'), 'swarm': b.get('swarm'),
                    'repos': b.get('repos') or [], 'columns': counts})
    return {**_freshness(d), 'boards': out}


def board_cards(board=None, column=None, label=None, repo=None, number=None, include_closed=False, limit=100):
    d, boards = _boards()
    boards = _pick_boards(boards, board)
    if column is not None:
        known = list(dict.fromkeys(x for b in boards for x in _columns(b, b.get('cards') or [])))
        if _low(column) not in map(_low, known):
            raise ValueError(f"no column {column!r}. The columns: {', '.join(known) or 'none'}")
    # a caller that names a column or a card wants it, also when it is done
    show_closed = include_closed or column is not None or number is not None
    room = limit = _clamp(limit, 1, MAX_CARDS)
    total = hidden = 0
    out = []
    for b in boards:
        hits = []
        for c in b.get('cards') or []:
            if (column is not None and _low(_column(c)) != _low(column)
                    or label is not None and _low(label) not in map(_low, c.get('labels') or [])
                    or repo is not None and not _repo_is(c.get('repo'), repo)
                    or number is not None and c.get('number') != int(number)):
                continue
            if not show_closed and _low(c.get('status')) in CLOSED_COLUMNS:
                hidden += 1
                continue
            hits.append(c)
        total += len(hits)
        groups = {}
        for col in _columns(b, hits):
            cards = [c for c in hits if _column(c) == col]
            if cards and room:
                groups[col] = [_compact({k: v for k, v in c.items() if k != 'status'}) for c in cards[:room]]
                room -= len(groups[col])
        if groups or b.get('error'):
            out.append({**_board_head(b), 'columns': groups})
    return {**_freshness(d), 'total': total, 'shown': limit - room, 'closed_not_shown': hidden, 'boards': out}


def merge_queue():
    places = get('merge-queue').get('places') or []
    out = {'places': places}
    try:
        d, boards = _boards()
    except StatusError as e:   # the place and its queue are still a useful answer
        return {**out, 'boards': None, 'boards_error': str(e)}
    rows = []
    for b in boards:
        cards = b.get('cards') or []
        groups = {col: [{k: c.get(k) for k in ('kind', 'repo', 'number', 'title', 'url', 'draft', 'labels', 'moved')}
                        for c in cards if _low(c.get('status')) == col.lower()] for col in QUEUE_COLUMNS}
        if any(groups.values()) or b.get('error'):
            rows.append({**_board_head(b), 'columns': groups})
    return {**out, **_freshness(d), 'boards': rows}


def _cards_of(ref):
    """(the cards of ref, every card by ref, an error text). A card can be on more than one board."""
    try:
        _, boards = _boards()
    except StatusError as e:
        return [], {}, str(e)
    index = {}
    for b in boards:
        for c in b.get('cards') or []:
            if c.get('repo') and c.get('number'):
                index.setdefault(_card_ref(c), []).append({**c, 'board': b.get('key')})
    return index.get(ref, []), index, ''


def _brief(ref, c):
    return {'ref': ref, **{k: c.get(k) for k in ('board', 'status', 'kind', 'title', 'url')}}


def why_card_waits(repo, number):
    ref = _ref(repo, number)
    cards, index, err = _cards_of(ref)
    # As the Table view: the card, the issues it closes (they hold its "Blocked by" links), and
    # the PRs that close it when they wait too.
    refs = [ref]
    for c in cards:
        refs += _linked(c.get('closes'))
        refs += [r for r in _linked(c.get('closedBy'))
                 if any(_low(x.get('status')) in WAITING_COLUMNS for x in index.get(r, []))]
    refs = list(dict.fromkeys(refs))[:MAX_WHY_REFS]
    d = get('why', refs=','.join(refs))
    return {'cards': [_brief(r, c) for r in refs for c in index.get(r, [])],
            **{k: d.get(k) for k in ('generated_at', 'refs', 'question', 'blocked', 'errors')},
            **_compact({'boards_error': err})}


# ---------------------------------------------------------------------------
# windows, limits, transcripts

def _window_is(w, repo, number):
    t = w.get('ticket_info') or {}
    col = w.get('board_column') or {}
    if repo is not None:
        have = t.get('repo') or w.get('repo')
        if have:
            if not _repo_is(have, repo):
                return False
        else:   # an old parked record has no repo: its worktree is <name> or <name>.<branch>
            name, tree = _low(repo).rpartition('/')[2], _low(os.path.basename(w.get('worktree') or ''))
            if tree != name and not tree.startswith(name + '.'):
                return False
    return number is None or int(number) in (t.get('number'), (t.get('pr') or {}).get('number'),
                                             col.get('number'), w.get('pr'))


def swarm_windows(repo=None, number=None, state=None, parked_limit=20):
    d = get('windows')
    live = [w for w in d.get('windows') or [] if _window_is(w, repo, number)
            and (state is None or _low(w.get('state')) == _low(state))]
    parked = [] if state is not None and _low(state) != 'parked' else \
        [w for w in d.get('parked') or [] if _window_is(w, repo, number)]
    parked.sort(key=lambda w: w.get('parked_at') or 0, reverse=True)
    return {**{k: d.get(k) for k in ('generated_at', 'session', 'counts', 'claude_windows', 'capacity')},
            'windows': [_compact(w) for w in live], 'parked_total': len(parked),
            'parked': [_compact(w) for w in parked[:_clamp(parked_limit, 0, MAX_CARDS)]]}


def usage_limits():
    return get('limits')


def _clip(text, limit):
    text = str(text or '')
    return (text, 0) if len(text) <= limit else (text[:limit], len(text) - limit)


def worker_transcript(pane=None, parked=None, before=None, limit=30, max_chars=2000):
    if bool(pane) == bool(parked):
        raise ValueError('give pane (%NNN) or parked (a key), one of them: swarm_windows lists both')
    d = get('transcript', pane=pane or None, parked=parked or None, before=before,
            limit=_clamp(limit, 1, MAX_ENTRIES))
    max_chars = _clamp(max_chars, 100, 20000)
    entries = []
    for e in d.get('entries') or []:
        text, cut = _clip(e.get('text'), max_chars)
        entries.append(_compact({**e, 'text': text, 'cut': cut + (e.get('cut') or 0) or None}))
    return {**{k: v for k, v in d.items() if k != 'ok'}, 'entries': entries}


def parked_screen(key, lines=100):
    d = get('parked-screen', key=key)
    # the server escapes the screen text, so each tag is one of its color spans
    rows = html.unescape(re.sub(r'<[^>]*>', '', d.get('html') or '')).rstrip().split('\n')
    lines = _clamp(lines, 1, 2000)
    return {'key': d.get('key'), 'parked_at': d.get('parked_at'), 'lines_total': len(rows),
            'truncated': bool(d.get('truncated')) or len(rows) > lines, 'text': '\n'.join(rows[-lines:])}


# ---------------------------------------------------------------------------
# activity

def recently_touched(repo=None, board=None, limit=30):
    d = get('touched')
    touched = {k if k.startswith('item:') else k.lower(): t for k, t in (d.get('touched') or {}).items()}
    out = {'generated_at': d.get('generated_at'), 'since': d.get('since')}
    try:
        boards = _pick_boards(_boards()[1], board)
    except StatusError as e:
        if board is not None:
            raise
        boards, out['boards_error'] = [], str(e)
    rows = {}
    for b in boards:
        for c in b.get('cards') or []:
            if not c.get('repo') or not c.get('number'):
                continue
            ref = _card_ref(c)
            # a Status move by hand is keyed by the board item, not by the repo and the number
            times = [t for t in (touched.get(ref), touched.get(f"item:{c.get('id')}")) if t]
            if times and (ref not in rows or max(times) > rows[ref]['touched_at']):
                rows[ref] = {**_brief(ref, {**c, 'board': b.get('key')}), 'touched_at': max(times)}
    if board is None:   # an issue or PR with no card
        for ref, t in touched.items():
            if not ref.startswith('item:'):
                rows.setdefault(ref, {'ref': ref, 'touched_at': t})
    hits = [r for ref, r in rows.items() if repo is None or _repo_is(ref.partition('#')[0], repo)]
    hits.sort(key=lambda r: r['touched_at'], reverse=True)
    return {**out, 'total': len(hits), 'items': hits[:_clamp(limit, 1, MAX_CARDS)]}


def merged_prs(repo=None, hours=24, limit=50):
    d = get('merged')
    since = time.time() - max(0.0, float(hours)) * 3600
    hits = [m for m in d.get('merges') or [] if (m.get('at') or 0) >= since
            and (repo is None or _repo_is(m.get('repo'), repo))]
    hits.sort(key=lambda m: m['at'], reverse=True)
    return {'generated_at': d.get('generated_at'), 'total': len(hits), 'merges': [
        {'repo': m['repo'], 'number': m['n'], 'merged_at': m['at'], 'url': f"https://github.com/{m['repo']}/pull/{m['n']}"}
        for m in hits[:_clamp(limit, 1, MAX_CARDS)]]}


def issue_events(repo, number, include_linked=True, include_noise=False, limit=50):
    ref = _ref(repo, number)
    cards, index, err = _cards_of(ref)
    refs = [ref]
    if include_linked:
        for c in cards:
            refs += _linked(c.get('closes')) + _linked(c.get('closedBy'))
    refs = list(dict.fromkeys(refs))
    refs += [f"item:{c['id']}" for r in refs for c in index.get(r, []) if c.get('id')]   # moves by hand
    d = get('issue-events', refs=','.join(refs[:MAX_EVENT_REFS]))
    events = [e for e in d.get('events') or [] if include_noise or not e.get('noise')]
    events.sort(key=lambda e: e.get('t') or 0)
    return {'generated_at': d.get('generated_at'), 'refs': d.get('refs'), 'total': len(events),
            'events': [_compact(e) for e in events[-_clamp(limit, 1, 300):]], **_compact({'boards_error': err})}
