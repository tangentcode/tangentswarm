"""The Project 6 worker cap: one source of truth for every launch path (tangentswarm #285).

Before, only the Backlog pull after a merge (p6merge.pull) read the cap, so a direct launch
(swarm-tslaunch, a spool 'tslaunch' request from swarmbot or the idle sweep) or a resume
of a parked worker could start a worker over it (2026-12-07: 7 to 8 live against 4).

Now every start of a Project 6 worker checks the cap here, under one lock:
  - a launch: TSLauncher.run (every launch path goes through it). Over the cap, the launch
    is kept in the held queue (tslaunch.hold) and nothing is made; swarm-promoted queues it
    again when a slot is free (tslaunch.retry_held).
  - a resume: parking._wake of a Project 6 worktree. Over the cap, the wake is held, and
    parking.retry_held tries it again.
  - an agent start: worktrees.spawn_agent (the swarm-mcp start_agent tool and
    `swarm -c start-agent`) in a Project 6 repo. Over the cap it is refused: it has no issue
    to queue, so the caller asks again later (or files the issue in Backlog).

The rule (Michal, 2026-12-07, tangentswarm #317): a FIXED cap of LIVE_TARGET (10) live
Project 6 workers, with the memory and the load of this host as the dynamic gate. With
headroom, up to 10 workers run in parallel; when memory or load is tight, fewer start. The
cap is never removed: no launch path has a bypass. headroom() is the one gate: every start
(full(), the Backlog pull, the held-queue drain) reads it.

LIVE_TARGET (SWARM_P6_LIVE_TARGET, default 10) is the number of live Project 6 workers: the
Project 6 worktrees with a live Claude (or node) in a tmux pane (live_workers).

The lock (slot) is held across the check and the start, so two launches or resumes that run
at the same time cannot both see a free slot and both start.
"""
import contextlib
import fcntl
import os
import time
from pathlib import Path

LIVE_TARGET = int(os.environ.get('SWARM_P6_LIVE_TARGET', '10'))  # the fixed cap (#317)
MB = 1024 ** 2
# The memory one more worker needs: a worker Claude (node) with the git, pytest and build
# processes it runs uses about 1 to 1.5 GB at its peak on tcode. Each start must find this much
# over the floors below, so a batch of starts cannot push the host into swap. (#317)
WORKER_MB = int(os.environ.get('SWARM_P6_WORKER_MB', '1500'))
# The 1-minute load per core that holds starts: the same 1.5 per core as the 5-minute rule of
# swarm-start-scoped (launches.LOAD_PER_CPU). Over it, the workers' test runs and builds wait
# for a CPU, and a new worker makes every worker slower. The 1-minute value sees a burst of
# starts before the 5-minute value does. (#317)
LOAD_PER_CPU = float(os.environ.get('SWARM_P6_LOAD_PER_CPU', '1.5'))
# The load one start adds: a new worker keeps about one core busy while it starts (node, the
# worktree checkout, its first test run). With 4 cores and load 2.0, (6.0 - 2.0) / 1.0 = 4
# starts are admitted now. (#317)
LOAD_PER_START = float(os.environ.get('SWARM_P6_LOAD_PER_START', '1.0'))
SLOT_WAIT = 600  # s a launch waits for another start to end before it is held


def lock_path():
    from . import alerts
    return Path(alerts.STATE).parent / 'p6-cap.lock'  # read at call time: tests move STATE


