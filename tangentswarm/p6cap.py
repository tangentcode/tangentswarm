"""The Project 6 worker cap: one source of truth for every launch path (tangentswarm #285).

Before, only the Backlog pull after a merge (p6merge.pull) read the cap, so a direct launch
(swarm-p6-launch, a spool 'p6launch' request from swarmbot or the idle sweep) or a resume
of a parked worker could start a worker over it (2026-12-07: 7 to 8 live against 4).

Now every start of a Project 6 worker checks the cap here, under one lock:
  - a launch: P6Launcher.run (every launch path goes through it). Over the cap, the launch
    is kept in the held queue (p6launch.hold) and nothing is made; swarm-promoted queues it
    again when a slot is free (p6launch.retry_held).
  - a resume: parking._wake of a Project 6 worktree. Over the cap, the wake is held, and
    parking.retry_held tries it again.
  - an agent start: worktrees.spawn_agent (the swarm-mcp start_agent tool and
    `swarm -c start-agent`) in a Project 6 repo. Over the cap it is refused: it has no issue
    to queue, so the caller asks again later (or files the issue in Backlog).

LIVE_TARGET (SWARM_P6_LIVE_TARGET, default 4) is the number of live Project 6 workers: the
Project 6 worktrees with a live Claude (or node) in a tmux pane (live_workers).

The lock (slot) is held across the check and the start, so two launches or resumes that run
at the same time cannot both see a free slot and both start.
"""
import contextlib
import fcntl
import os
import time
from pathlib import Path

LIVE_TARGET = int(os.environ.get('SWARM_P6_LIVE_TARGET', '4'))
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


def full(live=None):
    """Why one more Project 6 worker must not start now, or None. Call it under slot(), right
    before the start. live: the live worker count function (tests)."""
    try:
        n = (live or live_workers)()
    except Exception as e:  # fail closed: a count that cannot be read never lets a start through
        return f"cannot count the live Project 6 workers ({type(e).__name__}: {str(e)[:120]})"
    if n >= LIVE_TARGET:
        return f"{n} live Project 6 workers (cap {LIVE_TARGET})"
    return None
