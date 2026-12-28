"""The swarm's own board store, checked against GitHub (tangentswarm #217, stage 2).

GitHub Projects stays the board of record. This store is a CHECK that runs in parallel with
it: a board the panel can read (places, cards, moves) that is built from the swarm's
events DB (eventdb, tangentswarm #32), never from a read of the GitHub board. Each day
`swarm-board-store check` reads the GitHub board and says one of two things: the store
matches the GitHub board, or here is the first place where it does not. Nothing here
writes to GitHub, and nothing in the swarm reads its decisions from this store (stage 3,
the flip, is a later and separate decision).

The store is one SQLite file, ~/.local/state/swarm-flow/swarm-board.sqlite
($SWARM_BOARD_STORE):

  places   the Status columns of each board (board, name, option id, position)
  cards    one row per project item (keyed by its item node id, unique across boards):
           board, content node id, kind, repo, number, place, open, gone, and a stamp per
           field (place_at, state_at, gone_at)
  moves    append-only: each place change the events gave a card
  checks   append-only: each comparison with GitHub and its result
  meta     the events cursor (the last events row folded) and the seed time of each board

Events folded (update()), in events-row order, each one under its own stamp:

  webhook projects_v2_item   created / converted / restored / edited (the Status field) /
                             deleted / archived. Stamp: projects_v2_item.updated_at.
  webhook pull_request,      closed / reopened set the card's open state; any of them fills
          issues             the repo and number of a card by its content node id.
  board / hr-gate 'move'     the swarm's own moves (board.move_card, hr-gate). Applied only
                             to a card the store has. Stamp: the time of the row.

A change older than the card's stamp for that field is ignored (an out-of-order or
duplicate delivery), and a delivery GitHub sent twice (reason 'duplicate') is never read.

A board is seeded from a GitHub read (seed): that is the start state. After the seed, only
events change it. The check reads GitHub again and lists every difference. A card that
changed while the read ran (SKEW) is not a difference: the read may have seen either side.

tangentswarm #902: swarm-promoted keeps the store (keep): it makes the file, seeds each board
once, folds the new events every KEEP_EVERY s, and once per RECONCILE_EVERY s runs the check of
each board. A board that differs is seeded again, after the difference is recorded. A reader
opens the store with current(), which folds the newest events first.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from . import board, eventdb

SKEW = float(os.environ.get('SWARM_BOARD_STORE_SKEW', '10'))  # seconds of clock skew around a GitHub read
BATCH = 5000
KEEP_EVERY = float(os.environ.get('SWARM_BOARD_STORE_EVERY', '60'))  # s between two folds; 0: the store is not kept
RECONCILE_EVERY = float(os.environ.get('SWARM_BOARD_STORE_RECONCILE', '86400'))  # s between two GitHub reads of a board
RETRY_EVERY = float(os.environ.get('SWARM_BOARD_STORE_RETRY', '1800'))  # s before a failed GitHub read is tried again
KINDS = ('PullRequest', 'Issue')

# the events rows the store folds (see the module doc)
_WHERE = ("id > ? AND id <= ? AND ((stage='received' AND sig_ok=1 AND reason IS NULL "
          "AND event IN ('projects_v2_item', 'pull_request', 'issues')) "
          "OR (stage='event' AND event='move' AND source IN ('board', 'hr-gate') AND error IS NULL))")


def default_path():
    return os.environ.get('SWARM_BOARD_STORE') or str(Path.home() / '.local' / 'state' / 'swarm-flow'
                                                       / 'swarm-board.sqlite')


def _ts(iso):
    """Epoch seconds of a GitHub ISO time, or None."""
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def _et(t):
    return datetime.fromtimestamp(t, eventdb.ET).isoformat(timespec='seconds')


class NotSeeded(Exception):
    pass


class Store:
    """The board store. Every read-modify-write runs in one BEGIN IMMEDIATE transaction, so two
    processes (a check and a timer run) never fold the same events twice."""

    def __init__(self, path=None, boards=None):
        path = str(path or default_path())
        if path != ':memory:':
            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        self.path = path
        self.boards = list(board.projects() if boards is None else boards)
        self.db = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if path != ':memory:':
            self.db.execute('PRAGMA journal_mode=WAL')
        with self.tx():
            for stmt in """
                CREATE TABLE IF NOT EXISTS places(board INTEGER NOT NULL, name TEXT NOT NULL, option TEXT,
                    pos INTEGER, PRIMARY KEY(board, name));
                CREATE TABLE IF NOT EXISTS cards(item TEXT PRIMARY KEY, board INTEGER NOT NULL, content TEXT,
                    kind TEXT, repo TEXT, number INTEGER, place TEXT, place_at REAL,
                    open INTEGER NOT NULL DEFAULT 1, state_at REAL, gone INTEGER NOT NULL DEFAULT 0,
                    gone_at REAL, event INTEGER);
                CREATE INDEX IF NOT EXISTS cards_board ON cards(board);
                CREATE INDEX IF NOT EXISTS cards_content ON cards(content);
                CREATE TABLE IF NOT EXISTS moves(id INTEGER PRIMARY KEY, item TEXT NOT NULL, board INTEGER,
                    frm TEXT, dest TEXT, at REAL, event INTEGER, source TEXT, actor TEXT);
                CREATE TABLE IF NOT EXISTS checks(id INTEGER PRIMARY KEY, board INTEGER, at REAL, at_et TEXT,
                    cursor INTEGER, cards INTEGER, match INTEGER, first TEXT, diffs TEXT, during TEXT);
                CREATE TABLE IF NOT EXISTS content(node TEXT PRIMARY KEY, repo TEXT, number INTEGER,
                    open INTEGER, state_at REAL);
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TRIGGER IF NOT EXISTS moves_no_update BEFORE UPDATE ON moves
                    BEGIN SELECT RAISE(ABORT, 'moves is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS checks_no_update BEFORE UPDATE ON checks
                    BEGIN SELECT RAISE(ABORT, 'checks is append-only'); END;
            """.split(';\n'):
                if stmt.strip():
                    self.db.execute(stmt)
            for b in self.boards:
                for pos, name in enumerate(board.COLUMNS):
                    self.db.execute('INSERT OR REPLACE INTO places VALUES(?, ?, ?, ?)',
                                    (b.number, name, b.option.get(name), pos))

    def tx(self):
        return _Tx(self.db)

    def meta(self, key, default=None):
        r = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return r[0] if r else default

    def set_meta(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES(?, ?)', (key, str(value)))

    def card(self, item):
        r = self.db.execute('SELECT * FROM cards WHERE item=?', (item,)).fetchone()
        return dict(r) if r else None

    def cards(self, board_number):
        return [dict(r) for r in self.db.execute('SELECT * FROM cards WHERE board=? ORDER BY repo, number, item',
                                                 (board_number,))]

    def seeded(self, board_number):
        v = self.meta(f'seeded:{board_number}')
        return float(v) if v else None

    def view(self, board_number, moves=50):
        """The board as the panel reads it: {board, places: [{name, cards: [...]}], moves: [...]}.
        Only open cards on the board are placed; a card with no Status is in place None."""
        places = [r['name'] for r in self.db.execute('SELECT name FROM places WHERE board=? ORDER BY pos',
                                                     (board_number,))]
        by = {p: [] for p in places}
        none = []
        for c in self.cards(board_number):
            if c['gone'] or not c['open']:
                continue
            row = {k: c[k] for k in ('item', 'kind', 'repo', 'number', 'place_at')}
            (by[c['place']] if c['place'] in by else none).append(row)
        out = [{'name': p, 'cards': by[p]} for p in places]
        if none:
            out.append({'name': None, 'cards': none})
        mv = [dict(r) for r in self.db.execute('SELECT * FROM moves WHERE board=? ORDER BY id DESC LIMIT ?',
                                               (board_number, int(moves)))]
        return {'board': board_number, 'seeded': self.seeded(board_number),
                'cursor': int(self.meta('cursor', 0)), 'places': out, 'moves': mv}

    def last_check(self, board_number):
        r = self.db.execute('SELECT * FROM checks WHERE board=? ORDER BY id DESC LIMIT 1', (board_number,)).fetchone()
        return dict(r) if r else None


class _Tx:
    """BEGIN IMMEDIATE ... COMMIT (ROLLBACK on an error): the write lock is held from the
    first read, so a read-modify-write never races another process."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.db.execute('BEGIN IMMEDIATE')
        return self.db

    def __exit__(self, kind, *exc):
        self.db.execute('ROLLBACK' if kind else 'COMMIT')


# -- fold the events -------------------------------------------------------------------------

def _newer(at, mine):
    """True when a change stamped at may overwrite a field stamped mine (not older)."""
    return mine is None or at is None or at >= mine


def _adopt(db, item):
    """Codex on PR #349: a close, reopen, repo or number that came in before the card did is
    kept by content node id (the content table). Give it to the card, unless the card holds a
    newer state."""
    c = db.execute('SELECT * FROM cards WHERE item=?', (item,)).fetchone()
    k = db.execute('SELECT * FROM content WHERE node=?', (c['content'],)).fetchone() if c and c['content'] else None
    if not k:
        return
    db.execute('UPDATE cards SET repo=coalesce(repo, ?), number=coalesce(number, ?) WHERE item=?',
               (k['repo'], k['number'], item))
    if k['open'] is not None and (k['state_at'] is None or _newer(k['state_at'], c['state_at'])):
        db.execute('UPDATE cards SET open=?, state_at=? WHERE item=?', (k['open'], k['state_at'], item))


def _older(mine, t0):
    """True when a field stamped mine is older than t0 (or has no stamp): the seed may write it."""
    return mine is None or mine < t0


def _ensure(db, item, bnum, ev, content=None, kind=None, at=None):
    """The card row of item; a new card has no place yet. It adopts the kept content state.
    Codex on PR #349: a card made by an event stamped at is on the board from at (gone_at),
    so a seed whose read started before at does not take it off the board."""
    r = db.execute('SELECT * FROM cards WHERE item=?', (item,)).fetchone()
    if r:
        if (content and content != r['content']) or (kind and kind != r['kind']):
            db.execute('UPDATE cards SET content=coalesce(?, content), kind=coalesce(?, kind) WHERE item=?',
                       (content, kind, item))
            _adopt(db, item)
            r = db.execute('SELECT * FROM cards WHERE item=?', (item,)).fetchone()
        return dict(r), False
    db.execute('INSERT INTO cards(item, board, content, kind, event, gone, gone_at) VALUES(?, ?, ?, ?, ?, 0, ?)',
               (item, bnum, content, kind, ev, at))
    _adopt(db, item)
    return dict(db.execute('SELECT * FROM cards WHERE item=?', (item,)).fetchone()), True


def _move(db, card, place, at, row):
    """Put card in place, unless the card holds a newer place (an out-of-order event).
    True when the place changed (a moves row is written)."""
    if not _newer(at, card['place_at']):
        return False
    at_ = max(at or 0, card['place_at'] or 0) or None
    if card['place'] == place and card['place_at'] is not None:
        db.execute('UPDATE cards SET place_at=? WHERE item=?', (at_, card['item']))
        return False
    db.execute('UPDATE cards SET place=?, place_at=?, event=? WHERE item=?', (place, at_, row['id'], card['item']))
    db.execute('INSERT INTO moves(item, board, frm, dest, at, event, source, actor) VALUES(?, ?, ?, ?, ?, ?, ?, ?)',
               (card['item'], card['board'], card['place'], place, at, row['id'],
                row.get('source') or 'webhook', row.get('actor') or row.get('sender')))
    return True


def _set(db, card, field, value, at):
    """open or gone with its own stamp (state_at, gone_at): an older change is ignored."""
    stamp = {'open': 'state_at', 'gone': 'gone_at'}[field]
    if not _newer(at, card[stamp]):
        return False
    db.execute(f'UPDATE cards SET {field}=?, {stamp}=? WHERE item=?',
               (int(value), max(at or 0, card[stamp] or 0) or None, card['item']))
    return True


def _body(row):
    try:
        v = json.loads(row.get('body') or 'null')
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}


