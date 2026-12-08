"""tangentswarm #242: ONE helper decides "is this PR human-review?" (boards.review_route), from
the PR's labels plus the labels of EVERY issue it closes, in any repo on the board, with no
page cap. No other code reads the label itself (the grep check at the end)."""
import re
from pathlib import Path

import pytest

from tangentswarm import board, boardflow, boards

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
PLAT = 'tangentcode/platform'
B6 = next(b for b in board.BOARDS if b.number == 6)
HR = 'human-review'


class GitHub:
    """A fake GitHub for the board item read (boards.ITEM_Q) and the route reads (ROUTE_Q,
    LABELS_Q). labels: {(repo, n): [names]}; closes: {(repo, n): [(repo, n)]}. It cuts pages
    the way GitHub does: the board read holds 5 closing issues and 10 labels per issue; the
    route read pages closing issues by PAGE and labels by LPAGE."""
    PAGE, LPAGE = 2, 3

    def __init__(self):
        self.labels, self.closes, self.calls = {}, {}, []

    def _conn(self, names, first, after=None):
        start = int(after or 0)
        page = names[start:start + first]
        more = start + first < len(names)
        return {'pageInfo': {'hasNextPage': more, 'endCursor': str(start + first) if more else None},
                'nodes': [{'name': x} for x in page]}

    def _issue(self, key, first):
        repo, n = key
        return {'number': n, 'repository': {'nameWithOwner': repo}, 'milestone': None,
                'labels': self._conn(self.labels.get(key, []), first)}

    def item(self, repo, n):
        refs = self.closes.get((repo, n), [])
        return {'id': f'I{n}', 'fieldValueByName': {'optionId': B6.option[board.AUTO_REVIEW]},
                'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': False,
                            'headRefName': f'b{n}', 'headRefOid': 'h' * 40, 'mergeable': 'MERGEABLE',
                            'repository': {'nameWithOwner': repo}, 'milestone': None,
                            'labels': self._conn(self.labels.get((repo, n), []), 15),
                            'closingIssuesReferences': dict(
                                self._conn([str(i) for i in range(len(refs))], 5),
                                nodes=[self._issue(k, 10) for k in refs[:5]])}}

    def __call__(self, q, **v):
        self.calls.append((q, v))
        key = (f"{v.get('o')}/{v.get('r')}", v.get('n'))
        if q is boards.ROUTE_Q:
            if key not in self.closes and key not in self.labels:
                return {'repository': {'pullRequest': None}}
            refs = self.closes.get(key, [])
            start = int(v.get('c') or 0)
            cut = self._conn([str(i) for i in range(len(refs))], self.PAGE, v.get('c'))
            return {'repository': {'pullRequest': {
                'labels': self._conn(self.labels.get(key, []), self.LPAGE),
                'closingIssuesReferences': dict(cut, nodes=[self._issue(k, self.LPAGE)
                                                            for k in refs[start:start + self.PAGE]])}}}
        if q is boards.LABELS_Q:
            return {'repository': {'issueOrPullRequest': {
                'labels': self._conn(self.labels.get(key, []), self.LPAGE, v.get('c'))}}}
        raise AssertionError(f'unexpected query: {q[:60]}')


def card(gh, repo, n):
    """The PR's card as the board pass builds it (boards._card over one board item read)."""
    _, c = boards._card(gh.item(repo, n), B6)
    return c


def route(gh, repo, n):
    return boards.review_route(gh, card(gh, repo, n))


def filler(gh, repo, k):
    """k closing issues in repo without the label, numbered from 100."""
    return [(repo, 100 + i) for i in range(k)]


# -- the table (issue #242, item 2) ---------------------------------------------------------

def _no_label(gh):
    gh.closes[(TS, 47)] = [(TS, 9)]


def _on_pr(gh):
    gh.labels[(TS, 47)] = ['fast-track', HR]


def _same_repo_issue(gh):
    gh.closes[(TS, 47)] = [(TS, 9)]
    gh.labels[(TS, 9)] = ['Human-Review']


def _cross_repo_issue(gh):  # the other repo on the same board (Codex on #197, #236)
    gh.closes[(TS, 47)] = [(TS, 9), (METH, 12)]
    gh.labels[(METH, 12)] = [HR]


def _sixth_issue(gh):  # more closing issues than one page (Codex on #236)
    gh.closes[(TS, 47)] = filler(gh, TS, 5) + [(TS, 9)]
    gh.labels[(TS, 9)] = [HR]


def _twelfth_label(gh):  # more labels on an issue than one page
    gh.closes[(TS, 47)] = [(METH, 12)]
    gh.labels[(METH, 12)] = [f'l{i}' for i in range(11)] + [HR]


def _same_number_other_repo(gh):  # tangentswarm#9 is not platform#9 (class 4)
    gh.closes[(TS, 47)] = [(TS, 9)]
    gh.labels[(PLAT, 9)] = [HR]


