"""The starts that the load average does not show yet (tangentswarm #955).

2026-12-29: four platform launches passed the start gate in the same second. Each one read a
1-minute load of about 2, because no Claude ran yet: the branch, PR and brief setup takes about
55 s. The load then went to 6.2 on 4 cores.

The gate of a start is the load now plus p6cap.LOAD_PER_START for each start that the load does
not show yet. This module keeps those starts, for the platform (slots, launcher) and Project 6
(p6cap) together, because they share the CPUs:

  claimed   a start was admitted and its worker does not run yet. The claim is made under the
            lock, in the same step as the check (admit), so two starts cannot both take the last
            room. It ends when the start fails or is held (release), when its process is gone,
            or after CLAIM_TTL.
  started   the worker runs since less than SETTLE s: the 1-minute load is still too low.

A plan (the cascade, the Backlog pull, the held queue, the status page) also counts the launch
requests that wait or run in the spool. A start itself counts only the claims of others: when
several requests wait and there is room for one, the first one starts, and they do not all hold
each other.

State: start-claims.json next to the alert state (the dir of the Project 6 cap lock):
  {key: {also: [key], pid, claimed, started}}. A key is owner/repo#number (the issue, or the PR
  when there is no issue; also holds the PR number), or the worktree path of a resume or an
  agent start.
"""
import contextlib
import fcntl
import json
import os
import sys
import time
from pathlib import Path

# s after the start of a worker in which it still counts against the load. The 1-minute load
# average shows about 86% of a steady new load after 120 s.
SETTLE = int(os.environ.get('SWARM_START_SETTLE', '120'))
CLAIM_TTL = int(os.environ.get('SWARM_START_CLAIM_TTL', '1800'))  # s: the longest setup of a start


def path():
    from . import alerts
    return Path(alerts.STATE).parent / 'start-claims.json'  # read at call time: tests move STATE


def key(repo, n):
    return f"{repo}#{int(n)}"


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (TypeError, ValueError, OverflowError):
        return False
    return True


def _active(rec, now):
    """True while the start in rec counts: its claim is live, or its worker started just now."""
    def within(at, limit):
        return isinstance(at, (int, float)) and abs(now - at) < limit
    return within(rec.get('started'), SETTLE) or (within(rec.get('claimed'), CLAIM_TTL) and _alive(rec.get('pid')))


def load(now=None):
    """The starts that count now. A missing or bad file is no starts: it must not hold every
    start for ever. A file that cannot be read raises OSError."""
    now = time.time() if now is None else now
    try:
        d = json.loads(path().read_text())
    except (FileNotFoundError, ValueError):
        return {}
    return {k: r for k, r in d.items() if isinstance(r, dict) and _active(r, now)} if isinstance(d, dict) else {}


@contextlib.contextmanager
def _update():
    """The active starts, read, changed and written under one lock. An error writes nothing."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix('.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = load()
        yield d
        tmp = p.with_name(f'.{p.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d))
        os.replace(tmp, p)


def _spool_keys(spool=None):
    """The key of each launch and start request in the spool. A cloud request starts no Claude here."""
    from . import slots, spool as _spool
    out = set()
    for r in _spool.in_flight(ops=('launch', 'start', 'tslaunch'), spool=spool):
        n = r.get('pr') if r.get('op') == 'start' else r.get('issue')
        if not r.get('cloud') and str(n or '').isdigit():
            out.add(key(r.get('repo') or slots.REPO, n))
    return out


def starting(spool=None):
    """How many starts the load does not show yet, for a plan: the claimed and the recent starts,
    and the requests in the spool. A start that is in both counts once."""
    d = load()
    known = set(d) | {a for r in d.values() for a in r.get('also') or ()}
    return len(d) + len(_spool_keys(spool) - known)


def admit(k, check, also=()):
    """Claim the start k when check(others) gives no reason to hold it. others: the claimed and
    recent starts without k. The check and the claim are one step under the lock. Returns the
    reason, or None when the start is claimed."""
    with _update() as d:
        why = check(len([x for x in d if x != k]))
        if why:
            return why
        d[k] = dict(d.get(k) or {}, also=sorted(also), pid=os.getpid(), claimed=time.time())
    return None


def _note(k, what, change):
    """Change the entry of k. A failed write is reported, never raised: the worker runs, or the
    caller reports its own error. A claim that stays then ends with its process (or CLAIM_TTL)."""
    try:
        with _update() as d:
            if k in d:
                change(d[k])
    except OSError as e:
        print(f"startgate: {what} of {k} not written: {type(e).__name__}: {e}", file=sys.stderr)


def started(k):
    """The worker of the claimed start k runs now. Does nothing when k has no claim."""
    def change(r):
        if r.pop('claimed', None):
            r['started'] = time.time()
    _note(k, 'start', change)


def release(k):
    """Give back the claim of k when this process holds it. A start that ran is kept."""
    def change(r):
        if r.get('pid') == os.getpid():
            r.pop('claimed', None)  # an entry with no recent start is dropped by the next read
    _note(k, 'release', change)


@contextlib.contextmanager
def slot(k, check, also=()):
    """admit, and release at the end on every path. Yields why the start is held, or None. The
    caller calls started(k) when the worker runs."""
    why = admit(k, check, also)
    try:
        yield why
    finally:
        if not why:
            release(k)
