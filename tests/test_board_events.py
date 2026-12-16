"""web/server/board_events.py: the board change feed of the status page (tangentswarm #642)."""
import io
import json
from pathlib import Path

import pytest

from tangentswarm import eventdb

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
REPO = {'full_name': 'org-one/app'}


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import board_events
    return board_events


def lines(out):
    return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


def webhook(st, delivery, event, payload, sig_ok=True, reason=None):
    st.add_received(delivery, event, payload, {}, json.dumps(payload).encode(), sig_ok, reason=reason, now=1000.0)


def move(st, item, col, error=None, decisions=()):
    st.add_event('board', 'move', action=col, pr=5, repo='org-one/app', error=error, decisions=decisions,
                 detail={'item': item, 'col': col, 'board': 6}, now=1001.0)


def run(feed, path, after, polls=1):
    out = io.StringIO()
    feed.run(str(path), after, out=out, sleep=lambda s: None, polls=polls)
    return lines(out)


def test_moves_and_webhooks_become_board_events(feed, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    start = st.max_id()
    move(st, 'PVTI_1', 'Active')
    move(st, 'PVTI_2', 'Done', error='RuntimeError: boom')            # a failed move: not a move
    move(st, 'PVTI_3', 'Done', decisions=['skipped: card archived'])  # a skipped move: not a move
    webhook(st, 'd1', 'projects_v2_item', {
        'action': 'edited', 'organization': {'login': 'org-one'},
        'projects_v2_item': {'node_id': 'PVTI_4', 'updated_at': '2026-12-16T01:22:45Z'},
        'changes': {'field_value': {'field_name': 'Status', 'project_number': 6, 'to': {'name': 'Staging'}}}})
    webhook(st, 'd2', 'projects_v2_item', {'action': 'created', 'organization': {'login': 'org-one'},
                                           'projects_v2_item': {'node_id': 'PVTI_5'}})
    webhook(st, 'd3', 'projects_v2_item', {'action': 'reordered', 'projects_v2_item': {'node_id': 'PVTI_6'}})
    webhook(st, 'd4', 'issues', {'action': 'closed', 'repository': REPO, 'issue': {'number': 9}})
    webhook(st, 'd5', 'pull_request', {'action': 'synchronize', 'repository': REPO, 'pull_request': {'number': 10}})
    webhook(st, 'd6', 'issues', {'action': 'opened', 'repository': REPO, 'issue': {'number': 11}},
            sig_ok=False, reason='bad signature')                     # not a good delivery: dropped
    webhook(st, 'd7', 'push', {'repository': REPO})
    [first] = run(feed, db, start)
    assert first['ok'] and not first['reset']
    assert first['last'] == st.max_id()
    evs = [{k: v for k, v in e.items() if k not in ('id', 'at')} for e in first['events']]
    assert evs == [
        dict(kind='move', item='PVTI_1', col='Active', board=6, repo='org-one/app', pr=5),
        dict(kind='item', action='edited', item='PVTI_4', owner='org-one', project=6, field='Status', to='Staging',
             updated='2026-12-16T01:22:45Z'),
        dict(kind='item', action='created', item='PVTI_5', owner='org-one', project=None, field='', to=None, updated=None),
        dict(kind='content', event='issues', action='closed', repo='org-one/app', number=9),
    ]
    ids = [e['id'] for e in first['events']]
    assert ids == sorted(ids)                                          # in DB order


def test_a_duplicate_delivery_is_not_a_second_event(feed, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    start = st.max_id()
    p = {'action': 'closed', 'repository': REPO, 'issue': {'number': 9}}
    webhook(st, 'same', 'issues', p)
    webhook(st, 'same', 'issues', p)                                   # GitHub redelivery: reason 'duplicate'
    [first] = run(feed, db, start)
    assert len(first['events']) == 1


def test_first_line_at_once_then_only_on_change(feed, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    move(st, 'PVTI_1', 'Active')
    out = run(feed, db, st.max_id(), polls=3)
    assert len(out) == 1 and out[0]['events'] == []                    # caught up: one line, no repeats


def test_reset_when_the_place_is_lost(feed, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    move(st, 'PVTI_1', 'Active')
    top = st.max_id()
    for after in (None, top + 50):                                     # no place, or a place past the end
        [line] = run(feed, db, after)
        assert line['reset'] is True and line['last'] == top and line['events'] == []
    monkeypatch.setattr(feed, 'MAX_GAP', 2)
    move(st, 'PVTI_2', 'Active')
    move(st, 'PVTI_3', 'Active')
    [line] = run(feed, db, top - 1)                                    # more than MAX_GAP behind
    assert line['reset'] is True and line['last'] == st.max_id() and line['events'] == []


def test_reads_past_one_batch(feed, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    start = st.max_id()
    monkeypatch.setattr(feed, 'BATCH', 2)
    for i in range(5):
        move(st, f'PVTI_{i}', 'Active')
    [line] = run(feed, db, start)
    assert [e['item'] for e in line['events']] == [f'PVTI_{i}' for i in range(5)]


def test_no_db_yet_is_not_an_error(feed, tmp_path):
    [line] = run(feed, tmp_path / 'none.sqlite', 7)
    assert line['ok'] and line['events'] == [] and line['last'] == 7 and line['db'] is None


def test_main_refuses_bad_arguments(feed, capsys):
    assert feed.main(['--after', 'x']) == 2
    assert feed.main(['other']) == 2


def test_a_row_written_during_a_read_is_not_skipped(feed, tmp_path, monkeypatch):
    """Codex on PR #643: the place must not move past a row that came in after the reads."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    move(st, 'PVTI_1', 'Active')
    start = st.max_id() - 1
    real, calls = feed.max_id, []

    def racing(conn):
        calls.append(1)
        if len(calls) == 2:                                            # the second read of the top id:
            move(st, 'PVTI_2', 'Done')                                 # another process writes just before it
        return real(conn)
    monkeypatch.setattr(feed, 'max_id', racing)
    out = run(feed, db, start, polls=2)
    items = [e['item'] for line in out for e in line['events']]
    assert items == ['PVTI_1', 'PVTI_2']
    assert out[-1]['last'] == st.max_id()
