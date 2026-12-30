"""tangentswarm #520 (platform #913): a PR that enters the Merging place during a GitHub rate
limit does not wait for the reset with no record.

  - the place reads the entry and the tests step by REST when GraphQL is limited (rest_pr,
    rest_files), so the tests of the PR start at once;
  - a pass that the limit stops saves its progress and is kept on disk (limitq), keyed by repo
    and PR; a pass that ran to its end clears it;
  - the daemon (Promoter.limit_work) runs a kept pass as soon as GitHub shows points, queues
    a place-only pass while the limit is on, drains the gate queue in its pause, and queues
    the kept passes again at its start.

STATE_MATRIX (rule #243). Axes:
  - Staging: empty, or full (one PR: the place holds one at most, its cap);
  - Auto Review: empty, or one PR that waits for the place, unlabeled or `human-review`;
  - the PRs at the head of Ready: none, unlabeled, human-review, and both mixed orders;
  - Human Review: empty, partly full (1), full (3: no cap since #210);
  - the limit: none, GraphQL only (REST works), GraphQL and REST.
Project 4 only: Project 6 has no Merging place (boardflow never builds a Place), so the changed
code cannot run for it. The changed code reads no feature flag: SWARM_WATCH and
SWARM_PRESTAGING do not change a cell (the place fakes its pre-staging push here).
No knob is assumed: the limitq and gqlmeter values are read from the modules or set here.
"""
import itertools
import json
import subprocess
import threading
import time

import pytest

from tangentswarm import advance as A
from tangentswarm import board, cascadegate, gatelock, gqlmeter, limitq, promoted as P
from tangentswarm import stagingplace as S

from pairwise import pairs
from test_stagingplace import F, G, H, card, ok, place, wait

P4, P6 = 'tangentcode/platform', 'tangentcode/tangentswarm'
HR, ST, RD, AR = board.HUMAN_REVIEW, board.STAGING, board.READY, board.AUTO_REVIEW
T0 = 1_000_000
RESET = T0 + 1500


@pytest.fixture(autouse=True)
def fixed(monkeypatch):
    """Two test workflows, and no `gh api rate_limit` read in a test."""
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))
    monkeypatch.setattr(gqlmeter, 'reset_time', lambda *a, **k: None)


MOVES = []


@pytest.fixture(autouse=True)
def moves(monkeypatch):
    """Every card move of a test."""
    MOVES.clear()
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, **k: MOVES.append((item, col)))


def limit(reset=RESET):
    return gqlmeter.RateLimited('GraphQL: API rate limit already exceeded', reset=reset)


def raises_limit(*a, **k):
    raise limit()


def entries():
    return {limitq.key(e['repo'], e['pr']): e for e in limitq.pending(T0)}


# -- limitq: the durable queue ---------------------------------------------------------------

def test_a_note_is_on_disk_and_due_after_the_reset_plus_the_slack():
    rec = limitq.note(P4, 913, H, limit(), now=T0)
    assert rec['retry_at'] == RESET + limitq.SLACK and rec['at'] == T0 and rec['tries'] == 1
    assert json.loads(limitq.PATH.read_text())[f'{P4}#913']['head'] == H  # a restart reads it
    assert limitq.due(RESET + limitq.SLACK - 1) == []
    assert [e['pr'] for e in limitq.due(RESET + limitq.SLACK)] == [913]


def test_a_limit_with_no_known_reset_is_due_after_the_secondary_wait():
    rec = limitq.note(P4, 913, H, gqlmeter.RateLimited('secondary rate limit'), now=T0)
    assert rec['retry_at'] == T0 + gqlmeter.SECONDARY_WAIT + limitq.SLACK


def test_the_same_number_in_two_repos_does_not_collide():
    """Class 4: the key has the repo. done() of one repo keeps the other repo's entry."""
    limitq.note(P4, 520, H, limit(), now=T0)
    limitq.note(P6, 520, 'b' * 40, limit(), now=T0)
    assert set(entries()) == {f'{P4}#520', f'{P6}#520'}
    assert [e['repo'] for e in limitq.done(P4, now=T0)] == [P4]
    assert set(entries()) == {f'{P6}#520'}


