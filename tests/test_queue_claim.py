"""tangentswarm #754: a queued request survives its run. The drain claims a request and does
not delete it before the run; a run that does not finish (the drainer dies, the run raises, the
child is killed) leaves the request for the next drain. Every lost or dropped request is an
events DB row.

Edge cases: failure and rollback (a raised run, a killed child, a failed put-back), stale or
duplicate state (a request queued again during the run, a stale claim of a live pid),
legacy state (a queue with no claims, a claim with no readable request), concurrent drainers
(a nested drain sees the claim and does not run it twice)."""
import json
import os

import pytest

from tangentswarm import eventdb, gatelock as gl

ARGV = ['/b/swarm-advance', '--minbot', '1144']


def lost_rows():
    return [(r['action'], json.loads(r['notes'])[0]) for r in eventdb.store().rows("event='gate-queue'")]


def claims(q):
    return sorted(q.glob(f'*{gl.CLAIM}*'))


def test_the_request_is_claimed_during_the_run_not_deleted(tmp_path):
    gl.enqueue(ARGV, qdir=tmp_path, now=100)
    seen = []

    def run(argv):
        seen.append((list(tmp_path.glob('*.json')), [p.name for p in claims(tmp_path)]))
        return 0
    assert gl.drain(run, lambda s: None, qdir=tmp_path, now=200) == [(ARGV, 0)]
    (jsons, cl), = seen
    assert jsons == [] and cl == [f"{gl.queue_key(ARGV)}{gl.CLAIM}{os.getpid()}"]
    assert not claims(tmp_path) and not gl.queued(tmp_path)  # done: nothing left


def test_a_minbot_check_whose_drainer_died_runs_at_the_next_drain(tmp_path, monkeypatch):
    """platform #1144: the daemon stopped between taking the request and the end of its run."""
    gl.enqueue(ARGV, qdir=tmp_path, now=100)
    (path, _), = gl.queued(tmp_path)
    os.rename(path, gl.claim_path(path, pid=999999))  # what a drain did before it died
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: pid == os.getpid())
    ran, said = [], []
    assert gl.drain(lambda a: ran.append(a) or 0, said.append, qdir=tmp_path) == [(ARGV, 0)]
    assert ran == [ARGV] and not claims(tmp_path) and not gl.queued(tmp_path)
    assert any('put back' in s and 'pid 999999 is gone' in s for s in said)
    assert lost_rows()[0][0] == 'recovered'


def test_a_run_that_raises_puts_its_request_back(tmp_path):
    gl.enqueue(ARGV, qdir=tmp_path, now=100)

    def boom(argv):
        raise KeyboardInterrupt  # a stop of the daemon in the middle of the run
    with pytest.raises(KeyboardInterrupt):
        gl.drain(boom, lambda s: None, qdir=tmp_path, now=200)
    assert not claims(tmp_path)
    (_, req), = gl.queued(tmp_path)
    assert req['argv'] == ARGV and req['tries'] == 1
    assert gl.drain(lambda a: 0, lambda s: None, qdir=tmp_path) == [(ARGV, 0)]


def test_a_killed_child_is_queued_again(tmp_path):
    gl.enqueue(ARGV, qdir=tmp_path, now=100)
    assert gl.drain(lambda a: -9, lambda s: None, qdir=tmp_path, now=200) == [(ARGV, -9)]
    (_, req), = gl.queued(tmp_path)
    assert req['tries'] == 1 and req['after'] == 200 + gl.backoff(1) and not claims(tmp_path)


def test_a_young_claim_of_a_live_drainer_is_left_and_an_old_one_is_put_back(tmp_path, monkeypatch):
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: True)
    gl.enqueue(ARGV, qdir=tmp_path, now=100)
    (path, _), = gl.queued(tmp_path)
    claim = gl.claim_path(path, pid=4242)
    os.rename(path, claim)
    assert gl.recover(lambda s: None, tmp_path) == [] and claims(tmp_path) == [claim]
    old = claim.stat().st_mtime - gl.CLAIM_MAX_AGE - 10
    os.utime(claim, (old, old))  # pid reuse: the pid lives, but the claim is too old for a run
    note, = gl.recover(lambda s: None, tmp_path)
    assert 'put back' in note and not claims(tmp_path) and len(gl.queued(tmp_path)) == 1


def test_put_back_keeps_a_request_queued_again_since(tmp_path, monkeypatch):
    """Interleaving: the webhook queued the same check again while the claim was stale."""
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: False)
    gl.enqueue(ARGV, by='first', qdir=tmp_path, now=100)
    (path, _), = gl.queued(tmp_path)
    os.rename(path, gl.claim_path(path, pid=4242))
    gl.enqueue(ARGV, by='webhook again', qdir=tmp_path, now=150)
    note, = gl.recover(lambda s: None, tmp_path)
    assert 'queued again already' in note and not claims(tmp_path)
    (_, req), = gl.queued(tmp_path)
    assert req['by'] == 'webhook again'


def test_a_claim_that_dies_every_time_is_given_up_and_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: False)
    gl.enqueue(ARGV, qdir=tmp_path, now=100, tries=gl.RETRY_TRIES)
    (path, _), = gl.queued(tmp_path)
    os.rename(path, gl.claim_path(path, pid=4242))
    note, = gl.recover(lambda s: None, tmp_path)
    assert note.startswith('gave up') and not claims(tmp_path) and not gl.queued(tmp_path)
    assert lost_rows()[-1][0] == 'gave up'


