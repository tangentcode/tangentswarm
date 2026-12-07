"""tangentswarm #259: a gh rate limit is retried with a backoff, never read as "no PR" or a
failed close, and an issue close reads the REST state first. No network: fake sh calls."""
import pytest

from tangentswarm import ghretry, gqlmeter

LIMIT = 'gh: API rate limit exceeded for user ID 2150613. (HTTP 403)'
REPO = 'tangentcode/tangentswarm'


class Gh:
    """A fake sh(argv): answers is a list of str (stdout) or Exception, one per call."""

    def __init__(self, *answers):
        self.answers, self.calls, self.slept = list(answers), [], []

    def __call__(self, argv):
        self.calls.append(argv)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    def sleep(self, s):
        self.slept.append(s)


def test_a_rate_limit_is_retried_with_a_backoff_then_succeeds():
    gh = Gh(RuntimeError(LIMIT), RuntimeError(LIMIT), 'b7\n')
    assert ghretry.pr_branch(gh, 'tangentcode/platform', 759, sleep=gh.sleep) == 'b7'
    assert gh.slept == list(ghretry.BACKOFF[:2])
    assert gh.calls[0] == ['gh', 'api', 'repos/tangentcode/platform/pulls/759', '--jq', '.head.ref']


def test_a_rate_limit_that_holds_raises_and_is_never_no_pr():
    gh = Gh(*[RuntimeError(LIMIT)] * (len(ghretry.BACKOFF) + 1))
    with pytest.raises(gqlmeter.RateLimited):
        ghretry.pr_branch(gh, 'tangentcode/platform', 759, sleep=gh.sleep)
    assert len(gh.calls) == len(ghretry.BACKOFF) + 1 and gh.slept == list(ghretry.BACKOFF)


def test_only_a_404_is_no_pr_and_other_errors_are_raised():
    gh = Gh(RuntimeError('gh api repos/...: gh: Not Found (HTTP 404)'))
    assert ghretry.pr_branch(gh, 'tangentcode/platform', 1, sleep=gh.sleep) is None and gh.slept == []
    gh = Gh(RuntimeError('gh: Bad credentials (HTTP 401)'))
    with pytest.raises(RuntimeError, match='401'):
        ghretry.pr_branch(gh, 'tangentcode/platform', 1, sleep=gh.sleep)


def test_a_closed_issue_is_not_closed_again():
    gh = Gh('closed\n')
    assert ghretry.close_issue(gh, REPO, 233, sleep=gh.sleep) == 'already closed'
    assert gh.calls == [['gh', 'api', f'repos/{REPO}/issues/233', '--jq', '.state']]


def test_an_open_issue_is_closed():
    gh = Gh('open\n', '')
    assert ghretry.close_issue(gh, REPO, 233, sleep=gh.sleep) == 'closed'
    assert gh.calls[1] == ['gh', 'issue', 'close', '233', '-R', REPO, '--reason', 'completed']


def test_an_issue_closed_between_the_read_and_the_close_is_a_success():
    """Interleaving: REST said open, then "Fixes" closed it, and the close failed."""
    gh = Gh('open', RuntimeError('gh issue close...: issue already closed'), 'closed')
    assert ghretry.close_issue(gh, REPO, 233, sleep=gh.sleep) == 'already closed'


def test_a_rate_limited_close_is_retried_not_failed():
    gh = Gh('open', RuntimeError(LIMIT), '')
    assert ghretry.close_issue(gh, REPO, 233, sleep=gh.sleep) == 'closed' and gh.slept == [ghretry.BACKOFF[0]]


def test_a_rate_limited_state_read_still_tries_the_close():
    gh = Gh(*[RuntimeError(LIMIT)] * (len(ghretry.BACKOFF) + 1), '')
    assert ghretry.close_issue(gh, REPO, 233, sleep=gh.sleep) == 'closed'


def test_a_close_that_fails_on_an_open_issue_is_raised():
    gh = Gh('open', RuntimeError('gh: Resource not accessible (HTTP 403)'), 'open')
    with pytest.raises(RuntimeError, match='not accessible'):
        ghretry.close_issue(gh, REPO, 233, sleep=gh.sleep)
