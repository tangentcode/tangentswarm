"""tangentswarm #558: no whole-board read for each card, and one shared snapshot for each board.

On 2026-12-13 the board reads of swarm-advance and swarm-promoted used the whole GraphQL quota
of the minbot App (5000 points an hour). Each --minbot N event read the whole board to find one
card, and each pass and each sanity check read each board again, in every process.

The rules here:

  pr_item      the --minbot N event reads the one card of its PR from the PR itself.
  snapshot     boards.snapshot keeps the answer of boards.open_prs in one file for each board.
               Every program reads that file while it is younger than SNAP_TTL.
  events       a webhook delivery of the board (projects_v2_item, pull_request, issues) and
               each card move of the swarm are folded into the file (tangentswarm #902,
               tests/test_board_fold_matrix.py). A delivery with no time or number, as the
               short ones here, and a failed move make the next reader read the board again.
  movers       the snapshot gives the list of cards only. A mover reads its own card again
               right before the move, so an old snapshot never moves a card.

AGENTS.md classes: 1 (the card is read again before the move), 2 (two writers, one lock),
3 (a failed read keeps nothing), 4 (the file is keyed by owner and number), 5 (an event that
comes during a board read; an older read that ends after a newer one; the same event twice).
"""
import threading
import types

import pytest

from boardfake import pr_item_answer
from tangentswarm import board, boardflow, boards, sanity, webhook
from pairwise import pairs
from test_boardflow_matrix import Gql, node, run
from test_boards import B6, TS

AR, HR, RD, IP = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS
METH = 'tangentcode/methodology'
TTL = 90.0  # the TTL these tests set (never the default, never a deploy knob)


@pytest.fixture(autouse=True)
def ttl(monkeypatch):
    monkeypatch.setattr(boards, 'SNAP_TTL', TTL)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def down(q, **v):
    raise AssertionError('a board read ran: the snapshot was not used')


# -- the snapshot: one board read, shared ----------------------------------------------------

def test_a_second_reader_takes_the_kept_answer_with_no_board_read():
    gql = Gql([node(40, AR), node(41, RD)])
    first = boards.snapshot(gql, B6)
    assert gql.pages == 2 and first == boards.open_prs(Gql([node(40, AR), node(41, RD)]), B6)
    assert boards.snapshot(gql, B6) == first and gql.pages == 2  # the same program: no read
    assert boards.snapshot(down, B6) == first  # another program (its own gql): the same file


def test_the_snapshot_is_read_again_after_the_ttl():
    gql, clock = Gql([node(40, AR), node(41, RD)]), Clock()
    boards.snapshot(gql, B6, now=clock)
    clock.t += TTL - 1
    boards.snapshot(gql, B6, now=clock)
    assert gql.pages == 2  # younger than the TTL: kept
    clock.t += 1
    boards.snapshot(gql, B6, now=clock)
    assert gql.pages == 4  # at the TTL: one new board read
    boards.snapshot(gql, B6, now=clock)
    assert gql.pages == 4  # and that read is kept again


def test_max_age_zero_reads_the_board_and_keeps_the_new_answer():
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    gql.nodes = [node(40, RD), node(41, RD)]
    assert [p['number'] for p in boards.snapshot(gql, B6, max_age=0)[RD]] == [40, 41] and gql.pages == 4
    assert AR not in boards.snapshot(down, B6)  # the next reader sees the fresh answer


def test_ttl_zero_turns_the_snapshot_off(monkeypatch):
    monkeypatch.setattr(boards, 'SNAP_TTL', 0)
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    boards.snapshot(gql, B6)
    assert gql.pages == 4 and not boards.snap_path(B6).exists()


def test_invalidate_makes_the_next_reader_read_the_board():
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    assert boards.invalidate(B6)
    gql.nodes = [node(40, HR), node(41, RD)]
    assert [p['number'] for p in boards.snapshot(gql, B6)[HR]] == [40] and gql.pages == 4
    assert boards.snapshot(down, B6)[HR][0]['number'] == 40


def test_a_failed_board_read_keeps_nothing():
    """Class 3: the answer is kept only after the read succeeded."""
    def broken(q, **v):
        raise RuntimeError('GraphQL 502')
    with pytest.raises(RuntimeError):
        boards.snapshot(broken, B6)
    assert not boards.snap_path(B6).exists()
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    boards.invalidate(B6)
    with pytest.raises(RuntimeError):
        boards.snapshot(broken, B6)
    assert boards.snapshot(gql, B6)[AR][0]['number'] == 40 and gql.pages == 4  # the next pass reads again


