"""tangentswarm #965: the time indexes of the events DB, and the touched map that is kept between runs."""
import io
import json
import random
import sqlite3
import threading
from pathlib import Path

import pytest

from tangentswarm import eventdb, webhook

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
SW, PL = 'tangentcode/tangentswarm', 'tangentcode/platform'
NOW = 1_800_000_000.0
DAY = 86400


@pytest.fixture
def ie(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import issue_events
    return issue_events


def plan(db, q, args):
    return [r[3] for r in db.execute('EXPLAIN QUERY PLAN ' + q, args)]


def big_db(path, monkeypatch, n=30):
    """A DB from before #965 that is too big for a build at open."""
    monkeypatch.setattr(eventdb, 'SMALL_DB', -1)
    st = eventdb.EventStore(path)
    for i in range(n):
        st.add_event('board', 'move', action='Done', pr=i + 1, repo=SW, now=NOW - i)
    assert set(eventdb.missing_indexes(st._db)) == set(eventdb.TIME_INDEXES)
    return st


# ---- the indexes ------------------------------------------------------------------------------

def test_recovery_and_the_window_read_search_an_index(ie, tmp_path):
    st = eventdb.EventStore(tmp_path / 'e.sqlite')
    seen = []
    st._db.set_trace_callback(seen.append)
    st.unhandled(NOW - DAY, NOW)
    ie.read_window(st._db, NOW - DAY)
    ie.read_new(st._db, 0, 5, NOW - DAY)
    st._db.set_trace_callback(None)
    recovery, window, new = [plan(st._db, q, ()) for q in seen]
    assert any('ev_recovery (received>? AND received<?)' in x for x in recovery)
    assert any('ev_received (received>?)' in x for x in window)
    assert any('INTEGER PRIMARY KEY (rowid>? AND rowid<?)' in x for x in new)
    assert not any(x.startswith('SCAN') for x in recovery + window + new)


def test_opening_a_big_db_builds_nothing_and_a_small_one_is_ready(tmp_path, monkeypatch):
    path = tmp_path / 'e.sqlite'
    big_db(path, monkeypatch)
    assert set(eventdb.missing_indexes(eventdb.EventStore(path)._db)) == set(eventdb.TIME_INDEXES)
    monkeypatch.setattr(eventdb, 'SMALL_DB', 30)
    assert eventdb.missing_indexes(eventdb.EventStore(path)._db) == []


def test_build_indexes_builds_each_once(tmp_path, monkeypatch):
    path = tmp_path / 'e.sqlite'
    st = big_db(path, monkeypatch)
    assert [n for n, _ in eventdb.build_indexes(path)] == list(eventdb.TIME_INDEXES)
    assert eventdb.missing_indexes(st._db) == [] and eventdb.build_indexes(path) == []
    assert eventdb.build_indexes(tmp_path / 'none.sqlite') == [] and not (tmp_path / 'none.sqlite').exists()


def test_a_build_over_the_lock_limit_is_rolled_back_and_the_writers_go_on(tmp_path, monkeypatch):
    path = tmp_path / 'e.sqlite'
    st = big_db(path, monkeypatch, n=5000)
    with pytest.raises(sqlite3.OperationalError, match='interrupted'):
        eventdb.build_indexes(path, max_lock=-1)
    assert set(eventdb.missing_indexes(st._db)) == set(eventdb.TIME_INDEXES)
    assert st.add_event('board', 'move', pr=1, repo=SW)   # no lock is left
    assert len(eventdb.build_indexes(path)) == len(eventdb.TIME_INDEXES)


def test_no_build_on_a_full_disk_or_while_another_process_builds(tmp_path, monkeypatch):
    import fcntl
    path = tmp_path / 'e.sqlite'
    st = big_db(path, monkeypatch)
    with pytest.raises(OSError, match='disk free'):
        eventdb.build_indexes(path, min_free=1 << 80)
    with open(str(path) + '.index.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        assert eventdb.build_indexes(path) is None
    assert set(eventdb.missing_indexes(st._db)) == set(eventdb.TIME_INDEXES)
    assert eventdb.build_indexes(path)


def test_the_webhook_builds_once_and_tries_a_failed_build_again_later(monkeypatch):
    monkeypatch.setattr(webhook, '_index', {'done': False, 'next': 0.0})
    said, calls = [], []
    monkeypatch.setattr(webhook, 'log', lambda **kw: said.append(kw))
    answers = [sqlite3.OperationalError('interrupted'), None, [('ev_received', 0.5)]]

    def build():
        calls.append(1)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(eventdb, 'build_indexes', build)
    webhook.index_events(NOW)
    assert 'interrupted' in said[-1]['error']
    webhook.index_events(NOW + webhook.INDEX_RETRY - 1)   # too early
    assert len(calls) == 1
    later = NOW + webhook.INDEX_RETRY
    webhook.index_events(later)                           # another process builds: not done
    webhook.index_events(later)
    assert 'ev_received in 0.5 s' in said[-1]['decision']
    webhook.index_events(later + DAY)                     # done: not asked again
    assert len(calls) == 3


# ---- the kept touched map ---------------------------------------------------------------------

def body(repo, n, action='created'):
    return {'action': action, 'repository': {'full_name': repo}, 'issue': {'number': n, 'title': 't'},
            'sender': {'login': 'x'}}


def receive(st, d, repo, n, now, **kw):
    p = body(repo, n)
    return st.add_received(d, 'issue_comment', p, {}, json.dumps(p).encode(), True, decisions=['codex'], now=now, **kw)


def run(ie, db, now=NOW):
    out = io.StringIO()
    assert ie.run(['touched'], str(db), out=out, now=now) == 0
    got = json.loads(out.getvalue())
    assert got['ok']
    return got


def full(ie, st, now):
    """The map from every row of the DB, with no window read and no state."""
    return ie.touched_map([dict(r) for r in st.rows()], now - ie.DAYS * DAY)


def no_full_read(ie, monkeypatch):
    def fail(*a):
        raise AssertionError('read the whole window')
    monkeypatch.setattr(ie, 'read_window', fail)


def test_a_failure_in_a_later_run_brings_the_older_touch_back(ie, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    receive(st, 'a', SW, 5, NOW - 3000)
    receive(st, 'b', SW, 5, NOW - 60)
    receive(st, 'c', PL, 5, NOW - 50)                      # the same number in another repo
    assert run(ie, db)['touched'] == {f'{SW}#5': NOW - 60, f'{PL}#5': NOW - 50}
    no_full_read(ie, monkeypatch)
    st.add('handled', 'b', '', error='boom', now=NOW - 40)   # no repo and no number
    assert run(ie, db)['touched'] == {f'{SW}#5': NOW - 3000, f'{PL}#5': NOW - 50}


def test_a_redelivery_and_a_second_run_change_nothing(ie, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    receive(st, 'a', SW, 5, NOW - 3000)
    want = run(ie, db)['touched']
    no_full_read(ie, monkeypatch)
    assert receive(st, 'a', SW, 5, NOW - 10)[1] is True
    assert run(ie, db)['touched'] == want == run(ie, db)['touched']


def test_a_touch_leaves_the_window_with_no_new_row(ie, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='Done', pr=1, repo=SW, now=NOW - ie.DAYS * DAY + 60)
    st.add_event('board', 'move', action='Done', pr=2, repo=SW, now=NOW - 60)
    assert set(run(ie, db)['touched']) == {f'{SW}#1', f'{SW}#2'}
    no_full_read(ie, monkeypatch)
    assert set(run(ie, db, NOW + 120)['touched']) == {f'{SW}#2'}
    assert run(ie, db, NOW + 2 * ie.DAYS * DAY)['touched'] == {}
    st2 = sqlite3.connect(str(db) + ie.STATE_SUFFIX)
    assert st2.execute('SELECT count(*) FROM touch').fetchone()[0] == 0   # the state does not grow


def test_a_delivery_received_before_the_window_is_no_touch(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    edge = NOW - ie.DAYS * DAY
    receive(st, 'a', SW, 5, edge - 10)
    st.add('handled', 'a', 'issue_comment', body(SW, 5), now=edge + 10)
    assert run(ie, db)['touched'] == {}


@pytest.mark.parametrize('seed', range(8))
def test_the_kept_map_is_the_full_map_after_any_rows(ie, tmp_path, monkeypatch, seed):
    """Split deliveries, redeliveries, failures, skips, moves by hand and time that passes. Each
    run opens the state file again, as after a restart."""
    rnd, db = random.Random(seed), tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='Done', pr=1, repo=SW, now=NOW)
    now, sent = NOW, []
    run(ie, db, now)
    real, reads = ie.read_window, []
    monkeypatch.setattr(ie, 'read_window', lambda *a: reads.append(1) or real(*a))
    for i in range(150):
        now += rnd.choice([1, 60, 3600, DAY])
        for _ in range(rnd.randrange(4)):
            repo, n, d = rnd.choice([SW, PL]), rnd.randrange(1, 5), f'd{len(sent)}'
            old = rnd.choice(sent[-6:]) if sent else (d, repo, n)
            what = rnd.randrange(7)
            if what <= 1:
                receive(st, d, repo, n, now)
                sent.append((d, repo, n))
            elif what == 2:
                receive(st, *old, now)
            elif what == 3:
                st.add('handled', old[0], 'issue_comment', body(*old[1:]), decisions=['codex'], now=now)
            elif what == 4:
                st.add('handled', old[0], '', error='boom', now=now)
            elif what == 5:
                st.add_event('board', 'move', action='Ready', pr=n, repo=repo, now=now,
                             error=rnd.choice([None, 'gh failed']))
            else:
                p = {'action': 'edited', 'changes': {'field_value': {'field_name': 'Status'}},
                     'projects_v2_item': {'node_id': f'PVTI_{n}'}}
                st.add_received(d, 'projects_v2_item', p, {}, json.dumps(p).encode(), True, decisions=['skip'], now=now)
                sent.append((d, repo, n))
        assert run(ie, db, now)['touched'] == full(ie, st, now), i
    assert reads == []   # every run was incremental


@pytest.mark.parametrize('how', ['garbage', 'other code', 'clock back', 'other db', 'bad meta'])
def test_a_state_that_does_not_fit_is_built_again(ie, tmp_path, monkeypatch, how):
    db = tmp_path / 'e.sqlite'
    state = Path(str(db) + ie.STATE_SUFFIX)
    st = eventdb.EventStore(db)
    receive(st, 'a', SW, 5, NOW - 3000)
    st.add_event('board', 'move', action='Done', pr=6, repo=SW, now=NOW - ie.DAYS * DAY - 2 * DAY)
    run(ie, db)
    now = NOW
    if how == 'garbage':
        state.write_bytes(b'not a database' * 100)
    elif how == 'other code':
        monkeypatch.setattr(ie, 'code_id', lambda: 'new')
        c = sqlite3.connect(state)
        c.execute('DROP TABLE touch')
        c.execute('CREATE TABLE touch(old TEXT)')
        c.commit()
    elif how == 'clock back':
        now = NOW - 3 * DAY
    elif how == 'other db':
        db.unlink()
        for x in ('-wal', '-shm'):
            Path(str(db) + x).unlink(missing_ok=True)
        st = eventdb.EventStore(db)
        for i in range(4):
            st.add_event('board', 'move', action='Done', pr=9, repo=PL, now=NOW - 500 + i)
    elif how == 'bad meta':
        c = sqlite3.connect(state)
        c.execute("UPDATE meta SET v = '[]'")
        c.commit()
    assert run(ie, db, now)['touched'] == full(ie, st, now) != {}
    no_full_read(ie, monkeypatch)
    got = run(ie, db, now)   # the state is good again
    assert got['touched'] == full(ie, st, now) and 'note' not in got


def test_a_locked_state_gives_the_full_map_and_keeps_the_state(ie, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    receive(st, 'a', SW, 5, NOW - 3000)
    run(ie, db)
    monkeypatch.setattr(ie, 'STATE_WAIT', 0)
    c = sqlite3.connect(str(db) + ie.STATE_SUFFIX, isolation_level=None)
    c.execute('BEGIN IMMEDIATE')
    receive(st, 'b', SW, 5, NOW - 10)
    got = run(ie, db)
    assert got['touched'] == {f'{SW}#5': NOW - 10} and 'locked' in got['note']
    c.execute('ROLLBACK')
    no_full_read(ie, monkeypatch)
    assert run(ie, db)['touched'] == {f'{SW}#5': NOW - 10}


def test_a_run_that_fails_before_its_commit_leaves_the_old_state(ie, tmp_path, monkeypatch):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    receive(st, 'a', SW, 5, NOW - 3000)
    run(ie, db)
    receive(st, 'b', SW, 5, NOW - 10)
    with monkeypatch.context() as m:
        def fail(rows):
            raise sqlite3.OperationalError('disk full')
        m.setattr(ie, 'touch_list', fail)
        with pytest.raises(sqlite3.OperationalError):
            ie.update_touched(st._db, str(db) + ie.STATE_SUFFIX, NOW)
    no_full_read(ie, monkeypatch)
    assert run(ie, db)['touched'] == {f'{SW}#5': NOW - 10}   # row b was not lost


def test_runs_at_the_same_time_give_the_same_map(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    for i in range(200):
        receive(st, f'd{i}', SW, i % 7 + 1, NOW - 1000 + i)
    got = []
    ts = [threading.Thread(target=lambda k=k: got.append(run(ie, db, NOW + k / 10))) for k in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(got) == 6 and all(g['touched'] == full(ie, st, NOW) and 'note' not in g for g in got)
