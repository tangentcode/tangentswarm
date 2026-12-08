"""tangentswarm #403: a merge-main relay that no worker takes is not a dead end. The Stop hook
retries once after a short wait when the worker was launched seconds ago (registry lag),
else resumes the PR's parked Claude with the relay, else queues a worker start with the
relay as its brief. Only when all three fail is an incident opened."""
import json
import time

import pytest

from tangentswarm import slots, stophook

HEAD = 'a' * 40
REAL_RESUME, REAL_START = stophook.resume_worker, stophook.start_worker  # before conftest fakes them


class State:
    def __init__(self):
        self.marked = set()

    def done(self, key):
        return key in self.marked

    def mark(self, key):
        self.marked.add(key)


def relay(tell, lag=None, resume=None, start=None, state=None, sleeps=None, incidents=None):
    sleeps = [] if sleeps is None else sleeps
    incidents = [] if incidents is None else incidents
    state = state or State()
    ok, what = stophook.relay_merge_main(
        795, 'feat', HEAD, tell=tell, state=state, sleep=sleeps.append,
        incident=lambda key, title, what, **kw: incidents.append((key, what)) or 'url',
        lag=lag or (lambda n, branch: None),
        resume=resume or (lambda n, text: (False, 'not resumed')),
        start=start or (lambda n, branch, head, text: (False, 'not started')))
    return ok, what, state


def refusing(told, after=None):
    """A tell refused with the registry text; it takes the relay from try number `after` on."""
    def tell(n, text):
        told.append(n)
        if after is not None and len(told) >= after:
            return True
        raise RuntimeError(f'Refused: #{n}: not in the registry and no worktree under ~/ver has the head branch')
    return tell


def test_registry_lag_retries_the_relay_once_after_the_wait():
    """platform #786: the worker was launched seconds before the relay. Interleaving: the
    registry entry appears between the first try and the retry."""
    told, sleeps, incidents, resumed = [], [], [], []
    ok, what, state = relay(refusing(told, after=2), lag=lambda n, b: 'a Claude started 49 s ago',
                            resume=lambda n, t: resumed.append(n) or (True, 'x'), sleeps=sleeps,
                            incidents=incidents)
    assert ok and told == [795, 795] and sleeps == [stophook.LAG_WAIT]
    assert 'registry lagged' in what and resumed == [] and incidents == []
    assert state.done(f'merge-main:795@{HEAD}')


def test_registry_lag_retry_that_fails_goes_on_to_the_resume():
    told, sleeps, incidents = [], [], []
    ok, what, _ = relay(refusing(told), lag=lambda n, b: 'a worker start of #795 runs now', sleeps=sleeps,
                        resume=lambda n, t: (True, 'resumed its worker with the relay'), incidents=incidents)
    assert ok and told == [795, 795] and sleeps == [stophook.LAG_WAIT] and incidents == []
    assert 'resumed its worker' in what


def test_no_recent_launch_means_no_wait_and_no_second_tell():
    told, sleeps = [], []
    relay(refusing(told), sleeps=sleeps, resume=lambda n, t: (True, 'ok'))
    assert told == [795] and sleeps == []


def test_a_parked_session_is_resumed_with_the_relay_and_no_start_is_queued():
    got, started, incidents = [], [], []
    ok, what, state = relay(refusing([]), resume=lambda n, t: got.append((n, t)) or (True, 'resumed it'),
                            start=lambda *a: started.append(a) or (True, 'x'), incidents=incidents)
    assert ok and got and got[0][0] == 795 and 'git merge origin/main' in got[0][1] and HEAD[:8] in got[0][1]
    assert started == [] and incidents == [] and state.done(f'merge-main:795@{HEAD}')


def test_with_no_parked_session_a_worker_start_carries_the_relay():
    started, incidents = [], []
    ok, what, state = relay(lambda n, t: False,
                            start=lambda n, b, h, t: started.append((n, b, h)) or (True, 'queued a worker start'),
                            incidents=incidents)
    assert ok and started == [(795, 'feat', HEAD)] and incidents == [] and 'queued a worker start' in what
    assert state.done(f'merge-main:795@{HEAD}')


def test_a_second_stop_on_the_same_head_queues_nothing_again():
    """Duplicate event: the fallback that went through marks the head; the next Stop does nothing."""
    started, state = [], State()
    relay(lambda n, t: False, start=lambda *a: started.append(a) or (True, 'q'), state=state)
    ok, what, _ = relay(lambda n, t: False, start=lambda *a: started.append(a) or (True, 'q'), state=state)
    assert ok and len(started) == 1 and 'already has a merge-main relay' in what