def test_an_event_during_the_board_read_stops_the_old_answer_from_being_kept():
    """Class 5: a card moved while the read ran. The webhook marked the snapshot; the reader
    that began before the event must not write its old answer over the mark."""
    class Racing(Gql):
        def __call__(self, q, **v):
            got = super().__call__(q, **v)
            if self.pages == 1:
                boards.invalidate(B6)  # the event arrives between the two pages
            return got
    racing = Racing([node(40, AR), node(41, RD)])
    assert boards.snapshot(racing, B6)[AR][0]['number'] == 40  # the caller still gets its read
    gql = Gql([node(40, RD), node(41, RD)])
    assert AR not in boards.snapshot(gql, B6) and gql.pages == 2  # the next reader reads the board


def test_an_older_read_that_ends_later_does_not_replace_a_newer_one():
    """Class 5: reader A starts, reader B starts later and ends first. A's answer is older."""
    clock = Clock()
    newer = Gql([node(40, RD), node(41, RD)])

    class Slow(Gql):
        def __call__(self, q, **v):
            got = super().__call__(q, **v)
            if self.pages == 2:  # A has its (old) answer; B reads and keeps a newer one
                clock.t += 5
                boards.snapshot(newer, B6, max_age=0, now=clock)
                clock.t += 5
            return got
    assert AR in boards.snapshot(Slow([node(40, AR), node(41, RD)]), B6, now=clock)
    assert AR not in boards.snapshot(down, B6, now=clock)  # B's answer is the kept one


def test_two_writers_never_lose_an_invalidate():
    """Class 2: the read, the change and the write of the file are under one lock."""
    rounds, errors = 40, []

    def work():
        try:
            for _ in range(rounds):
                assert boards.invalidate(B6)
        except Exception as e:  # pragma: no cover
            errors.append(e)
    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and boards._read_snap(boards.snap_path(B6))['gen'] == rounds * len(threads)


def test_the_same_project_number_of_two_owners_has_two_snapshots():
    """Class 4: the key is the owner and the number, never the bare number."""
    other = types.SimpleNamespace(number=B6.number, owner='another-org', repos=B6.repos, id='PVT_other',
                                  option=B6.option, staging=False)
    assert boards.snap_path(B6) != boards.snap_path(other)
    assert boards.snap_path(B6) != boards.snap_path(B6, org='another-org')
    boards.snapshot(Gql([node(40, AR), node(41, RD)]), B6)
    theirs = Gql([node(50, HR), node(51, HR)])
    assert list(boards.snapshot(theirs, other)) == [HR] and theirs.pages == 2  # not B6's answer
    boards.invalidate(other)
    assert boards.snapshot(down, B6)[AR][0]['number'] == 40  # their event does not touch ours


def test_two_boards_have_two_snapshots():
    for b in board.BOARDS:
        for c in board.BOARDS:
            assert (boards.snap_path(b) == boards.snap_path(c)) == (b is c)


def test_a_bad_snapshot_file_is_not_an_error():
    path = boards.snap_path(B6)
    path.parent.mkdir(parents=True)
    path.write_text('{not json')
    gql = Gql([node(40, AR), node(41, RD)])
    assert boards.snapshot(gql, B6)[AR][0]['number'] == 40 and gql.pages == 2
    path.write_text('[1, 2]')
    assert boards.snapshot(gql, B6)[AR][0]['number'] == 40 and gql.pages == 4


def test_a_snapshot_directory_that_cannot_be_written_is_not_an_error(tmp_path, monkeypatch):
    blocker = tmp_path / 'a-file'
    blocker.write_text('x')
    monkeypatch.setattr(boards, 'SNAP_DIR', blocker / 'under-a-file')
    gql = Gql([node(40, AR), node(41, RD)])
    assert boards.snapshot(gql, B6)[AR][0]['number'] == 40
    assert boards.snapshot(gql, B6)[AR][0]['number'] == 40 and gql.pages == 4  # as before #558: each call reads
    assert boards.invalidate(B6) is False and boards.note_event('pull_request', {'repository': {'full_name': TS}}) == []


