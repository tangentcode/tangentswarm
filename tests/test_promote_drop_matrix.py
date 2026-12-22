"""tangentswarm #443: a Staging promote attempt is never dropped when the gate lock is busy or a
GitHub rate limit hits, and a PR in Staging with no promote result for PROMOTE_GRACE wakes
the owner bot.

  - the gate queue drain (gatelock.drain): a run that ends EXIT_BUSY (75: busy or a rate
    limit) or that fails to run is queued again with backoff, not dropped;
  - the cascade under a rate limit queues itself again for after the reset;
  - the Merging place records the time and note of each pass that checked its PR
    (stagingplace.last_result), and the watchdog counts a stall from that time.

State matrix (rule #243): the Staging column empty and full (the place holds one PR, its
cap); its PR checked by a recent pass, by an old pass, or never; the board Project 4 (the
only board with a Merging place; Project 6 has no Staging column, so the watchdog sees no
card there); SWARM_WATCH on (the watchdog runs) and off (no watchdog thread, nothing to
alert). PROMOTE_GRACE and the retry knobs are read or set here, never assumed.
"""
import subprocess

import pytest

from tangentswarm import advance as A
from tangentswarm import board, gatelock, gqlmeter, promoted as P
from tangentswarm import stagingplace as S
from tangentswarm import watchdog as WD

ARGV = ['/b/swarm-advance', '--cascade', '--if-flagged']


@pytest.fixture
def knobs(monkeypatch):
    monkeypatch.setattr(gatelock, 'RETRY_BASE', 7)
    monkeypatch.setattr(gatelock, 'RETRY_MAX', 50)
    monkeypatch.setattr(gatelock, 'RETRY_TRIES', 3)


def reqs(qdir):
    return [r for _, r in gatelock.queued(qdir)]


# -- the drain: requeue with backoff ---------------------------------------------------------

def raise_timeout(argv):
    raise subprocess.TimeoutExpired(argv, 1800)


def raise_oserror(argv):
    raise OSError('exec failed')


DRAIN_MATRIX = [
    # (name, run, tries before, requeued, after offset in RETRY_BASE units or None)
    ('success: done, not queued again', lambda a: 0, 0, False, None),
    ('a hard error: not a tempfail, not queued again', lambda a: 2, 0, False, None),
    ('busy or rate limit (75): queued again', lambda a: gatelock.EXIT_BUSY, 0, True, 1),
    ('second tempfail: the backoff doubles', lambda a: gatelock.EXIT_BUSY, 1, True, 2),
    ('a run that timed out: queued again', raise_timeout, 0, True, 1),
    ('a run that could not start: queued again', raise_oserror, 0, True, 1),
]


@pytest.mark.parametrize('name,run,tries,requeued,mult', DRAIN_MATRIX, ids=[r[0] for r in DRAIN_MATRIX])
def test_a_drained_tempfail_is_queued_again_with_backoff(tmp_path, knobs, name, run, tries, requeued, mult):
    """Class 3: the drain removes the request before the run; a tempfail must not be the end."""
    gatelock.enqueue(ARGV, by='busy caller', qdir=tmp_path, now=100, tries=tries)
    said = []
    gatelock.drain(run, said.append, qdir=tmp_path, now=200)
    left = reqs(tmp_path)
    if not requeued:
        assert left == []
        return
    assert len(left) == 1 and left[0]['argv'] == ARGV and left[0]['tries'] == tries + 1
    assert left[0]['after'] == 200 + gatelock.RETRY_BASE * mult
    assert left[0]['at'] == 100 and left[0]['by'] == 'busy caller'  # still the oldest; same caller
    assert any('queued again' in s for s in said)


def test_the_backoff_doubles_up_to_its_cap(knobs):
    got = [gatelock.backoff(t) for t in range(1, 6)]
    b, cap = gatelock.RETRY_BASE, gatelock.RETRY_MAX
    assert got == [min(cap, b * 2 ** k) for k in range(5)] and got[-1] == cap


def test_the_drain_gives_up_after_the_retry_cap_and_says_so(tmp_path, knobs):
    gatelock.enqueue(ARGV, qdir=tmp_path, now=100, tries=gatelock.RETRY_TRIES)
    said = []
    gatelock.drain(lambda a: gatelock.EXIT_BUSY, said.append, qdir=tmp_path, now=200)
    assert reqs(tmp_path) == [] and any(f'gave up on {" ".join(ARGV)}' in s for s in said)