@pytest.mark.parametrize('broken', ['resume raises', 'start raises', 'lag check raises'])
def test_an_incident_only_when_all_three_fail_and_it_names_each(broken):
    def boom(*a):
        raise RuntimeError(broken)
    incidents = []
    ok, what, state = relay(refusing([]), incidents=incidents,
                            lag=boom if broken == 'lag check raises' else None,
                            resume=boom if broken == 'resume raises' else None,
                            start=boom if broken == 'start raises' else None)
    assert ok and [k for k, _ in incidents] == [f'merge-main:795@{HEAD}']
    text = incidents[0][1]
    assert 'not in the registry' in text and broken in text
    if broken != 'resume raises':
        assert 'not resumed' in text
    if broken != 'start raises':
        assert 'not started' in text


def test_a_failed_incident_after_all_fallbacks_marks_nothing():
    """Class 3: no success is recorded when nothing went through."""
    state = State()
    ok, what = stophook.relay_merge_main(
        795, 'feat', HEAD, tell=lambda n, t: False, state=state, sleep=lambda s: None,
        incident=lambda *a, **k: 'failed: gh down', lag=lambda n, b: None,
        resume=lambda n, t: (False, 'no'), start=lambda *a: (False, 'no'))
    assert not ok and state.marked == set() and 'next run tries again' in what


# -- recent_launch ---------------------------------------------------------------------------

def test_recent_launch_sees_a_start_in_flight():
    assert 'runs now' in stophook.recent_launch(795, 'feat', in_flight=lambda: [{'op': 'start', 'pr': 795}],
                                                unstarted={}, claudes=[])
    assert stophook.recent_launch(795, 'feat', in_flight=lambda: [{'op': 'start', 'pr': 7950}],
                                  unstarted={}, claudes=[]) is None


def test_recent_launch_reads_the_unstarted_record_age():
    now = 1_000_000.0
    young = {'795': {'at': now - stophook.LAG_WINDOW + 1}}
    old = {'795': {'at': now - stophook.LAG_WINDOW - 1}}
    kw = dict(now=now, in_flight=lambda: [], claudes=[])
    assert 'launched' in stophook.recent_launch(795, 'feat', unstarted=young, **kw)
    assert stophook.recent_launch(795, 'feat', unstarted=old, **kw) is None


def test_recent_launch_sees_a_young_claude_on_the_branch_or_its_folder_only():
    now = 1_000_000.0
    kw = dict(now=now, in_flight=lambda: [], unstarted={})

    def claude(started, branch='feat', cwd='/x/ver/platform.feat'):
        return [{'branch': branch, 'cwd': cwd, 'started': started}]
    assert stophook.recent_launch(795, 'feat', claudes=claude(now - 5), **kw)
    assert stophook.recent_launch(795, 'feat', claudes=claude(now - 5, branch='feat-v2'), **kw)  # its folder
    assert stophook.recent_launch(795, 'feat', claudes=claude(now - stophook.LAG_WINDOW - 1), **kw) is None
    assert stophook.recent_launch(795, 'feat', claudes=claude(now - 5, 'other', '/x/ver/platform.other'),
                                  **kw) is None
    assert stophook.recent_launch(795, 'feat', claudes=claude(0), **kw) is None  # start time unknown


def test_recent_launch_window_follows_the_setting(monkeypatch):
    monkeypatch.setattr(stophook, 'LAG_WINDOW', 7)
    now = 1_000_000.0
    kw = dict(now=now, in_flight=lambda: [], claudes=[])
    assert stophook.recent_launch(795, 'feat', unstarted={'795': {'at': now - 6}}, **kw)
    assert stophook.recent_launch(795, 'feat', unstarted={'795': {'at': now - 8}}, **kw) is None


def test_running_reports_the_session_start_time(tmp_path, monkeypatch):
    sessions = tmp_path / 'sessions'
    sessions.mkdir()
    now = time.time()
    (sessions / '1.json').write_text(json.dumps({'pid': 1, 'cwd': '/w', 'startedAt': int(now * 1000)}))
    got = slots.running(sessions, alive=lambda pid: True, branch_of=lambda cwd: 'feat', where=lambda cwd: True)
    assert abs(got[0]['started'] - now) < 1


# -- the real resume and start steps -----------------------------------------------------------

@pytest.mark.parametrize('rc, ok', [(0, True), (3, True), (1, False), ('raise', False)])
def test_resume_worker_reads_the_revive_result(monkeypatch, rc, ok):
    from tangentswarm import slots as S
    real = REAL_RESUME
    calls = []

    def revive(n, text, out=print, queue=False):
        calls.append((n, queue))
        if rc == 'raise':
            raise RuntimeError('Refused: not in the registry')
        out(f'said {rc}')
        return rc
    monkeypatch.setattr(S, 'revive', revive)
    got, note = real(795, 'relay')
    assert got is ok and calls == [(795, True)]