def test_the_sanity_check_reads_each_board_from_the_snapshot():
    gql = Gql([node(40, AR), node(41, RD)])
    first = sanity.cards_from_board(gql, B6)
    assert sanity.cards_from_board(down, B6) == first and gql.pages == 2
    assert sorted((c['n'], c['col']) for c in first) == [(40, AR), (41, RD)]


def statusless(n, repo=TS):
    """An open PR card with no Status value: board.column gives None."""
    return dict(node(n, AR, repo=repo), fieldValueByName=None)


def test_a_card_with_no_status_keeps_the_none_column_through_the_snapshot():
    """Codex on PR #560: a JSON object turned the key None into the string 'null'. The first
    (uncached) answer, the kept answer and boards.open_prs give the same keys."""
    nodes = [statusless(40), node(41, RD)]
    plain = boards.open_prs(Gql(nodes), B6)
    assert None in plain and plain[None][0]['number'] == 40
    gql = Gql(nodes)
    first = boards.snapshot(gql, B6)
    kept = boards.snapshot(down, B6)
    assert first == plain and kept == plain and gql.pages == 2
    assert set(first) == set(kept) == {None, RD} and 'null' not in kept
    assert boards.snapshot(gql, B6, max_age=0) == plain


def test_the_sanity_check_sees_a_card_with_no_status_as_such_from_the_snapshot():
    nodes = [statusless(40), node(41, RD)]
    want = [dict(board=B6.number, kind='pr', repo=p['repo'], n=p['number'], col=col, draft=bool(p['draft']),
                 branch=p.get('branch'), labels=set(p.get('labels') or ()), closes=None,
                 route_labels=set(p.get('review_labels') or ()))
            for col, rows in boards.open_prs(Gql(nodes), B6).items() for p in rows]
    first = sanity.cards_from_board(Gql(nodes), B6)
    kept = sanity.cards_from_board(down, B6)
    assert first == want and kept == want
    assert [c['col'] for c in kept if c['n'] == 40] == [None]


@pytest.mark.parametrize('where', ['pr', 'issue', 'cross-repo issue', 'none'])
def test_the_sanity_check_sees_the_cloud_label_from_the_snapshot(where):
    """tangentswarm #1046: the `cloud` label of a PR, or of an issue it closes in any repo, is in the first
    answer and in the kept one, so neither pass has a no-live-claude finding for the PR."""
    cloud = {'nodes': [{'name': 'cloud'}]}
    it = node(42, board.IN_PROGRESS)
    it['content'] = dict(it['content'], isDraft=True, labels=cloud if where == 'pr' else {'nodes': []},
                         closingIssuesReferences={'nodes': [
                             {'number': 9, 'labels': cloud if 'issue' in where else {'nodes': []},
                              'repository': {'nameWithOwner': 'tangentcode/methodology' if 'cross' in where else TS}}]})
    want = [('no-live-claude', 42)] if where == 'none' else []
    for gql in (Gql([it]), down):  # the board read, then the kept answer with no read
        found = sanity.check(sanity.cards_from_board(gql, B6), [])
        assert [(f['rule'], f['n']) for f in found] == want

def test_a_snapshot_file_of_another_form_is_read_again():
    """A kept answer that is not the list of [column, cards] pairs is never used."""
    import json
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    path = boards.snap_path(B6)
    d = json.loads(path.read_text())
    for bad in ({'null': []}, [['x']], [[5, []]], [[AR, 'rows']]):
        path.write_text(json.dumps(dict(d, cols=bad)))
        pages = gql.pages
        assert boards.snapshot(gql, B6)[AR][0]['number'] == 40 and gql.pages == pages + 2


# -- pr_item: one card, read from its PR -----------------------------------------------------

def test_pr_item_gives_the_card_of_the_board_read():
    nodes = [node(40, AR, ['human-review']), node(41, RD), node(42, HR, repo=METH)]
    cols = boards.open_prs(Gql(nodes), B6)
    for col, rows in cols.items():
        for p in rows:
            gql = Gql(nodes)
            assert boards.pr_item(gql, B6, p['repo'], p['number']) == (col, p)
            assert gql.pages == 0 and gql.prs == [(p['repo'], p['number'])]


