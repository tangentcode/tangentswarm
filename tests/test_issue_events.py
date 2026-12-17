"""web/server/issue_events.py: the last real touch and the event history of issues and PRs for
the stopwatch column of the Table view (tangentswarm #664)."""
import io
import json
from pathlib import Path

import pytest

from tangentswarm import eventdb

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
SW = 'tangentcode/tangentswarm'
PL = 'tangentcode/platform'
NOW = 1_800_000_000.0


@pytest.fixture
def ie(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import issue_events
    return issue_events


def payload(repo, n, kind='issue', action='created', extra=None):
    p = {'action': action, 'repository': {'full_name': repo}, kind: {'number': n, 'title': f't{n}'},
         'sender': {'login': 'tangentstorm'}}
    p.update(extra or {})
    return p


def hook(st, delivery, event, p, now, decisions=('codex',), notes=(), sig_ok=True, reason=None, handled=True):
    st.add_received(delivery, event, p, {}, json.dumps(p).encode(), sig_ok, reason=reason, decisions=decisions, now=now)
    if handled:
        st.add('handled', delivery, event, p, decisions=list(decisions), notes=list(notes), now=now + 1)


def rows(st):
    return [dict(r) for r in st.rows()]


def test_a_comment_and_a_card_move_are_touches(ie, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    hook(st, 'd1', 'issue_comment', payload(SW, 664), NOW - 3000)
    st.add_event('board', 'move', action='In Progress', pr=668, repo=SW, now=NOW - 600)
    got = ie.touched_map(rows(st))
    assert got == {f'{SW}#664': NOW - 3000, f'{SW}#668': NOW - 600}


@pytest.mark.parametrize('noise', ['check_run', 'skipped', 'log-only', 'redelivery', 'bad-signature', 'error',
                                   'cascade-noop'])
def test_noise_does_not_reset_the_clock(ie, tmp_path, noise):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    hook(st, 'real', 'issue_comment', payload(SW, 664), NOW - 3000)
    later = NOW - 60
    if noise == 'check_run':
        p = payload(SW, 664, 'pull_request', 'completed', {'check_run': {'name': 'ci', 'conclusion': 'success'}})
        hook(st, 'n', 'check_run', p, later)
    elif noise == 'skipped':
        hook(st, 'n', 'issue_comment', payload(SW, 664, action='edited'), later, decisions=['skip'])
    elif noise == 'log-only':
        hook(st, 'n', 'issue_comment', payload(SW, 664), later, reason='log-only', handled=False)
    elif noise == 'redelivery':
        p = payload(SW, 664)
        st.add_received('real', 'issue_comment', p, {}, json.dumps(p).encode(), True, now=later)
    elif noise == 'bad-signature':
        hook(st, 'n', 'issue_comment', payload(SW, 664), later, sig_ok=False, reason='bad signature', handled=False)
    elif noise == 'error':
        st.add_event('board', 'move', action='Done', pr=664, repo=SW, error='gh failed', now=later)
    elif noise == 'cascade-noop':
        st.add_event('cascade', 'cascade', pr=664, repo=SW, now=later)
    assert ie.touched_map(rows(st)) == {f'{SW}#664': NOW - 3000}


def test_the_same_number_in_two_repos_does_not_collide(ie, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    hook(st, 'a', 'issue_comment', payload(SW, 5), NOW - 3000)
    hook(st, 'b', 'issue_comment', payload(PL, 5), NOW - 60)
    # a swarm action with no repo is never given to a ref: its number is in many repos
    st.add_event('stop-hook', 'stop', pr=5, now=NOW - 10)
    got = ie.touched_map(rows(st))
    assert got == {f'{SW}#5': NOW - 3000, f'{PL}#5': NOW - 60}
    hist = ie.history(ie.read_history(eventdb.EventStore(tmp_path / 'e.sqlite')._db, [f'{SW}#5']), [f'{SW}#5'])
    assert [e['ref'] for e in hist] == [f'{SW}#5']


def test_history_lists_the_events_of_the_refs_oldest_first_with_the_noise_flagged(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'c1', 'issue_comment', payload(SW, 664, extra={'comment': {'body': 'hello'}}), NOW - 3000)
    hook(st, 'c2', 'issue_comment', payload(SW, 664, action='edited'), NOW - 2000, decisions=['skip'])
    st.add_event('board', 'move', action='Auto Review', pr=668, repo=SW, now=NOW - 1000)
    hook(st, 'x', 'issue_comment', payload(SW, 999), NOW - 500)          # another issue
    hook(st, 'y', 'issue_comment', payload(PL, 664), NOW - 400)          # the same number, another repo
    out = io.StringIO()
    assert ie.run(['history', f'{SW}#664', 'TangentCode/TangentSwarm#668'], str(db), out=out) == 0
    got = json.loads(out.getvalue())
    assert got['ok'] and got['refs'] == [f'{SW}#664', f'{SW}#668']
    evs = got['events']
    assert [(e['ref'], e['touch'], e['status']) for e in evs] == [
        (f'{SW}#664', True, 'handled'), (f'{SW}#664', False, 'skipped'), (f'{SW}#668', True, '')]
    assert 'commented on' in evs[0]['what'] and evs[0]['text'] == 'hello'
    assert [e['t'] for e in evs] == sorted(e['t'] for e in evs)


def test_history_keeps_the_newest_events_at_the_limit(ie, tmp_path, monkeypatch):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    for i in range(5):
        st.add_event('board', 'move', action=f'C{i}', pr=1, repo=SW, now=NOW + i)
    got = ie.history(rows(st), [f'{SW}#1'], limit=2)
    assert [e['t'] for e in got] == [NOW + 3, NOW + 4]


def test_touched_reads_only_the_last_days(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='Done', pr=1, repo=SW, now=NOW - ie.DAYS * 86400 - 60)
    st.add_event('board', 'move', action='Done', pr=2, repo=SW, now=NOW - ie.DAYS * 86400 + 60)
    out = io.StringIO()
    assert ie.run(['touched'], str(db), out=out, now=NOW) == 0
    got = json.loads(out.getvalue())
    assert got['ok'] and got['touched'] == {f'{SW}#2': NOW - ie.DAYS * 86400 + 60}


@pytest.mark.parametrize('argv', [[], ['nope'], ['touched', 'x'], ['history'], ['history', '664'],
                                  ['history', 'a/b#1;rm'], ['history', '--x']])
def test_bad_arguments_give_an_error_line(ie, tmp_path, argv):
    out = io.StringIO()
    assert ie.run(argv, str(tmp_path / 'none.sqlite'), out=out) == 2
    assert json.loads(out.getvalue())['ok'] is False


def test_no_db_yet_is_an_empty_answer(ie, tmp_path):
    out = io.StringIO()
    assert ie.run(['touched'], str(tmp_path / 'none.sqlite'), out=out) == 0
    got = json.loads(out.getvalue())
    assert got['ok'] and got['touched'] == {} and 'no event DB' in got['note']
    out = io.StringIO()
    assert ie.run(['history', f'{SW}#1'], str(tmp_path / 'none.sqlite'), out=out) == 0
    assert json.loads(out.getvalue())['events'] == []


def test_parse_refs(ie):
    assert ie.parse_refs([f'{SW}#0664', 'TangentCode/TangentSwarm#664']) == [f'{SW}#664']
    assert ie.parse_refs(['x#1']) is None
    assert len(ie.parse_refs([f'a/b#{i}' for i in range(1, ie.MAX_REFS + 5)])) == ie.MAX_REFS


def run_json(ie, argv, db):
    out = io.StringIO()
    assert ie.run(argv, str(db), out=out, now=NOW) == 0
    return json.loads(out.getvalue())


def test_a_failed_delivery_with_a_bare_failure_row_is_not_a_touch(ie, tmp_path):
    """Codex P2: webhook.drain records an exception as a handled row with no payload, so no
    repo and no number. The rows of the delivery are read together, so the delivery is failed,
    not queued, and it does not reset the clock. The history shows it as failed."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'real', 'issue_comment', payload(SW, 664), NOW - 3000)
    hook(st, 'boom', 'issue_comment', payload(SW, 664), NOW - 60, handled=False)
    st.add('handled', 'boom', '', error='Traceback: boom', now=NOW - 59)
    assert run_json(ie, ['touched'], db)['touched'] == {f'{SW}#664': NOW - 3000}
    evs = run_json(ie, ['history', f'{SW}#664'], db)['events']
    assert [(e['status'], e['touch']) for e in evs] == [('handled', True), ('failed', False)]
    assert 'boom' in evs[1]['error']


def status_changed(st, delivery, n, now, changes):
    p = payload(SW, n, action='status_changed', extra={'changes': changes} if changes is not None else None)
    hook(st, delivery, 'issues', p, now, decisions=['skip'])
    return p


def test_a_column_move_by_hand_is_a_touch(ie, tmp_path):
    """A move by hand comes as an issues/status_changed webhook that the swarm skips. It is a
    real transition, so it counts (the card moved time of the board no longer does)."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'c', 'issue_comment', payload(SW, 664), NOW - 3000)
    status_changed(st, 'm', 664, NOW - 120, {'status': {'from': {'name': 'In progress'}}})
    assert run_json(ie, ['touched'], db)['touched'] == {f'{SW}#664': NOW - 120}
    evs = run_json(ie, ['history', f'{SW}#664'], db)['events']
    assert [e['touch'] for e in evs] == [True, True]


@pytest.mark.parametrize('case', ['no-status-change', 'redelivery', 'bad-signature'])
def test_a_status_changed_event_that_is_no_move_is_not_a_touch(ie, tmp_path, case):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'c', 'issue_comment', payload(SW, 664), NOW - 3000)
    if case == 'no-status-change':
        status_changed(st, 'm', 664, NOW - 120, {'title': {'from': 'x'}})
    elif case == 'redelivery':
        p = status_changed(st, 'm', 664, NOW - 3500, {'status': {'from': {'name': 'Todo'}}})
        st.add_received('m', 'issues', p, {}, json.dumps(p).encode(), True, now=NOW - 60)
        # the first delivery is older than the comment; the redelivery is no touch
    else:
        p = payload(SW, 664, action='status_changed', extra={'changes': {'status': {'from': {'name': 'Todo'}}}})
        hook(st, 'm', 'issues', p, NOW - 120, sig_ok=False, reason='bad signature', handled=False)
    assert run_json(ie, ['touched'], db)['touched'] == {f'{SW}#664': NOW - 3000}
    assert ie.touched_map(rows(st)) == {f'{SW}#664': NOW - 3000}


ITEM = 'PVTI_lADOCSzmXs4BpoIXzhShWGI'


def item_edit(st, delivery, now, field='Status', node=ITEM, decisions=('fill',), sig_ok=True, reason=None):
    """A projects_v2_item/edited webhook: no repo, no issue or PR number, only the item node id."""
    p = {'action': 'edited', 'projects_v2_item': {'node_id': node, 'content_node_id': 'I_x', 'content_type': 'Issue'},
         'changes': {'field_value': {'field_name': field, 'from': {'name': 'Todo'}, 'to': {'name': 'In Progress'}}},
         'sender': {'login': 'tangentstorm'}}
    hook(st, delivery, 'projects_v2_item', p, now, decisions=decisions, sig_ok=sig_ok, reason=reason,
         handled=sig_ok and reason is None)
    return p


@pytest.mark.parametrize('decisions', [('fill',), ('skip',)])
def test_a_board_status_move_by_hand_is_a_touch_of_its_item(ie, tmp_path, decisions):
    """Codex P2: a move by hand on the project board is a projects_v2_item webhook with no repo
    and no number. It is keyed by its item node id, whatever the swarm did about it."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'c', 'issue_comment', payload(SW, 664), NOW - 3000)
    item_edit(st, 'm', NOW - 120, decisions=decisions)
    assert run_json(ie, ['touched'], db)['touched'] == {f'{SW}#664': NOW - 3000, f'item:{ITEM}': NOW - 120}
    got = run_json(ie, ['history', f'{SW}#664', f'item:{ITEM}'], db)
    assert got['refs'] == [f'{SW}#664', f'item:{ITEM}']   # the item id keeps its case
    assert [(e['ref'], e['touch']) for e in got['events']] == [(f'{SW}#664', True), (f'item:{ITEM}', True)]
    assert 'moved a board card' in got['events'][1]['what']


@pytest.mark.parametrize('case', ['other-field', 'redelivery', 'bad-signature', 'other-item', 'too-old'])
def test_a_board_item_event_that_is_no_status_move_is_not_a_touch(ie, tmp_path, case):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    if case == 'other-field':
        item_edit(st, 'm', NOW - 120, field='Reviewers', decisions=('skip',))
    elif case == 'redelivery':
        p = item_edit(st, 'm', NOW - 3000)
        st.add_received('m', 'projects_v2_item', p, {}, json.dumps(p).encode(), True, now=NOW - 60)
    elif case == 'bad-signature':
        item_edit(st, 'm', NOW - 120, sig_ok=False, reason='bad signature')
    elif case == 'other-item':
        item_edit(st, 'm', NOW - 120, node='PVTI_other')
    else:
        item_edit(st, 'm', NOW - ie.DAYS * 86400 - 60)
    touched = run_json(ie, ['touched'], db)['touched']
    want = {'redelivery': {f'item:{ITEM}': NOW - 3000}, 'other-item': {'item:PVTI_other': NOW - 120}}.get(case, {})
    assert touched == want
    hist = run_json(ie, ['history', f'item:{ITEM}'], db)['events']
    assert all(e['ref'] == f'item:{ITEM}' for e in hist)
    if case in ('other-field', 'other-item', 'too-old'):
        assert hist == []


def test_parse_refs_takes_item_ids_as_they_are(ie):
    assert ie.parse_refs([f'item:{ITEM}', f'item:{ITEM}', 'item:pvti_x']) == [f'item:{ITEM}', 'item:pvti_x']
    for bad in ['item:', 'item:a b', 'item:x;rm', 'items:x', 'item:' + 'x' * 101]:
        assert ie.parse_refs([bad]) is None