def test_a_retry_waits_for_its_backoff_then_runs(tmp_path, knobs):
    """Class 5: the retry is not run again by the same drain, nor before its time."""
    gatelock.enqueue(ARGV, qdir=tmp_path, now=100)
    runs = []

    def run(a):
        runs.append(a)
        return gatelock.EXIT_BUSY if len(runs) == 1 else 0
    assert gatelock.drain(run, lambda s: None, qdir=tmp_path, now=200) == [(ARGV, 75)]
    assert gatelock.drain(run, lambda s: None, qdir=tmp_path, now=200 + gatelock.RETRY_BASE - 1) == []
    assert gatelock.drain(run, lambda s: None, qdir=tmp_path, now=200 + gatelock.RETRY_BASE) == [(ARGV, 0)]
    assert len(runs) == 2 and reqs(tmp_path) == []


def test_a_run_that_queued_itself_for_the_reset_keeps_its_own_request(tmp_path, knobs):
    """Class 5: #411's requeue after the reset wins over the short backoff (one file)."""
    gatelock.enqueue(ARGV, qdir=tmp_path, now=100)

    def run(a):
        gatelock.enqueue(a, qdir=tmp_path, now=150, after=5000)
        return 75
    gatelock.drain(run, lambda s: None, qdir=tmp_path, now=200)
    left = reqs(tmp_path)
    assert len(left) == 1 and left[0]['after'] == 5000 and 'tries' not in left[0]


def test_a_new_caller_during_the_run_is_kept_and_runs_at_the_next_drain(tmp_path, knobs):
    """Class 1/5 (interleaving): a new event queues the same command while the drained run
    fails. Its fresh request (no backoff) is kept, so the next drain runs it at once."""
    gatelock.enqueue(ARGV, qdir=tmp_path, now=100)

    def run(a):
        gatelock.enqueue(a, by='new event', qdir=tmp_path, now=190)
        return 75
    gatelock.drain(run, lambda s: None, qdir=tmp_path, now=200)
    left = reqs(tmp_path)
    assert len(left) == 1 and left[0]['by'] == 'new event' and 'after' not in left[0]


def test_two_writers_of_one_request_never_share_a_temp_file(tmp_path, monkeypatch):
    """Class 2: each writer has its own temp file, and the rename leaves one whole request."""
    seen = []
    real = type(tmp_path).write_text

    def spy(self, text, *a, **k):
        if self.suffix == '.tmp':
            seen.append(self.name)
            gatelock.enqueue(ARGV, by='other', qdir=tmp_path, now=1) if len(seen) == 1 else None
        return real(self, text, *a, **k)
    monkeypatch.setattr(type(tmp_path), 'write_text', spy)
    gatelock.enqueue(ARGV, by='me', qdir=tmp_path, now=2)
    assert len(seen) == 2 and [r['by'] for r in reqs(tmp_path)] == ['other']  # the first one stays
    assert not list(tmp_path.glob('*.tmp'))


def test_a_fresh_request_published_during_a_retry_write_is_never_overwritten(tmp_path, knobs, monkeypatch):
    """Codex on PR #444 (class 1/2/5): a new event queues the command after the retry looked
    for the file but before it published its own. The fresh request (no backoff, no tries)
    wins; the retry does not overwrite it with its old retry budget."""
    gatelock.enqueue(ARGV, by='old', qdir=tmp_path, now=100, tries=gatelock.RETRY_TRIES - 1)
    real = type(tmp_path).write_text
    fired = []

    def spy(self, text, *a, **k):
        if self.suffix == '.tmp' and '"tries"' in text and not fired:
            fired.append(1)
            gatelock.enqueue(ARGV, by='new event', qdir=tmp_path, now=190)
        return real(self, text, *a, **k)
    monkeypatch.setattr(type(tmp_path), 'write_text', spy)
    gatelock.drain(lambda a: 75, lambda s: None, qdir=tmp_path, now=200)
    left = reqs(tmp_path)
    assert fired and len(left) == 1
    assert left[0]['by'] == 'new event' and 'after' not in left[0] and 'tries' not in left[0]
    assert not list(tmp_path.glob('*.tmp'))


