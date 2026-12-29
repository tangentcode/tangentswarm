"""tangentswarm #709: swarm-promoted queues the cascade while revives or worker starts wait.

Only the cascade runs the revive queue and the held worker starts (slots.json 'queued' and
'unstarted'). With no webhook event nothing queued it, so 32 revives waited 9 hours. The
waiters backstop (promoted.waiters_due) queues it every WAITERS_EVERY s, from local files only,
through the same rerun flag and gate queue as every other cascade request.

State matrix (the cells this change can reach): the revive queue empty, one, several, only
backing off, mixed; the held starts empty and not empty; the last cascade recent and old; the
Merging place empty and holding a PR; old or broken slots.json records. The board columns
(Auto Review, Ready, Human Review, Final Review, Staging) are not read by this trigger, the
board (Project 4 or 6) is not read either (slots.json keys only), and it reads no feature flag.

tangentswarm #994 adds the refused new-work starts (slots.json 'refused'): a record or none, with
and without capacity now, the last cascade recent and old, the place empty and holding a PR. The
signal step that writes the record is tested with Backlog empty, partly startable and full.
"""
import json

import pytest

from tangentswarm import advance, board, gatelock, promoted as P, slots, stagingplace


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
    ('the place holds a PR too', [fresh(5)], [], 'the Merging place holds #9 (step tests)', 2,
     'the Merging place holds #9 (step tests)'),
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


# -- tangentswarm #994: a new-work start that a capacity gate refused --------------------------

REFUSED = f'refused new-work start(s) of {slots.REPO} wait for the cascade'

# (name, record, free starts now, revives, place, since last cascade (in WAITERS_EVERY units), reason)
REFUSED_MATRIX = [
    ('no record', False, 2, [], None, 2, None),
    ('refused, capacity again', True, 2, [], None, 2, REFUSED),
    ('refused, capacity again, at the interval', True, 1, [], None, 1, REFUSED),
    ('refused, capacity again, recent cascade', True, 2, [], None, 0.5, None),
    ('refused, still no capacity', True, 0, [], None, 2, None),
    ('refused, no capacity, a revive waits', True, 0, [fresh(5)], None, 2, '1 queued revive(s) wait for the cascade'),
    ('refused and a revive', True, 2, [fresh(5)], None, 2, f'1 queued revive(s) and {REFUSED}'),
    ('refused, the place holds a PR', True, 2, [], 'the Merging place holds #9 (step tests)', 2,
     'the Merging place holds #9 (step tests)'),
]


@pytest.mark.parametrize('name,rec,free,queued,place,since,want', REFUSED_MATRIX, ids=[r[0] for r in REFUSED_MATRIX])
def test_refused_start_matrix(monkeypatch, every, name, rec, free, queued, place, since, want):
    write_slots(queued)
    if rec:
        slots.start_refused('CPU load', now=NOW)
    monkeypatch.setattr(slots, 'capacity', lambda: (free, '' if free else 'CPU load'))
    monkeypatch.setattr(stagingplace, 'backstop', lambda: place)
    monkeypatch.setattr(stagingplace, 'EVERY', every)
    p = P.Promoter(g={})
    p.cascade_at = NOW - since * every
    assert p.cascade_due({}, False, now=NOW) == want
    if place and rec:  # the place's own request must not be skipped as "nothing changed" (#967)
        assert want not in getattr(p, 'quiet_whys', set())


def test_a_capacity_that_cannot_be_read_hides_no_other_waiter(monkeypatch):
    write_slots([fresh(5)])
    slots.start_refused('CPU load')

    def boom():
        raise OSError('no /proc')
    monkeypatch.setattr(slots, 'capacity', boom)
    assert P.waiters_due(now=NOW) == '1 queued revive(s) wait for the cascade'


def host(load):
    """A host with much memory, one CPU and this 1-minute load."""
    gb = 1024 ** 3
    return dict(current=gb, high=64 * gb, max=64 * gb, avail=64 * gb, load=[load, 0.0, 0.0], cpus=1)


