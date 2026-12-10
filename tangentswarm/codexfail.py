"""The PRs whose Codex review failed and that wait for a new ask (tangentswarm #490).

codexrounds.ask() notes a PR and head here when Codex's summary of the head says the review
failed ("We couldn't complete this review") and the retries are not used up. A failure is
often seen only once (the webhook of the edited summary comment), and the first retry must
wait for its backoff. Codex on PR #491: so the swarm-promoted daemon runs retry() every EVERY
s, on every board (a platform PR has no periodic Auto Review check of its own). It reads the
PR and its card again and calls codexrounds.ask again (retry_only): the ask itself keeps the
retry limit, the backoff and the Needs Input at the end.

A note is dropped when the PR is closed or has a new head, when no Codex summary of the head
says failed any more (Codex reviewed it after all), when the card is in a column where work
stopped (Done, Canceled, Blocked, Needs Input), when the Needs Input was sent, or after
MAX_AGE. Every read-modify-write holds lock() (an flock) and writes atomically. Keys name the
repo (tangentswarm and methodology have the same PR numbers).
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager

EVERY = 60  # s between two retry passes of the daemon
MAX_AGE = 2 * 86400  # s: an older note is dropped


def path():
    from . import tick
    return tick.STATE_DIR / 'codex-failed.json'


@contextmanager
def lock():
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + '.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load():
    try:
        d = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _save(d):
    p = path()
    tmp = p.with_name(f'.{p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, sort_keys=True))
    os.replace(tmp, p)


def key(repo, n):
    return f"{repo}#{int(n)}"


def note(repo, n, head, now=None):
    """Note PR repo#n at head as waiting for a retry after a failed review. Never raises."""
    t = time.time() if now is None else now
    try:
        with lock():
            d = {k: e for k, e in load().items() if t - float((e or {}).get('at') or 0) <= MAX_AGE}
            e = d.get(key(repo, n))
            if not e or e.get('head') != head:
                d[key(repo, n)] = dict(repo=repo, n=int(n), head=head, at=t)
                _save(d)
    except OSError:
        pass


def drop(repo, n, head):
    """Drop the note of repo#n while it still names head (a newer head's note stays)."""
    try:
        with lock():
            d = load()
            e = d.get(key(repo, n))
            if e is None or e.get('head') != head:
                return False
            del d[key(repo, n)]
            _save(d)
            return True
    except OSError:
        return False


def retry(read, card, ask, out=print, now=None):
    """One daemon pass. read(repo, n): advance.codex_details; card(repo, n): board.pr_card;
    ask(repo, n, head, full, card): codexrounds.ask with retry_only. Returns [(key, outcome)]."""
    from . import board, codexrounds
    now = time.time() if now is None else now
    done = []
    for k, e in sorted(load().items()):
        repo, n, head = e.get('repo'), int(e.get('n') or 0), e.get('head') or ''
        if now - float(e.get('at') or 0) > MAX_AGE:
            drop(repo, n, head)
            done.append((k, 'dropped'))
            continue
        try:
            full = read(repo, n)
            c = card(repo, n)
        except Exception as err:
            out(f"codex failed retry: {k}: the read failed: {type(err).__name__}: {str(err)[:120]}")
            done.append((k, 'kept'))
            continue
        if (full.get('state') or 'OPEN') != 'OPEN' or (full.get('headRefOid') or '') != head \
                or codexrounds.failed_after(full, None) is None or not c or c.get('head') != head \
                or c.get('col') in (board.DONE, board.CANCELED, board.BLOCKED, board.NEEDS_INPUT):
            drop(repo, n, head)
            done.append((k, 'dropped'))
            continue
        try:
            res = ask(repo, n, head, full, c)
        except Exception as err:
            out(f"codex failed retry: {k}: the ask failed: {type(err).__name__}: {str(err)[:120]}")
            done.append((k, 'kept'))
            continue
        if res.get('posted'):
            out(f'codex failed retry: {k}: posted "@codex review" for {head[:8]} ({res.get("why")})')
        elif res.get('gave_up'):
            out(f"codex failed retry: {k}: {res.get('why')}")
        done.append((k, res.get('kind') or 'skip'))
    return done