def test_the_retry_backoff_counts_from_the_end_of_the_failed_run(tmp_path, knobs):
    """Codex on PR #444 (class 3): a run longer than its backoff (up to run_held's timeout)
    got a retry time already in the past, and the next drain dropped it as stale. The backoff
    now counts from the end of the run, so the retry runs."""
    gatelock.enqueue(ARGV, qdir=tmp_path, now=100)
    long_run = 1800 + 60  # longer than QUEUE_MAX_AGE plus the backoff
    gatelock.drain(lambda a: 75, lambda s: None, qdir=tmp_path, now=200, max_age=1800,
                   clock=lambda: 200 + long_run)
    left = reqs(tmp_path)
    assert left[0]['after'] == 200 + long_run + gatelock.RETRY_BASE
    later = 200 + long_run + gatelock.RETRY_BASE + 60
    assert gatelock.drain(lambda a: 0, lambda s: None, qdir=tmp_path, now=later, max_age=1800) == [(ARGV, 0)]


def test_a_requeue_that_cannot_write_says_so(tmp_path, knobs, monkeypatch):
    """Class 3: a failed requeue is reported, never logged as queued."""
    gatelock.enqueue(ARGV, qdir=tmp_path, now=100)

    def broken(*a, **k):
        raise OSError('disk full')
    said = []
    monkeypatch.setattr(gatelock, 'enqueue', broken)
    gatelock.drain(lambda a: 75, said.append, qdir=tmp_path, now=200)
    assert any('NOT queued again (disk full)' in s for s in said)
    assert not any(s.endswith('s)') and 'queued again (retry' in s for s in said)


# -- the cascade under a rate limit ----------------------------------------------------------

def test_a_rate_limited_cascade_queues_itself_for_after_the_reset(tmp_path, monkeypatch):
    qdir = tmp_path / 'gate-queue'
    monkeypatch.setattr(gatelock, 'QUEUE_DIR', qdir)
    flag, lock = tmp_path / 'rerun', tmp_path / 'lock'
    reset = 1794709000.0

    def body():
        e = RuntimeError('API rate limit exceeded')
        e.reset = reset
        raise e
    monkeypatch.setattr(gqlmeter, 'limited', lambda e: True)
    out = []
    rc = A.run_locked(body, flag=flag, lock=lock, out=out.append, env={})
    assert rc == A.EXIT_RATELIMIT and flag.exists()
    left = reqs(qdir)
    assert [r['argv'][1:] for r in left] == [['--cascade', '--if-flagged']]
    assert left[0]['after'] == reset + A.RERUN_SLACK
    assert 'queued again for swarm-promoted' in out[-1]


# -- the Merging place records each promote result ---------------------------------------------

from test_stagingplace import F, G, H, card, ok, place  # noqa: E402


