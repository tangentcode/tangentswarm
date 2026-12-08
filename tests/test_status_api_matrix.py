"""tangentswarm #334: the state matrix of status_api.transitions(). The steps and limits depend
only on the board (Project 4 with a staging site, Project 6 without), never on column contents,
so each row is one board. tangentswarm #381: the Staging place is the only Staging behavior, so
there is no flag axis any more."""
import pytest

from tangentswarm import board
from tangentswarm import status_api as S

PLACE = {'target': 1, 'min': 0, 'max': 1}

# (board, Staging limits, step from Ready to Staging, step from Auto Review to Staging,
#  the columns that the label routes from)
STATE_MATRIX = [
    (4, PLACE, False, True, board.STAGING),
    (6, None, False, False, board.AUTO_REVIEW),
]


@pytest.mark.parametrize('number,limits,pull,place,route_from', STATE_MATRIX)
def test_transitions_matrix(number, limits, pull, place, route_from):
    obj = S.transitions(S.swarm(number))
    ts = obj['transitions']
    edge = lambda frm, to: [t for t in ts if t['from'] == [frm] and t['to'] == to]
    assert bool(edge(board.READY, board.STAGING)) == pull
    assert bool(edge(board.AUTO_REVIEW, board.STAGING)) == place
    assert obj['limits'] == ({} if limits is None else {board.STAGING: limits})
    names = {t['name']: t for t in ts}
    assert names['to Human Review']['from'] == [route_from] and names['to Ready']['from'] == [route_from]
    assert board.HUMAN_REVIEW not in obj['limits']   # tangentswarm #210: no cap
    approve = [t for t in ts if t['from'] == [board.HUMAN_REVIEW] and t['to'] == board.READY]
    assert [t['by'] for t in approve] == ['human']
