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
    assert body['ok'] and body['n_events'] == 3 and body['n_skipped'] == 1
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
    assert body['n_events'] == 3 and body['n_skipped'] == 3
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


def test_agents_line_formats_the_rows_like_the_terminal(feed):
    st = dict(at=NOW, host=dict(load=[1.0, 2.0, 3.0], cpus=4, mem=None, mem_error='no cgroup', claudes=2, max_claudes=10),
              capacity=dict(free=0, why='busy'), agents=[
                  dict(pane='%1', index=1, window='mn-1-a', claude=42, state='idle', idle_s=180, blocked=None,
                       screen_s=90, tests=[], other=[(5, 'python3 -m pytest')], mem=200 * 1024 ** 2, cpu=12.5,
                       pr=99, card='Pending'),
                  dict(pane='%2', index=2, window='mn-2-b', claude=43, state='blocked', idle_s=None,
                       blocked='exit_menu', screen_s=None, tests=[(6, 'npx vitest run')], other=[], mem=0, cpu=None,
                       pr=None, card=None)])
    body = feed.agents_body(st)
    assert body['ok'] and body['capacity_free'] == 0 and body['header'][1] == 'capacity: none: busy'
    a, b = body['agents']
    assert (a['state_text'], a['screen'], a['mem'], a['card'], a['pr']) == ('idle 3m', '1m', '200M', 'Staging', 99)
    assert b['state_text'] == 'BLOCKED' and b['procs'].startswith('on exit_menu; tests: vitest') and b['tests']
    assert body['summary'] == '2 panes; 2 with a Claude (0 active); 1 running tests'
    json.dumps(body)


def test_run_agents_reports_a_bad_sample_and_goes_on(feed):
    out = io.StringIO()
    n = []

    def sample():
        n.append(1)
        if len(n) == 1:
            raise OSError('tmux gone')
        return dict(at=NOW, host=dict(load=[0, 0, 0], cpus=1, mem=None, mem_error='', claudes=0, max_claudes=1),
                    capacity=dict(free=1, why=''), agents=[])

    feed.run_agents(out=out, sleep=lambda s: None, polls=2, sample=sample)
    got = lines(out)
    assert got[0]['ok'] is False and 'tmux gone' in got[0]['error']
    assert got[1]['ok'] is True and got[1]['agents'] == []
    # the hub's change key (ws.mts stableKey) drops '"generated_at":<n>,' from the compact line
    assert out.getvalue().splitlines()[1].startswith('{"ok":true,"generated_at":')


def test_main_takes_only_the_fixed_arguments(feed, capsys):
    assert feed.main(['--db', '/etc/passwd']) == 2
    assert feed.main([]) == 2