def _fold_item(db, row, by_id):
    p = _body(row)
    it = p.get('projects_v2_item') or {}
    b = by_id.get(it.get('project_node_id'))
    item = it.get('node_id')
    if b is None or not item:
        return False
    at = _ts(it.get('updated_at')) or row['received']
    action = p.get('action') or ''
    content, kind = it.get('content_node_id'), it.get('content_type')
    if action not in ('created', 'converted', 'restored', 'edited', 'deleted', 'archived'):
        return False  # reordered: no place changes
    # Codex on PR #349: a removal of a card the store does not have yet is kept as a tombstone
    # (gone, with its stamp), so an older create or edit delivered later cannot bring it back.
    card, _ = _ensure(db, item, b.number, row['id'], content, kind, at)
    if action in ('deleted', 'archived'):
        return _set(db, card, 'gone', 1, at)
    if action in ('created', 'converted', 'restored'):  # on the board from at (an older removal stays)
        _set(db, card, 'gone', 0, at)
        if action == 'restored':
            return True
    if action != 'edited':
        return True
    ch = (p.get('changes') or {}).get('field_value') or {}
    if not (ch.get('field_node_id') == b.status_field or ch.get('field_name') == 'Status'):
        return False
    to = ch.get('to')
    place = board.column({'optionId': to.get('id'), 'name': to.get('name')}) if isinstance(to, dict) else None
    return _move(db, card, place, at, row)


