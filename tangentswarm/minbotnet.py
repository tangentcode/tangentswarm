"""The MinBot safety net (tangentswarm #754, platform #1144). No AI.

The webhook queues `swarm-advance --minbot N` when Codex is clean on a PR's head. On Dec 19
the queued check of platform #1144 was lost before it ran, and nothing queued it again: the
PR sat in Auto Review for 4 h, until the Auto Review sitting check (autosit, #200).

The cascade's auto review step (advance.Cascade.auto_review) calls check() for each open,
ready platform PR in Auto Review that is Codex clean on its head and has no MinBot result
for that head: no failed MinBot check recorded for the head (advance.load_failed) and no
pass that waits for the Merging place on it (stagingplace.waiting_on). The first pass that
sees such a PR only notes when it saw it. When it is still so LOST_AFTER s later (env
SWARM_MINBOT_LOST_AFTER, default 600: other queued checks ran in 1 to 6 minutes), check()
queues the MinBot check again, at most once every LOST_AFTER s for the same head. A new head
starts the wait again. Project 6 needs no net: its board pass (promoted.board_passes) checks
its Auto Review PRs every few minutes.

The state file minbot-net.json (beside minbot-failed.json) keeps one record per repo and PR:
the head, when a pass first saw it unchecked, and when the net last queued its check. Each
change is a locked read-modify-write with an atomic replace. A record is written as queued
only after the queue write worked. prune() forgets the records of the PRs that are no
longer waiting for a check (also when Auto Review is empty), so a PR that is unchecked again
later waits the full time.

Codex on PR #759: the first pass only notes the PR, and on an idle board no event runs the
cascade again. So swarm-promoted reads due() at each poll (Promoter.cascade_due) and queues a
cascade for a due record, at most once per LOST_AFTER s per record (kept in memory, and set
only after the cascade request was queued).
"""
import fcntl
import json
import os
import time
from pathlib import Path

LOST_AFTER = int(os.environ.get('SWARM_MINBOT_LOST_AFTER', '600'))
PATH = None  # None: tick.STATE_DIR / 'minbot-net.json'


def _path():
    from . import tick
    return Path(PATH or (tick.STATE_DIR / 'minbot-net.json'))


def _key(repo, n):
    return f"{repo}#{int(n)}"


def load():
    try:
        data = json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update(change):
    """Run change(data) under the file lock and write the result atomically. Returns what
    change returns."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = load()
            before = json.dumps(data, sort_keys=True)
            out = change(data)
            if json.dumps(data, sort_keys=True) != before:
                tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
                tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
                os.replace(tmp, path)
            return out
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def unchecked(n, head, failed, waiting_on):
    """True when PR n has no MinBot result for head: no failed check recorded for that head
    (failed: advance.load_failed()) and no pass that waits for the Merging place on it."""
    was = failed.get(str(n))
    if was is not None and was.get('head') == head:
        return False
    return not waiting_on(n, head)


def check(repo, n, head, enqueue, now=None, lost_after=None):
    """Note that PR n of repo is Codex clean on head with no MinBot result. Once it stayed so
    for lost_after s, call enqueue() (it queues the check; it raises on failure), at most once
    every lost_after s per head. Returns a note when it queued (or failed to), else None."""
    now = time.time() if now is None else now
    lost_after = LOST_AFTER if lost_after is None else lost_after
    k = _key(repo, n)

    def due(data):
        rec = data.get(k)
        if not isinstance(rec, dict) or rec.get('head') != head:
            data[k] = {'head': head, 'seen': now}
            return False
        if now - float(rec.get('seen') or now) < lost_after:
            return False
        return now - float(rec.get('queued') or 0) >= lost_after

    if not _update(due):
        return None
    try:
        enqueue()
    except (OSError, ValueError) as e:
        return f"{repo}#{n}: no MinBot result on {head[:8]}; the MinBot check was NOT queued again ({e})"

    def mark(data):
        rec = data.get(k)
        if isinstance(rec, dict) and rec.get('head') == head:  # class 1: a new head since: leave it
            rec['queued'] = now
    _update(mark)
    return (f"{repo}#{n}: Codex clean on {head[:8]} with no MinBot result for {int(lost_after)}s or more: "
            "MinBot check queued again (#754)")


def due(now=None, lost_after=None):
    """The keys of the records whose PR waited lost_after s for a MinBot result and whose check
    the net did not queue in the last lost_after s: the next cascade pass queues them. Read
    only. Codex on PR #759: the daemon runs the cascade for them (Promoter.cascade_due), so an
    idle board does not leave a PR for the 4-hour sitting check."""
    now = time.time() if now is None else now
    lost_after = LOST_AFTER if lost_after is None else lost_after
    return sorted(k for k, rec in load().items() if isinstance(rec, dict)
                  and now - float(rec.get('seen') or now) >= lost_after
                  and now - float(rec.get('queued') or 0) >= lost_after)


def prune(repo, keep):
    """Forget the records of repo whose PR is not in keep (the PRs still waiting for a check)."""
    keep = {_key(repo, n) for n in keep}

    def drop(data):
        for k in [k for k in data if k.startswith(f"{repo}#") and k not in keep]:
            data.pop(k)
    _update(drop)