def test_a_duplicate_or_late_note_keeps_one_entry_and_the_later_retry_time():
    """Class 5: the same skip noted twice is one entry (first time kept). A late note with an
    older reset never pulls the retry time back."""
    limitq.note(P4, 913, H, limit(RESET), now=T0)
    limitq.defer(RESET + 900, now=T0 + 1)  # GitHub named a later reset
    rec = limitq.note(P4, 913, H, limit(RESET), now=T0 + 2)  # the older event comes in late
    assert len(entries()) == 1 and rec['at'] == T0 and rec['tries'] == 2
    assert rec['retry_at'] == RESET + 900
    assert limitq.defer(T0, now=T0 + 3) == 1 and entries()[f'{P4}#913']['retry_at'] == RESET + 900


def test_two_writers_at_once_lose_no_entry():
    """Class 2: every read-modify-write holds the flock. Without it, two writers that read the
    same file would each write back only their own entry."""
    def write(base):
        for n in range(base, base + 25):
            limitq.note(P4, n, H, limit(), now=T0)
    ts = [threading.Thread(target=write, args=(b,)) for b in (100, 200, 300, 400)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert len(entries()) == 100


def test_an_entry_is_given_up_after_max_age(monkeypatch):
    monkeypatch.setattr(limitq, 'MAX_AGE', 500)
    limitq.note(P4, 913, H, limit(), now=T0)
    assert len(limitq.pending(T0 + 500)) == 1
    assert limitq.pending(T0 + 501) == []
    limitq.note(P4, 914, H, limit(T0 + 2000), now=T0 + 501)  # a write drops the old entry
    assert list(json.loads(limitq.PATH.read_text())) == [f'{P4}#914']


def test_graphql_left_reads_the_rest_quota_and_never_raises():
    def run(left):
        return lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps(
            {'resources': {'graphql': {'remaining': left, 'reset': RESET}}}))
    assert gqlmeter.graphql_left(run=run(0)) == (0, float(RESET))
    assert gqlmeter.graphql_left(run=run(4000)) == (4000, float(RESET))
    assert gqlmeter.graphql_left(run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, '')) == (None, None)

    def broken(argv, **kw):
        raise OSError('no gh')
    assert gqlmeter.graphql_left(run=broken) == (None, None)


# -- the REST reads ----------------------------------------------------------------------------

def sh_fake(monkeypatch, rc, stdout='', stderr=''):
    calls = []

    def sh(*a, **k):
        calls.append(a)
        return subprocess.CompletedProcess(a, rc, stdout, stderr)
    monkeypatch.setattr(S.proc, 'sh', sh)
    return calls


def test_rest_pr_gives_the_fields_of_the_graphql_read(monkeypatch):
    calls = sh_fake(monkeypatch, 0, json.dumps({'number': 913, 'state': 'open', 'draft': False, 'body': 'Closes #1', 'user': {'login': 'dependabot[bot]'},
                                                'head': {'sha': H, 'ref': 'fix-it'}}))
    pr = S.rest_pr(P4, 913)
    assert pr == dict(number=913, state='OPEN', headRefOid=H, headRefName='fix-it', isDraft=False, body='Closes #1',
                      author={'login': 'dependabot[bot]'})  # tangentswarm #576: the author too
    assert calls[0][:3] == ('gh', 'api', f'repos/{P4}/pulls/913')
    from tangentswarm import readymerge
    assert readymerge.closing_problem(pr) is None  # REST cannot tell: the gate step decides


def test_rest_files_gives_every_path_and_the_old_name_of_a_rename(monkeypatch):
    calls = sh_fake(monkeypatch, 0, 'web/a.ts\nrs/new.rs\nrs/old.rs\n')
    assert S.rest_files(P4, 913) == ['web/a.ts', 'rs/new.rs', 'rs/old.rs']
    assert calls[0][2] == f'repos/{P4}/pulls/913/files?per_page=100' and '--paginate' in calls[0]


def test_a_limited_rest_read_is_a_rate_limit_and_another_failure_is_not(monkeypatch):
    sh_fake(monkeypatch, 1, stderr='gh: API rate limit exceeded for installation ID 1 (HTTP 403)')
    with pytest.raises(gqlmeter.RateLimited):
        S.rest_files(P4, 913)
    sh_fake(monkeypatch, 1, stderr='gh: Not Found (HTTP 404)')
    with pytest.raises(RuntimeError) as e:
        S.rest_pr(P4, 913)
    assert not gqlmeter.limited(e.value)


