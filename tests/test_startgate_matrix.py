"""tangentswarm #955: the start gate counts starts against the load, and counts the starts that
the load does not show yet. No network, no tmux, no real host read."""
import contextlib
import json
import multiprocessing
import os
import time

import pytest

from tangentswarm import advance as A, board, launcher as L, launches, livestate, p6cap, p6merge as M
from tangentswarm import parking, slots, spool, startgate, tslaunch, worktrees

from test_advance import CascadeGate
from test_launcher import Run, gate
from test_p6pull import B6
from test_parking import FakeHost, FakeSP, parked_ops
from test_tslaunch import TS, World

MB = 1024 ** 2
P = slots.REPO


@pytest.fixture(autouse=True)
def rule(monkeypatch):
    """6.0 on 4 CPUs, 1.0 for each start (set here, tangentswarm #321)."""
    monkeypatch.setattr(launches, 'LOAD_PER_CPU', 1.5)
    monkeypatch.setattr(p6cap, 'LOAD_PER_CPU', 1.5)
    monkeypatch.setattr(p6cap, 'LOAD_PER_START', 1.0)
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 10)
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 10)
    monkeypatch.setattr(slots, 'NEW_SLOTS', 3)
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)
    monkeypatch.setattr(slots, 'live_claudes', lambda *a, **k: 0)


def mem(load1=0.0, load5=None, current=0):
    return dict(current=current, high=64 * 1024 * MB, max=None, avail=64 * 1024 * MB,
                load=[load1, load1 if load5 is None else load5, 0.0], cpus=4)


def set_load(monkeypatch, load1, load5=None):
    monkeypatch.setattr(slots, 'worker_memory', lambda: mem(load1, load5))
    monkeypatch.setattr(p6cap, 'host_state', lambda: mem(load1, load5))


def ran(k):
    """A start that ran just now."""
    assert startgate.admit(k, lambda others: None) is None
    startgate.started(k)


def age(k, **kw):
    d = json.loads(startgate.path().read_text())
    d[k].update(kw)
    startgate.path().write_text(json.dumps(d))


# -- the state matrix: board x Ready x load x starts not in the load --------------------------
# (board, PRs in Ready, 1-minute load, 5-minute load, recent starts, starts queued)
STATE_MATRIX = [
    ('P4', 'empty', 1.9, 4.27, 0, 4),  # the night of the issue: the load alone has room for 4
    ('P4', 'empty', 1.9, 4.27, 1, 3),
    ('P4', 'empty', 3.5, 4.0, 0, 2),   # before: 4
    ('P4', 'empty', 3.5, 4.0, 2, 0),
    ('P4', 'empty', 5.5, 4.0, 0, 0),
    ('P4', 'empty', 0.0, 7.0, 0, 0),   # the 5-minute rule still holds
    ('P4', 'partly', 3.5, 4.0, 0, 2),
    ('P4', 'partly', 3.5, 4.0, 2, 0),
    ('P4', 'full', 0.0, 0.0, 0, 3),    # NEW_SLOTS, less than the load admits
    ('P4', 'full', 3.5, 4.0, 0, 2),
    ('P4', 'full', 3.5, 4.0, 2, 0),
    ('P6', None, 1.9, 4.27, 0, 4),
    ('P6', None, 1.9, 4.27, 3, 1),
    ('P6', None, 1.9, 4.27, 4, 0),
    ('P6', None, 0.0, 7.0, 0, 0),
]


@pytest.mark.parametrize('which,ready,load1,load5,recent,want', STATE_MATRIX)
def test_a_pass_starts_no_more_than_the_load_admits(monkeypatch, which, ready, load1, load5, recent, want):
    set_load(monkeypatch, load1, load5)
    for i in range(recent):  # a start of the other board counts too
        ran(startgate.key(TS if which == 'P4' else P, 900 + i))
    if which == 'P6':
        got = []
        M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set,
                       backlog=lambda: [{'repo': TS, 'number': n} for n in range(1, 8)],
                       launch=lambda i: got.append(i['number']))
        assert len(got) == want
        return
    n = {'empty': 0, 'partly': A.READY_TARGET - 1, 'full': A.READY_TARGET}[ready]
    out = []
    A.Cascade(g=CascadeGate(issues=[(k, board.BACKLOG) for k in range(40, 46)]), out=out.append).signal(
        {board.READY: [{'number': 500 + i} for i in range(n)]})
    assert len(list(spool.SPOOL.glob('*.req.json'))) == want, out


