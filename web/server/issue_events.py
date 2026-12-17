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

A REF is owner/repo#n. A row matches a ref only by its repo AND its number: a row with no repo
(some swarm actions) is never given to a ref, because the same number is in many repos.

A real touch (touches) is an event on the work: a comment, a push, a review, a card move, a
swarm action that did something. These do not reset the clock: skipped events (log-only, a
'skip' decision, a cascade pass that did nothing), redeliveries, rejected deliveries (a bad
signature, an error) and bot progress (check runs, workflow runs, statuses: events_view.NOISE).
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

# The columns that events_view.events() reads: no body, so a scan of DAYS days stays small.
COLS = ('id, delivery, stage, event, action, repo, pr, sender, sig_ok, reason, decisions, notes, '
        'error, received, received_at, source, actor')


def ref_of(repo, pr):
    """owner/repo#n in lower case, or '' when the repo or the number is not known."""
    return f"{repo}#{pr}".lower() if repo and pr else ''


def parse_refs(args):
    """The valid refs of args, lower case, each once, at most MAX_REFS. None when one is bad."""
    out = []
    for a in args:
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


def touches(e):
    """True when the event is a real touch of its issue or PR (see the module doc)."""
    if e.get('status') in ('skipped', 'failed') or e.get('sig_bad') or e.get('error'):
        return False
    rows = e.get('rows') or []
    if any(r.get('stage') in events_view.WEBHOOK_STAGES for r in rows) and base_event(e) in events_view.NOISE:
        return False
    return True


def event_ref(e):
    """The ref of an event: its repo and number, from its first row that has both."""
    for r in e.get('rows') or []:
        k = ref_of(r.get('repo'), r.get('pr'))
        if k:
            return k
    return ref_of(e.get('repo'), e.get('pr'))


def touched_map(rows):
    """{ref: epoch s of its newest real touch} from DB rows."""
    out = {}
    for e in events_view.events(rows, False):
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


def read_touched(db, now, days=DAYS):
    since = now - days * 86400
    q = f"SELECT {COLS} FROM events WHERE received >= ? AND pr IS NOT NULL AND repo IS NOT NULL ORDER BY id"
    return since, [dict(r) for r in db.execute(q, (since,))]


def read_history(db, refs):
    """The rows of refs: by number through the (pr, id) index, then kept only when the repo is
    the ref's repo too."""
    nums = sorted({int(r.rsplit('#', 1)[1]) for r in refs})
    if not nums:
        return []
    q = f"SELECT * FROM events WHERE pr IN ({', '.join('?' * len(nums))}) AND repo IS NOT NULL ORDER BY id"
    want = set(refs)
    rows = []
    for r in db.execute(q, nums):
        d = dict(r)
        if ref_of(d.get('repo'), d.get('pr')) in want:
            rows.append(events_feed.described({k: v for k, v in d.items() if k != 'headers'}))
    return rows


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
                emit(dict(ok=True, refs=refs, events=history(read_history(db, refs), refs)), out)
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
