"""tangentswarm #477: the Staging stall incident does not fire while the Staging place does
normal work (a test run, a staging deploy, a gate wait on a worker job).

The watchdog reads the place record (stagingplace.held, place.json). A PR that the place holds
is stalled only when its record (step or note) did not change for the step's limit
(stagingplace.TIMEOUT) plus PROMOTE_GRACE. A gate that waits only on worker jobs has a limit
of its own (JOB_TIMEOUT, tangentswarm #475) from its last progress. A PR in Staging that
the place does not hold is stalled after PROMOTE_GRACE (tangentswarm #443). The incident
names what the place waits for.

State matrix (rule #243): the Staging column empty and full (the place holds one PR, its
cap; a partly full Staging is the same as full, the cap is one); the place step: tests
running, tests started not reported, staging deploy (push refused), served, gate wait on a
worker job, gate wait on CI; the place record changed recently or not for the limit; passes
that go on or stop; Project 4 only (Project 6 has no Staging column, so the watchdog sees no
card: the 'Staging empty' row). The labels at the head of Ready and the Auto Review, Ready,
Human Review and Final Review columns do not reach this code: the watchdog reads only the
Staging column and the place record. SWARM_WATCH off: no watchdog thread
(test_promote_drop_matrix.test_no_watchdog_thread_when_swarm_watch_is_off).
The knobs (TIMEOUT, JOB_TIMEOUT, PROMOTE_GRACE) are set here with monkeypatch; the tests assert on what
they set.
"""
import pytest

from tangentswarm import board
from tangentswarm import stagingplace as S
from tangentswarm import watchdog as WD
from test_stagingplace import GREEN, F, G, H, card, place

MIN = 60
T0 = 1_000_000


@pytest.fixture(autouse=True)
def knobs(monkeypatch):
    monkeypatch.setattr(S, 'TIMEOUT', 90 * MIN)
    monkeypatch.setattr(S, 'START_LATE', 20 * MIN)
    monkeypatch.setattr(S, 'JOB_TIMEOUT', 60 * MIN)
    monkeypatch.setattr(WD, 'PROMOTE_GRACE', 10 * MIN)
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


@pytest.fixture
def staged(monkeypatch):
    """The watchdog's board read: the Staging column holds the given PRs."""
    from tangentswarm import boardcache
    box = {'staging': []}
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: [({'n': n}, {'number': n}) for n in box['staging']])
    monkeypatch.setattr(boardcache, 'col', lambda it: board.STAGING)
    return box


class Rig:
    """The watchdog with the real place record (stagingplace.held on the test place.json)."""

    def __init__(self):
        self.alerts, self.incidents = [], []

        def alert(text, key, st=None):  # alerts.alert sends once per key
            if any(k == key for _, k in self.alerts):
                return False
            self.alerts.append((text, key))
            return True
        self.w = WD.Watchdog(g={'gql': None}, alert=alert,
                             incident=lambda key, title, text: self.incidents.append((key, title, text)),
                             st=type('St', (), {})(), panes=object())

    def look(self, now):
        self.w.promote_pass({}, now)


def running():
    return {'status': 'in_progress', 'conclusion': None, 'id': 9}


def limit():
    return S.TIMEOUT + WD.PROMOTE_GRACE


# -- the issue's cases ----------------------------------------------------------------------

def test_tests_running_for_15_min_is_no_incident(staged):
    """methodology #342: the tests ran for 14 min and the passes stopped meanwhile."""
    staged['staging'] = [5]
    g, f, out = G(), F(), []
    place(g, f, out, now=T0).run({board.STAGING: [card(5)]})  # starts the tests
    g.runs[H] = {'rs.yml': running(), 'mna.yml': running()}
    place(g, f, out, now=T0 + 5 * MIN).run({board.STAGING: [card(5)]})
    assert 'tests still running' in S.held(5)['note']
    r = Rig()
    for t in (0, 5, 10, 15):
        r.look(T0 + t * MIN)
    assert r.alerts == [] and r.incidents == []


