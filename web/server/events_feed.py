#!/usr/bin/env python3
"""The live feed of the events panel (tangentswarm #508): one JSON object per stdout line.

The Node server runs this while a page shows the panel, and stops it when no page reads it.
It is read-only and it takes one fixed argument:

  events_feed.py events   the swarm events of today (ET) from the events DB, through
                          tangentswarm.events_view: the same merged rows and plain words as
                          `swarm-events`. A new line only when the list changed.
  events_feed.py agents   the Agents screen of `swarm-events` (livestate.collect), every
                          AGENTS_EVERY s.

Each line is {"ok": true, "generated_at": <epoch s>, ...} or {"ok": false, "error": ...}.
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import agents_view, eventdb, events_view, livestate

LIMIT = 200          # at most this many shown events, and this many skipped ones, per line
POLL_S = 1.0         # how often the DB is read for new rows
AGENTS_EVERY = 3.0   # seconds between two Agents samples
DROP = ('body', 'headers')  # large columns that events() never reads


def where(e):
    """The PR column of swarm-events: #N, with the repo name when it is not the platform."""
    w = f"#{e['pr']}" if e.get('pr') else ''
    if w and e.get('repo') and e['repo'] != events_view.PLATFORM:
        w = e['repo'].split('/')[-1] + w
    return w


def event_json(e):
    k = e['key']
    return dict(key=f"{k[0]}:{k[1]}", t=e.get('t') or 0, at=e.get('at') or '', time=(e.get('at') or '')[11:19],
                status=e.get('status') or '', event=e.get('event') or '', where=where(e),
                actor=e.get('actor') or '', outcome=e.get('outcome') or '', sig_bad=bool(e.get('sig_bad')),
                error=e.get('error') or '')


def events_body(rows, since, db_path, limit=LIMIT):
    """The events line from the rows of the day: the newest `limit` shown events and the newest
    `limit` skipped ones, in order (the page's toggle shows or hides the skipped ones)."""
    evs = events_view.events(rows, True)
    shown = [i for i, e in enumerate(evs) if e['status'] != 'skipped']
    skipped = [i for i, e in enumerate(evs) if e['status'] == 'skipped']
    keep = sorted(shown[-limit:] + skipped[-limit:])
    return dict(ok=True, since=since, db=db_path, n_events=len(shown), n_skipped=len(skipped),
                limit=limit, events=[event_json(evs[i]) for i in keep])


def emit(obj, out=sys.stdout):
    out.write(json.dumps({'ok': obj.get('ok', True), 'generated_at': round(time.time(), 3),
                          **{k: v for k, v in obj.items() if k != 'ok'}},
                         separators=(',', ':'), default=str) + '\n')  # compact: see ws.mts stableKey
    out.flush()


def run_events(path, out=sys.stdout, sleep=time.sleep, polls=None, now=None):
    """Follow the events DB: today's rows (a new day starts over), one line per change."""
    db, rows, last, day, sent, n = None, [], 0, None, None, 0
    while polls is None or n < polls:
        n += 1
        since = events_view.since_iso('today', now() if now else datetime.now(eventdb.ET))
        if since != day:
            rows, last, day = [], 0, since
        try:
            if db is None and os.path.exists(path):
                db = events_view.connect(path)
            if db is not None:
                got = events_view.rows_after(db, last, since)
                if got:
                    last = got[-1]['id']
                    rows += [{k: v for k, v in r.items() if k not in DROP} for r in got]
            body = events_body(rows, since, path) if db is not None else dict(
                ok=True, since=since, db=path, n_events=0, n_skipped=0, limit=LIMIT, events=[],
                note=f'no event DB at {path} yet')
        except sqlite3.Error as e:  # e.g. a busy WAL checkpoint: say so, try again
            body = dict(ok=False, error=f'events DB: {e}')
        key = json.dumps(body, sort_keys=True, default=str)
        if key != sent:
            emit(body, out)
            sent = key
        sleep(POLL_S)


def agents_body(st):
    """The Agents screen as JSON: agents_view's header lines and, per pane, its row fields."""
    rows = []
    for r in st['agents']:
        state = r['state']
        if state == 'idle' and r.get('idle_s') is not None:
            state = f"idle {agents_view.ago(r['idle_s'])}"
        procs = agents_view.procs_text(r)
        if r['state'] == 'blocked':
            state = 'BLOCKED'
            procs = '; '.join(x for x in (f"on {r.get('blocked') or 'a blocking screen'}", procs) if x)
        rows.append(dict(pane=r['pane'], index=r['index'], window=r['window'], claude=r['claude'],
                         state=r['state'], state_text=state, screen=agents_view.ago(r.get('screen_s')),
                         mem=agents_view.mb(r['mem']), cpu=r.get('cpu'), pr=r.get('pr'),
                         card=agents_view.CARD_NAMES.get(r.get('card'), r.get('card') or ''),
                         procs=procs, tests=bool(r['tests'])))
    n = sum(1 for r in st['agents'] if r['claude'])
    act = sum(1 for r in st['agents'] if r['state'] == 'active')
    tests = sum(1 for r in st['agents'] if r['tests'])
    return dict(ok=True, header=agents_view.header(st), capacity_free=st['capacity']['free'], agents=rows,
                summary=f"{len(st['agents'])} panes; {n} with a Claude ({act} active); {tests} running tests")


def run_agents(out=sys.stdout, sleep=time.sleep, polls=None, sample=None):
    if sample is None:
        watch = livestate.PaneWatch()
        sample = lambda: livestate.collect(watch)  # noqa: E731
    n = 0
    while polls is None or n < polls:
        n += 1
        try:
            emit(agents_body(sample()), out)
        except Exception as e:  # one bad sample must not end the feed
            emit(dict(ok=False, error=f'agents: {type(e).__name__}: {e}'), out)
        sleep(AGENTS_EVERY)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ['events']:
            return run_events(os.environ.get('SWARM_EVENTS_DB') or webconfig.path('events_db', eventdb.PATH))
        if argv == ['agents']:
            return run_agents()
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    print('usage: events_feed.py events|agents', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