@pytest.fixture
def busy(monkeypatch):
    """The host load: over the start gate at first. The test sets busy['load']."""
    from tangentswarm import launches, p6cap
    top = launches.load_max(1)
    state = dict(load=top + 0.1, top=top, room=lambda k: top - k * p6cap.LOAD_PER_START)
    monkeypatch.setattr(slots, 'worker_memory', lambda: host(state['load']))
    monkeypatch.setattr(slots, 'live_claudes', lambda: 0)
    monkeypatch.setattr(launches, 'load_max', lambda cpus=None: top)
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 2)
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 5)
    return state


def signal(issues, out=None, dry=False):
    from test_advance import CascadeGate
    out = [] if out is None else out
    advance.Cascade(g=CascadeGate(issues=[(n, board.BACKLOG) for n in issues]), dry_run=dry, out=out.append).signal({})
    return out


def launches_queued():
    from tangentswarm import spool
    return sorted(json.loads(p.read_text())['issue'] for p in spool.SPOOL.glob('*.req.json'))


def test_a_start_refused_by_load_is_retried_after_the_load_drops_with_no_event(monkeypatch, every, enqueue, busy):
    """The issue's test (platform #1459): the load gate refuses the start, then nothing happens
    but the polls of the daemon. While the load is high no cascade runs. After it drops, the
    next poll that is due runs the cascade, and its signal step queues the launch."""
    out = signal([1459])
    assert any('but no capacity: CPU load' in l for l in out), out
    assert launches_queued() == []
    p = P.Promoter(g={'gql': None})
    quiet(p, monkeypatch)
    clock = [NOW]
    monkeypatch.setattr(P.time, 'time', lambda: clock[0])
    p.cascade_at = NOW
    ran = []

    class L:
        def __enter__(self):
            pass

        def __exit__(self, *a):
            pass
    monkeypatch.setattr(gatelock, 'gate_lock', lambda name: L())
    monkeypatch.setattr(gatelock, 'run_held', lambda argv: ran.append(clock[0]) or signal([1459]) and 0)

    def polls(until):
        while clock[0] <= until:
            p.once()
            clock[0] += P.POLL
    polls(NOW + 3 * every)
    assert ran == [] and launches_queued() == []
    busy['load'] = 0.0
    dropped = clock[0]
    polls(dropped + every)
    assert ran == [dropped] and launches_queued() == [1459]
    assert slots.load()['refused'] == {}  # it was not refused again: no more timed cascades


def test_the_claude_cap_records_a_refused_start_too(monkeypatch, busy):
    busy['load'] = 0.0
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES)
    signal([40])
    assert 'Claudes run or start' in slots.load()['refused'][slots.REPO]['why']


# (name, Backlog, blocked, free starts by load, launched, refused)
SIGNAL_MATRIX = [
    ('Backlog empty, no capacity', [], [], 0, [], False),
    ('one issue, no capacity', [40], [], 0, [], True),
    ('one issue, room for it', [40], [], 1, [40], False),
    ('more issues than the load admits', [40, 41, 42], [], 1, [40], True),
    ('every free slot gets a start', [40, 41, 42], [], 2, [40, 41], False),
    ('only blocked issues, some capacity', [40, 41], [40, 41], 1, [], False),
]


@pytest.mark.parametrize('name,issues,stuck,room,launched,refused', SIGNAL_MATRIX, ids=[r[0] for r in SIGNAL_MATRIX])
@pytest.mark.parametrize('before', [False, True], ids=['no record', 'an old record'])
def test_the_signal_step_keeps_the_record_right(monkeypatch, busy, before, name, issues, stuck, room, launched, refused):
    from tangentswarm import blockers
    monkeypatch.setattr(blockers, 'why_blocked', lambda repo, n, **k: 'blocked by #1' if n in stuck else None)
    if before:
        slots.start_refused('old', now=1.0)
    busy['load'] = busy['room'](room) if room else busy['top'] + 0.1
    signal(issues)
    assert launches_queued() == launched
    assert (slots.REPO in slots.load()['refused']) == refused