def test_start_worker_queues_a_start_whose_brief_is_the_relay(tmp_path):
    real = REAL_START
    ok, note = real(795, 'feat', HEAD, 'the relay text')
    rec = slots.load()['unstarted']['795']
    assert ok and rec['branch'] == 'feat' and open(rec['brief']).read() == 'the relay text\n'
    assert slots.conflict_relay(rec['brief']) == 'main' and slots.start_carries(795, rec['brief'])


def test_start_worker_fails_when_a_start_with_another_brief_is_queued():
    """Class 3: a start queued with another brief does not carry the relay: no success."""
    real = REAL_START
    slots.unstarted_add(795, branch='feat', brief='/tmp/some-launcher-brief.md', setup='done', issue=12)
    ok, note = real(795, 'feat', HEAD, 'the relay text')
    assert not ok and 'another brief' in note


def test_start_worker_needs_a_branch():
    real = REAL_START
    ok, note = real(795, '', HEAD, 'text')
    assert not ok and slots.load()['unstarted'] == {}


# -- Codex on PR #415: a worker start in flight keeps its record ---------------------------------

def start_flying(n=795):
    """A spool start of n that waits now (the isolated spool of conftest)."""
    from tangentswarm import spool
    spool.SPOOL.mkdir(parents=True, exist_ok=True)
    (spool.SPOOL / f'start-{n}.req.json').write_text(json.dumps({'op': 'start', 'pr': n}))


def test_one_conflict_relay_keeps_the_record_of_a_start_in_flight(tmp_path):
    """Interleaving: the start read its premerge brief; replacing its record would lose the relay."""
    premerge = str(tmp_path / 'relay-795-premerge.md')
    slots.unstarted_add(795, branch='feat', brief=premerge, setup='done', issue=None)
    mm = tmp_path / 'relay-795-merge-main.md'
    assert slots.one_conflict_relay(795, mm, in_flight=lambda: [{'op': 'start', 'pr': 795}]) == []
    assert slots.load()['unstarted']['795']['brief'] == premerge
    assert slots.one_conflict_relay(795, mm, in_flight=lambda: [{'op': 'start', 'pr': 7950}]) == [premerge]
    assert '795' not in slots.load()['unstarted']


def test_start_later_with_another_brief_queued_is_false_and_keeps_the_revive(tmp_path):
    """Class 3 neighbor (Flow.to_worker, run_queued): a start that does not carry the relay is
    no success, and the queued revive with the relay stays."""
    slots.unstarted_add(795, branch='feat', brief='/b/launcher-brief.md', setup='done', issue=12)
    slots.queue_revive(795, 'the relay', branch='feat', relay=str(tmp_path / 'relay-795-merge-main.md'))
    assert not slots.start_later(795, 'feat', tmp_path / 'relay-795-merge-main.md')
    assert '795' in slots.load()['queued'] and slots.load()['unstarted']['795']['brief'] == '/b/launcher-brief.md'


def test_start_later_replaces_a_premerge_brief_only_while_no_start_flies(tmp_path):
    premerge, mm = str(tmp_path / 'relay-795-premerge.md'), tmp_path / 'relay-795-merge-main.md'
    slots.unstarted_add(795, branch='feat', brief=premerge, setup='done', issue=None)
    start_flying()
    assert not slots.start_later(795, 'feat', mm) and slots.load()['unstarted']['795']['brief'] == premerge
    from tangentswarm import spool
    (spool.SPOOL / 'start-795.req.json').unlink()
    assert slots.start_later(795, 'feat', mm) and slots.load()['unstarted']['795']['brief'] == str(mm)
    assert slots.start_later(795, 'feat', mm)  # the same brief: a duplicate call is fine


def test_start_worker_waits_for_a_start_in_flight_and_changes_nothing(tmp_path):
    premerge = str(tmp_path / 'relay-795-premerge.md')
    slots.unstarted_add(795, branch='feat', brief=premerge, setup='done', issue=None)
    start_flying()
    ok, note = REAL_START(795, 'feat', HEAD, 'the relay text')
    assert ok is None and 'runs now' in note
    assert slots.load()['unstarted']['795']['brief'] == premerge


def test_a_start_in_flight_marks_nothing_and_opens_no_incident():
    """The hook does not mark the head or open an incident; the new Claude's Stop tries again."""
    incidents = []
    ok, what, state = relay(lambda n, t: False, start=lambda *a: (None, 'a worker start runs now'),
                            incidents=incidents)
    assert ok is False and state.marked == set() and incidents == [] and 'next run tries again' in what
