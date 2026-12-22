"""State matrix of tangentswarm #673 (matrix rule #243): the Merging place admits the waiting
Auto Review PRs first come first served (stagingplace.queue_key): fast-track first, then the
earliest since of the waiting record, then the lowest number.

Axes that admit() reads:
  - Staging: empty, or full (one PR: the place holds it);
  - the PRs at the head of Ready: none, unlabeled, human-review, both mixed orders, and an
    unlabeled PR that the Ready sweep refuses (#504: released);
  - Auto Review: empty, one waiting PR, and several (unlabeled, human-review, fast-track),
    with the lower number waiting longer and with the higher number waiting longer.
Human Review and Final Review: admit() does not read them. Project 4 and Project 6: admit()
is the same pure function on both boards (the board only changes destination()). No feature
flag is read by admit().
"""
import pytest

from tangentswarm import board
from tangentswarm import stagingplace as S

H = 'a' * 40
ST, RD, AR = board.STAGING, board.READY, board.AUTO_REVIEW
HRL = board.HUMAN_REVIEW_LABEL


def card(n, labels=()):
    return dict(number=n, head=H, item=f'I{n}', branch=f'b{n}', labels=list(labels), closes=[])


U3, U5, U8 = card(3), card(5), card(8)
L4, L6 = card(4, [HRL]), card(6, [HRL])
F9 = card(9, ['fast-track'])
R_U, R_L, R_FREE = card(40), card(41, [HRL]), card(42)
SINCE = {3: 300, 4: 250, 5: 200, 6: 150, 8: 100, 9: 900}  # #8 waits longest

# (name, staging, ready, auto review, released numbers, admitted number or None)
STATE_MATRIX = [
    ('staging full', [card(50)], [], [U3, U8], (), None),
    ('auto review empty', [], [], [], (), None),
    ('one waiting', [], [], [U3], (), 3),
    ('fifo: older higher number first', [], [], [U3, U5, U8], (), 8),
    ('fifo: older lower number first', [], [], [U3, U5], (), 5),
    ('fast-track first', [], [], [U3, U8, F9], (), 9),
    ('ready unlabeled: label goes, oldest label first', [], [R_U], [U8, L4, L6], (), 6),
    ('ready unlabeled: no label waits', [], [R_U], [U3, U8], (), None),
    ('ready human-review: ai path free', [], [R_L], [U3, U8], (), 8),
    ('ready mixed, unlabeled first', [], [R_U, R_L], [U8, L4], (), 4),
    ('ready mixed, labeled first', [], [R_L, R_U], [U3, U8], (), None),
    ('ready released (#504)', [], [R_FREE], [U3, U8], (42,), 8),
    ('ready released, label older', [], [R_FREE], [U8, L6, L4], (42,), 8),
    ('fast-track ahead of older label', [], [], [L6, F9], (), 9),
]


@pytest.mark.parametrize('name,staging,ready,auto,released,want', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_the_place_admits_first_come_first_served(name, staging, ready, auto, released, want):
    cols = {ST: staging, RD: ready, AR: auto}
    waiting = {str(p['number']): {'head': H, 'since': SINCE[p['number']]} for p in auto}
    rel = (lambda p: 'refused' if p['number'] in released else '') if released else None
    p, why = S.admit(cols, waiting, released=rel)
    assert (p and p['number']) == want, why