def test_an_unreadable_claim_is_dropped_and_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: False)
    (tmp_path / f"abc{gl.CLAIM}4242").write_text('not json')
    note, = gl.recover(lambda s: None, tmp_path)
    assert 'unreadable' in note and not claims(tmp_path) and lost_rows()[-1][0] == 'dropped'


def test_a_failed_put_back_keeps_the_claim_for_the_next_try(tmp_path, monkeypatch):
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: False)
    gl.enqueue(ARGV, qdir=tmp_path, now=100)
    (path, _), = gl.queued(tmp_path)
    claim = gl.claim_path(path, pid=4242)
    os.rename(path, claim)
    real = gl.enqueue

    def fail(*a, **k):
        raise OSError('disk full')
    monkeypatch.setattr(gl, 'enqueue', fail)
    note, = gl.recover(lambda s: None, tmp_path)
    assert 'NOT put back' in note and claims(tmp_path) == [claim] and lost_rows()[-1][0] == 'lost'
    monkeypatch.setattr(gl, 'enqueue', real)
    assert gl.drain(lambda a: 0, lambda s: None, qdir=tmp_path) == [(ARGV, 0)]


def test_dropped_requests_are_logged_where_they_can_be_read_later(tmp_path):
    gl.enqueue(ARGV, qdir=tmp_path, now=-5000)  # too old
    (tmp_path / 'x.json').write_text(json.dumps({'argv': ['/bin/sh'], 'at': 100}))
    gl.drain(lambda a: 0, lambda s: None, qdir=tmp_path, now=200, max_age=1800)
    rows = lost_rows()
    assert [a for a, _ in rows] == ['dropped', 'dropped']
    assert any('swarm-advance --minbot 1144' in n for _, n in rows)
    assert not claims(tmp_path) and not gl.queued(tmp_path)


def test_retries_given_up_by_the_drain_are_logged(tmp_path):
    gl.enqueue(ARGV, qdir=tmp_path, now=100, tries=gl.RETRY_TRIES)
    gl.drain(lambda a: gl.EXIT_BUSY, lambda s: None, qdir=tmp_path, now=200)
    assert lost_rows()[-1][0] == 'gave up' and not claims(tmp_path)


def test_a_nested_drain_does_not_run_a_claimed_request_twice(tmp_path):
    """Concurrent drainers: the claim (a rename) is the take; a second drain skips it."""
    gl.enqueue(ARGV, qdir=tmp_path, now=100)
    ran = []

    def run(argv):
        ran.append(argv)
        if len(ran) == 1:
            assert gl.drain(run, lambda s: None, qdir=tmp_path, now=200) == []
        return 0
    gl.drain(run, lambda s: None, qdir=tmp_path, now=200)
    assert ran == [ARGV]


def test_a_request_queued_again_during_the_run_waits_for_the_next_drain(tmp_path):
    gl.enqueue(ARGV, qdir=tmp_path, now=100)

    def run(argv):
        gl.enqueue(ARGV, by='webhook', qdir=tmp_path, now=210)
        return 0
    assert gl.drain(run, lambda s: None, qdir=tmp_path, now=200) == [(ARGV, 0)]
    (_, req), = gl.queued(tmp_path)
    assert req['by'] == 'webhook' and not claims(tmp_path)


def test_the_daemon_drains_a_lone_stale_claim_after_a_restart(tmp_path, monkeypatch):
    """The queue holds only the claim of the dead daemon: the next check still drains, and the
    MinBot check runs."""
    from tangentswarm import promoted as P
    from test_promoted import G, HR, item, page
    gl.enqueue(ARGV, now=100)
    (path, _), = gl.queued()
    os.rename(path, gl.claim_path(path, pid=999999))
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: pid == os.getpid())
    g = G(tmp_path)
    g['gql'] = lambda q, **v: page(item(1, HR, 'a'))
    p = P.Promoter(g=g)
    p.last_main = '1' * 40
    monkeypatch.setattr(p, 'main_sha', lambda: '1' * 40)  # main did not move: only the claim
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: P._null())
    ran = []
    monkeypatch.setattr(gl, 'run_held', lambda argv: ran.append(argv) or 0)
    assert p.once() != 'idle'
    assert ran == [ARGV] and not claims(gl.QUEUE_DIR) and not gl.queued()


def test_drain_due_in_a_rate_limit_pause_puts_a_stale_claim_back_and_runs_it(monkeypatch):
    import time
    from tangentswarm import promoted as P
    gl.enqueue(ARGV, now=time.time())
    (path, _), = gl.queued()
    os.rename(path, gl.claim_path(path, pid=999999))
    monkeypatch.setattr(gl, 'pid_alive', lambda pid: pid == os.getpid())
    ran = []
    monkeypatch.setattr(gl, 'run_held', lambda argv: ran.append(argv) or 0)
    assert P.Promoter(g={}).drain_due(now=time.time()) == [(ARGV, 0)]
    assert ran == [ARGV] and not claims(gl.QUEUE_DIR)
