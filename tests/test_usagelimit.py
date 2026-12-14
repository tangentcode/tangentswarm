"""Claude's usage-limit screen is a wait, not a menu (tangentswarm #611, methodology #387 to #393)."""
import datetime as dt

import pytest

from tangentswarm import board, panewatch as PW, tick, tmux_status, usagelimit as UL

from test_panewatch import BAR, MENU, Rig, screen

# The bottom of the screen of each worker in methodology #387 to #393 (tangentswarm #611)
LIMIT = '\n'.join(['● Running the test suite now.', '',
                   'Usage limit reached - set to continue automatically at 6pm', BAR, '❯ ', BAR,
                   'Continuing automatically at 6pm - esc to cancel - /usage-credits to continue now']) + '\n'
NO_TIME = screen(['● Running the test suite now.', "  ⎿  You've hit your session limit"])
T0 = dt.datetime(2026, 12, 14, 11, 14).timestamp()  # the first incident, local time
SIX = dt.datetime(2026, 12, 14, 18, 0).timestamp()
AR = dict(number=7, col=board.AUTO_REVIEW, draft=False, head='h' * 40)


def test_the_screen_matched_the_menu_pattern_but_is_classed_limit_everywhere():
    assert tick.MENU_RE.search(LIMIT)  # the bug: its "esc to cancel" footer
    assert tick.classify_screen(LIMIT, True) == 'limit'
    assert PW.classify(LIMIT, True, True, 60, frozen_s=600) == 'limit'
    assert tmux_status.classify('claude', LIMIT) == 'limit'


def test_a_real_numbered_menu_is_still_a_menu():
    assert tick.classify_screen(MENU, True) == 'menu'
    assert PW.classify(MENU, True, True, 60, frozen_s=600) == 'menu'
    assert UL.on_screen(MENU) is None


def test_a_busy_claude_stays_working():
    busy = LIMIT.replace('esc to cancel', 'esc to interrupt')
    assert tick.classify_screen(busy, True) == 'working'
    assert PW.classify(busy, True, True, 60, frozen_s=600) == 'working'


@pytest.mark.parametrize('text', [
    '● I fixed the "Usage limit reached" screen in tick.py.',  # prose about it, not the screen
    "● The worker said: you've hit your limit, so I stopped.",
])
def test_the_words_inside_a_message_are_not_the_screen(text):
    assert UL.on_screen(screen([text])) is None


def test_the_words_high_up_in_the_transcript_are_not_the_screen():
    old = screen(['Usage limit reached - set to continue automatically at 6pm'] + [f'● line {i}' for i in range(UL.DEPTH)])
    assert UL.on_screen(old) is None
    assert tick.classify_screen(old, True) != 'limit'


# Codex on PR #614: a limit line followed by newer content is old transcript text, not the
# live screen. Neighbors: a newer message, a permission menu, typed input under a newer
# message, an echoed user prompt, an "Enter to confirm" menu, and the limit line as tool output.
OLD = 'Usage limit reached - set to continue automatically at 6pm'
STALE_CASES = [
    (screen([OLD, '● Done: pushed abc1234.']), True, 'idle', 'idle'),
    (screen(['● Bash(cat log)', '  ⎿  ' + OLD, 'Do you want to proceed?', '❯ 1. Yes', '  2. No']), True,
     'menu', 'menu'),
    (screen([OLD, '● Done.'], typed='relay text'), False, 'input', 'input'),
    (screen([OLD, '> go on with the tests', '● Done: pushed abc1234.']), True, 'idle', 'idle'),
    (screen([OLD, 'Select a model', '1. Opus', 'Enter to confirm']), True, 'menu', 'menu'),
]


@pytest.mark.parametrize('scr,blank,tick_cls,pw_cls', STALE_CASES)
def test_a_limit_line_with_newer_content_after_it_is_not_the_live_screen(scr, blank, tick_cls, pw_cls):
    assert UL.on_screen(scr) is None
    assert tick.classify_screen(scr, blank) == tick_cls
    assert PW.classify(scr, blank, True, 60, frozen_s=600) == pw_cls
    assert tmux_status.classify('claude', scr) != 'limit'


