"""tangentswarm #551: after a GitHub rate limit with a reset time, every swarm process stops its
GraphQL calls until the reset, with one log line. Nothing is tried again every 15 s.

  - gqlmeter.call starts the pause (ghpause.note) and makes no call during it (ghpause.check);
  - the pause is on disk, under a lock, keyed by the identity that GitHub names;
  - the loops of swarm-promoted that read GitHub, and the watchdog pass, do not run during it;
  - Promoter.limit_work ends it when GitHub shows points again.

STATE_MATRIX (rule #243). The changed board-flow code (Promoter.each_second, Promoter.gh_paused,
Promoter.limit_work, watchdog.watch_pass) reads no column, no label, no Project number and no
feature flag: it reads only the pause file and the clock. So the column cells (empty, partly
full, full), the head of Ready (unlabeled, human-review), Project 4 and Project 6, and the flags
on and off all take the same path. The axes that the change can reach:
  - the pause: none, on, ended by the clock, ended by clear();
  - the loop: each GitHub loop of each_second, each other loop, the watchdog pass;
  - the quota read of limit_work: points, no points, not readable; the pause older or newer
    than the read.
No knob is assumed: SLACK and MAX are read from ghpause, SECONDARY_WAIT from gqlmeter.
"""
import json
import subprocess
import threading
import time

import pytest

from tangentswarm import ghpause as GP
from tangentswarm import gqlmeter as M
from tangentswarm import limitq, promoted as P, watchdog as WD

import test_refill

