"""Hold a ticket until the tickets that block it are closed (tangentswarm #189).

Michal 2026-12-08 8:27 PM ET: a ticket that is blocked must NOT launch until its blocker
merges or closes. The source is GitHub's native issue dependencies (the "Blocked by" and
"Blocking" relationships), read through REST:

    GET /repos/{owner}/{repo}/issues/{n}/dependencies/blocked_by

A blocker is an issue (any repo). It holds the ticket while its state is open; when it
closes (its PR merged with "Fixes", or it was closed by hand), the next pick launches the
ticket from main as usual. There is no text fallback ("Depends on #N" in a body): the
native relationship is the one record. A "Builds on #X" line still makes the stacked launch
of tangentswarm #164 (stacked.py), but a ticket with an open blocker never gets that far.

Two checks:

  pick time    the Backlog pickers (advance.Advance.signal for Project 4, p6merge.backlog_pull
               for Project 6) skip a blocked issue. They read through the cache (TTL s,
               keyed by owner/repo#n), because GitHub quota is short: only the issues that
               could be picked are read, and only when a slot is free.
  launch time  launcher.Launcher.launch and p6launch.P6Launcher.run read again (max_age 0)
               right before anything is made, and raise Blocked (nothing made; the issue
               stays in Backlog). So a blocker added after the pick still holds the launch.

A read that fails (not a 404) blocks the issue for that pass and is not cached: the outcome
is unknown, and a launch on top of unmerged work is worse than a short wait. A 404 (the
issue or the API is not there) is no blocker.

SWARM_BLOCKED_BY=0 turns both checks off.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

BACKOFF = None  # s between tries on a rate limit; None: ghretry.BACKOFF (tests set ())
TTL = int(os.environ.get('SWARM_BLOCKED_BY_TTL', '600'))  # s a cached read is used by the pickers


def enabled():
    return os.environ.get('SWARM_BLOCKED_BY', '1').strip().lower() not in ('0', 'off', 'no', 'false', '')


class Blocked(Exception):
    """The issue has an open blocker: nothing was made, and the issue stays in Backlog."""


def cache_path():
    from . import paths
    return Path(os.environ.get('SWARM_BLOCKED_BY_CACHE') or paths.state_dir() / 'blocked-by.json')


def key(repo, n):
    return f"{repo}#{int(n)}"


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _read(path):
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path, d):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


_REPO_RE = re.compile(r'/repos/([^/]+/[^/]+)$')


def parse(items, repo):
    """['owner/repo#N'] of the OPEN issues in a blocked_by REST answer."""
    out = []
    for i in items or []:
        if not isinstance(i, dict) or (i.get('state') or '').lower() != 'open':
            continue
        m = _REPO_RE.search(i.get('repository_url') or '')
        out.append(key(m.group(1) if m else repo, i['number']))
    return sorted(set(out))


def _gh(argv):
    from . import tick
    return (tick.sh(argv, check=True).stdout or '').strip()


def _deps(repo, n, rel, sh=None):
    """The items of repo#n's native relationship rel ('blocked_by' or 'blocking'), read now:
    the REST issue dicts of every page. A 404 is an empty list; other errors raise."""
    from . import ghretry
    sh = sh or _gh
    try:
        out = ghretry.retry(lambda: sh(['gh', 'api', '--paginate', '--slurp',
                                        f'repos/{repo}/issues/{int(n)}/dependencies/{rel}']),
                            backoff=ghretry.BACKOFF if BACKOFF is None else BACKOFF)
    except Exception as e:
        if ghretry.not_found(e):
            return []
        raise
    data = json.loads(out) if (out or '').strip() else []
    if data and all(isinstance(x, list) for x in data):  # --slurp: one list per page
        data = [i for page in data for i in page]
    return [i for i in data if isinstance(i, dict) and i.get('number') is not None]


def _ref_of(i, repo):
    m = _REPO_RE.search(i.get('repository_url') or '')
    return (m.group(1) if m else repo, int(i['number']))


def fetch(repo, n, sh=None):
    """The open blockers of repo#n, read now. A 404 is no blocker; other errors raise."""
    return parse(_deps(repo, n, 'blocked_by', sh), repo)


