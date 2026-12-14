#!/usr/bin/env python3
"""The live feed of the events panel (tangentswarm #508): one JSON object per stdout line.

The Node server runs this while a page shows the panel, and stops it when no page reads it.
It is read-only and it takes one fixed argument:

  events_feed.py events   the swarm events of today (ET) from the events DB, through
                          tangentswarm.events_view: the same merged rows as `swarm-events`.
                          Every event is in the line (tangentswarm #584): a GitHub delivery as
                          what happened in plain words, with its link and a text excerpt, then
                          what the swarm did about it. A new line only when the list changed.

The page has no Agents screen (tangentswarm #553), so this feed has no `agents` argument.

Each line is {"ok": true, "generated_at": <epoch s>, ...} or {"ok": false, "error": ...}.
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import eventdb, events_view

LIMIT = 200          # at most this many events, and this many noise ones, per line
POLL_S = 1.0         # how often the DB is read for new rows
DROP = ('body', 'headers')  # large columns that events() never reads


def where(e):
    """The PR column of swarm-events: #N, with the repo name when it is not the platform."""
    w = f"#{e['pr']}" if e.get('pr') else ''
    if w and e.get('repo') and e['repo'] != events_view.PLATFORM:
        w = e['repo'].split('/')[-1] + w
    return w


def described(r):
    """The row with what happened in plain words under `desc` (#584), for a webhook row. The
    feed drops the large body after this, so the words are made once, when the row is read."""
    if 'desc' not in r and r.get('stage') in events_view.WEBHOOK_STAGES:
        try:
            desc = events_view.describe(r)
        except Exception:  # an odd payload must never stop the feed: the row keeps its event name
            ev = '/'.join(str(x) for x in (r.get('event'), r.get('action')) if x) or '-'
            desc = dict(what=ev, text='', url='', noise=r.get('event') in events_view.NOISE)
        r = dict(r, desc=desc)
    return r


def said(e):
    """(what, text, url, noise, kind) of an event (#584): a GitHub delivery in plain words with
    its link, or a swarm action as before. Noise is what the page may collapse: bot progress and
    redeliveries that the swarm took no action on, and a swarm pass that did nothing."""
    rows = [described(r) for r in e.get('rows') or []]
    first = next((r for r in rows if r.get('stage') == 'received' and r.get('sig_ok')), None) or next(
        (r for r in rows if r.get('desc')), None)
    skipped = e.get('status') == 'skipped'
    if first is None:
        return ' '.join(x for x in (e.get('event') or '', where(e)) if x), '', '', skipped, 'swarm'
    d = first['desc']
    return d['what'], d['text'], d['url'], skipped and (d['noise'] or e.get('outcome') == 'redelivery'), 'github'


def response(e):
    """What the swarm did about the event: the second part of the row (#584)."""
    status, out = e.get('status') or '', e.get('outcome') or ''
    if status == 'skipped':
        return 'no action' + (f' ({out})' if out and out not in events_view.HIDDEN else '')
    return ': '.join(x for x in (status, out) if x)


def event_json(e):
    k = e['key']
    what, text, url, noise, kind = said(e)
    return dict(key=f"{k[0]}:{k[1]}", t=e.get('t') or 0, at=e.get('at') or '', time=(e.get('at') or '')[11:19],
                status=e.get('status') or '', event=e.get('event') or '', where=where(e),
                actor=e.get('actor') or '', outcome=e.get('outcome') or '', sig_bad=bool(e.get('sig_bad')),
                error=e.get('error') or '', kind=kind, what=what, text=text, url=url, noise=noise,
                response=response(e))


def events_body(rows, since, db_path, limit=LIMIT):
    """The events line from the rows of the day (#584): every event, none hidden. The line holds
    the newest `limit` events and the newest `limit` noise ones, in order, so that bot noise
    never pushes an event on the work out of the list. The page collapses the noise."""
    evs = [event_json(e) for e in events_view.events(rows, True)]
    main = [i for i, e in enumerate(evs) if not e['noise']]
    noise = [i for i, e in enumerate(evs) if e['noise']]
    keep = sorted(main[-limit:] + noise[-limit:])
    return dict(ok=True, since=since, db=db_path, n_events=len(main), n_noise=len(noise),
                limit=limit, events=[evs[i] for i in keep])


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
                    rows += [{k: v for k, v in described(r).items() if k not in DROP} for r in got]
            body = events_body(rows, since, path) if db is not None else dict(
                ok=True, since=since, db=path, n_events=0, n_noise=0, limit=LIMIT, events=[],
                note=f'no event DB at {path} yet')
        except sqlite3.Error as e:  # e.g. a busy WAL checkpoint: say so, try again
            body = dict(ok=False, error=f'events DB: {e}')
        key = json.dumps(body, sort_keys=True, default=str)
        if key != sent:
            emit(body, out)
            sent = key
        sleep(POLL_S)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv == ['events']:
            return run_events(os.environ.get('SWARM_EVENTS_DB') or webconfig.path('events_db', eventdb.PATH))
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    print('usage: events_feed.py events', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
