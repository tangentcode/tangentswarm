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


# ---- tangentswarm #675: rows with no repo, the Staging place lines and the phase signals ----

def history_of(ie, db, refs):
    return run_json(ie, ['history', *refs], db)['events']


@pytest.mark.parametrize('place', ['Merging place', 'Staging place'])  # tangentswarm #835: old rows too
def test_a_swarm_row_with_no_repo_goes_to_the_one_repo_of_its_number(ie, tmp_path, place):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='Auto Review', pr=1095, repo=PL, now=NOW - 900)
    st.add_event('cascade', 'minbot-check', action='no pass', pr=1095, notes=[f'Auto Review: #1095 waits for the {place}'],
                 now=NOW - 600)
    hist = history_of(ie, db, [f'{PL}#1095'])
    assert [(e['ref'], e['touch'], e['phase']) for e in hist] == [(f'{PL}#1095', True, 'review?'), (f'{PL}#1095', False, 'wait')]
    assert f'waits for the {place}' in hist[1]['response']
    # the stopwatch is not reset by it: the touched map keeps the board move
    assert run_json(ie, ['touched'], db)['touched'] == {f'{PL}#1095': NOW - 900}


def test_a_row_with_no_repo_is_never_given_to_the_wrong_repo(ie, tmp_path):
    """Class 4 (keys qualified by repo): the same number in two repos, a named repo, another repo."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='In Progress', pr=7, repo=SW, now=NOW - 900)
    st.add_event('board', 'move', action='In Progress', pr=7, repo=PL, now=NOW - 890)
    st.add_event('stop-hook', 'stop', pr=7, notes=['#7 head pushed'], now=NOW - 800)                 # 7 is in two repos
    st.add_event('gh', 'command', action='pr ready 7', pr=7, notes=[f'gh pr ready 7 -R {PL}'], now=NOW - 700)   # named
    st.add_event('minbot', 'command', action='label remove 7', pr=7, notes=[f'minbot label remove 7 --repo {SW}'], now=NOW - 600)
    st.add_event('mcp', 'handoff', pr=7, notes=[f'{SW}#7 and {PL}#7'], now=NOW - 500)                # names two: nowhere
    st.add_event('board', 'move', action='Auto Review', pr=8, repo=SW, now=NOW - 400)
    st.add_event('gh', 'command', action='pr ready 8', pr=8, notes=[f'gh pr ready 8 -R {PL}'], now=NOW - 300)  # 8 named in PL
    pl = history_of(ie, db, [f'{PL}#7', f'{PL}#8'])
    assert [(e['ref'], e['what']) for e in pl] == [(f'{PL}#7', 'board move In Progress #7'), (f'{PL}#7', 'gh pr ready 7 #7'),
                                                   (f'{PL}#8', 'gh pr ready 8 #8')]
    sw = history_of(ie, db, [f'{SW}#7', f'{SW}#8'])
    assert [(e['ref'], e['what']) for e in sw] == [(f'{SW}#7', 'board move In Progress tangentswarm#7'),
                                                   (f'{SW}#7', 'minbot label remove 7 tangentswarm#7'),
                                                   (f'{SW}#8', 'board move Auto Review tangentswarm#8')]


def test_a_row_with_no_repo_and_no_known_repo_goes_nowhere(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('slots', 'resume', action='done', pr=9, now=NOW - 60)
    assert history_of(ie, db, [f'{PL}#9']) == []
    # a repo seen only before the window does not count
    st.add_event('board', 'move', action='In Progress', pr=9, repo=PL, now=NOW - ie.DAYS * 86400 - 60)
    hist = ie.history(ie.read_history(eventdb.EventStore(db)._db, [f'{PL}#9'], NOW), [f'{PL}#9'])
    assert [e['what'] for e in hist] == ['board move In Progress #9']


def place_row(st, notes, now):
    st.add_event('cascade', 'cascade', notes=notes, now=now)


def test_the_place_lines_go_to_the_prs_they_name(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    pr = f'{ie.PLACE_REPO}#1076'
    other = f'{ie.PLACE_REPO}#1077'
    wf = ', '.join(ie.TESTS)
    place_row(st, ['place: #1076, #1077 wait(s) for #1055 in Ready to merge to main or go back', 'park: pane %1'], NOW - 900)
    place_row(st, ['place: #1076 Auto Review -> Pending: the place is free', f'place: #1076 tests started on c9f4671f: {wf}'], NOW - 800)
    for i in range(3):
        place_row(st, [f'place: #1076 tests still running: {wf}'], NOW - 700 + i)
    place_row(st, [f'place: #1076 tests green on c9f4671f: {wf}', 'place: #1076 c9f4671f merged into staging (0b90a13e); staging redeploys'],
              NOW - 500)
    place_row(st, ['place: #1076 gate waits: the site does not serve it yet'], NOW - 400)
    place_row(st, [f'place: #1076 tests still running: {wf}'], NOW - 350)   # after another line: shown again
    place_row(st, ['place: #1076 Staging -> Ready: tests, staging and the gate pass on c9f4671f'], NOW - 300)
    place_row(st, ['place: #10760 tests started on x: y', 'Ready merge of board 4 queued'], NOW - 200)   # another number
    hist = history_of(ie, db, [pr, other])
    mine = [(e['phase'], e['response']) for e in hist if e['ref'] == pr]
    assert [p for p, _ in mine] == ['wait', 'tests', '', 'ci', 'ci', '', 'wait']
    assert 'park' not in mine[0][1] and 'Pending' in mine[1][1] and 'tests started' in mine[1][1]
    assert [e['ref'] for e in hist].count(other) == 1
    keys = [e['key'] for e in hist]
    assert len(keys) == len(set(keys))   # one place row given to two PRs: two keys
    assert all(e['touch'] is False for e in hist)


def test_the_place_lines_go_only_to_the_place_repo(ie, tmp_path):
    """Class 4: the place serves one repo, so #N of another repo gets no place line."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='Auto Review', pr=1076, repo=SW, now=NOW - 900)
    place_row(st, ['place: #1076 tests started on c9f4671f: x'], NOW - 800)
    hist = history_of(ie, db, [f'{SW}#1076'])
    assert [e['what'] for e in hist] == ['board move Auto Review tangentswarm#1076']
    assert SW != ie.PLACE_REPO


