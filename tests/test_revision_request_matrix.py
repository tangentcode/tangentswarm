"""State matrix of a revision request on a PR in Human Review (tangentswarm #844; rule #243).

2026-12-22 12:31 PM ET: minbot posted Michal's review of platform PR #1159, "revisions requested
before approval". The card was in Human Review, and swarm-webhook logged "minbot relay of
Michal's words while in Human Review: no relay". No worker started. Now such a comment or review
moves the card to In Progress, and that move's own event (a reject) relays it to the worker.

Each row is one reachable cell: the column of the PR's card, the board (Project 4; Project 6:
tangentswarm and methodology), who asks (Michal, minbot, MethBot, another person), and how (a
comment or a review). The changed code reads no feature flag, no label and no column count, so
those cells (empty, partly full or full columns; the labels at the head of Ready) are not reachable.
"""
import pytest

from tangentswarm import alerts, board, stophook
from tangentswarm import webhook as W
from test_webhook import MICHAL, P6, Fake

P4 = W.REPO
TS, METH = P6
HR, IP = board.HUMAN_REVIEW, board.IN_PROGRESS
MINBOT = {'login': 'tangentcode-minbot[bot]'}
METHBOT = {'login': alerts.METHBOT_LOGIN + '[bot]'}
SOMEONE = {'login': 'someone'}
ASK = ("**Michal's review of the 6 picks in section 10 (2026-12-22): revisions requested before approval.**\n\n"
       "1. **Audience:** programmers first.\n\nPlease update the design. This PR is **not approved** yet.")
HEAD_AT, ENTERED, ASKED, MOVED = (f'2026-12-22T{h}:00:00Z' for h in ('10', '11', '12', '13'))


def world(repo, col=HR, worker=True, state='OPEN', head_at=HEAD_AT, entered=ENTERED, comments=(), reviews=()):
    """PR 73 of repo: its card is in ex.col since entered; a move of the card changes ex.col."""
    ex = Fake(col=col, worker=worker)
    b = board.for_repo(repo)
    ex.pr = {'number': 73, 'state': state, 'headRefOid': 'a' * 40, 'headRefName': 'fix-x',
             'commits': {'nodes': [{'commit': {'committedDate': head_at}}]},
             'reviewThreads': {'nodes': []}, 'comments': {'nodes': list(comments)}, 'reviews': {'nodes': list(reviews)}}
    ex.full, ex.entered, ex.card_moves = ex.pr, entered, []

    def gql(q, **v):
        status = {'name': ex.col, 'optionId': board.OPTION.get(ex.col), 'updatedAt': ex.entered}
        if q == board.ITEM_COL_Q:
            return {'node': {'fieldValueByName': status}}
        if 'node(id:' in q:
            return {'node': {'__typename': 'PullRequest', 'number': 73, 'repository': {'nameWithOwner': repo}}}
        if q == W.MOVES_Q:
            return {'repository': {'pullRequest': {'timelineItems': {'nodes': [
                {'createdAt': at, 'actor': {'login': who}, 'previousStatus': frm, 'status': to, 'project': {'id': pid or b.id}}
                for at, who, frm, to, pid in ex.card_moves]}}}}
        node = dict(ex.pr, projectItems={'nodes': [{'id': 'ITEM', 'project': {'id': b.id}, 'fieldValueByName': status}]})
        return {'repository': {'p': node, 'pullRequest': node, 'issueOrPullRequest': node, 's': node}}
    ex._g['gql'] = gql
    ex.moves = []

    def sh(argv):
        ex.calls.append(argv)
        if 'item-edit' in argv:
            ex.moves.append(argv[-1])
            ex.col = next(c for c in (IP, HR, board.AUTO_REVIEW)
                          if argv[-1] in (board.OPTION.get(c), b.option.get(c)))
        return ''
    ex.sh = sh
    return ex


def ask(repo, who, body=ASK, how='comment', state='commented', at=ASKED, draft=False, commit='a' * 40):
    base = {'repository': {'full_name': repo}}
    if how == 'review':
        return W.classify('pull_request_review', dict(
            base, action='submitted', pull_request={'number': 73, 'draft': draft},
            review={'user': who, 'body': body, 'state': state, 'html_url': 'u', 'submitted_at': at, 'commit_id': commit}))
    return W.classify('issue_comment', dict(base, action='created', issue={'number': 73, 'pull_request': {}},
                                            comment={'user': who, 'body': body, 'html_url': 'u', 'created_at': at}))


def run(ex, acts):
    for a in acts:
        ex.run(a)
    assert ex.errors == []
    return ex


