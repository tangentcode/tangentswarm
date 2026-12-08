"""tangentswarm #334: the state matrix of status_api.transitions(). The steps and limits depend
only on the board (Project 4 with a staging site, Project 6 without) and the
SWARM_STAGING_PLACE flag, never on column contents, so each row is one board and one flag value."""
import pytest

from tangentswarm import board, flow
from tangentswarm import status_api as S

PLACE = {'target': 1, 'min': 0, 'max': 1}
OLD = 'old'   # the old Staging limits, read from flow (no hardcoded config value, #321)

# (board, flag value or None for unset, Staging limits, step from Ready to Staging, step from
#  Auto Review to Staging, the columns that the label routes from)
STATE_MATRIX = [
    (4, None, OLD, True, False, board.STAGING),
    (4, '0', OLD, True, False, board.STAGING),
    (4, 'off', OLD, True, False, board.STAGING),
    (4, '1', PLACE, False, True, board.STAGING),
    (4, 'yes', PLACE, False, True, board.STAGING),
    (6, None, None, False, False, board.AUTO_REVIEW),
    (6, '1', None, False, False, board.AUTO_REVIEW),
]


@pytest.mark.parametrize('number,flag,limits,pull,place,route_from', STATE_MATRIX)
def test_transitions_matrix(monkeypatch, number, flag, limits, pull, place, route_from):
    if flag is None:
        monkeypatch.delenv('SWARM_STAGING_PLACE', raising=False)
    else:
        monkeypatch.setenv('SWARM_STAGING_PLACE', flag)
    obj = S.transitions(S.swarm(number))
    ts = obj['transitions']
    edge = lambda frm, to: [t for t in ts if t['from'] == [frm] and t['to'] == to]
    assert bool(edge(board.READY, board.STAGING)) == pull
    assert bool(edge(board.AUTO_REVIEW, board.STAGING)) == place
    if limits is None:
        assert obj['limits'] == {}
    elif limits == OLD:
        assert obj['limits'] == {board.STAGING: {'target': flow.STAGING_TARGET, 'min': flow.STAGING_MIN,
                                                 'max': flow.STAGING_MAX}}
    else:
        assert obj['limits'] == {board.STAGING: limits}
    names = {t['name']: t for t in ts}
    assert names['to Human Review']['from'] == [route_from] and names['to Ready']['from'] == [route_from]
    assert board.HUMAN_REVIEW not in obj['limits']   # tangentswarm #210: no cap
    approve = [t for t in ts if t['from'] == [board.HUMAN_REVIEW] and t['to'] == board.READY]
    assert [t['by'] for t in approve] == ['human']
