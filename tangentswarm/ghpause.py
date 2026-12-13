"""One pause of the GitHub GraphQL calls after a rate limit (tangentswarm #551).

On 2026-12-13 from 4:18 to 4:58 PM ET the minbot App installation had no GraphQL points (reset
4:58:25 PM ET). The board loop of swarm-promoted slept until the reset, but its side loops did
not: the Backlog pull ran again about every 15 s (145 times), the held wakes 114 times, the
ready-ask retries 75 times and the watchdog 37 times. Each try made a GraphQL call that failed
with "API rate limit already exceeded" (378 calls) and wrote a log line.

Now the first rate-limit error that carries a reset time starts one pause, on disk, shared by
every swarm process (swarm-promoted, swarm-webhook, swarm-advance, hr-gate):

  note     gqlmeter.call calls it on a rate-limit error with a reset time. It writes
           {who: {until, reset, at, by, why}} to PATH and prints ONE line. who is the identity
           that GitHub names in the error ("installation ID 170076168", "user ID 1"). A note
           during a pause that is already as long writes nothing and prints nothing.
  check    gqlmeter.call calls it before each GraphQL read. During a pause it raises Paused (a
           gqlmeter.RateLimited with the reset time) and no call goes to GitHub.
  until    the end of the pause (epoch s), or 0.0. The side loops of swarm-promoted look at it
           and do not run during a pause, so there is no retry and no log line.
  clear    swarm-promoted calls it when `gh api rate_limit` shows GraphQL points again before
           the reset (Promoter.limit_work). `python -m tangentswarm.ghpause --clear` does the
           same by hand.

Only the GraphQL reads through gqlmeter.call are paused. REST has its own quota, and the swarm
uses REST on purpose during a GraphQL limit (tangentswarm #284, #520). The swarm's reads all use
one identity, so check() obeys every record. A pause never ends later than MAX s after its
note: a wrong reset time cannot stop the swarm for longer.

Every read-modify-write of PATH holds lock() (an flock) and writes atomically (temp file plus
rename).

    python -m tangentswarm.ghpause [--clear]     show the pause, or end it now
"""
import fcntl
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import gqlmeter

PATH = Path(os.environ.get('SWARM_GH_PAUSE', str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'github-pause.json')))
SLACK = int(os.environ.get('SWARM_GH_PAUSE_SLACK', '5'))  # s after the reset (clock skew)
MAX = int(os.environ.get('SWARM_GH_PAUSE_MAX', '3900'))   # s: the longest pause (the quota hour + 5 min)
WHO_RE = re.compile(r'\b(installation|user) ID (\d+)', re.I)
UNKNOWN = 'unknown'
_tlock = threading.RLock()


class Paused(gqlmeter.RateLimited):
    """No call was made: an earlier rate-limit error paused the GitHub GraphQL calls until reset."""


def who(text):
    """The identity that GitHub names in a rate-limit error: 'installation ID 170076168',
    'user ID 1', or 'unknown'."""
    m = WHO_RE.search(text or '')
    return f"{m.group(1).lower()} ID {m.group(2)}" if m else UNKNOWN


@contextmanager
def lock():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with _tlock, open(PATH.with_name(PATH.name + '.lock'), 'a') as f:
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
    tmp = PATH.with_name(f'.{PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, PATH)


def _end(e):
    """The end of record e, never later than MAX s after its note; 0.0 for a bad record."""
    try:
        return min(float(e.get('until') or 0), float(e.get('at') or 0) + MAX)
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _live(d, now):
    return {k: e for k, e in d.items() if _end(e) > now}


def active(now=None):
    """{who: record} of the pauses that are on now."""
    t = time.time() if now is None else now
    return _live(_load(), t)


def until(now=None):
    """Epoch s when the pause ends (the latest record), or 0.0 when none is on. Never raises."""
    t = time.time() if now is None else now
    try:
        return max((_end(e) for e in _live(_load(), t).values()), default=0.0)
    except Exception:
        return 0.0


def paused(now=None):
    t = time.time() if now is None else now
    return until(t) > t


def line(name, rec):
    return (f"GitHub rate limit for {name}: no GraphQL call until {gqlmeter.when(rec['until'])} "
            f"(the reset + {SLACK}s)")


def note(reset, why='', by=None, now=None, out=None):
    """A rate-limit error with reset time `reset` (epoch s) was seen: start the pause, or make it
    longer. Returns the record when it wrote one, else None: no reset time, a reset in the past,
    or a pause for the same identity that is already as long (a second process that met the
    same limit: one record, one line). Never raises: a pause that cannot be written must not
    hide the rate-limit error from the caller."""
    t = time.time() if now is None else now
    try:
        reset = float(reset or 0)
    except (TypeError, ValueError):
        return None
    end = min(reset + SLACK, t + MAX)
    if reset <= t:
        return None
    name = who(why)
    try:
        with lock():
            d = _live(_load(), t)  # read under the lock: another process can have noted it
            if _end(d.get(name) or {}) >= end - 1:
                return None
            d[name] = dict(until=end, reset=reset, at=t, why=str(why or '').strip()[:200],
                           by=by or os.path.basename(sys.argv[0] or 'python'))
            _save(d)
            rec = d[name]
    except OSError:
        return None
    (out or _say)(line(name, rec))
    return rec


def _say(text):
    print(time.strftime('%H:%M:%S ') + text, file=sys.stderr, flush=True)


def check(now=None):
    """Raise Paused during a pause (the caller makes no GitHub call), else return None."""
    t = time.time() if now is None else now
    live = active(t)
    if not live:
        return None
    name, rec = max(live.items(), key=lambda kv: _end(kv[1]))
    end = _end(rec)
    raise Paused(f"GraphQL rate limit: API rate limit exceeded for {name} before; no call until "
                 f"{gqlmeter.when(end)}", end)


def clear(why='', now=None, out=None, noted_before=None):
    """End the pauses now (GitHub shows points again, or a person said so). Returns the names of
    the pauses that were on. The state is read again under the lock. noted_before (epoch s): a
    pause noted at or after that time stays: the reading that showed points is older than it."""
    t = time.time() if now is None else now
    if not PATH.exists():
        return []
    with lock():
        d = _load()
        keep = {k: e for k, e in _live(d, t).items()
                if noted_before is not None and float(e.get('at') or 0) >= noted_before}
        on = sorted(k for k in _live(d, t) if k not in keep)
        if keep != d:
            _save(keep)
    if on:
        (out or _say)(f"GitHub rate-limit pause ended for {', '.join(on)}" + (f": {why}" if why else ''))
    return on


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog='python -m tangentswarm.ghpause', description=__doc__.split('\n')[0])
    ap.add_argument('--clear', action='store_true', help='end the pause now')
    a = ap.parse_args(argv)
    if a.clear:
        on = clear('cleared by hand', out=print)
        if not on:
            print('no pause is on')
        return 0
    live = active()
    for name, rec in sorted(live.items()):
        print(line(name, rec) + f"; noted by {rec.get('by')}: {rec.get('why')}")
    if not live:
        print('no pause is on')
    return 0


if __name__ == '__main__':
    sys.exit(main())