def test_a_wait_for_the_staging_deploy_for_15_min_is_no_incident(staged):
    """methodology #340: the place waited for staging to serve the head."""
    staged['staging'] = [5]
    g, f, out = G(runs={H: {'rs.yml': {'status': 'completed', 'conclusion': 'success'},
                            'mna.yml': {'status': 'completed', 'conclusion': 'success'}}}), F(lag='ptw (old)'), []
    place(g, f, out, now=T0).run({board.STAGING: [card(5)]})
    assert S.held(5)['step'] == 'served'
    r = Rig()
    for t in (0, 5, 10, 15):
        r.look(T0 + t * MIN)
    assert r.alerts == [] and r.incidents == []


def test_a_place_with_no_change_for_the_limit_gives_one_incident_that_names_the_wait(staged):
    staged['staging'] = [5]
    g, f, out = G(), F(), []
    place(g, f, out, now=T0).run({board.STAGING: [card(5)]})
    g.runs[H] = {'rs.yml': running(), 'mna.yml': running()}
    place(g, f, out, now=T0 + 5 * MIN).run({board.STAGING: [card(5)]})
    changed = S.held(5)['changed']
    assert changed == T0 + 5 * MIN
    r = Rig()
    r.look(T0)
    r.look(changed + limit() - 1)
    assert r.incidents == []
    r.look(changed + limit())
    r.look(changed + limit() + 5 * MIN)  # the same stall: no second incident
    assert len(r.incidents) == 1
    key, title, text = r.incidents[0]
    assert title == 'Staging PRs do not move on' and key == f'promote-stall:5@{changed}'
    assert 'the Staging place waits for the test run on the head' in text
    assert 'tests still running: rs.yml, mna.yml' in text
    assert f"the step's limit is {S.TIMEOUT // MIN} min" in text
    assert 'fix: check the test runs on the head of #5' in text
    assert 'no fast-path result' not in text and 'gate lock was busy' not in text


# -- the matrix -------------------------------------------------------------------------------

def rec(step, changed, checked=None, **kw):
    return dict(pr=5, head=H, step=step, started=T0 - 10 * MIN, changed=changed,
                checked=changed if checked is None else checked, note=f'place: #5 {step} note', **kw)


# (name, Staging, record (offset of changed / checked in limit units) or None, look at (limit units), alert, wait)
STALL_MATRIX = [
    ('Staging empty', [], None, 2, False, None),
    ('tests running, changed recently', [5], ('tests', 0.5, None, {}), 1, False, None),
    ('tests running, no change for the limit', [5], ('tests', 0, None, {}), 1, True, 'the test run on the head'),
    ('deploy push refused, no change for the limit', [5], ('deploy', 0, None, {}), 1, True,
     'staging to take the pre-staging push'),
    ('served, changed recently', [5], ('served', 0.5, None, {}), 1, False, None),
    ('served, no change for the limit', [5], ('served', 0, None, {}), 1, True, 'the staging deploy to serve the head'),
    ('gate waits on CI, no change for the limit', [5], ('gate', 0, None, {}), 1, True, 'the gate'),
    # tangentswarm #475: a gate that waits on worker jobs only has its own limit (JOB_TIMEOUT)
    # from its last progress (job_since)
    ('gate waits on a worker job, progress recently', [5], ('gate', 0, None, {'jobs_only': True, 'job_since': 0.5}),
     1, False, None),
    ('gate waits on a worker job, no progress for the job limit', [5],
     ('gate', 0, None, {'jobs_only': True, 'job_since': 0}), 1, True, 'the gate, which waits on a worker job'),
    ('the place does not hold it (lost), past the grace', [5], None, 'grace', True, None),
]


