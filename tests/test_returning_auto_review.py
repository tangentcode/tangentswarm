"""tangentswarm #625 (platform #125, 2026-12-14): a PR that comes back to Auto Review on a head
Codex already answered gets its MinBot check without manual help. Codex posts no new receipt
for that head, and the receipt is what queued the check before."""
import pytest

from tangentswarm import board, codexrounds, gatelock, ghretry, webhook as W

from test_webhook import Fake, codex_pr

HEAD = 'e' * 40
CODEX_REVIEW = ghretry.comment_argv(W.REPO, 125, '@codex review')


def move(frm, to, who=None, node='PR_x'):
    return {'action': 'edited', 'sender': who or {'login': 'tangentcode-minbot[bot]'},
            'projects_v2_item': {'content_node_id': node, 'project_node_id': board.PROJECT_ID},
            'changes': {'field_value': {'field_node_id': board.STATUS_FIELD,
                                        'from': {'id': board.OPTION[frm]} if frm else None,
                                        'to': {'id': board.OPTION[to]}}}}


def entered(ex, col, full, n=125):
    """ex runs one entered_review action for PR n; the fresh card read says col."""
    ex.full = full
    ex.pr_of = lambda node: setattr(ex, 'node_kind', 'PullRequest') or n
    ex.card_direct = lambda num, repo=None: ('ITEM', col)
    ex.run(W.Action('entered_review', 0, 'card moved', dict(node='PR_x', board=4)))


# -- ready for review (the #125 path) and every other ask_codex caller ----------------------

def test_ready_for_review_on_an_answered_head_queues_the_minbot_check_and_no_codex_ask():
    """platform #125: out of Blocked, marked ready, Codex already answered e674fade."""
    ex = Fake(col=board.IN_PROGRESS, full=dict(codex_pr(head=HEAD, clean=True), isDraft=True))
    ex.run(W.Action('handoff', 125, args={'head': HEAD}))
    assert CODEX_REVIEW not in ex.calls
    assert any('Codex already answered this head' in d for d in ex.done)
    assert ex.queued == [['--minbot', '125']]


@pytest.mark.parametrize('col', [board.HUMAN_REVIEW, board.STAGING, board.AUTO_REVIEW])
def test_a_return_to_auto_review_on_an_answered_head_queues_the_minbot_check(col):
    ex = Fake(col=col, full=dict(codex_pr(head=HEAD, clean=True), isDraft=False))
    ex.run(W.Action('handoff', 125, args={'push': True}))
    assert CODEX_REVIEW not in ex.calls and ex.queued == [['--minbot', '125']]


def test_a_head_with_no_codex_answer_gets_the_ask_and_no_minbot_check():
    ex = Fake(col=board.IN_PROGRESS, full=dict(codex_pr(head=HEAD), isDraft=False))
    ex.run(W.Action('handoff', 125, args={'push': True}))
    assert CODEX_REVIEW in ex.calls and ex.queued == []


def test_a_pending_ask_with_no_answer_queues_no_minbot_check():
    """A second delivery: the ask of the head is pending (skip), and Codex has not answered."""
    ex = Fake(col=board.IN_PROGRESS, full=dict(codex_pr(head=HEAD), isDraft=False))
    ex.run(W.Action('handoff', 125, args={'push': True}))
    ex.col = board.AUTO_REVIEW
    ex.run(W.Action('handoff', 125, args={'push': True}))
    assert ex.calls.count(CODEX_REVIEW) == 1 and ex.queued == []


def test_a_running_codex_review_of_the_head_queues_no_minbot_check(monkeypatch):
    monkeypatch.setattr(codexrounds, 'running', lambda full: True)
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(head=HEAD, clean=True), isDraft=False))
    assert ex.minbot_answered(125, HEAD, ex.full) is False and ex.queued == []


def test_a_read_of_another_head_queues_no_minbot_check():
    """Class 1/5: the answer is for the head the read shows; an ask for another head gets nothing."""
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(head=HEAD, clean=True), isDraft=False))
    assert ex.minbot_answered(125, 'f' * 40, ex.full) is False
    assert ex.minbot_answered(125, '', ex.full) is False
    assert ex.queued == []