@pytest.fixture
def two_tests(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


def test_a_holding_pass_records_its_time_and_note(two_tests):
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(lag='ptw.example (00000000)'), []
    place(g, f, out, now=1234).run({board.STAGING: [card(5)]})
    assert S.last_result(5) == (1234, out[-1][:200]) and 'serve' in S.last_result(5)[1]
    assert S.last_result(6) == (None, None)


def test_a_pass_that_hits_a_rate_limit_records_no_result(two_tests):
    """Class 3: no promote result is written for a pass that did not finish."""
    g, f, out = G(), F(), []
    place(g, f, out, now=1000).run({board.STAGING: [card(5)]})
    assert S.last_result(5)[0] == 1000

    def limited(*a, **k):
        raise gqlmeter.RateLimited('API rate limit exceeded', reset=9999)
    g['place_runs'] = limited
    g['fetch'] = limited
    g['place_rest_files'] = limited  # tangentswarm #520: the REST read of the files is limited too
    with pytest.raises(gqlmeter.RateLimited):  # up to the cascade: it queues itself for the reset
        place(g, f, out, now=5000).run({board.STAGING: [card(5)]})
    assert S.last_result(5)[0] == 1000


def test_a_tests_read_error_holds_but_is_no_promote_result(two_tests):
    """Class 3: a pass that could not read the test runs holds the place, but the stall
    clock runs on: the note says why, the time of the last result stays."""
    g, f, out = G(), F(), []
    place(g, f, out, now=1000).run({board.STAGING: [card(5)]})

    def broken(*a, **k):
        raise OSError('gh failed')
    g['place_runs'] = broken
    place(g, f, out, now=5000).run({board.STAGING: [card(5)]})
    at, note = S.last_result(5)
    assert at == 1000 and 'tests not read: OSError: gh failed' in note


# -- the watchdog: a stall is counted from the last promote result -----------------------------

T0 = 1_000_000  # PROMOTE_GRACE is read in each test (it is a knob)

STALL_MATRIX = [
    # (name, Staging column, checked offset (s before now, in grace units) or None, alert)
    ('Staging empty', [], None, False),
    ('Staging full, checked by a recent pass', [5], 0.5, False),
    ('Staging full, last pass is old', [5], 1.5, True),
    ('Staging full, never checked by a pass', [5], None, True),
]


@pytest.mark.parametrize('name,staging,checked,alert', STALL_MATRIX, ids=[r[0] for r in STALL_MATRIX])
def test_the_stall_clock_restarts_at_each_promote_pass(name, staging, checked, alert):
    g = WD.PROMOTE_GRACE
    since = {n: T0 - 10 * g for n in staging}  # long in Staging
    seen = {n: T0 - checked * g for n in staging} if checked is not None else {}
    text, _ = WD.promote_stall(0, staging, {}, since, T0, seen=seen)
    assert bool(text) == alert
    if alert and checked is not None:
        assert f'last promote pass {int(checked * g // 60)} min ago' in text


class Rig:
    def __init__(self, result):
        self.alerts, self.incidents = [], []
        self.w = WD.Watchdog(g={'gql': None}, alert=lambda text, key, st=None: self.alerts.append((text, key)) or True,
                             incident=lambda key, title, text: self.incidents.append(title),
                             st=type('St', (), {})(), panes=object(), place_result=result)


@pytest.fixture
def staged(monkeypatch):
    """The watchdog's board read: the Staging column of Project 4 holds the given PRs."""
    from tangentswarm import boardcache
    box = {'staging': []}
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: [({'n': n}, {'number': n}) for n in box['staging']])
    monkeypatch.setattr(boardcache, 'col', lambda it: board.STAGING)
    return box


WATCH_MATRIX = [
    # (name, Staging column, place record changed (offset from T0 in limit units) or None, alert)
    # tangentswarm #477: the clock of a PR that the place holds starts at the last change of
    # its record, and the limit is the step's limit (stagingplace.TIMEOUT) plus the grace
    ('Staging empty', [], None, False),
    ('place record changed recently', [5], 0.5, False),
    ('place record unchanged past the step limit', [5], 0, True),
    ('the place does not hold it (lost)', [5], None, True),
]


def served_rec(changed):
    return {'pr': 5, 'head': 'a' * 40, 'step': 'served', 'checked': changed, 'changed': changed,
            'note': 'place: #5 waits for staging to serve aaaaaaaa'}


@pytest.mark.parametrize('name,staging,changed,alert', WATCH_MATRIX, ids=[r[0] for r in WATCH_MATRIX])
def test_the_watchdog_wakes_the_owner_bot_only_without_a_promote_result(staged, name, staging, changed, alert):
    g = WD.PROMOTE_GRACE
    lim = S.TIMEOUT + g
    staged['staging'] = staging
    when = None if changed is None else int(T0 + changed * lim)
    r = Rig(lambda n: served_rec(when) if when is not None else None)
    r.w.promote_pass({}, T0)  # the first look starts each PR's clock
    r.w.promote_pass({}, T0 + lim)
    assert bool(r.alerts) == alert
    if alert:
        text, key = r.alerts[0]
        assert 'promote stalled' in text and '#5' in text
        assert key == ('promote-stall:5' if when is None else f'promote-stall:5@{int(when)}')
        if when is not None:
            assert 'waits for the staging deploy' in text and 'redeploy staging' in text


