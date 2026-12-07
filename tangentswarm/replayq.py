"""The pending-replay queue of swarm-webhook (tangentswarm #308).

On 2026-12-07 from 2:09 to 2:26 PM ET the minbot installation used up its GraphQL quota.
Each delivery that hit the limit was recorded as an error and woke swarmbot, and nothing ran
it again. Now a delivery whose action hits a rate limit is held here, with the index of the
first action that did not run, and the webhook worker (a plain timer, no model) runs it again
after the reset:

  hold     one JSON file per delivery in PENDING (atomic write). A second hold of the same
           delivery keeps the first file (a duplicate or a redelivery). backoff.json keeps
           the reset time (epoch s) of the last limit.
  order    while the queue has a file, each new delivery with a real action is held behind
           it, so the deliveries run in the order they came.
  replay   after the reset, oldest first, from the first action that did not run: an action
           that was done is not done again. Inside the stopped action, a side effect it did
           before the limit (a relay to the worker, a park, a MinBot or cascade queue) is in the
           file's steps, and the replay skips it (Executor.once; Codex on PR #313). A new limit
           keeps the file with the new start, the steps and the new reset, and the pass stops.

Every read-modify-write of the queue holds lock() (a thread lock and an flock), and one pass
at a time holds pass_lock().
"""
import fcntl
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path

PENDING = Path(os.environ.get('SWARM_WEBHOOK_PENDING',
                              str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'webhook-pending')))
DEFAULT_WAIT = 600  # s to wait when the reset time is not known (a secondary limit)
GRACE = 5           # s after the reset before the first replay
_tlock = threading.RLock()


@contextmanager
def _flock(name, block=True):
    PENDING.mkdir(parents=True, exist_ok=True)
    with open(PENDING / name, 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


@contextmanager
def lock():
    """The queue lock: around every read-modify-write of the files in PENDING."""
    with _tlock, _flock('.lock') as got:
        yield got


@contextmanager
def pass_lock():
    """One replay pass at a time (the webhook worker or `swarm-webhook replay --pending`).
    Yields False when another pass holds it."""
    with _flock('.pass.lock', block=False) as got:
        yield got


def _name(delivery):
    return re.sub(r'[^A-Za-z0-9-]', '', delivery or '')[:60] or 'none'


def _write(path, d):
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def entries():
    """The held files, oldest first."""
    return sorted(PENDING.glob('d-*.json')) if PENDING.is_dir() else []


def read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def find(delivery):
    name = _name(delivery)
    return next((p for p in entries() if p.name.split('-', 2)[-1] == f'{name}.json'), None)


def hold(event, delivery, payload, received, start, reset, why, now=None, steps=()):
    """Hold a delivery (call it under lock()). Returns its path. A delivery held already keeps
    its file: its start is the first action that did not run, and a redelivery runs nothing.
    reset: the reset time of the limit that stopped it (0: not known), or None when it only
    waits behind an earlier delivery (no new limit, so no new backoff). steps: the side effects
    the stopped run did (Executor.once keys); the replay does not do them again."""
    now = time.time() if now is None else now
    if reset is not None:
        set_backoff(reset, now)
    old = find(delivery)
    if old:
        return old
    path = PENDING / f'd-{time.time_ns():020d}-{_name(delivery)}.json'
    _write(path, dict(event=event, delivery=delivery, payload=payload, received=received, start=start,
                      held=now, tries=0, why=why, steps=list(steps)))
    return path


def again(path, start, reset, why, now=None, steps=()):
    """A replay hit the limit again: keep the file with the new start and every step done so
    far (call it under lock())."""
    d = read(path)
    if d is None:
        return
    d.update(start=start, tries=int(d.get('tries') or 0) + 1, why=why, steps=list(steps))
    _write(Path(path), d)
    set_backoff(reset, now)


def done(path):
    Path(path).unlink(missing_ok=True)
    if not entries():
        (PENDING / 'backoff.json').unlink(missing_ok=True)


def until():
    """Epoch s before which no replay runs (0: none)."""
    try:
        return float(json.loads((PENDING / 'backoff.json').read_text()).get('until') or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0


def set_backoff(reset, now=None):
    """Back off to the reset (plus GRACE), or DEFAULT_WAIT from now when it is not known.
    A later limit never moves the time back."""
    now = time.time() if now is None else now
    t = (float(reset) if reset else now + DEFAULT_WAIT) + GRACE
    if t > until():
        PENDING.mkdir(parents=True, exist_ok=True)
        _write(PENDING / 'backoff.json', dict(until=t))
    return max(t, until())