# -- the state matrix of the place under a limit --------------------------------------------

STAGING = {'empty': [], 'full': [5]}
AUTO = {'empty': None, 'unlabeled': (), 'human-review': ('human-review',)}
READY = {'none': [], 'unlabeled': [()], 'human-review': [('human-review',)],
         'unlabeled, human-review': [(), ('human-review',)],
         'human-review, unlabeled': [('human-review',), ()]}
HUMAN = {'empty': 0, 'partly': 1, 'full': 3}
LIMIT = ('none', 'graphql', 'graphql and rest')

# The Staging PR hides Auto Review and Ready, so 'full' has cells of its own. Which PR enters (Auto
# Review with Ready) meets each limit.
STATE_MATRIX = ([('empty', auto, ready, human, lim) for (auto, ready), human, lim in
                 pairs(itertools.product(AUTO, READY), HUMAN, LIMIT)]
                + [('full', *cell) for cell in pairs(AUTO, READY, HUMAN, LIMIT)])


def world(staging, auto, ready, human, lim):
    """(cols, g, f): the board of one cell and the fakes of its limit."""
    cols = {ST: [card(n) for n in STAGING[staging]],
            AR: [card(9, labels=AUTO[auto])] if AUTO[auto] is not None else [],
            RD: [card(20 + i, head='d' * 40, labels=labels) for i, labels in enumerate(READY[ready])],
            HR: [card(100 + k, head='e' * 40) for k in range(HUMAN[human])]}
    g, f = G(), F()
    g['place_released'] = lambda p: ''
    g['place_rest_pr'] = lambda repo, n: dict(number=n, headRefOid=H, headRefName=f'b{n}')
    g['place_rest_files'] = lambda repo, n: ['web/x.ts']
    if lim != 'none':
        g['fetch'] = raises_limit
    if lim == 'graphql and rest':
        g['place_rest_pr'] = raises_limit
        g['place_rest_files'] = raises_limit
    S.save({'waiting': wait(*cols[AR]), 'current': None})
    return cols, g, f


def enters(staging, auto, ready):
    """The PR that the place works on in this cell: the Staging PR, else the admitted PR."""
    if STAGING[staging]:
        return 5
    if AUTO[auto] is None:
        return None
    blocked = AUTO[auto] == () and any(labels == () for labels in READY[ready])
    return None if blocked else 9


@pytest.mark.parametrize('staging,auto,ready,human,lim', STATE_MATRIX)
def test_the_place_under_a_rate_limit(staging, auto, ready, human, lim):
    cols, g, f = world(staging, auto, ready, human, lim)
    out, n = [], enters(staging, auto, ready)
    pl = place(g, f, out, now=T0)
    if n is None:  # nothing to work on: no read, so no limit is met
        assert pl.run(cols) == [] and entries() == {} and g.dispatched == [] and MOVES == []
        return
    if lim == 'graphql and rest':
        with pytest.raises(gqlmeter.RateLimited):
            pl.run(cols)
        # kept on disk for this PR, due at the reset; its progress is saved; no test started
        assert list(entries()) == [f'{P4}#{n}']
        assert entries()[f'{P4}#{n}']['retry_at'] == RESET + limitq.SLACK
        assert S.load()['current']['pr'] == n and S.load()['current']['step'] == 'tests'
        assert g.dispatched == []
        if n == 9:  # the card did enter: the record of the entry survives the stopped pass
            assert MOVES == [('I9', ST)]
            assert '9' not in S.load()['waiting']
        return
    moved = pl.run(cols)
    assert moved == ([(9, ST)] if n == 9 else [])
    assert MOVES == ([('I9', ST)] if n == 9 else [])
    # the tests start in the same pass, with or without GraphQL
    assert g.dispatched == [(f'b{n}', ['rs.yml', 'mna.yml'])]
    assert entries() == {}
    by_rest = [line for line in out if 'by REST' in line]
    assert bool(by_rest) == (lim == 'graphql')
    assert S.load()['current']['pr'] == n and S.load()['current']['dispatched']