def _fold_content(db, row):
    """pull_request / issues: the open state and the repo and number of every card of that content."""
    p = _body(row)
    obj = p.get('pull_request') or p.get('issue') or {}
    node = obj.get('node_id')
    if not node:
        return False
    repo = (p.get('repository') or {}).get('full_name') or row.get('repo')
    db.execute('INSERT OR IGNORE INTO content(node) VALUES(?)', (node,))
    db.execute('UPDATE content SET repo=coalesce(repo, ?), number=coalesce(number, ?) WHERE node=?',
               (repo, obj.get('number'), node))
    db.execute('UPDATE cards SET repo=coalesce(repo, ?), number=coalesce(number, ?) WHERE content=?',
               (repo, obj.get('number'), node))
    action = p.get('action') or ''
    if action not in ('closed', 'reopened'):
        return False
    at = _ts(obj.get('closed_at') if action == 'closed' else obj.get('updated_at')) or row['received']
    # Codex on PR #349: kept by content node id, so a card that arrives later adopts it (_adopt)
    k = db.execute('SELECT state_at FROM content WHERE node=?', (node,)).fetchone()
    if _newer(at, k['state_at']):
        db.execute('UPDATE content SET open=?, state_at=? WHERE node=?', (int(action == 'reopened'), at, node))
    hit = False
    for card in db.execute('SELECT * FROM cards WHERE content=?', (node,)).fetchall():
        hit = _set(db, dict(card), 'open', action == 'reopened', at) or hit
    return hit


