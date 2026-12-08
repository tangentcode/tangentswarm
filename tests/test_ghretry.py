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


# -- tangentswarm #284: the ready-for-review handoff under a GraphQL burst limit -------------

def test_a_comment_goes_through_rest_and_a_rate_limit_is_retried():
    gh = Gh(RuntimeError(LIMIT), 'https://github.com/x/y/pull/7#issuecomment-1\n')
    ghretry.comment(gh, REPO, 7, '@codex review', sleep=gh.sleep)
    assert gh.calls == [ghretry.comment_argv(REPO, 7, '@codex review')] * 2 and gh.slept == [ghretry.BACKOFF[0]]
    assert gh.calls[0][:5] == ['gh', 'api', '-X', 'POST', f'repos/{REPO}/issues/7/comments']
    assert ghretry.comment_body(gh.calls[0]) == '@codex review'


def test_a_comment_whose_rate_limit_holds_raises_rate_limited():
    gh = Gh(*[RuntimeError(LIMIT)] * (len(ghretry.BACKOFF) + 1))
    with pytest.raises(gqlmeter.RateLimited):
        ghretry.comment(gh, REPO, 7, '@codex review', sleep=gh.sleep)
    assert gh.slept == list(ghretry.BACKOFF)


def test_comment_body_reads_both_forms_and_nothing_else():
    assert ghretry.comment_body(ghretry.comment_argv(REPO, 7, 'hi there')) == 'hi there'
    assert ghretry.comment_body(['gh', 'pr', 'comment', '7', '-R', REPO, '--body', 'x']) == 'x'
    assert ghretry.comment_body(['gh', 'pr', 'ready', '7', '-R', REPO]) is None
    assert ghretry.comment_body(['gh', 'api', f'repos/{REPO}/pulls/7', '--jq', '.draft']) is None


def test_mark_ready_retries_a_rate_limit_until_it_succeeds():
    ready = ['gh', 'pr', 'ready', '7', '-R', REPO]
    draft = ['gh', 'api', f'repos/{REPO}/pulls/7', '--jq', '.draft']
    gh = Gh(RuntimeError(LIMIT), 'true\n', '')
    assert ghretry.mark_ready(gh, REPO, 7, sleep=gh.sleep) == 'ready'
    assert gh.calls == [ready, draft, ready] and gh.slept == [ghretry.BACKOFF[0]]


def test_mark_ready_takes_a_pr_made_ready_meanwhile_as_done():
    """Interleaving (class 1, 5): gh pr ready is rate-limited, but another process (or a try
    whose answer was lost) made the PR ready. REST says so: no second gh pr ready, no wait."""
    gh = Gh(RuntimeError(LIMIT), 'false\n')
    assert ghretry.mark_ready(gh, REPO, 7, sleep=gh.sleep) == 'already ready'
    assert len(gh.calls) == 2 and gh.slept == []


def test_mark_ready_whose_rate_limit_holds_raises_and_never_says_ready():
    gh = Gh(*[RuntimeError(LIMIT), RuntimeError(LIMIT)] * (len(ghretry.BACKOFF) + 1))
    with pytest.raises(gqlmeter.RateLimited):
        ghretry.mark_ready(gh, REPO, 7, sleep=gh.sleep)
    assert gh.slept == list(ghretry.BACKOFF)


def test_mark_ready_raises_another_error_at_once():
    gh = Gh(RuntimeError('gh: Resource not accessible (HTTP 403)'))
    with pytest.raises(RuntimeError, match='not accessible'):
        ghretry.mark_ready(gh, REPO, 7, sleep=gh.sleep)
    assert len(gh.calls) == 1 and gh.slept == []


def test_a_handoff_card_move_retries_a_rate_limit_and_logs_one_row():
    from tangentswarm import board, eventdb
    g = {'project_id': lambda: 'P', 'STATUS_FIELD': 'F'}
    gh = Gh(RuntimeError(LIMIT), '')
    board.move_card(g, 'I7', board.AUTO_REVIEW, gh, n=7, sleep=gh.sleep)
    assert len(gh.calls) == 2 and gh.slept == [ghretry.BACKOFF[0]]
    rows = eventdb.store().rows("stage='event' AND event='move'")
    assert len(rows) == 1 and not rows[0]['error']


def test_a_card_move_without_sleep_goes_through_cardmove_retry():
    """tangentswarm #299 (after #284): a move with no sleep is no longer tried only once. It
    goes through cardmove.retry: the column is read after the limit, read again after the short
    wait, and the move is tried one more time. Still limited: a RateLimited, which the webhook
    holds for a replay (#308)."""
    import json
    from tangentswarm import board, cardmove
    g = {'project_id': lambda: 'P', 'STATUS_FIELD': 'F'}
    col = json.dumps({'data': {'node': {'fieldValueByName': {'name': board.IN_PROGRESS}}}})
    gh = Gh(RuntimeError(LIMIT), col, col, RuntimeError(LIMIT))
    with pytest.raises(gqlmeter.RateLimited):
        board.move_card(g, 'I7', board.AUTO_REVIEW, gh, n=7)
    edits = [c for c in gh.calls if c[:3] == ['gh', 'project', 'item-edit']]
    assert len(edits) == 2 and len(gh.calls) == 4 and board.MOVE_SLEPT == [cardmove.DAEMON_WAIT]


def test_retry_stops_with_stale_when_still_says_no():
    gh = Gh(RuntimeError(LIMIT), '')
    with pytest.raises(ghretry.Stale):
        ghretry.retry(lambda: gh(['x']), gh.sleep, still=lambda: False)
    assert len(gh.calls) == 1 and gh.slept == [ghretry.BACKOFF[0]]


def test_a_rate_limited_recheck_waits_again_and_does_not_count_as_a_change():
    gh = Gh(RuntimeError(LIMIT), 'ok')
    checks = [RuntimeError(LIMIT), True]

    def still():
        c = checks.pop(0)
        if isinstance(c, Exception):
            raise c
        return c
    assert ghretry.retry(lambda: gh(['x']), gh.sleep, still=still) == 'ok'
    assert gh.slept == list(ghretry.BACKOFF[:2]) and len(gh.calls) == 2


def test_a_card_move_is_not_retried_when_the_card_left_its_column():
    from tangentswarm import board
    g = {'project_id': lambda: 'P', 'STATUS_FIELD': 'F',
         'gql': lambda q, **v: {'node': {'fieldValueByName': {'name': 'Parked', 'optionId': board.OPTION[board.BLOCKED]}}}}
    gh = Gh(RuntimeError(LIMIT), '')
    with pytest.raises(ghretry.Stale):
        board.move_card(g, 'I7', board.AUTO_REVIEW, gh, n=7, sleep=gh.sleep, expect=(board.IN_PROGRESS,))
    assert len(gh.calls) == 1
