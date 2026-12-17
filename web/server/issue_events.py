#!/usr/bin/env python3
"""The last touch and the event history of issues and PRs, for the Table view (tangentswarm #664).

The Node server runs this once per request (it caches the answer). It is read-only: the events
DB is opened with mode=ro. It prints one JSON object:

  issue_events.py touched
      {"ok", "generated_at", "since", "touched": {"owner/repo#n": <epoch s>, ...}}
      the time of the newest real touch of each issue or PR in the last DAYS days
  issue_events.py history REF [REF ...]
      {"ok", "generated_at", "refs", "events": [...]}
      the events of these issues and PRs, oldest first (at most LIMIT, the newest)

A REF is owner/repo#n, or item:<node id> for a board item (its Status moves, last DAYS days).
The touched map has both kinds of keys. A row matches a ref only by its repo AND its number: a row with no repo
(some swarm actions) is never given to a ref, because the same number is in many repos.

A real touch (touches) is an event on the work: a comment, a push, a review, a card move, a
swarm action that did something. These do not reset the clock: skipped events (log-only, a
'skip' decision, a cascade pass that did nothing), redeliveries, rejected deliveries (a bad
signature, an error) and bot progress (check runs, workflow runs, statuses: events_view.NOISE).
Skipped events of one kind do count: a column move on the board, also when the swarm takes no
action on it. A move by hand comes in two ways: an issues/status_changed webhook with a status
change (it has the repo and the number), and a projects_v2_item/edited webhook that changes the
Status field. The second has no repo and no number, only the node id of the board item, so it
is keyed by item:<node id> (unique on GitHub). The Table view knows the item id of each card.

A delivery has more than one row: the received row has the repo and the number, but a handled
row may have neither (webhook.drain records an exception with no payload). So the rows of a
ref are read with every other row of the same deliveries (with_deliveries) before they are
merged: else a failed delivery looks queued and counts as a touch.
"""
import json
import os
import re
import sqlite3
import sys
import time

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import eventdb, events_view

import events_feed

DAYS = 14            # the touched map looks back this far; an older touch shows as no touch
LIMIT = 300          # at most this many events in a history
MAX_REFS = 40        # at most this many refs in one history request
REF_RX = re.compile(r'^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d{1,9})$')
ITEM_RX = re.compile(r'^item:[A-Za-z0-9_-]{1,100}$')   # a node id is case sensitive: kept as is

# The columns that events_view.events() reads: no body, so a scan of DAYS days stays small.
COLS = ('id, delivery, stage, event, action, repo, pr, sender, sig_ok, reason, decisions, notes, '
        'error, received, received_at, source, actor, '
        "CASE WHEN event = 'issues' AND action = 'status_changed' AND stage = 'received' AND sig_ok = 1 "
        "THEN json_extract(CAST(body AS TEXT), '$.changes.status') IS NOT NULL END AS status_move, "
        "CASE WHEN event = 'projects_v2_item' AND stage = 'received' AND sig_ok = 1 "
        "AND json_extract(CAST(body AS TEXT), '$.changes.field_value.field_name') = 'Status' "
        "THEN json_extract(CAST(body AS TEXT), '$.projects_v2_item.node_id') END AS item_move")
CHUNK = 500          # at most this many delivery ids in one IN (...) query


def ref_of(repo, pr):
    """owner/repo#n in lower case, or '' when the repo or the number is not known."""
    return f"{repo}#{pr}".lower() if repo and pr else ''


def parse_refs(args):
    """The valid refs of args, lower case, each once, at most MAX_REFS. None when one is bad."""
    out = []
    for a in args:
        if ITEM_RX.match(a or ''):
            if a not in out:
                out.append(a)
            continue
        m = REF_RX.match(a or '')
        if not m:
            return None
        r = f"{m.group(1)}#{int(m.group(2))}".lower()
        if r not in out:
            out.append(r)
    return out[:MAX_REFS]


def base_event(e):
    """The GitHub event name of an event, without its action ('check_run/completed' -> 'check_run')."""
    return str(e.get('event') or '').split('/', 1)[0]


def status_move(r):
    """True for an issues/status_changed webhook row that changed the Status: a column move."""
    if 'status_move' in r:
        return bool(r.get('status_move'))
    if r.get('event') != 'issues' or r.get('action') != 'status_changed' or not r.get('sig_ok'):
        return False
    try:
        p = json.loads(r.get('body') or 'null')
    except (TypeError, ValueError):
        return False
    ch = p.get('changes') if isinstance(p, dict) else None
    return isinstance(ch, dict) and ch.get('status') is not None


def item_move(r):
    """The node id of the board item of a projects_v2_item row that changed the Status field
    (a column move), else ''."""
    if 'item_move' in r:
        return str(r.get('item_move') or '')
    if r.get('event') != 'projects_v2_item' or r.get('stage') != 'received' or not r.get('sig_ok'):
        return ''
    try:
        p = json.loads(r.get('body') or 'null')
    except (TypeError, ValueError):
        return ''
    if not isinstance(p, dict):
        return ''
    fv = (p.get('changes') or {}).get('field_value') if isinstance(p.get('changes'), dict) else None
    item = p.get('projects_v2_item') if isinstance(p.get('projects_v2_item'), dict) else {}
    node = item.get('node_id')
    return node if isinstance(fv, dict) and fv.get('field_name') == 'Status' and isinstance(node, str) else ''


