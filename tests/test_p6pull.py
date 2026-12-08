"""tangentswarm #282: the Project 6 Backlog pull runs after a park or worker exit and on
swarm-promoted's tick, not only after a merge. No network, no tmux: every call is a fake."""
import contextlib
import threading

import pytest

from tangentswarm import board, p6cap, p6merge as M, promoted as P

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
B6 = board.for_repo(TS)
ISSUES = [{'repo': TS, 'number': 95}, {'repo': METH, 'number': 120}, {'repo': TS, 'number': 99}]


def pull(live, inflight=(), issues=ISSUES, **kw):
    launched = []
    lives = iter(live) if isinstance(live, list) else None
    res = M.backlog_pull(B6, gql=None, live=(lambda: next(lives)) if lives else (lambda: live),
                         inflight=lambda: set(inflight), backlog=lambda: list(issues),
                         launch=lambda i: launched.append(f"{i['repo']}#{i['number']}"), **kw)
    return res, launched


# -- the shared pull --------------------------------------------------------------------------

def test_the_pull_queues_the_free_slots_in_order_and_skips_queued_ones():
    res, launched = pull(p6cap.LIVE_TARGET - 3, inflight={(TS, 95)})  # #321: 2 free under any cap
    assert launched == [f'{METH}#120', f'{TS}#99'] and res['ran'] and res['failed'] == []


def test_the_live_count_is_read_again_after_the_backlog_read():
    """Class 1: a worker resumed while the Backlog was read takes a slot: one pick less."""
    cap = p6cap.LIVE_TARGET  # tangentswarm #321: counts are in terms of the configured cap
    res, launched = pull([cap - 3, cap - 2])  # 3 free before the read, 2 after it
    assert launched == [f'{TS}#95', f'{METH}#120']
    res, launched = pull([cap - 1, cap])  # the last slot went during the read: nothing queued
    assert launched == [] and res['ran'] and 'none pulled' in res['note']


def test_no_free_slot_reads_no_backlog():
    def backlog():
        raise AssertionError('the Backlog was read with no free slot')
    res = M.backlog_pull(B6, gql=None, live=lambda: p6cap.LIVE_TARGET, inflight=set, backlog=backlog,
                         launch=lambda i: None)
    assert res['ran'] and res['pulled'] == [] and 'none pulled' in res['note']


def test_a_count_that_cannot_be_read_pulls_nothing_and_is_not_a_run():
    def live():
        raise OSError('tmux gone')
    res = M.backlog_pull(B6, gql=None, live=live, inflight=set, backlog=lambda: ISSUES, launch=lambda i: None)
    assert not res['ran'] and res['pulled'] == [] and 'cannot count' in res['note']


def test_a_pull_waits_for_the_lock_and_a_busy_lock_queues_nothing(tmp_path):
    """Class 2: two pulls (a merge and the tick) must not both fill the same free slot."""
    lock = tmp_path / 'pull.lock'
    with p6cap.slot(timeout=0, path=lock) as got:
        assert got
        res, launched = pull(0, lock_wait=0, lock_path=lock)
    assert launched == [] and not res['ran'] and 'another pull' in res['note']


def test_two_pulls_at_once_fill_each_slot_only_once(tmp_path):
    """Class 2: the second pull sees the launches the first one queued."""
    lock = tmp_path / 'pull.lock'
    queued, launched = set(), []
    def backlog():
        return list(ISSUES)

    def launch(i):
        queued.add((i['repo'], int(i['number'])))
        launched.append(i['number'])

    def one():
        M.backlog_pull(B6, gql=None, live=lambda: p6cap.LIVE_TARGET - 2, inflight=lambda: set(queued), backlog=backlog,
                       launch=launch, lock_path=lock, lock_wait=10)
    ts = [threading.Thread(target=one) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    assert sorted(launched) == [95, 120]  # 2 free slots in all, never 4 launches (#321: cap - 2 live)


def test_a_launch_that_fails_is_reported_and_the_rest_still_go():
    def launch(i):
        if i['number'] == 120:
            raise OSError('disk full')
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: ISSUES, launch=launch)
    assert res['pulled'] == [f'{TS}#95', f'{TS}#99'] and res['failed'] == [f'{METH}#120 (OSError: disk full)']


