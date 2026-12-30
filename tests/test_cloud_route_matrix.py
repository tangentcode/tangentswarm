"""tangentswarm #1030, the state matrix of the Backlog pull with cloud cards: the route of the card
(local Claude, a cloud route that is set up, one that is not, another local agent), the worker slots
(free or full) and the board (Project 6, or Project 4 with a staging column). A cloud card is
queued with no free slot; a local card never is; a board with staging is never pulled."""
import pytest

from tangentswarm import blockers, board, covered, p6cap, p6merge as M, tslaunch as L
from test_tslaunch import B6, TS

ROUTES = {'claude': ([], None), 'codex cloud': (['cloud'], 'codex'), 'claude cloud, not set up': (['cloud'], None),
          'old codex label, cloud': (['cloud', 'agent:codex'], None), 'codex, local': ([], 'codex')}


@pytest.mark.parametrize('slots_free', [True, False])
@pytest.mark.parametrize('b', [B6, board.DEFAULT], ids=['project 6', 'project 4'])
@pytest.mark.parametrize('route', ROUTES)
def test_the_pull_of_one_backlog_card(monkeypatch, route, b, slots_free):
    monkeypatch.setattr(B6, 'cloud_env', {TS: {'codex': 'env_1'}})
    monkeypatch.setattr(blockers, 'unblocked', lambda rows, repo, limit=None, **kw: list(rows))
    monkeypatch.setattr(covered, 'uncovered', lambda rows, repo, **kw: list(rows))
    labels, field = ROUTES[route]
    assert M.pull_all(None, boards=[b], read=lambda g, _: [dict(repo=TS, number=7, labels=labels, agent=field)],
                      live=lambda: p6cap.LIVE_TARGET - (1 if slots_free else 0), out=lambda s: None)
    want = b is B6 and (slots_free or route != 'claude')
    assert L.spooled() == ({(TS, 7)} if want else set())
    assert L.cloud_flying() == ({(TS, 7)} if want and route != 'claude' else set())


def test_an_agent_field_event_reads_the_card_again():
    """The kept Backlog (p6merge.cached_backlog) sees a changed Agent field at the next pull."""
    from tangentswarm import boardfold
    p = {'action': 'edited', 'projects_v2_item': {'node_id': 'I1', 'updated_at': '2026-12-30T10:00:00Z',
                                                  'content_type': 'Issue'},
         'changes': {'field_value': {'field_name': 'Agent', 'field_node_id': 'F_A', 'to': {'name': 'codex'}}}}
    assert [o['op'] for o in boardfold.ops_for('projects_v2_item', p, B6)] == ['item-read']
