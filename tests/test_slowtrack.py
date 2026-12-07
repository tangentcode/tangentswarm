"""Slow-track tickets wait in reserve (tangentswarm #218, Michal 2026-12-05 3:44-3:45 PM ET)."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tangentswarm import board, flow, slots, slowtrack
from tangentswarm import labels as L
from tangentswarm import p6merge as M

ET = ZoneInfo('America/New_York')
RESET = 'Fri 23:00 America/New_York'


def et(*a):
    return datetime(*a, tzinfo=ET).timestamp()


# -- the label -------------------------------------------------------------------

def test_the_label_is_slow_track_in_any_spelling():
    assert slowtrack.is_slow_track(['slow-track'])
    assert slowtrack.is_slow_track(['bug', 'Slow Track'])
    assert slowtrack.is_slow_track(['slow_track', 'slowtrack'])
    assert not slowtrack.is_slow_track(['fast-track', 'slow', 'slow-track-ish'])
    assert not slowtrack.is_slow_track(None)


# -- the window: the last day before the token reset --------------------------------

def test_the_window_is_thursday_23_00_to_friday_23_00_et():
    """The Grok plan resets Friday 23:00 ET (the next one is Dec 11)."""
    assert slowtrack.next_reset(et(2026, 12, 6, 12, 0), RESET) == datetime(2026, 12, 11, 23, 0, tzinfo=ET)
    on = lambda *t: slowtrack.in_window(et(*t), RESET, 24)
    assert not on(2026, 12, 6, 12, 0)             # Sunday
    assert not on(2026, 12, 10, 22, 59)           # Thursday, one minute early
    assert on(2026, 12, 10, 23, 0)                # Thursday 23:00: the window opens
    assert on(2026, 12, 11, 12, 0)
    assert on(2026, 12, 11, 22, 59)
    assert not on(2026, 12, 11, 23, 0)            # the reset: the next window is a week away
    assert slowtrack.next_reset(et(2026, 12, 11, 23, 0), RESET) == datetime(2026, 12, 18, 23, 0, tzinfo=ET)


def test_the_window_counts_real_hours_across_a_clock_change():
    """DST ends Sun 2026-11-01: Sat 13:00 EDT to Sun 12:00 EST is 24 real hours."""
    reset = 'Sun 12:00 America/New_York'
    now = et(2026, 10, 31, 13, 0)
    assert slowtrack.next_reset(now, reset).timestamp() - now == 24 * 3600
    assert slowtrack.in_window(now, reset, 24)
    assert not slowtrack.in_window(now - 60, reset, 24)


def test_the_reset_is_one_config_value(monkeypatch):
    from tangentswarm import config
    vals = {('slow_track', 'reset'): 'Mon 09:30 UTC', ('slow_track', 'window_hours'): 6}
    monkeypatch.setattr(config, 'get', lambda *k, default=None: vals.get(k, default))
    mon = datetime(2026, 12, 7, 9, 30, tzinfo=ZoneInfo('UTC')).timestamp()
    assert slowtrack.status(mon - 6 * 3600)[0]
    assert not slowtrack.status(mon - 6 * 3600 - 1)[0]
    assert slowtrack.settings() == ('Mon 09:30 UTC', 6.0)


def test_the_example_config_has_the_grok_reset():
    assert slowtrack.settings() == (RESET, 24.0)


@pytest.mark.parametrize('bad', ['', 'Fri', 'Fri 25:00 UTC', 'Xyz 10:00 UTC', 'Fri 10:00 Not/AZone'])
def test_a_bad_reset_keeps_slow_track_in_reserve(bad, monkeypatch):
    from tangentswarm import config
    monkeypatch.setattr(config, 'get', lambda *k, default=None: bad if k == ('slow_track', 'reset') else default)
    with pytest.raises(Exception):
        slowtrack.status(et(2026, 12, 11, 12, 0))
    assert slowtrack.enabled(et(2026, 12, 11, 12, 0)) is False


# -- the manual override ----------------------------------------------------------

def test_the_override_turns_pickup_on_or_off_at_any_time(tmp_path):
    p = tmp_path / 'st.json'
    sunday, friday = et(2026, 12, 6, 12, 0), et(2026, 12, 11, 12, 0)
    assert slowtrack.status(sunday, p)[0] is False and slowtrack.status(friday, p)[0] is True
    slowtrack.set_mode('on', p)                    # "burn them"
    assert slowtrack.status(sunday, p) == (True, 'manual override: on')
    slowtrack.set_mode('off', p)
    assert slowtrack.status(friday, p) == (False, 'manual override: off')
    slowtrack.set_mode('auto', p)
    assert slowtrack.status(sunday, p)[0] is False and slowtrack.status(friday, p)[0] is True
    with pytest.raises(ValueError):
        slowtrack.set_mode('burn', p)
    p.write_text('not json')
    assert slowtrack.load(p) == {'mode': 'auto'}


def test_the_cli_sets_and_shows_the_override(capsys):
    assert slowtrack.main(['on']) == 0
    assert capsys.readouterr().out == 'slow-track pickup: on (manual override: on)\n'
    assert slowtrack.load()['mode'] == 'on'
    assert slowtrack.main(['auto']) == 0
    assert 'slow-track pickup: ' in capsys.readouterr().out and slowtrack.load()['mode'] == 'auto'


# -- the pickers -------------------------------------------------------------------

def test_order_skips_slow_track_when_off_and_puts_it_last_when_on():
    issues = [dict(number=5, labels=['slow-track']), dict(number=9), dict(number=7, labels=['fast-track']),
              dict(number=3, labels=['slow-track', 'fast-track']), dict(number=8)]
    key = lambda i: board.pick_key(i, None)
    assert [i['number'] for i in slowtrack.order(issues, key, False)] == [7, 8, 9]
    assert [i['number'] for i in slowtrack.order(issues, key, True)] == [7, 8, 9, 3, 5]


def test_order_reads_the_switch_when_not_given(tmp_path, monkeypatch):
    issues = [dict(number=1, labels=['slow-track']), dict(number=2)]
    monkeypatch.setattr(slowtrack, 'enabled', lambda: False)
    assert [i['number'] for i in slowtrack.order(issues, lambda i: i['number'])] == [2]
    monkeypatch.setattr(slowtrack, 'enabled', lambda: True)
    assert [i['number'] for i in slowtrack.order(issues, lambda i: i['number'])] == [2, 1]


def test_the_platform_picker_keeps_slow_track_in_reserve():
    from test_slots import issue_nodes
    snap = {'issues': issue_nodes([
        (401, board.BACKLOG, {'labels': ['slow-track']}),
        (402, board.BACKLOG, {'labels': ['slow-track'], 'milestone': 'ptw 15', 'due': '2026-11-20T00:00:00Z'}),
        (410, board.BACKLOG), (420, board.BACKLOG, {'milestone': 'MVP', 'due': '2026-12-15T00:00:00Z'})]),
        'prs': []}
    assert [i['number'] for i in slots.backlog_issues(snap, prs={}, now=0, slow=False)] == [420, 410]
    assert [i['number'] for i in slots.backlog_issues(snap, prs={}, now=0, slow=True)] == [420, 410, 402, 401]


def test_the_project_6_picker_keeps_slow_track_in_reserve():
    from test_p6merge import B6, METH, TS, item
    nodes = [item(30, board.BACKLOG, labels=['slow-track']), item(40, board.BACKLOG),
             item(12, board.BACKLOG, repo=METH, labels=['Slow-Track'], due='2026-12-01T00:00:00Z'),
             item(50, board.BACKLOG, repo=METH)]

    def gql(q, **v):
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {
            'hasNextPage': False, 'endCursor': None}}}}}
    assert [(i['repo'], i['number']) for i in M.backlog_issues(gql, B6, slow=False)] == [(TS, 40), (METH, 50)]
    assert [(i['repo'], i['number']) for i in M.backlog_issues(gql, B6, slow=True)] == \
        [(TS, 40), (METH, 50), (METH, 12), (TS, 30)]


# -- work in flight is not stalled ---------------------------------------------------

def test_a_slow_track_pr_in_flight_keeps_its_place():
    """The label only affects new work: the PR pick order (board.pick_key) ignores it."""
    slow = dict(number=12, labels=['slow-track'], closes=[{'number': 5, 'labels': ['slow-track']}])
    other = dict(number=20)
    assert board.pick_key(slow) == board.pick_key(dict(number=12))
    assert [p['number'] for p in flow.ready_order([other, slow], None, None)] == [12, 20]


def test_the_label_is_copied_from_the_issue_to_its_pr():
    """Like fast-track: every human label on the closed issue goes to the PR (labels.py)."""
    human = {'__typename': 'User', 'login': 'tangentstorm'}
    issue = {'number': 5, 'labels': {'nodes': [{'name': 'slow-track'}]}, 'milestone': None,
             'timelineItems': {'nodes': [{'label': {'name': 'slow-track'}, 'actor': human}]}}
    pr = {'number': 12, 'state': 'OPEN', 'labels': {'nodes': []}, 'milestone': None,
          'closingIssuesReferences': {'nodes': [issue]}}
    assert L.plan(pr)[0] == ['slow-track']