def _fold_swarm_move(db, row, numbers=()):
    """A move the swarm made (board.move_card, hr-gate). A card the store does not have yet is
    made when the row names a board the store knows (Codex on PR #349: an event is never
    dropped only because its card came later). An hr-gate row names no board: the webhook of
    the same move brings that card."""
    d = _body(row)
    item = d.get('item')
    if not item:
        return False
    card = db.execute('SELECT * FROM cards WHERE item=?', (item,)).fetchone()
    try:
        bnum = int(d['board']) if d.get('board') else None
    except (TypeError, ValueError):
        return False
    if card is None:
        if bnum not in numbers:
            return False
        card, _ = _ensure(db, item, bnum, row['id'], at=row['received'])
    if bnum and bnum != card['board']:
        return False
    card = dict(card)
    if row.get('repo') and row.get('pr') and card['repo'] is None:
        db.execute('UPDATE cards SET repo=?, number=? WHERE item=?', (row['repo'], row['pr'], item))
    return _move(db, card, d.get('col') or row.get('action'), row['received'], row)


def fold(db, row, by_id):
    if row['stage'] == 'event':
        return _fold_swarm_move(db, row, {b.number for b in by_id.values()})
    if row['event'] == 'projects_v2_item':
        return _fold_item(db, row, by_id)
    return _fold_content(db, row)


def update(store, events):
    """Fold every new events row into the store, then move the cursor. Returns the number of
    rows read. The cursor and the cards change in one transaction: a crash folds nothing twice."""
    by_id = {b.id: b for b in store.boards if b.id}
    n = 0
    with store.tx() as db:
        cur = int(store.meta('cursor', 0))
        hi = events.max_id()
        while cur < hi:
            rows = events.rows(_WHERE, (cur, hi), limit=BATCH)
            if not rows:
                break
            for row in rows:
                fold(db, row, by_id)
            n += len(rows)
            cur = rows[-1]['id']
        store.set_meta('cursor', hi)
    return n


# -- the GitHub side ---------------------------------------------------------------------------