OTHER = [c for c in (board.AUTO_REVIEW, board.STAGING, board.READY, board.NEEDS_INPUT, board.BLOCKED,
                     board.DONE, IP)]
# (cell, repo, who, how, review state, column, sent back)
ROWS = [
    ('p4 minbot relay in human review (the incident)', P4, MINBOT, 'comment', '', HR, True),
    ('p4 michal comment in human review', P4, MICHAL, 'comment', '', HR, True),
    ('p4 michal review in human review', P4, MICHAL, 'review', 'commented', HR, True),
    ('p4 minbot review in human review', P4, MINBOT, 'review', 'changes_requested', HR, True),
    ('p4 another person in human review: waits', P4, SOMEONE, 'comment', '', HR, False),
    ('p6 michal comment in human review', TS, MICHAL, 'comment', '', HR, True),
    ('p6 michal review in human review', TS, MICHAL, 'review', 'changes_requested', HR, True),
    ('p6 minbot relay in human review', TS, MINBOT, 'comment', '', HR, True),
    ('p6 methbot in human review', TS, METHBOT, 'comment', '', HR, True),
    ('p6 methodology, methbot in human review', METH, METHBOT, 'comment', '', HR, True),
] + [(f'p4 minbot relay in {c}: not sent back here', P4, MINBOT, 'comment', '', c, False)
     for c in OTHER if c != board.NEEDS_INPUT] + \
    [(f'p6 michal in {c}: logged only', TS, MICHAL, 'comment', '', c, False)
     for c in OTHER if c != board.NEEDS_INPUT]


@pytest.mark.parametrize('cell,repo,who,how,state,col,back', ROWS, ids=[r[0] for r in ROWS])
def test_revision_request_matrix(cell, repo, who, how, state, col, back):
    ex = run(world(repo, col), ask(repo, who, how=how, state=state))
    assert ex.relays == [] and ex.wakes == []  # the relay is the reject's, once
    if back:
        assert ex.col == IP and len(ex.moves) == 1 and board.DRAFTED == [(73, repo)]
    else:
        assert ex.col == col and ex.moves == [] and board.DRAFTED == []


@pytest.mark.parametrize('how', ['comment', 'review'])
def test_a_request_by_michal_in_needs_input_answers_the_question(how):
    """tangentswarm #1033: on Project 6 too, his words on a Needs Input card are the answer."""
    ex = run(world(TS, board.NEEDS_INPUT), ask(TS, MICHAL, how=how))
    assert len(ex.relays) == 1 and ex.wakes == [] and board.DRAFTED == [(73, TS)]


@pytest.mark.parametrize('repo, who, how', [(P4, 'tangentcode-minbot', 'comments'), (P4, W.MICHAL, 'reviews'),
                                            (P4, 'tangentcode-minbot', 'reviews')])
def test_the_move_then_relays_the_request_to_the_worker_once(repo, who, how):
    """The whole path: the request moves the card, and the event of that move (the swarm's gh
    login is Michal's) gives the worker the request and frees the slot."""
    bot = who != W.MICHAL
    c = {'author': {'__typename': 'Bot' if bot else 'User', 'login': who}, 'body': ASK + ' x' * 400,
         'createdAt': ASKED, 'submittedAt': ASKED, 'state': 'COMMENTED'}
    ex = world(repo, **{how: [c]})
    user = MINBOT if bot else MICHAL
    run(ex, ask(repo, user, how='comment' if how == 'comments' else 'review'))
    b = board.for_repo(repo)
    run(ex, W.classify('projects_v2_item', {
        'action': 'edited', 'sender': MICHAL,
        'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': b.id, 'updated_at': MOVED},
        'changes': {'field_value': {'field_node_id': b.status_field, 'from': {'name': HR, 'id': board.OPTION[HR]},
                                    'to': {'name': IP, 'id': board.OPTION[IP]}}}}))
    (n, text), = ex.relays
    assert n == 73 and 'revisions requested before approval' in text and ex.cascades
    assert 'gh pr view 73 -R tangentcode/platform --comments' in text  # a cut comment names the whole one
    # a second delivery of the request finds the card in In Progress
    run(ex, ask(repo, user, how='comment' if how == 'comments' else 'review')) if bot else None
    assert len(ex.relays) == 1 and len(ex.moves) == 1


