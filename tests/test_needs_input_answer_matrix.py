"""State matrix of an answer on a Needs Input card of a board without staging (tangentswarm #1033).

tangentswarm#1006 and tc-config#23: the owner bots MethBot and cornerbot posted the answer as
tangentstorm, the webhook only logged it, and the worker stayed parked. Now the answer goes to the
worker once and the PR card goes to In Progress, as on the staging board.

The cells: who wrote the text, where (the PR, the issue it closes, an issue with no PR), the column
of the card, a worker or none, and the flow of the board. No network: GitHub, the board, the worker
and the launcher are fakes."""
import pytest

from tangentswarm import board, boardflow, tick, tslaunch
from tangentswarm import webhook as W
from tangentswarm.stophook import QUESTION_MARK

TS, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'
NI, IP, ACTIVE = board.NEEDS_INPUT, board.IN_PROGRESS, board.ACTIVE
MICHAL, MINBOT = {'login': 'tangentstorm'}, {'login': 'tangentcode-minbot[bot]'}
PR, ISSUE = 73, 60
ASKED, LATER, EARLIER = '2026-12-30T15:00:00Z', '2026-12-30T15:04:00Z', '2026-12-30T14:00:00Z'

METHBOT_ANSWER = ("**Answer to the worker's question on this PR** (MethBot, for Michal's decision of 2026-12-30, "
                  "10:00 AM ET).\n\nMichal decided that tangentswarm follows the same basic test rules as platform.")
CORNERBOT_ANSWER = ("Answer from cornerbot (ops board owner): option A is already done. Issue #24 exists and this "
                    "PR's body already ends with `Closes #24`.")
ANSWERS = [(MICHAL, 'Take option B.'), (MICHAL, METHBOT_ANSWER), (MICHAL, CORNERBOT_ANSWER),
           (MICHAL, 'This needs changes: use the ET clock.'),  # also a revision request (#844)
           (MINBOT, 'Michal (2026-12-30 10:00 AM ET): take option B.')]
NOT_ANSWERS = ['The rebase is pushed.\n\n<!-- swarm-note -->', 'MERGE-READY soon', 'NEEDS-INPUT: A or B?',
               'BLOCKED on the lock', f'{QUESTION_MARK}\nA or B?', '@codex review',
               'Held first start: the worker cap is full']


class World(W.Executor):
    """Cards by (repo, number); a relay is taken only when worker is True."""

    def __init__(self, cards, worker=True, prs=((TS, PR),), asked=ASKED, state='OPEN'):
        super().__init__(g={'gql': self.gql}, give=self.take, wake_post=lambda payload: self.wakes.append(payload))
        self.cards, self.worker, self.prs, self.asked, self.state = dict(cards), worker, prs, asked, state
        self.relays, self.wakes, self.moves, self.fail_move = [], [], [], None

    def take(self, n, text):
        self.relays.append((self.repo, n, text))
        return self.worker, 'sent' if self.worker else 'no live Claude'

    def card(self, n):
        return self.card_direct(n)

    def card_direct(self, n, repo=None):
        col = self.cards.get((repo or self.repo, n))
        return (f'{repo or self.repo}#{n}', col) if col else (None, None)

    def pr_full(self, n):
        return {'state': self.state, 'headRefOid': 'a' * 40, 'headRefName': 'fix-x'}

    def gql(self, q, **v):
        question = {'nodes': [{'body': f'{QUESTION_MARK} A or B?', 'createdAt': self.asked}]}
        if 'closedByPullRequestsReferences' in q:
            nodes = [{'number': n, 'state': 'OPEN', 'repository': {'nameWithOwner': r}} for r, n in self.prs]
            return {'repository': {'issue': {'closedByPullRequestsReferences': {'nodes': nodes}}}}
        if q == W.ISSUE_ASKED_Q:
            return {'repository': {'issue': {'state': self.state, 'title': 'A thing', 'comments': question}}}
        assert 'pullRequest(number:$n){body' in q, q
        return {'repository': {'pullRequest': {'body': '', 'comments': question}}}