def test_the_live_screen_with_a_limit_line_as_tool_output_is_still_a_limit():
    live = screen(['● Bash(npm test)', '  ⎿  ' + OLD])
    assert UL.on_screen(live) and tick.classify_screen(live, True) == 'limit'


def test_a_finished_worker_after_an_old_limit_line_gets_its_normal_action(worker):
    r = Rig(worker, (STALE_CASES[0][0], True), pr=AR)
    r.run(T0)
    out = r.run(T0 + 60)
    assert r.told == [('%1', '/exit')] and 'the window stays' in out[0]


def test_a_menu_after_an_old_limit_line_is_diagnosed_at_once(worker):
    r = Rig(worker, (STALE_CASES[1][0], True), pr=AR)
    r.run(T0)
    r.run(T0 + 60)
    assert len(r.wakes) == 1 and r.incidents[0][1] == 'menu in mn-7-feat'


@pytest.mark.parametrize('line,reset', [
    ('Usage limit reached - set to continue automatically at 6pm', '6pm'),
    ('Claude usage limit reached. Your limit will reset at 6:30pm (America/New_York).', '6:30pm (America/New_York)'),
    ("You've hit your session limit · resets 3am", '3am'),
    ("You've hit your weekly limit · resets Dec 18, 9am", 'Dec 18, 9am'),
    ('5-hour limit reached ∙ resets 11pm', '11pm'),
    ("  ⎿  You've hit your session limit", ''),
])
def test_on_screen_reads_the_reset_time(line, reset):
    got = UL.on_screen(screen(['● x', line]))
    assert got and got['reset'] == reset


def ts(*a, tz=None):
    return dt.datetime(*a, tzinfo=tz).timestamp()


def test_reset_at_is_the_occurrence_nearest_the_screen():
    six = UL.on_screen(LIMIT)
    assert UL.reset_at(six, T0) == SIX  # 11:14 AM: today at 6pm
    assert UL.reset_at(six, ts(2026, 12, 14, 19, 30)) == SIX  # a restarted watcher: the reset is past
    four = UL.on_screen(screen(['● x', "You've hit your session limit · resets 4am"]))
    assert UL.reset_at(four, ts(2026, 12, 14, 23, 0)) == ts(2026, 12, 15, 4, 0)  # past midnight
    assert UL.reset_at(UL.on_screen(NO_TIME), T0) is None


def test_reset_at_reads_the_zone_and_the_date():
    from zoneinfo import ZoneInfo
    ny = ZoneInfo('America/New_York')
    u = UL.on_screen(screen(['● x', 'Claude usage limit reached. Your limit will reset at 6pm (America/New_York).']))
    assert UL.reset_at(u, ts(2026, 12, 14, 11, 0, tz=ny)) == ts(2026, 12, 14, 18, 0, tz=ny)
    w = UL.on_screen(screen(['● x', "You've hit your weekly limit · resets Jan 2, 9am"]))
    assert UL.reset_at(w, ts(2026, 12, 30, 12, 0)) == ts(2027, 1, 2, 9, 0)  # the next year


def test_the_status_row_shows_the_wait_and_the_reset_time():
    assert tmux_status.last_activity(LIMIT, 'limit') == 'waits for its usage limit to reset (6pm)'
    assert 'limit' in tmux_status.CLAUDE_CLASSES and 'limit' in tmux_status.CLASSES


# -- the pane watcher ------------------------------------------------------------------

def test_decide_never_sends_keys_for_the_limit_class(worker):
    p = dict(id='%1', window='mn-7-feat', cls='limit', wt=worker, screen=LIMIT, path=worker['top'])
    for pr in (AR, dict(AR, col=board.IN_PROGRESS), dict(AR, col=board.NEEDS_INPUT), None):
        assert PW.decide(p, pr) == [('limit', '')]
    assert PW.decide(dict(p, wt=dict(worker, dirty=True)), AR) == [('limit', '')]  # no nudge


def test_no_incident_and_no_keys_before_the_reset(worker, monkeypatch):
    monkeypatch.setattr(PW, 'LIMIT_GRACE', 600)
    r = Rig(worker, (LIMIT, True), pr=AR)
    r.run(T0)
    for now in (T0 + 60, T0 + 3600, SIX - 60, SIX + PW.LIMIT_GRACE - 1):
        assert r.run(now) == []
    assert r.wakes == [] and r.incidents == [] and r.told == [] and r.calls == []
    row = PW.read_report()['panes']['%1']
    assert row['cls'] == 'limit' and row['note'] == 'waits for its usage limit to reset (6pm)'
    assert row['limit_reset_at'] == SIX


