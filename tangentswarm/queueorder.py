"""The manual Merge Queue order and the Cancel request of the Merging place (tangentswarm #781).

The Merge Queue modal of the status page lets Michal reorder the PRs that wait for the
Merging place, and cancel the PR that holds it. Both are kept here, in a file next to the
place record (stagingplace.PATH, place.json): place-order.json.

    {"repos": {"<owner>/<repo>": {
        "order": [12, 9, 15],                    # the manual merge order, first goes first
        "set_at": 1766250000, "set_by": "site",
        "cancel": {"pr": 7, "head": "<sha>", "at": 1766250100, "by": "site"}}}}

Why a file of its own: the Merging place reads place.json at the start of its pass and
writes it at the end (stagingplace.Place, under the cascade lock). A write of the status
page into place.json in that time would be lost. This file has its own lock (LOCK, flock),
held across each read, change and write, and each write is atomic (temp file and rename).
The place only reads the order. It changes this file only under the same lock, when it
acted on a Cancel request (finish_cancel) or found one stale (drop_cancel).

Keys are by repo (AGENTS.md class 4): one place serves one repo, and PR numbers are not
unique across repos.

The order (stagingplace.queue_key): a PR in the order list goes before every PR that is not
in it, in the list's order. That is so even for a fast-track PR: the manual order overrides
fast-track (the approved default of #781). A PR that is not in the list (it came after the
last reorder) goes after the listed ones, in the default order (fast-track first, then first
come first served). A number in the list that does not wait any more is ignored.

Cancel (Place.cancel): the PR in Merging goes back to the Merge Queue column (Auto Review on
a board without it), at the back of the queue, marked canceled; its local test run is
stopped; the next waiting PR starts in the same pass. The request names the PR and its head:
the place acts only when the same PR is in Merging on the same head (AGENTS.md classes 1
and 5). A request that does not match is dropped. A request whose move fails stays, so the
next pass tries again (class 3).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

REPO_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$')
HEAD_RE = re.compile(r'^[0-9a-f]{7,64}$')
MAX_ORDER = 200  # more numbers than any queue holds: a bigger list is refused


def path() -> Path:
    """place-order.json next to the place record. Read at call time, so the tests' isolated
    place record (conftest: stagingplace.PATH under tmp_path) moves this file too."""
    from . import stagingplace
    return stagingplace.PATH.with_name('place-order.json')


def lock_path() -> Path:
    return path().with_name('place-order.lock')


@contextlib.contextmanager
def locked():
    """Hold the file lock across a read, change and write (AGENTS.md class 2)."""
    lp = lock_path()
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _read() -> dict:
    try:
        d = json.loads(path().read_text())
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict) or not isinstance(d.get('repos'), dict):
        d = {'repos': {}}
    return d


def _write(d: dict) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _rec(d: dict, repo: str) -> dict:
    r = d['repos'].get(repo)
    return r if isinstance(r, dict) else {}


def clean_order(order) -> list[int]:
    """The order list as distinct positive ints, in order. Anything else raises ValueError."""
    if not isinstance(order, (list, tuple)):
        raise ValueError('order must be a list of PR numbers')
    if len(order) > MAX_ORDER:
        raise ValueError(f'order has more than {MAX_ORDER} PRs')
    out = []
    for x in order:
        if isinstance(x, bool) or not isinstance(x, int) or x <= 0:
            raise ValueError(f'not a PR number: {x!r}')
        if x not in out:
            out.append(x)
    return out


def check_repo(repo: str) -> str:
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        raise ValueError(f'not a repo (owner/name): {repo!r}')
    return repo


# -- reads (no lock: one read of an atomically written file) ---------------------------------

def order_of(repo: str) -> list[int]:
    """The manual order of repo's queue, or [] (no manual order: the default order)."""
    try:
        return clean_order(_rec(_read(), repo).get('order') or [])
    except ValueError:
        return []  # a damaged list is no order, never a crash of the place