def test_the_matrix_reaches_every_kind_of_cell():
    kinds = {(enters(s, a, r), lim) for s, a, r, _, lim in STATE_MATRIX}
    assert kinds == set(itertools.product((None, 5, 9), LIMIT))


def test_a_pr_with_no_branch_on_its_card_gets_it_by_rest_for_the_tests():
    """gh pr view is GraphQL: during the limit the branch comes from the REST read."""
    cols, g, f = world('full', 'empty', 'none', 'empty', 'graphql')
    cols[ST] = [dict(card(5), branch='')]
    g['place_branch'] = lambda p: ''
    place(g, f, [], now=T0).run(cols)
    assert g.dispatched == [('b5', ['rs.yml', 'mna.yml'])]


def test_a_head_that_moved_is_seen_by_rest_at_the_entry():
    """Class 1: the head is read again just before the entry, by REST during the limit."""
    cols, g, f = world('empty', 'human-review', 'none', 'empty', 'graphql')
    g['place_rest_pr'] = lambda repo, n: dict(number=n, headRefOid='f' * 40, headRefName='b9')
    out = []
    assert place(g, f, out, now=T0).run(cols) == []
    assert g.moves == [] and any('head moved' in line for line in out)
    assert '9' not in S.load()['waiting']


def test_a_limit_in_the_gate_step_keeps_the_progress_and_the_next_pass_clears_the_entry():
    """Class 3: the entry is dropped by the outcome (a pass that ran to its end), never by the
    attempt. The steps that passed are saved, so staging is not pushed twice."""
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(), []
    calls = {'n': 0}
    real = g['fetch']

    def fetch(n, refresh=False):
        calls['n'] += 1
        if refresh:  # the gate step's read
            raise limit()
        return real(n)
    g['fetch'] = fetch
    cols = {ST: [card(5)]}
    with pytest.raises(gqlmeter.RateLimited):
        place(g, f, out, now=T0).run(cols)
    assert S.load()['current']['step'] == 'gate' and len(f.merged) == 1
    assert entries()[f'{P4}#5']['tries'] == 1
    with pytest.raises(gqlmeter.RateLimited):  # the retry meets the limit again: still kept
        place(g, f, out, now=T0 + 10).run(cols)
    assert entries()[f'{P4}#5']['tries'] == 2 and entries()[f'{P4}#5']['at'] == T0
    assert len(f.merged) == 1  # no second push to staging
    g['fetch'] = real
    assert place(g, f, out, now=T0 + 20).run(cols) == [(5, board.READY)]
    assert entries() == {}
    assert any('got the pass that a rate limit skipped 20s ago' in line for line in out)


def test_a_dry_run_keeps_nothing_and_clears_nothing():
    limitq.note(P4, 5, H, limit(), now=T0)
    g, f = G(), F()
    g['fetch'] = raises_limit
    g['place_rest_files'] = raises_limit
    g.setdefault('place_prestage', f.prestage)
    with pytest.raises(gqlmeter.RateLimited):
        S.Place(g, f, dry_run=True, out=lambda line: None, now=lambda: T0).run({ST: [card(7)]})
    assert list(entries()) == [f'{P4}#5'] and S.load()['current'] is None
    g2 = G()
    g2.setdefault('place_prestage', f.prestage)
    S.Place(g2, f, dry_run=True, out=lambda line: None, now=lambda: T0).run({})
    assert list(entries()) == [f'{P4}#5']


def test_a_place_of_another_repo_does_not_clear_this_repos_entry():
    """Class 4: done() is by repo."""
    limitq.note(P4, 5, H, limit(), now=T0)
    g, f = G(), F()
    g.setdefault('place_prestage', f.prestage)
    S.Place(g, f, out=lambda line: None, now=lambda: T0, repo=P6).run({})
    assert list(entries()) == [f'{P4}#5']


# -- the cascade: a limited board read, and the place-only pass ----------------------------

def cascade(monkeypatch, read):
    monkeypatch.setattr(P, 'read_columns', read)
    monkeypatch.setattr(board, 'active_fast_track', lambda: None)
    c = A.Cascade.__new__(A.Cascade)
    out = []
    c.out, c.dry, c.g, c.f = out.append, False, {'gql': None}, None
    return c, out


