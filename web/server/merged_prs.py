#!/usr/bin/env python3
"""The PRs merged to the default branch, by repo, for the merged-PRs chart of the status page
(tangentswarm #723).

The Node server runs this with no arguments and caches the answer, so a page load never calls
GitHub. It is read-only: the events DB is opened with mode=ro. It prints one JSON object:

  {"ok", "generated_at", "since", "merges": [{"repo": "owner/repo", "n": 12, "at": <epoch s>}, ...]}

oldest first, for the last DAYS days.

The source is the 'received' row of each pull_request webhook with action 'closed' and a good
signature: the swarm stores the body of every delivery. A row counts only when the payload says
merged, and the base branch is the default branch of the repository. The merge time is the
payload's merged_at, else the time the row came in.

A PR is counted one time: GitHub redelivers a webhook (a 'duplicate' row), and a manual
redelivery has a new delivery id. The key is the repo (in lower case) and the number, so the same
number in two repos is two merges. The first merge time of a key wins.

No backfill from GitHub: the events DB keeps every delivery (it is append-only). A merge from
before the DB had webhooks is not shown.
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import eventdb, events_view

DAYS = 90            # the chart can look back this far

Q = ("SELECT id, received, "
     "json_extract(CAST(body AS TEXT), '$.repository.full_name') AS repo, "
     "json_extract(CAST(body AS TEXT), '$.pull_request.number') AS n, "
     "json_extract(CAST(body AS TEXT), '$.pull_request.merged') AS merged, "
     "json_extract(CAST(body AS TEXT), '$.pull_request.merged_at') AS merged_at, "
     "json_extract(CAST(body AS TEXT), '$.pull_request.base.ref') AS base, "
     "json_extract(CAST(body AS TEXT), '$.repository.default_branch') AS default_branch "
     "FROM events WHERE event = 'pull_request' AND action = 'closed' AND stage = 'received' "
     "AND sig_ok = 1 AND received >= ? AND json_valid(CAST(body AS TEXT)) ORDER BY id")


def epoch(iso):
    """Epoch seconds of an ISO time of GitHub ('2026-12-19T20:58:50Z'), else None."""
    if not isinstance(iso, str) or not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def merges(rows, since):
    """One {repo, n, at} per merged PR of rows (see the module doc), oldest first."""
    seen = {}
    for r in rows:
        repo, n = r.get('repo'), r.get('n')
        if not isinstance(repo, str) or '/' not in repo or not isinstance(n, int) or isinstance(n, bool):
            continue
        if r.get('merged') not in (1, True):
            continue
        base, default = r.get('base'), r.get('default_branch')
        if not base or not default or base != default:
            continue
        at = epoch(r.get('merged_at')) or r.get('received')
        if not isinstance(at, (int, float)) or at < since:
            continue
        k = (repo.lower(), n)
        if k not in seen or at < seen[k]['at']:
            seen[k] = {'repo': repo, 'n': n, 'at': round(float(at), 3)}
    return sorted(seen.values(), key=lambda m: (m['at'], m['repo'].lower(), m['n']))


def read_merges(db, now, days=DAYS):
    # A merge time can be a little before its row came in, so read one more day of rows.
    since = now - days * 86400
    rows = [dict(r) for r in db.execute(Q, (since - 86400,))]
    return since, merges(rows, since)


def emit(obj, out=sys.stdout):
    out.write(json.dumps({'ok': obj.get('ok', True), 'generated_at': round(time.time(), 3),
                          **{k: v for k, v in obj.items() if k != 'ok'}}, separators=(',', ':')) + '\n')
    out.flush()


def run(argv, path, out=sys.stdout, now=None):
    now = time.time() if now is None else now
    if argv:
        emit(dict(ok=False, error='usage: merged_prs.py'), out)
        return 2
    if not os.path.exists(path):
        emit(dict(ok=True, note=f'no event DB at {path} yet', since=now - DAYS * 86400, merges=[]), out)
        return 0
    try:
        db = events_view.connect(path)
        try:
            since, got = read_merges(db, now)
            emit(dict(ok=True, since=since, merges=got), out)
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
