"""tangentswarm #741: the Merge Queue column, between Auto Review and Staging.

A PR that passed the MinBot check waits for the Merging place in Merge Queue, on a board with a
staging site and an option id for the column. Without the id it waits in Auto Review, as before.
The state matrix: the Staging column empty or full; the Ready head unlabeled or human-review;
Merge Queue empty, partly full (one PR) and full (several PRs, fast-track and first come first
served); legacy waiting PRs left in Auto Review; the column on and off; Project 4 and Project 6.
"""
import pytest

from tangentswarm import advance as A
from tangentswarm import board, status_api
from tangentswarm import stagingplace as S

from test_stagingplace import G, F, card, place
from test_webhook import CODEX_REVIEW, Fake as WebhookFake, codex_pr
from tangentswarm import webhook as W

H, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40
AR, MQ, ST, RD, HR, IP = (board.AUTO_REVIEW, board.MERGE_QUEUE, board.STAGING, board.READY,
                          board.HUMAN_REVIEW, board.IN_PROGRESS)
OPT = 'opt-merge-queue-test'


@pytest.fixture(autouse=True)
def tests_set(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


@pytest.fixture
def mq(monkeypatch):
    """Turn the Merge Queue column on for Project 4 (the example config has no id for it)."""
    turn_on(monkeypatch)


def turn_on(monkeypatch):
    monkeypatch.setitem(board.DEFAULT.option, MQ, OPT)
    monkeypatch.setitem(board.OPTION, MQ, OPT)
    monkeypatch.setitem(board.BY_ID, OPT, MQ)


def reader(cols, override=None):
    """place_card: a fresh read that matches the board read, unless override says else."""
    where = {c['number']: (col, c) for col, cs in cols.items() for c in cs}
    override = override or {}

    def read(repo, n):
        if n in override:
            return override[n]
        col, c = where[n]
        return dict(state='OPEN', draft=bool(c.get('draft')), head=c['head'], item=c['item'], col=col)
    return read


def wait_on(*pairs):
    for n, head, since in pairs:
        S.note_waiting(n, head, now=since)


# -- the board and its column ------------------------------------------------------------

def test_the_column_sits_between_auto_review_and_staging_and_is_optional():
    # tangentswarm #795: Pre-Merge sits between Auto Review and Merge Queue
    assert board.COLUMNS.index(AR) + 2 == board.COLUMNS.index(board.PRE_MERGE) + 1 == board.COLUMNS.index(MQ) \
        < board.COLUMNS.index(ST)
    assert MQ in board.OPTIONAL_COLS
    assert not board.DEFAULT.merge_queue and board.DEFAULT.queue_col == AR  # the example has no id


@pytest.mark.parametrize('staging, option, want', [
    (True, OPT, True),     # Project 4 with the option id
    (True, None, False),   # Project 4 before the option is wired
    (False, OPT, False),   # Project 6 (no staging site): the MinBot pass routes to Ready
    (False, None, False),
], ids=['p4 on', 'p4 off', 'p6 with id', 'p6 off'])
def test_the_board_axis(staging, option, want):
    opts = {c: f'o-{c}' for c in board.COLUMNS if c != MQ}
    if option:
        opts[MQ] = option
    b = board.Board(9, 'P9', 'SF', opts, ['tangentcode/x'], staging)
    assert b.merge_queue is want and b.queue_col == (MQ if want else AR)


# -- the state matrix of the place ---------------------------------------------------------
# (id, column on, cols, waiting [(n, head, since)], want moves, want g.moves)

A5, B6, C7 = card(5), card(6, head=H2), card(7, head=H3)
FT7 = card(7, head=H3, labels=['fast-track'])
HR6 = card(6, head=H2, labels=['human-review'])

STATE_MATRIX = [
    ('mq empty, staging empty', True, {MQ: []}, [], [], []),
    ('mq one, staging empty', True, {MQ: [A5]}, [(5, H, 10)], [(5, ST)], [('I5', ST)]),
    ('mq one, staging full', True, {ST: [card(4)], MQ: [A5]}, [(5, H, 10)], [], []),
    ('mq full, first come first served', True, {MQ: [A5, B6, C7]}, [(5, H, 30), (6, H2, 10), (7, H3, 20)],
     [(6, ST)], [('I6', ST)]),
    ('mq full, fast-track first', True, {MQ: [A5, B6, FT7]}, [(5, H, 10), (6, H2, 20), (7, H3, 30)],
     [(7, ST)], [('I7', ST)]),
    ('mq ai, ready head unlabeled', True, {RD: [card(3)], MQ: [A5]}, [(5, H, 10)], [], []),
    ('mq ai, ready head human-review', True, {RD: [card(3, labels=['human-review'])], MQ: [A5]}, [(5, H, 10)],
     [(5, ST)], [('I5', ST)]),
    ('mq mixed, ready head unlabeled', True, {RD: [card(3)], MQ: [A5, HR6]}, [(5, H, 10), (6, H2, 20)],
     [(6, ST)], [('I6', ST)]),
    ('legacy waiting in auto review, staging empty', True, {AR: [A5]}, [(5, H, 10)],
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    ('legacy waiting in auto review, staging full', True, {ST: [card(4)], AR: [A5]}, [(5, H, 10)],
     [(5, MQ)], [('I5', MQ)]),
    ('auto review, no pass', True, {AR: [A5]}, [], [], []),
    ('auto review, pass on an old head', True, {AR: [A5]}, [(5, H2, 10)], [], []),
    ('mq, head moved', True, {MQ: [A5]}, [(5, H2, 10)], [(5, AR)], [('I5', AR)]),
    ('mq, no waiting record', True, {MQ: [A5]}, [], [(5, AR)], [('I5', AR)]),
    ('column off, waiting in auto review', False, {AR: [A5]}, [(5, H, 10)], [(5, ST)], [('I5', ST)]),
    ('column off, staging full', False, {ST: [card(4)], AR: [A5]}, [(5, H, 10)], [], []),
    ('column off, ready head unlabeled', False, {RD: [card(3)], AR: [A5]}, [(5, H, 10)], [], []),
]


@pytest.mark.parametrize('name, on, cols, waiting, want, want_g', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_each_cell_of_the_state_matrix(monkeypatch, name, on, cols, waiting, want, want_g):
    if on:
        turn_on(monkeypatch)
    wait_on(*waiting)
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert moved == want and g.moves == want_g


def test_the_pr_enters_staging_from_merge_queue(mq):
    wait_on((5, H, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({MQ: [A5]})
    place(g, f, out).run({MQ: [A5]})
    assert f"place: #5 {MQ} -> Merging: the place is free" in out
    assert S.load()['waiting'] == {} and S.load()['current']['pr'] == 5


def test_a_record_of_a_pr_in_merge_queue_is_kept_and_one_that_left_is_dropped(mq):
    wait_on((5, H, 10), (6, H2, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({ST: [card(4)], MQ: [A5]})
    place(g, f, out).run({ST: [card(4)], MQ: [A5]})
    assert set(S.load()['waiting']) == {'5'}


# -- class 1: the card changed between the board read and the move --------------------------

def test_a_legacy_card_that_moved_since_the_board_read_is_not_moved(mq):
    wait_on((5, H, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({AR: [A5]}, {5: dict(state='OPEN', head=H2, item='I5', col=AR)})
    assert place(g, f, out).run({AR: [A5]}) == []
    assert g.moves == [] and any('changed since the board read' in line for line in out)


def test_a_head_move_is_not_bounced_when_the_card_waits_on_its_new_head_after_all(mq):
    """A MinBot pass on the new head came between the board read and the move."""
    wait_on((5, H2, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({MQ: [A5]}, {5: dict(state='OPEN', head=H2, item='I5', col=MQ)})
    assert place(g, f, out).run({ST: [card(4)], MQ: [A5]}) == []
    assert g.moves == [] and S.load()['waiting']['5']['head'] == H2


def test_a_card_that_left_merge_queue_is_not_moved_back(mq):
    g, f, out = G(), F(), []
    g['place_card'] = reader({MQ: [A5]}, {5: dict(state='OPEN', head=H2, item='I5', col=IP)})
    assert place(g, f, out).run({MQ: [A5]}) == [] and g.moves == []


def test_a_failed_read_moves_nothing_and_keeps_the_record(mq):
    wait_on((5, H, 10))
    g, f, out = G(), F(), []

    def boom(repo, n):
        raise RuntimeError('gql down')
    g['place_card'] = boom
    assert place(g, f, out).run({AR: [A5]}) == [] and g.moves == []
    assert S.load()['waiting']['5']['head'] == H


# -- class 3 and 6: a failed move records nothing and keeps the retry --------------------------

def test_a_failed_move_to_merge_queue_keeps_the_record_and_the_next_pass_moves_it(mq):
    wait_on((5, H, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({AR: [A5]})
    g['move'] = lambda item, col: (_ for _ in ()).throw(RuntimeError('item-edit failed'))
    assert place(g, f, out).run({AR: [A5]}) == []
    assert S.load()['waiting']['5']['head'] == H and S.load()['current'] is None
    assert any(f'not moved to {MQ}' in line for line in out)
    g2 = G()
    g2['place_card'] = reader({AR: [A5]})
    assert place(g2, F(), []).run({AR: [A5]}) == [(5, MQ), (5, ST)]


def test_a_failed_move_back_to_auto_review_keeps_the_card_out_of_the_place(mq):
    wait_on((5, H2, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({MQ: [A5]})
    g['move'] = lambda item, col: (_ for _ in ()).throw(RuntimeError('boom'))
    assert place(g, f, out).run({MQ: [A5]}) == []
    assert S.load()['current'] is None and S.load()['waiting']['5']['head'] == H2


def test_a_head_that_moved_at_entry_goes_back_to_auto_review(mq):
    """no_entry reads the PR again: a new head since the board read is SKIP; in Merge Queue the
    card goes back to Auto Review at once."""
    wait_on((5, H, 10))
    g, f, out = G(), F(), []
    g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': H2, 'files': {'nodes': []}}
    g['place_card'] = reader({MQ: [A5]}, {5: dict(state='OPEN', head=H2, item='I5', col=MQ)})
    assert place(g, f, out).run({MQ: [A5]}) == [(5, AR)]
    assert g.moves == [('I5', AR)] and '5' not in S.load()['waiting']


def test_a_pr_with_no_closing_link_goes_back_from_merge_queue(mq):
    wait_on((5, H, 10))
    g, f, out = G(), F(), []
    g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': H, 'closingIssuesReferences': {'nodes': []},
                                          'author': {'login': 'x'}, 'files': {'nodes': []}}
    g['place_card'] = reader({MQ: [A5]})
    moved = place(g, f, out).run({MQ: [A5]})
    assert moved == [(5, IP)] and f.failed and f.failed[0][0] == 5


def test_dry_run_moves_nothing_and_saves_nothing(mq):
    wait_on((5, H, 10))
    g, f, out = G(), F(), []
    g['place_card'] = reader({AR: [A5]})
    S.Place(g, f, dry_run=True, out=out.append).run({AR: [A5]})
    assert g.moves == [] and S.load()['current'] is None
    assert any(f'would move #5 {AR} -> {MQ}' in line for line in out)


# -- the MinBot pass (advance.py) ----------------------------------------------------------

def adv_with(monkeypatch, read, fail=None):
    from minbotfake import codex_read
    monkeypatch.setattr(A.Advance, 'full_check', lambda self, n, place=False: None)
    monkeypatch.setattr(A, 'check_runs', lambda head, repo=None: [])
    monkeypatch.setattr(board, 'pr_card', lambda gql, repo, n, b=None: read(n))
    out, moves = [], []

    def move(item, col):
        if fail:
            raise RuntimeError(fail)
        moves.append((item, col))
    adv = A.Advance(g={'move': move, 'OPT': {c: c for c in board.COLUMNS}, 'gql': None}, out=out.append,
                    minbot=lambda *a: None)
    return adv, out, moves, {7: codex_read(7, head=H)}


def test_a_minbot_pass_moves_the_card_to_merge_queue(monkeypatch, mq):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR))
    assert adv.minbot_pass({AR: [card(7)]}, details=d), adv.why
    assert moves == [('I7', MQ)] and S.waiting_on(7, H)
    assert out[-1] == f"MinBot-pass #7 at {H[:8]}: {AR} -> {MQ}, waits for the Merging place"


def test_a_minbot_pass_without_the_column_keeps_the_card_in_auto_review(monkeypatch):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: pytest.fail('no read without the column'))
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert moves == [] and out[-1] == f"MinBot-pass #7 at {H[:8]}: waits in Auto Review for the Merging place"


@pytest.mark.parametrize('now', [
    dict(state='OPEN', head=H2, item='I7', col=AR),   # a new head came after the check
    dict(state='OPEN', head=H, item='I7', col=IP),    # a person moved the card
    dict(state='CLOSED', head=H, item='I7', col=AR),  # the PR was closed
], ids=['new head', 'moved', 'closed'])
def test_a_minbot_pass_does_not_move_a_card_that_changed(monkeypatch, mq, now):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: now)
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert moves == [] and f'not moved to {MQ}' in out[-1]


def test_a_failed_move_after_the_pass_is_said_and_the_place_moves_it_later(monkeypatch, mq):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR),
                                  fail='item-edit failed')
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert moves == [] and 'the place moves it' in out[-1] and S.waiting_on(7, H)
    g = G()
    g['place_card'] = reader({ST: [card(4)], AR: [card(7)]})
    assert place(g, F(), []).run({ST: [card(4)], AR: [card(7)]})[:1] == [(7, MQ)]


def test_a_pr_that_waits_in_merge_queue_is_not_checked_again(monkeypatch, mq):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR))
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert not adv.minbot_pass({AR: [card(7)]}, details={})


def test_the_auto_review_pass_sends_back_a_merge_queue_pr_too(monkeypatch, mq):
    seen = []
    c = A.Cascade.__new__(A.Cascade)
    c.out = lambda line: None
    c.ar_details = lambda ar: ({p['number']: {'headRefOid': p['head'], 'state': 'OPEN'} for p in ar}, set())
    c.open_prs_once = lambda: (lambda: [])
    c.back_to_rework = lambda p, d: seen.append((p['number'], p.get('col'))) or 'sent back'
    c.retry_minbot = lambda *a, **kw: None
    monkeypatch.setattr(A, 'load_failed', lambda: {})
    A.Cascade.auto_review(c, {AR: [card(5)], MQ: [card(6, head=H2)]})
    assert seen == [(5, None), (6, MQ)]


# -- the webhook: a new head in Merge Queue ----------------------------------------------------

def test_a_new_head_in_merge_queue_goes_back_to_auto_review_and_wakes_the_cascade(monkeypatch, mq):
    ex = WebhookFake(col=MQ, full=dict(codex_pr(), isDraft=False))
    ex.run(W.Action('handoff', 7, args={'push': True}))
    assert ex.calls[0][-1] == board.OPTION[AR]
    assert CODEX_REVIEW in ex.calls and ex.cascades == [1]


# -- the status API --------------------------------------------------------------------------

def test_the_status_api_shows_the_column_only_where_it_is_configured(monkeypatch):
    off = [p['key'] for p in status_api.places(board.DEFAULT, [])]
    assert MQ not in off
    turn_on(monkeypatch)
    on = [p['key'] for p in status_api.places(board.DEFAULT, [])]
    assert on.index(AR) + 1 == on.index(MQ) and on.index(MQ) < on.index(ST)


def test_the_transitions_go_auto_review_merge_queue_staging(monkeypatch):
    def steps(b):
        return {t['name']: (t['from'], t['to']) for t in status_api.transitions(b)['transitions']}
    off = steps(board.DEFAULT)
    assert off['MinBot pass'] == ([AR], AR) and off['to Merging'] == ([AR], ST)
    assert 'new head in Merge Queue' not in off
    turn_on(monkeypatch)
    on = steps(board.DEFAULT)
    assert on['MinBot pass'] == ([AR], MQ) and on['to Merging'] == ([MQ], ST)
    assert on['new head in Merge Queue'] == ([MQ], AR)
    assert MQ in on['back to work'][0]
    assert MQ in on['needs input'][0] and MQ not in off['needs input'][0]  # Codex on PR #742
