"""One swarmbot wake when a platform worker start keeps failing (tangentswarm #868).

On 2026-12-22 an untracked directory in the plain checkout ~/ver/platform made every worker
start fail for hours (worktrees.ensure_worktree refuses a dirty base). The cascade queued each
start again on every pass, and only stop-hook.log and the events DB had the error.

launcher reports each failed start here (failed) and each start that has a running worker
(started). The state is one JSON file, by repo:

  counts  {PR: failed starts in a row}
  causes  {key: {prs: {PR: time of its last failure}, told: time of the last delivered wake,
          claim: time of a wake POST that runs now}}

A cause is one error text without the PR's own names and numbers (cause_key), so one dirty
checkout that stops four PRs is one cause and one wake. A cause is due at once for a
WorktreeError, and else once one PR failed FAIL_N times in a row. It is told once, and again
only after REMIND s while it lasts. `told` is written only after a delivered POST: a failed one
is tried again at the next failed start. When a PR of a cause starts, the cause is cleared, so
the next failure wakes again.
"""
import contextlib
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

FAIL_N = int(os.environ.get('SWARM_START_FAIL_N', '3'))               # failed starts in a row before a wake
REMIND = int(os.environ.get('SWARM_START_FAIL_REMIND', str(6 * 3600)))  # s between two wakes of one cause
CLAIM_MAX = 900  # s: a claim older than this lost its process (spool.RUN_STALE)


def state_file():
    from . import alerts
    return Path(alerts.STATE).parent / 'start-fail.json'  # read at call time: tests move STATE


def load():
    """The state; a missing or unreadable file is an empty one."""
    try:
        d = json.loads(state_file().read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


@contextlib.contextmanager
def update():
    """The state for one read-modify-write, under an interprocess lock: each start runs in its
    own spool process. Written atomically."""
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = load()
            yield d
            tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
            os.replace(tmp, path)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def is_worktree_error(text):
    """True when the text names a WorktreeError or one of its kinds (PlainOffMain: the base
    checkout is off main). swarm-start-scoped answers with text, so the type is only in it."""
    from . import worktrees
    names = [c.__name__ for c in (worktrees.WorktreeError, *worktrees.WorktreeError.__subclasses__())]
    return bool(re.search(rf"\b(?:{'|'.join(names)})\b", text))


def cause_key(repo, pr, branch, text):
    """The id of an error, the same for each PR that it stops: the PR's branch, worktree and
    window names are left out, and numbers and shas too (p6launch.fingerprint). Of a
    WorktreeError only the first line counts: the list of dirty files under it can change."""
    from .p6launch import fingerprint
    if is_worktree_error(text):
        text = text.strip().split('\n')[0]
    if branch:
        names = '|'.join(re.escape(x) for x in {branch, branch.replace('/', '-')})
        own = rf"(?:\w+-{int(pr)}-|{re.escape(repo.split('/')[-1])}\.)?(?:{names})"
        text = re.sub(rf'(?<![\w.-]){own}(?![\w-])', '<branch>', text)
    return fingerprint(text)


def _prs(nums):
    return ', '.join(f'#{n}' for n in sorted(int(x) for x in nums))


def wake_text(repo, prs, waiting, count, error):
    others = set(waiting) - set(prs)
    return (f"Worker starts fail in {repo}: no worker runs for {_prs(prs)} ({count} failed start(s) in a row)."
            + (f" Other PRs that wait for a worker start: {_prs(others)}." if others else '')
            + f" The swarm tries again on each pass, but a person or bot must fix the cause. Error: {error}")[:4000]


def failed(repo, pr, branch, error, wake=None, now=time.time):
    """A worker start of repo#pr failed with error (the text). Wakes swarmbot when its cause is
    due. Returns a note for the log. Never raises: the caller reports the failed start itself."""
    try:
        return _failed(repo, str(int(pr)), branch or '', str(error), wake, now)
    except Exception as e:
        print(f"start-fail alert for {repo}#{pr} not sent: {type(e).__name__}: {e}", file=sys.stderr)
        return f"alert not sent: {type(e).__name__}: {str(e)[:160]}"


def _failed(repo, pr, branch, error, wake, now):
    from . import slots, stall
    key = cause_key(repo, pr, branch, error)
    with update() as d:
        unstarted = slots.load()['unstarted']  # read now: the PR may have closed or started meanwhile
        r = d.setdefault(repo, {})
        counts, causes = r.setdefault('counts', {}), r.setdefault('causes', {})
        for n in [n for n in counts if n not in unstarted]:
            del counts[n]
        for k in list(causes):  # a PR that waits for no start any more is not affected
            causes[k]['prs'] = {n: at for n, at in causes[k]['prs'].items() if n in unstarted}
            if not causes[k]['prs']:
                del causes[k]
        rec = unstarted.get(pr)
        if rec is None:
            return f"#{pr} waits for no worker start now: not counted"
        if rec.get('brief_pane'):  # only the brief line was not sent
            return f"#{pr}: not a failed start: its Claude runs"
        t = now()
        count = counts[pr] = int(counts.get(pr) or 0) + 1
        c = causes.setdefault(key, {'prs': {}})
        c['prs'][pr] = t
        if not is_worktree_error(error) and count < FAIL_N:
            return f"{count} failed start(s) in a row: a wake at {FAIL_N}"
        if c.get('told') and t - float(c['told']) < REMIND:
            return 'swarmbot was told already'
        if c.get('claim') and t - float(c['claim']) < CLAIM_MAX:
            return 'another process tells swarmbot now'
        c['claim'] = t
        waiting = [n for n, x in unstarted.items() if not x.get('brief_pane')]
        text = wake_text(repo, c['prs'], waiting, count, error)
    ok = False
    try:  # outside the lock: the POST and its retries are slow
        # stall.wake_now waits for the answer: a spool process ends before a queued POST is sent
        ok = (wake or stall.wake_now)(text, f"start-fail:{repo}:{key}", pr=int(pr), kind='start-fail', now=t,
                                      repo=repo)
    finally:
        with update() as d:
            c = ((d.get(repo) or {}).get('causes') or {}).get(key)
            if c and c.get('claim') == t:  # a start that worked meanwhile cleared the cause: leave it cleared
                del c['claim']
                if ok:
                    c['told'] = t
    return 'woke swarmbot' if ok else 'the swarmbot wake failed: the next failed start tries again'


def started(repo, pr):
    """A worker of repo#pr runs: its count and each cause it was in are cleared, so the next
    failure wakes again. Never raises."""
    try:
        pr = str(int(pr))
        if repo not in load():
            return
        with update() as d:
            r = d.get(repo) or {}
            (r.get('counts') or {}).pop(pr, None)
            causes = r.get('causes') or {}
            for k in [k for k, c in causes.items() if pr in c['prs']]:
                del causes[k]
    except Exception as e:
        print(f"start-fail state of {repo}#{pr} not cleared: {type(e).__name__}: {e}", file=sys.stderr)
