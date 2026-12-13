"""tangentswarm #536: a board reader asks GitHub only for the open items it keeps.

A board holds every card it ever had. Project 6 had 894 items (9 pages of 100) and 36 open
ones. Each reader paged through all of them and dropped the closed ones itself: one
boards.open_prs read cost 9 pages of 7 points. Now the items connection carries a server
filter (query:"is:pr is:open", "is:issue is:open" or "is:open"), so a read is one page.

The fake board here applies the filter and the page size of the query, as GitHub does. Each
test checks the two rules: the read gives the same cards as a read of every item, and it
takes only the pages of the open items.
"""
import re

import pytest

from tangentswarm import autosit, board, boards, colsweep, p6merge, sitting, status_api, sweep

P6 = next(b for b in board.BOARDS if not b.staging)
REPO = P6.repos[0]
CLOSED = 230  # closed cards on the fake board: more than two pages of any reader


def node(n, kind, state, col):
    c = {'__typename': kind, 'number': n, 'state': state, 'title': f't{n}', 'url': f'u{n}',
         'repository': {'nameWithOwner': REPO}, 'labels': {'nodes': []}, 'milestone': None,
         'comments': {'nodes': []}}
    if kind == 'PullRequest':
        c.update(isDraft=False, headRefName=f'b{n}', headRefOid=f'sha{n}', mergeable='MERGEABLE',
                 createdAt='2026-12-01T00:00:00Z', updatedAt='2026-12-01T00:00:00Z',
                 reviews={'totalCount': 0}, closingIssuesReferences={'nodes': []},
                 commits={'nodes': [{'commit': {'committedDate': '2026-12-01T00:00:00Z'}}]})
    return {'id': f'I{n}', 'content': c,
            'fieldValueByName': {'name': col, 'optionId': P6.option[col], 'updatedAt': '2026-12-01T00:00:00Z'}}


def board_nodes():
    """CLOSED closed cards (merged PRs and closed issues in Done), with a few open PRs and
    open issues spread among them."""
    out = []
    for n in range(1, CLOSED + 1):
        kind = 'PullRequest' if n % 2 else 'Issue'
        out.append(node(n, kind, 'MERGED' if n % 2 else 'CLOSED', board.DONE))
    for k, col in enumerate((board.AUTO_REVIEW, board.READY, board.HUMAN_REVIEW, board.AUTO_REVIEW)):
        out.insert(k * 60, node(1000 + k, 'PullRequest', 'OPEN', col))
    for k, col in enumerate((board.BACKLOG, board.TRIAGE, board.NEEDS_INPUT, board.BACKLOG, board.BACKLOG)):
        out.insert(k * 45 + 7, node(2000 + k, 'Issue', 'OPEN', col))
    return out


def matches(nd, filt):
    c = nd['content']
    for term in (filt or '').split():
        if term == 'is:open' and c['state'] != 'OPEN':
            return False
        if term == 'is:pr' and c['__typename'] != 'PullRequest':
            return False
        if term == 'is:issue' and c['__typename'] != 'Issue':
            return False
    return True


class Server:
    """A fake gql that pages the board as GitHub does: the items(first:N, query:"...")
    arguments of the query pick the page size and the filter. server_filter=False ignores the
    filter (a read of every item)."""
    def __init__(self, nodes, server_filter=True):
        self.nodes, self.server_filter, self.pages, self.filters = nodes, server_filter, 0, []

    def __call__(self, q, **v):
        m = re.search(r'items\(first:(\d+), after:\$c(?:, query:"([^"]*)")?\)', q)
        assert m, q
        first, filt = int(m.group(1)), m.group(2)
        self.filters.append(filt)
        rows = [nd for nd in self.nodes if not self.server_filter or matches(nd, filt)]
        start = int(v.get('c') or 0)
        self.pages += 1
        more = start + first < len(rows)
        return {'organization': {'projectV2': {'items': {
            'nodes': rows[start:start + first],
            'pageInfo': {'hasNextPage': more, 'endCursor': str(start + first) if more else None}}}}}


def _status_cards(gql, b):
    return status_api.Sources(gql=gql)._read_cards(b)


# (name, reader, the filter its query must carry)
READERS = [
    ('boards.open_prs', boards.open_prs, boards.OPEN_PRS),
    ('sweep.read_cards', sweep.read_cards, boards.OPEN_PRS),
    ('autosit.prs_from_board', autosit.prs_from_board, boards.OPEN_PRS),
    ('p6merge.backlog_issues', lambda gql, b: p6merge.backlog_issues(gql, b, slow=True), boards.OPEN_ISSUES),
    ('sitting.cards_from_board', sitting.cards_from_board, boards.OPEN_ITEMS),
    ('status_api.Sources._read_cards', _status_cards, boards.OPEN_ITEMS),
]


@pytest.mark.parametrize('name,read,filt', READERS, ids=[r[0] for r in READERS])
def test_a_reader_asks_only_for_the_open_items_it_keeps(name, read, filt):
    nodes = board_nodes()
    every, filtered = Server(nodes, server_filter=False), Server(nodes)
    want, got = read(every, P6), read(filtered, P6)
    assert got == want and got                       # the same cards as a read of every item
    assert set(filtered.filters) == {filt}           # every page carries the filter
    assert filtered.pages == 1 < every.pages         # the open items fit one page
    assert every.pages >= 3                          # ... and the board does not


@pytest.mark.parametrize('name,read,filt', READERS, ids=[r[0] for r in READERS])
def test_a_reader_still_checks_the_state_itself(name, read, filt):
    """The filter only cuts pages. A server that returns a closed card anyway (a filter index
    that is behind a close or a merge) does not make the reader keep it."""
    nodes = board_nodes()
    assert read(Server(nodes, server_filter=False), P6) == read(Server(nodes), P6)
    closed = [node(n, k, s, board.BACKLOG if k == 'Issue' else board.AUTO_REVIEW)
              for n, k, s in ((3001, 'PullRequest', 'MERGED'), (3002, 'PullRequest', 'CLOSED'), (3003, 'Issue', 'CLOSED'))]

    class Loose(Server):
        def __call__(self, q, **v):
            out = super().__call__(q, **v)
            out['organization']['projectV2']['items']['nodes'] = closed + out['organization']['projectV2']['items']['nodes']
            return out
    assert read(Loose(nodes), P6) == read(Server(nodes), P6)


def test_open_prs_follows_every_page_of_the_filtered_read():
    """More open PRs than one page: the read follows the cursor and loses none."""
    nodes = [node(n, 'PullRequest', 'OPEN', board.AUTO_REVIEW) for n in range(1, 2 * boards.PAGE + 6)]
    gql = Server(nodes + board_nodes()[:40])
    got = boards.open_prs(gql, P6)
    assert sorted(p['number'] for rows in got.values() for p in rows) == sorted(
        nd['content']['number'] for nd in nodes + board_nodes()[:40] if matches(nd, boards.OPEN_PRS))
    assert gql.pages == 3


def test_the_column_sweep_still_reads_every_card():
    """colsweep moves closed and merged cards too (its rule is about any state): it has no filter."""
    gql = Server(board_nodes())
    cards = colsweep.read_cards(gql, P6)
    assert set(gql.filters) == {None} and len(cards) == CLOSED + 9