@pytest.mark.parametrize('name,staging,r,at,alert,wait', STALL_MATRIX, ids=[x[0] for x in STALL_MATRIX])
def test_stall_matrix(staged, name, staging, r, at, alert, wait):
    staged['staging'] = staging
    lim = limit()
    if r:
        step, changed, checked, extra = r
        if extra.get('jobs_only'):  # the step's own limit: the job wait limit
            lim = S.JOB_TIMEOUT + WD.PROMOTE_GRACE
        extra = dict(extra, **({'job_since': int(T0 + extra['job_since'] * lim)} if 'job_since' in extra else {}))
        S.save({'waiting': {}, 'current': rec(step, int(T0 + changed * lim),
                                              None if checked is None else int(T0 + checked * lim), **extra)})
    rig = Rig()
    rig.look(T0)
    rig.look(T0 + (WD.PROMOTE_GRACE if at == 'grace' else int(at * lim)))
    assert bool(rig.incidents) == alert
    if alert and wait:
        assert f'the Staging place waits for {wait}' in rig.incidents[0][2]
    if alert and not r:
        assert 'no promote result' in rig.incidents[0][2] and rig.incidents[0][0] == 'promote-stall:5'


# -- the place records each change (classes 3 and 5) --------------------------------------------

def test_the_place_records_a_change_only_when_the_step_or_note_changes():
    g, f, out = G(), F(), []
    place(g, f, out, now=T0).run({board.STAGING: [card(5)]})
    assert S.held(5)['changed'] == T0
    g.runs[H] = {'rs.yml': running(), 'mna.yml': running()}
    place(g, f, out, now=T0 + MIN).run({board.STAGING: [card(5)]})
    assert S.held(5)['changed'] == T0 + MIN  # a new note
    place(g, f, out, now=T0 + 2 * MIN).run({board.STAGING: [card(5)]})
    assert S.held(5)['changed'] == T0 + MIN and S.held(5)['checked'] == T0 + 2 * MIN  # the same note
    g.runs[H] = {'rs.yml': {'status': 'completed', 'conclusion': 'success'},
                 'mna.yml': {'status': 'completed', 'conclusion': 'success'}}
    f.lag = 'ptw (old)'
    place(g, f, out, now=T0 + 3 * MIN).run({board.STAGING: [card(5)]})
    assert S.held(5)['step'] == 'served' and S.held(5)['changed'] == T0 + 3 * MIN


def test_a_gate_wait_on_a_worker_job_is_recorded_as_such():
    g = G(runs={H: {'rs.yml': {'status': 'completed', 'conclusion': 'success'},
                    'mna.yml': {'status': 'completed', 'conclusion': 'success'}}},
          rows=GREEN + [('7a screenshots current', False, 'no image')])
    place(g, F(), [], now=T0).run({board.STAGING: [card(5)]})
    rec_ = S.held(5)
    assert rec_['step'] == 'gate' and rec_['jobs_only'] is True
    assert S.wait_of(rec_)[0] == 'the gate, which waits on a worker job'


def test_a_record_that_changes_between_looks_restarts_the_clock(staged):
    """Class 5 / class 1: the watchdog reads the record again at each look; a change after a
    stall gives a new key, so the next stall alerts again, and a change before the limit
    holds off the alert."""
    staged['staging'] = [5]
    lim = limit()
    S.save({'waiting': {}, 'current': rec('served', T0)})
    rig = Rig()
    rig.look(T0)
    S.save({'waiting': {}, 'current': rec('served', T0 + lim - 1)})  # changed just before the limit
    rig.look(T0 + lim)
    assert rig.incidents == []
    rig.look(T0 + 2 * lim - 1)
    assert [k for k, _, _ in rig.incidents] == [f'promote-stall:5@{T0 + lim - 1}']
    S.save({'waiting': {}, 'current': rec('gate', T0 + 2 * lim)})
    rig.look(T0 + 3 * lim)
    assert [k for k, _, _ in rig.incidents] == [f'promote-stall:5@{T0 + lim - 1}', f'promote-stall:5@{T0 + 2 * lim}']


def test_the_place_record_of_another_pr_is_not_this_prs_record(staged):
    """The place holds #6 (a hand move put #5 in Staging too): #5 is not held, so it is
    stalled after the grace with no promote result, and #6 is judged by its own record."""
    staged['staging'] = [5, 6]
    S.save({'waiting': {}, 'current': dict(rec('tests', T0), pr=6)})
    assert S.held(5) is None and S.held(6)['pr'] == 6
    rig = Rig()
    rig.look(T0)
    rig.look(T0 + WD.PROMOTE_GRACE)
    assert len(rig.incidents) == 1 and rig.incidents[0][0] == 'promote-stall:5'


