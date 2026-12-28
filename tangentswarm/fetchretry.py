"""Retry a `git fetch` that lost a ref-lock race (tangentswarm #916).

On 2026-12-28 the deploy of 5ba0bcff failed: "cannot lock ref 'refs/remotes/origin/main': is at
5ba0bcff but expected f86393f2". The worktrees of one clone share .git/refs/remotes, so two
fetches of origin main at the same time race on that ref. The loser exits non-zero, although the
other fetch just moved the ref. A new fetch right after it succeeds.

  lock_race  True when the output of a failed fetch names such a race. A lock that cannot be made
             for another reason (permission, disk, a branch name that is a directory) is not one.
  retry      run a fetch, and run it again after each WAITS delay while it fails with a race.
             Any other result is returned at once. The last result is returned as it is, so
             the caller handles a lasting failure as before.
"""
import re
import time

WAITS = (0.5, 2)  # seconds before the second and the third try

_RACE = re.compile(r"cannot lock ref|unable to create '[^']*\.lock'|incorrect old value provided", re.I)
_LASTING = re.compile(r"; cannot create '|permission denied|read-only file system|no space left|quota exceeded", re.I)


def lock_race(text):
    return any(_RACE.search(x) and not _LASTING.search(x) for x in (text or '').splitlines())


def retry(fetch, failure, sleep=None, waits=None):
    """The result of fetch(). failure(result) is its error text, or '' / None when it succeeded."""
    for wait in WAITS if waits is None else waits:
        r = fetch()
        if not lock_race(failure(r)):
            return r
        (sleep or time.sleep)(wait)
    return fetch()


def process(fetch, sleep=None):
    """retry() for a fetch() that returns a CompletedProcess with its output captured."""
    def failure(r):
        return '\n'.join(getattr(r, k, None) or '' for k in ('stderr', 'stdout')) if r.returncode else ''
    return retry(fetch, failure, sleep)
