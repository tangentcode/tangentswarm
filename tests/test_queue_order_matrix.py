"""State matrix of tangentswarm #781 (matrix rule #243): the manual Merge Queue order and Cancel
of the Merge Queue modal, in the Merging place (stagingplace.queue_key, admit, Place.cancel).

Axes the change reads:
  - Staging: empty, or full (one PR, the place holds it; the Cancel target);
  - the queue (Merge Queue on Project 4 with the column, Auto Review without it or on a board
    with no Merge Queue): empty, one PR, several PRs;
  - the manual order: none, partial (some PRs listed), full (every PR listed), and stale
    (it names a PR that waits no more);
  - fast-track: a listed PR after a fast-track PR, an unlisted fast-track PR;
  - the head of Ready: none, unlabeled (holds the AI path), human-review;
  - the Merge Queue column on and off (the board axis: Project 4 with it; without it the place
    waits in Auto Review, as on a board with no staging site);
  - the Cancel request: none, matching, stale (other PR, other head, the place is empty).
Human Review and Final Review: neither the order nor Cancel reads them. No feature flag is
read by the change. Project 6 has no Merging place (no staging site): the place and the modal
only run for the staging board's repo (advance.REPO), so no Project 6 cell is reachable; the
pure order rule is the same function on every board.
"""
import pytest

from tangentswarm import advance as A
from tangentswarm import board
from tangentswarm import queueorder as Q
from tangentswarm import stagingplace as S

from test_merge_queue_matrix import reader, turn_on
from test_stagingplace import G, F, card, place

H, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40
AR, MQ, ST, RD = board.AUTO_REVIEW, board.MERGE_QUEUE, board.STAGING, board.READY
HRL = board.HUMAN_REVIEW_LABEL


