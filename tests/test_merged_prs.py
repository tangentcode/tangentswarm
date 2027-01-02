"""web/server/merged_prs.py: the PRs merged to the default branch, by repo, for the merged-PRs
chart at the top of the status page (tangentswarm #723). Only the local events DB: no network."""
import io
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tangentswarm import eventdb

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
SW = 'tangentcode/tangentswarm'
PL = 'tangentcode/platform'
NOW = 1_800_000_000.0


@pytest.fixture
def mp(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import merged_prs
    return merged_prs


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def closed(repo, n, merged_at, merged=True, base='main', default='main', action='closed'):
    return {'action': action, 'number': n,
            'repository': {'full_name': repo, 'default_branch': default},
            'pull_request': {'number': n, 'merged': merged, 'merged_at': iso(merged_at) if merged else None,
                             'base': {'ref': base}},
            'sender': {'login': 'tangentstorm'}}


def hook(st, delivery, p, now, sig_ok=True, reason=None, event='pull_request'):
    st.add_received(delivery, event, p, {}, json.dumps(p).encode(), sig_ok, reason=reason, now=now)


def read(mp, path, now=NOW):
    out = io.StringIO()
    rc = mp.run([], str(path), out=out, now=now)
    return rc, json.loads(out.getvalue())


def test_counts_merges_to_the_default_branch_by_repo(mp, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'a', closed(SW, 10, NOW - 7200), NOW - 7190)
    hook(st, 'b', closed(PL, 20, NOW - 3600, default='master', base='master'), NOW - 3590)
    rc, got = read(mp, db)
    assert rc == 0 and got['ok']
    assert got['merges'] == [{'repo': SW, 'n': 10, 'at': NOW - 7200}, {'repo': PL, 'n': 20, 'at': NOW - 3600}]
    assert got['since'] == NOW - mp.DAYS * 86400


@pytest.mark.parametrize('case', ['not-merged', 'other-base', 'bad-signature', 'opened', 'no-default', 'not-a-pr',
                                  'too-old'])
def test_leaves_out_what_is_not_a_merge_to_the_default_branch(mp, tmp_path, case):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    t = NOW - 600
    if case == 'not-merged':
        hook(st, 'x', closed(SW, 1, t, merged=False), t)
    elif case == 'other-base':
        hook(st, 'x', closed(SW, 1, t, base='work'), t)
    elif case == 'bad-signature':
        hook(st, 'x', closed(SW, 1, t), t, sig_ok=False, reason='bad signature')
    elif case == 'opened':
        hook(st, 'x', closed(SW, 1, t, action='opened'), t)
    elif case == 'no-default':
        p = closed(SW, 1, t)
        del p['repository']['default_branch']
        hook(st, 'x', p, t)
    elif case == 'not-a-pr':
        hook(st, 'x', closed(SW, 1, t), t, event='issues')
    elif case == 'too-old':
        old = NOW - (mp.DAYS + 2) * 86400
        hook(st, 'x', closed(SW, 1, old), old)
    _, got = read(mp, db)
    assert got['merges'] == []


def test_a_redelivery_counts_once_and_the_same_number_in_two_repos_counts_twice(mp, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    p = closed(SW, 7, NOW - 900)
    hook(st, 'd1', p, NOW - 890)
    hook(st, 'd1', p, NOW - 500)        # GitHub redelivery: a 'duplicate' row
    hook(st, 'd2', p, NOW - 100)        # a manual redelivery has a new delivery id
    hook(st, 'd3', closed(PL, 7, NOW - 800), NOW - 790)
    _, got = read(mp, db)
    assert [(x['repo'], x['n']) for x in got['merges']] == [(SW, 7), (PL, 7)]
    assert got['merges'][0]['at'] == NOW - 900


def test_the_merge_time_is_merged_at_else_the_row_time(mp, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    p = closed(SW, 3, NOW - 5000)
    p['pull_request']['merged_at'] = 'not a time'
    hook(st, 'a', p, NOW - 4000)
    # merged at the edge of the window, the row a bit later: it counts by its merge time
    edge = NOW - mp.DAYS * 86400 + 10
    hook(st, 'b', closed(SW, 4, edge), edge + 60)
    _, got = read(mp, db)
    assert got['merges'] == [{'repo': SW, 'n': 4, 'at': edge}, {'repo': SW, 'n': 3, 'at': NOW - 4000}]


def test_legacy_rows_with_no_body_or_bad_json_are_skipped(mp, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_received('old', 'pull_request', closed(SW, 1, NOW - 60), {}, None, True, now=NOW - 60)
    st.add_received('bad', 'pull_request', closed(SW, 2, NOW - 60), {}, b'{not json', True, now=NOW - 60)
    hook(st, 'ok', closed(SW, 3, NOW - 60), NOW - 60)
    _, got = read(mp, db)
    assert [x['n'] for x in got['merges']] == [3]


def test_no_db_yet_is_an_empty_answer_and_the_db_is_opened_read_only(mp, tmp_path):
    rc, got = read(mp, tmp_path / 'none.sqlite')
    assert rc == 0 and got['ok'] and got['merges'] == []
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    hook(st, 'a', closed(SW, 1, NOW - 60), NOW - 60)
    before = db.stat().st_mtime_ns, sqlite3.connect(db).execute('SELECT count(*) FROM events').fetchone()
    read(mp, db)
    assert (db.stat().st_mtime_ns, sqlite3.connect(db).execute('SELECT count(*) FROM events').fetchone()) == before


def test_a_db_error_is_a_failed_answer(mp, tmp_path):
    db = tmp_path / 'e.sqlite'
    db.write_bytes(b'not a sqlite file at all' * 100)
    rc, got = read(mp, db)
    assert rc == 1 and got['ok'] is False and got['error'].startswith('events DB:')


def test_takes_no_arguments(mp, tmp_path):
    out = io.StringIO()
    assert mp.run(['x'], str(tmp_path / 'e.sqlite'), out=out) == 2
    assert json.loads(out.getvalue())['ok'] is False


def test_gives_the_title_and_the_closed_tickets_of_the_body(mp, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    p = closed(SW, 5, NOW - 60)
    p['pull_request'].update(title='Show <b>merged</b> PRs', body='Fixes #3, closes: tangentcode/platform#9\nFixes #3')
    hook(st, 'a', p, NOW - 50)
    _, got = read(mp, db)
    assert got['merges'] == [{'repo': SW, 'n': 5, 'at': NOW - 60, 'title': 'Show <b>merged</b> PRs',
                              'closes': [f'{SW}#3', f'{PL}#9']}]


@pytest.mark.parametrize('text,refs', [
    (None, []),
    ('See #3. It fixes nothing. prefixes #4', []),
    ('<!-- Fixes #1 -->\n```\nFixes #2\n```\n`Closes #3`\nResolved #4', [f'{SW}#4']),
    ('Fixes https://github.com/tangentcode/platform/issues/12', [f'{PL}#12']),
    ('Closes #50\nCloses #507', [f'{SW}#50', f'{SW}#507']),
])
def test_closing_refs(mp, text, refs):
    assert mp.closing_refs(text, SW) == refs