def test_a_screen_still_there_after_the_reset_is_one_incident(worker, monkeypatch):
    monkeypatch.setattr(PW, 'LIMIT_GRACE', 600)
    r = Rig(worker, (LIMIT, True), pr=AR)
    r.run(T0)
    r.run(T0 + 60)
    out = r.run(SIX + PW.LIMIT_GRACE)
    assert len(r.wakes) == 1 and 'after its reset (6pm)' in r.wakes[0][0]
    assert 'Usage limit reached' in r.wakes[0][1]['capture'] and out
    r.run(SIX + PW.LIMIT_GRACE + 60)  # the same screen on the next passes: no second incident
    r.run(SIX + PW.LIMIT_GRACE + 120)
    assert len(r.wakes) == 1 and len(r.incidents) == 1
    assert r.incidents[0][1] == 'limit in mn-7-feat' and r.told == [] and r.calls == []


def test_a_worker_that_went_on_since_the_capture_files_nothing(worker, monkeypatch):
    """Class 1: the screen is read again right before the incident; Claude may have continued."""
    monkeypatch.setattr(PW, 'LIMIT_GRACE', 600)
    r = Rig(worker, (LIMIT, True), pr=AR)
    r.run(T0)
    r.run(T0 + 60)
    caps = [(LIMIT, True), (screen(['● Continuing.'], busy=True), True)]
    r.w.cap = lambda pid: caps.pop(0) if caps else (LIMIT, True)
    assert r.run(SIX + PW.LIMIT_GRACE) == []
    assert r.wakes == [] and r.incidents == []


def test_a_screen_with_no_reset_time_waits_limit_wait(worker, monkeypatch):
    monkeypatch.setattr(PW, 'LIMIT_GRACE', 300)
    monkeypatch.setattr(PW, 'LIMIT_WAIT', 7200)
    r = Rig(worker, (NO_TIME, True), pr=AR)
    r.run(T0)
    assert PW.read_report()['panes']['%1']['cls'] == 'new'
    r.run(T0 + 60)
    r.run(T0 + PW.LIMIT_WAIT + PW.LIMIT_GRACE - 1)
    assert r.wakes == [] and 'no reset time on the screen' in PW.read_report()['panes']['%1']['note']
    r.run(T0 + PW.LIMIT_WAIT + PW.LIMIT_GRACE)
    assert len(r.wakes) == 1 and len(r.incidents) == 1


def test_a_dry_run_says_nothing_before_the_reset_and_files_nothing_after(worker, monkeypatch):
    monkeypatch.setattr(PW, 'LIMIT_GRACE', 600)
    r = Rig(worker, (LIMIT, True), pr=AR)
    r.w.dry = True
    r.run(T0)
    assert r.run(T0 + 60) == []
    out = r.run(SIX + PW.LIMIT_GRACE)
    assert out and out[0].startswith('would diagnose #7') and r.wakes == [] and r.incidents == []
    assert not r.st.done('watch-diagnose:limit:%1:' + PW.screen_hash(LIMIT))


def test_a_failed_wake_records_no_incident_and_is_tried_again(worker, monkeypatch):
    """Class 3: the stall is marked done only after the wake and the finding went through."""
    monkeypatch.setattr(PW, 'LIMIT_GRACE', 600)
    r = Rig(worker, (LIMIT, True), pr=AR)
    r.run(T0)
    good = r.w.wake

    def boom(*a, **k):
        raise RuntimeError('no wake')
    r.w.wake = boom
    out = r.run(SIX + PW.LIMIT_GRACE)
    assert any('failed' in line for line in out) and r.incidents == []
    r.w.wake = good
    r.run(SIX + PW.LIMIT_GRACE + 60)
    assert len(r.wakes) == 1 and len(r.incidents) == 1


@pytest.fixture
def worker(tmp_path, monkeypatch):
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    top = str(tmp_path / 'platform.feat')
    return dict(top=top, branch='feat', head='h' * 40, dirty=False, ahead=0, scaffold=False)
