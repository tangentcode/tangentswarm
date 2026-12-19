"""tangentswarm #709: swarm-promoted queues the cascade while revives or worker starts wait.

Only the cascade runs the revive queue and the held worker starts (slots.json 'queued' and
'unstarted'). With no webhook event nothing queued it, so 32 revives waited 9 hours. The
waiters backstop (promoted.waiters_due) queues it every WAITERS_EVERY s, from local files only,
through the same rerun flag and gate queue as every other cascade request.

State matrix (the cells this change can reach): the revive queue empty, one, several, only
backing off, mixed; the held starts empty and not empty; the last cascade recent and old; the
Staging place empty and holding a PR; old or broken slots.json records. The board columns
(Auto Review, Ready, Human Review, Final Review, Staging) are not read by this trigger, the
board (Project 4 or 6) is not read either (slots.json keys only), and it reads no feature flag.
"""
import json

import pytest

from tangentswarm import advance, gatelock, promoted as P, slots, stagingplace


@pytest.fixture(autouse=True)
def own_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(gatelock, 'QUEUE_DIR', tmp_path / 'queue')
    return tmp_path / 'queue'


@pytest.fixture
def enqueue(monkeypatch):
    """conftest stubs advance.queue_cascade (a daemon test's drain would run the real
    ~/bin/swarm-advance). Here it queues the same gate request; run_held is a fake."""
    def queue(qdir=None):
        gatelock.enqueue([str(P.BIN / 'swarm-advance'), '--cascade', '--if-flagged'], by='test', qdir=qdir)
        return 'queued for swarm-promoted'
    monkeypatch.setattr(advance, 'queue_cascade', queue)


@pytest.fixture
def every(monkeypatch):
    monkeypatch.setattr(P, 'WAITERS_EVERY', 120)
    return 120


def write_slots(queued=(), unstarted=(), raw=None):
    if raw is not None:
        slots.STATE.write_text(raw)
        return
    d = {'queued': {str(k): rec for k, rec in queued}, 'unstarted': {str(k): rec for k in unstarted
                                                                      for rec in [dict(branch=f'b{k}')]}}
    slots.STATE.write_text(json.dumps(d))


def fresh(n):
    return (n, dict(text=f'feedback {n}', why='held', at=1.0))


def backing(n, now):
    return (n, dict(text='x', refused=slots.QUEUE_REFUSALS, refused_at=now))


NOW = 100000.0

# (name, queued, unstarted, place, since last cascade (in WAITERS_EVERY units), expected reason)
STATE_MATRIX = [
    ('nothing waits', [], [], None, 2, None),
    ('one revive, old cascade', [fresh(5)], [], None, 2, '1 queued revive(s) wait for the cascade'),
    ('one revive, cascade at the interval', [fresh(5)], [], None, 1, '1 queued revive(s) wait for the cascade'),
    ('one revive, recent cascade', [fresh(5)], [], None, 0.5, None),
    ('several revives', [fresh(5), fresh(6), fresh(7)], [], None, 2, '3 queued revive(s) wait for the cascade'),
    ('only a revive that backs off', [backing(5, NOW)], [], None, 2, None),
    ('a backing-off and a fresh revive', [backing(5, NOW), fresh(6)], [], None, 2,
     '1 queued revive(s) wait for the cascade'),
    ('a held start only', [], [8], None, 2, '1 held worker start(s) wait for the cascade'),
    ('held start, recent cascade', [], [8], None, 0.5, None),
    ('revives and starts', [fresh(5), fresh(6)], [8], None, 2,
     '2 queued revive(s) and 1 held worker start(s) wait for the cascade'),
    ('the place holds a PR too', [fresh(5)], [], 'the Staging place holds #9 (step tests)', 2,
     'the Staging place holds #9 (step tests)'),
    ('legacy record that is not a dict', [(5, 'old text')], [], None, 2, None),
]


