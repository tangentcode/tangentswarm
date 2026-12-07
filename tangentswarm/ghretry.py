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

sh(argv) is a tick.sh-like call: it gives stdout and raises on a non-zero exit, with the
error text in the exception.
"""
import time

from . import gqlmeter

BACKOFF = (2, 8, 30)  # seconds between tries on a rate-limit error


def _limited(e):
    return isinstance(e, gqlmeter.RateLimited) or gqlmeter.is_rate_limit(str(e))


def retry(fn, sleep=time.sleep, backoff=BACKOFF):
    """fn() with a backoff on rate-limit errors. Other errors are raised at once."""
    for wait in (*backoff, None):
        try:
            return fn()
        except Exception as e:
            if not _limited(e):
                raise
            if wait is None:
                if isinstance(e, gqlmeter.RateLimited):
                    raise
                raise gqlmeter.RateLimited(
                    f"GitHub rate limit after {len(backoff) + 1} tries: {str(e)[:160]}",
                    getattr(e, 'reset', None)) from e
            sleep(wait)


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
