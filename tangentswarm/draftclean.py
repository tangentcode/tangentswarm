"""A Codex-clean result on a draft is not final (tangentswarm #486).

After a rework round a Project 6 PR is a draft in In Progress. A worker that pushes, posts
"@codex review" itself and ends its turn makes no done report, so nothing marked the PR ready
again: #480, #482, #484 and #485 stayed drafts after Codex was clean on their heads. Now
swarm-webhook runs the done report's hold steps for such a PR (p6merge.ready_draft): gh pr
ready, one Codex ask, the card to Auto Review, the worker parked.

The hand fix of 2026-12-10 showed that the Codex review of the ready PR can still find
something (#485: a P1 on the same head that a draft-time ask had cleared). So the clean result
of the draft does not count: right before `gh pr ready`, ready_draft marks the PR and head here,
and until Codex posts a result for that head after that time, the MinBot check
(advance.minbot_check) and the Project 6 merge check (p6merge.problems) say it waits for Codex.
A result (result_after) is a Codex review of the head, a clean receipt that names the head or a
completed review-state summary of the head, posted after the mark. Codex on PR #489: a late
review of an older head or a "Something went wrong" reply is no result.

While the wait is open, every codexrounds.ask of the head asks again even though the draft-time
result answered it (wants_ask). The swarm-promoted daemon retries the ask (retry_asks, at most
every EVERY s; Codex on PR #489: a failed post-ready ask must not leave a parked PR waiting for a
review nobody asked for). codexrounds.ask itself skips an ask of the head that is still pending.
A mark whose PR closed, got a new head or got its result is dropped there.

  mark      {repo, n, head, at, token} under the key "repo#n" (one mark per PR: a new mark
            replaces the old one)
  unmark    drops the mark, only while it still has the token read (a failed `gh pr ready`
            takes its own mark off; a newer mark stays)
  problem   the reason a codex_details or p6merge read of the marked head still waits, or None

Every read-modify-write holds lock() (an flock) and writes atomically. Keys name the repo
(tangentswarm and methodology have the same PR numbers).
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

PATH = Path(os.environ.get('SWARM_DRAFT_CLEAN',
                           str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'draft-clean.json')))
MAX_AGE = 14 * 86400  # s: an older mark is dropped on the next write (its PR is long gone)
EVERY = 60  # s between two ask-retry passes of the daemon


@contextmanager
def lock():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PATH.with_name(PATH.name + '.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load():
    try:
        d = json.loads(PATH.read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _save(d):
    tmp = PATH.with_name(f'.{PATH.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, sort_keys=True))
    os.replace(tmp, PATH)


def key(repo, n):
    return f"{repo}#{int(n)}"


def mark(repo, n, head, now=time.time):
    """Mark PR repo#n at head as readied after a draft-time Codex result. Returns the token."""
    t = now()
    with lock():
        d = {k: e for k, e in load().items() if t - float((e or {}).get('at') or 0) <= MAX_AGE}
        tok = time.time_ns()
        d[key(repo, n)] = dict(repo=repo, n=int(n), head=head, at=t, token=tok)
        _save(d)
    return tok


def unmark(repo, n, token):
    """Drop the mark of repo#n while it still has token. True when it was dropped."""
    with lock():
        d = load()
        e = d.get(key(repo, n))
        if e is None or e.get('token') != token:
            return False
        del d[key(repo, n)]
        _save(d)
        return True


def get(repo, n):
    return load().get(key(repo, n))


def drop(repo, n, token):
    """unmark under its old name (the daemon pass)."""
    return unmark(repo, n, token)


def _ts(iso):
    from . import codexrounds
    return codexrounds._ts(iso)


def result_after(pr, head, t):
    """True when Codex posted a result for head after time t: a review of the head, a clean
    receipt naming the head, or a completed review-state summary of the head. Codex on PR
    #489: a reply on another head or an error reply is not one."""
    from . import advance, codexsummary
    for r in (pr.get('reviews') or {}).get('nodes') or []:
        if advance._codex(r) and (r.get('commit') or {}).get('oid') == head and (_ts(r.get('submittedAt')) or 0) > t:
            return True
    for c in (pr.get('comments') or {}).get('nodes') or []:
        if not advance._codex(c) or (_ts(c.get('createdAt')) or 0) <= t:
            continue
        body = c.get('body') or ''
        if advance._receipt(body, head):
            return True
        st = codexsummary.state(body)
        if st and st.get('commit_sha') == head and st.get('status') == 'completed':
            return True
    return False


def problem(pr, repo, n=None):
    """Why Codex on PR pr (a read with its head, Codex comments with createdAt and reviews with
    submittedAt) of repo is not final yet, or None. Only a mark of this repo, PR and head
    counts; a Codex result for the head after the mark's time (result_after) ends the wait."""
    n = pr.get('number') if n is None else n
    head = pr.get('headRefOid') or ''
    if not repo or n is None or not head:
        return None
    e = get(repo, n)
    if not e or e.get('head') != head:
        return None
    if result_after(pr, head, float(e.get('at') or 0)):
        return None
    return (f"Codex has not reviewed {head[:8]} since it was marked ready "
            "(a clean result on the draft is not final, tangentswarm #486)")


def wants_ask(full, repo, n):
    """True when an ask of full's head must go out although Codex answered it (the wait is open)."""
    try:
        return problem(full, repo, n) is not None
    except OSError:
        return False


def retry_asks(read, ask, out=print):
    """One daemon pass (see the module text). read(repo, n): advance.codex_details; ask(repo, n,
    head, full): codexrounds.ask. Returns [(key, outcome)]."""
    done = []
    for k, e in sorted(load().items()):
        repo, n, head, tok = e.get('repo'), int(e.get('n') or 0), e.get('head') or '', e.get('token')
        try:
            full = read(repo, n)
        except Exception as err:
            out(f"ready ask retry: {k}: the read failed: {type(err).__name__}: {str(err)[:120]}")
            done.append((k, 'kept'))
            continue
        if (full.get('state') or 'OPEN') != 'OPEN' or (full.get('headRefOid') or '') != head \
                or problem(full, repo, n) is None:
            drop(repo, n, tok)
            done.append((k, 'dropped'))
            continue
        try:
            res = ask(repo, n, head, full)
        except Exception as err:
            out(f"ready ask retry: {k}: the ask failed: {type(err).__name__}: {str(err)[:120]}")
            done.append((k, 'kept'))
            continue
        if res.get('posted'):
            out(f'ready ask retry: {k}: posted "@codex review" for {head[:8]}')
        done.append((k, res.get('kind') or 'skip'))
    return done