@pytest.mark.parametrize('name,queued,unstarted,place,since,want', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_waiters_matrix(monkeypatch, every, name, queued, unstarted, place, since, want):
    write_slots(queued, unstarted)
    monkeypatch.setattr(stagingplace, 'backstop', lambda: place)
    monkeypatch.setattr(stagingplace, 'EVERY', every)
    p = P.Promoter(g={})
    p.cascade_at = NOW - since * every
    assert p.cascade_due({}, False, now=NOW) == want


def test_a_broken_slots_file_queues_nothing(every):
    """Edge case 3 (legacy or broken state): an unreadable slots.json is no waiter."""
    write_slots(raw='{not json')
    assert P.waiters_due(now=NOW) is None
    write_slots(raw='[]')
    assert P.waiters_due(now=NOW) is None


def test_a_backed_off_revive_counts_again_when_its_wait_ends(every):
    write_slots([backing(5, NOW)])
    assert P.waiters_due(now=NOW) is None
    assert P.waiters_due(now=NOW + slots.QUEUE_RETRY) == '1 queued revive(s) wait for the cascade'


def quiet(p, monkeypatch):
    """A daemon with no event: main does not move, no deploy, no board work."""
    for name in ('board_passes', 'ready_sweeps', 'deploy_lag', 'deploy_pass', 'repo_deploy_pass', 'resync',
                 'clock_line'):
        monkeypatch.setattr(p, name, lambda *a, **k: None)
    monkeypatch.setattr(p, 'main_sha', lambda: None)
    monkeypatch.setattr(p, 'deploy_due', lambda *a, **k: None)
    monkeypatch.setattr(P, 'read_columns', lambda gql: {})
    monkeypatch.setattr(stagingplace, 'backstop', lambda: None)


def test_a_queued_revive_with_no_event_runs_a_cascade_within_the_interval(monkeypatch, every, enqueue):
    """The issue's test: a non-empty revive queue and no events. The polls of the daemon queue
    `swarm-advance --cascade --if-flagged` with the rerun flag, and the drain runs it under the
    gate lock, within WAITERS_EVERY s of the last cascade. Then not again before the interval."""
    write_slots([fresh(5)])
    p = P.Promoter(g={'gql': None})
    quiet(p, monkeypatch)
    clock = [NOW]
    monkeypatch.setattr(P.time, 'time', lambda: clock[0])
    p.cascade_at = NOW  # a cascade (an event) just ran
    ran = []
    locks = []

    class L:
        def __enter__(self):
            locks.append('lock')

        def __exit__(self, *a):
            locks.append('unlock')
    monkeypatch.setattr(gatelock, 'gate_lock', lambda name: L())
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append((clock[0], list(argv[1:]))) or 0)
    while clock[0] - NOW <= every + P.POLL:
        p.once()
        clock[0] += P.POLL
    assert len(ran) == 1, ran
    when, argv = ran[0]
    assert argv == ['--cascade', '--if-flagged']
    assert NOW + every <= when <= NOW + every + P.POLL
    assert locks == ['lock', 'unlock']
    assert advance.RERUN.exists() and '1 queued revive(s)' in advance.RERUN.read_text()


def test_nothing_waits_queues_no_cascade_and_no_lock(monkeypatch, every):
    """No waiter: the poll stays idle (no gate lock, no GitHub read beyond the cache)."""
    write_slots()
    p = P.Promoter(g={'gql': None})
    quiet(p, monkeypatch)
    monkeypatch.setattr(gatelock, 'gate_lock', lambda name: pytest.fail('no lock when nothing waits'))
    assert p.once() == 'idle'
    assert not advance.RERUN.exists()


def test_two_daemons_queue_one_gate_request(monkeypatch, every, own_queue, enqueue):
    """Edge case 4 (concurrent callers): two pollers that both see the waiters queue one gate
    request; the rerun flag makes one cascade run them."""
    write_slots([fresh(5)])
    a, b = P.Promoter(g={}), P.Promoter(g={})
    for p in (a, b):
        why = p.cascade_due({}, False, now=NOW)
        assert why
        p.queue_cascade(why, now=NOW)
    assert len(gatelock.queued(own_queue)) == 1
    assert advance.RERUN.exists()


def test_a_failed_queue_write_is_tried_again_at_the_next_poll(monkeypatch, every):
    """Edge case 1 (AGENTS.md class 3): when the gate request cannot be written, cascade_at is
    not moved, so the next poll queues it again; the same for a failed rerun flag write."""
    write_slots([fresh(5)])
    p = P.Promoter(g={})
    p.cascade_at = NOW - 2 * every
    before = p.cascade_at
    monkeypatch.setattr(advance, 'queue_cascade', lambda: 'NOT queued (disk full)')
    p.queue_cascade(p.cascade_due({}, False, now=NOW), now=NOW)
    assert p.cascade_at == before
    assert p.cascade_due({}, False, now=NOW + P.POLL) == '1 queued revive(s) wait for the cascade'

    def boom(**k):
        raise OSError('read-only')
    monkeypatch.setattr(advance, 'flag_rerun', boom)
    p.queue_cascade('x', now=NOW + P.POLL)
    assert p.cascade_at == before
