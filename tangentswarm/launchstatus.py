"""The launcher status for the top of the status page (tangentswarm #904): can the launcher start
a worker now, and which launches does it hold, and why. Read-only: no GitHub call, no write.

The headroom is p6cap.headroom, the one gate of every start, so the page and the launcher say the
same. The held launches are the records of the held queue (tslaunch.hold). A record keeps the
reason of its last hold, which can be old: a launch that waits only for the gate is not held again
while the gate is closed. So the reason shown is the one that holds it now:

  backoff   its not_before is not over (a rate limit, or a launch incomplete)
  gate      the worker cap, the memory or the load holds it (headroom's why)
  starting  its launch request is in the spool
  next      nothing holds it: the next retry (tslaunch.retry_held) queues it
"""
import json
import math
import time
from pathlib import Path

# The held queue file. tangentswarm #905 renamed it: a record still in the old file is a held launch
# that tslaunch.adopt_state has not moved yet. The old file is read first: records that move
# between the two reads are then in the new one.
HELD_FILES = ('p6launch-held.json', 'tslaunch-held.json')


def _err(e):
    return f'{type(e).__name__}: {e}'[:200]


def _num(v):
    """v as a finite number above 0, else None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def read_held(root=None):
    """{key: record} of the held queue; {} when there is no file. It merges the old file as
    tslaunch.adopt_state does (per key the later at, the new file's on a tie), but writes nothing.
    Raises on a file that cannot be read, so the page does not say "nothing held" for it
    (tslaunch.held gives {} there)."""
    if root is None:
        from . import alerts
        root = Path(alerts.STATE).parent  # read at call time: tests move STATE
    out = {}
    for name in HELD_FILES:
        try:
            d = json.loads((Path(root) / name).read_text())
        except FileNotFoundError:
            continue
        if not isinstance(d, dict):
            raise ValueError(f'{name} is not a JSON object')
        for k, r in d.items():
            if not isinstance(r, dict) or not r.get('repo') or not str(r.get('issue') or '').isdigit():
                continue
            if k not in out or (_num(r.get('at')) or 0) >= (_num(out[k].get('at')) or 0):
                out[k] = r
    return out


def short_why(why, h):
    """The gate's why, short enough for the page. Only the text of the swarm-start-scoped rule
    (p6cap.host_room) is long: it names the memory and the load together. When its 5-minute load
    is what holds, say only that."""
    from . import launches
    if h and why.startswith('worker memory or 5-minute load') and not launches.cpu_admits(h):
        cpus = h.get('cpus') or 1
        return f"5-minute load {h['load'][1]:.1f} on {cpus} cores (holds at {launches.load_max(cpus):.1f})"
    return why


def headroom(queued, live=None, host=None):
    """{free, why, live, cap, queued, load, cpus, load_max}: how many workers may start now
    (p6cap.headroom) and the numbers behind it. A number that cannot be read is None; free is
    then 0, because the gate fails closed. live, host: as in p6cap.headroom (tests)."""
    from . import p6cap

    def once(fn):  # one read, for the gate and for the numbers shown; an error is raised again
        try:
            v = fn()
        except Exception as e:
            err = e

            def again():
                raise err
            return None, again
        return v, lambda: v
    n, live_fn = once(live or p6cap.live_workers)
    h, host_fn = once(host or p6cap.host_state)
    free, why = p6cap.headroom(live=live_fn, queued=queued, host=host_fn)
    load, cpus = ((h or {}).get('load') or [None])[0], (h or {}).get('cpus')
    return dict(free=int(free), why=short_why(why or '', h), live=n, cap=p6cap.LIVE_TARGET, queued=queued,
                load=None if load is None else round(load, 2), cpus=cpus,
                load_max=None if h is None else p6cap.LOAD_PER_CPU * (cpus or 1))


def backoff_reason(rec):
    """Short words for a held record with a not_before (its why can hold a long error text)."""
    why = str(rec.get('why') or '')
    if why.startswith('rate limited'):  # tslaunch.rate_held
        return 'rate limit backoff'
    if why.startswith('launch incomplete'):  # tslaunch.incomplete
        return 'launch incomplete, waits to try again'
    return 'backoff'


def held_rows(recs, room, spooled, now):
    """The held launches in the order they start (tslaunch.held_order), each with the state and
    the reason that hold it now. room: headroom(), or None when it is not known."""
    from . import tslaunch
    norm = {k: dict(r, issue=int(r['issue']), at=_num(r.get('at')) or 0) for k, r in recs.items()}
    left = room['free'] if room else None
    rows = []
    for _, r in tslaunch.held_order(norm.items()):
        nb = _num(r.get('not_before'))
        kept = str(r.get('why') or '')
        if (r['repo'], r['issue']) in spooled:
            state, reason = 'starting', 'its launch is queued'
        elif nb and nb > now:
            state, reason = 'backoff', backoff_reason(r)
        elif left is None:  # the gate is not known: the reason of the last hold is the best one
            state, reason = 'gate', kept
        elif left > 0:
            state, reason = 'next', 'starts at the next retry'
            left -= 1
        else:
            state = 'gate'
            reason = room['why'] or f"waits for a free start (only {room['free']} now)"
        rows.append(dict(repo=r['repo'], issue=r['issue'], title=str(r.get('title') or ''),
                         kind='pr' if r.get('kind') == tslaunch.PR else 'issue', state=state, reason=reason,
                         why=kept, not_before=nb if state == 'backoff' else None, held_at=r['at'] or None))
    return rows


def status(now=None, root=None, spooled=None, live=None, host=None):
    """{headroom, held, error} for the windows snapshot. headroom is None and held is None when
    each cannot be read, and error says why. Never raises: the windows must still show."""
    from . import tslaunch
    now = time.time() if now is None else now
    errors, room, rows, flying = [], None, None, set()
    try:
        flying = (spooled or tslaunch.spooled)()
        room = headroom(len(flying), live=live, host=host)
    except Exception as e:
        errors.append(f'headroom: {_err(e)}')
    try:
        rows = held_rows(read_held(root), room, flying, now)
    except Exception as e:
        errors.append(f'held launches: {_err(e)}')
    return dict(headroom=room, held=rows, error='; '.join(errors))
