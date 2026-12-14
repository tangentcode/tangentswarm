"""tangentswarm #568: the state matrix of the two GraphQL savers of PR #579.

1. The watchdog's sanity check on a board change (sanity.CHANGE_GAP): runs or waits, by the
   time since the last run and whether the board changed; a change inside the gap is kept.
2. The Backlog read of the Project 6 pull (p6merge.cached_backlog): kept or read again, by its
   age, a board event (the snapshot generation) and the slow-track setting."""
import pytest

from tangentswarm import board, boards, p6merge as M, sanity, watchdog as WD
from test_p6merge import B6, TS, item
from test_sanity import T0, node

GAP = 300


def _watchdog(runs, monkeypatch):
    from boardfake import gql
    monkeypatch.setattr(sanity, 'gather', lambda g, snap, now, failed=None, **kw: runs.append(now) or [])
    monkeypatch.setattr(sanity, 'CHANGE_GAP', GAP)
    return WD.Watchdog(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lambda line: None,
                       alert=lambda text, key, pr=None, st=None: True,
                       incident=lambda key, title, what, **kw: 'https://x/1')


SAME = {'prs': [node(7, board.IN_PROGRESS)], 'issues': []}
MOVED = {'prs': [node(7, board.AUTO_REVIEW)], 'issues': []}


@pytest.mark.parametrize('snap, after, runs', [
    (SAME, 60, False),          # no change: no run
    (SAME, GAP + 1, False),     # no change after the gap: no run
    (MOVED, 60, False),         # a change inside the gap waits
    (MOVED, GAP, True),         # a change at the gap runs
    (MOVED, GAP + 600, True),   # a change long after runs
])
def test_sanity_board_change_matrix(monkeypatch, snap, after, runs):
    got = []
    w = _watchdog(got, monkeypatch)
    w.sanity_tick(SAME, T0)
    out = w.sanity_tick(snap, T0 + after)
    assert bool(out) is runs and (out[0].startswith('sanity (board change)') if runs else True)
    if snap is MOVED and not runs:   # kept: the first tick after the gap runs it
        assert w.sanity_tick(snap, T0 + GAP)[0].startswith('sanity (board change)')


@pytest.mark.parametrize('age, event, slow_flip, reads', [
    (10, False, False, 1),      # young, no event: kept
    (61, False, False, 2),      # older than the TTL: read again
    (10, True, False, 2),       # a board event: read again
    (10, False, True, 2),       # the slow-track setting changed: read again
])
def test_backlog_cache_matrix(monkeypatch, age, event, slow_flip, reads):
    from tangentswarm import slowtrack
    monkeypatch.setattr(M, 'BACKLOG_TTL', 60)
    slow = {'on': False}
    monkeypatch.setattr(slowtrack, 'enabled', lambda *a, **k: slow['on'])
    calls = []

    def gql(q, **v):
        calls.append(1)
        return {'organization': {'projectV2': {'items': {'nodes': [item(30, board.BACKLOG)],
                                                         'pageInfo': {'hasNextPage': False}}}}}
    M.cached_backlog(gql, B6, now=lambda: 1000.0)
    if event:
        boards.note_event('issues', {'repository': {'full_name': TS}})
    if slow_flip:
        slow['on'] = True
    M.cached_backlog(gql, B6, now=lambda: 1000.0 + age)
    assert len(calls) == reads