def test_a_board_read_that_the_limit_stops_is_kept_as_the_pass_itself(monkeypatch):
    c, out = cascade(monkeypatch, raises_limit)
    with pytest.raises(gqlmeter.RateLimited):
        c.place()
    assert list(limitq.pending()) and limitq.pending()[0]['pr'] == 0 and limitq.pending()[0]['repo'] == A.REPO
    assert limitq.name(limitq.pending()[0]) == f'the place pass of {A.REPO}'
    assert 'kept in the skipped-promote queue' in out[-1]


def test_a_dry_cascade_and_another_error_keep_nothing(monkeypatch):
    c, _ = cascade(monkeypatch, raises_limit)
    c.dry = True
    with pytest.raises(gqlmeter.RateLimited):
        c.place()

    def broken(*a, **k):
        raise OSError('disk full')
    c2, _ = cascade(monkeypatch, broken)
    with pytest.raises(OSError):
        c2.place()
    assert limitq.pending() == []


def test_swarm_advance_place_runs_only_the_place_under_the_lock(monkeypatch):
    ran, locks = [], []

    class Lock:
        def __init__(self, name):
            locks.append(name)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(A.gatelock, 'gate_lock', Lock)
    monkeypatch.setattr(A, 'watchdog', lambda budget=None: None)
    monkeypatch.setattr(A.Cascade, '__init__', lambda self, **kw: ran.append(('init', kw.get('dry_run'))))
    monkeypatch.setattr(A.Cascade, 'place', lambda self: ran.append('place'))
    monkeypatch.setattr(A.Cascade, '_run', lambda self, t0: ran.append('cascade'))
    assert A._main(['--place']) == 0
    assert ran == [('init', False), 'place'] and locks == ['swarm-advance --place']
    assert A._main(['--place', '--dry-run']) == 0
    assert ran[2:] == [('init', True), 'place'] and len(locks) == 1  # a dry run takes no lock


def test_a_place_pass_that_meets_the_limit_or_a_busy_lock_stays_a_place_pass(monkeypatch, capsys):
    """The limit: exit 75 and no cascade request (the pass is in limitq). A busy lock: the
    request that is queued again is `--place`, not a plain step."""
    monkeypatch.setattr(A, 'watchdog', lambda budget=None: None)
    monkeypatch.setattr(A, 'place_pass', raises_limit)
    monkeypatch.setattr(A.gatelock, 'gate_lock', lambda name: P._null())
    assert A._main(['--place']) == A.EXIT_RATELIMIT
    assert gatelock.queued() == [] and 'limitq' in capsys.readouterr().err

    def busy(name):
        raise A.gatelock.Busy('hr-gate pid 1')
    monkeypatch.setattr(A.gatelock, 'gate_lock', busy)
    assert A._main(['--place']) == gatelock.EXIT_BUSY
    assert [r['argv'][1:] for _, r in gatelock.queued()] == [['--place']]


# -- the daemon: limit_work ------------------------------------------------------------------

def promoter():
    p = P.Promoter(g={})
    p.ended = []
    p.end_pause = lambda: p.ended.append(1)
    return p


def queue_args(now=None):
    return [r['argv'][1:] for _, r in gatelock.queued(now=now)]


def probe_of(left, reset=None, calls=None):
    def probe():
        if calls is not None:
            calls.append(1)
        return left, reset
    return probe