INST = 'gh: API rate limit already exceeded for installation ID 170076168.'
USER = 'GraphQL: API rate limit already exceeded for user ID 170076168'
T0 = 2_000_000_000.0
AHEAD = min(2400, GP.MAX // 2)  # 40 min, as on 2026-12-13, or less when the cap knob is small
RESET = T0 + AHEAD


@pytest.fixture
def clock(monkeypatch):
    """A clock that the test moves: ghpause, gqlmeter and promoted read it."""
    t = [T0]
    monkeypatch.setattr(time, 'time', lambda: t[0])
    return t


@pytest.fixture(autouse=True)
def fresh_tally(monkeypatch):
    monkeypatch.setattr(M, 'TALLY', {'calls': 0, 'points': 0, 'remaining': None, 'reset': None, 'by': {}})


def gh(calls, err=INST):
    """hr-gate's sh: a GraphQL call that fails with err, or gives data when err is None."""
    def sh(*args, check=True):
        calls.append(args)
        if err is None:
            return subprocess.CompletedProcess(args, 0, json.dumps({'data': {'x': 1}}), '')
        return subprocess.CompletedProcess(args, 1, '', err)
    return sh


# -- gqlmeter.call: the pause starts on the error and stops the next calls ------------------------

def test_a_rate_limit_with_a_reset_time_pauses_every_later_call_until_the_reset(clock, monkeypatch, capsys):
    monkeypatch.setattr(M, 'reset_time', lambda: RESET)
    calls = []
    with pytest.raises(M.RateLimited) as e:
        M.call(gh(calls), 'query{x}', {})
    assert e.value.reset == RESET and not isinstance(e.value, GP.Paused) and len(calls) == 1
    for dt in (1, 15, 30, AHEAD - 1, AHEAD + GP.SLACK - 1):  # the 15 s retries of 2026-12-13
        clock[0] = T0 + dt
        with pytest.raises(GP.Paused) as e:
            M.call(gh(calls, err=None), 'query{x}', {})
        assert e.value.reset == RESET + GP.SLACK and M.limited(e.value) and M.is_rate_limit(str(e.value))
    assert len(calls) == 1  # no call went to GitHub during the pause
    err = capsys.readouterr().err
    assert err.count('no GraphQL call until') == 1 and 'installation ID 170076168' in err  # ONE line
    clock[0] = RESET + GP.SLACK
    assert M.call(gh(calls, err=None), 'query{x}', {}) == {'x': 1} and len(calls) == 2


NO_PAUSE = [
    ('no reset time is known', lambda: None),
    ('the reset time is in the past', lambda: T0 - 1),
    ('the reset time is now', lambda: T0),
]


@pytest.mark.parametrize('name,reset', NO_PAUSE, ids=[r[0] for r in NO_PAUSE])
def test_a_rate_limit_without_a_reset_time_ahead_starts_no_pause(name, reset, clock, monkeypatch, capsys):
    monkeypatch.setattr(M, 'reset_time', reset)
    calls = []
    for _ in range(2):
        with pytest.raises(M.RateLimited) as e:
            M.call(gh(calls), 'query{x}', {})
        assert not isinstance(e.value, GP.Paused)
    assert len(calls) == 2 and not GP.paused() and not GP.PATH.exists()
    assert 'no GraphQL call until' not in capsys.readouterr().err


def test_an_error_that_is_no_rate_limit_starts_no_pause(clock, monkeypatch):
    monkeypatch.setattr(M, 'reset_time', lambda: RESET)
    calls = []
    for _ in range(2):
        with pytest.raises(RuntimeError) as e:
            M.call(gh(calls, err='gh: Could not resolve to a Repository'), 'query{x}', {})
        assert not isinstance(e.value, M.RateLimited)
    assert len(calls) == 2 and not GP.paused()


def test_a_secondary_limit_pauses_for_the_secondary_wait_only(clock, monkeypatch):
    """`gh api rate_limit` still shows points: reset_time gives now + SECONDARY_WAIT (#452)."""
    monkeypatch.setattr(M, 'reset_time', lambda: T0 + M.SECONDARY_WAIT)
    calls = []
    with pytest.raises(M.RateLimited):
        M.call(gh(calls, err='You have exceeded a secondary rate limit'), 'query{x}', {})
    assert GP.until() == T0 + M.SECONDARY_WAIT + GP.SLACK
    assert list(GP.active()) == [GP.UNKNOWN]  # GitHub names no identity in this error


# -- ghpause: the record ------------------------------------------------------------------------

def test_the_pause_is_never_longer_than_the_cap(clock):
    lines = []
    rec = GP.note(T0 + GP.MAX * 10, INST, out=lines.append)
    assert rec['until'] == T0 + GP.MAX and GP.until() == T0 + GP.MAX and len(lines) == 1
    clock[0] = T0 + GP.MAX - 1
    assert GP.paused()
    clock[0] = T0 + GP.MAX  # the cap counts from the note, not from each look
    assert not GP.paused() and GP.until() == 0.0 and GP.check() is None


def test_a_record_written_with_a_far_end_is_capped_when_it_is_read(clock):
    GP.PATH.write_text(json.dumps({'user ID 1': {'until': T0 + GP.MAX * 5, 'at': T0, 'reset': T0 + GP.MAX * 5}}))
    assert GP.until() == T0 + GP.MAX


@pytest.mark.parametrize('text', ['', 'not json', '[1, 2]', '{"x": 5}', '{"x": {"until": "soon", "at": null}}',
                                  '{"x": {"until": null}}'])
def test_a_broken_pause_file_is_no_pause(text, clock):
    GP.PATH.write_text(text)
    assert GP.until() == 0.0 and not GP.paused() and GP.check() is None and GP.active() == {}
    assert GP.note(RESET, INST, out=lambda s: None)['until'] == RESET + GP.SLACK  # and it is written over


def test_a_second_note_of_the_same_limit_writes_nothing_and_prints_nothing(clock):
    """Class 5 (a duplicate event): a second process meets the same limit."""
    lines = []
    assert GP.note(RESET, INST, out=lines.append)
    first = GP.PATH.read_text()
    clock[0] = T0 + 15
    assert GP.note(RESET, INST, out=lines.append) is None
    assert GP.note(RESET - 600, INST, out=lines.append) is None  # an older reset comes late: not moved back
    assert GP.PATH.read_text() == first and len(lines) == 1
    assert GP.note(RESET + 3600, INST, out=lines.append)['until'] == min(RESET + 3600 + GP.SLACK, T0 + 15 + GP.MAX)
    assert len(lines) == 2  # a later reset is a new pause end: one more line


def test_the_same_id_of_an_installation_and_of_a_user_are_two_pauses(clock):
    """Class 4: the key is the identity that GitHub names, not a bare number."""
    assert GP.who(INST) == 'installation ID 170076168' and GP.who(USER) == 'user ID 170076168'
    GP.note(RESET, INST, out=lambda s: None)
    GP.note(RESET + 60, USER, out=lambda s: None)
    live = GP.active()
    assert sorted(live) == ['installation ID 170076168', 'user ID 170076168']
    assert live['installation ID 170076168']['reset'] == RESET and live['user ID 170076168']['reset'] == RESET + 60
    assert GP.until() == RESET + 60 + GP.SLACK
    clock[0] = RESET + GP.SLACK  # the first one is over, the second is on
    assert sorted(GP.active()) == ['user ID 170076168']
    with pytest.raises(GP.Paused, match='user ID 170076168'):
        GP.check()


def test_many_writers_at_once_keep_every_record_and_print_one_line_each(clock):
    """Class 2: the read, the change and the write are under one lock."""
    lines, errs = [], []
    names = [f'installation ID {i}' for i in range(8)]

    def work(name):
        try:
            for _ in range(5):  # 5 processes meet the limit of the same identity
                GP.note(RESET, f'API rate limit already exceeded for {name}.', out=lines.append)
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=work, args=(n,)) for n in names for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errs and sorted(GP.active()) == sorted(names)
    assert len(lines) == len(names)  # one line for each identity, not one for each writer
    assert not list(GP.PATH.parent.glob('.github-pause.json.*.tmp'))


