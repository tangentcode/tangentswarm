"""tangentswarm #308: a delivery that hits a GitHub rate limit is held and replayed after the reset."""
import json

import pytest

from tangentswarm import boardcache, deploy, gqlmeter, replayq, webhook as W

T0 = 1_800_000_000.0
RESET = T0 + 600


class World:
    """The fake GitHub: limited -> every action raises RateLimited; ran: (delivery, action)."""
    def __init__(self):
        self.limited = False
        self.ran = []
        self.wakes = []
        self.limit_on = set()  # action names that raise even when not limited


@pytest.fixture
def world(monkeypatch):
    w = World()
    # a payload {"acts": [names], "n": pr} classifies to one action per name ('skip' is a skip)
    monkeypatch.setattr(W, 'classify', lambda event, p, poke=True: [
        W.Action(k, p.get('n', 1), f'test {k}', {'d': p.get('d')}) for k in p.get('acts', [])])
    arrived = []
    monkeypatch.setattr(boardcache, 'apply_event', lambda event, p: arrived.append(p.get('d')))
    w.arrived = arrived

    class Ex(W.Executor):
        def __init__(self):
            super().__init__(wake_post=lambda payload: w.wakes.append(payload))

        def _act(self, a):
            if w.limited or a.kind in w.limit_on:
                raise gqlmeter.RateLimited('API rate limit already exceeded for installation ID 1', RESET)
            w.ran.append((a.args['d'], a.kind))
            self.note(f'{a.kind} done')

        do_a = do_b = do_c = _act
    w.Ex = Ex
    return w


def deliver(w, d, acts, n=1):
    W.enqueue('pull_request', d, {'d': d, 'acts': acts, 'n': n})
    W.drain(w.Ex)


def test_a_limit_holds_the_delivery_from_the_failed_action_and_wakes_no_one(world):
    world.limit_on = {'b'}
    deliver(world, 'd1', ['a', 'b', 'c'])
    assert world.ran == [('d1', 'a')]  # c waits behind b, in order
    assert world.wakes == []
    [p] = replayq.entries()
    held = replayq.read(p)
    assert held['delivery'] == 'd1' and held['start'] == 1
    assert replayq.until() == RESET + replayq.GRACE
    rows = W.eventdb.store().rows("delivery='d1' AND stage='handled'")
    assert rows and 'held for replay' in rows[0]['notes'] and not rows[0]['error']  # no success, no error wake


def test_the_replay_waits_for_the_reset_then_runs_only_the_actions_not_done(world):
    world.limit_on = {'b'}
    deliver(world, 'd1', ['a', 'b', 'c'])
    world.limit_on = set()
    assert W.replay_pending(world.Ex, now=lambda: RESET - 1) == []
    assert world.ran == [('d1', 'a')]
    out = W.replay_pending(world.Ex, now=lambda: RESET + replayq.GRACE)
    assert [d for d, _ in out] == ['d1']
    assert world.ran == [('d1', 'a'), ('d1', 'b'), ('d1', 'c')]  # a is not done twice
    assert world.arrived == ['d1']  # the arrival steps (board cache) run once, not on the replay
    assert replayq.entries() == [] and replayq.until() == 0
    assert W.eventdb.store().rows("delivery='d1' AND stage='replayed'")


def test_later_deliveries_wait_behind_a_held_one_and_replay_in_order(world):
    world.limited = True
    deliver(world, 'd1', ['a'])
    world.limited = False  # GitHub answers again, but d1 is still held: d2 must not pass it
    deliver(world, 'd2', ['b'], n=2)
    deliver(world, 'd3', ['skip'], n=3)  # a skip has no action: not held
    assert world.ran == []
    assert [replayq.read(p)['delivery'] for p in replayq.entries()] == ['d1', 'd2']
    assert world.arrived == ['d1', 'd2', 'd3']  # the board cache follows the arrival order
    W.replay_pending(world.Ex, now=lambda: RESET + 60)
    assert world.ran == [('d1', 'a'), ('d2', 'b')]
    deliver(world, 'd4', ['c'], n=4)  # the queue is empty: run at once
    assert world.ran[-1] == ('d4', 'c') and replayq.entries() == []


def test_a_second_limit_during_the_replay_keeps_the_delivery_and_stops_the_pass(world):
    world.limited = True
    deliver(world, 'd1', ['a', 'b'])
    deliver(world, 'd2', ['c'], n=2)
    world.limited, world.limit_on = False, {'b'}
    later = RESET + 3600
    gqlmeter_reset = later

    class Ex2(world.Ex):
        def do_b(self, a):
            raise gqlmeter.RateLimited('API rate limit exceeded', gqlmeter_reset)
    out = W.replay_pending(Ex2, now=lambda: RESET + 60)
    assert out == [] and world.ran == [('d1', 'a')]  # d2 waits: the order holds
    first = replayq.read(replayq.entries()[0])
    assert first['delivery'] == 'd1' and first['start'] == 1 and first['tries'] == 1
    assert len(replayq.entries()) == 2 and replayq.until() == later + replayq.GRACE
    world.limit_on = set()
    W.replay_pending(world.Ex, now=lambda: later + 60)
    assert world.ran == [('d1', 'a'), ('d1', 'b'), ('d2', 'c')]


