"""tangentswarm #317: the Project 6 worker cap is fixed at 10, and the memory and the load of the
host are the dynamic gate (p6cap.headroom) on every launch path. No network, no tmux, no real
host read: every host state here is a dict."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tangentswarm import launches, p6cap, p6launch as L, p6merge as M, parking

from test_p6launch import TS, World
from test_p6pull import B6, ISSUES
from test_parking import FakeHost, FakeSP, parked_ops

MB = 1024 ** 2
ROOT = Path(__file__).resolve().parent.parent


def host(avail_mb=64 * 1024, load=0.0, cpus=8, current=None, high=None):
    return dict(current=current, high=high, max=None, avail=avail_mb * MB, load=[load, load, load], cpus=cpus)


def for_starts(n):
    """The MemAvailable (MB) that admits exactly n starts."""
    return launches.AVAIL_MIN // MB + n * p6cap.WORKER_MB + p6cap.WORKER_MB // 2


TIGHT = host(avail_mb=1400)  # under the floor: no start
HIGH_LOAD = host(load=6.1, cpus=4)  # over 1.5 per core: no start


@pytest.fixture
def cap10(monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 10)


# -- the rule ---------------------------------------------------------------------------------

def test_the_code_default_of_the_cap_is_10():
    env = {k: v for k, v in os.environ.items() if not k.startswith('SWARM_')}
    out = subprocess.run([sys.executable, '-c', 'from tangentswarm import p6cap; print(p6cap.LIVE_TARGET)'],
                         capture_output=True, text=True, cwd=ROOT, env=env, timeout=60)
    assert out.stdout.strip() == '10', out.stderr


def test_the_cap_of_10_holds_with_ample_memory_and_load(cap10):
    assert p6cap.headroom(live=lambda: 0, host=host) == (10, '')
    assert p6cap.headroom(live=lambda: 9, host=host) == (1, '')
    n, why = p6cap.headroom(live=lambda: 10, host=host)
    assert n == 0 and why == '10 live Project 6 workers (cap 10)'
    n, why = p6cap.headroom(live=lambda: 6, queued=4, host=host)
    assert n == 0 and '4 queued launches' in why


def test_starts_drop_when_memory_is_tight(cap10):
    assert p6cap.headroom(live=lambda: 0, host=lambda: host(avail_mb=for_starts(3)))[0] == 3
    n, why = p6cap.headroom(live=lambda: 0, host=lambda: TIGHT)
    assert n == 0 and why.startswith('MemAvailable 1400 MB (needs ')


def test_starts_drop_when_the_worker_slice_is_tight(cap10):
    worker = p6cap.WORKER_MB * MB
    room = launches.FLOOR + 2 * worker + worker // 2  # two starts fit under MemoryHigh
    h = host(current=8 * 1024 * MB, high=8 * 1024 * MB + room)
    assert p6cap.headroom(live=lambda: 0, host=lambda: h)[0] == 2
    h = host(current=8 * 1024 * MB, high=8 * 1024 * MB + launches.FLOOR)
    n, why = p6cap.headroom(live=lambda: 0, host=lambda: h)
    assert n == 0 and launches.SLICE in why and 'headroom' in why


def test_starts_drop_when_the_load_is_high(cap10):
    assert p6cap.headroom(live=lambda: 0, host=lambda: host(load=3.0, cpus=4))[0] == 3  # (6.0 - 3.0) / 1.0
    n, why = p6cap.headroom(live=lambda: 0, host=lambda: HIGH_LOAD)
    assert n == 0 and why == 'load 6.1 on 4 cores (holds at 6.0)'


def test_the_lower_of_the_cap_memory_and_load_wins(cap10):
    h = host(avail_mb=for_starts(5), load=1.0, cpus=2)  # load admits 2, memory 5, cap 8
    assert p6cap.headroom(live=lambda: 2, host=lambda: h)[0] == 2


def test_the_thresholds_are_configurable(cap10, monkeypatch):
    monkeypatch.setattr(p6cap, 'LOAD_PER_CPU', 3.0)
    assert p6cap.headroom(live=lambda: 0, host=lambda: HIGH_LOAD)[0] == 5  # (12.0 - 6.1) / 1.0
    monkeypatch.setattr(p6cap, 'WORKER_MB', 500)
    assert p6cap.headroom(live=lambda: 0, host=lambda: host(avail_mb=for_starts(2)))[0] == 2


def test_a_host_state_that_cannot_be_read_holds_the_start(cap10):
    def boom():
        raise OSError('no /proc')
    assert 'cannot read the host' in p6cap.headroom(live=lambda: 0, host=boom)[1]
    h = dict(host(), avail=None)
    assert p6cap.headroom(live=lambda: 0, host=lambda: h) == (0, 'cannot read MemAvailable')
    assert p6cap.full(live=lambda: 0, host=boom)


def test_full_is_the_same_gate():
    assert p6cap.full(live=lambda: 0, host=lambda: TIGHT).startswith('MemAvailable 1400 MB')
    assert p6cap.full(live=lambda: 0, host=lambda: HIGH_LOAD).startswith('load 6.1')
    assert p6cap.full(live=lambda: 0, host=host) is None


# -- every launch path uses the same gate -----------------------------------------------------

@pytest.fixture(params=['memory', 'load'])
def tight(request, monkeypatch, cap10):
    h, why = (TIGHT, 'MemAvailable 1400 MB') if request.param == 'memory' else (HIGH_LOAD, 'load 6.1 on 4 cores')
    monkeypatch.setattr(p6cap, 'host_state', lambda: h)
    return why


def test_the_launcher_and_the_force_launcher_are_held_by_the_gate(tmp_path, tight):
    """The force launcher passes cap=lambda: None: that must not bypass the gate."""
    for cap in (None, lambda: None):
        w_ = World(tmp_path)
        with pytest.raises(L.AtCap, match=tight):
            w_.launcher(cap=cap).run()
        assert w_.starts == [] and w_.worktrees == []
        assert tight in L.held()[f'{TS}#98']['why']


def test_the_backlog_pull_is_held_by_the_gate(tight):
    launched = []
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: list(ISSUES),
                         launch=lambda i: launched.append(i))
    assert launched == [] and res['ran'] and tight in res['note'] and 'none pulled' in res['note']


def test_the_held_queue_drain_is_held_by_the_gate_and_says_why(tight):
    L.hold(TS, 1, 'a', now=1.0)
    lines, sent = [], []
    done, left = L.retry_held(live=lambda: 0, flying=set, out=lines.append,
                              submit=lambda *a, **k: sent.append(k))
    assert sent == [] and done == [] and left == 1
    assert any(tight in x for x in lines)


def test_a_resume_is_held_by_the_gate(tmp_path, tight):
    ops, _ = parked_ops(tmp_path)
    fh = FakeHost(ops)
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=fh, cap_fn=lambda: None)
    assert not ok and parking.is_held(note) and tight in note
    assert fh.typed == []


def test_with_ample_host_the_pull_fills_up_to_the_load_gate(cap10, monkeypatch):
    monkeypatch.setattr(p6cap, 'host_state', lambda: host(load=10.0, cpus=8))  # (12 - 10) / 1 = 2
    launched = []
    issues = [{'repo': TS, 'number': n} for n in range(1, 8)]
    M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: issues,
                   launch=lambda i: launched.append(i['number']))
    assert launched == [1, 2]


def test_the_pull_reads_the_gate_again_after_the_backlog_read(cap10, monkeypatch):
    """Class 1: memory goes tight while the Backlog is read: nothing is pulled."""
    state = [host()]
    monkeypatch.setattr(p6cap, 'host_state', lambda: state[0])

    def backlog():
        state[0] = TIGHT
        return list(ISSUES)
    launched = []
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=backlog,
                         launch=lambda i: launched.append(i))
    assert launched == [] and 'MemAvailable 1400 MB' in res['note']


def test_a_launch_rechecks_the_gate_under_the_lock(tmp_path, cap10, monkeypatch):
    """Class 1: the pull saw room, then memory went tight before the launch: the launch is held."""
    assert p6cap.headroom(live=lambda: 0)[0] > 0
    monkeypatch.setattr(p6cap, 'host_state', lambda: TIGHT)
    with pytest.raises(L.AtCap, match='MemAvailable'):
        World(tmp_path).launcher().run()


def test_the_gate_is_read_again_right_before_the_start(tmp_path, cap10, monkeypatch):
    """Class 1 (Codex on PR #336): memory goes tight while the worktree is made. The start is
    held and the launch stays in the held queue; a run again with room reuses the worktree and starts."""
    state = [host()]
    monkeypatch.setattr(p6cap, 'host_state', lambda: state[0])
    w_ = World(tmp_path)
    made = w_.worktree

    def worktree(name, branch):
        state[0] = TIGHT
        return made(name, branch)
    w_.worktree = worktree
    with pytest.raises(L.AtCap, match='MemAvailable 1400 MB'):
        w_.launcher().run()
    assert w_.starts == [] and 'MemAvailable' in L.held()[f'{TS}#98']['why']
    state[0] = host()
    w_.worktree = made
    w_.launcher().run()
    assert len(w_.starts) == 1 and L.held() == {}
