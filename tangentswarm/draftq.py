"""Pending draft conversions after a GitHub rate limit (tangentswarm #452).

On 2026-12-08 a move of platform #657 into In Progress could not make the PR a draft:
`gh pr ready --undo` failed on GitHub's secondary GraphQL limit three times in a row. board.make_draft
only logged the failure, and the PR stayed ready in In Progress for 30 minutes, until the next
sweep. Now a conversion that fails on a rate limit is kept here and tried again once the limit
clears:

  hold       board._draft writes {repo, n, at, due, tries, token} under the key "repo#n"
             (gqlmeter.retry_at: the reset, or SECONDARY_WAIT s for a burst limit). A second
             hold of the same PR keeps its first time and counts one more try.
  retry_due  the swarm-promoted daemon, at most every EVERY s: for each due entry it reads the
             PR and its card again first (board.pr_card). A closed PR, a draft, or a card that
             left In Progress, Needs Input and Blocked drops the entry: nothing to do. Else
             board.make_draft runs again. A success drops the entry (board._draft does it); a
             new rate limit holds it again. Given up MAX_AGE s after the first hold: the sweep
             is the backstop. tangentswarm #486: after a conversion the card is read once more.
             A card that left those columns while the conversion ran (a push handoff moved it to
             Auto Review: #480 became a draft in Auto Review at 23:31:07 UTC, one second before
             the handoff's move) gets its PR marked ready again (gh pr ready), so no draft is
             left in a column that holds ready PRs.

Every read-modify-write of the file holds lock() (an flock) and writes atomically. An entry is
dropped only with the token that was read, so a newer hold made during a retry is kept.
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

PENDING = Path(os.environ.get('SWARM_DRAFT_PENDING',
                              str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'draft-pending.json')))
EVERY = 15  # s between two retry passes of the daemon
MAX_AGE = int(os.environ.get('SWARM_DRAFT_HOLD_MAX', '14400'))  # s after the first hold


@contextmanager
def lock(block=True, name='.lock'):
    """The file lock (name '.lock'), or the pass lock (name '.pass': one retry pass at a time)."""
    PENDING.parent.mkdir(parents=True, exist_ok=True)
    with open(PENDING.with_name(PENDING.name + name), 'a') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load():
    try:
        d = json.loads(PENDING.read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _save(d):
    tmp = PENDING.with_name(f'.{PENDING.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, sort_keys=True))
    os.replace(tmp, PENDING)


def key(repo, n):
    return f"{repo}#{int(n)}"


def hold(repo, n, due, why='', now=time.time, action='draft', keep=False):
    """Keep (or keep again) the draft conversion of PR repo#n, due at epoch due. action 'ready'
    (tangentswarm #486, Codex on PR #489): instead a `gh pr ready` that undoes a conversion whose
    card left the draft columns meanwhile (undo_if_moved) and failed. keep: an entry that is there
    already stays as it is (read under the same lock)."""
    with lock():
        d = load()
        k = key(repo, n)
        old = d.get(k) or {}
        if keep and old:
            return old
        d[k] = dict(repo=repo, n=int(n), at=old['at'] if old.get('at') is not None else now(), due=due, tries=int(old.get('tries') or 0) + 1,
                    why=str(why)[:200], token=time.time_ns(), action=action)
        _save(d)
    return d[k]


def token(repo, n):
    """The token of the entry of PR repo#n now, or None when there is none. Read it before an
    action, and give it to drop() after: a hold made meanwhile has a new token and stays."""
    return (load().get(key(repo, n)) or {}).get('token')


def drop(repo, n, token):
    """Forget PR repo#n, only while its entry still has token (the one read before the
    action). Codex on PR #457: never an unconditional drop, so a newer hold made by another
    process during the action is kept."""
    if token is None:
        return False
    with lock():
        d = load()
        e = d.get(key(repo, n))
        if e is None or e.get('token') != token:
            return False
        del d[key(repo, n)]
        _save(d)
        return True


def pending():
    return bool(load()) if PENDING.exists() else False


def retry_due(card, draft, now=time.time, out=print, ready=None):
    """Run each due conversion again (see the module text). card(repo, n): board.pr_card's
    dict or None; draft(repo, n): board.make_draft; ready(repo, n): `gh pr ready` (default
    mark_ready). Returns [(key, outcome)]."""
    with lock(block=False, name='.pass') as got:  # one pass at a time; hold() takes the file lock
        return _retry_due(card, draft, now, out, ready or mark_ready) if got else []


def mark_ready(repo, n):
    from . import tick
    tick.sh(['gh', 'pr', 'ready', str(int(n)), '-R', repo], check=True)


def undo_if_moved(repo, n, card, ready, out, keep=False):
    """tangentswarm #486: PR repo#n was just made a draft. Read its card again; when it left
    board.DRAFT_COLS meanwhile (open, a draft, in another column), mark it ready again. Returns
    'draft' (it stays a draft: still in a draft column, or the read failed) or 'readied'.
    Codex on PR #879: a failed read is kept as a 'ready' entry too, and retry_due reads the card
    again: it marks the PR ready, or drops the entry when that is not needed. keep: the
    conversion may have failed and be held itself; that entry is not replaced then."""
    from . import board, gqlmeter
    k = key(repo, n)
    try:
        now_ = card(repo, n)
    except Exception as err:
        due = gqlmeter.retry_at(err) if gqlmeter.limited(err) else time.time() + gqlmeter.SECONDARY_WAIT
        hold(repo, n, due, why=str(err), action='ready', keep=keep)
        out(f"draft retry: {k}: the read after the conversion failed: {type(err).__name__}: {str(err)[:120]}: kept")
        return 'draft'
    if not now_ or now_.get('state') != 'OPEN' or not now_.get('draft') or not now_.get('item') \
            or now_.get('col') in board.DRAFT_COLS:
        return 'draft'
    try:
        ready(repo, n)
    except Exception as err:
        # Codex on PR #489: kept as a 'ready' entry, tried again until it works or is not needed
        due = gqlmeter.retry_at(err) if gqlmeter.limited(err) else time.time() + gqlmeter.SECONDARY_WAIT
        hold(repo, n, due, why=str(err), action='ready')
        out(f"draft retry: {k}: its card moved to {now_.get('col')} during the conversion, "
            f"and gh pr ready failed: {type(err).__name__}: {str(err)[:120]}: kept")
        return 'draft'
    out(f"draft retry: READY {k}: its card moved to {now_.get('col')} during the conversion: ready again")
    return 'readied'


def _retry_due(card, draft, now, out, ready):
    from . import board, gqlmeter
    t = now()
    done = []
    for k, e in sorted(load().items()):
        if float(e.get('due') or 0) > t:
            continue
        repo, n, token = e['repo'], int(e['n']), e.get('token')
        if t - float(e['at'] if e.get('at') is not None else t) > MAX_AGE:
            drop(repo, n, token)
            out(f"draft retry: {k}: given up after {MAX_AGE}s of rate limits; the sweep fixes it")
            done.append((k, 'given up'))
            continue
        try:
            now_ = card(repo, n)  # class 1: the card or the PR may have changed since the hold
        except Exception as err:
            if gqlmeter.limited(err):
                hold(repo, n, gqlmeter.retry_at(err, now=now), why=str(err), now=now, action=e.get('action') or 'draft')
                out(f"draft retry: {k}: the read is rate-limited: kept")
                done.append((k, 'kept'))
            else:
                hold(repo, n, t + gqlmeter.SECONDARY_WAIT, why=str(err), now=now, action=e.get('action') or 'draft')
                out(f"draft retry: {k}: the read failed: {type(err).__name__}: {str(err)[:160]}: kept")
                done.append((k, 'kept'))
            continue
        if e.get('action') == 'ready':  # tangentswarm #486: a ready restore that failed
            if not now_ or now_.get('state') != 'OPEN' or not now_.get('draft') or not now_.get('item') \
                    or now_.get('col') in board.DRAFT_COLS:
                drop(repo, n, token)
                out(f"draft retry: {k}: no ready restore needed now (col {now_ and now_.get('col')}, "
                    f"draft={now_ and now_.get('draft')})")
                done.append((k, 'dropped'))
                continue
            try:
                ready(repo, n)
            except Exception as err:
                due = gqlmeter.retry_at(err, now=now) if gqlmeter.limited(err) else t + gqlmeter.SECONDARY_WAIT
                hold(repo, n, due, why=str(err), now=now, action='ready')
                out(f"draft retry: {k}: gh pr ready failed again: {type(err).__name__}: {str(err)[:120]}: kept")
                done.append((k, 'kept'))
                continue
            drop(repo, n, token)
            out(f"draft retry: READY {k}: ready again in {now_.get('col')}")
            done.append((k, 'readied'))
            continue
        if not now_ or now_.get('state') != 'OPEN' or now_.get('draft') or now_.get('col') not in board.DRAFT_COLS:
            drop(repo, n, token)
            out(f"draft retry: {k}: nothing to do now (col {now_ and now_.get('col')}, "
                f"draft={now_ and now_.get('draft')}, state={now_ and now_.get('state')})")
            done.append((k, 'dropped'))
            continue
        if draft(repo, n):
            drop(repo, n, token)
            if undo_if_moved(repo, n, card, ready, out) == 'readied':
                done.append((k, 'readied'))
                continue
            out(f"draft retry: DRAFT {k}: a draft now (in {now_['col']})")
            done.append((k, 'draft'))
            continue
        after = load().get(k)
        if after is None:  # board._draft made it a draft; a later step (the label removal) failed
            out(f"draft retry: DRAFT {k}: a draft now, but a later step failed (see the event log)")
            done.append((k, undo_if_moved(repo, n, card, ready, out)))  # Codex on PR #879: as below
            continue
        if after.get('token') == token:  # not held again by a rate limit: another error
            hold(repo, n, t + gqlmeter.SECONDARY_WAIT, why='the conversion failed (see the event log)', now=now)
        out(f"draft retry: {k}: the conversion failed again: kept")
        done.append((k, 'kept'))
    return done