# -- the platform gate ------------------------------------------------------------------------

def test_a_cpu_hold_is_not_called_a_memory_hold(monkeypatch):
    set_load(monkeypatch, 3.0, 7.1)
    n, why = slots.capacity()
    assert n == 0 and why.startswith('CPU load 7.10 over 6.0') and 'memory' not in why
    set_load(monkeypatch, 5.5)
    assert slots.capacity()[1].startswith('CPU load 5.50 (1-minute): no room')
    monkeypatch.setattr(slots, 'worker_memory', lambda: mem(1.0, 2.5, current=64 * 1024 * MB))
    n, why = slots.capacity()
    assert n == 0 and why.startswith('worker memory holds starts') and '2.50 (5-minute)' in why


def test_unreadable_memory_still_counts_the_load(monkeypatch):
    def boom():
        raise RuntimeError('no slice')
    monkeypatch.setattr(slots, 'worker_memory', boom)
    monkeypatch.setattr(slots.os, 'getloadavg', lambda: (4.0, 4.0, 4.0))
    monkeypatch.setattr(slots.os, 'cpu_count', lambda: 4)
    assert slots.capacity() == (2, '')


def test_the_status_page_uses_the_same_count(monkeypatch):
    ran('a/b#1')
    h = livestate.host(mem=lambda: mem(), counted=lambda: 0, loadavg=lambda: (1.9, 1.9, 1.9), cpus=lambda: 4)
    set_load(monkeypatch, 1.9)
    assert h['starting'] == 1 and livestate.capacity(h) == slots.capacity() == (3, '')


def test_the_requests_in_the_spool_count_once_for_a_plan(monkeypatch):
    set_load(monkeypatch, 0.0)
    spool.submit('launch', '', issue=40)
    spool.submit('launch', '', issue=41, cloud=True)  # a Cursor agent: no load here
    spool.submit('start', '', pr=601)
    spool.submit('tslaunch', '', repo=TS, issue=40)  # the same number in another repo
    assert startgate.starting() == 3
    for k, also in ((startgate.key(P, 40), ()), (startgate.key(P, 39), [startgate.key(P, 601)])):
        assert startgate.admit(k, lambda others: None, also) is None
    assert startgate.starting() == 3  # the claims of two of these requests


def launcher(tmp_path, monkeypatch, start, run=None):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    return L.Launcher(g=gate(), run=run or Run(), git_dir=tmp_path, launch=start)


OK = ('launched', {'window': 'w', 'pane': '%9'})


def test_a_launch_is_claimed_during_its_setup_and_counts_after_its_start(tmp_path, monkeypatch):
    set_load(monkeypatch, 4.5)  # room for one
    seen = []

    def start(branch, pr, brief):
        with slots.start_slot(startgate.key(P, 777)) as hold:
            seen.append(hold)  # another launch now
        return OK
    launcher(tmp_path, monkeypatch, start).launch(412, 'Board marks right and wrong')
    assert 'that it does not show yet' in seen[0]
    assert startgate.starting() == 1
    with pytest.raises(L.Deferred, match='CPU load 4.50'):
        launcher(tmp_path, monkeypatch, start).launch(413, 'Another')
    age(startgate.key(P, 412), started=time.time() - startgate.SETTLE - 1)
    assert startgate.starting() == 0  # the load shows it now


def test_the_gate_is_read_again_right_before_the_start(tmp_path, monkeypatch):
    """Class 1: the load goes up during the setup. The start is held, the record stays, the claim goes."""
    set_load(monkeypatch, 1.0)
    calls = []
    lz = launcher(tmp_path, monkeypatch, lambda *a, **k: calls.append(1) or OK)
    setup = lz.setup

    def slow(*a, **k):
        set_load(monkeypatch, 5.9)
        return setup(*a, **k)
    monkeypatch.setattr(lz, 'setup', slow)
    steps = lz.launch(412, 'Board marks right and wrong')
    assert calls == [] and steps[-1].startswith('worker held (CPU load 5.90')
    rec = slots.load()['unstarted']['601']
    assert startgate.starting() == 0
    set_load(monkeypatch, 1.0)
    assert 'claude runs' in lz.start_existing(601, rec) and calls == [1] and startgate.starting() == 1