@pytest.mark.parametrize('fault', ['rate limit', 'failed blocker read', 'failed PR read', 'launch not queued'])
def test_a_pass_that_could_not_start_the_issue_keeps_the_record(monkeypatch, busy, fault):
    """Edge case 1: there is capacity again, but the retry itself fails. The record stays, so the
    next timed pass tries again."""
    from tangentswarm import blockers, covered, gqlmeter, spool
    slots.start_refused('old', now=1.0)
    busy['load'] = 0.0

    def boom(*a, **k):
        raise {'rate limit': gqlmeter.RateLimited('limit'), 'launch not queued': OSError('disk full')}.get(
            fault, RuntimeError('no answer'))
    where = {'rate limit': (blockers, 'why_blocked'), 'failed blocker read': (blockers, 'open_blockers'),
             'failed PR read': (covered, 'find'), 'launch not queued': (spool, 'submit')}[fault]
    if where[0] is blockers:
        monkeypatch.setattr(blockers, 'enabled', lambda: True)
    if where[0] is covered:
        monkeypatch.setattr(covered, 'enabled', lambda: True)
    monkeypatch.setattr(*where, boom)
    signal([40])
    assert launches_queued() == [] and slots.load()['refused'][slots.REPO]['why'] == 'old'


def test_a_dry_run_writes_no_record(busy):
    signal([40], dry=True)
    assert slots.load()['refused'] == {}


def test_a_launch_refused_after_it_was_queued_is_recorded(monkeypatch, busy):
    """The load can rise between the signal step and the launch: that refusal has no event too."""
    from tangentswarm import launcher
    slots.launch_mark([40])

    class Full:
        def launch(self, n, title):
            raise launcher.Deferred('no capacity for issue #40: CPU load')
    monkeypatch.setattr(launcher, 'Launcher', Full)
    assert launcher.execute({'issue': 40, 'title': 'x'})['deferred']
    st = slots.load()
    assert st['launching'] == {} and 'CPU load' in st['refused'][slots.REPO]['why']


def test_a_refusal_during_the_signal_step_is_not_dropped():
    """Edge cases 2 and 4: the step drops only the record that it read, not a newer one."""
    slots.start_refused('old', now=1.0)
    seen = slots.load()['refused'][slots.REPO]
    slots.launch_done(40, refused='new')  # a launch was refused meanwhile
    slots.start_not_refused(seen)
    assert slots.load()['refused'][slots.REPO]['why'] == 'new'
    slots.start_not_refused(slots.load()['refused'][slots.REPO])
    assert slots.load()['refused'] == {}


def test_a_failed_record_write_is_a_missed_step_and_the_launches_go_on(monkeypatch, busy):
    """Edge case 1: the pass is then not complete, so the place backstop does not skip the next."""
    def boom(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(slots, 'start_refused', boom)
    from test_advance import CascadeGate
    busy['load'] = busy['room'](1)
    c = advance.Cascade(g=CascadeGate(issues=[(n, board.BACKLOG) for n in (40, 41)]), dry_run=False, out=lambda l: None)
    c.signal({})
    assert launches_queued() == [40] and c.missed


def test_every_board_whose_flow_the_swarm_runs_has_a_timed_start_check(monkeypatch):
    """The rule is for every board: the staging repo has the refused record (above), and every other
    board that the swarm launches for is in the timed Backlog pull (p6merge.pull_all)."""
    from tangentswarm import p6merge
    read = []
    p6merge.pull_all(None, out=lambda l: None, live=lambda: 0, inflight=set, launch=lambda i: None,
                     read=lambda gql, b: read.append(b.number) or [], host=lambda: host(0.0))
    for b in board.BOARDS:
        if b.flow == board.FLOW_SWARM:
            assert slots.REPO in b.repos if b.staging else b.number in read, b.number