@pytest.fixture(autouse=True)
def fakes(monkeypatch, tmp_path):
    """Records the moves and the launches; gives the launches."""
    monkeypatch.setattr(tick, 'STATE_DIR', tmp_path / 'tick')
    monkeypatch.setattr(boardflow, 'has_worker', lambda *a: False)
    monkeypatch.setattr(tslaunch, 'in_flight', lambda *a, **k: set())
    launched = []
    monkeypatch.setattr(tslaunch, 'queue_pr', lambda r, n, title, brief, **k: launched.append((r, n, open(brief).read())))
    monkeypatch.setattr(tslaunch, 'queue', lambda r, n, title, brief=None, **k: launched.append((r, n, brief)))

    def move(g, item, col, sh=None, *, n, repo=None, kind='pr', frm=None, **k):
        ex = g['gql'].__self__
        assert ex.cards[(repo, n)] == frm
        ex.cards[(repo, n)] = col
        ex.moves.append((repo, n, kind, col))
    monkeypatch.setattr(board, 'move_card', move)
    return launched


def said(body, user=MICHAL, repo=TS, on_pr=True, at=LATER, n=None):
    issue = {'number': n or (PR if on_pr else ISSUE), **({'pull_request': {}} if on_pr else {})}
    return W.classify('issue_comment', {
        'action': 'created', 'repository': {'full_name': repo}, 'issue': issue,
        'comment': {'user': user, 'body': body, 'html_url': 'https://x/c1', 'created_at': at}})


def run(ex, acts):
    for a in acts:
        ex.run(a)
    return ex


@pytest.mark.parametrize('on_pr', [True, False], ids=['on the pr', 'on its issue'])
@pytest.mark.parametrize('user, body', ANSWERS)
def test_an_answer_resumes_the_worker_once_and_moves_the_pr(fakes, user, body, on_pr):
    ex = World({(TS, PR): NI, (TS, ISSUE): ACTIVE})
    acts = said(body, user, on_pr=on_pr)
    run(ex, acts)
    (repo, n, text), = ex.relays
    assert (repo, n) == (TS, PR) and ' '.join(body.split())[:200] in text and 'https://x/c1' in text
    assert ex.moves == [(TS, PR, 'pr', IP)] and ex.cards[(TS, ISSUE)] == ACTIVE
    run(ex, acts)  # the same delivery again
    ex.cards[(TS, PR)] = NI  # and again from a stale column
    run(ex, acts)
    assert len(ex.relays) == 1 and ex.wakes == [] and ex.errors == [] and fakes == []


@pytest.mark.parametrize('on_pr', [True, False])
@pytest.mark.parametrize('body', NOT_ANSWERS)
def test_other_comments_leave_the_card_in_needs_input(fakes, body, on_pr):
    ex = run(World({(TS, PR): NI}), said(body, on_pr=on_pr))
    assert ex.relays == [] and ex.moves == [] and ex.wakes == [] and ex.errors == [] and fakes == []


@pytest.mark.parametrize('col', [IP, board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.BLOCKED, board.DONE, None])
@pytest.mark.parametrize('on_pr', [True, False])
def test_a_comment_out_of_needs_input_is_only_logged(fakes, col, on_pr):
    ex = run(World({(TS, PR): col, (TS, ISSUE): ACTIVE}), said('Take option B.', on_pr=on_pr))
    assert any('logged only' in d for d in ex.done)
    assert ex.relays == [] and ex.moves == [] and ex.wakes == [] and ex.errors == [] and fakes == []


def test_a_review_with_text_is_an_answer_too():
    acts = W.classify('pull_request_review', {
        'action': 'submitted', 'repository': {'full_name': TS}, 'pull_request': {'number': PR, 'draft': False},
        'review': {'user': MICHAL, 'body': 'Take B.', 'html_url': 'u', 'submitted_at': LATER}})
    ex = run(World({(TS, PR): NI}), acts)
    assert len(ex.relays) == 1 and ex.moves == [(TS, PR, 'pr', IP)]