def test_place_lines_before_the_window_are_left_out(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    place_row(st, ['place: #5 tests started on x: y'], NOW - ie.DAYS * 86400 - 60)
    place_row(st, ['place: #5 tests green on x: y'], NOW - 60)
    hist = ie.history(ie.read_history(eventdb.EventStore(db)._db, [f'{ie.PLACE_REPO}#5'], NOW), [f'{ie.PLACE_REPO}#5'])
    assert [e['phase'] for e in hist] == ['ci']


def workflow(st, repo, n, path, action, now):
    p = payload(repo, n, 'pull_request', action, {'workflow_run': {'name': path.split('.')[0], 'path': f'.github/workflows/{path}',
                                                                    'pull_requests': [{'number': n}]}})
    hook(st, f'w{now}', 'workflow_run', p, now, decisions=['skip'])


@pytest.mark.parametrize('make,want', [
    (lambda st, ie: st.add_event('launcher', 'worker-start', action='claude', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('slots', 'resume', action='done', pr=1, repo=PL, now=NOW), 'dev'),
    # Codex P2 on #676: a worker start of every launcher (workeragent.log_start), and their launch rows
    (lambda st, ie: st.add_event('tslaunch', 'worker-start', action='claude', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('cursor', 'worker-start', action='cursor', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('some-new-launcher', 'worker-start', action='x', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('tslaunch', 'tslaunch', action='launched', pr=1, repo=PL, now=NOW), 'dev'),
    # tangentswarm #905: a row from before the rename
    (lambda st, ie: st.add_event('p6launch', 'p6-launch', action='launched', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('p6launch', 'p6-launch', action='held', pr=1, repo=PL, now=NOW), ''),
    (lambda st, ie: st.add_event('tslaunch', 'tslaunch', action='held', pr=1, repo=PL, now=NOW), ''),
    (lambda st, ie: st.add_event('tslaunch', 'tslaunch', action='failed', pr=1, repo=PL, now=NOW), ''),
    (lambda st, ie: st.add_event('cursor', 'start', action='cloud', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('cursor', 'start', action='cloud', pr=1, repo=PL, error='UnknownModel', now=NOW), ''),
    (lambda st, ie: st.add_event('cursor', 'tell', action='cloud', pr=1, repo=PL, now=NOW), ''),   # maybe only queued
    (lambda st, ie: st.add_event('cursor', 'tell', action='refused', pr=1, repo=PL, error='busy', now=NOW), ''),
    (lambda st, ie: st.add_event('cursor', 'tell', action='queued', pr=1, repo=PL, now=NOW), ''),
    (lambda st, ie: st.add_event('launcher', 'start', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('slots', 'feedback', action='done', pr=1, repo=PL, now=NOW), 'dev'),
    (lambda st, ie: st.add_event('slots', 'resume', action='held', pr=1, repo=PL, now=NOW), 'held'),
    (lambda st, ie: st.add_event('stop-hook', 'stop', pr=1, repo=PL, now=NOW), 'stop'),
    (lambda st, ie: st.add_event('codex', 'codex-round', action='round 1', pr=1, repo=PL, now=NOW), 'review'),
    (lambda st, ie: st.add_event('codex', 'codex-result', action='clean', pr=1, repo=PL, now=NOW), 'wait'),
    (lambda st, ie: st.add_event('codex', 'codex-result', action='findings', pr=1, repo=PL, now=NOW), 'wait'),
    (lambda st, ie: st.add_event('gh', 'command', action='pr ready 1', pr=1, repo=PL, notes=['gh pr ready 1'], now=NOW), 'review?'),
    (lambda st, ie: st.add_event('gh', 'command', action='pr ready 1', pr=1, repo=PL, notes=['gh pr ready 1 --undo'], now=NOW), ''),
    (lambda st, ie: st.add_event('readymerge', 'ready-merge', action='merged', pr=1, repo=PL, now=NOW), 'end'),
    (lambda st, ie: st.add_event('board', 'move', action='Done', pr=1, repo=PL, error='gh failed', now=NOW), ''),
    (lambda st, ie: st.add_event('watch', 'alert', pr=1, repo=PL, now=NOW), ''),
    (lambda st, ie: hook(st, 'r', 'pull_request', payload(PL, 1, 'pull_request', 'ready_for_review'), NOW), 'review?'),
    (lambda st, ie: hook(st, 'c', 'pull_request', payload(PL, 1, 'pull_request', 'closed'), NOW), 'end'),
    (lambda st, ie: hook(st, 'i', 'issues', payload(PL, 1, 'issue', 'closed'), NOW), 'end'),
    (lambda st, ie: hook(st, 'x', 'issue_comment', payload(PL, 1), NOW), ''),
    (lambda st, ie: workflow(st, PL, 1, ie.TESTS[0], 'requested', NOW), 'tests'),
    (lambda st, ie: workflow(st, PL, 1, ie.TESTS[0], 'completed', NOW), ''),
    (lambda st, ie: workflow(st, PL, 1, 'no-work-prs.yml', 'requested', NOW), ''),
])
def test_the_phase_signal_of_each_kind_of_event(ie, tmp_path, make, want):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    make(st, ie)
    hist = history_of(ie, db, [f'{PL}#1'])
    assert len(hist) == 1 and hist[0]['phase'] == want


def test_the_test_workflows_are_the_configured_ones(ie, tmp_path, monkeypatch):
    monkeypatch.setattr(ie, 'TESTS', ('only.yml',))
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    workflow(st, PL, 1, 'only.yml', 'requested', NOW - 10)
    workflow(st, PL, 1, 'other.yml', 'requested', NOW)
    assert [e['phase'] for e in ie.history(rows(st), [f'{PL}#1'])] == ['tests', '']


@pytest.mark.parametrize('line,want', [
    ('place: #1 Auto Review -> Pending: the place is free', 'tests'),
    ('place: #1 tests started on abc: x', 'tests'),
    ('place: #1 tests started, not reported yet: x', 'tests'),
    ('place: #1 tests still running: x', ''),
    ('place: #1 tests did not start: boom; the next pass tries again', ''),
    ('place: #1 tests green on abc: x', 'ci'),
    ('place: #1 abc merged into staging (def); staging redeploys', 'ci'),
    ('place: #1 waits for staging to serve abc: lag', 'ci'),
    ('place: #1 gate waits: not served', 'ci'),
    ('place: #1 waits for the rerun of the work Redeploy run 5 on abc', 'ci'),
    ('place: #1 Pending -> Staging: tests green', 'ci'),
    ('place: #1 Staging -> Ready: tests, staging and the gate pass on abc', 'wait'),
    # tangentswarm #835: the lines say Merging; the older rows above still get their signal
    ('place: #1 Merge Queue -> Merging: the place is free', 'tests'),
    ('place: #1 Merging -> Ready: tests, staging and the gate pass on abc', 'wait'),
    ('place: #1 takes the AI path: no other PR without the label is in Merging or Ready', ''),
    ('place: #1 Auto Review -> Merge Queue: passed the MinBot check: waits for the place', 'wait'),  # #741
    ('place: #1 Merge Queue -> Pending: the place is free', 'tests'),
    ('place: did: #1 -> In Progress: the test run x on abc ended failure', 'wait'),
    ('place: #2, #1 wait(s) for #3 in Ready to merge to main or go back', 'wait'),
    ('place: #1 waits: a human-review PR is ahead', 'wait'),
    ('place: #1 takes the AI path: no other PR without the label is in Staging or Ready', ''),
])
def test_the_phase_signal_of_each_place_line(ie, line, want):
    assert ie.place_signal(line) == want


def item_move_to(st, delivery, to, now, field='Status', sig_ok=True):
    p = {'action': 'edited', 'projects_v2_item': {'node_id': ITEM, 'content_node_id': 'I_x', 'content_type': 'Issue'},
         'changes': {'field_value': {'field_name': field, 'from': {'name': 'Todo'}, 'to': {'name': to}}},
         'sender': {'login': 'tangentstorm'}}
    hook(st, delivery, 'projects_v2_item', p, now, decisions=('skip',), sig_ok=sig_ok,
         reason=None if sig_ok else 'bad signature', handled=sig_ok)


@pytest.mark.parametrize('to,want', [('In Progress', 'dev?'), ('Blocked', 'blocked'), ('Needs Input', 'input'), ('Done', 'end'), ('Auto Review', 'review?'),
                                     ('Staging', 'ci'), ('Merging', 'ci'), ('Some New Column', '')])
def test_a_move_by_hand_on_the_board_gives_the_signal_of_its_column(ie, tmp_path, to, want):
    """Codex P2 on #676: a projects_v2_item Status edit (a move by hand) names its column in
    changes.field_value.to.name; it is a phase change like a swarm move."""
    db = tmp_path / 'e.sqlite'
    item_move_to(eventdb.EventStore(db), 'm', to, NOW - 60)
    hist = run_json(ie, ['history', f'item:{ITEM}'], db)['events']
    assert [e['phase'] for e in hist] == [want]


def test_an_edit_of_another_field_or_a_bad_signature_is_no_phase_change(ie, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    item_move_to(st, 'p', 'Done', NOW - 60, field='Priority')
    item_move_to(st, 'b', 'Done', NOW - 30, sig_ok=False)
    assert [e['phase'] for e in ie.history(rows(st), [f'item:{ITEM}'])] == []
    assert ie.phase_signal({'event': 'projects_v2_item/edited', 'rows': [{'stage': 'received', 'body': json.dumps(
        {'changes': {'field_value': {'field_name': 'Priority', 'to': {'name': 'Done'}}}})}]}) == ''
    assert ie.phase_signal({'event': 'projects_v2_item/edited', 'sig_bad': True, 'rows': [{'stage': 'received', 'body': json.dumps(
        {'changes': {'field_value': {'field_name': 'Status', 'to': {'name': 'Done'}}}})}]}) == ''


@pytest.mark.parametrize('changes,want', [({'status': {'from': {'name': 'Todo'}, 'to': {'name': 'Done'}}}, 'end'),
                                          ({'status': {'from': {'name': 'Todo'}}}, ''),
                                          ({'status': {'to': 'Blocked'}}, 'blocked'),
                                          (None, '')])
def test_an_issue_status_change_with_a_to_status_is_a_phase_change(ie, tmp_path, changes, want):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    status_changed(st, 's', 664, NOW - 60, changes)
    assert [e['phase'] for e in ie.history(rows(st), [f'{SW}#664'])] == [want]


def test_a_cursor_follow_up_that_failed_into_the_queue_keeps_the_wait(ie, tmp_path):
    """Codex P2 on #676: a refused follow-up still writes tell/cloud (it is queued for retry).
    The wait after the Codex result stays a wait; only a real worker start or resume is dev."""
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    st.add_event('codex', 'codex-result', action='findings', pr=1, repo=PL, now=NOW - 30)
    st.add_event('cursor', 'tell', action='refused', pr=1, repo=PL, error='CursorError: busy', now=NOW - 20)
    st.add_event('cursor', 'tell', action='cloud', pr=1, repo=PL, now=NOW - 19)
    assert [e['phase'] for e in ie.history(rows(st), [f'{PL}#1'])] == ['wait', '', '']


# ---- tangentswarm #845 (Codex on PR #856): moved is true for a real column move only ----------

def ready_for_review(st):
    p = {'action': 'ready_for_review', 'repository': {'full_name': PL}, 'pull_request': {'number': 1}, 'sender': {'login': 'u'}}
    st.add_received('r', 'pull_request', p, {}, json.dumps(p).encode(), True, decisions=['skip'], now=NOW)


@pytest.mark.parametrize('make,want', [
    (lambda st, ie: st.add_event('board', 'move', action='Auto Review', pr=1, repo=PL, now=NOW), ('review?', True)),
    (lambda st, ie: st.add_event('board', 'move', action='Some New Column', pr=1, repo=PL, now=NOW), ('', True)),
    (lambda st, ie: ready_for_review(st), ('review?', False)),
    (lambda st, ie: st.add_event('gh', 'command', action='pr ready 1', pr=1, repo=PL, notes=['gh pr ready 1'], now=NOW), ('review?', False)),
    (lambda st, ie: workflow(st, PL, 1, ie.TESTS[0], 'requested', NOW), ('tests', False)),
    (lambda st, ie: st.add_event('codex', 'codex-result', action='clean', pr=1, repo=PL, now=NOW), ('wait', False)),
    (lambda st, ie: st.add_event('readymerge', 'ready-merge', action='merged', pr=1, repo=PL, now=NOW), ('end', False)),
    # a move that failed or was skipped moved no card, and says nothing about its column
    (lambda st, ie: st.add_event('board', 'move', action='Blocked', pr=1, repo=PL, error='boom', now=NOW), ('', False)),
    (lambda st, ie: st.add_event('board', 'move', action='Blocked', pr=1, repo=PL, decisions=['skipped: archived'], now=NOW), ('', False)),
])
def test_only_a_real_column_move_is_moved(ie, tmp_path, make, want):
    db = tmp_path / 'e.sqlite'
    make(eventdb.EventStore(db), ie)
    assert [(e['phase'], e['moved']) for e in history_of(ie, db, [f'{PL}#1'])] == [want]


@pytest.mark.parametrize('to,want', [({'name': 'Auto Review'}, ('review?', True)), ({'name': 'Blocked'}, ('blocked', True)),
                                     (None, ('', True))])   # None: the Status was cleared
def test_a_move_by_hand_is_moved(ie, to, want):
    e = {'event': 'projects_v2_item/edited', 'rows': [{'stage': 'received', 'body': json.dumps(
        {'changes': {'field_value': {'field_name': 'Status', 'to': to}}})}]}
    assert (ie.phase_signal(e), ie.column_move(e) is not None) == want
    assert ie.column_move(dict(e, sig_bad=True)) is None
    assert ie.column_move(dict(e, status='failed')) is None