@pytest.fixture(autouse=True)
def tests_set(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


U3, U5, U8 = card(3), card(5), card(8)
L6 = card(6, labels=[HRL])
F9 = card(9, labels=['fast-track'])
R_U, R_L = card(40), card(41, labels=[HRL])
SINCE = {3: 300, 5: 200, 6: 150, 8: 100, 9: 900}   # #8 waits longest

# (name, staging, ready, queue, manual order, admitted number or None)
ORDER_MATRIX = [
    ('staging full: order changes nothing', [card(50)], [], [U3, U8], [3], None),
    ('queue empty, order set', [], [], [], [3], None),
    ('one waiting, no order', [], [], [U3], None, 3),
    ('one waiting, listed', [], [], [U3], [3], 3),
    ('several, no order: fifo', [], [], [U3, U5, U8], None, 8),
    ('several, full order', [], [], [U3, U5, U8], [5, 3, 8], 5),
    ('several, partial order: listed first', [], [], [U3, U5, U8], [3], 3),
    ('several, stale order: unlisted fifo', [], [], [U3, U5, U8], [77], 8),
    ('stale entry ahead of a listed one', [], [], [U3, U5, U8], [77, 5], 5),
    ('listed beats unlisted fast-track', [], [], [U3, F9], [3], 3),
    ('unlisted fast-track first among unlisted', [], [], [U3, U5, F9], [77], 9),
    ('listed fast-track keeps its listed place', [], [], [U3, F9], [3, 9], 3),
    ('ready unlabeled: listed AI PR waits, labeled goes', [], [R_U], [U8, L6], [8, 6], 6),
    ('ready unlabeled: every listed PR unlabeled waits', [], [R_U], [U3, U5], [5, 3], None),
    ('ready human-review: listed AI PR goes', [], [R_L], [U3, U8], [3, 8], 3),
    ('ready mixed: labeled order kept', [], [R_U, R_L], [L6, U3], [3, 6], 6),
]


@pytest.mark.parametrize('queue', [MQ, AR], ids=['merge queue', 'auto review'])
@pytest.mark.parametrize('name,staging,ready,waits,order,want', ORDER_MATRIX, ids=[r[0] for r in ORDER_MATRIX])
def test_admit_honors_the_manual_order(name, staging, ready, waits, order, want, queue):
    cols = {ST: staging, RD: ready, queue: waits}
    waiting = {str(p['number']): {'head': H, 'since': SINCE[p['number']]} for p in waits}
    p, why = S.admit(cols, waiting, queue=queue, order=order)
    assert (p and p['number']) == want, why


def test_no_order_is_the_old_order():
    """queue_key with no manual order keeps #673's order (fast-track, since, number)."""
    w = {'3': {'since': 5}, '9': {'since': 9}, '5': {'since': 1}}
    keys = sorted([U3, F9, U5], key=lambda p: S.queue_key(p, w))
    assert [p['number'] for p in keys] == [9, 5, 3]
    assert [p['number'] for p in sorted([U3, F9, U5], key=lambda p: S.queue_key(p, w, order=[]))] == [9, 5, 3]


# -- the place reads the order right before the admission -------------------------------------

@pytest.mark.parametrize('on', [True, False], ids=['merge queue on', 'merge queue off'])
def test_the_place_admits_in_the_manual_order(monkeypatch, on):
    if on:
        turn_on(monkeypatch)
    q = MQ if on else AR
    for n, since in ((3, 300), (8, 100)):
        S.note_waiting(n, H, now=since)
    Q.set_order(A.REPO, [3, 8])
    cols = {q: [U3, U8]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert moved == [(3, ST)]


def test_a_pr_that_waits_no_more_leaves_the_manual_order(mq_on):
    """It entered the place: it is pruned at the next pass, so when it comes back it goes to
    the back like any new waiter."""
    S.note_waiting(5, H, now=10)
    Q.set_order(A.REPO, [4, 5])     # #4 is in Staging now: it waits no more
    cols = {ST: [card(4)], MQ: [U5]}
    S.save(dict(S.load(), current={'pr': 4, 'head': H, 'step': 'tests', 'started': 900}))
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert Q.order_of(A.REPO) == [5]


@pytest.fixture
def mq_on(monkeypatch):
    turn_on(monkeypatch)


# -- Cancel -----------------------------------------------------------------------------------

def hold(n=4, head=H):
    S.save(dict(S.load(), current={'pr': n, 'head': head, 'step': 'tests', 'started': 900}))


# (name, column on, queue waiting [(card, since)], request (pr, head) or None,
#  want moves, want the request kept)
CANCEL_MATRIX = [
    ('no request', True, [(U5, 10)], None, [], False),
    ('match, queue empty: it starts again', True, [], (4, H), [(4, MQ), (4, ST)], False),
    ('match, one waits: next starts', True, [(U5, 10)], (4, H), [(4, MQ), (5, ST)], False),
    ('match, several wait: first in order starts', True, [(U5, 20), (U8, 10)], (4, H), [(4, MQ), (8, ST)], False),
    ('match, column off: back to auto review', False, [(U5, 10)], (4, H), [(4, AR), (5, ST)], False),
    ('stale head: dropped', True, [(U5, 10)], (4, H2), [], False),
    ('stale pr: dropped', True, [(U5, 10)], (7, H), [], False),
]


@pytest.mark.parametrize('name,on,waits,req,want,kept', CANCEL_MATRIX, ids=[r[0] for r in CANCEL_MATRIX])
def test_cancel_in_each_cell(monkeypatch, name, on, waits, req, want, kept):
    if on:
        turn_on(monkeypatch)
    q = MQ if on else AR
    for c, since in waits:
        S.note_waiting(c['number'], c['head'], now=since)
    hold()
    if req:
        Q.request_cancel(A.REPO, req[0], req[1])
    cols = {ST: [card(4)], q: [c for c, _ in waits]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    if req is None:
        assert moved == [] or moved[0][0] != 4 or moved[0][1] == ST
        return
    assert moved == want, out
    assert (Q.cancel_of(A.REPO) is not None) == kept
    if want:
        assert Q.order_of(A.REPO)[-1] == 4   # the back of the queue
        rec = S.load()
        if want[-1][0] != 4:
            assert rec['waiting']['4'] == {'head': H, 'since': 1000, 'canceled': 1000}
            assert rec['current']['pr'] == want[-1][0]


def test_cancel_with_the_place_empty_is_dropped(mq_on):
    S.note_waiting(5, H, now=10)
    Q.request_cancel(A.REPO, 4, H)
    cols = {MQ: [U5]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert moved == [(5, ST)] and Q.cancel_of(A.REPO) is None


def test_class_3_6_a_failed_move_keeps_the_request_and_changes_nothing(mq_on):
    S.note_waiting(5, H, now=10)
    hold()
    Q.request_cancel(A.REPO, 4, H)
    cols = {ST: [card(4)], MQ: [U5]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)

    def boom(item, col):
        if item == 'I4':
            raise RuntimeError('GitHub said no')
        g.moves.append((item, col))
    g['move'] = boom
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert all(n != 4 for n, _ in moved) and not any(m[0] == 'I5' and m[1] == ST for m in g.moves)
    assert Q.cancel_of(A.REPO) is not None           # the next pass tries again
    assert S.load()['current']['pr'] == 4 and '4' not in S.load()['waiting']
    assert any('not moved' in line and 'tries again' in line for line in out)


def test_class_1_a_card_that_changed_since_the_board_read_is_not_moved(mq_on):
    S.note_waiting(5, H, now=10)
    hold()
    Q.request_cancel(A.REPO, 4, H)
    cols = {ST: [card(4)], MQ: [U5]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols, {4: dict(state='OPEN', draft=False, head=H3, item='I4', col=ST)})
    place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert ('I4', MQ) not in g.moves and Q.cancel_of(A.REPO) is not None


def test_class_5_a_cancel_that_comes_twice_acts_once(mq_on):
    S.note_waiting(5, H, now=10)
    hold()
    Q.request_cancel(A.REPO, 4, H)
    cols = {ST: [card(4)], MQ: [U5]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    place(g, f, out).run({k: list(v) for k, v in cols.items()})
    Q.request_cancel(A.REPO, 4, H)   # the same request again, after #5 took the place
    after = {ST: [U5], MQ: [card(4)]}
    g2, out2 = G(), []
    g2['place_card'] = reader(after)
    place(g2, F(), out2).run({k: list(v) for k, v in after.items()})
    assert ('I4', MQ) not in g2.moves and ('I5', MQ) not in g2.moves
    assert Q.cancel_of(A.REPO) is None


def test_cancel_stops_the_local_test_run(mq_on, monkeypatch):
    from tangentswarm import localtests
    asked = []
    monkeypatch.setattr(localtests, 'cancel', lambda repo, head, why='': asked.append((repo, head)) or {'status': 'canceled'})
    hold()
    Q.request_cancel(A.REPO, 4, H)
    cols = {ST: [card(4)], MQ: []}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert asked == [(A.REPO, H)]
    assert any('local test run on aaaaaaaa stopped' in line for line in out)


def test_dry_run_changes_nothing(mq_on):
    S.note_waiting(5, H, now=10)
    hold()
    Q.request_cancel(A.REPO, 4, H)
    cols = {ST: [card(4)], MQ: [U5]}
    g, out = G(), []
    g['place_card'] = reader(cols)
    g.setdefault('place_prestage', F().prestage)
    S.Place(g, F(), dry_run=True, out=out.append, now=lambda: 1000).run({k: list(v) for k, v in cols.items()})
    assert g.moves == [] and Q.cancel_of(A.REPO) is not None
    assert any('would cancel #4' in line for line in out)


# -- Codex P1 on PR #784: a Cancel that is not done yet holds the occupant ---------------------

def run_held(monkeypatch, *, move_fails=False, read_fails=False, late=False, req_head=H):
    turn_on(monkeypatch)
    S.note_waiting(5, H, now=10)
    hold()
    if not late:
        Q.request_cancel(A.REPO, 4, req_head)
    cols = {ST: [card(4)], MQ: [U5]}
    g, f, out = G(), F(), []
    read = reader(cols)
    if read_fails:
        def read(repo, n):
            raise RuntimeError('GraphQL down')
    g['place_card'] = read
    if move_fails:
        def boom(item, col):
            if item == 'I4':
                raise RuntimeError('GitHub said no')
            g.moves.append((item, col))
        g['move'] = boom
    if late:  # the request is written while the pass runs, after cancel() read it
        real = S.Place.cancel

        def cancel_then_request(self, cols, q):
            moved = real(self, cols, q)
            Q.request_cancel(A.REPO, 4, H)
            return moved
        monkeypatch.setattr(S.Place, 'cancel', cancel_then_request)
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    return moved, g, f, out


@pytest.mark.parametrize('case', ['move fails', 'fresh read fails', 'request comes during the pass'])
def test_a_pending_cancel_holds_the_occupant_and_runs_no_step(monkeypatch, case):
    moved, g, f, out = run_held(monkeypatch, move_fails=case == 'move fails',
                                read_fails=case == 'fresh read fails', late=case == 'request comes during the pass')
    assert moved == [] and g.dispatched == [] and f.merged == [] and f.failed == []
    assert not any(m[0] in ('I4', 'I5') for m in g.moves)
    assert S.load()['current']['pr'] == 4 and S.load()['current']['step'] == 'tests'
    assert Q.cancel_of(A.REPO) is not None   # the next pass tries again
    assert any('#4 holds: a Cancel of it waits' in line for line in out)


def test_a_stale_cancel_does_not_hold_the_occupant(monkeypatch):
    """The neighbor case: a request for another head is dropped, and the occupant's step runs."""
    moved, g, f, out = run_held(monkeypatch, req_head=H2)
    assert Q.cancel_of(A.REPO) is None and g.dispatched   # the tests step ran
    assert not any('holds: a Cancel' in line for line in out)


def test_after_a_failed_move_the_next_pass_cancels(monkeypatch):
    run_held(monkeypatch, move_fails=True)
    cols = {ST: [card(4)], MQ: [U5]}
    g, f, out = G(), F(), []
    g['place_card'] = reader(cols)
    moved = place(g, f, out).run({k: list(v) for k, v in cols.items()})
    assert moved == [(4, MQ), (5, ST)] and Q.cancel_of(A.REPO) is None