def test_failed_test_reads_with_new_notes_do_not_restart_the_stall_clock(staged):
    """Codex on PR #482 (class 3): a read error holds the place with no result. Each error
    has its own note, but a failed read is no progress: the clock keeps the last real change,
    and the incident fires at the step's limit."""
    staged['staging'] = [5]
    g, f, out = G(), F(), []
    place(g, f, out, now=T0).run({board.STAGING: [card(5)]})  # starts the tests
    start = S.held(5)['changed']
    errs = iter(['HTTP 502', 'HTTP 503'] * 50)

    def broken(*a, **k):
        raise OSError(next(errs))
    g['place_runs'] = broken
    rig = Rig()
    rig.look(T0)
    t = T0
    while t < start + limit():
        t += 5 * MIN
        place(g, f, out, now=t).run({board.STAGING: [card(5)]})
        assert S.held(5)['changed'] == start and 'tests not read' in S.held(5)['note']
        rig.look(t)
    assert len(rig.incidents) == 1 and rig.incidents[0][0] == f'promote-stall:5@{start}'
    assert 'tests not read: OSError: HTTP' in rig.incidents[0][2]


def test_a_good_pass_after_failed_reads_is_progress_again():
    g, f, out = G(), F(), []
    place(g, f, out, now=T0).run({board.STAGING: [card(5)]})

    def broken(*a, **k):
        raise OSError('HTTP 502')
    ok_runs = g['place_runs']
    g['place_runs'] = broken
    place(g, f, out, now=T0 + MIN).run({board.STAGING: [card(5)]})
    assert S.held(5)['changed'] == T0
    g['place_runs'] = ok_runs
    g.runs[H] = {'rs.yml': running(), 'mna.yml': running()}
    place(g, f, out, now=T0 + 2 * MIN).run({board.STAGING: [card(5)]})
    assert S.held(5)['changed'] == T0 + 2 * MIN and 'tests still running' in S.held(5)['note']


@pytest.mark.parametrize('step,extra', [('tests', {}), ('served', {}), ('gate', {'jobs_only': True, 'job_since': T0})],
                         ids=['tests', 'served', 'gate worker job'])
def test_a_watchdog_restart_keeps_the_key_of_the_same_stall(staged, step, extra):
    """Codex on PR #482 (class 5): a new watchdog (a restart) starts its first-look clock
    again. The place time is the clock and the key, so the same stall keeps its key, and
    alerts.alert (once per key, persisted) sends no second incident."""
    staged['staging'] = [5]
    S.save({'waiting': {}, 'current': rec(step, T0, **extra)})
    lim = S.wait_of(S.held(5))[2] + WD.PROMOTE_GRACE
    sent = set()
    keys = []

    def alert(text, key, st=None):  # the persisted once-per-key store of alerts.alert
        keys.append(key)
        if key in sent:
            return False
        sent.add(key)
        return True
    incidents = []

    def watchdog():
        return WD.Watchdog(g={'gql': None}, alert=alert, incident=lambda k, t, x: incidents.append(k),
                           st=type('St', (), {})(), panes=object())
    w = watchdog()
    w.promote_pass({}, T0 + lim)
    w = watchdog()  # restart
    w.promote_pass({}, T0 + lim + 5 * MIN)
    w.promote_pass({}, T0 + 2 * lim + 10 * MIN)
    assert set(keys) == {f'promote-stall:5@{T0}'} and incidents == [f'promote-stall:5@{T0}']


def test_a_restart_with_no_place_time_still_waits_the_grace(staged):
    """The neighbor case: a PR that the place does not hold has no place time; its clock is
    the first look of this watchdog, so a restart waits the grace again, and its key has no
    time in it (the same key after a restart)."""
    staged['staging'] = [5]
    rig = Rig()
    rig.look(T0)
    rig.look(T0 + WD.PROMOTE_GRACE - 1)
    assert rig.incidents == []
    rig.look(T0 + WD.PROMOTE_GRACE)
    assert [k for k, _, _ in rig.incidents] == ['promote-stall:5']