def test_a_reject_relays_the_owner_bots_request_and_a_review_with_no_text():
    """MethBot does not start with Michal's name; a "changes requested" review can have no body."""
    bot = {'__typename': 'Bot', 'login': alerts.METHBOT_LOGIN}
    ex = world(TS, col=IP, comments=[
        {'author': bot, 'body': 'Revisions requested: use ET.', 'createdAt': ASKED},
        {'author': bot, 'body': 'A status note.', 'createdAt': ASKED}],
        reviews=[{'author': {'__typename': 'User', 'login': W.MICHAL}, 'body': '', 'state': 'CHANGES_REQUESTED',
                  'submittedAt': ASKED}])
    run(ex, [W.Action('reject', 0, 'x', dict(node='PR_x', board=board.for_repo(TS).number, at=MOVED))])
    (_, text), = ex.relays
    assert 'use ET.' in text and 'changes requested: see the inline comments' in text and 'status note' not in text


# -- failure, stale and duplicate events ------------------------------------------------------

def test_a_request_older_than_the_head_moves_nothing():
    ex = run(world(P4, head_at=MOVED), ask(P4, MINBOT))
    assert ex.moves == [] and ex.wakes == [] and 'older than the head' in ex.done[0]


def test_a_request_older_than_the_stay_in_human_review_wakes_and_moves_nothing():
    ex = run(world(P4, entered=MOVED), ask(P4, MINBOT))
    assert ex.moves == [] and len(ex.wakes) == 1


def test_a_closed_pr_is_not_moved():
    ex = run(world(P4, state='CLOSED'), ask(P4, MINBOT))
    assert ex.moves == [] and 'a stale event' in ex.done[0]


def test_the_live_column_wins_over_the_board_cache():
    """Class 1: the cache still says Human Review, but the card left it; and the other way."""
    ex = world(P4, col=board.READY)
    ex.card = lambda n: ('ITEM', HR)
    assert run(ex, ask(P4, MINBOT)).moves == []
    ex = world(P4)
    ex.card = lambda n: ('ITEM', board.STAGING)
    assert run(ex, ask(P4, MINBOT)).col == IP


def test_a_failed_move_is_an_error_and_the_next_delivery_moves_the_card():
    """Class 3: no "sent back" note after a failed move; the replay tries again."""
    ex = world(P4)
    good = ex.sh

    def bad(argv):
        raise RuntimeError('boom')
    ex.sh = bad
    for a in ask(P4, MINBOT):
        ex.run(a)
    assert ex.errors and len(ex.wakes) == 1 and ex.col == HR and not any('sent back' in d for d in ex.done)
    ex.sh, ex.errors = good, []
    assert run(ex, ask(P4, MINBOT)).col == IP


def test_a_dry_run_moves_nothing():
    ex = world(P4)
    ex.dry = True
    run(ex, ask(P4, MINBOT))
    assert ex.moves == [] and any('would move #73' in d for d in ex.done)


def test_a_review_on_a_draft_is_still_skipped():
    assert [a.kind for a in ask(P4, MICHAL, how='review', draft=True)] == ['skip']


# -- Codex on PR #852: an obsolete review, and a request whose card left Human Review ---------

@pytest.mark.parametrize('repo, who', [(P4, MICHAL), (P4, MINBOT), (TS, MICHAL)])
@pytest.mark.parametrize('state', ['commented', 'changes_requested'])
def test_a_review_of_an_older_commit_wakes_and_moves_nothing(repo, who, state):
    """The review was started on b..., and submitted after a... reached Human Review."""
    ex = run(world(repo), ask(repo, who, how='review', state=state, commit='b' * 40))
    assert ex.moves == [] and ex.relays == [] and len(ex.wakes) == 1


def test_a_reject_names_a_review_of_an_older_commit():
    me = {'__typename': 'User', 'login': W.MICHAL}
    ex = world(P4, col=IP, reviews=[
        {'author': me, 'body': f'point {c}', 'state': 'COMMENTED', 'submittedAt': ASKED, 'commit': {'oid': c * 40}}
        for c in 'ab'])
    run(ex, [W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number, at=MOVED))])
    (_, text), = ex.relays
    assert 'older commit bbbbbbbb) point b' in text and 'aaaaaaaa) point a' not in text and 'point a' in text


