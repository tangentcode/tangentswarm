"""web/server/events_feed.py: the live feed of the web events panel (tangentswarm #508)."""
import io
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

from tangentswarm import eventdb

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
REPO = {'full_name': 'tangentcode/platform'}
DAY = datetime(2026, 12, 13, 12, 0, tzinfo=eventdb.ET)
NOW = DAY.timestamp()


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import events_feed
    return events_feed


def lines(out):
    return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


def merged(st, delivery, pr, now):
    p = {'action': 'closed', 'repository': REPO, 'pull_request': {'number': pr}, 'sender': {'login': 'tangentstorm'}}
    st.add_received(delivery, 'pull_request', p, {}, json.dumps(p).encode(), True, decisions=['merged'], now=now)
    return p


def test_events_line_merges_rows_and_keeps_the_skipped_ones_flagged(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    p = merged(st, 'd1', 513, NOW - 30)
    st.add('handled', 'd1', 'pull_request', p, decisions=['merged'], pr=513, notes=['#513 -> Done'], now=NOW - 29)
    st.add_received('d2', 'ping', {'zen': 'x'}, {}, b'{}', True, decisions=['skip'], now=NOW - 25)
    st.add_received('d3', 'pull_request', None, {}, b'x', False, reason='bad signature', now=NOW - 20)
    st.add_event('webhook', 'board', action='move', pr=7, repo='tangentcode/tangentswarm', notes=['#7 -> Done'],
                 now=NOW - 10)
    body = feed.events_body([dict(r) for r in st.rows()], '', 'db')
    assert body['ok'] and body['n_events'] == 3 and body['n_noise'] == 1
    evs = body['events']
    assert [(e['event'], e['status']) for e in evs] == [
        ('pull_request/closed', 'handled'), ('ping', 'skipped'), ('pull_request', 'failed'), ('webhook board move', '')]
    assert evs[0]['outcome'] == 'moved #513 to Done' and evs[0]['where'] == '#513' and evs[0]['time'] == '11:59:30'
    assert evs[2]['sig_bad'] is True
    assert evs[3]['where'] == 'tangentswarm#7'  # another repo than the platform: named
    assert len({e['key'] for e in evs}) == 4
    json.dumps(body)  # JSON-safe


def test_events_line_keeps_the_newest_of_each_kind(feed):
    rows = []
    for i in range(6):
        rows.append(dict(id=i + 1, stage='received', delivery=f'd{i}', event='ping' if i % 2 else 'push', sig_ok=1,
                         decisions=json.dumps(['skip'] if i % 2 else ['codex']), received=NOW + i,
                         received_at=f'2026-12-13T12:00:0{i}-05:00'))
    body = feed.events_body(rows, '', 'db', limit=2)
    assert body['n_events'] == 3 and body['n_noise'] == 3
    assert [e['time'] for e in body['events']] == ['12:00:02', '12:00:03', '12:00:04', '12:00:05']


def test_run_events_prints_a_line_only_on_a_change(feed, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    p = merged(st, 'd1', 513, NOW - 30)
    out = io.StringIO()
    calls = []

    def sleep(_s):  # between polls: the delivery is handled, then nothing changes
        calls.append(1)
        if len(calls) == 1:
            st.add('handled', 'd1', 'pull_request', p, decisions=['merged'], pr=513, notes=['#513 -> Done'], now=NOW - 5)

    feed.run_events(str(db), out=out, sleep=sleep, polls=3, now=lambda: DAY)
    got = lines(out)
    assert [g['events'][0]['status'] for g in got] == ['queued', 'handled']  # the 3rd poll: no change, no line


def test_run_events_waits_for_the_db_and_starts_over_on_a_new_day(feed, tmp_path):
    db = tmp_path / 'e.sqlite'
    out = io.StringIO()
    days = iter([DAY, DAY, DAY.replace(day=14)])
    made = []

    def sleep(_s):
        if not made:
            st = eventdb.EventStore(db)
            merged(st, 'd1', 513, NOW - 30)
            made.append(st)

    feed.run_events(str(db), out=out, sleep=sleep, polls=3, now=lambda: next(days))
    got = lines(out)
    assert got[0]['events'] == [] and 'no event DB' in got[0]['note']
    assert len(got[1]['events']) == 1
    assert got[2]['since'].startswith('2026-12-14') and got[2]['events'] == []  # yesterday's rows are gone


def test_main_takes_only_the_fixed_arguments(feed, capsys):
    assert feed.main(['--db', '/etc/passwd']) == 2
    assert feed.main([]) == 2
    assert feed.main(['agents']) == 2  # tangentswarm #553: the page has no Agents view
    assert 'agents' not in capsys.readouterr().err


def test_the_feed_has_no_agents_reader(feed):
    assert not hasattr(feed, 'run_agents') and not hasattr(feed, 'agents_body')


# -- tangentswarm #584: every event is in the list, in plain words -----------------------------

SWARM = {'full_name': 'tangentcode/tangentswarm'}
WHO = {'login': 'tangentstorm'}
ISSUE_URL = 'https://github.com/tangentcode/tangentswarm/issues/583'


def deliver(st, delivery, event, payload, decisions=('skip',), now=NOW, notes=None):
    st.add_received(delivery, event, payload, {}, json.dumps(payload).encode(), True, decisions=list(decisions), now=now)
    if notes is not None:
        st.add('handled', delivery, event, payload, decisions=list(decisions), notes=notes, now=now + 1)


def body_of(feed, st):
    return feed.events_body([dict(r) for r in st.rows()], '', 'db')


def test_a_new_issue_shows_its_author_target_link_and_title(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    deliver(st, 'd1', 'issues', {'action': 'opened', 'repository': SWARM, 'sender': WHO, 'issue': {
        'number': 583, 'title': 'The events list should show every event', 'html_url': ISSUE_URL}},
        notes=['skip: issues/opened is not a swarm trigger'])
    [e] = body_of(feed, st)['events']
    assert e['what'] == 'tangentstorm opened issue tangentswarm #583'
    assert e['text'] == 'The events list should show every event'
    assert e['url'] == ISSUE_URL and e['kind'] == 'github'
    assert e['noise'] is False                      # shown by default, not collapsed
    assert e['response'] == 'no action (issues/opened is not a swarm trigger)'
    assert e['actor'] == 'tangentstorm' and e['where'] == 'tangentswarm#583'


def test_a_new_comment_shows_a_short_excerpt_and_its_own_link(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    long = 'Please look at this.\n\n' + 'word ' * 100
    deliver(st, 'd1', 'issue_comment', {'action': 'created', 'repository': SWARM, 'sender': WHO,
                                        'issue': {'number': 583, 'title': 'T', 'html_url': ISSUE_URL},
                                        'comment': {'body': long, 'html_url': ISSUE_URL + '#issuecomment-9'}})
    [e] = body_of(feed, st)['events']
    assert e['what'] == 'tangentstorm commented on tangentswarm #583'
    assert e['text'].startswith('Please look at this. word word') and e['text'].endswith('...')
    assert len(e['text']) <= feed.events_view.EXCERPT and '\n' not in e['text']
    assert e['url'] == ISSUE_URL + '#issuecomment-9'
    assert e['status'] == 'skipped' and e['noise'] is False and e['response'] == 'no action'


def test_the_swarm_answer_is_a_second_part_not_a_replacement(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    deliver(st, 'd1', 'issue_comment', {'action': 'created', 'repository': SWARM, 'sender': WHO,
                                        'issue': {'number': 583, 'html_url': ISSUE_URL, 'pull_request': {}},
                                        'comment': {'body': 'fix it', 'html_url': ISSUE_URL + '#issuecomment-1'}},
            decisions=['relay'], notes=['#583 relayed to its worker'])
    deliver(st, 'd2', 'pull_request', {'action': 'opened', 'repository': SWARM, 'sender': WHO, 'pull_request': {
        'number': 587, 'title': 'events: list every event', 'html_url': 'https://github.com/tangentcode/tangentswarm/pull/587'}},
        decisions=['codex'], now=NOW + 5)
    a, b = body_of(feed, st)['events']
    assert (a['what'], a['text'], a['response']) == (
        'tangentstorm commented on tangentswarm #583', 'fix it', 'handled: relayed to #583 worker')
    assert (b['what'], b['text'], b['response']) == (
        'tangentstorm opened PR tangentswarm #587', 'events: list every event', 'queued')
    assert b['url'].endswith('/pull/587')


def test_bot_noise_is_flagged_for_collapse_and_nothing_is_dropped(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    run = {'action': 'completed', 'repository': SWARM, 'sender': {'login': 'github-actions[bot]'}, 'workflow_run': {
        'name': 'tests', 'conclusion': 'success', 'html_url': 'https://github.com/tangentcode/tangentswarm/actions/runs/1',
        'pull_requests': [{'number': 587}]}}
    deliver(st, 'd1', 'workflow_run', run)                                   # no action: noise
    deliver(st, 'd2', 'workflow_run', run, decisions=['ci'], now=NOW + 1)    # the swarm acts on it: not noise
    deliver(st, 'd3', 'check_suite', {'action': 'requested', 'repository': SWARM, 'check_suite': {}}, now=NOW + 2)
    comment = {'action': 'created', 'repository': SWARM, 'sender': WHO, 'issue': {'number': 583},
               'comment': {'body': 'hi'}}
    deliver(st, 'd4', 'issue_comment', comment, decisions=['relay'], now=NOW + 3)
    st.add_received('d4', 'issue_comment', comment, {}, json.dumps(comment).encode(), True, now=NOW + 4)  # redelivery
    st.add_event('cascade', 'cascade', now=NOW + 5)                           # a pass that did nothing
    body = body_of(feed, st)
    got = [(e['what'], e['noise'], e['response']) for e in body['events']]
    assert got == [
        ('workflow tests success for tangentswarm #587', True, 'no action'),
        ('workflow tests success for tangentswarm #587', False, 'queued'),
        ('check suite requested for tangentswarm', True, 'no action'),
        ('tangentstorm commented on tangentswarm #583', False, 'queued'),
        ('cascade', True, 'no action (nothing to do)')]
    assert body['n_events'] == 2 and body['n_noise'] == 3
    assert body['events'][0]['url'].endswith('/actions/runs/1')
    assert body['events'][3]['url'] == 'https://github.com/tangentcode/tangentswarm/issues/583'  # built: no html_url


def test_a_redelivery_alone_is_noise_with_the_words_of_its_event(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    comment = {'action': 'created', 'repository': SWARM, 'sender': WHO, 'issue': {'number': 583},
               'comment': {'body': 'hi'}}
    deliver(st, 'd4', 'issue_comment', comment, decisions=['relay'], now=NOW - 90000)   # the first receipt: yesterday
    st.add_received('d4', 'issue_comment', comment, {}, json.dumps(comment).encode(), True, now=NOW)
    rows = [dict(r) for r in st.rows() if r['received'] >= NOW]
    [e] = feed.events_body(rows, '', 'db')['events']
    assert (e['what'], e['noise'], e['response']) == ('tangentstorm commented on tangentswarm #583', True,
                                                      'no action (redelivery)')


def test_swarm_actions_and_failures_show_as_before(feed, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    st.add_event('launcher', 'launch', pr=7, repo='tangentcode/tangentswarm', actor='mn-7', notes=['started'], now=NOW)
    st.add_event('webhook', 'board', action='move', pr=7, repo='tangentcode/tangentswarm', error='boom', now=NOW + 1)
    st.add_received('d3', 'pull_request', None, {}, b'{"sender": {"login": "evil"}, "action": "opened"}', False,
                    reason='bad signature', now=NOW + 2)
    a, b, c = body_of(feed, st)['events']
    assert (a['kind'], a['what'], a['actor'], a['response'], a['url']) == (
        'swarm', 'launcher launch tangentswarm#7', 'mn-7', 'started', '')
    assert (b['what'], b['status'], b['error'], b['noise']) == ('webhook board move tangentswarm#7', 'failed', 'boom', False)
    # a bad signature: the body is not from GitHub, so no word of it is shown
    assert c['sig_bad'] is True and c['what'] == 'pull_request' and 'evil' not in json.dumps(c) and c['noise'] is False


def test_the_follower_keeps_the_words_after_it_drops_the_body(feed, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    deliver(st, 'd1', 'issues', {'action': 'opened', 'repository': SWARM, 'sender': WHO, 'issue': {
        'number': 583, 'title': 'A title', 'html_url': ISSUE_URL}}, now=NOW - 30)
    out = io.StringIO()
    feed.run_events(str(db), out=out, sleep=lambda _s: None, polls=1, now=lambda: DAY)
    [e] = lines(out)[0]['events']
    assert (e['what'], e['text'], e['url']) == ('tangentstorm opened issue tangentswarm #583', 'A title', ISSUE_URL)


def test_noise_does_not_push_an_event_on_the_work_out_of_the_line(feed):
    rows = [dict(id=1, stage='received', delivery='c', event='issue_comment', action='created', sig_ok=1,
                 decisions=json.dumps(['skip']), received=NOW, received_at='2026-12-13T12:00:00-05:00')]
    for i in range(5):
        rows.append(dict(id=i + 2, stage='received', delivery=f'w{i}', event='workflow_run', action='completed',
                         sig_ok=1, decisions=json.dumps(['skip']), received=NOW + 1 + i,
                         received_at=f'2026-12-13T12:00:0{i + 1}-05:00'))
    body = feed.events_body(rows, '', 'db', limit=2)
    assert [e['event'] for e in body['events']] == ['issue_comment/created', 'workflow_run/completed',
                                                    'workflow_run/completed']
    assert body['n_events'] == 1 and body['n_noise'] == 5


def test_a_payload_that_breaks_the_words_does_not_stop_the_feed(feed, monkeypatch):
    def boom(_r):
        raise TypeError('odd payload')

    monkeypatch.setattr(feed.events_view, 'describe', boom)
    rows = [dict(id=1, stage='received', delivery='c', event='issue_comment', action='created', sig_ok=1,
                 decisions=json.dumps(['skip']), received=NOW, received_at='2026-12-13T12:00:00-05:00')]
    [e] = feed.events_body(rows, '', 'db')['events']
    assert (e['what'], e['noise'], e['response']) == ('issue_comment/created', False, 'no action')