def test_a_note_that_cannot_be_written_does_not_hide_the_rate_limit(clock, monkeypatch):
    """Class 3: no pause is recorded when the write failed, and the caller still gets RateLimited."""
    monkeypatch.setattr(M, 'reset_time', lambda: RESET)

    def broken(d):
        raise OSError('disk full')
    monkeypatch.setattr(GP, '_save', broken)
    lines = []
    assert GP.note(RESET, INST, out=lines.append) is None and lines == [] and not GP.paused()
    calls = []
    for _ in range(2):
        with pytest.raises(M.RateLimited) as e:
            M.call(gh(calls), 'query{x}', {})
        assert e.value.reset == RESET and not isinstance(e.value, GP.Paused)
    assert len(calls) == 2


CLEAR = [
    # (name, the pause is noted at, clear's noted_before, cleared)
    ('no limit on the age: cleared', T0, None, True),
    ('the pause is older than the quota read: cleared', T0, T0 + 5, True),
    ('the pause was noted after the quota read: it stays', T0 + 10, T0 + 5, False),
    ('the pause was noted at the time of the quota read: it stays', T0 + 5, T0 + 5, False),
]


@pytest.mark.parametrize('name,at,before,cleared', CLEAR, ids=[r[0] for r in CLEAR])
def test_clear_keeps_a_pause_that_is_newer_than_the_reading(name, at, before, cleared, clock):
    """Class 1: the quota read can be stale when the pause is cleared."""
    clock[0] = at
    GP.note(RESET, INST, out=lambda s: None)
    clock[0] = T0 + 20
    lines = []
    assert GP.clear('points left', out=lines.append, noted_before=before) == \
        (['installation ID 170076168'] if cleared else [])
    assert GP.paused() == (not cleared) and len(lines) == (1 if cleared else 0)
    assert GP.clear(out=lines.append, noted_before=before) == []  # a second clear: nothing, no line
    assert len(lines) == (1 if cleared else 0)


def test_the_command_shows_and_clears_the_pause(clock, capsys):
    assert GP.main([]) == 0 and 'no pause is on' in capsys.readouterr().out
    GP.note(RESET, INST, out=lambda s: None)
    assert GP.main([]) == 0
    assert 'installation ID 170076168' in capsys.readouterr().out
    assert GP.main(['--clear']) == 0 and 'pause ended' in capsys.readouterr().out and not GP.paused()
    assert GP.main(['--clear']) == 0 and 'no pause is on' in capsys.readouterr().out


# -- swarm-promoted: the loops of each_second ---------------------------------------------------

GITHUB_LOOPS = ('retry_drafts', 'retry_ready_asks', 'retry_failed_asks', 'retry_blocked', 'retry_p6held',
                'p6_pull', 'retry_wakes')
OTHER_LOOPS = tuple(n for n in test_refill.EACH_SECOND_PASSES if n not in GITHUB_LOOPS)