FAR = RESET  # a retry time far ahead of T0 (more than SECONDARY_WAIT)
LIMIT_WORK = [
    # (name, entry reset or None, look at, probe (left, reset), paused, place holds,
    #  result, queued args, the entry's retry time after)
    ('due, points are back: the cascade runs now', RESET, RESET + limitq.SLACK, (4000, RESET + 3600), False, False,
     'retry', [['--cascade']], lambda now: now + gqlmeter.SECONDARY_WAIT),
    ('due, the quota read fails: the retry finds out', RESET, RESET + limitq.SLACK, (None, None), True, False,
     'retry', [['--cascade']], lambda now: now + gqlmeter.SECONDARY_WAIT),
    ('due by the clock, GitHub still shows 0: no cascade, wait for the new reset', RESET, RESET + limitq.SLACK,
     (0, RESET + 700), False, False, None, [], lambda now: RESET + 700 + limitq.SLACK),
    ('due, still 0, the place holds a PR: a place-only pass', RESET, RESET + limitq.SLACK, (0, RESET + 700), True, True,
     'place', [['--place']], lambda now: RESET + 700 + limitq.SLACK),
    ('not due, a long wait ahead, points are back early: the cascade runs now', RESET, T0 + 100, (4000, RESET), False,
     False, 'retry', [['--cascade']], lambda now: RESET + limitq.SLACK),
    ('not due, a long wait ahead, still 0, the place holds a PR: a place-only pass', RESET, T0 + 100, (0, RESET), False,
     True, 'place', [['--place']], lambda now: RESET + limitq.SLACK),
    ('not due, still 0, the place is empty: nothing', RESET, T0 + 100, (0, RESET), True, False,
     None, [], lambda now: RESET + limitq.SLACK),
    ('no entry, not paused: nothing, the place backstop is the normal path', None, T0 + 100, (0, RESET), False, True,
     None, [], None),
    ('no entry, the daemon is paused, the place holds a PR: a place-only pass', None, T0 + 100, (0, RESET), True, True,
     'place', [['--place']], None),
    ('no entry, the daemon is paused, the place is empty: nothing', None, T0 + 100, (0, RESET), True, False,
     None, [], None),
]


@pytest.mark.parametrize('name,reset,now,probe,paused,holds,result,queued,after', LIMIT_WORK,
                         ids=[r[0] for r in LIMIT_WORK])
def test_limit_work(name, reset, now, probe, paused, holds, result, queued, after):
    if reset:
        limitq.note(P4, 913, H, limit(reset), now=T0)
    if holds:
        S.save({'waiting': {}, 'current': {'pr': 913, 'head': H, 'step': 'tests'}})
    p = promoter()
    p.paused_until = now + 600 if paused else 0.0
    assert p.limit_work(now=now, probe=probe_of(*probe)) == result
    # a place-only pass is due now; a cascade is due at the end of its debounce window (#967)
    assert queue_args(now=now) == ([] if result == 'retry' else queued)
    assert queue_args(now=now + cascadegate.debounce()) == queued
    assert p.ended == ([1] if result == 'retry' else [])
    assert A.RERUN.exists() == (result == 'retry')
    if reset:  # class 3: the attempt drops nothing; only a pass that ran to its end does
        assert entries()[f'{P4}#913']['retry_at'] == after(now)
    else:
        assert entries() == {}


def test_a_cascade_that_waits_for_the_reset_does_not_hold_the_retry_back(tmp_path):
    """platform #913: `--cascade --if-flagged` waited in the gate queue for the reset + 60 s,
    and every later request for the same command was dropped as a duplicate."""
    limitq.note(P4, 913, H, limit(), now=T0)
    A.requeue_after(['--cascade', '--if-flagged'], RESET)
    p, now = promoter(), T0 + 100
    assert p.limit_work(now=now, probe=probe_of(4000, RESET)) == 'retry'
    assert queue_args(now=now) == []
    assert queue_args(now=now + cascadegate.debounce()) == [['--cascade']]  # its debounce window (#967)
    assert sorted(queue_args()) == [['--cascade'], ['--cascade', '--if-flagged']]


def test_the_quota_is_read_at_most_every_probe_every_before_the_retry_time(monkeypatch):
    monkeypatch.setattr(limitq, 'CHECK_EVERY', 5)
    monkeypatch.setattr(limitq, 'PROBE_EVERY', 60)
    limitq.note(P4, 913, H, limit(), now=T0)
    p, calls = promoter(), []
    for dt in range(0, 121):
        p.limit_work(now=T0 + dt, probe=probe_of(0, RESET, calls))
    assert len(calls) == 3  # at 0, 60 and 120 s; a look every CHECK_EVERY s reads the file only


def test_a_short_wait_is_not_probed_early(monkeypatch):
    """A secondary limit shows points while it is on: only the retry time ends that wait."""
    limitq.note(P4, 913, H, gqlmeter.RateLimited('secondary rate limit'), now=T0)
    p, calls = promoter(), []
    assert p.limit_work(now=T0 + 1, probe=probe_of(4000, RESET, calls)) is None
    assert calls == [] and queue_args() == []
    due = T0 + gqlmeter.SECONDARY_WAIT + limitq.SLACK
    assert p.limit_work(now=due, probe=probe_of(4000, RESET, calls)) == 'retry'


