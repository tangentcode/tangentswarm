"""tangentswarm #411: a rate-limited `swarm-advance --minbot` (rc=75) queues itself again for
after the reset. The gate queue removes a request before it runs it, so before this fix the
check was lost. The drain and the daemon leave a request with a not-before time until it is due.

State matrix (the cells this change can reach):
  board        Project 4 (platform, --minbot N) and Project 6 (--minbot N --repo R, --promote-board)
  outcome      rate limit with a known reset, with no known reset, another error, a pass, a dry run
  queue        empty, a request that is not due yet, a due request, a duplicate, a requeue during
               the drain (interleaving)
"""
import functools

import pytest

from tangentswarm import advance as A, boardflow, gatelock, gqlmeter

from test_promoted import G, HR, item, page

TS = 'tangentcode/tangentswarm'
RESET = 1_800_000_000.0
NOW = RESET - 600


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(gatelock, 'QUEUE_DIR', tmp_path / 'queue')
    monkeypatch.setattr(A, 'requeue_after', functools.partial(A.requeue_after, now=lambda: NOW))
    monkeypatch.setattr(gqlmeter, 'reset_time', lambda: None)  # no gh call for a text error
    return tmp_path / 'queue'


def raiser(e):
    def go(*a, **k):
        if e is not None:
            raise e
        return 0
    return go


class Adv:
    def __init__(self, e, dry_run=False):
        self.minbot_one = raiser(e)
        self.step = raiser(e)


def limited(reset=RESET):
    return gqlmeter.RateLimited('GraphQL rate limit', reset=reset)


# (name, argv, error, want rc, want queued argv tail or None, want after)
STATE_MATRIX = [
    ('p4 minbot rate limit', ['--minbot', '646'], limited(), 75, ['--minbot', '646'], RESET + A.RERUN_SLACK),
    ('p4 minbot rate limit, reset unknown', ['--minbot', '646'], limited(None), 75, ['--minbot', '646'],
     NOW + 3600 + A.RERUN_SLACK),
    ('p4 minbot rate limit as error text', ['--minbot', '646'],
     RuntimeError('minbot project status failed: API rate limit exceeded for installation ID 1'), 75,
     ['--minbot', '646'], NOW + 3600 + A.RERUN_SLACK),
    ('p6 minbot rate limit', ['--minbot', '47', '--repo', TS], limited(), 75,
     ['--minbot', '47', '--repo', TS], RESET + A.RERUN_SLACK),
    ('p6 board pass rate limit', ['--promote-board', '6', '--board-pass'], limited(), 75,
     ['--promote-board', '6', '--board-pass'], RESET + A.RERUN_SLACK),
    ('p4 minbot other error', ['--minbot', '646'], RuntimeError('boom'), 2, None, None),
    ('p6 minbot other error', ['--minbot', '47', '--repo', TS], RuntimeError('boom'), 2, None, None),
    ('p4 minbot pass', ['--minbot', '646'], None, 0, None, None),
    ('p6 minbot pass', ['--minbot', '47', '--repo', TS], None, 0, None, None),
    ('p4 minbot dry run rate limit', ['--minbot', '646', '--dry-run'], limited(), 75, None, None),
    ('p6 minbot dry run rate limit', ['--minbot', '47', '--repo', TS, '--dry-run'], limited(), 75, None, None),
]