def test_a_second_stall_of_the_same_pr_gets_a_new_alert(staged):
    """Class 5: the alert key carries the start of the stall clock, so a PR whose place record
    changed and that stalls again later is alerted again (alerts.alert sends once per key)."""
    lim = S.TIMEOUT + WD.PROMOTE_GRACE
    staged['staging'] = [5]
    at = {'t': T0}
    r = Rig(lambda n: served_rec(at['t']))
    r.w.promote_pass({}, T0)
    r.w.promote_pass({}, T0 + lim)
    at['t'] = T0 + 2 * lim  # the place record changed
    r.w.promote_pass({}, T0 + 2 * lim + 1)  # not stalled now
    r.w.promote_pass({}, T0 + 3 * lim)
    keys = [k for _, k in r.alerts]
    assert keys == [f'promote-stall:5@{T0}', f'promote-stall:5@{T0 + 2 * lim}']


def test_no_watchdog_thread_when_swarm_watch_is_off(monkeypatch):
    """SWARM_WATCH off: the daemon starts no watchdog, so nothing alerts (and nothing else
    of this change depends on it: the drain requeue runs either way)."""
    started = []
    from tangentswarm import watchdog
    monkeypatch.setattr(watchdog, 'start_thread', lambda p: started.append(p))
    monkeypatch.setattr(P, 'WATCH', False)
    monkeypatch.setattr(P, 'start_spool_thread', lambda p: None)

    class Stop(Exception):
        pass

    def once(retry=False):
        raise Stop()
    p = type('Pr', (), {'once': staticmethod(once), 'dry': True})()
    with pytest.raises(Stop):
        monkeypatch.setattr(P, 'limit_pause', lambda e: (_ for _ in ()).throw(Stop()))
        P.run(p, poll=1, sleep=lambda s: None)
    assert started == []


# -- the cascade's place pass: a rate limit or a busy lock is not "skipped" --------------------

PLACE_ERRORS = [
    # (name, error, raised to run_locked)
    # (built in the test: test_gatelock reloads gatelock, which makes a new Busy class)
    ('a rate limit', lambda: gqlmeter.RateLimited('API rate limit exceeded', reset=9999), True),
    ('a busy lock', lambda: A.gatelock.Busy('hr-gate pid 1'), True),
    ('any other error: skipped, the cascade goes on', lambda: OSError('disk full'), False),
]


@pytest.mark.parametrize('name,make,raised', PLACE_ERRORS, ids=[r[0] for r in PLACE_ERRORS])
def test_the_place_pass_passes_a_tempfail_up(monkeypatch, name, make, raised):
    err = make()

    def run(self, cols, active=None):
        raise err
    monkeypatch.setattr(S.Place, '__init__', lambda self, *a, **k: None)
    monkeypatch.setattr(S.Place, 'run', run)
    monkeypatch.setattr(P, 'read_columns', lambda gql, **k: {})
    monkeypatch.setattr(board, 'active_fast_track', lambda: None)
    c = A.Cascade.__new__(A.Cascade)
    out = []
    c.out, c.dry, c.g, c.f = out.append, False, {'gql': None}, None
    if raised:
        with pytest.raises(type(err)):
            c.place()
        assert 'the cascade runs again' in out[-1]
    else:
        assert c.place() == {} and out[-1].startswith('place: skipped: OSError')


def test_a_rate_limit_in_the_place_keeps_the_rerun_and_queues_it(tmp_path, monkeypatch):
    """Class 3: before #443 the cascade said "place: skipped" and ended 0: the flag was gone
    and nothing ran the place again until the backstop."""
    qdir = tmp_path / 'gate-queue'
    monkeypatch.setattr(gatelock, 'QUEUE_DIR', qdir)
    monkeypatch.setattr(S.Place, '__init__', lambda self, *a, **k: None)
    monkeypatch.setattr(S.Place, 'run', lambda self, cols, active=None: (_ for _ in ()).throw(
        gqlmeter.RateLimited('API rate limit exceeded', reset=9999.0)))
    monkeypatch.setattr(P, 'read_columns', lambda gql, **k: {})
    monkeypatch.setattr(board, 'active_fast_track', lambda: None)
    c = A.Cascade.__new__(A.Cascade)
    c.out, c.dry, c.g, c.f = (lambda line: None), False, {'gql': None}, None
    flag = tmp_path / 'rerun'
    rc = A.run_locked(c.place, flag=flag, lock=tmp_path / 'lock', out=lambda line: None, env={})
    assert rc == A.EXIT_RATELIMIT and flag.exists()
    assert [r['after'] for r in reqs(qdir)] == [9999.0 + A.RERUN_SLACK]
