"""Why the swarm itself sent a card back to In Progress (tangentswarm #157).

platform #591: swarmbot moved the PR Human Review -> In Progress for a conflict with main.
The webhook reads that move as Michal's reject (the swarm moves cards with his login), found
no comment since the head, and woke the worker with "(no comment: see the PR)". The worker
went looking for a note from Michal. Now the code that makes such a move first records its
reason here, keyed by repo, PR and head; the reject relay (webhook.do_reject) uses it when
there is no comment.

One JSON file, {"owner/repo#n": {"head", "why", "at"}}. Each change is one locked
read-modify-write with an atomic replace. A record is used only for the same head and only
for MAX_AGE seconds after it was written.
"""
import contextlib
import json
import os
import threading
import time
from pathlib import Path

PATH = Path(os.environ.get('SWARM_MOVEWHY_STATE',
                           str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'move-why.json')))
MAX_AGE = int(os.environ.get('SWARM_MOVEWHY_MAX_AGE', str(6 * 3600)))


def _key(repo, n):
    return f"{repo}#{int(n)}"


def _load(path):
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _update(path=None):
    import fcntl
    path = path or PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        recs = _load(path)
        yield recs
        tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
        tmp.write_text(json.dumps(recs, indent=1))
        os.replace(tmp, path)


def note(repo, n, head, why, now=None, path=None):
    """Record why the swarm moves PR n of repo (at head) back to In Progress. Call it before
    the move, so the move's webhook event finds it; forget() it when the move fails."""
    now = time.time() if now is None else now
    with _update(path) as recs:
        for k in [k for k, v in recs.items() if now - float((v or {}).get('at') or 0) > MAX_AGE]:
            recs.pop(k, None)
        recs[_key(repo, n)] = dict(head=head or '', why=why, at=now)


def forget(repo, n, head=None, path=None):
    """Drop the record of PR n (only the one for head, when head is given)."""
    with _update(path) as recs:
        rec = recs.get(_key(repo, n))
        if rec is not None and (head is None or rec.get('head') == head):
            recs.pop(_key(repo, n), None)


def reason(repo, n, head=None, now=None, path=None):
    """The recorded reason for PR n of repo, or None: none, too old, or another head."""
    now = time.time() if now is None else now
    rec = _load(path or PATH).get(_key(repo, n)) or {}
    if not rec.get('why') or now - float(rec.get('at') or 0) > MAX_AGE:
        return None
    if head and rec.get('head') and rec['head'] != head:
        return None
    return rec['why']
