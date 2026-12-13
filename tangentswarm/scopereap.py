"""Reap the processes that a dead worker left in swarm-workers.slice (tangentswarm #552).

Dec 13 2026: five '.mna-tmp/drive.sh avo 5400' runs (node driver.mjs) were still running 5 hours
later, long after their avo worker died, and held about 600 MB in the slice. Nothing killed
them: a scope stays up while one process is left in it, park only sends /exit to Claude, and
the test-slot sweep releases a lease only when its owner pane is gone (a worker window is a
persistent shell, so its pane stays).

Every worker process runs in a scope 'swarm-*.scope' in swarm-workers.slice: the pane's shell
(tmux.scope_argv), the agent (swarm_parking.scoped_command, workeragent.scoped_argv) and each
test-slot job (swarm-test-*). A scope is ATTACHED while one of its processes

  - has a parent outside the scope that is not systemd (the pane's shell under the tmux
    server, Claude under that shell, a test-slot job under its wrapper), or
  - is an agent (registry.classify_process) or a tmux process: these are never reaped.

The parent must itself be outside the slice or in an attached scope. When the launcher of a
scope exits, the kernel gives its children to systemd. So a scope with no attached process is
ORPHANED: its worker is dead, and nothing can come back for what it left. Orphaned is final (a
process never gets its old parent back), so there is no age limit and no state file.

sweep() is the watchdog pass (once a minute): it reads the process table again right before
each kill, sends TERM to every process of an orphaned scope, then KILL to what is left
(process groups and children that started during the shutdown too: the scope is read again
each round). A scope counts as reaped only when no process is left in it.

SWARM_REAP=0 turns the pass off. SWARM_REAP_GRACE (default 5) is the time in seconds between
TERM and KILL.
"""
import os
import re
import signal
import time
from pathlib import Path

SLICE = 'swarm-workers.slice'
UNIT_RE = re.compile(r'/' + re.escape(SLICE) + r'/(swarm-[^/]+\.scope)(?:/|$)')
KEEP_COMMS = {'tmux', 'tmux: server', 'tmux: client'}
MANAGER = 'systemd'
GRACE = float(os.environ.get('SWARM_REAP_GRACE', '5'))
ROUNDS = 20   # KILL rounds: each reads the scope again


def enabled(env=None):
    """False when SWARM_REAP=0 (read at call time)."""
    return (os.environ if env is None else env).get('SWARM_REAP', '1') != '0'


def unit_of(cgroup_text):
    """The worker scope ('swarm-x.scope') named in a /proc/PID/cgroup text, or None."""
    for line in (cgroup_text or '').splitlines():
        m = UNIT_RE.search(line.split(':', 2)[-1])
        if m:
            return m.group(1)
    return None


