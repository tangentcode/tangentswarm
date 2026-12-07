"""tangentswarm #355 (Michal 2026-12-07, methodology #274): a free worker slot goes to
(1) a methodology board (Project 6) ticket, then (2) a fast-track ticket of another board,
then (3) a regular ticket of another board. One test per step, for the cross-board fill
(p6merge.pull_all) and for the launch retry (p6launch.held_order / retry_held).
No network: every board read, count and launch is a fake."""
import pytest

from tangentswarm import board, p6cap, p6launch as L, p6merge as M

TS, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'
TANCO = 'tangentcode/tanco'
B6 = board.for_repo(TS)


def b8():
    return board.Board(8, 'PVT_8', 'F8', {c: f'o8-{c}' for c in board.COLUMNS}, [TANCO], False)


@pytest.fixture
def two_boards(monkeypatch):
    b = b8()
    # board 8 is listed BEFORE Project 6: the old per-board pull let it take every slot
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b, B6])
    return b


def issue(repo, n, ft=False, labels=(), due='', milestone=''):
    return dict(repo=repo, number=n, ft=ft, labels=list(labels), due=due, milestone=milestone)


def fill(boards, backlogs, free, inflight=(), fail=()):
    """One cross-board pull with free slots; backlogs: {board number: [issue]}. Returns the
    queued repo#n list, the lines and the result."""
    launched, lines = [], []

    def read(gql, b):
        if b.number in fail:
            raise OSError('board read failed')
        return list(backlogs.get(b.number, []))
    ok = M.pull_all(None, out=lines.append, boards=boards, read=read, live=lambda: p6cap.LIVE_TARGET - free,
                    inflight=lambda: set(inflight), launch=lambda i: launched.append(f"{i['repo']}#{i['number']}"))
    return launched, lines, ok


# -- the key ----------------------------------------------------------------------------------

def test_the_tiers_are_methodology_then_fast_track_then_regular(two_boards):
    assert board.board_tier(issue(METH, 9)) == 0
    assert board.board_tier(issue(TS, 9)) == 0
    assert board.board_tier(issue(TANCO, 1, ft=True)) == 1
    assert board.board_tier(issue(TANCO, 1, labels=['fast-track'])) == 1
    assert board.board_tier(issue(TANCO, 1)) == 2
    assert board.board_tier(issue('tangentcode/platform', 1)) == 2


def test_a_methodology_ticket_is_not_made_fast_track():
    assert not board.item_fast_track(issue(METH, 9))
    assert board.pick_key(issue(METH, 9)) == board.pick_key(issue(TANCO, 9))


# -- the fill: one step of the order per test ------------------------------------------------

def test_step_1_a_methodology_ticket_takes_the_slot_before_a_fast_track_ticket(two_boards):
    got, _, ok = fill([two_boards, B6], {8: [issue(TANCO, 1, ft=True)], 6: [issue(METH, 500)]}, free=1)
    assert got == [f'{METH}#500'] and ok


def test_step_2_a_fast_track_ticket_of_another_board_goes_before_a_regular_one(two_boards):
    backlogs = {8: [issue(TANCO, 1), issue(TANCO, 40, labels=['fast-track'])], 6: []}
    got, _, ok = fill([two_boards, B6], backlogs, free=1)
    assert got == [f'{TANCO}#40'] and ok


def test_step_3_regular_tickets_of_another_board_fill_the_rest_in_pick_order(two_boards):
    backlogs = {8: [issue(TANCO, 7), issue(TANCO, 3, due='2026-12-20'), issue(TANCO, 2, ft=True)],
                6: [issue(TS, 900), issue(METH, 800)]}
    got, _, ok = fill([two_boards, B6], backlogs, free=5)
    assert got == [f'{METH}#800', f'{TS}#900', f'{TANCO}#2', f'{TANCO}#3', f'{TANCO}#7'] and ok


def test_the_board_listed_first_does_not_take_every_slot(two_boards):
    """Before #355 each board pulled in turn: board 8 (listed first) took both slots."""
    backlogs = {8: [issue(TANCO, 1), issue(TANCO, 2)], 6: [issue(METH, 5), issue(METH, 6)]}
    got, _, _ = fill([two_boards, B6], backlogs, free=2)
    assert got == [f'{METH}#5', f'{METH}#6']


def test_a_queued_methodology_launch_is_skipped_and_the_next_step_fills(two_boards):
    """Class 1/5: the in-flight set is read right before the picks; an issue already queued is
    not queued twice, and the free slot goes to the next one in the order."""
    backlogs = {8: [issue(TANCO, 1), issue(TANCO, 9, ft=True)], 6: [issue(METH, 5)]}
    got, _, _ = fill([two_boards, B6], backlogs, free=2, inflight={(METH, 5)})  # the queued launch holds one of the 2
    assert got == [f'{TANCO}#9']