@pytest.mark.parametrize('result', ['refused', 'held', 'raise'])
def test_a_start_that_does_not_run_gives_its_claim_back(tmp_path, monkeypatch, result):
    set_load(monkeypatch, 1.0)

    def start(branch, pr, brief):
        assert startgate.starting() == 1
        if result == 'raise':
            raise OSError('no tmux')
        return result, {'window': 'w', 'refused': 'dirty'}
    lz = launcher(tmp_path, monkeypatch, start)
    if result == 'held':
        lz.launch(412, 'Board marks right and wrong')
    else:
        with pytest.raises((RuntimeError, OSError)):
            lz.launch(412, 'Board marks right and wrong')
    assert startgate.starting() == 0


def test_waiting_launches_do_not_all_hold_each_other(tmp_path, monkeypatch):
    """Four requests wait and the load now has room for one: the first one starts."""
    set_load(monkeypatch, 4.5)
    for n in (412, 413, 414, 415):
        spool.submit('launch', '', issue=n)
    launcher(tmp_path, monkeypatch, lambda *a, **k: OK).launch(412, 'Board marks right and wrong')
    assert startgate.load().keys() == {startgate.key(P, 412)}


def test_swarm_launch_by_hand_uses_the_gate(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(launches, 'launch', lambda *a: calls.append(a) or OK)
    set_load(monkeypatch, 5.9)
    assert launches.main(['feat/x']) == launches.HELD and calls == []
    assert 'CPU load' in json.loads(capsys.readouterr().out)['why']
    set_load(monkeypatch, 1.0)
    assert launches.main(['feat/x']) == 0 and len(calls) == 1 and startgate.starting() == 1


# -- the ledger -------------------------------------------------------------------------------

def _claim(state, n, room, go, q):
    from tangentswarm import alerts
    alerts.STATE = state
    go.wait(20)
    why = startgate.admit(f'a/b#{n}', lambda others: 'full' if others >= room else None)
    q.put(why)
    go2 = time.time() + 20
    while q.qsize() < 6 and time.time() < go2:  # stay alive until all have asked
        time.sleep(0.05)


def test_starts_at_the_same_time_do_not_take_the_same_room(tmp_path):
    from tangentswarm import alerts
    ctx = multiprocessing.get_context('fork')
    go, q = ctx.Event(), ctx.Queue()
    ps = [ctx.Process(target=_claim, args=(alerts.STATE, n, 2, go, q)) for n in range(6)]
    for p in ps:
        p.start()
    go.set()
    for p in ps:
        p.join(40)
    got = [q.get(timeout=5) for _ in ps]
    assert got.count(None) == 2 and got.count('full') == 4


def test_a_claim_of_a_dead_process_and_an_old_claim_do_not_count():
    startgate.admit('a/b#1', lambda others: None)
    startgate.admit('a/b#2', lambda others: None)
    p = multiprocessing.get_context('fork').Process(target=lambda: None)
    p.start()
    p.join()
    age('a/b#1', pid=p.pid)
    age('a/b#2', claimed=time.time() - startgate.CLAIM_TTL - 1)
    assert startgate.starting() == 0


def test_release_keeps_a_start_that_ran_and_the_claim_of_another_process():
    ran('a/b#1')
    startgate.release('a/b#1')
    startgate.admit('a/b#2', lambda others: None)
    age('a/b#2', pid=os.getppid())
    startgate.release('a/b#2')
    startgate.started('a/b#3')  # no claim: nothing is recorded
    assert set(startgate.load()) == {'a/b#1', 'a/b#2'}


@pytest.mark.parametrize('text', ['', '{"a/b#1": ', '[]', '{"a/b#1": 3, "a/b#2": {"claimed": "x"}}'])
def test_a_bad_file_holds_nothing_and_is_written_again(text):
    startgate.path().write_text(text)
    assert startgate.starting() == 0
    ran('a/b#1')
    assert startgate.starting() == 1


def test_an_unreadable_file_holds_the_starts(monkeypatch):
    set_load(monkeypatch, 0.0)
    startgate.path().mkdir()
    assert slots.capacity()[0] == 0 and 'cannot read the recent starts' in slots.capacity()[1]
    assert p6cap.headroom(live=lambda: 0)[0] == 0
    assert 'cannot read the recent starts' in p6cap.full(live=lambda: 0, claim='a/b#1')


# -- Project 6 --------------------------------------------------------------------------------

def test_a_project_6_launch_counts_the_starts_before_it(tmp_path, monkeypatch):
    set_load(monkeypatch, 4.5)
    w = World(tmp_path)
    w.launcher().run()
    assert len(w.starts) == 1 and set(startgate.load()) == {startgate.key(TS, 98)}
    assert 'that it does not show yet' in p6cap.full(live=lambda: 1)
    assert slots.capacity()[0] == 0  # the platform counts it too


def test_a_project_6_launch_is_held_by_a_platform_claim(tmp_path, monkeypatch):
    set_load(monkeypatch, 4.5)
    startgate.admit(startgate.key(P, 98), lambda others: None)  # the same number in another repo
    w = World(tmp_path)
    with pytest.raises(tslaunch.AtCap, match='does not show yet'):
        w.launcher().run()
    assert w.starts == [] and set(startgate.load()) == {startgate.key(P, 98)}


def test_a_failed_project_6_start_gives_its_claim_back(tmp_path, monkeypatch):
    set_load(monkeypatch, 4.5)

    def boom(*a, **k):
        assert startgate.starting() == 1
        raise RuntimeError('no tmux')
    with pytest.raises(RuntimeError, match='no tmux'):
        World(tmp_path, start=boom).launcher().run()
    assert startgate.starting() == 0


def test_a_resume_counts_when_it_ran_and_not_when_it_failed(tmp_path, monkeypatch):
    set_load(monkeypatch, 4.5)
    ops, _ = parked_ops(tmp_path)
    assert not parking.wake('%55', ops=ops, sp=FakeSP(ready=False), host=FakeHost(ops))[0]
    assert startgate.starting() == 0
    ops, _ = parked_ops(tmp_path)
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=FakeHost(ops))
    assert ok and 'resumed session' in note, note
    assert startgate.starting() == 1