PR_ITEM_ROWS = [
    ('no such pull request', [node(40, AR)], 99, TS, {}),
    ('the same number in the other repo', [node(40, AR, repo=METH)], 40, TS, {}),
    ('a closed pull request', [node(40, AR, state='CLOSED')], 40, TS, {}),
    ('a merged pull request', [node(40, AR, state='MERGED')], 40, TS, {}),
    ('an archived card', [dict(node(40, AR), isArchived=True)], 40, TS, {}),
    ('a card on another project only', [node(40, AR)], 40, TS, {'project': 'PVT_someone_else'}),
]


@pytest.mark.parametrize('cell,nodes,n,repo,kw', PR_ITEM_ROWS, ids=[r[0] for r in PR_ITEM_ROWS])
def test_pr_item_gives_no_card(cell, nodes, n, repo, kw):
    def gql(q, **v):
        assert q == boards.PR_ITEM_Q
        b = types.SimpleNamespace(id=kw['project']) if kw.get('project') else B6
        return pr_item_answer(nodes, v, b)
    assert boards.pr_item(gql, B6, repo, n) == (None, None)


def test_pr_item_reads_the_board_when_the_pr_has_more_project_items_than_one_page():
    """The card of this board may be on the next page: the answer is never 'no card' from a
    cut read. The board is read now, and that read is kept."""
    class Cut(Gql):
        def __call__(self, q, **v):
            if q == boards.PR_ITEM_Q:
                got = pr_item_answer(self.nodes, v, types.SimpleNamespace(id='PVT_someone_else'), more=True)
                return got
            return super().__call__(q, **v)
    gql = Cut([node(40, AR), node(41, RD)])
    boards.snapshot(Gql([node(40, RD), node(41, RD)]), B6)  # an old snapshot: 40 not in Auto Review yet
    col, card = boards.pr_item(gql, B6, TS, 40)
    assert col == AR and card['number'] == 40 and gql.pages == 2
    assert boards.pr_item(gql, B6, TS, 99) == (None, None)
    assert boards.snapshot(down, B6)[AR][0]['number'] == 40


# -- the events and the moves keep the snapshot current --------------------------------------

def item_event(project_id, action='edited'):
    return {'action': action, 'projects_v2_item': {'project_node_id': project_id, 'node_id': 'I40',
                                                   'content_type': 'PullRequest'},
            'changes': {'field_value': {'field_name': 'Status'}}}


OTHER = next((b for b in board.BOARDS if b is not B6 and b is not board.DEFAULT), board.DEFAULT)
EVENT_ROWS = [
    # (cell, event, payload, the boards whose snapshot becomes old)
    ('a card move on the board', 'projects_v2_item', item_event(B6.id), [B6]),
    ('a new card on the board', 'projects_v2_item', item_event(B6.id, 'created'), [B6]),
    ('a card move on another swarm board', 'projects_v2_item', item_event(OTHER.id), [OTHER]),
    ('a card move on a project the swarm does not run', 'projects_v2_item', item_event('PVT_unknown'), []),
    ('a new head', 'pull_request', {'action': 'synchronize', 'repository': {'full_name': TS}}, [B6]),
    ('a label on a pull request', 'pull_request', {'action': 'labeled', 'repository': {'full_name': METH}},
     [board.for_repo(METH)]),
    ('a merge', 'pull_request', {'action': 'closed', 'repository': {'full_name': TS}}, [B6]),
    ('a label on an issue', 'issues', {'action': 'labeled', 'repository': {'full_name': TS}}, [B6]),
    ('a pull request of a repo on no board', 'pull_request',
     {'action': 'opened', 'repository': {'full_name': 'tangentcode/other'}}, []),
    ('a comment: no card data', 'issue_comment', {'action': 'created', 'repository': {'full_name': TS}}, []),
    ('a check run: no card data', 'check_run', {'action': 'completed', 'repository': {'full_name': TS}}, []),
]


@pytest.mark.parametrize('cell,event,payload,old', EVENT_ROWS, ids=[r[0] for r in EVENT_ROWS])
def test_a_delivery_marks_the_snapshot_of_its_board_only(cell, event, payload, old):
    gqls = {}
    for b in board.BOARDS:
        gqls[b.number] = Gql([node(40, AR, repo=b.repos[0]), node(41, RD, repo=b.repos[0])])
        boards.snapshot(gqls[b.number], b)
    assert boards.note_event(event, payload) == old
    for b in board.BOARDS:
        boards.snapshot(gqls[b.number], b)
        assert gqls[b.number].pages == (4 if b in old else 2), b.number


