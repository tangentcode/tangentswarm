#!/usr/bin/env python3
"""The board change feed of the status page (tangentswarm #642): one JSON object per stdout line.

The Node server (board-events.mts) runs this while a page shows the Boards or Table view. It
follows the swarm events DB, the same DB as the events list, and prints the rows that change a
board card, so the server can patch its board cache and push the change at once:

  board_events.py [--after ID]

Each line is {"ok": true, "last": <the newest row id read>, "reset": bool, "events": [...]}.
The first line comes at once, also with no events: the server then knows that it caught up.
Later lines come only when there are new board events, or when `last` moved on and a minute
went by (so the server can save its place). "reset" is true when the server's place is lost:
no --after, a place that the DB does not have, or more than MAX_GAP rows to read. The server
then reads its boards again, and this feed starts at the newest row.

An event is one of:
  {"id", "kind": "move", "item", "col", "board", "repo", "pr", "at"}
      a card move of the swarm (stage 'event', event 'move', no error, not skipped)
  {"id", "kind": "item", "action", "item", "owner", "project", "field", "to", "updated", "at"}
      a projects_v2_item webhook ("to": the new Status, when the Status field changed;
      "updated": the item's updated_at on GitHub, the time of the change, for its order)
  {"id", "kind": "content", "event", "action", "repo", "number", "at"}
      an issues or pull_request webhook (the server refetches the cards of that issue or PR)

It is read-only: the DB is opened with mode=ro.
"""
import json
import os
import sqlite3
import sys
import time

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import eventdb, events_view

POLL_S = 1.0         # how often the DB is read for new rows
MAX_GAP = 20000      # more rows than this behind: start over (the server reads its boards again)
BATCH = 2000         # at most this many rows per read
KEEPALIVE_S = 60     # a line with no events at most this often, when `last` moved on
CONTENT_EVENTS = ('issues', 'pull_request')
CONTENT_ACTIONS = {'opened', 'closed', 'reopened', 'edited', 'labeled', 'unlabeled', 'ready_for_review',
                   'converted_to_draft', 'transferred', 'deleted'}
ITEM_ACTIONS = {'created', 'edited', 'deleted', 'archived', 'restored', 'converted'}

QUERY = ("SELECT id, stage, event, action, repo, pr, body, error, decisions, received, sig_ok, reason "
         "FROM events WHERE id > ? AND id <= ? AND ((stage = 'event' AND event = 'move') OR "
         "(stage = 'received' AND sig_ok = 1 AND reason IS NULL AND event IN "
         "('projects_v2_item', 'issues', 'pull_request'))) ORDER BY id LIMIT ?")


def _json(raw):
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw = bytes(raw).decode('utf-8', 'replace')
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _skipped(decisions):
    d = _json(decisions) or []
    return any(isinstance(x, str) and x.startswith('skipped') for x in d)


def event_of(r):
    """The board event of one DB row, or None when the row changes no card."""
    at = r['received'] or 0
    if r['stage'] == 'event':
        if r['error'] or _skipped(r['decisions']):
            return None
        d = _json(r['body']) or {}
        item, col = d.get('item'), d.get('col') or r['action']
        if not isinstance(item, str) or not item or not isinstance(col, str) or not col:
            return None
        board = d.get('board') if isinstance(d.get('board'), int) else None
        return dict(id=r['id'], kind='move', item=item, col=col, board=board, repo=r['repo'] or '',
                    pr=r['pr'], at=at)
    p = _json(r['body'])
    if not isinstance(p, dict):
        return None
    action = p.get('action') or r['action'] or ''
    if r['event'] == 'projects_v2_item':
        it = p.get('projects_v2_item') or {}
        item = it.get('node_id')
        if action not in ITEM_ACTIONS or not isinstance(item, str):
            return None
        fv = (p.get('changes') or {}).get('field_value') or {}
        to = fv.get('to')
        to = to.get('name') if isinstance(to, dict) else None
        owner = ((p.get('organization') or {}).get('login') or '')
        upd = it.get('updated_at')
        return dict(id=r['id'], kind='item', action=action, item=item, owner=owner,
                    project=fv.get('project_number'), field=fv.get('field_name') or '',
                    to=to if isinstance(to, str) else None, updated=upd if isinstance(upd, str) else None, at=at)
    if action not in CONTENT_ACTIONS:
        return None
    thing = p.get('issue') if r['event'] == 'issues' else p.get('pull_request')
    number = (thing or {}).get('number')
    repo = (p.get('repository') or {}).get('full_name') or r['repo'] or ''
    if not isinstance(number, int) or not repo:
        return None
    return dict(id=r['id'], kind='content', event=r['event'], action=action, repo=repo, number=number, at=at)


def emit(obj, out):
    out.write(json.dumps(obj, separators=(',', ':'), default=str) + '\n')
    out.flush()


def max_id(db):
    return db.execute('SELECT COALESCE(MAX(id), 0) FROM events').fetchone()[0]


def start_at(db, after):
    """(the first place, reset): no place, a place past the end, or a gap over MAX_GAP: the end."""
    top = max_id(db)
    if after is None or after < 0 or after > top or top - after > MAX_GAP:
        return top, True
    return after, False


def run(path, after=None, out=sys.stdout, sleep=time.sleep, polls=None, now=time.time):
    """Follow the DB from `after`. The first line comes at once (with reset when the place is lost)."""
    db, last, n, first, reset, said_last, said_at = None, None, 0, True, False, None, 0.0
    while polls is None or n < polls:
        n += 1
        try:
            if db is None and os.path.exists(path):
                db = events_view.connect(path)
                last, reset = start_at(db, after)
            evs = []
            if db is not None:
                # the bound first (Codex on PR #643): a row that comes in during the reads has an id
                # over it and is read on the next poll, never skipped by moving `last` past it
                top = max_id(db)
                while last < top:
                    rows = db.execute(QUERY, (last, top, BATCH)).fetchall()
                    for r in rows:
                        e = event_of(r)
                        if e:
                            evs.append(e)
                    if len(rows) < BATCH:
                        last = top   # every row up to top is read; the others are not board events
                        break
                    last = rows[-1]['id']
            if first or evs or reset or (last != said_last and now() - said_at >= KEEPALIVE_S):
                emit(dict(ok=True, last=last if last is not None else after, reset=reset, events=evs,
                          db=path if db is not None else None), out)
                first, reset, said_last, said_at = False, False, last, now()
        except sqlite3.Error as e:  # e.g. a busy WAL checkpoint: say so, try again
            emit(dict(ok=False, error=f'events DB: {e}'), out)
        sleep(POLL_S)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    after = None
    if argv[:1] == ['--after'] and len(argv) == 2:
        try:
            after = int(argv[1])
        except ValueError:
            argv = ['bad']
        else:
            argv = []
    if argv:
        print('usage: board_events.py [--after ID]', file=sys.stderr)
        return 2
    try:
        return run(os.environ.get('SWARM_EVENTS_DB') or webconfig.path('events_db', eventdb.PATH), after)
    except (KeyboardInterrupt, BrokenPipeError):
        return 0


if __name__ == '__main__':
    sys.exit(main())