def test_pull_all_is_false_when_a_pick_failed_or_the_lock_was_busy(tmp_path):
    """Class 3: a pull that did not fully run is not recorded as done."""
    lines = []
    ok = M.pull_all(None, out=lines.append, live=lambda: 0, inflight=set, backlog=lambda: ISSUES,
                    launch=lambda i: (_ for _ in ()).throw(OSError('x')))
    assert ok is False and any('not queued' in x for x in lines)
    lock = tmp_path / 'pull.lock'
    with p6cap.slot(timeout=0, path=lock):
        ok = M.pull_all(None, out=lines.append, live=lambda: 0, inflight=set, backlog=lambda: ISSUES,
                        launch=lambda i: None, lock_path=lock, lock_wait=0)
    assert ok is False
    assert M.pull_all(None, out=lines.append, live=lambda: 0, inflight=set, backlog=lambda: ISSUES,
                      launch=lambda i: None) is True


# -- the pull request file --------------------------------------------------------------------

def test_a_request_made_while_a_pull_runs_is_not_lost():
    """Classes 3 and 5: the pull claims the request; a new one written meanwhile stays."""
    assert M.request_pull('swarm-1 parked')
    claimed = M.claim_pull()
    assert claimed is not None and not M.pull_due_path().exists()
    M.request_pull('swarm-2 parked')  # during the pull
    M.unclaim_pull(claimed, done=True)
    assert M.pull_due_path().exists() and not claimed.exists()
    assert M.claim_pull() is not None and M.claim_pull() is None  # one request, taken once


def test_a_failed_pull_puts_its_request_back():
    M.request_pull('swarm-1 parked')
    claimed = M.claim_pull()
    M.unclaim_pull(claimed, done=False)
    assert M.pull_due_path().exists() and not claimed.exists()


# -- swarm-promoted's tick --------------------------------------------------------------------

class Tick:
    def __init__(self, live=2, ok=True):
        self.p = P.Promoter(g={'gql': None})
        self.live, self.ok, self.runs = live, ok, []

    def go(self, now):
        self.p.p6_pull(now=now, thread=False, live=lambda: self.live,
                       pull=lambda why: self.runs.append(why) or self.ok)


def test_the_tick_pulls_when_a_park_asks_for_it():
    t = Tick()
    t.go(1000)  # the first look: timed
    t.runs.clear()
    M.request_pull('swarm-171 parked')
    t.go(1001)  # 1 s later: too soon after a pull, waits for the next look
    assert t.runs == []
    t.go(1016)
    assert len(t.runs) == 1 and 'asked for' in t.runs[0] and not M.pull_due_path().exists()


def test_the_tick_pulls_when_the_live_count_falls():
    """A Claude that ended in any way (window close, Needs Input exit) frees a slot."""
    t = Tick(live=4)
    t.go(1000)
    t.runs.clear()
    t.go(1010)  # inside live_every: no look
    t.live = 3
    t.go(1015)
    assert len(t.runs) == 1 and 'live workers 4 -> 3' in t.runs[0]
    t.go(1030)  # the same count: nothing to do
    assert len(t.runs) == 1


def test_the_tick_pulls_on_its_timer():
    t = Tick()
    t.go(1000)
    t.go(1000 + 15)
    assert len(t.runs) == 1
    t.go(1000 + M.PULL_EVERY)
    assert len(t.runs) == 2 and 'timed' in t.runs[1]


def test_a_failed_tick_pull_is_owed_and_its_request_is_kept():
    """Class 3: a pull that failed is not recorded as done; the next look runs it again."""
    t = Tick(live=4, ok=False)
    t.go(1000)
    t.runs.clear()
    M.request_pull('swarm-235 parked')
    t.live = 3
    t.go(1015)
    assert len(t.runs) == 1 and M.pull_due_path().exists()  # put back
    t.ok = True
    t.go(1030)
    assert len(t.runs) == 2 and 'owed' in t.runs[1] and not M.pull_due_path().exists()
    t.go(1045)
    assert len(t.runs) == 2


