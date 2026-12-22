"""The promotes that a GitHub rate limit skipped (tangentswarm #520, platform #913).

On 2026-12-13 platform #913 entered the Merging place at 1:33 PM ET while the GraphQL quota was
used up (reset 1:58 PM ET). Its place pass stopped on the limit, the promoter slept until the
reset and did not drain the gate queue, and a promoter restart kept no record. #913 got its
next pass at 1:59 PM ET, through one transient timer. Now each skipped pass is kept here, on
disk, and the swarm-promoted daemon runs it again as soon as the limit is over:

  note     the Merging place (stagingplace.Place.run) writes {repo, pr, head, at, retry_at,
           reset, tries, why} under the key "repo#pr" when a rate limit stops its pass. pr 0 is
           the pass itself (the limit hit before the place had a PR). A second note of the same
           PR keeps its first time and counts one more try.
  done     a place pass that ran to its end (no rate limit) drops every entry of its repo: each
           PR got its pass. Only the outcome drops an entry, never the attempt.
  due      the entries whose retry time (the reset + SLACK s) has come. The daemon
           (promoted.Promoter.limit_work) asks GitHub first (gqlmeter.graphql_left: REST, free
           of points): quota is back -> it queues the cascade now; still none -> defer() moves
           the entries to the new reset. It also asks every PROBE_EVERY s while a long wait is
           ahead, so a limit that ends early is seen early.
  defer    after the daemon queued a retry, the entries wait RETRY_EVERY s before the next one
           (a retry that meets the limit again writes its own note).

An entry is given up MAX_AGE s after its first note: the place backstop (stagingplace.backstop)
still runs the pass. Every read-modify-write of the file holds lock() (an flock) and writes
atomically (temp file plus rename). The file survives a daemon restart: the daemon reads it at
its start (Promoter.requeue_skipped).
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from . import gqlmeter

PATH = Path(os.environ.get('SWARM_LIMITQ', str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'limit-queue.json')))
SLACK = int(os.environ.get('SWARM_LIMITQ_SLACK', '5'))  # s after the reset (clock skew)
CHECK_EVERY = int(os.environ.get('SWARM_LIMITQ_CHECK', '5'))  # s between two looks of the daemon
PROBE_EVERY = int(os.environ.get('SWARM_LIMITQ_PROBE', '60'))  # s between two early quota reads
MAX_AGE = int(os.environ.get('SWARM_LIMITQ_MAX_AGE', '21600'))  # s after the first note


@contextmanager
def lock():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PATH.with_name(PATH.name + '.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _load():
    try:
        d = json.loads(PATH.read_text())
    except (OSError, ValueError):
        return {}
    return {k: e for k, e in d.items() if isinstance(e, dict)} if isinstance(d, dict) else {}


def _save(d):
    tmp = PATH.with_name(f'.{PATH.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, PATH)


def _live(d, now):
    return {k: e for k, e in d.items() if now - float(e.get('at') or now) <= MAX_AGE}


def key(repo, pr):
    return f"{repo}#{int(pr or 0)}"


def name(e):
    """An entry in words: 'owner/repo#913', or 'the place pass of owner/repo' for pr 0."""
    return f"{e.get('repo')}#{e.get('pr')}" if e.get('pr') else f"the place pass of {e.get('repo')}"


def note(repo, pr, head='', e=None, why='', now=None):
    """Keep the promote pass of PR repo#pr (0: the pass itself) that rate limit e skipped. It
    is due SLACK s after the reset (gqlmeter.retry_at). A later retry time of an entry that
    is already kept stays (a late note with an older reset never pulls it back). Returns the
    entry."""
    t = time.time() if now is None else now
    due = gqlmeter.retry_at(e, now=lambda: t) + SLACK
    with lock():
        d = _live(_load(), t)
        k = key(repo, pr)
        old = d.get(k) or {}
        d[k] = dict(repo=repo, pr=int(pr or 0), head=head or old.get('head') or '',
                    at=old['at'] if old.get('at') is not None else t,
                    retry_at=max(due, float(old.get('retry_at') or 0)),
                    reset=getattr(e, 'reset', None) or old.get('reset'),
                    tries=int(old.get('tries') or 0) + 1, why=str(why or e or '')[:200])
        _save(d)
        return d[k]


def pending(now=None):
    """The kept entries, oldest first. Entries older than MAX_AGE are left out."""
    if not PATH.exists():
        return []
    t = time.time() if now is None else now
    return sorted(_live(_load(), t).values(), key=lambda e: (e.get('at') or 0, e.get('repo') or '', e.get('pr') or 0))


def due(now=None):
    """The kept entries whose retry time has come."""
    t = time.time() if now is None else now
    return [e for e in pending(t) if float(e.get('retry_at') or 0) <= t]


def done(repo, now=None):
    """A place pass of repo ran to its end: drop every entry of repo. Returns the entries."""
    if not PATH.exists():
        return []
    t = time.time() if now is None else now
    with lock():
        d = _load()
        out = [e for e in d.values() if e.get('repo') == repo]
        keep = _live({k: e for k, e in d.items() if e.get('repo') != repo}, t)
        if len(keep) != len(d):
            _save(keep)
        return out


def defer(retry_at, now=None):
    """Every kept entry waits until retry_at at least (never earlier than it waits now).
    Returns the number of entries."""
    if not PATH.exists():
        return 0
    t = time.time() if now is None else now
    with lock():
        d = _live(_load(), t)
        for e in d.values():
            e['retry_at'] = max(float(e.get('retry_at') or 0), float(retry_at))
        _save(d)
        return len(d)
