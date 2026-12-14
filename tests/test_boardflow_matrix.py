"""State matrix of the Project 6 board pass (tangentswarm #332, matrix rule #243).

tangentswarm #332: boardflow.board_pass reads the board once and gives each MinBot check its
card; the check re-reads only that card (boards.item_card) right before the move. The --minbot
event path (no card) reads the board once to find its card.

Each row is one reachable cell: the board (Project 4 with staging, Project 6 without), the
Auto Review column (empty, partly full, full over two pages), the PRs at the head of Ready
(unlabeled, human-review), the label of the Auto Review PR, and how the card changed between
the board read and its own re-read. The board pass reads no feature flag, so there is no flag
axis here.
"""
import pytest

from tangentswarm import board, boardflow, boards
from test_boards import B6, TS, gate_cols

AR, HR, RD, IP = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS
METH = 'tangentcode/methodology'
REAL_OPEN_PRS, REAL_ITEM_CARD, REAL_PR_ITEM = boards.open_prs, boards.item_card, boards.pr_item


def node(n, col, labels=(), repo=TS, state='OPEN', draft=False):
    return {'id': f'I{n}', 'fieldValueByName': {'optionId': B6.option[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': state, 'isDraft': draft,
                        'headRefName': f'b{n}', 'headRefOid': 'h' * 40, 'mergeable': 'MERGEABLE',
                        'repository': {'nameWithOwner': repo}, 'milestone': None,
                        'labels': {'nodes': [{'name': x} for x in labels]},
                        'closingIssuesReferences': {'nodes': []}}}


class Gql:
    """A two-page fake board. It counts full-board page reads and one-card reads. later:
    {item id: node or None}, what a one-card read returns (the card changed after the board read)."""
    def __init__(self, nodes, later=None):
        self.nodes, self.later, self.pages, self.items, self.prs = nodes, later or {}, 0, [], []
        self.batches = []  # tangentswarm #568: the item ids of each one-query read of a pass's cards

    def now(self, item):
        return self.later[item] if item in self.later else next((x for x in self.nodes if x['id'] == item), None)

    def __call__(self, q, **v):
        from boardfake import item_batch_answer
        got = item_batch_answer(q, v, self.now)
        if got is not None:
            self.batches.append([v[f'i{k}'] for k in range(len(v))])
            return got
        if q == boards.PR_ITEM_Q:  # tangentswarm #558: the one card of a PR, read from the PR
            from boardfake import pr_item_answer
            self.prs.append((f"{v['owner']}/{v['name']}", v['n']))
            return pr_item_answer(self.nodes, v, B6)
        if q == boards.ITEM_Q:
            self.items.append(v['id'])
            if v['id'] in self.later:
                return {'node': self.later[v['id']]}
            return {'node': next((x for x in self.nodes if x['id'] == v['id']), None)}
        assert q == boards.ITEMS_Q
        self.pages += 1
        half, first = len(self.nodes) // 2, v['c'] is None
        return {'organization': {'projectV2': {'items': {
            'nodes': self.nodes[:half] if first else self.nodes[half:],
            'pageInfo': {'hasNextPage': first, 'endCursor': 'p2' if first else None}}}}}


def run(monkeypatch, nodes, later=None):
    adv, moved = gate_cols(monkeypatch, {})
    monkeypatch.setattr(boards, 'open_prs', REAL_OPEN_PRS)
    monkeypatch.setattr(boards, 'item_card', REAL_ITEM_CARD)
    monkeypatch.setattr(boards, 'pr_item', REAL_PR_ITEM)
    gql = Gql(nodes, later)
    adv.g = {'gql': gql}
    return adv, moved, gql


FULL = [40, 41, 42, 43, 44, 45]
READY_HEAD = [node(30, RD), node(31, RD, ['human-review'])]

# (cell, board, board nodes, later card reads, passed PRs, moves (item, to), item reads)
PASS_ROWS = [
    ('p4 staging board: no read, no move', board.DEFAULT, [node(40, AR)], {}, [], [], []),
    ('p6 auto review empty, ready head unlabeled and human-review', B6, READY_HEAD, {}, [], [], []),
    ('p6 auto review partly full, unlabeled -> ready', B6, [node(40, AR)] + READY_HEAD, {},
     [40], [('I40', RD)], ['I40']),
    ('p6 auto review partly full, human-review -> human review', B6, [node(40, AR, ['human-review'])], {},
     [40], [('I40', HR)], ['I40']),
    ('p6 auto review full over two pages, mixed labels', B6,
     [node(n, AR, ['human-review'] if n % 2 else []) for n in FULL] + READY_HEAD, {},
     FULL, [(f'I{n}', HR if n % 2 else RD) for n in FULL], [f'I{n}' for n in FULL]),
    ('p6 draft in auto review: skipped, no card read', B6, [node(40, AR, draft=True), node(41, AR)], {},
     [41], [('I41', RD)], ['I41']),
    ('p6 card moved to human review after the board read', B6, [node(40, AR), node(41, AR)],
     {'I40': node(40, HR)}, [41], [('I41', RD)], ['I41']),  # #568: I40 left in the pass's one card read
    ('p6 card moved to ready after the board read', B6, [node(40, AR)], {'I40': node(40, RD)}, [], [], ['I40']),
    ('p6 card moved to in progress after the board read', B6, [node(40, AR)], {'I40': node(40, IP)},
     [], [], ['I40']),
    ('p6 card closed after the board read', B6, [node(40, AR)], {'I40': node(40, AR, state='CLOSED')},
     [], [], ['I40']),
    ('p6 card removed from the board after the board read', B6, [node(40, AR)], {'I40': None}, [], [], ['I40']),
    ('p6 human-review label added after the board read', B6, [node(40, AR)],
     {'I40': node(40, AR, ['human-review'])}, [40], [('I40', HR)], ['I40']),
    ('p6 human-review label removed after the board read', B6, [node(40, AR, ['human-review'])],
     {'I40': node(40, AR)}, [40], [('I40', RD)], ['I40']),
    ('p6 same number, other repo at re-read', B6, [node(40, AR)], {'I40': node(40, AR, repo=METH)},
     [], [], ['I40']),
    ('p6 methodology pr passes in its own repo', B6, [node(40, AR, repo=METH)], {}, [40], [('I40', RD)], ['I40']),
]


@pytest.mark.parametrize('cell,b,nodes,later,passed,moves,items', PASS_ROWS, ids=[r[0] for r in PASS_ROWS])
def test_board_pass_matrix(monkeypatch, cell, b, nodes, later, passed, moves, items):
    adv, moved, gql = run(monkeypatch, nodes, later)
    assert boardflow.board_pass(adv, b) == passed
    assert [(m[0], m[2]) for m in moved] == moves and all(m[1] == AR for m in moved)
    assert gql.pages == (0 if b.staging else 2)  # at most one full board read per pass
    assert gql.items == items  # one small read per card that is checked alone or may move, none for a draft
    live = [x['id'] for x in nodes if not b.staging and x['fieldValueByName']['optionId'] == B6.option[AR]
            and not x['content']['isDraft']]
    assert gql.batches == ([live] if len(live) > 1 else [])  # tangentswarm #568: two or more cards: ONE query


# (cell, board nodes, PR number, repo, passed, moves): the --minbot event path (no card given)
EVENT_ROWS = [
    ('event: unlabeled pr in auto review -> ready', [node(40, AR), node(41, AR)], 41, TS, True, [('I41', RD)]),
    ('event: human-review pr -> human review', [node(40, AR, ['human-review'])], 40, TS, True, [('I40', HR)]),
    ('event: pr not in auto review', [node(40, RD), node(41, HR)], 40, TS, False, []),
    ('event: pr not on the board', [node(40, AR)], 99, TS, False, []),
    ('event: same number in the other repo', [node(40, AR, repo=METH)], 40, TS, False, []),
    ('event: repo on no swarm board', [node(40, AR)], 40, 'tangentcode/other', False, []),
]


@pytest.mark.parametrize('cell,nodes,n,repo,ok,moves', EVENT_ROWS, ids=[r[0] for r in EVENT_ROWS])
def test_event_check_matrix(monkeypatch, cell, nodes, n, repo, ok, moves):
    adv, moved, gql = run(monkeypatch, nodes)
    assert bool(boardflow.minbot_repo(adv, n, repo)) == ok
    assert [(m[0], m[2]) for m in moved] == moves
    # tangentswarm #558: no board read; the one card is read from the PR itself
    assert gql.pages == 0 and gql.items == [] and gql.prs == ([(repo, n)] if board.for_repo(repo) else [])