@pytest.mark.parametrize('fails', [False, True])
def test_an_agent_start_counts_when_it_ran_and_not_when_it_failed(tmp_path, monkeypatch, fails):
    set_load(monkeypatch, 4.5)
    wt = tmp_path / 'tangentswarm.feat'
    wt.mkdir()
    monkeypatch.setattr(worktrees, 'repo_lock', lambda p: contextlib.nullcontext())
    monkeypatch.setattr(worktrees, '_ensure_locked', lambda *a: {'path': str(wt)})
    monkeypatch.setattr(worktrees, '_live_agents', lambda p: [])
    monkeypatch.setattr(worktrees, '_mark_worker', lambda *a: None)

    def launch(*a, **k):
        assert startgate.starting() == 1
        if fails:
            raise RuntimeError('no tmux')
        return {}
    monkeypatch.setattr(worktrees.registry, 'launch_agent', launch)

    def spawn():
        return worktrees._spawn_locked('claude', ['claude'], str(tmp_path), 'feat', str(tmp_path), 's', 'w',
                                       None, lambda p: None, True, True, None)
    if fails:
        with pytest.raises(RuntimeError, match='no tmux'):
            spawn()
    else:
        spawn()
    assert startgate.starting() == (0 if fails else 1)


def test_a_ledger_that_cannot_be_written_does_not_fail_a_running_worker(monkeypatch, capsys):
    startgate.admit('a/b#1', lambda others: None)

    def full(*a):
        raise OSError('disk full')
    monkeypatch.setattr(startgate.os, 'replace', full)
    startgate.started('a/b#1')
    startgate.release('a/b#1')
    assert capsys.readouterr().err.count('disk full') == 2
    with pytest.raises(OSError):  # a start that cannot be claimed does not start
        startgate.admit('a/b#2', lambda others: None)