# one row per cell: where the label is -> the route
STATE_MATRIX = [
    (_no_label, board.READY),
    (_on_pr, board.HUMAN_REVIEW),
    (_same_repo_issue, board.HUMAN_REVIEW),
    (_cross_repo_issue, board.HUMAN_REVIEW),
    (_sixth_issue, board.HUMAN_REVIEW),
    (_twelfth_label, board.HUMAN_REVIEW),
    (_same_number_other_repo, board.READY),
]


@pytest.mark.parametrize('setup, want', STATE_MATRIX)
def test_the_route_table(setup, want):
    gh = GitHub()
    setup(gh)
    assert route(gh, TS, 47) == want
    # the full read agrees with the board card on every row
    assert board.after_staging({'labels': boards.read_review_labels(gh, TS, 47)}) == want


def test_a_cut_page_reads_every_page_and_a_whole_card_reads_nothing():
    gh = GitHub()
    _sixth_issue(gh)
    c = card(gh, TS, 47)
    assert c['route_complete'] is False and HR not in c['review_labels']
    assert boards.review_route(gh, c) == board.HUMAN_REVIEW
    assert [v.get('c') for q, v in gh.calls if q is boards.ROUTE_Q] == [None, '2', '4']
    gh = GitHub()
    _cross_repo_issue(gh)
    c = card(gh, TS, 47)
    assert c['route_complete'] is True and boards.review_route(gh, c) == board.HUMAN_REVIEW
    assert gh.calls == []  # one page held it all: no second read


def test_a_cut_label_page_is_read_in_the_issues_own_repo():
    gh = GitHub()
    _twelfth_label(gh)
    gh.labels[(TS, 12)] = []  # the same number in the PR's repo has no label
    boards.read_review_labels(gh, TS, 47)
    assert {(v['o'], v['r'], v['n']) for q, v in gh.calls if q is boards.LABELS_Q} == {
        ('tangentcode', 'methodology', 12)}


def test_a_label_added_after_promotion_routes_the_next_read():
    gh = GitHub()
    _no_label(gh)
    assert route(gh, TS, 47) == board.READY
    gh.labels[(TS, 9)] = [HR]  # Michal tags the issue after the PR left Staging
    assert route(gh, TS, 47) == board.HUMAN_REVIEW
    gh.closes[(TS, 47)] = filler(gh, TS, 6) + [(TS, 9)]  # also on the full-read path
    assert route(gh, TS, 47) == board.HUMAN_REVIEW


def test_a_label_michal_removed_in_backlog_routes_to_ready():
    gh = GitHub()
    _cross_repo_issue(gh)
    assert route(gh, TS, 47) == board.HUMAN_REVIEW
    gh.labels[(METH, 12)] = []  # Michal took the label off in Backlog
    assert route(gh, TS, 47) == board.READY
    gh.closes[(TS, 47)] = filler(gh, TS, 6) + [(METH, 12)]
    assert route(gh, TS, 47) == board.READY


def test_the_cache_card_reads_again_for_a_cross_repo_issue():
    """The board cache follows label events of its own repo's issues only, so a card with a
    closing issue in another repo is never routed from the cache alone."""
    gh = GitHub()
    _same_repo_issue(gh)
    node = gh.item(TS, 47)['content']
    assert boards.route_fields(node, trust_cross_repo=False)['route_complete'] is True
    gh.closes[(TS, 47)] = [(TS, 9), (METH, 12)]
    node = gh.item(TS, 47)['content']
    assert boards.route_fields(node)['route_complete'] is True
    assert boards.route_fields(node, trust_cross_repo=False)['route_complete'] is False


def test_the_promote_cards_carry_the_route_fields(monkeypatch):
    from tangentswarm import boardcache, promoted
    gh = GitHub()
    gh.closes[(PLAT, 47)] = [(PLAT, 9), (METH, 12)]
    gh.labels[(METH, 12)] = [HR]
    it = gh.item(PLAT, 47)
    it['fieldValueByName'] = {'optionId': board.DEFAULT.option[board.STAGING]}
    monkeypatch.setattr(boardcache, 'snapshot', lambda *a, **k: {'prs': [it], 'issues': []})
    cols, _ = promoted.read_board(gh)
    (c,) = cols[board.STAGING]
    assert c['repo'] == PLAT and c['route_complete'] is False
    assert boards.review_route(gh, c) == board.HUMAN_REVIEW  # read again: the cross-repo label counts


@pytest.mark.parametrize('stale', [False, True])
def test_a_stale_cache_card_reads_its_route_again(monkeypatch, stale):
    """A body edit can add or drop a "Fixes #N"; the cache only marks itself stale for it, and
    the movers still use a stale cache. Out of order: the cache says no label, GitHub says one."""
    from tangentswarm import boardcache, promoted
    gh = GitHub()
    gh.closes[(PLAT, 47)] = [(PLAT, 9)]
    it = gh.item(PLAT, 47)  # the cache's copy: no label anywhere
    it['fieldValueByName'] = {'optionId': board.DEFAULT.option[board.STAGING]}
    gh.closes[(PLAT, 47)] = [(PLAT, 9), (PLAT, 10)]  # the body edit the cache did not follow
    gh.labels[(PLAT, 10)] = [HR]
    snap = {'prs': [it], 'issues': []}
    if stale:
        snap['stale'] = 1.0
    monkeypatch.setattr(boardcache, 'snapshot', lambda *a, **k: snap)
    (c,) = promoted.read_board(gh)[0][board.STAGING]
    assert c['route_complete'] is (not stale)
    assert boards.review_route(gh, c) == (board.HUMAN_REVIEW if stale else board.READY)