def touches(e):
    """True when the event is a real touch of its issue or PR (see the module doc)."""
    rows = e.get('rows') or []
    if e.get('status') == 'skipped' and not e.get('error') and e.get('outcome') != 'redelivery' and any(
            r.get('stage') == 'received' and r.get('reason') is None and (status_move(r) or item_move(r))
            for r in rows):
        return True
    if e.get('status') in ('skipped', 'failed') or e.get('sig_bad') or e.get('error'):
        return False
    if any(r.get('stage') in events_view.WEBHOOK_STAGES for r in rows) and base_event(e) in events_view.NOISE:
        return False
    return True


def event_ref(e):
    """The ref of an event: its repo and number, from its first row that has both; else
    item:<node id> for a Status move of a board item; else ''."""
    for r in e.get('rows') or []:
        k = ref_of(r.get('repo'), r.get('pr'))
        if k:
            return k
    k = ref_of(e.get('repo'), e.get('pr'))
    if k:
        return k
    node = next((item_move(r) for r in e.get('rows') or [] if item_move(r)), '')
    return f"item:{node}" if node else ''


def touched_map(rows):
    """{ref: epoch s of its newest real touch} from DB rows."""
    out = {}
    for e in events_view.events(rows, True):   # touches() drops the skipped ones but a status move
        if not touches(e):
            continue
        k, t = event_ref(e), e.get('t') or 0
        if k and t > out.get(k, 0):
            out[k] = t
    return out


def history(rows, refs, limit=LIMIT):
    """The events of refs from DB rows, oldest first, each as events_feed.event_json plus its
    ref and whether it is a real touch. Skipped events are in the list too (touch false), so
    the page can say why a ticket did not move."""
    want = set(refs)
    out = []
    for e in events_view.events(rows, True):
        k = event_ref(e)
        if k not in want:
            continue
        j = events_feed.event_json(e)
        j.update(ref=k, touch=touches(e))
        out.append(j)
    return out[-limit:]


def with_deliveries(db, rows, cols='*'):
    """rows plus every other row of the same deliveries, in id order (see the module doc)."""
    have = {r['id'] for r in rows}
    ids = sorted({r['delivery'] for r in rows if r.get('delivery')})
    out = list(rows)
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        q = f"SELECT {cols} FROM events WHERE delivery IN ({', '.join('?' * len(part))})"
        for r in db.execute(q, part):
            d = dict(r)
            if d['id'] not in have:
                have.add(d['id'])
                out.append(d)
    out.sort(key=lambda r: r['id'])
    return out


def read_touched(db, now, days=DAYS):
    since = now - days * 86400
    q = (f"SELECT {COLS} FROM events WHERE received >= ? AND ((pr IS NOT NULL AND repo IS NOT NULL) OR "
         "(event = 'projects_v2_item' AND stage = 'received')) ORDER BY id")
    return since, with_deliveries(db, [dict(r) for r in db.execute(q, (since,))], COLS)


def read_history(db, refs, now=None, days=DAYS):
    """The rows of refs: by number through the (pr, id) index, then kept only when the repo is
    the ref's repo too. The rows of item:<node id> refs: the Status moves of those board items
    in the last days (no index has the node id: a scan of the projects_v2_item rows)."""
    nums = sorted({int(r.rsplit('#', 1)[1]) for r in refs if not r.startswith('item:')})
    items = sorted({r[5:] for r in refs if r.startswith('item:')})
    want = set(refs)
    rows = []
    if nums:
        q = f"SELECT * FROM events WHERE pr IN ({', '.join('?' * len(nums))}) AND repo IS NOT NULL ORDER BY id"
        rows += [d for d in (dict(r) for r in db.execute(q, nums)) if ref_of(d.get('repo'), d.get('pr')) in want]
    if items:
        since = (time.time() if now is None else now) - days * 86400
        q = ("SELECT * FROM events WHERE event = 'projects_v2_item' AND stage = 'received' AND received >= ? "
             f"AND json_extract(CAST(body AS TEXT), '$.projects_v2_item.node_id') IN ({', '.join('?' * len(items))})")
        rows += [dict(r) for r in db.execute(q, [since, *items])]
    rows = with_deliveries(db, rows)
    return [events_feed.described({k: v for k, v in r.items() if k != 'headers'}) for r in rows]


def emit(obj, out=sys.stdout):
    out.write(json.dumps({'ok': obj.get('ok', True), 'generated_at': round(time.time(), 3),
                          **{k: v for k, v in obj.items() if k != 'ok'}}, separators=(',', ':'), default=str) + '\n')
    out.flush()


def run(argv, path, out=sys.stdout, now=None):
    now = time.time() if now is None else now
    if not argv or argv[0] not in ('touched', 'history') or (argv[0] == 'touched' and len(argv) != 1):
        emit(dict(ok=False, error='usage: issue_events.py touched | history REF [REF ...]'), out)
        return 2
    refs = None
    if argv[0] == 'history':
        refs = parse_refs(argv[1:])
        if not refs:
            emit(dict(ok=False, error='history needs one or more refs as owner/repo#n'), out)
            return 2
    if not os.path.exists(path):
        emit(dict(ok=True, note=f'no event DB at {path} yet', **(
            dict(refs=refs, events=[]) if refs else dict(since=now - DAYS * 86400, touched={}))), out)
        return 0
    try:
        db = events_view.connect(path)
        try:
            if refs:
                emit(dict(ok=True, refs=refs, events=history(read_history(db, refs, now), refs)), out)
            else:
                since, rows = read_touched(db, now)
                emit(dict(ok=True, since=since, touched=touched_map(rows)), out)
        finally:
            db.close()
    except sqlite3.Error as e:
        emit(dict(ok=False, error=f'events DB: {e}'), out)
        return 1
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    return run(argv, os.environ.get('SWARM_EVENTS_DB') or webconfig.path('events_db', eventdb.PATH))


if __name__ == '__main__':
    sys.exit(main())
