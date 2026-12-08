"""gh reads and writes that a rate limit must not turn into a wrong answer (tangentswarm #259).

On 2026-12-07 a relay for platform PR #759 was refused with "not in the registry and gh has
no PR #759" while GraphQL was rate-limited: swarm_parking's Host.pr_branch read the PR with
`gh pr view` (GraphQL) and gave None for any error. The merged handler of tangentswarm #233
also failed its `gh issue close` on an issue that "Fixes" had closed already.

  retry        run one gh call; a rate-limit error is tried again after each BACKOFF delay.
               Still limited after the last try: gqlmeter.RateLimited, never a plain answer.
  pr_branch    the head branch of a PR through REST (no GraphQL points). None only when
               GitHub says 404; a rate limit raises RateLimited.
  issue_closed True when REST says the issue is closed.
  close_issue  REST state first: a closed issue is not closed again. A close that fails but
               leaves the issue closed counts as closed.

tangentswarm #284: on 2026-12-07 GitHub's secondary GraphQL limit failed the ready-for-review
handoff of #175 (gh pr ready, gh pr comment and gh pr view all failed; REST kept working).

  comment      post a PR or issue comment through REST (gh pr comment is GraphQL), with the
               backoff. The handoff's "@codex review" goes through it.
  is_draft     the draft state of a PR through REST.
  mark_ready   gh pr ready with the backoff (REST cannot clear the draft flag). After each
               rate-limit error REST says whether the PR is ready by now; ready is a success.
  still        (Codex on PR #329) every retry first rechecks its prerequisites (the card
               column, the PR head); a change raises Stale and the call is not retried.

sh(argv) is a tick.sh-like call: it gives stdout and raises on a non-zero exit, with the
error text in the exception.
"""
import time

from . import gqlmeter

BACKOFF = (2, 8, 30)  # seconds between tries on a rate-limit error


def _limited(e):
    return isinstance(e, gqlmeter.RateLimited) or gqlmeter.is_rate_limit(str(e))


class Stale(RuntimeError):
    """The state a retried call depends on changed during the backoff (Codex on PR #329): the
    call is not tried again, so it never overwrites a newer card move, draft or head."""


def retry(fn, sleep=time.sleep, backoff=BACKOFF, still=None):
    """fn() with a backoff on rate-limit errors. Other errors are raised at once.

    still (tangentswarm #284, Codex on PR #329): called after each backoff delay, before fn()
    is tried again. False: the call's prerequisites changed meanwhile (the card moved, the
    head changed): Stale is raised and fn() is not tried again. A rate-limited still() is no
    answer: the next delay is waited, as for fn()."""
    waits = list(backoff)
    while True:
        try:
            return fn()
        except Exception as e:
            if not _limited(e):
                raise
            last = e
        while True:
            if not waits:
                if isinstance(last, gqlmeter.RateLimited):
                    raise last
                raise gqlmeter.RateLimited(
                    f"GitHub rate limit after {len(backoff) + 1} tries: {str(last)[:160]}",
                    getattr(last, 'reset', None)) from last
            sleep(waits.pop(0))
            if still is None:
                break
            try:
                ok = still()
            except Exception as e:
                if not _limited(e):
                    raise
                last = e
                continue
            if not ok:
                # no GitHub error text in the message: a Stale is not a rate limit, so the
                # webhook does not hold it for a replay (tangentswarm #308, gqlmeter.limited)
                raise Stale("the card or the PR changed during the backoff after a GitHub limit: not tried again")
            break


def _text(out):
    """stdout of a sh() result: a string, or a CompletedProcess (tick.sh without capture)."""
    out = getattr(out, 'stdout', out)
    return out if isinstance(out, str) else ''


def comment_argv(repo, n, body):
    """The REST call that posts body on PR or issue repo#n (-f: the body is sent as is, so a
    leading "@" is text, not a file name)."""
    return ['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{n}/comments', '-f', f'body={body}',
            '--jq', '.html_url']