def test_a_retry_that_cannot_be_queued_leaves_the_entry_due(monkeypatch):
    """Class 3: the entry is deferred only after the cascade request was written."""
    limitq.note(P4, 913, H, limit(), now=T0)
    p, now = promoter(), RESET + limitq.SLACK

    def full(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(P.gatelock, 'enqueue', full)
    assert p.limit_work(now=now, probe=probe_of(4000, RESET)) is None
    assert [e['pr'] for e in limitq.due(now)] == [913] and p.ended == []


def test_a_place_only_pass_is_queued_once_per_place_every(monkeypatch):
    monkeypatch.setattr(limitq, 'CHECK_EVERY', 1)
    S.save({'waiting': {'9': {'head': H}}, 'current': None})  # a PR waits for the place
    p = promoter()
    p.paused_until = T0 + 10 * S.EVERY
    got = [p.limit_work(now=T0 + dt, probe=probe_of(0, RESET)) for dt in (0, 1, S.EVERY - 1, S.EVERY)]
    assert got == ['place', None, None, 'place']
    assert queue_args() == [['--place']]  # one request in the queue, not one per look


def test_a_dry_daemon_does_no_limit_work():
    limitq.note(P4, 913, H, limit(), now=T0)
    p = P.Promoter(g={}, dry_run=True)
    assert p.limit_work(now=RESET + 100, probe=probe_of(4000, RESET)) is None
    assert queue_args() == [] and p.requeue_skipped(now=RESET + 100) and queue_args() == []


# -- the daemon: a restart, the pause and its drain --------------------------------------------

def test_a_restart_queues_the_kept_promotes_again():
    """The record survives the restart (platform #913: the daemon was restarted one minute
    after the skipped pass, and nothing of it was left)."""
    limitq.note(P4, 913, H, limit(), now=T0)
    fresh = P.Promoter(g={})  # a new process: only the disk is left
    assert [e['pr'] for e in fresh.requeue_skipped(now=T0 + 60)] == [913]
    assert A.RERUN.exists()
    (_, req), = gatelock.queued()
    assert req['argv'][1:] == ['--cascade', '--if-flagged'] and req['after'] == RESET + limitq.SLACK
    assert len(entries()) == 1  # still kept: only a pass that ran to its end drops it


def test_a_restart_after_the_retry_time_queues_the_promote_for_now():
    limitq.note(P4, 913, H, limit(), now=T0)
    now = RESET + 500
    P.Promoter(g={}).requeue_skipped(now=now)
    assert queue_args(now=now) == [['--cascade', '--if-flagged']]


def test_a_restart_with_nothing_kept_queues_nothing():
    assert P.Promoter(g={}).requeue_skipped(now=T0) == []
    assert queue_args() == [] and not A.RERUN.exists()


class Stop(BaseException):  # not an Exception: run() keeps the daemon alive on those
    pass


def run_daemon(monkeypatch, p, sleeps):
    """P.run with no signal handler, no thread and a counted sleep; it ends on Stop."""
    monkeypatch.setattr(P.signal, 'signal', lambda *a: None)
    monkeypatch.setattr(P, 'start_spool_thread', lambda p: None)
    monkeypatch.setattr(P, 'WATCH', False)
    monkeypatch.setattr(P, 'tell_stalls', lambda: None)

    def sleep(s):
        sleeps.append(s)
    with pytest.raises(Stop):
        P.run(p, poll=3, sleep=sleep)


class Limited:
    """A promoter whose first pass meets the rate limit; the second pass ends the test."""
    dry = False

    def __init__(self, on_sleep=None):
        self.passes, self.drains, self.started = 0, 0, []
        self.paused_seen = []

    def requeue_skipped(self):
        self.started.append('requeue')

    def once(self, retry=False):
        self.passes += 1
        if self.passes > 1:
            raise Stop()
        raise limit(reset=None)

    def drain_due(self):
        self.drains += 1
        self.paused_seen.append(self.paused_until > 0)


def test_the_daemon_queues_the_kept_promotes_at_its_start_and_drains_in_the_pause(monkeypatch):
    p, sleeps = Limited(), []
    monkeypatch.setattr(P, 'limit_pause', lambda e: 7)
    run_daemon(monkeypatch, p, sleeps)
    assert p.started == ['requeue']
    assert p.drains == 7 and len(sleeps) == 7 and all(p.paused_seen)  # the whole pause, each second
    assert p.paused_until == 0.0  # the pause is over


def test_limit_over_ends_the_pause_at_once(monkeypatch):
    p, sleeps = Limited(), []
    monkeypatch.setattr(P, 'limit_pause', lambda e: 500)

    def drain_due():
        p.drains += 1
        if p.drains == 3:
            p.end_pause()  # limit_work saw points (it runs in the each-second thread)
    p.drain_due = drain_due
    run_daemon(monkeypatch, p, sleeps)
    assert len(sleeps) == 3 and p.passes == 2  # not 500 s: the next pass ran at once


def test_a_sigusr1_still_does_not_end_the_pause(monkeypatch):
    p, sleeps = Limited(), []
    monkeypatch.setattr(P, 'limit_pause', lambda e: 9)
    p.drain_due = lambda: p.poke()
    run_daemon(monkeypatch, p, sleeps)
    assert len(sleeps) == 9


def test_drain_due_runs_the_due_requests_under_the_lock_with_no_board_read(monkeypatch):
    p = P.Promoter(g={})
    monkeypatch.setattr(P, 'read_columns', lambda *a, **k: pytest.fail('no board read in the pause'))
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv[1:]) or 0)
    now = time.time()  # the drain itself reads the clock
    gatelock.enqueue(['/b/swarm-advance', '--place'], now=now)
    gatelock.enqueue(['/b/swarm-advance', '--cascade', '--if-flagged'], now=now, after=now + 10 ** 6)
    assert [a[1:] for a, _ in p.drain_due(now=now)] == [['--place']]
    assert ran == [['--place']] and queue_args() == [['--cascade', '--if-flagged']]  # not due: it waits
    gatelock.enqueue(['/b/swarm-advance', '--place'], now=now)
    assert p.drain_due(now=now + P.RETRY - 1) == []  # at most every RETRY s
    assert len(p.drain_due(now=now + P.RETRY)) == 1