def _query(b, everything=False):
    filt = '' if everything else ', query:"is:open"'
    return ('query($c:String){organization(login:"%s"){projectV2(number:%d){items(first:100, after:$c'
            '%s){pageInfo{hasNextPage endCursor} nodes{id isArchived '
            'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}} '
            'content{__typename ...on PullRequest{id number state repository{nameWithOwner}} '
            '...on Issue{id number state repository{nameWithOwner}}}}}}}}' % (b.owner, b.number, filt))


def read_github(gql, b, everything=False):
    """{item id: {item, place, content, kind, repo, number, open, archived}}: the open PRs and
    issues on board b; with everything, every item of the board (the seed)."""
    out, cur = {}, None
    while True:
        page = gql(_query(b, everything), c=cur)['organization']['projectV2']['items']
        for node in page['nodes']:
            c = node.get('content') or {}
            kind = c.get('__typename')
            is_open = kind not in KINDS or c.get('state') == 'OPEN'
            if not everything and (node.get('isArchived') or kind not in KINDS or not is_open):
                continue
            out[node['id']] = {'item': node['id'], 'place': board.column(node.get('fieldValueByName')),
                               'content': c.get('id'), 'kind': kind, 'open': is_open,
                               'archived': bool(node.get('isArchived')),
                               'repo': (c.get('repository') or {}).get('nameWithOwner'), 'number': c.get('number')}
        if not page['pageInfo']['hasNextPage']:
            return out
        cur = page['pageInfo']['endCursor']


def seed(store, events, gql, b, now=time.time):
    """Start board b from a read of every item GitHub has on it, stamped with the read's start
    t0: each field (place, open state, on the board) is written only when the store holds it
    with an older stamp. Codex on PR #349: another update or check can fold events while the
    read runs and move the shared cursor; a field it changed at or after t0 is newer than the
    read and is kept. A card GitHub does not have at all is marked gone at t0 (a tombstone:
    an older event cannot bring it back). Returns the number of open cards."""
    update(store, events)
    t0 = now()
    gh = read_github(gql, b, everything=True)  # outside the transaction: no lock across the network
    with store.tx() as db:
        for g in gh.values():
            card, _ = _ensure(db, g['item'], b.number, None, g['content'], g['kind'])
            db.execute('UPDATE cards SET repo=coalesce(?, repo), number=coalesce(?, number) WHERE item=?',
                       (g['repo'], g['number'], g['item']))
            if _older(card['place_at'], t0):
                db.execute('UPDATE cards SET place=?, place_at=? WHERE item=?', (g['place'], t0, g['item']))
            if _older(card['state_at'], t0):
                db.execute('UPDATE cards SET open=?, state_at=? WHERE item=?', (int(g['open']), t0, g['item']))
            if _older(card['gone_at'], t0):
                db.execute('UPDATE cards SET gone=?, gone_at=? WHERE item=?', (int(g['archived']), t0, g['item']))
        for card in db.execute('SELECT * FROM cards WHERE board=?', (b.number,)).fetchall():
            if card['item'] not in gh and _older(card['gone_at'], t0):
                db.execute('UPDATE cards SET gone=1, gone_at=? WHERE item=?', (t0, card['item']))
        store.set_meta(f'seeded:{b.number}', t0)
    update(store, events)
    return sum(1 for g in gh.values() if g['open'] and not g['archived'] and g['kind'] in KINDS)


def _label(c):
    return f"{c['repo']}#{c['number']}" if c.get('repo') and c.get('number') else f"item {c['item']}"


def compare(store, b, gh, cutoff):
    """(diffs, during): one line per difference between the store's open cards of board b and
    the GitHub read gh, and the cards that changed at or after cutoff (not counted)."""
    rows = {c['item']: c for c in store.cards(b.number)}
    diffs, during = [], []

    def key(item):
        c = gh.get(item) or rows.get(item)
        return (c.get('repo') or '', c.get('number') or 0, item)
    for item in sorted(set(gh) | set(rows), key=key):
        g, s = gh.get(item), rows.get(item)
        on = s is not None and not s['gone'] and s['open'] and s['kind'] in KINDS + (None,)
        if g is None and not on:
            continue
        if on and g is not None and s['place'] == g['place']:
            continue
        stamps = [x for x in ((s or {}).get('place_at'), (s or {}).get('state_at'), (s or {}).get('gone_at')) if x]
        name = _label(g or s)
        if stamps and max(stamps) >= cutoff:
            during.append(name)
            continue
        if g is None:
            diffs.append(f"{name} is in {s['place']} in the store, but it is not an open card on GitHub")
        elif s is None:
            diffs.append(f"{name} is in {g['place']} on GitHub; the store does not have the card")
        elif s['gone']:
            diffs.append(f"{name} is in {g['place']} on GitHub; the store has it off the board")
        elif not s['open']:
            diffs.append(f"{name} is in {g['place']} on GitHub; the store has it closed")
        else:
            diffs.append(f"{name} is in {g['place']} on GitHub, in {s['place']} in the store")
    return diffs, during