def cancel_of(repo: str) -> dict | None:
    """The open Cancel request of repo's place ({pr, head, at, by}), or None."""
    c = _rec(_read(), repo).get('cancel')
    if isinstance(c, dict) and isinstance(c.get('pr'), int) and isinstance(c.get('head'), str):
        return c
    return None


def state(repo: str) -> dict:
    """{order, set_at, set_by, cancel} of repo, for the status page."""
    r = _rec(_read(), repo)
    return {'order': order_of(repo), 'set_at': r.get('set_at'), 'set_by': r.get('set_by'),
            'cancel': cancel_of(repo)}


# -- writes (each under the lock) ------------------------------------------------------------

def set_order(repo: str, order, by: str = '', now: float | None = None) -> list[int]:
    """Store the manual order of repo's queue. Returns the stored list."""
    check_repo(repo)
    order = clean_order(order)
    with locked():
        d = _read()
        r = dict(_rec(d, repo))
        r.update(order=order, set_at=int(time.time() if now is None else now), set_by=by or '')
        d['repos'][repo] = r
        _write(d)
    return order


def request_cancel(repo: str, pr: int, head: str, by: str = '', now: float | None = None) -> dict:
    """Ask the place to cancel PR pr on head. A newer request replaces an older one (one PR
    holds the place). Returns the stored request."""
    check_repo(repo)
    if isinstance(pr, bool) or not isinstance(pr, int) or pr <= 0:
        raise ValueError(f'not a PR number: {pr!r}')
    if not isinstance(head, str) or not HEAD_RE.match(head):
        raise ValueError(f'not a head sha: {head!r}')
    req = {'pr': pr, 'head': head, 'at': int(time.time() if now is None else now), 'by': by or ''}
    with locked():
        d = _read()
        r = dict(_rec(d, repo))
        r['cancel'] = req
        d['repos'][repo] = r
        _write(d)
    return req


def _same(a, b) -> bool:
    return isinstance(a, dict) and isinstance(b, dict) and all(a.get(k) == b.get(k) for k in ('pr', 'head', 'at'))


def drop_cancel(repo: str, req: dict) -> bool:
    """Drop Cancel request req of repo, only if it is still the open one (a newer request that
    came after the read is kept). True when it was dropped."""
    with locked():
        d = _read()
        r = dict(_rec(d, repo))
        if not _same(r.get('cancel'), req):
            return False
        r.pop('cancel', None)
        d['repos'][repo] = r
        _write(d)
    return True


def finish_cancel(repo: str, req: dict, arrange) -> list[int] | None:
    """The place canceled req's PR (its card moved): drop the request and store the new
    order, all under one lock. arrange(order now) -> the new order; it gets the order as it
    is under the lock, so a reorder that came after the place's read is kept. Returns the
    stored order, or None when req is no longer the open request (the order is still set:
    the PR did go to the back)."""
    with locked():
        d = _read()
        r = dict(_rec(d, repo))
        try:
            now = clean_order(r.get('order') or [])
        except ValueError:
            now = []
        order = clean_order(arrange(now))
        r['order'] = order
        r['set_at'] = int(time.time())
        r['set_by'] = 'cancel'
        same = _same(r.get('cancel'), req)
        if same:
            r.pop('cancel', None)
        d['repos'][repo] = r
        _write(d)
    return order if same else None


def prune(repo: str, keep) -> list[int]:
    """Drop from repo's manual order each PR that does not wait any more (keep: the numbers
    that wait). A PR that left the queue (it entered the place, got a new head, was sent
    back) and comes back later is then not in the list: it goes to the back, as a new waiter
    does. Writes only when something goes. Returns the numbers dropped."""
    keep = {int(x) for x in keep}
    if not [x for x in order_of(repo) if x not in keep]:
        return []  # the common case: no lock, no write
    with locked():
        d = _read()
        r = dict(_rec(d, repo))
        try:
            now = clean_order(r.get('order') or [])
        except ValueError:
            now = []
        gone = [x for x in now if x not in keep]
        if not gone and r.get('order') == now:
            return []
        r['order'] = [x for x in now if x in keep]
        d['repos'][repo] = r
        _write(d)
    return gone
