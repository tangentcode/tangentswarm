"""tangentswarm #245 state matrix: the `blocked` label on each board, route and column that
the change reaches (tangentswarm #243). No network: every read and write is a fake."""
import pytest

from tangentswarm import board, p6merge, readymerge as R

from pairwise import each

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
S = 's' * 40
COLS = (board.AUTO_REVIEW, board.READY, board.HUMAN_REVIEW, board.STAGING)


def _labels(*names):
    return {'nodes': [{'name': x} for x in names]}


class Ex:
    g = {}

    def card_direct(self, n, repo=None):
        return 'I7', board.READY

    def move(self, n, item, col, repo=None):
        raise AssertionError('no move in these rows')


# (board repo, route out of Staging, labels on the PR, expected ready-merge state)
STATE_MATRIX = [
    (PTW, 'ready', (), 'merged'),
    (PTW, 'ready', ('blocked',), 'refused'),
    (PTW, 'ready', ('human-review', 'blocked'), 'refused'),
    (PTW, 'human-review', ('human-review',), 'merged'),
    (PTW, 'human-review', ('human-review', 'blocked'), 'refused'),
    (TS, 'ready', (), 'merged'),
    (TS, 'ready', ('Blocked',), 'refused'),
    (TS, 'human-review', ('human-review',), 'merged'),
    (TS, 'human-review', ('blocked', 'human-review'), 'refused'),
]


@pytest.mark.parametrize('repo,route,labels,want', STATE_MATRIX)
def test_ready_merge_matrix(repo, route, labels, want):
    R.note_staged(repo, 7, S, board.READY if route == 'ready' else board.HUMAN_REVIEW)
    if route == 'human-review':
        R.note_approved(repo, 7, S)  # Michal moved it from Human Review to Ready at the head
    pr = {'number': 7, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': S,
          'headRefName': 'f', 'headRepository': {'nameWithOwner': repo}, 'mergeable': 'MERGEABLE',
          'labels': _labels(*labels),
          'files': {'totalCount': 1, 'nodes': [{'path': 'tests/test_blocked_matrix.py'}]}}
    calls = []

    def sh(argv):
        calls.append(argv)
        if argv[:3] == ['gh', 'pr', 'merge']:
            pr['state'] = 'MERGED'
        return ''
    res = R.ReadyMerge(repo, 7, head=S, gql=lambda q, **v: {'repository': {'p': dict(pr)}}, sh=sh, ex=Ex(),
                       sleep=lambda s: None, p6cleanup=lambda *a, **k: {'notes': []}).run()
    assert res['state'] == want, res
    merged = any(c[:3] == ['gh', 'pr', 'merge'] for c in calls)
    assert merged == (want == 'merged')
    if want == 'refused':
        assert 'blocked label' in res['why']


# Project 6 MERGE-READY merge: (labels, blocked reason expected)
P6_MATRIX = [((), False), (('blocked',), True), (('human-review', 'blocked'), True), (('human-review',), False)]


@pytest.mark.parametrize('labels,held', P6_MATRIX)
def test_p6_merge_matrix(labels, held):
    pr = {'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': S, 'labels': _labels(*labels)}
    assert any('blocked label' in w for w in p6merge.problems(pr, S)) == held


# The flow's columns (the cascade, the fill and the hr-gate pull read them): (column, own
# labels, closing-issue labels, the PR stays in its column)
COLUMN_MATRIX = [(col, own, close, not ('blocked' in own))
                 for col in COLS
                 for own, close in [((), ()), (('blocked',), ()), (('human-review', 'blocked'), ()),
                                    ((), ('blocked',)), (('human-review',), ())]]


@pytest.mark.parametrize('col,own,close,kept', COLUMN_MATRIX)
def test_flow_columns_matrix(monkeypatch, col, own, close, kept):
    from tangentswarm import flow, tick
    prs = {1: dict(number=1, state='OPEN', parked=False, col=col, own_labels=list(own),
                   labels=list(own) + list(close)),
           2: dict(number=2, state='OPEN', parked=False, col=col, own_labels=[], labels=[])}
    monkeypatch.setattr(tick, 'board_prs_open', lambda g, stale_ok=False: prs)
    f = flow.Flow.__new__(flow.Flow)
    f.g, f.stale_ok = {'gql': None}, False
    all_prs, cols = f.columns()
    assert [p['number'] for p in cols[col]] == ([1, 2] if kept else [2])
    assert set(all_prs) == {1, 2}  # the PR stays known; only the columns leave it out