@pytest.mark.parametrize('col', [board.BLOCKED, board.NEEDS_INPUT, board.DONE, board.CANCELED])
def test_a_card_in_a_stopped_column_gets_no_minbot_check(col):
    ex = Fake(col=col, full=dict(codex_pr(head=HEAD, clean=True), isDraft=False))
    ex.ask_codex(125, HEAD, ex.full, col=col, item='ITEM')
    assert ex.queued == []


# -- a card move into Auto Review --------------------------------------------------------

@pytest.mark.parametrize('frm', [board.BLOCKED, board.IN_PROGRESS, board.HUMAN_REVIEW, board.NEEDS_INPUT, None])
@pytest.mark.parametrize('who', [None, {'login': 'tangentstorm'}])
def test_a_move_into_auto_review_by_anyone_checks_the_answered_head(frm, who):
    acts = W.classify('projects_v2_item', move(frm, board.AUTO_REVIEW, who))
    kinds = [a.kind for a in acts]
    assert kinds.count('entered_review') == 1 and 'skip' not in kinds
    a = next(a for a in acts if a.kind == 'entered_review')
    assert a.args['node'] == 'PR_x' and a.args['board'] == board.DEFAULT.number


def test_a_move_out_of_auto_review_gets_no_check():
    for to in (board.HUMAN_REVIEW, board.IN_PROGRESS):
        assert 'entered_review' not in [a.kind for a in W.classify('projects_v2_item', move(board.AUTO_REVIEW, to))]


def test_entered_review_on_an_answered_head_queues_the_minbot_check():
    ex = Fake()
    entered(ex, board.AUTO_REVIEW, dict(codex_pr(head=HEAD, clean=True), state='OPEN'))
    assert ex.queued == [['--minbot', '125']] and CODEX_REVIEW not in ex.calls


def test_entered_review_with_no_codex_answer_leaves_it_to_the_receipt():
    ex = Fake()
    entered(ex, board.AUTO_REVIEW, dict(codex_pr(head=HEAD), state='OPEN'))
    assert ex.queued == [] and any('no Codex answer' in d for d in ex.done)


@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.HUMAN_REVIEW, board.STAGING, None])
def test_a_late_move_event_for_a_card_that_left_auto_review_queues_nothing(col):
    """Class 1/5: the card is read again; an old move event after a newer move does nothing."""
    ex = Fake()
    entered(ex, col, dict(codex_pr(head=HEAD, clean=True), state='OPEN'))
    assert ex.queued == []


@pytest.mark.parametrize('state', ['MERGED', 'CLOSED'])
def test_entered_review_of_a_closed_pr_queues_nothing(state):
    ex = Fake()
    entered(ex, board.AUTO_REVIEW, dict(codex_pr(head=HEAD, clean=True), state=state))
    assert ex.queued == []


def test_entered_review_of_an_issue_card_queues_nothing():
    ex = Fake()
    ex.pr_of = lambda node: setattr(ex, 'node_kind', 'Issue') or 125
    ex.run(W.Action('entered_review', 0, 'card moved', dict(node='I_x', board=4)))
    assert ex.queued == [] and any('not a PR' in d for d in ex.done)


def test_a_duplicate_move_event_queues_one_minbot_check(tmp_path):
    """Class 5: the same move delivered twice (or the handoff and its own move event) leaves
    one queued check: the queue keeps one request per argv."""
    ex = Fake()
    ex.enqueue = lambda argv, by='': gatelock.enqueue(argv, by, qdir=tmp_path)
    full = dict(codex_pr(head=HEAD, clean=True), state='OPEN')
    entered(ex, board.AUTO_REVIEW, full)
    entered(ex, board.AUTO_REVIEW, full)
    assert len(list(tmp_path.glob('*.json'))) == 1


def test_another_repo_queues_its_own_check():
    """Class 4: the check of a PR of another repo names that repo."""
    ex = Fake()
    ex.full = dict(codex_pr(head=HEAD, clean=True), state='OPEN')
    ex.repo = 'tangentcode/tangentswarm'
    assert ex.minbot_answered(125, HEAD, ex.full) is True
    assert ex.queued == [['--minbot', '125', '--repo', 'tangentcode/tangentswarm']]