def _row(d):
    """One process: dict(ppid, start, comm, cmd, unit), or None for a zombie or a gone pid."""
    try:
        stat = (d / 'stat').read_text(errors='replace')
        comm = stat[stat.index('(') + 1:stat.rindex(')')]
        f = stat.rsplit(')', 1)[1].split()
        if f[0] in ('Z', 'X'):
            return None
        row = dict(ppid=int(f[1]), start=int(f[19]), comm=comm)
        row['unit'] = unit_of((d / 'cgroup').read_text(errors='replace'))
    except (OSError, ValueError, IndexError):
        return None
    try:
        row['cmd'] = (d / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', 'replace').strip()
    except OSError:
        row['cmd'] = ''
    return row


def table(proc=Path('/proc')):
    """{pid: row} of every live process (see _row)."""
    out = {}
    for d in proc.iterdir():
        if d.name.isdigit():
            row = _row(d)
            if row is not None:
                out[int(d.name)] = row
    return out


def kept(row):
    """True for a process that is never reaped: an agent or tmux."""
    from . import registry
    return row['comm'] in KEEP_COMMS or registry.classify_process(row['comm'], row['cmd']) is not None


def orphaned(tab):
    """{unit: [pid, ...]} of the worker scopes with no attached process (see the module text)."""
    units = {}
    for pid, row in tab.items():
        if row['unit']:
            units.setdefault(row['unit'], []).append(pid)
    live, links = set(), {}
    for unit, pids in units.items():
        for pid in pids:
            row = tab[pid]
            if kept(row):
                live.add(unit)
                continue
            parent = tab.get(row['ppid'])
            if row['ppid'] <= 1:
                continue
            if parent is None:
                live.add(unit)  # the parent is gone or cannot be read: not known to be orphaned
            elif parent['unit'] == unit or (parent['unit'] is None and parent['comm'] == MANAGER):
                continue
            elif parent['unit'] is None:
                live.add(unit)
            else:
                links.setdefault(unit, set()).add(parent['unit'])
    grew = True
    while grew:  # a scope whose launcher sits in an attached scope is attached too
        grew = False
        for unit, parents in links.items():
            if unit not in live and parents & live:
                live.add(unit)
                grew = True
    return {u: sorted(p) for u, p in units.items() if u not in live}


def _still(proc, pid, row):
    """True when pid is still the process of row: same start time, same scope."""
    now = _row(proc / str(pid))
    return now is not None and now['start'] == row['start'] and now['unit'] == row['unit']


def _signal(proc, tab, pids, sig, signal_fn):
    me = os.getpid()
    for pid in pids:
        if pid != me and _still(proc, pid, tab[pid]):
            try:
                signal_fn(pid, sig)
            except OSError:
                pass


def reap(unit, proc=Path('/proc'), signal_fn=os.kill, sleep=time.sleep, grace=None, rounds=ROUNDS):
    """Kill every process of unit if it is still orphaned. Returns None when it is not (a
    scope that changed since the caller read it is left alone), else dict(unit, procs, left):
    the (pid, command) pairs that got a signal, and the pids still in the scope at the end."""
    grace = GRACE if grace is None else grace
    tab = table(proc)                       # read again right before the kill
    pids = orphaned(tab).get(unit)
    if not pids:
        return None
    seen = {pid: tab[pid]['cmd'][:160] or tab[pid]['comm'] for pid in pids}
    _signal(proc, tab, pids, signal.SIGTERM, signal_fn)
    waited = 0.0
    while waited < grace:
        sleep(0.2)
        waited += 0.2
        if not any(r['unit'] == unit for r in table(proc).values()):
            break
    left = []
    for _ in range(rounds):
        tab = table(proc)
        left = sorted(pid for pid, r in tab.items() if r['unit'] == unit)
        if not left:
            break
        if unit not in orphaned(tab):
            break                           # it is attached now: never KILL a live worker
        for pid in left:
            seen.setdefault(pid, tab[pid]['cmd'][:160] or tab[pid]['comm'])
        _signal(proc, tab, left, signal.SIGKILL, signal_fn)
        sleep(0.1)
    else:
        left = sorted(pid for pid, r in table(proc).items() if r['unit'] == unit)
    return dict(unit=unit, procs=sorted(seen.items()), left=left)


def sweep(proc=Path('/proc'), dry=False, signal_fn=os.kill, sleep=time.sleep, grace=None, env=None):
    """The watchdog pass. Returns (reaped, failed): the scopes with no process left, and the
    scopes that still hold a process after the kill (the next pass tries them again). dry:
    only the scopes it would reap, as reaped, with no signal sent."""
    if not enabled(env):
        return [], []
    tab = table(proc)
    found = orphaned(tab)
    if dry:
        return [dict(unit=u, procs=[(p, tab[p]['cmd'][:160] or tab[p]['comm']) for p in pids], left=[])
                for u, pids in sorted(found.items())], []
    reaped, failed = [], []
    for unit in sorted(found):
        res = reap(unit, proc, signal_fn, sleep, grace)
        if res is not None:
            (failed if res['left'] else reaped).append(res)
    return reaped, failed


def describe(res):
    """One line for a reaped scope: its unit and the commands of its processes."""
    cmds = '; '.join(f"pid {pid} ({cmd[:80]})" for pid, cmd in res['procs'][:5])
    more = f" and {len(res['procs']) - 5} more" if len(res['procs']) > 5 else ''
    return f"{res['unit']}: {len(res['procs'])} process(es): {cmds}{more}"