def daemon(monkeypatch, said):
    p = P.Promoter(g={}, dry_run=False)
    ran = []
    monkeypatch.setattr(p, 'deploy_watch', lambda: None)
    for name in test_refill.EACH_SECOND_PASSES:
        monkeypatch.setattr(p, name, lambda name=name: ran.append(name))
    p.events = type('E', (), {'mn_pending': False, 'poll': lambda self: []})()
    monkeypatch.setattr(P, 'say', said.append)
    return p, ran


def test_the_github_loops_are_a_known_part_of_each_second():
    assert set(GITHUB_LOOPS) < set(test_refill.EACH_SECOND_PASSES) and 'limit_work' in OTHER_LOOPS


EACH_SECOND = [
    # (name, the pause: None, 'on', 'over' (the clock passed it), 'cleared'; the GitHub loops run)
    ('no pause', None, True),
    ('the pause is on', 'on', False),
    ('the pause ended by the clock', 'over', True),
    ('the pause was cleared', 'cleared', True),
]


@pytest.mark.parametrize('name,state,runs', EACH_SECOND, ids=[r[0] for r in EACH_SECOND])
def test_each_second_runs_no_github_loop_during_the_pause(name, state, runs, clock, monkeypatch):
    said = []
    p, ran = daemon(monkeypatch, said)
    if state:
        GP.note(RESET, INST, out=lambda s: None)
    if state == 'over':
        clock[0] = RESET + GP.SLACK
    if state == 'cleared':
        GP.clear(out=lambda s: None)
    p.each_second()
    want = [n for n in test_refill.EACH_SECOND_PASSES if runs or n in OTHER_LOOPS]
    assert ran == want
    assert [n for n in GITHUB_LOOPS if n in ran] == (list(GITHUB_LOOPS) if runs else [])
    assert len([s for s in said if 'rate-limit pause until' in s]) == (0 if runs else 1)


def test_forty_minutes_of_pause_give_one_line_and_then_every_loop_runs_again(clock, monkeypatch):
    """2026-12-13: 40 min of looks of the each-second thread, where the Backlog pull ran 145 times."""
    said = []
    p, ran = daemon(monkeypatch, said)
    GP.note(RESET, INST, out=lambda s: None)
    for dt in range(0, AHEAD + GP.SLACK, 15):
        clock[0] = T0 + dt
        p.each_second()
    assert not [n for n in ran if n in GITHUB_LOOPS]
    assert len(said) == 1 and 'rate-limit pause until' in said[0] and 'Backlog pull' in said[0]
    del ran[:]
    clock[0] = RESET + GP.SLACK
    p.each_second()
    assert ran == list(test_refill.EACH_SECOND_PASSES) and len(said) == 1


def test_a_pause_that_starts_between_two_looks_stops_the_next_look(clock, monkeypatch):
    """Class 1: the pause file is read again at each look, not kept from an earlier one."""
    said = []
    p, ran = daemon(monkeypatch, said)
    p.each_second()
    assert 'p6_pull' in ran
    del ran[:]
    GP.note(RESET, INST, out=lambda s: None)  # swarm-advance or the webhook met the limit
    clock[0] = T0 + 1
    p.each_second()
    assert 'p6_pull' not in ran and 'limit_work' in ran
    del ran[:]
    GP.note(RESET + 60, INST, out=lambda s: None)  # a later reset: one more line, still no loop
    clock[0] = T0 + 2
    p.each_second()
    assert 'p6_pull' not in ran and len([s for s in said if 'rate-limit pause until' in s]) == 2


def test_a_pause_file_that_cannot_be_read_does_not_stop_the_loops(clock, monkeypatch):
    said = []
    p, ran = daemon(monkeypatch, said)

    def broken(now=None):
        raise OSError('no such disk')
    monkeypatch.setattr(GP, 'until', broken)
    p.each_second()
    assert ran == list(test_refill.EACH_SECOND_PASSES) and any('rate-limit pause: OSError' in s for s in said)


# -- swarm-promoted: limit_work ends the pause when GitHub shows points ------------------------------