def test_an_answer_older_than_the_question_does_nothing(fakes):
    ex = run(World({(TS, PR): NI}), said('Take B.', at=EARLIER))
    ex2 = run(World({(TS, ISSUE): NI}, prs=()), said('Take B.', on_pr=False, at=EARLIER))
    assert ex.relays == ex.moves == ex2.moves == [] and fakes == []


def test_a_long_answer_says_that_it_is_cut():
    ex = run(World({(TS, PR): NI}), said('Take B. ' + 'word ' * 300))
    assert '[cut: read the whole comment at the link]' in ex.relays[0][2]


def test_the_pr_can_be_in_another_repo(fakes):
    """Class 4: methodology#73 closes tangentswarm#60; tangentswarm#73 is another card."""
    ex = run(World({(METH, PR): NI, (TS, PR): NI}, prs=((METH, PR),)), said('Take B.', on_pr=False))
    assert [r[:2] for r in ex.relays] == [(METH, PR)] and ex.moves == [(METH, PR, 'pr', IP)]
    assert ex.repo == TS and fakes == []


# -- no worker is left ---------------------------------------------------------------------------

def test_with_no_worker_one_is_started_on_the_pr_with_the_answer(fakes):
    ex = World({(TS, PR): NI}, worker=False)
    run(run(ex, said(CORNERBOT_ANSWER)), said(CORNERBOT_ANSWER))
    (repo, n, brief), = fakes
    assert (repo, n) == (TS, PR) and CORNERBOT_ANSWER in brief
    assert ex.moves == [(TS, PR, 'pr', IP)] and ex.wakes == [] and ex.errors == []


def test_a_worker_that_does_not_take_the_answer_gets_no_second_worker(fakes, monkeypatch):
    monkeypatch.setattr(boardflow, 'has_worker', lambda *a: True)
    ex = run(World({(TS, PR): NI}, worker=False), said('Take B.'))
    assert fakes == [] and ex.moves == [] and len(ex.wakes) == 1
    ex.worker = True
    run(ex, said('Take B.'))  # the claim was given back
    assert len(ex.relays) == 2 and ex.moves == [(TS, PR, 'pr', IP)]