def check(store, events, gql, b, now=time.time, log=True):
    """Compare board b in the store with a GitHub read. A result is recorded only after the
    read worked: a failed read raises and records nothing."""
    if store.seeded(b.number) is None:
        raise NotSeeded(f"board {b.number} is not seeded: run swarm-board-store seed --board {b.number}")
    update(store, events)
    t0 = now()
    gh = read_github(gql, b)
    update(store, events)  # the events that came in while the read ran
    diffs, during = compare(store, b, gh, t0 - SKEW)
    t1 = now()
    with store.tx() as db:
        for g in gh.values():  # the repo and number GitHub has (never a place)
            db.execute('UPDATE cards SET repo=coalesce(repo, ?), number=coalesce(number, ?), '
                       'content=coalesce(content, ?) WHERE item=?', (g['repo'], g['number'], g['content'], g['item']))
        cursor = int(store.meta('cursor', 0))
        db.execute('INSERT INTO checks(board, at, at_et, cursor, cards, match, first, diffs, during) '
                   'VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)',
                   (b.number, t1, _et(t1), cursor, len(gh), int(not diffs), diffs[0] if diffs else None,
                    json.dumps(diffs), json.dumps(during)))
    res = {'board': b.number, 'at': t1, 'cards': len(gh), 'match': not diffs, 'first': diffs[0] if diffs else None,
           'diffs': diffs, 'during': during, 'cursor': cursor}
    if log:  # into the same events DB the store reads; logging never breaks the check
        try:
            events.add_event('board-store', 'store-check', action='match' if not diffs else 'differ',
                             notes=diffs[:50], detail={k: res[k] for k in ('board', 'cards', 'cursor', 'during')}
                             | {'differences': len(diffs)})
        except Exception:
            pass
    return res


# -- keep the store (tangentswarm #902) ------------------------------------------------------

def _start(store, events):
    """The place of the events cursor before the first fold. A new store starts at the newest
    row: the seed reads every item, so the old rows say nothing new. A cursor past the newest
    row is of another events DB: the events between are lost (a gap), so every board is seeded
    again."""
    with store.tx():
        hi, cur = events.max_id(), store.meta('cursor')
        if cur is not None and int(cur) <= hi:
            return
        store.set_meta('cursor', hi)
        store.db.execute("DELETE FROM meta WHERE key LIKE 'seeded:%'")


def keep(store, events, gql, now=time.time, out=print, failed=None):
    """One pass: fold the new events, then the GitHub reads that are due: the seed of a board
    that has none, and the check of a board whose last read is RECONCILE_EVERY s old. A board
    that differs is seeded again: its check row, with every difference, is written first.
    failed ({board number: time}) holds the failed reads: each is tried again after RETRY_EVERY
    s. One failed board does not stop the others; a rate limit ends the pass. Returns
    [(board number, 'seeded' | 'match' | 'reseeded' | 'failed')]."""
    from . import gqlmeter
    failed = {} if failed is None else failed
    _start(store, events)
    update(store, events)
    done = []
    for b in store.boards:
        n, t = b.number, now()
        if t - failed.get(n, float('-inf')) < RETRY_EVERY:
            continue
        seeded, last = store.seeded(n), store.last_check(n)
        try:
            if seeded is None or (last and not last['match'] and last['at'] > seeded):
                # no seed, or the last check differed and its new seed did not go through
                out(f"board store: board {n} seeded with {seed(store, events, gql, b, now)} open cards")
                done.append((n, 'seeded'))
            elif t - max(seeded, (last or {}).get('at') or 0) >= RECONCILE_EVERY:
                res = check(store, events, gql, b, now)
                out(f"board store: {say(res)}")
                if not res['match']:
                    seed(store, events, gql, b, now)
                done.append((n, 'match' if res['match'] else 'reseeded'))
            failed.pop(n, None)
        except Exception as e:
            failed[n] = t
            done.append((n, 'failed'))
            out(f"board store: board {n} not read: {type(e).__name__}: {str(e)[:160]}")
            if gqlmeter.limited(e):
                break
    return done