LIMIT_WORK = [
    # (name, the quota read (left, reset), the pause is noted during the read, the pause is on after)
    ('points again: the pause ends', (4000, RESET + 3600), False, False),
    ('still no points: the pause stays', (0, RESET), False, True),
    ('the quota read fails: the pause stays', (None, None), False, True),
    ('points, but a new limit was noted after the read: the new pause stays', (4000, RESET + 3600), True, True),
]


@pytest.mark.parametrize('name,probe,late,on', LIMIT_WORK, ids=[r[0] for r in LIMIT_WORK])
def test_limit_work_ends_the_pause_only_on_points_that_are_newer_than_it(name, probe, late, on, clock, monkeypatch):
    monkeypatch.setattr(M, 'reset_time', lambda *a, **k: None)
    said = []
    monkeypatch.setattr(P, 'say', said.append)
    monkeypatch.setattr(P.gatelock, 'enqueue', lambda *a, **k: None)
    monkeypatch.setattr(P.Promoter, 'cascade_now', lambda self, why, now=None: None)
    limitq.note('tangentcode/platform', 913, 'a' * 40, M.RateLimited('GraphQL rate limit', reset=RESET), now=T0)
    if not late:
        GP.note(RESET, INST, out=lambda s: None)
    p = P.Promoter(g={})

    def read():
        if late:
            clock[0] += 1
            GP.note(RESET + 3600, INST, out=lambda s: None)
        return probe
    clock[0] = RESET - 1 if not late else T0 + 10
    now = RESET + limitq.SLACK  # the entry is due
    p.limit_work(now=now, probe=read)
    assert GP.paused() == on
    assert len([s for s in said if 'pause ended' in s]) == (0 if on else 1)


# -- the watchdog thread -----------------------------------------------------------------------

WATCH = [
    ('no pause: the pass runs', None, True),
    ('the pause is on: no pass, no line', 'on', False),
    ('the pause is over: the pass runs', 'over', True),
]


@pytest.mark.parametrize('name,state,runs', WATCH, ids=[r[0] for r in WATCH])
def test_the_watchdog_makes_no_pass_during_the_pause(name, state, runs, clock, monkeypatch):
    said, ran = [], []
    monkeypatch.setattr(WD, 'say', said.append)
    w = type('W', (), {'once': lambda self: ran.append(1)})()
    if state:
        GP.note(RESET, INST, out=lambda s: None)
    if state == 'over':
        clock[0] = RESET + GP.SLACK
    assert WD.watch_pass(w) is runs
    assert ran == ([1] if runs else []) and said == []


def test_a_watchdog_pass_that_fails_writes_its_error_and_does_not_raise(clock, monkeypatch):
    said = []
    monkeypatch.setattr(WD, 'say', said.append)

    def once(self):
        raise RuntimeError('boom')
    assert WD.watch_pass(type('W', (), {'once': once})()) is False
    assert said == ['error: RuntimeError: boom']

    def broken():
        raise OSError('no such disk')
    assert WD.watch_pass(type('W', (), {'once': once})(), paused=broken) is False
    assert said[-1] == 'error: OSError: no such disk'


# -- gqlmeter: one past hour, for each caller ------------------------------------------------------

def test_the_summary_can_end_before_now(clock, capsys):
    def at(t):
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))
    rows = [(T0 - 7000, 'swarm-advance', 9), (T0 - 3000, 'swarm-advance', 7), (T0 - 2900, 'swarm-promoted', 7),
            (T0 - 100, 'hr-gate', 5)]
    lines = ['\t'.join([at(t), prog, 'organization.projectV2.items#89ea0', str(cost), '10', '', '1', ''])
             for t, prog, cost in rows]
    s = M.summary(lines, T0 - 3600, until=T0 - 600)
    assert {k: sum(v[1] for v in by.values()) for k, by in s.items()} == {'swarm-advance': 7, 'swarm-promoted': 7}
    assert sum(v[1] for by in M.summary(lines, T0 - 3600).values() for v in by.values()) == 19
    M.LOG.write_text('\n'.join(lines) + '\n')
    assert M.main(['--since', '60', '--until', '10']) == 0
    out = capsys.readouterr().out
    assert 'swarm-advance: 7 points in 1 queries' in out and 'hr-gate' not in out
    assert 'total: 14 points in the last 60 min up to 10 min ago' in out