def test_one_tick_pull_at_a_time():
    t = Tick()
    t.p.p6_pull_lock = threading.Lock()
    t.p.p6_pull_lock.acquire()
    M.request_pull('x')
    t.go(1000)
    assert t.runs == [] and M.pull_due_path().exists()


# -- the exits ask for a pull -----------------------------------------------------------------

def test_a_park_asks_for_a_pull(tmp_path):
    from test_parking import FakeOps, worktree
    from tangentswarm import parking
    ok, note = parking.park('%55', repo=TS, pr=73, ops=FakeOps(cwd=worktree(tmp_path)), settle=0,
                            lock=lambda w: contextlib.nullcontext(True))
    assert ok, note
    assert 'parked' in M.pull_due_path().read_text()


def test_a_failed_park_asks_for_no_pull(tmp_path):
    from test_parking import FakeOps, worktree
    from tangentswarm import parking
    ok, _ = parking.park('%55', ops=FakeOps(cwd=worktree(tmp_path), exits=False), settle=0,
                         lock=lambda w: contextlib.nullcontext(True))
    assert not ok and not M.pull_due_path().exists()


def test_a_needs_input_exit_asks_for_a_pull(monkeypatch):
    from tangentswarm import agent_report, slots

    class Host:
        def __init__(self, alive):
            self.alive = alive

        def agent(self, pane):
            return 'claude', 4100

        def screen(self, pane):
            return '', True

        def tell(self, pane, text):
            pass

        def pid_alive(self, pid):
            return self.alive
    monkeypatch.setattr(slots, 'parking', lambda: None)
    monkeypatch.setattr(slots, 'make_host', lambda sp: Host(True))
    assert 'still running' in agent_report.exit_idle({'pane': '%1'}, print, wait=0)
    assert not M.pull_due_path().exists()
    monkeypatch.setattr(slots, 'make_host', lambda sp: Host(False))
    assert agent_report.exit_idle({'pane': '%1'}, print, wait=5) is None
    assert 'needs input' in M.pull_due_path().read_text()


# -- tangentswarm #234: a launch deferred by admission starts on the next timed pass -----------

def test_a_deferred_issue_starts_on_the_next_timed_pass_once_admission_clears(tmp_path):
    """An admission hold raises Deferred, makes nothing and keeps no held record, so the issue
    stays in Backlog. The next timed pass of swarm-promoted pulls it while the host still
    holds (none queued), and queues it once memory and load admit a start again. Class 3:
    the held pass records no launch, so the next pass can try again."""
    from test_p6launch import World
    from tangentswarm import launches, p6launch
    w = World(tmp_path, admit=(False, 'load high'))
    with pytest.raises(p6launch.Deferred, match='load high'):
        w.launcher().run()
    assert w.writes() == [] and w.starts == []  # nothing made: the issue stays in Backlog
    assert (TS, 98) not in p6launch.in_flight()  # no held record: the pull may pick it again

    worker = p6cap.WORKER_MB * p6cap.MB  # read the configured knobs, never hardcode them (#321)
    held = {'current': None, 'avail': launches.AVAIL_MIN, 'load': [0.0], 'cpus': 1}  # no room
    clear = dict(held, avail=launches.AVAIL_MIN + 2 * worker)  # room for a start
    host = {'state': held}
    launched = []

    def launch(i):
        launched.append(f"{i['repo']}#{i['number']}")
        w._admit = (True, 'room') if host['state'] is clear else (False, 'load high')
        w.launcher(n=int(i['number'])).run()

    def run(why):
        return M.pull_all(None, why=why, out=lambda line: None, boards=[B6], live=lambda: 0,
                          host=lambda: host['state'], backlog=lambda: [{'repo': TS, 'number': 98}],
                          launch=launch, lock_path=tmp_path / 'pull.lock')
    p = P.Promoter(g={'gql': None})
    p.p6_pull(now=1000, thread=False, live=lambda: 0, pull=run)
    assert launched == [] and w.starts == []  # admission still holds: none queued
    host['state'] = clear
    p.p6_pull(now=1000 + M.PULL_EVERY, thread=False, live=lambda: 0, pull=run)
    assert launched == [f'{TS}#98'] and len(w.starts) == 1  # the next timed pass started it