def current(path=None, events=None, boards=None):
    """The store for a reader, with the newest events folded in and no GitHub read. A board
    whose store.seeded(number) is None is not in it yet. Raises NotSeeded when there is no store."""
    path = str(path or default_path())
    if path != ':memory:' and not os.path.exists(path):
        raise NotSeeded(f"no board store at {path}: swarm-promoted makes it")
    store = Store(path, boards)
    if store.meta('cursor') is None:  # made, but its first pass did not start
        raise NotSeeded(f"the board store at {path} has no start yet")
    update(store, events or eventdb.store())
    return store


def say(res):
    """The one line a person reads each day."""
    if res['match']:
        return f"board {res['board']}: the store matches the GitHub board ({res['cards']} open cards)"
    n = len(res['diffs'])
    return f"board {res['board']}: {n} difference{'s' if n != 1 else ''}; first: {res['first']}"


# -- CLI -----------------------------------------------------------------------------------

def _boards(arg):
    if not arg:
        return board.projects()
    # tangentswarm #594: the store holds a project's cards of every repo, so a project with two
    # parts (Project 4) is one board here
    want = {int(x) for x in arg.split(',') if x.strip()}
    out = [b for b in board.projects() if b.number in want]
    if len(out) != len(want):
        raise SystemExit(f"unknown board in {arg!r}; known: {', '.join(str(b.number) for b in board.projects())}")
    return out


def _gql():
    from .advance import hr_gate
    return hr_gate()['gql']


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-board-store', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--db', help='the store file (default $SWARM_BOARD_STORE or ' + default_path() + ')')
    ap.add_argument('--events', help='the events DB (default: the swarm events DB)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('update', help='fold the new events into the store (no GitHub read)')
    for name, what in (('seed', 'start a board from a GitHub read'),
                       ('check', 'compare the store with the GitHub board (the daily check)'),
                       ('show', 'print the board as the store has it'),
                       ('status', 'print the last check of each board')):
        p = sub.add_parser(name, help=what)
        p.add_argument('--board', help='board numbers, comma-separated (default: every board)')
        p.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    store = Store(a.db)
    events = eventdb.EventStore(a.events) if a.events else eventdb.store()
    if a.cmd == 'update':
        print(f"{update(store, events)} events rows read; cursor {store.meta('cursor', 0)}")
        return 0
    boards = _boards(a.board)
    if a.cmd == 'show':
        update(store, events)
        views = [store.view(b.number) for b in boards]
        if a.json:
            print(json.dumps(views, indent=1))
            return 0
        for v in views:
            print(f"board {v['board']} (cursor {v['cursor']})")
            for p in v['places']:
                if p['cards']:
                    print(f"  {p['name']}: " + ', '.join(_label(c) for c in p['cards']))
        return 0
    if a.cmd == 'status':
        rows = [store.last_check(b.number) or {'board': b.number} for b in boards]
        if a.json:
            print(json.dumps(rows, indent=1))
            return 0
        for r in rows:
            if 'at' not in r:
                print(f"board {r['board']}: never checked")
            else:
                print(f"{r['at_et']} " + say({'board': r['board'], 'match': bool(r['match']), 'cards': r['cards'],
                                              'first': r['first'], 'diffs': json.loads(r['diffs'])}))
        return 0
    gql = _gql()
    rc = 0
    out = []
    for b in boards:
        if a.cmd == 'seed':
            n = seed(store, events, gql, b)
            out.append({'board': b.number, 'seeded': n})
            if not a.json:
                print(f"board {b.number}: seeded with {n} open cards")
            continue
        try:
            res = check(store, events, gql, b)
        except NotSeeded as e:
            print(e, file=sys.stderr)
            rc = 2
            continue
        out.append(res)
        rc = rc or (0 if res['match'] else 1)
        if not a.json:
            print(say(res))
            for line in res['diffs'][1:20]:
                print(f"  {line}")
    if a.json:
        print(json.dumps(out, indent=1))
    return rc


if __name__ == '__main__':
    sys.exit(main())