def test_drain_due_leaves_the_requests_of_the_other_tools_for_after_the_pause(monkeypatch):
    """Class 3: hr-gate and pending-promote do not exit EXIT_BUSY on a rate limit, so a run
    during the limit would be a lost request. They stay queued, untouched."""
    p = P.Promoter(g={})
    ran = []
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or 1)
    now = time.time()
    gatelock.enqueue(['/b/hr-gate', '--apply', '5'], now=now)
    gatelock.enqueue(['/b/pending-promote', '--apply'], now=now)
    locks = []
    real_lock = gatelock.gate_lock
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: locks.append(name) or real_lock(name))
    assert p.drain_due(now=now) == [] and ran == [] and locks == []  # nothing of ours: no lock taken
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or gatelock.EXIT_BUSY)
    gatelock.enqueue(['/b/swarm-advance', '--place'], now=now)
    assert [a for a, _ in p.drain_due(now=now + P.RETRY)] == [['/b/swarm-advance', '--place']]
    assert ran == [['/b/swarm-advance', '--place']] and len(locks) == 1
    # the two other requests are untouched; the limited run is queued again, not lost
    assert sorted(a[0] for a in queue_full()) == ['/b/hr-gate', '/b/pending-promote', '/b/swarm-advance']


def queue_full():
    return [r['argv'] for _, r in gatelock.queued()]


def test_drain_due_with_a_busy_lock_keeps_the_request_and_does_not_raise(monkeypatch):
    p = P.Promoter(g={})
    gatelock.enqueue(['/b/swarm-advance', '--place'], now=T0)

    def busy(name):
        raise gatelock.Busy('swarm-advance --cascade pid 7')
    monkeypatch.setattr(P.gatelock, 'gate_lock', busy)
    assert p.drain_due(now=T0) == []
    assert queue_args() == [['--place']]