@pytest.mark.parametrize('name,argv,err,rc,tail,after', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_a_rate_limited_run_queues_itself_again_for_after_the_reset(queue, monkeypatch, name, argv, err, rc,
                                                                     tail, after):
    monkeypatch.setattr(A, 'Advance', lambda dry_run=False: Adv(err, dry_run))
    monkeypatch.setattr(boardflow, 'main', lambda a, adv: raiser(err)())
    assert A.main(argv) == rc
    got = gatelock.queued(queue)
    if tail is None:
        assert got == []
        return
    ((_, req),) = got
    assert req['argv'][0].endswith('/swarm-advance') and req['argv'][1:] == tail
    assert req['after'] == after
    assert gatelock.queued(queue, now=after - 1) == []  # not due before the reset
    assert len(gatelock.queued(queue, now=after)) == 1


def test_the_same_pr_in_two_repos_gets_two_requests(queue, monkeypatch):
    """Class 4: platform #47 and tangentswarm #47 are two requests, not one."""
    monkeypatch.setattr(A, 'Advance', lambda dry_run=False: Adv(limited()))
    monkeypatch.setattr(boardflow, 'main', lambda a, adv: raiser(limited())())
    assert A.main(['--minbot', '47']) == 75
    assert A.main(['--minbot', '47', '--repo', TS]) == 75
    assert sorted(r['argv'][1:] for _, r in gatelock.queued(queue)) == [['--minbot', '47'],
                                                                        ['--minbot', '47', '--repo', TS]]


def test_a_failed_requeue_says_so_and_records_nothing(queue, monkeypatch, capsys):
    """Class 3: the note says NOT queued again when the write fails; nothing is in the queue."""
    def broken(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(gatelock, 'enqueue', broken)
    monkeypatch.setattr(A, 'Advance', lambda dry_run=False: Adv(limited()))
    assert A.main(['--minbot', '646']) == 75
    assert 'NOT queued again (disk full)' in capsys.readouterr().err
    assert gatelock.queued(queue) == []


# -- the drain and the daemon ----------------------------------------------------------

DRAIN_MATRIX = [
    # (name, request's at, request's after, drain time, ran, left in the queue)
    ('due, no after', 100, None, 200, True, False),
    ('not due yet', 100, 1000, 200, False, True),
    ('due after a long wait: age counts from after', 100, 3000, 3100, True, False),
    ('stale even from after', 100, 1000, 1000 + 1801, False, False),
]


@pytest.mark.parametrize('name,at,after,now,ran,left', DRAIN_MATRIX, ids=[r[0] for r in DRAIN_MATRIX])
def test_the_drain_waits_for_a_not_before_time(tmp_path, name, at, after, now, ran, left):
    gatelock.enqueue(['/b/swarm-advance', '--minbot', '646'], qdir=tmp_path, now=at, after=after)
    did = []
    gatelock.drain(lambda argv: did.append(argv) or 0, lambda s: None, qdir=tmp_path, now=now, max_age=1800)
    assert bool(did) == ran
    assert bool(gatelock.queued(tmp_path)) == left


def test_a_requeue_during_the_drain_waits_for_its_time(tmp_path):
    """Class 1/5 (interleaving): the run queues itself again while the drain runs. The same
    drain does not run it twice; the next drain before the reset leaves it; after it runs it."""
    argv = ['/b/swarm-advance', '--minbot', '646']
    gatelock.enqueue(argv, qdir=tmp_path, now=100)
    runs = []

    def run(a):
        runs.append(a)
        if len(runs) == 1:  # the first run hits the rate limit and queues itself again
            gatelock.enqueue(a, qdir=tmp_path, now=150, after=1000)
            return 75
        return 0
    assert gatelock.drain(run, lambda s: None, qdir=tmp_path, now=200) == [(argv, 75)]
    assert gatelock.drain(run, lambda s: None, qdir=tmp_path, now=500) == []
    assert gatelock.drain(run, lambda s: None, qdir=tmp_path, now=1000) == [(argv, 0)]
    assert len(runs) == 2 and gatelock.queued(tmp_path) == []


def test_a_duplicate_request_keeps_the_one_already_queued(tmp_path):
    """Class 5: an event queues the same check again while the deferred one waits: one file."""
    argv = ['/b/swarm-advance', '--minbot', '646']
    gatelock.enqueue(argv, qdir=tmp_path, now=100, after=1000)
    gatelock.enqueue(argv, qdir=tmp_path, now=200)
    ((_, req),) = gatelock.queued(tmp_path)
    assert req['after'] == 1000


DAEMON_MATRIX = [
    # (name, after relative to now, want)
    ('queue empty', None, 'idle'),
    ('only a request that is not due', 600, 'idle'),
    ('a due request', -1, 'promoted'),
]


@pytest.mark.parametrize('name,after,want', DAEMON_MATRIX, ids=[r[0] for r in DAEMON_MATRIX])
def test_the_daemon_takes_the_lock_only_for_a_due_request(tmp_path, monkeypatch, name, after, want):
    from tangentswarm import promoted as P
    qdir = tmp_path / 'queue'
    monkeypatch.setattr(gatelock, 'QUEUE_DIR', qdir)
    g = G(tmp_path)
    g['gql'] = lambda q, **v: page(item(1, HR, 'a'))
    p = P.Promoter(g=g)
    monkeypatch.setattr(p, 'main_sha', lambda: None)
    ran = []
    monkeypatch.setattr(gatelock, 'gate_lock', lambda name: P._null())
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(argv) or 0)
    now = P.time.time()
    if after is not None:
        gatelock.enqueue(['/b/swarm-advance', '--minbot', '646'], qdir=qdir, now=now, after=now + after)
    assert p.once() == want
    assert bool(ran) == (want == 'promoted')