def test_the_webhook_marks_the_snapshot_when_a_delivery_arrives(monkeypatch):
    from tangentswarm import boardcache
    monkeypatch.setattr(boardcache, 'apply_event', lambda event, payload: None)
    monkeypatch.setattr(sanity, 'poke', lambda *a, **k: None)
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    webhook._arrived('projects_v2_item', item_event(B6.id))
    boards.snapshot(gql, B6)
    assert gql.pages == 4


def test_the_same_delivery_twice_and_a_late_delivery_only_cost_one_more_read():
    """Class 5: a duplicate or a late event can never make the snapshot wrong: it only makes
    the next reader read the board."""
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)
    for _ in range(2):
        boards.note_event('projects_v2_item', item_event(B6.id))
    gql.nodes = [node(40, RD), node(41, RD)]
    assert AR not in boards.snapshot(gql, B6) and gql.pages == 4
    boards.note_event('projects_v2_item', item_event(B6.id))  # late: the read above has its change already
    assert AR not in boards.snapshot(gql, B6) and gql.pages == 6
    assert AR not in boards.snapshot(down, B6)


def test_a_card_move_of_the_swarm_is_in_the_snapshot_with_no_board_read():
    """tangentswarm #902: before, the move made the next reader read the whole board."""
    gql, calls = Gql([node(40, AR), node(41, RD)]), []
    boards.snapshot(gql, B6)
    board._move({}, 'I40', RD, sh=lambda argv: calls.append(argv), b=B6)
    assert calls and calls[0][:3] == ['gh', 'project', 'item-edit']
    cols = boards.snapshot(down, B6)
    assert [p['number'] for p in cols[RD]] == [40, 41] and AR not in cols


def test_a_failed_card_move_marks_the_snapshot_too():
    """Class 3: a move that failed may have reached GitHub (a timeout after the write). The
    snapshot is not trusted after it: the next reader reads the board."""
    gql = Gql([node(40, AR), node(41, RD)])
    boards.snapshot(gql, B6)

    def failing(argv):
        return types.SimpleNamespace(returncode=1, stderr='HTTP 502', stdout='')
    with pytest.raises(RuntimeError):
        board._move({}, 'I40', RD, sh=failing, b=B6)
    boards.snapshot(gql, B6)
    assert gql.pages == 4


# -- the state matrix: the board pass over the shared snapshot -------------------------------

FULL = [40, 41, 42, 43, 44, 45]
READY_HEADS = {
    'ready empty': [],
    'ready head unlabeled': [node(30, RD), node(31, RD, ['human-review'])],
    'ready head human-review': [node(31, RD, ['human-review']), node(30, RD)],
}
AUTO = {
    'auto review empty': ([], [], []),
    'auto review partly full': ([node(40, AR), node(41, AR, ['human-review'])], [40, 41], [('I40', RD), ('I41', HR)]),
    'auto review full': ([node(n, AR, ['human-review'] if n % 2 else []) for n in FULL], FULL,
                         [(f'I{n}', HR if n % 2 else RD) for n in FULL]),
}
# (cell, board, board nodes, snapshot: 'fresh' | 'none' | 'old' | 'marked' | 'off', passed, moves)
STATE_MATRIX = [
    (f'p6, {a}, {r}, snapshot {s}', B6, nodes + READY_HEADS[r] + [node(60, HR), node(61, HR)], s, passed, moves)
    for (a, (nodes, passed, moves)), r, s in pairs(
        AUTO.items(), READY_HEADS, ('fresh', 'none', 'old', 'marked', 'off'))
] + [
    (f'p4 (staging board), snapshot {s}', board.DEFAULT, [node(40, AR), node(41, AR)], s, [], [])
    for s in ('fresh', 'none', 'off')
]