def test_the_same_number_on_two_boards_keeps_its_own_tier(two_boards):
    """Class 4: the tier comes from the repo, never from the bare number."""
    backlogs = {8: [issue(TANCO, 5)], 6: [issue(METH, 5)]}
    got, _, _ = fill([two_boards, B6], backlogs, free=1)
    assert got == [f'{METH}#5']


def test_a_failed_methodology_read_pulls_nothing(two_boards):
    """Class 3: the methodology board comes first, so when it cannot be read no other board's
    ticket may take its slot; the pull is not a success and the next pass tries again."""
    got, lines, ok = fill([two_boards, B6], {8: [issue(TANCO, 1, ft=True)]}, free=2, fail={6})
    assert got == [] and ok is False and any('OSError' in x for x in lines)


def test_a_failed_read_of_another_board_still_fills_from_the_rest(two_boards):
    got, lines, ok = fill([two_boards, B6], {6: [issue(METH, 5)]}, free=2, fail={8})
    assert got == [f'{METH}#5'] and ok and any('board 8 not read' in x for x in lines)


def test_slow_track_stays_last_across_boards(two_boards):
    backlogs = {8: [issue(TANCO, 1)], 6: [issue(METH, 5, labels=['slow-track'])]}
    got, _, _ = fill([two_boards, B6], backlogs, free=2)
    assert got == [f'{TANCO}#1', f'{METH}#5']


def test_a_manager_or_staging_board_is_never_pulled(two_boards):
    mgr = board.Board(5, 'PVT_5', 'F5', {}, ['tangentcode/implish'], False, flow='manager')
    seen = []

    def read(gql, b):
        seen.append(b.number)
        return []
    M.pull_all(None, out=lambda s: None, boards=[board.DEFAULT, mgr, two_boards, B6], read=read,
               live=lambda: 0, inflight=set, launch=lambda i: None)
    assert sorted(seen) == [6, 8]


# -- the launch retry (held queue) ------------------------------------------------------------

def held(repo, n, at, **f):
    return (f'{repo}#{n}', dict(repo=repo, issue=n, at=at, **f))


def test_held_step_1_a_methodology_launch_starts_before_an_older_fast_track_one(two_boards):
    recs = [held(TANCO, 1, 1.0, ft=True), held(METH, 50, 9.0)]
    assert [k for k, _ in L.held_order(recs)] == [f'{METH}#50', f'{TANCO}#1']


def test_held_step_2_a_fast_track_launch_of_another_board_starts_before_a_regular_one(two_boards):
    recs = [held(TANCO, 1, 1.0), held(TANCO, 70, 9.0, labels=['fast-track'])]
    assert [k for k, _ in L.held_order(recs)] == [f'{TANCO}#70', f'{TANCO}#1']


def test_held_step_3_regular_launches_of_another_board_start_last_by_pick_order(two_boards):
    recs = [held(TANCO, 9, 1.0), held(TANCO, 4, 2.0), held(TS, 300, 3.0), held(TANCO, 8, 0.5, ft=True)]
    assert [k for k, _ in L.held_order(recs)] == [f'{TS}#300', f'{TANCO}#8', f'{TANCO}#4', f'{TANCO}#9']


def test_retry_held_gives_the_one_free_slot_to_the_methodology_launch(two_boards, monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 4)
    L.hold(TANCO, 1, 'ft', now=1.0, pick=dict(labels=['fast-track'], ft=True))
    L.hold(METH, 2, 'meth', now=2.0)
    sent = []
    done, left = L.retry_held(live=lambda: 3, flying=set, out=lambda s: None,
                              submit=lambda op, cwd, **kw: sent.append((kw['repo'], kw['issue'])) or {'queued': 'r'})
    assert sent == [(METH, 2)] and done == [f'{METH}#2'] and left == 1


def test_retry_held_uses_a_fast_track_label_added_after_the_hold(two_boards, monkeypatch):
    """Class 1: the labels are read again just before the drain (fresh)."""
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 4)
    L.hold(TANCO, 1, 'a', now=1.0)
    L.hold(TANCO, 2, 'b', now=2.0)
    sent = []
    L.retry_held(live=lambda: 3, flying=set, out=lambda s: None,
                 submit=lambda op, cwd, **kw: sent.append(kw['issue']) or {'queued': 'r'},
                 fresh=lambda recs: {f'{TANCO}#2': dict(labels=['fast-track'], ft=True, due='', milestone='')})
    assert sent == [2]
