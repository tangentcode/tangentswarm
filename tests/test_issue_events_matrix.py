"""tangentswarm #675: the phase signal of a card move (by the swarm, and by hand) into each board column, on Project 4
(the platform, with the Staging place) and Project 6 (tangentswarm, no staging), and whether
the place lines reach the PR. The timeline reads the moves only; it moves no card."""
import io
import json
from pathlib import Path

import pytest

from tangentswarm import eventdb

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
NOW = 1_800_000_000.0
P4 = 'tangentcode/platform'
P6 = 'tangentcode/tangentswarm'

# (board repo, column, the signal of a move into it)
STATE_MATRIX = [
    (repo, col, sig)
    for repo in (P4, P6)
    for col, sig in [
        ('Triage', 'input'), ('Discuss', 'input'), ('Backlog', 'wait'), ('Todo', 'wait'), ('Blocked', 'blocked'), ('Parked', 'blocked'), ('Needs Input', 'input'),
        ('In Progress', 'dev?'), ('Active', 'dev?'), ('Auto Review', 'review?'), ('Pending', 'tests'),
        ('Staging', 'ci'), ('Merging', 'ci'), ('Ready', 'wait'), ('Human Review', 'input'), ('Final Review', 'wait'),
        ('Done', 'end'), ('Some New Column', ''),
    ]
]


@pytest.fixture
def ie(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import issue_events
    return issue_events


@pytest.mark.parametrize('repo,col,want', STATE_MATRIX)
def test_a_move_into_each_column_on_each_board(ie, tmp_path, repo, col, want):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action=col, pr=3, repo=repo, now=NOW - 60)
    st.add_event('cascade', 'cascade', notes=['place: #3 tests started on abc: x'], now=NOW - 30)
    out = io.StringIO()
    assert ie.run(['history', f'{repo}#3'], str(db), out=out, now=NOW) == 0
    evs = json.loads(out.getvalue())['events']
    assert evs[0]['phase'] == want
    # the place lines reach only the PR of the place repo (Project 4)
    assert [e['phase'] for e in evs[1:]] == (['tests'] if repo == ie.PLACE_REPO else [])


def by_hand(st, col, now):
    """A move by hand: the projects_v2_item Status edit (Codex P2 on #676)."""
    p = {'action': 'edited', 'projects_v2_item': {'node_id': 'PVTI_m', 'content_node_id': 'I_x', 'content_type': 'Issue'},
         'changes': {'field_value': {'field_name': 'Status', 'from': {'name': 'Todo'}, 'to': {'name': col}}},
         'sender': {'login': 'tangentstorm'}}
    body = json.dumps(p).encode()
    st.add_received('h', 'projects_v2_item', p, {}, body, True, decisions=['skip'], now=now)
    st.add('handled', 'h', 'projects_v2_item', p, decisions=['skip'], now=now + 1)


@pytest.mark.parametrize('repo,col,want', STATE_MATRIX)
def test_a_move_by_hand_into_each_column_on_each_board(ie, tmp_path, repo, col, want):
    db = tmp_path / 'e.sqlite'
    by_hand(eventdb.EventStore(db), col, NOW - 60)
    out = io.StringIO()
    assert ie.run(['history', 'item:PVTI_m'], str(db), out=out, now=NOW) == 0
    assert [e['phase'] for e in json.loads(out.getvalue())['events']] == [want]