def comment_body(argv):
    """The body of a comment call (comment_argv, or gh pr/issue comment --body), else None."""
    argv = [str(a) for a in argv]
    if argv[:4] == ['gh', 'api', '-X', 'POST'] and len(argv) > 4 and argv[4].endswith('/comments'):
        return next((a[len('body='):] for a in argv[5:] if a.startswith('body=')), None)
    if argv[:1] == ['gh'] and argv[2:3] == ['comment'] and '--body' in argv[:-1]:
        return argv[argv.index('--body') + 1]
    return None


def comment(sh, repo, n, body, sleep=time.sleep, backoff=BACKOFF, still=None):
    """Post body on PR or issue repo#n through REST, with the backoff on a rate limit.
    GitHub refuses a rate-limited write before it makes the comment, so a retry does not post
    it twice. Raises RateLimited when the limit holds after the backoff, and Stale when
    still() says no before a retry."""
    return retry(lambda: sh(comment_argv(repo, n, body)), sleep, backoff, still)


def is_draft(sh, repo, n, sleep=time.sleep, backoff=BACKOFF):
    """True or False: the draft state of PR repo#n through REST. None when the answer is
    not a boolean."""
    out = _text(retry(lambda: sh(['gh', 'api', f'repos/{repo}/pulls/{n}', '--jq', '.draft']), sleep, backoff))
    return {'true': True, 'false': False}.get(out.strip())


def pr_head(sh, repo, n):
    """(state, head sha) of PR repo#n through REST, one try: ('open', 'abc...')."""
    out = _text(sh(['gh', 'api', f'repos/{repo}/pulls/{n}', '--jq', '.state + " " + .head.sha'])).split()
    return (out[0], out[1]) if len(out) == 2 else (None, None)


def mark_ready(sh, repo, n, sleep=time.sleep, backoff=BACKOFF, still=None):
    """Mark PR repo#n ready for review. 'ready', or 'already ready' when a rate-limited
    gh pr ready finds through REST that the PR is no longer a draft (an earlier try or another
    process did it). REST has no way to clear the draft flag, so gh pr ready (GraphQL) is
    tried again after each backoff delay, and only while still() says yes (a card moved back
    to In Progress is a draft again on purpose: Stale). Raises RateLimited when the limit
    holds after the backoff, and other errors as they are."""
    def attempt():
        try:
            sh(['gh', 'pr', 'ready', str(n), '-R', repo])
            return 'ready'
        except Exception as e:
            if _limited(e):
                try:
                    if is_draft(sh, repo, n, sleep, ()) is False:  # one REST read, no own backoff
                        return 'already ready'
                except Exception:
                    pass
            raise
    return retry(attempt, sleep, backoff, still)


def not_found(e):
    s = str(e)
    return 'HTTP 404' in s or 'Not Found' in s


def pr_branch(sh, repo, n, sleep=time.sleep, backoff=BACKOFF):
    """The head branch of PR repo#n, through REST. None when GitHub says it has no such PR.
    Raises RateLimited when the limit holds after the backoff, and other errors as they are."""
    try:
        out = retry(lambda: sh(['gh', 'api', f'repos/{repo}/pulls/{n}', '--jq', '.head.ref']), sleep, backoff)
    except gqlmeter.RateLimited:
        raise
    except Exception as e:
        if not_found(e):
            return None
        raise
    return (out or '').strip() or None


def issue_closed(sh, repo, n, sleep=time.sleep, backoff=BACKOFF):
    """True when REST says issue repo#n is closed."""
    out = retry(lambda: sh(['gh', 'api', f'repos/{repo}/issues/{n}', '--jq', '.state']), sleep, backoff)
    return (out or '').strip() == 'closed'


def close_issue(sh, repo, n, sleep=time.sleep, backoff=BACKOFF):
    """Close issue repo#n as completed. 'already closed' or 'closed'. The REST state is read
    first; a failed read does not stop the close. A failed close is checked against the REST
    state again: closed by now ("Fixes" on the merge) is a success, else the error is raised."""
    try:
        if issue_closed(sh, repo, n, sleep, backoff):
            return 'already closed'
    except Exception:
        pass
    try:
        retry(lambda: sh(['gh', 'issue', 'close', str(n), '-R', repo, '--reason', 'completed']), sleep, backoff)
    except Exception:
        try:
            closed = issue_closed(sh, repo, n, sleep, backoff)
        except Exception:
            closed = False
        if closed:
            return 'already closed'
        raise
    return 'closed'