@pytest.mark.parametrize('col', COLS)
def test_a_column_of_only_blocked_prs_is_empty_to_the_flow(monkeypatch, col):
    from tangentswarm import flow, tick
    prs = {n: dict(number=n, state='OPEN', parked=False, col=col, own_labels=['blocked'], labels=['blocked'])
           for n in (1, 2)}
    monkeypatch.setattr(tick, 'board_prs_open', lambda g, stale_ok=False: prs)
    f = flow.Flow.__new__(flow.Flow)
    f.g, f.stale_ok = {'gql': None}, False
    assert f.columns()[1].get(col, []) == []


# tangentswarm #431: the next step after a lift, by kind and column, on Project 4 and Project 6.
# (kind, column of the card (None: no card), expected: a move target, 'wake', 'resume' or 'stay').
# tangentswarm #465: a PR that goes to or stays in In Progress gets its worker back (resume).
NEXT_STEP_MATRIX = [
    ('Issue', board.BLOCKED, board.BACKLOG),
    ('Issue', 'Parked', board.BACKLOG),  # tangentswarm #432: the old name of Blocked
    ('Issue', board.BACKLOG, 'stay'),
    ('Issue', board.TRIAGE, 'stay'),
    ('Issue', None, 'stay'),
    ('PullRequest', board.BLOCKED, board.IN_PROGRESS),
    ('PullRequest', 'Parked', board.IN_PROGRESS),
    ('PullRequest', board.IN_PROGRESS, 'resume'),
    ('PullRequest', board.NEEDS_INPUT, 'stay'),
    ('PullRequest', board.AUTO_REVIEW, 'wake'),
    ('PullRequest', board.READY, 'wake'),
    ('PullRequest', board.STAGING, 'wake'),
    ('PullRequest', board.HUMAN_REVIEW, 'wake'),
    ('PullRequest', None, 'wake'),
]


@pytest.mark.parametrize('repo,kind,col,want',
                         [(repo, *row) for repo, row in each([PTW, TS], NEXT_STEP_MATRIX)])
def test_next_step_matrix(repo, kind, col, want):
    from tangentswarm import blocked as B
    b = board.for_repo(repo)
    cards = [{'id': 'I1', 'project': {'id': b.id}, 'fieldValueByName': {'name': col}}] if col else []
    node = {'__typename': kind, 'state': 'OPEN', 'headRefOid': S, 'labels': _labels(),
            'comments': {'nodes': []}, 'projectItems': {'nodes': cards}}
    moves, wakes, resumed = [], [], []
    note = B.next_step(repo, 7, [(TS, 203)], None, 'k', sh=lambda a: '[]', gql=lambda q, **v: {'repository': {'issueOrPullRequest': node}},
                       move=lambda *a: moves.append(a), owner=lambda *a: wakes.append(a) or 'woke',
                       resume=lambda *a: resumed.append(a[:2]) or 'resumed')
    if want == 'stay':
        assert moves == [] and wakes == [] and resumed == [], note
    elif want == 'wake':
        assert moves == [] and len(wakes) == 1 and wakes[0][3] == S and resumed == []
    elif want == 'resume':
        assert moves == [] and wakes == [] and resumed == [(repo, 7)], note
    else:
        assert moves == [(repo, 7, 'issue' if kind == 'Issue' else 'pr', 'I1', want, board.BLOCKED)] and wakes == []
        # tangentswarm #465: a PR moved to In Progress gets its worker; an issue waits for the pull
        assert resumed == ([(repo, 7)] if kind == 'PullRequest' else [])


@pytest.mark.parametrize('state', ['CLOSED', 'MERGED'])
def test_next_step_of_a_closed_item_does_nothing(state):
    from tangentswarm import blocked as B
    node = {'__typename': 'PullRequest', 'state': state}
    note = B.next_step(TS, 7, [], None, 'k', sh=lambda a: '[]', gql=lambda q, **v: {'repository': {'issueOrPullRequest': node}},
                       move=lambda *a: pytest.fail('moved'), owner=lambda *a: pytest.fail('woke'))
    assert 'no next step' in note


# tangentswarm #623: a lifted issue that an open PR already closes goes to Active, not Backlog
# (platform #974 went Blocked -> Backlog while its PR #125 sat in Auto Review).
# (issue column, PR column (None: no card), PR state, the PR is on the issue's board, expected)
ACTIVE_COLS_OF_PR = (board.IN_PROGRESS, board.AUTO_REVIEW, board.MERGE_QUEUE, board.NEEDS_INPUT, board.READY, board.STAGING,
                     'Staging', board.HUMAN_REVIEW, board.BLOCKED, 'Parked')