def test_a_redelivery_of_a_held_delivery_is_held_once_and_replayed_once(world):
    world.limited = True
    deliver(world, 'd1', ['a'])
    world.limited = False
    W.enqueue('pull_request', 'd1', {'d': 'd1', 'acts': ['a']})  # the same delivery again
    W.drain(world.Ex)
    assert len(replayq.entries()) == 1
    W.replay_pending(world.Ex, now=lambda: RESET + 60)
    W.replay_pending(world.Ex, now=lambda: RESET + 60)
    assert world.ran == [('d1', 'a')]


def test_one_replay_pass_at_a_time(world):
    world.limited = True
    deliver(world, 'd1', ['a'])
    world.limited = False
    with replayq.pass_lock() as got:  # the CLI's pass is running
        assert got
        assert W.replay_pending(world.Ex, now=lambda: RESET + 60) == []
    assert world.ran == [] and len(replayq.entries()) == 1
    W.replay_pending(world.Ex, now=lambda: RESET + 60)
    assert world.ran == [('d1', 'a')]


def test_an_unknown_reset_backs_off_the_default_wait(world, monkeypatch):
    with replayq.lock():
        replayq.hold('x', 'd9', {}, None, 0, 0, 'test', now=T0)
    assert replayq.until() == T0 + replayq.DEFAULT_WAIT + replayq.GRACE
    with replayq.lock():  # a delivery held behind it moves nothing
        replayq.hold('x', 'd10', {}, None, 0, None, 'behind', now=T0 + 900)
    assert replayq.until() == T0 + replayq.DEFAULT_WAIT + replayq.GRACE


def test_a_failed_hold_write_keeps_the_inbox_file(world, monkeypatch):
    world.limited = True
    deliver(world, 'd1', ['a'])
    monkeypatch.setattr(replayq, '_write', lambda path, d: (_ for _ in ()).throw(OSError('disk full')))
    W.enqueue('pull_request', 'd2', {'d': 'd2', 'acts': ['b']})
    W.drain(world.Ex)
    assert len(list(W.INBOX.glob('*.json'))) == 1  # not lost: the next drain tries again


def test_a_plain_failure_still_wakes_swarmbot_and_is_not_held(world):
    class Ex3(world.Ex):
        def do_a(self, a):
            raise RuntimeError('boom')
    W.enqueue('pull_request', 'd1', {'d': 'd1', 'acts': ['a']})
    W.drain(Ex3)
    assert replayq.entries() == [] and world.wakes and 'boom' in world.wakes[0]['why']


# -- deploy: never a sha that is live ---------------------------------------------------

def test_a_replayed_merge_does_not_deploy_a_live_sha():
    started = []
    ex = W.Executor(deploy_start=lambda sha, pr: started.append(sha) or 'started')
    sha = 'f' * 40
    ex.live_check = lambda s: True
    ex.run(W.Action('deploy', 5, 'merged', dict(sha=sha, repo='tangentcode/tangentswarm')))
    assert started == [] and 'already has ffffffff' in ex.done[-1]
    ex.live_check = lambda s: False
    ex.run(W.Action('deploy', 5, 'merged', dict(sha=sha, repo='tangentcode/tangentswarm')))
    assert started == [sha]


def test_is_live_asks_git_if_the_live_head_contains_the_sha(tmp_path, monkeypatch):
    live = tmp_path / 'live'
    live.mkdir()
    monkeypatch.setenv('SWARM_FLOW_LIVE', str(live))
    calls = []
    sha = 'a' * 40
    assert deploy.is_live(sha, run=lambda argv, timeout=0: calls.append(argv) or (0, '')) is True
    assert calls[0][-4:] == ['merge-base', '--is-ancestor', sha, 'HEAD']
    assert deploy.is_live(sha, run=lambda argv, timeout=0: (1, '')) is False
    assert deploy.is_live('short', run=lambda argv, timeout=0: (0, '')) is False
    monkeypatch.setenv('SWARM_FLOW_LIVE', str(tmp_path / 'none'))
    assert deploy.is_live(sha, run=lambda argv, timeout=0: (0, '')) is False


def test_the_cli_lists_and_replays_the_queue(world, capsys, monkeypatch):
    world.limited = True
    deliver(world, 'd1', ['a'])
    world.limited = False
    assert W.main(['replay', '--pending', '--dry']) == 0
    assert 'HELD d1' in capsys.readouterr().out
    monkeypatch.setattr(W, 'Executor', world.Ex)
    assert W.main(['replay', '--pending']) == 0
    assert 'REPLAY d1: a done' in capsys.readouterr().out and world.ran == [('d1', 'a')]
