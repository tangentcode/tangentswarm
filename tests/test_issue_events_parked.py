"""web/server/issue_events.py (tangentswarm #718): a parked worker is a stop of the timeline, a
column move to In Progress or Active starts no worker, and a park row with no PR (written before
#718) goes to the ref of its worker window. No network: a scratch events DB."""
import io
import json
from pathlib import Path

import pytest

from tangentswarm import board, eventdb

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
SW = 'tangentcode/tangentswarm'
PL = 'tangentcode/platform'
NOW = 1_800_000_000.0
CODES = {PL: 'mn', SW: 'tsw'}


@pytest.fixture
def ie(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    monkeypatch.setattr(board, 'window_code', lambda repo: CODES.get(repo))
    import issue_events
    return issue_events


def history_of(ie, db, refs):
    out = io.StringIO()
    assert ie.run(['history', *refs], str(db), out=out, now=NOW) == 0
    return json.loads(out.getvalue())['events']


def touched(ie, db):
    out = io.StringIO()
    assert ie.run(['touched'], str(db), out=out, now=NOW) == 0
    return json.loads(out.getvalue())['touched']


@pytest.mark.parametrize('source,event,action,want', [
    ('parking', 'park', None, 'stop'),
    ('slots', 'park', None, 'stop'),
    ('parking', 'resume', None, 'dev'),
    ('board', 'move', 'Active', 'dev?'),         # an issue column: no worker starts
    ('board', 'move', 'In Progress', 'dev?'),
    ('parking', 'park-failed', None, ''),         # not parked: no stop
])
def test_the_phase_signal_of_a_park_a_resume_and_an_active_move(ie, tmp_path, source, event, action, want):
    db = tmp_path / 'e.sqlite'
    eventdb.EventStore(db).add_event(source, event, action=action, pr=1, repo=PL, now=NOW - 60)
    hist = history_of(ie, db, [f'{PL}#1'])
    assert [e['phase'] for e in hist] == [want]


def test_a_park_with_an_error_is_no_stop(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    eventdb.EventStore(db).add_event('parking', 'park', pr=1, repo=PL, error='boom', now=NOW - 60)
    assert [e['phase'] for e in history_of(ie, db, [f'{PL}#1'])] == ['']


def test_a_park_is_no_touch_of_the_stopwatch(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='In Progress', pr=1, repo=PL, now=NOW - 900)
    st.add_event('parking', 'park', pr=1, repo=PL, actor='mn-1-x', now=NOW - 60)
    st.add_event('slots', 'park', pr=1, repo=PL, now=NOW - 30)
    assert touched(ie, db) == {f'{PL}#1': NOW - 900}
    assert [(e['touch'], e['phase']) for e in history_of(ie, db, [f'{PL}#1'])] == [(True, 'dev?'), (False, 'stop'), (False, 'stop')]


def test_an_old_park_row_with_no_pr_goes_to_the_ref_of_its_window(ie, tmp_path):
    """Class 3 (legacy rows): the park rows before #718 name only the window."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('board', 'move', action='In Progress', pr=1144, repo=PL, now=NOW - 900)
    st.add_event('parking', 'park', actor='mn-1144-drawing-freehand-pen-strokes',
                 notes=['session s; screen x; idle 10s at its prompt (fast pass)'], now=NOW - 600)
    st.add_event('parking', 'resume', repo=PL, actor='mn-1144-drawing-freehand-pen-strokes', notes=['session s'], now=NOW - 300)
    hist = history_of(ie, db, [f'{PL}#1144'])
    assert [(e['ref'], e['phase'], e['touch']) for e in hist] == [
        (f'{PL}#1144', 'dev?', True), (f'{PL}#1144', 'stop', False), (f'{PL}#1144', 'dev', False)]
    assert touched(ie, db) == {f'{PL}#1144': NOW - 900}


def test_an_old_park_row_never_goes_to_the_wrong_repo(ie, tmp_path):
    """Class 4: the same number in two repos; a row whose repo is another repo; another number;
    a window whose code ends like a number."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('parking', 'park', actor='mn-7-feat', now=NOW - 600)
    st.add_event('parking', 'park', actor='tsw-7-feat', now=NOW - 500)
    st.add_event('parking', 'park', repo=SW, actor='mn-7-feat', now=NOW - 400)      # the repo says otherwise
    st.add_event('parking', 'park', actor='mn-77-feat', now=NOW - 300)
    st.add_event('parking', 'park', actor='mn-feat-7-x', now=NOW - 200)
    pl = history_of(ie, db, [f'{PL}#7'])
    assert [(e['ref'], e['t']) for e in pl] == [(f'{PL}#7', NOW - 600)]
    sw = history_of(ie, db, [f'{SW}#7'])
    assert [(e['ref'], e['t']) for e in sw] == [(f'{SW}#7', NOW - 500)]
    both = history_of(ie, db, [f'{PL}#7', f'{SW}#7', f'{PL}#77'])
    assert [(e['ref'], e['t']) for e in both] == [(f'{PL}#7', NOW - 600), (f'{SW}#7', NOW - 500), (f'{PL}#77', NOW - 300)]


def test_an_old_park_row_of_a_repo_on_no_board_or_before_the_window_goes_nowhere(ie, tmp_path):
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('parking', 'park', actor='zz-5-feat', now=NOW - 60)
    st.add_event('parking', 'park', actor='mn-5-feat', now=NOW - ie.DAYS * 86400 - 60)
    assert history_of(ie, db, ['other/repo#5']) == []
    assert history_of(ie, db, [f'{PL}#5']) == []


def test_a_new_park_row_with_its_pr_is_read_once(ie, tmp_path):
    """Class 5 (duplicates): a row with a PR is read by number, never again by its window."""
    db = tmp_path / 'e.sqlite'
    eventdb.EventStore(db).add_event('parking', 'park', pr=9, repo=PL, actor='mn-9-feat', now=NOW - 60)
    assert len(history_of(ie, db, [f'{PL}#9'])) == 1


def test_the_window_codes_are_read_from_the_board_config(ie, tmp_path, monkeypatch):
    monkeypatch.setattr(board, 'window_code', lambda repo: 'other' if repo == PL else None)
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('parking', 'park', actor='mn-3-feat', now=NOW - 60)
    st.add_event('parking', 'park', actor='other-3-feat', now=NOW - 30)
    assert [e['t'] for e in history_of(ie, db, [f'{PL}#3'])] == [NOW - 30]


def test_platform_1144_parked_overnight_shows_its_signals_in_order(ie, tmp_path):
    """The case of the issue: a stop, a park, a held resume, then a move to Active and the
    colsweep move Active -> In Progress. The page (hist-timeline.test.mts) keeps it Waiting."""
    db = tmp_path / 'e.sqlite'
    st = eventdb.EventStore(db)
    st.add_event('launcher', 'worker-start', action='claude', pr=1144, repo=PL, now=NOW - 9000)
    st.add_event('stop-hook', 'stop', pr=1144, notes=['the worker is parked'], now=NOW - 8000)
    st.add_event('parking', 'park', actor='mn-1144-drawing-freehand-pen-strokes', now=NOW - 7990)
    st.add_event('slots', 'resume', action='held', pr=1144, now=NOW - 5000)
    st.add_event('board', 'move', action='Active', pr=1144, repo=PL, now=NOW - 4990)
    st.add_event('watch', 'colsweep', action='colsweep', pr=1144, repo=PL, now=NOW - 3700)
    st.add_event('board', 'move', action='In Progress', pr=1144, repo=PL, now=NOW - 3700)
    hist = history_of(ie, db, [f'{PL}#1144'])
    assert [e['phase'] for e in hist] == ['dev', 'stop', 'stop', 'held', 'dev?', '', 'dev?']