LIFT_TO_ACTIVE_MATRIX = (
    [(icol, pcol, 'OPEN', True, board.ACTIVE) for icol in (board.BLOCKED, board.BACKLOG) for pcol in ACTIVE_COLS_OF_PR]
    + [(board.BLOCKED, pcol, 'OPEN', True, board.BACKLOG) for pcol in ('Deferred', board.DONE, board.CANCELED, None)]
    + [(board.BACKLOG, pcol, 'OPEN', True, 'stay') for pcol in ('Deferred', board.DONE, None)]
    + [(board.BLOCKED, board.AUTO_REVIEW, st, True, board.BACKLOG) for st in ('CLOSED', 'MERGED')]
    + [(board.BLOCKED, board.AUTO_REVIEW, 'OPEN', False, board.BACKLOG),  # its card is on another board
       (board.BACKLOG, board.AUTO_REVIEW, 'OPEN', False, 'stay')]
    # only Blocked and Backlog: the Triage hold and Michal's columns are not this step's
    + [(icol, board.AUTO_REVIEW, 'OPEN', True, 'stay') for icol in (board.TRIAGE, board.INBOX, board.DISCUSS,
                                                                     board.ACTIVE, None)]
)
# Codex on PR #624: the issue's labels; a work2 or blocked issue never goes to Active
# (issue column, issue labels, expected)
LIFT_LABEL_MATRIX = [
    (board.BLOCKED, (), board.ACTIVE),
    (board.BLOCKED, ('fast-track',), board.ACTIVE),
    (board.BLOCKED, ('work2',), board.BACKLOG),
    (board.BLOCKED, ('Work2',), board.BACKLOG),
    (board.BLOCKED, ('blocked',), 'held'),  # tangentswarm #1052: the label is on again, so the card stays
    (board.BLOCKED, ('Blocked', 'work2'), 'held'),
    (board.BACKLOG, (), board.ACTIVE),
    (board.BACKLOG, ('work2',), 'stay'),
    (board.BACKLOG, ('blocked',), 'held'),
]


@pytest.mark.parametrize('repo,icol,pcol,pstate,same_board,want',
                         [(repo, *row) for repo, row in each([PTW, TS], LIFT_TO_ACTIVE_MATRIX)])
def test_lifted_issue_with_a_pr_matrix(repo, icol, pcol, pstate, same_board, want, labels=()):
    from tangentswarm import blocked as B
    b = board.for_repo(repo)
    other = board.for_repo(TS if repo == PTW else PTW)
    assert other.id != b.id
    pid = b.id if same_board else other.id
    cards = [{'id': 'I1', 'project': {'id': b.id}, 'fieldValueByName': {'name': icol}}] if icol else []
    pr_cards = [{'id': 'P9', 'project': {'id': pid}, 'fieldValueByName': {'name': pcol}}] if pcol else []
    node = {'__typename': 'Issue', 'state': 'OPEN', 'labels': _labels(*labels), 'comments': {'nodes': []},
            'projectItems': {'nodes': cards},
            'closedByPullRequestsReferences': {'nodes': [
                {'number': 9, 'state': pstate, 'repository': {'nameWithOwner': repo},
                 'projectItems': {'nodes': pr_cards}}]}}
    moves = []

    def step():
        return B.next_step(repo, 7, [(TS, 203)], None, 'k', sh=lambda a: '[]',
                           gql=lambda q, **v: {'repository': {'issueOrPullRequest': node}},
                           move=lambda *a: moves.append(a), owner=lambda *a: pytest.fail('woke'),
                           resume=lambda *a: pytest.fail('resumed'))
    if want == 'held':
        with pytest.raises(B.HeldAgain):
            step()
        assert moves == []
        return
    note = step()
    if want == 'stay':
        assert moves == [], note
    else:
        assert moves == [(repo, 7, 'issue', 'I1', want, board.column({'name': icol}))], note
    if want == board.ACTIVE:
        assert f'{repo}#9' in note


@pytest.mark.parametrize('repo,icol,labels,want',
                         [(repo, *row) for repo, row in each([PTW, TS], LIFT_LABEL_MATRIX)])
def test_lifted_issue_labels_matrix(repo, icol, labels, want):
    test_lifted_issue_with_a_pr_matrix(repo, icol, board.AUTO_REVIEW, 'OPEN', True, want, labels=labels)