@pytest.mark.parametrize('cell,b,nodes,snap,passed,moves', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_board_pass_state_matrix(monkeypatch, cell, b, nodes, snap, passed, moves):
    """Each cell gives the same moves with and without a kept snapshot. With a fresh snapshot
    the pass reads no board page; each move still reads its own card."""
    nodes = nodes if len(nodes) > 1 else nodes + [node(70, IP), node(71, IP)]  # the fake board has two pages
    adv, moved, gql = run(monkeypatch, nodes)
    clock = Clock()
    if snap == 'off':
        monkeypatch.setattr(boards, 'SNAP_TTL', 0)
    if snap in ('fresh', 'old', 'marked') and not b.staging:
        boards.snapshot(Gql(nodes), b, now=clock)  # another program read the board before
    if snap == 'old':
        clock.t += TTL
    if snap == 'marked':
        boards.invalidate(b)
    snapshot = boards.snapshot
    monkeypatch.setattr(boards, 'snapshot', lambda g, bb, **kw: snapshot(g, bb, now=clock, **kw))
    assert boardflow.board_pass(adv, b) == passed
    assert [(m[0], m[2]) for m in moved] == moves and all(m[1] == AR for m in moved)
    assert gql.pages == (0 if b.staging or snap == 'fresh' else 2)
    assert gql.items == [m[0] for m in moves]  # class 1: each moved card was read again first


# (cell, the snapshot's nodes, the board now, later card reads, passed, moves)
STALE_ROWS = [
    ('the card left auto review after the snapshot', [node(40, AR), node(41, AR)], None,
     {'I40': node(40, HR)}, [41], [('I41', RD)]),
    ('the card closed after the snapshot', [node(40, AR), node(41, AR)], None,
     {'I40': node(40, AR, state='CLOSED')}, [41], [('I41', RD)]),
    ('the card is gone after the snapshot', [node(40, AR), node(41, AR)], None, {'I40': None}, [41], [('I41', RD)]),
    ('the card got the human-review label after the snapshot', [node(40, AR), node(41, AR)], None,
     {'I40': node(40, AR, ['human-review'])}, [40, 41], [('I40', HR), ('I41', RD)]),
    ('the card lost the human-review label after the snapshot', [node(40, AR, ['human-review']), node(41, AR)], None,
     {'I40': node(40, AR)}, [40, 41], [('I40', RD), ('I41', RD)]),
    ('a ready card in the snapshot is never moved', [node(40, RD), node(41, RD, ['human-review'])], None,
     {'I40': node(40, AR)}, [], []),
]


@pytest.mark.parametrize('cell,kept,now_nodes,later,passed,moves', STALE_ROWS, ids=[r[0] for r in STALE_ROWS])
def test_an_old_snapshot_never_moves_a_card_on_what_it_holds(monkeypatch, cell, kept, now_nodes, later, passed, moves):
    """Class 1: the snapshot is the list only. The column, the state and the labels a move
    acts on come from the card's own read, right before the move."""
    adv, moved, gql = run(monkeypatch, now_nodes or kept, later)
    boards.snapshot(Gql(kept), B6)
    assert boardflow.board_pass(adv, B6) == passed
    assert [(m[0], m[2]) for m in moved] == moves and gql.pages == 0


def test_a_card_the_snapshot_does_not_hold_yet_is_checked_by_its_event(monkeypatch):
    """A card that came to Auto Review after the snapshot: the pass does not see it, and its
    --minbot event checks it at once from the PR itself, with no board read."""
    adv, moved, gql = run(monkeypatch, [node(40, AR), node(41, RD)])
    boards.snapshot(Gql([node(40, IP), node(41, RD)]), B6)
    assert boardflow.board_pass(adv, B6) == [] and moved == []
    assert boardflow.minbot_repo(adv, 40, TS)
    assert [(m[0], m[2]) for m in moved] == [('I40', RD)] and gql.pages == 0 and gql.prs == [(TS, 40)]


def test_the_next_pass_sees_the_move_of_the_event_check_with_no_board_read(monkeypatch):
    """The real board.move_card path of a board without staging updates the snapshot (#902)."""
    adv, moved, gql = run(monkeypatch, [node(40, AR), node(41, RD)])
    boards.snapshot(Gql([node(40, AR), node(41, RD)]), B6)
    assert boardflow.board_pass(adv, B6) == [40] and gql.pages == 0
    board._move({}, 'I40', RD, sh=lambda argv: None, b=B6)  # what board.move_card runs for the move
    gql.nodes = [node(40, RD), node(41, RD)]
    assert boardflow.board_pass(adv, B6) == [] and gql.pages == 0