def fetch_states(repo, n, sh=None):
    """tangentswarm #431: {(owner/repo, N): 'OPEN' | 'CLOSED'} of every native blocker of
    repo#n, open or closed, read now. A 404 is {}; other errors raise."""
    return {_ref_of(i, repo): (i.get('state') or '').upper() or None for i in _deps(repo, n, 'blocked_by', sh)}


def fetch_blocking(repo, n, sh=None):
    """tangentswarm #431: [(owner/repo, N)] of the OPEN items that repo#n blocks (the reverse
    relationship), read now, without repeats. A 404 is []; other errors raise."""
    out = []
    for i in _deps(repo, n, 'blocking', sh):
        r = _ref_of(i, repo)
        if (i.get('state') or '').lower() == 'open' and r not in out:
            out.append(r)
    return out


def forget(repo, n, path=None):
    """Drop the cached read of repo#n (under the lock), so the next pick reads it again: its
    blocker just closed (tangentswarm #431). Never raises."""
    path = Path(path) if path else cache_path()
    try:
        with _locked(path):
            d = _read(path)
            if d.pop(key(repo, n), None) is not None:
                _write(path, d)
    except OSError:
        pass


def open_blockers(repo, n, sh=None, max_age=TTL, path=None, now=None):
    """The open blockers of repo#n (['owner/repo#N']), from the cache when it is younger than
    max_age. A fresh read is cached under the lock (keyed by owner/repo#n). A failed read
    raises and caches nothing."""
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    k = key(repo, n)
    if max_age > 0:
        with _locked(path):
            rec = _read(path).get(k)
        if rec and now - float(rec.get('at') or 0) < max_age:
            return list(rec.get('open') or [])
    got = fetch(repo, n, sh=sh)
    with _locked(path):
        d = _read(path)
        d = {x: r for x, r in d.items() if now - float((r or {}).get('at') or 0) < max(TTL, 3600) * 4}
        d[k] = {'at': now, 'open': got}
        _write(path, d)
    return got


def why_blocked(repo, n, sh=None, max_age=TTL, path=None, now=None, allow=()):
    """'' when repo#n may launch; else why not (its open blockers, or a failed read).
    Raises gqlmeter.RateLimited: the quota is out, so no other read can succeed now."""
    if not enabled():
        return ''
    from . import gqlmeter
    try:
        got = open_blockers(repo, n, sh=sh, max_age=max_age, path=path, now=now)
    except gqlmeter.RateLimited:
        raise
    except Exception as e:
        return f"its blockers could not be read ({type(e).__name__}: {str(e)[:120]})"
    got = [b for b in got if b not in set(allow or ())]
    return f"blocked by {', '.join(got)} (still open)" if got else ''


def check(repo, n, sh=None, path=None, allow=()):
    """The launch-time check: a fresh read. Raises Blocked when repo#n may not launch.
    allow (tangentswarm #465): open blockers ('owner/repo#N') that a person overrode; any other
    open blocker, or a failed read, still holds it."""
    from . import gqlmeter
    try:
        why = why_blocked(repo, n, sh=sh, max_age=0, path=path, allow=allow)
    except gqlmeter.RateLimited as e:
        why = f"its blockers could not be read ({str(e)[:120]})"
    if why:
        raise Blocked(f"{key(repo, n)} is {why}" if why.startswith('blocked') else f"{key(repo, n)}: {why}")


def unblocked(issues, repo_of, limit=None, sh=None, path=None, now=None, out=None, enough=None):
    """The issues (in order) that are not blocked, read through the cache, with no read past
    the last one needed: the scan stops at limit issues kept, or when enough(kept) is true
    (Codex on PR #324: the scan is bounded by the picks, never the whole Backlog). A rate
    limit stops the scan: the rest wait for the next pass (each read would wait out the
    backoff and fail too). repo_of(issue) -> 'owner/repo'. out(line): one line per issue left
    out."""
    from . import gqlmeter
    keep = []
    for k, i in enumerate(issues):
        if (limit is not None and len(keep) >= limit) or (enough is not None and enough(keep)):
            break
        try:
            why = why_blocked(repo_of(i), i['number'], sh=sh, path=path, now=now)
        except gqlmeter.RateLimited as e:
            if out:
                out(f"pick: blockers not read ({str(e)[:120]}): {len(issues) - k} issue(s) wait for the next pass")
            break
        if why:
            if out:
                out(f"pick: {key(repo_of(i), i['number'])} skipped: {why}")
            continue
        keep.append(i)
    return keep