def test_a_failed_start_on_the_pr_gives_back_the_card_and_the_claim(fakes, monkeypatch):
    good = tslaunch.queue_pr

    def bad(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(tslaunch, 'queue_pr', bad)
    ex = run(World({(TS, PR): NI}, worker=False), said('Take B.'))
    assert ex.cards[(TS, PR)] == NI and len(ex.wakes) == 1 and fakes == []
    monkeypatch.setattr(tslaunch, 'queue_pr', good)
    run(ex, said('Take B.'))
    assert ex.cards[(TS, PR)] == IP and len(fakes) == 1


def test_a_closed_pr_gets_no_worker(fakes):
    ex = run(World({(TS, PR): NI}, worker=False, state='CLOSED'), said('Take B.'))
    assert fakes == [] and ex.moves == []


# -- an issue with no PR ---------------------------------------------------------------------------

@pytest.mark.parametrize('user, body', ANSWERS)
def test_an_issue_with_no_pr_goes_to_active_with_a_worker(fakes, user, body):
    ex = World({(TS, ISSUE): NI}, prs=())
    acts = said(body, user, on_pr=False)
    run(ex, acts)
    ex.cards[(TS, ISSUE)] = NI
    run(ex, acts)
    (repo, n, brief), = fakes
    assert (repo, n) == (TS, ISSUE) and ' '.join(body.split())[:200] in brief
    assert ex.moves == [(TS, ISSUE, 'issue', ACTIVE)] and ex.relays == [] and ex.wakes == [] and ex.errors == []


def test_a_failed_start_on_the_issue_gives_back_the_card_and_the_claim(fakes, monkeypatch):
    good = tslaunch.queue

    def bad(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(tslaunch, 'queue', bad)
    ex = run(World({(TS, ISSUE): NI}, prs=()), said('Take B.', on_pr=False))
    assert ex.cards[(TS, ISSUE)] == NI and ex.errors and len(ex.wakes) == 1
    monkeypatch.setattr(tslaunch, 'queue', good)
    run(ex, said('Take B.', on_pr=False))
    assert ex.cards[(TS, ISSUE)] == ACTIVE and len(fakes) == 1


# -- a newer move between a read and an action (Codex on PR #1042, AGENTS.md class 1) ---------------

@pytest.mark.parametrize('to', [board.BLOCKED, board.BACKLOG, board.DONE])
@pytest.mark.parametrize('on_pr', [True, False], ids=['pr', 'issue'])
def test_a_failed_start_does_not_undo_a_newer_move(fakes, monkeypatch, on_pr, to):
    key = (TS, PR if on_pr else ISSUE)
    ex = World({key: NI}, worker=False, prs=((TS, PR),) if on_pr else ())

    def bad(*a, **k):
        ex.cards[key] = to  # a person moves the card, then the queue fails
        raise OSError('disk full')
    monkeypatch.setattr(tslaunch, 'queue_pr' if on_pr else 'queue', bad)
    run(ex, said('Take B.', on_pr=on_pr))
    assert ex.cards[key] == to and len(ex.moves) == 1 and len(ex.wakes) == 1
    assert W.claim_answer(*key)  # the claim was given back


def test_an_issue_that_leaves_needs_input_before_the_move_is_left_alone(fakes, monkeypatch):
    ex = World({(TS, ISSUE): NI}, prs=())
    claim = ex.claim_answer

    def moved_meanwhile(n):
        ex.cards[(TS, ISSUE)] = board.BLOCKED
        return claim(n)
    monkeypatch.setattr(ex, 'claim_answer', moved_meanwhile)
    run(ex, said('Take B.', on_pr=False))
    assert ex.cards[(TS, ISSUE)] == board.BLOCKED and ex.moves == [] and fakes == [] and ex.errors == []
    assert W.claim_answer(TS, ISSUE)


def test_an_issue_that_is_held_before_the_launch_gets_no_worker(fakes, monkeypatch):
    ex = World({(TS, ISSUE): NI}, prs=())

    def in_flight(*a, **k):
        ex.cards[(TS, ISSUE)] = board.BLOCKED
        return set()
    monkeypatch.setattr(tslaunch, 'in_flight', in_flight)
    run(ex, said('Take B.', on_pr=False))
    assert ex.cards[(TS, ISSUE)] == board.BLOCKED and len(ex.moves) == 1 and fakes == [] and ex.errors == []
    assert W.claim_answer(TS, ISSUE)


def test_an_issue_that_an_open_pr_closes_gets_no_second_worker(fakes):
    ex = run(World({(TS, ISSUE): NI, (TS, PR): IP}), said('Take B.', on_pr=False))
    assert fakes == [] and ex.moves == [] and ex.relays == []


def test_the_status_page_moves_the_issue_card_itself(fakes):
    """tangentswarm #832: the page has the choice "leave as-is" for an issue with no PR."""
    reply = 'Take B.\n\n<!-- status-reply id=11111111-2222-4333-8444-555555555555 -->'
    ex = run(World({(TS, ISSUE): NI}, prs=()), said(reply, on_pr=False))
    assert fakes == [] and ex.moves == [] and ex.wakes == []


# -- the boards ------------------------------------------------------------------------------------

@pytest.mark.parametrize('on_pr', [True, False])
def test_a_manager_board_is_only_logged_and_starts_no_worker(fakes, monkeypatch, on_pr):
    from test_any_board import IMPLISH, manager_board
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, board.for_repo(TS), manager_board()])
    acts = said('Take B.', repo=IMPLISH, on_pr=on_pr)
    ex = run(World({(IMPLISH, PR): NI, (IMPLISH, ISSUE): NI}, worker=False, prs=()), acts)
    assert [a.kind for a in acts] == ['log-only']
    assert ex.relays == [] and ex.moves == [] and ex.wakes == [] and fakes == []