# (cell, column now, the card's moves, relays of the ordinary path)
LEFT = [
    ('our move or his hand move: the reject relays it', IP, [(MOVED, W.MICHAL, HR, IP, None)], 0),
    ('sent back, then on to auto review', board.AUTO_REVIEW,
     [(MOVED, W.MICHAL, HR, IP, None), ('2026-12-22T14:00:00Z', W.MICHAL, IP, board.AUTO_REVIEW, None)], 0),
    ('approved after the request', board.READY, [(MOVED, W.MICHAL, HR, board.READY, None)], 0),
    ('a bot moved it: no reject, so the relay', IP, [(MOVED, 'tangentcode-minbot', HR, IP, None)], 1),
    ('it was in auto review when he asked', IP, [(MOVED, W.MICHAL, board.AUTO_REVIEW, IP, None)], 1),
    ('it left human review before he asked', IP, [(ENTERED, W.MICHAL, HR, IP, None)], 1),
    ('a move on another project does not count', IP, [(MOVED, W.MICHAL, HR, IP, 'PVT_other')], 1),
    ('no moves read', IP, [], 1),
]


@pytest.mark.parametrize('how', ['comment', 'review'])
@pytest.mark.parametrize('cell,col,moves,relays', LEFT, ids=[r[0] for r in LEFT])
def test_a_late_request_is_relayed_once_matrix(cell, col, moves, relays, how):
    ex = world(P4, col)
    ex.card_moves = moves
    run(ex, ask(P4, MICHAL, how=how))
    assert len(ex.relays) == relays


def test_a_move_that_timed_out_after_the_write_gives_one_relay():
    """GitHub made the move, then the call failed. The delivery is held and run again."""
    ex = world(P4, comments=[{'author': {'__typename': 'User', 'login': W.MICHAL}, 'body': ASK, 'createdAt': ASKED}])
    good = ex.sh

    def late(argv):
        good(argv)
        if 'item-edit' in argv:
            ex.card_moves = [(MOVED, W.MICHAL, HR, IP, None)]
            raise TimeoutError('timed out')
    ex.sh = late
    for a in ask(P4, MICHAL):
        ex.run(a)
    assert ex.col == IP
    ex.sh, ex.limited, ex.errors = good, None, []
    run(ex, ask(P4, MICHAL))
    assert ex.relays == []
    run(ex, [W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number, at=MOVED))])
    assert len(ex.relays) == 1


# -- the words --------------------------------------------------------------------------------

@pytest.mark.parametrize('body, asks', [
    (ASK, True),
    ('Revisions requested.', True),
    ('Michal (2026-12-22 12:31 PM ET): changes requested: use ET.', True),
    ('Michal requested changes on the storage part.', True),
    ('Michal: the PR is not approved, see below', True),
    ('Do not merge - revisions requested', True),
    ('Please revise section 3.', True),
    ('This needs changes: the title is wrong', True),
    ('Send it back, the title is wrong', True),
    ('Michal: two points.\n\nThis PR is not approved yet.', True),
    ('Revisions requested: can you fix the title?', True),
    ('Revisions requested, can you fix the title?', True),
    ('Could you please revise section 3?', True),
    ('Is it late? Revisions requested.', True),
    ('Changes requested in section 3', True),
    ('Changes are needed in the title', True),
    ('This is not ready and needs changes', True),
    ('The choice made here needs changes', True),
    ('The no-op case needs changes', True),
    ('What changes are needed here?', False),
    ('Does this need changes, or is it fine?', False),
    ('Is it true that this PR is not approved?', False),
    ('If this PR is not approved by Friday, tell me.', False),
    ('This PR is not approved by Codex yet', False),
    ('Pushed all the changes requested', False),
    ('Revisions requested by Michal: done.', False),
    ('The revisions requested are in.', False),
    ("This doesn't need changes", False),
    ('Yes, these changes are fine.', False),
    ('Michal: approved, no changes needed.', False),
    ("Michal: I don't request changes", False),
    ('Are changes needed?', False),
    ('The requested changes are in 2941967d.', False),
    ('Addressed the changes requested by Michal', False),
    ('Revisions requested by Michal are done', False),
    ('If changes are needed, tell me.', False),
    ('> revisions requested\n\nThey are in.', False),
    ('MERGE-READY abc: changes requested', False),
    ('NEEDS-INPUT changes requested, which one?', False),
    ('Michal answered at 2:24 PM ET: both changes are approved.', False),
    ('Coordinator: #73: revisions requested', False),
    (stophook.QUESTION_MARK + '\nrevisions requested', False),
    ('', False), (None, False),
])
def test_revision_request_words(body, asks):
    assert W.revision_request(body) is asks


def test_a_look_alike_login_does_not_ask():
    assert not W.revision_said({'user': {'login': 'x-minbot[bot]'}, 'body': ASK}, P4)
    assert not W.revision_said({'author': {'__typename': 'User', 'login': 'tangentcode-minbot'}, 'body': ASK}, P4)