@contextlib.contextmanager
def slot(timeout=SLOT_WAIT, path=None, sleep=time.sleep, clock=time.monotonic):
    """The cap lock. Yields True when it is held, False when another start held it for timeout s."""
    path = Path(path or lock_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as lk:
        end = clock() + timeout
        while True:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if clock() >= end:
                    yield False
                    return
                sleep(0.5)
        try:
            yield True
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def is_p6(repo):
    """True for a repo of a board that runs the swarm flow (tangentswarm #220: board.flow_repos,
    read at call time): owner/name, or the plain checkout name ('tangentswarm')."""
    from . import board
    repos = board.flow_repos()
    return bool(repo) and (repo in repos or any(repo.lower() == r.split('/')[1].lower() for r in repos))


def live_workers(panes=None, root=None, exclude=()):
    """The number of Project 6 worktrees with a live Claude in a tmux pane. exclude: worktree
    names (<repo>.<slug>) of merged PRs whose worker is still ending (tangentswarm #118)."""
    from . import board, registry
    root = Path(root or registry.agent_root())
    if panes is None:
        import subprocess
        r = subprocess.run(['tmux', 'list-panes', '-a', '-F', '#{pane_current_path}\t#{pane_current_command}'],
                           capture_output=True, text=True, timeout=30)
        panes = [tuple(line.split('\t', 1)) for line in r.stdout.splitlines() if '\t' in line]
    seen = set()
    for path, cmd in panes:
        p = Path(path)
        top = next((x for x in [p, *p.parents] if x.parent == root), None)
        if top is None or cmd not in ('claude', 'node'):
            continue
        if top.name in exclude:
            continue
        if board.worktree_repo(top.name, top):
            seen.add(top.name)
    return len(seen)


def host_state():
    """The host state the gate reads, live: launches.memory() ({current, high, max} of the
    worker slice, host MemAvailable as avail, the load averages and the CPU count). When the
    slice cannot be read, only the host MemAvailable (slots.mem_available) and the load: the
    slice part of the gate is then skipped, the host part still holds."""
    from . import launches, slots
    try:
        return launches.memory()
    except Exception:
        return dict(current=None, high=None, max=None, avail=slots.mem_available(),
                    load=list(os.getloadavg()), cpus=os.cpu_count() or 1)


def load_starts(load1, top, starting=0):
    """How many starts fit between the 1-minute load and top, LOAD_PER_START each. starting: the
    starts that the load does not show yet (startgate, tangentswarm #955); they take their part
    first."""
    return max(0, int((top - load1 - starting * LOAD_PER_START) // LOAD_PER_START)) if load1 < top else 0


def host_room(h, starting=0):
    """(starts, why): how many worker starts the memory and the load of host state h admit now,
    and why none when 0. Memory: the host MemAvailable over launches.AVAIL_MIN and the worker
    slice headroom over launches.FLOOR, WORKER_MB for each start (launches.admits must also
    pass). Load: the 1-minute load under LOAD_PER_CPU per core, LOAD_PER_START for each start,
    also for each of the starting starts that the load does not show yet (tangentswarm #955)."""
    from . import launches
    avail = h.get('avail')
    if avail is None:
        return 0, "cannot read MemAvailable"
    worker = WORKER_MB * MB
    n_mem = max(0, (avail - launches.AVAIL_MIN) // worker)
    if n_mem <= 0:
        return 0, (f"MemAvailable {avail // MB} MB (needs {(launches.AVAIL_MIN + worker) // MB} MB: "
                   f"{launches.AVAIL_MIN // MB} MB floor + {WORKER_MB} MB for a worker)")
    if h.get('current') is not None:
        room = launches.headroom(h)
        if room is not None:
            n_slice = max(0, (room - launches.FLOOR) // worker)
            if n_slice <= 0:
                return 0, (f"{launches.SLICE} headroom {room // MB} MB (needs "
                           f"{(launches.FLOOR + worker) // MB} MB: {launches.FLOOR // MB} MB floor "
                           f"+ {WORKER_MB} MB for a worker)")
            n_mem = min(n_mem, n_slice)
        if not launches.admits(h):  # the swarm-start-scoped rule (its 5-minute load) also holds
            return 0, f"worker memory or 5-minute load holds starts ({launches.describe(h)})"
    cpus = h.get('cpus') or 1
    load = h.get('load') or [0.0]
    top = LOAD_PER_CPU * cpus
    n_load = load_starts(load[0], top, starting)
    if n_load <= 0:
        extra = f" and {starting} start(s) that it does not show yet" if starting else ''
        return 0, f"load {load[0]:.1f}{extra} on {cpus} cores (holds at {top:.1f})"
    return int(min(n_mem, n_load)), ''


def headroom(live=None, queued=0, host=None, starting=None):
    """(starts, why): how many Project 6 workers may start now (tangentswarm #317, the one gate):
    the minimum of LIVE_TARGET - live workers - queued launches, and what the memory and the
    load of this host admit (host_room). why says, in plain words, what holds a start when
    starts is 0. live: the live worker count function; host: the host state function (tests).
    starting: the starts that the load does not show yet; None: startgate.starting(), which also
    counts the launch requests in the spool (tangentswarm #955).
    It fails closed: a count or a host state that cannot be read admits no start."""
    try:
        n = (live or live_workers)()
    except Exception as e:  # fail closed: a count that cannot be read never lets a start through
        return 0, f"cannot count the live Project 6 workers ({type(e).__name__}: {str(e)[:120]})"
    free = LIVE_TARGET - n - queued
    if free <= 0:
        return 0, (f"{n} live Project 6 workers" + (f" and {queued} queued launches" if queued else "")
                   + f" (cap {LIVE_TARGET})")
    try:
        if starting is None:
            from . import startgate
            starting = startgate.starting()
        room, why = host_room((host or host_state)(), starting)
    except Exception as e:
        return 0, f"cannot read the host memory and load ({type(e).__name__}: {str(e)[:120]})"
    if room <= 0:
        return 0, why
    return min(free, room), ''


def full(live=None, host=None, claim=None):
    """Why one more Project 6 worker must not start now, or None: the cap or the memory and
    load gate (headroom). Call it under slot(), right before the start. live, host: the live
    worker count and host state functions (tests).

    claim: the startgate key of this start (tangentswarm #955). When the gate admits it, the
    start is claimed in the same step, so a platform launch at the same time counts it. The
    caller calls startgate.started(claim) when the worker runs, and startgate.release(claim) at
    the end on every path."""
    from . import startgate

    def check(others):
        n, why = headroom(live=live, host=host, starting=others)
        return why if n <= 0 else None
    try:
        return startgate.admit(claim, check) if claim else check(len(startgate.load()))
    except OSError as e:  # fail closed
        return f"cannot read the recent starts ({type(e).__name__}: {str(e)[:120]})"
