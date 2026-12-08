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


# -- the step ledger: a side effect done before the limit is not done again (Codex on PR #313) --

from tangentswarm import board  # noqa: E402
from test_webhook import Fake, codex_pr  # noqa: E402


class Limits:
    """sh raises RateLimited on the card move (gh project item-edit / the GraphQL mutation)
    while on is True. Every executor of one test shares it."""
    def __init__(self):
        self.on = True
        self.relays, self.cascades, self.queued, self.moves, self.parks = [], [], [], [], []

    def ex(self, col=board.AUTO_REVIEW, full=None):
        lim = self
        e = Fake(col=col, full=full)
        e.relays, e.cascades, e.queued = lim.relays, lim.cascades, lim.queued
        e.park_queue = lambda *a, **kw: lim.parks.append(kw)

        def sh(argv):
            if lim.on:
                raise gqlmeter.RateLimited('API rate limit already exceeded for installation ID 1', RESET)
            lim.moves.append(argv)
            return '{"id": "NEW"}'
        e.sh = sh
        return e


def run_held(monkeypatch, acts, make):
    monkeypatch.setattr(W, 'classify', lambda event, p, poke=True: [W.Action(**a) for a in acts])
    monkeypatch.setattr(boardcache, 'apply_event', lambda event, p: None)
    W.handle('x', {}, 'd1', make(), hold=True)
    return replayq.read(replayq.entries()[0])


@pytest.mark.parametrize('act,full', [
    (dict(kind='relay', pr=541, args=dict(author='someone', body='please fix', url='u')), None),
    (dict(kind='codex', pr=541), codex_pr(findings=True)),
])
def test_a_relay_before_a_limited_card_move_is_not_sent_again(monkeypatch, act, full):
    lim = Limits()
    held = run_held(monkeypatch, [act], lambda: lim.ex(full=full))
    assert len(lim.relays) == 1 and lim.moves == []  # sent, then the move hit the limit
    assert held['start'] == 0 and held['steps'] == [f'0:relay:{W.REPO}#541']
    lim.on = False
    W.replay_pending(lambda: lim.ex(full=full), now=lambda: RESET + 60)
    assert len(lim.relays) == 1  # not sent twice
    assert lim.moves and lim.moves[-1][-1] == board.OPTION[board.IN_PROGRESS]  # the move is done now
    assert replayq.entries() == []


def test_a_merge_queues_its_cascade_once_when_the_done_move_is_limited(monkeypatch):
    lim = Limits()
    act = dict(kind='merged', pr=541, args=dict(head='a' * 40))
    held = run_held(monkeypatch, [act], lambda: lim.ex(col=board.STAGING))
    assert lim.cascades == [1] and f'0:cascade:{W.REPO}#0' in held['steps']
    lim.on = False
    W.replay_pending(lambda: lim.ex(col=board.STAGING), now=lambda: RESET + 60)
    assert lim.cascades == [1] and any(m[-1] == board.OPTION[board.DONE] for m in lim.moves)


def test_a_minbot_queue_and_a_park_in_the_ledger_are_not_queued_again():
    lim = Limits()
    e = lim.ex()
    e.steps_before = {f'0:minbot:{W.REPO}#7', f'0:park:tangentcode/tangentswarm#7'}
    e.minbot(7)
    assert lim.queued == [] and 'not done again' in e.done[0]
    e.repo = 'tangentcode/tangentswarm'
    e._g['gql'] = lambda q, **v: {'repository': {'pullRequest': {'headRefName': 'b'}}}
    e.queue_park(7, 'park', 'test')
    assert lim.parks == []
    e.queue_park(7, 'wake', 'test')  # another step: done
    assert [p['mode'] for p in lim.parks] == ['wake']
    e.steps_before = set()
    e.minbot(7)
    assert lim.queued == [['--minbot', '7', '--repo', 'tangentcode/tangentswarm']]


def test_a_second_limit_keeps_the_steps_of_the_first_run(monkeypatch):
    lim = Limits()
    act = dict(kind='relay', pr=541, args=dict(author='someone', body='please fix', url='u'))
    run_held(monkeypatch, [act], lambda: lim.ex())
    W.replay_pending(lambda: lim.ex(), now=lambda: RESET + 60)  # still limited
    held = replayq.read(replayq.entries()[0])
    assert held['tries'] == 1 and held['steps'] == [f'0:relay:{W.REPO}#541'] and len(lim.relays) == 1
    lim.on = False
    W.replay_pending(lambda: lim.ex(), now=lambda: RESET + 2 * 3600)
    assert len(lim.relays) == 1 and replayq.entries() == []


def test_a_failed_relay_is_not_in_the_ledger():
    lim = Limits()
    e = lim.ex()
    e.give = lambda n, text: (False, 'no worker')
    assert e.to_worker(5, 'x') == (False, 'no worker') and e.steps == set()