# -- the paths that call it -------------------------------------------------------------------

def test_the_minbot_pass_routes_a_cross_repo_label_and_a_sixth_issue(monkeypatch):
    from test_boards import gate_cols
    for setup in (_cross_repo_issue, _sixth_issue):
        gh = GitHub()
        setup(gh)
        adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [card(gh, TS, 47)]})
        adv.g['gql'] = gh
        assert boardflow.minbot_repo(adv, 47, TS)
        assert moved == [('I47', board.AUTO_REVIEW, board.HUMAN_REVIEW)]
        from tangentswarm import readymerge
        assert readymerge.staged(TS, 47)['to'] == board.HUMAN_REVIEW


def test_a_failed_route_read_moves_nothing_and_records_nothing(monkeypatch):
    """Class 3: when the route cannot be read, the card stays and no staged route is written,
    so the next pass tries again."""
    from test_boards import gate_cols
    from tangentswarm import readymerge
    gh = GitHub()
    _sixth_issue(gh)
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [card(gh, TS, 47)]})

    def down(q, **v):
        raise RuntimeError('GraphQL 502')
    adv.g['gql'] = down
    with pytest.raises(RuntimeError):
        boardflow.minbot_repo(adv, 47, TS)
    assert moved == [] and readymerge.staged(TS, 47) == {}


def test_the_staging_place_reads_the_route_through_the_helper():
    from tangentswarm import stagingplace as S
    gh = GitHub()
    gh.closes[(PLAT, 5)] = filler(gh, PLAT, 6) + [(METH, 12)]
    gh.labels[(METH, 12)] = [HR]
    p = dict(number=5, repo=PLAT, head='h' * 40, review_labels=[], route_complete=False)
    assert not S.tagged(p) and S.tagged(p, gh) and S.destination(p, gh) == board.HUMAN_REVIEW
    p2, why = S.admit({board.AUTO_REVIEW: [p]}, {'5': {'head': 'h' * 40}}, gql=gh)
    assert p2 is p and HR in why


# -- the grep check (issue #242, item 3) ------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
HELPER = {'tangentswarm/board.py', 'tangentswarm/boards.py'}
READS = re.compile(r"""(item_human_review|after_staging)\(|['"]human-review['"]""")


def test_no_code_outside_the_helper_reads_the_human_review_label():
    files = sorted(ROOT.glob('tangentswarm/**/*.py')) + sorted(p for p in (ROOT / 'bin').iterdir() if p.is_file())
    bad = []
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if rel in HELPER:
            continue
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        bad += [f'{rel}:{i}: {line.strip()}' for i, line in enumerate(text.splitlines(), 1) if READS.search(line)]
    assert bad == [], ('read the route through boards.review_route (or boards.card_route / '
                       'boards.issue_tagged), not the label itself (tangentswarm #242):\n' + '\n'.join(bad))


def test_a_reread_in_the_fast_path_routes_from_the_new_labels(tmp_path, monkeypatch):
    """Codex on PR #300 (class 1): #5 is tagged and conflicts with Human Review #1, so it waits;
    #8 moves to Ready; the reread shows #1 gone and the label off #5 at the same head. #5 must
    go to Ready, not to Human Review from a route kept from the first read."""
    from tangentswarm import flow, promoted as P
    from test_promoted import G, H5, H8, LOG8, detail
    monkeypatch.setattr(flow, 'merge_commit', lambda s, a, b, m: f'{a}+{b}')
    monkeypatch.setattr(P.Promoter, '_pair_clean', lambda self, a, b: not (a == H5 and b == 'c' * 40))
    # #157 (PR #343): merge_hold reads GitHub mergeable; both PRs merge cleanly with main
    clean = {'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN'}
    g = G(tmp_path, details={5: dict(detail(5, H5), **clean), 8: dict(detail(8, H8), **clean)})
    g['OPT'] = {board.HUMAN_REVIEW: 'x', board.STAGING: 'y', board.READY: 'z'}
    (tmp_path / 'hr.log').write_text(LOG8)
    first = {board.HUMAN_REVIEW: [dict(number=1, head='c' * 40, item='I1')],
             board.STAGING: [dict(number=5, head=H5, item='I5', labels=[HR]),
                             dict(number=8, head=H8, item='I8', labels=[])]}
    after = {board.HUMAN_REVIEW: [], board.READY: [dict(number=8, head=H8, item='I8', labels=[])],
             board.STAGING: [dict(number=5, head=H5, item='I5', labels=[])]}
    reads = iter([after, after, after])
    assert P.Promoter(g=g).fast_path(first, reread=lambda: next(reads)) == [8, 5]
    assert g.moves == [('I8', board.READY), ('I5', board.READY)]
