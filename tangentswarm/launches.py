"""swarm-launch: start a worker Claude, and read worker memory live.

swarm-start-scoped exits 3 ("held") when the worker slice is short of memory. There is no
held-launch list any more (Michal 2026-11-15 6:44 PM ET, tangentswarm #40: the Backlog
column is the queue): the launcher checks live capacity before it makes anything, and a
start that memory still holds stays the PR's unstarted record, which the cascade retries
when capacity is free.

Memory is read live on every check: the slice's MemoryCurrent, MemoryHigh and
MemoryMax from systemd, its memory.stat from the cgroup, and MemAvailable from
/proc/meminfo. Nothing assumes a fixed slice size. The slice's use is MemoryCurrent less
its reclaimable memory (the file cache and the reclaimable slab; tangentswarm #550). The
admission rule is the same as swarm-start-scoped's.

    swarm-launch BRANCH [WINDOW] [--pr N] [--brief FILE]   start a worker
    swarm-launch --memory                                  print the worker memory
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import localcfg

HOME = Path.home()
BIN = Path(os.environ.get('SWARM_TICK_BIN', str(HOME / 'bin')))
SLICE = os.environ.get('SWARM_SLICE', 'swarm-workers.slice')
MB = 1024 ** 2
FLOOR = 700 * MB              # headroom under MemoryHigh (swarm-start-scoped's rule)
AVAIL_MIN = int(1.5 * 1024 ** 3)  # host MemAvailable must exceed this (same rule)
HELD = 3
LOAD_PER_CPU = float(os.environ.get('SWARM_LOAD_PER_CPU', '1.5'))  # 5-min load per CPU that holds starts


# ---------------------------------------------------------------------------
# memory, read live

def _systemctl_show(slice_):
    r = subprocess.run(['systemctl', '--user', 'show', slice_, '-p', 'MemoryCurrent', '-p', 'MemoryHigh',
                        '-p', 'MemoryMax', '-p', 'ControlGroup', '-p', 'ActiveState'],
                       capture_output=True, text=True, timeout=30)
    return r.stdout


CGROUP_ROOT = Path('/sys/fs/cgroup')
RECLAIMABLE = ('active_file', 'inactive_file', 'slab_reclaimable')  # memory.stat keys the kernel can free


def _memory_stat(cgroup):
    """The text of the memory.stat of cgroup (systemd's ControlGroup path); '' when it cannot be read."""
    if not cgroup or not cgroup.startswith('/'):
        return ''
    try:
        return (CGROUP_ROOT / cgroup.lstrip('/') / 'memory.stat').read_text()
    except OSError:
        return ''


def reclaimable(stat_text):
    """The bytes of a memory.stat that the kernel frees under pressure: the file cache on the
    file LRU lists and the reclaimable slab (tangentswarm #550). shmem is not in it: it is on
    the anon lists. Bad or missing lines count as 0, so an unreadable memory.stat frees nothing."""
    total = 0
    for line in (stat_text or '').splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in RECLAIMABLE and parts[1].isdigit():
            total += int(parts[1])
    return total


def in_use(current, stat_text):
    """The memory that a slice cannot give back: MemoryCurrent less reclaimable(memory.stat).
    This is the number for a hold decision (tangentswarm #550: MemoryCurrent alone counted
    1.5 GB of file cache and 0.4 GB of slab, and held starts with almost no Claude running)."""
    return max(0, current - reclaimable(stat_text))


def _meminfo():
    return Path('/proc/meminfo').read_text()


def parse_limit(v):
    """systemd prints 'infinity' or '[not set]' for no limit."""
    return int(v) if v and v.isdigit() else None


def slice_down(vals):
    """True when the properties vals (systemctl show) are of a slice that does not run: systemd
    answered, MemoryCurrent is '[not set]' and the slice is not active (tangentswarm #1013: the
    user manager was stopped, and nothing had started the slice again). No process is in it, so
    it uses 0 bytes; the next systemd-run --slice starts it. An empty answer (no user bus) or an
    active slice with no number is not this: its use is unknown."""
    return (vals.get('MemoryCurrent', '').strip() == '[not set]'
            and vals.get('ActiveState', 'inactive').strip() in ('inactive', 'failed'))


def memory(show=_systemctl_show, meminfo=_meminfo, loadavg=os.getloadavg, cpus=os.cpu_count, stat=_memory_stat):
    """{current, total, cache, high, max, avail} in bytes (high/max are None when unlimited), and
    the host {load, cpus} (tangentswarm #44: starts are admitted on CPU load too). current is the
    slice's memory in use (in_use: no file cache, no reclaimable slab), total is MemoryCurrent and
    cache is the difference (tangentswarm #550). When memory.stat cannot be read, current is total.
    A slice that does not run uses 0 bytes (slice_down)."""
    vals = dict(line.split('=', 1) for line in show(SLICE).splitlines() if '=' in line)
    info = {line.split(':')[0]: int(line.split()[1]) * 1024 for line in meminfo().splitlines()
            if line.startswith('MemAvailable:')}
    cur = 0 if slice_down(vals) else parse_limit(vals.get('MemoryCurrent'))
    if cur is None:
        raise RuntimeError(f"cannot read {SLICE} MemoryCurrent: {vals.get('MemoryCurrent')!r}")
    used = in_use(cur, stat(vals.get('ControlGroup', '').strip()))
    return dict(current=used, total=cur, cache=cur - used, high=parse_limit(vals.get('MemoryHigh')), max=parse_limit(vals.get('MemoryMax')),
                avail=info.get('MemAvailable', 0), load=list(loadavg()), cpus=cpus() or 1)


def headroom(m):
    limit = m['high'] or m['max']
    return None if limit is None else limit - m['current']


def load_max(cpus):
    return LOAD_PER_CPU * (cpus or 1)


def cpu_admits(m):
    """The 5-minute load average is under LOAD_PER_CPU per CPU (True when m has no load)."""
    load = m.get('load')
    return not load or load[1] < load_max(m.get('cpus'))


def memory_admits(m):
    """The slice headroom and the host MemAvailable allow a start (True when m has no memory)."""
    if m.get('current') is None:
        return True
    room = headroom(m)
    return (room is None or room >= FLOOR) and m['avail'] > AVAIL_MIN


def admits(m):
    return memory_admits(m) and cpu_admits(m)


def hold_why(m):
    """Why admits(m) is False, or ''. It names the rule that failed (tangentswarm #955: a CPU hold
    was logged as "worker memory holds starts" for 40 minutes)."""
    why = []
    if not cpu_admits(m):
        cpus = m.get('cpus') or 1
        why.append(f"CPU load {m['load'][1]:.2f} over {load_max(cpus):.1f} ({cpus} CPUs, 5-minute load)")
    if not memory_admits(m):
        why.append(f"worker memory holds starts ({describe(m)})")
    return '; '.join(why)


def start_room(m, starting=0):
    """(starts, why): how many platform starts the host state m admits now, and why none when 0
    (tangentswarm #955). admits(m) must pass. Then each start needs p6cap.LOAD_PER_START of the
    room between the 1-minute load and load_max; starting (the starts that the load does not
    show yet, startgate) takes its part first. starts is None (no limit) when m has no load."""
    from . import p6cap
    why = hold_why(m)
    if why:
        return 0, why
    if not m.get('load'):
        return None, ''
    cpus, load1 = m.get('cpus') or 1, m['load'][0]
    n = p6cap.load_starts(load1, load_max(cpus), starting)
    if n > 0:
        return n, ''
    extra = f" and {starting} start(s) that it does not show yet" if starting else ''
    return 0, (f"CPU load {load1:.2f} (1-minute){extra}: no room for a start under "
               f"{load_max(cpus):.1f} ({cpus} CPUs)")


def describe(m):
    def mb(v):
        return 'none' if v is None else f"{v // MB} MB"
    cache = f" (and {mb(m['cache'])} of reclaimable cache)" if m.get('cache') else ''
    load = m.get('load')
    cpu = (f"; CPU load {load[0]:.2f} (1-minute), {load[1]:.2f} (5-minute) on {m.get('cpus') or 1} CPUs "
           f"(holds at {load_max(m.get('cpus')):.1f})" if load else '')
    return (f"{SLICE} uses {mb(m['current'])}{cache} of MemoryHigh {mb(m['high'])} (MemoryMax {mb(m['max'])}), "
            f"headroom {mb(headroom(m))}; host MemAvailable {mb(m['avail'])}{cpu}")


# ---------------------------------------------------------------------------
# starting a worker

OLD_HELD = None  # the retired held-launch list (#40); None: the path the old code used (old_held())


def old_held():
    """Codex on PR #46: the old code wrote the list to $SWARM_HELD when it was set."""
    return OLD_HELD or Path(os.environ.get('SWARM_HELD', str(HOME / 'var' / 'swarm-held.json')))


def pr_of_branch(branch):
    """The open launch PR whose head is branch, or None (gh failed or no such PR)."""
    from . import gqlmeter
    from .launcher import REPO
    try:
        r = gqlmeter.run(['gh', 'pr', 'list', '-R', REPO, '--head', branch, '--state', 'open',
                          '--json', 'number', '--jq', '.[0].number'],
                         capture_output=True, text=True, timeout=60)
        out = r.stdout.strip()
        return int(out) if r.returncode == 0 and out.isdigit() else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def migrate_held(path=None, add=None, find_pr=None, warn=lambda s: None):
    """Once, at daemon start: each row of the retired held-launch list becomes its PR's
    unstarted record (the cascade's start retry starts it) (Codex on PR #46: a launch held
    before the upgrade had its retry only in that file). A row with no PR gets the open PR
    of its branch. A row that cannot be moved (no PR found, a bad row) stays in the file and
    is reported (warn) at every daemon start; the file goes only when nothing is left. An
    unreadable file is kept and reported. Returns the PR numbers moved."""
    path = path or old_held()
    try:
        rows = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        warn(f"retired held-launch list {path} is unreadable ({e}); kept, nothing migrated")
        return []
    if not isinstance(rows, list):
        warn(f"retired held-launch list {path} is not a list; kept, nothing migrated")
        return []
    if add is None:
        from . import slots
        add = slots.unstarted_add
    find_pr = find_pr or pr_of_branch
    moved, kept = [], []
    for r in rows:
        pr = None
        if isinstance(r, dict) and r.get('branch'):
            pr = r.get('pr') or find_pr(r['branch'])
        if not pr:
            kept.append(r)
            continue
        add(int(pr), branch=r['branch'], brief=r.get('brief') or '', issue=r.get('issue'))
        moved.append(int(pr))
    try:
        if kept:
            path.write_text(json.dumps(kept, indent=1))
            warn(f"retired held-launch list {path}: {len(kept)} row(s) with no open PR kept for a "
                 "person: " + ', '.join(str(r.get('branch') if isinstance(r, dict) else r) for r in kept))
        else:
            path.unlink()
    except OSError as e:
        warn(f"retired held-launch list {path}: could not update it ({e})")
    return moved


def clean_env(env=None):
    """The environment for swarm-start-scoped: without PYTHONPATH. The swarm-promoted daemon
    runs with PYTHONPATH=<its tangentswarm checkout>; inherited, it made swarm-start-scoped
    load that checkout's tangentswarm.registry instead of the deployed swarm-tmux one, and
    every launch crashed after the window was made (2026-11-15 03:44-03:51 ET, PRs #537-#542:
    "module 'tangentswarm.registry' has no attribute 'first_prompt_problem'")."""
    env = dict(os.environ if env is None else env)
    env.pop('PYTHONPATH', None)
    return env


def worktree_of(branch):
    """The worktree path that swarm-start-scoped uses for branch."""
    return localcfg.WORKTREES / (localcfg.MAIN_TREE_PREFIX + branch.replace('/', '-'))


def claude_live(branch, refuse=None):
    """The refusal text when a Claude already runs in the worktree of branch, else None
    (tangentswarm #151: a start there is refused, so it must not be retried)."""
    from . import workerprocs
    return (refuse or workerprocs.refuse_second_claude)(worktree_of(branch))


def start_scoped(branch, window=None, refuse=None, trust=None):
    """Run swarm-start-scoped. Returns (rc, json dict or {'refused': text}). A worktree that
    already has a live Claude is refused before anything runs (tangentswarm #40 item 8)."""
    why = claude_live(branch, refuse)
    if why:
        return 1, {'refused': why}
    # tangentswarm #549: swarm-start-scoped types the launch line and never trusted the worktree.
    # The trust entry is keyed by the path, so it is written before the worktree is made.
    from . import swarm_parking as sp
    trusted = (trust or sp.pretrust)(worktree_of(branch))
    r = subprocess.run([str(BIN / 'swarm-start-scoped'), branch, *([window] if window else [])],
                       capture_output=True, text=True, timeout=300, env=clean_env())
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        out = {'refused': (r.stderr or r.stdout).strip()[-300:] or f'rc={r.returncode}'}
    if isinstance(out, dict) and (trusted or {}).get('warning'):
        out['trust_warning'] = trusted['warning']
    return r.returncode, out


def brief_file(path):
    """tangentswarm #818: the path as a str when it is an absolute path to an existing file on
    one line, else None. Message text (an answer, a note) is never a brief file."""
    p = str(path or '')
    if not p or '\n' in p or '\r' in p or not os.path.isabs(p):
        return None
    try:
        return p if os.path.isfile(p) else None
    except (OSError, ValueError):
        return None


def brief_line(path):
    """The one line that points a new worker to its brief. tangentswarm #818: raises ValueError
    when path is not an existing brief file, so no caller can put message text in its slot."""
    from .gatechecks import AFTER_REPORT_RULE, DRIVER_RULE, NO_UI_RULE, RM_RULE, SCRATCH_RULE, SHOTS_RULE, STATUS_RULE
    if brief_file(path) is None:
        raise ValueError(f"not a brief file, so no brief line was sent: {str(path)[:120]!r}")
    return (f"Your brief is in {path}. Read the whole file first, then follow it. "
            "It names your branch, the issue, the tests and how to report. " + SCRATCH_RULE + " " + RM_RULE + " " + SHOTS_RULE
            + " " + NO_UI_RULE + " " + STATUS_RULE + " " + DRIVER_RULE + " " + AFTER_REPORT_RULE)


def trust_alert(pane, why, key, alert=None):
    """tangentswarm #549: one alert (once per key) for a worker that stopped on the trust prompt.
    The launch failed: the worker has no brief, and the prompt needs an answer by hand. Never
    raises: the caller reports the failed launch itself."""
    try:
        from . import alerts
        return (alert or alerts.alert)(
            f"A new worker stopped on the 'trust this folder' prompt in tmux pane {pane} ({key}): {why}. "
            "It has no brief. The swarm pre-trusts the worktree and answers the prompt for a swarm "
            "worker tree, so check why neither held (the trust warning, the Claude config, the "
            "'trust-prompt' event). Answer the prompt by hand: the start retry "
            "then sends the brief line.", key=f"trust-prompt:{key}")
    except Exception as e:
        print(f"trust-prompt alert for {key} not sent: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def trust_needs_input(repo, pr, pane, why, tell=None):
    """tangentswarm #585: the worker of repo#pr is on the trust prompt and the swarm did not
    answer it, so the coordinator bot of repo's board (MethBot on Project 6) is told through
    its needs-input hook (alerts.tell_methbot: once per repo, PR and question, marked only after
    a delivered POST, so a failed POST is tried again by the next run of the launch). Returns
    True when the bot took it, else why it was not sent. Never raises: the caller reports the
    failed launch itself."""
    question = (f"The worker of {repo}#{int(pr)} stopped on Claude's 'trust this folder' prompt in tmux pane "
                f"{pane} and has no brief. The swarm did not answer the prompt: {str(why)[:600]}. "
                "Answer the prompt with Yes, or close that Claude. The swarm runs the launch again "
                "and then sends the brief line.")
    try:
        from . import alerts
        return (tell or alerts.tell_methbot)('needs-input', repo, int(pr), question=question)
    except Exception as e:
        return f"{type(e).__name__}: {str(e)[:200]}"


def send_brief(pane, unit, path, host=None, alert=None):
    """Wait for the new Claude's empty prompt in its scope, then send one line that points to
    the brief. Raises when the prompt never came, so the caller keeps the brief for a retry.
    tangentswarm #549: a Claude on the trust prompt is one alert, too."""
    from . import swarm_parking as sp
    line = brief_line(path)  # tangentswarm #818: raises on a path that is not a brief file
    host = host or sp.Host()
    ok, why = sp.wait_ready(host, pane, unit)
    if not ok:
        if sp.trust_blocked(why):
            trust_alert(pane, why, unit or pane, alert)
        raise RuntimeError(why)
    host.tell(pane, line)


def tell_brief(pane, path):
    """Send the brief line to a Claude that the swarm did not start in this launch (no scope
    unit to wait on; tangentswarm #151). tell_agent waits for its empty prompt and raises when
    it is busy, so the start retry sends it later."""
    from .agents import tell_agent
    tell_agent(pane, brief_line(path))


def start_window(branch, pr, host=None):
    """The window to start PR pr's worker in (tangentswarm #404): the window that already has
    its pane in the worktree of branch (swarm_parking.worktree_window), else
    <code>-<PR>-<branch>. platform #458-#463: with no window given, swarm-start-scoped named the
    window by the bare branch slug when its own PR lookup failed, and made a second window in a
    worktree whose mn-<PR>- window still existed. When the panes cannot be read, the
    <code>-<PR>-<branch> name: swarm-start-scoped then reuses that window or refuses."""
    from . import board, swarm_parking as sp
    wt = worktree_of(branch)
    want = f"{board.window_code(PLATFORM)}-{int(pr)}-{sp.branch_slug(branch)}"
    try:
        return sp.worktree_window(host or sp.Host(), wt, want)
    except Exception:
        return want


PLATFORM = localcfg.MAIN_REPO  # the repo of swarm-launch's workers (worktree_of, start_window)


def launch(branch, window=None, pr=None, brief=None, start=start_scoped, send=send_brief, window_of=start_window,
           needs_input=trust_needs_input):
    """Start a worker. Returns (what, detail): what is 'launched', 'held' or 'refused'. With pr
    and no window, the window is window_of(branch, pr) (tangentswarm #404: the worktree's own
    window, never a second one). tangentswarm #585: a brief that was not sent because of a trust
    prompt that the swarm did not answer goes to the board's coordinator bot (needs_input)."""
    if window is None and pr:
        window = window_of(branch, pr)
    rc, out = start(branch, window)
    if rc == HELD and out.get('held'):
        return 'held', out  # no list: the caller keeps the PR's unstarted record
    if rc != 0:
        return 'refused', out
    if brief:
        try:
            send(out['pane'], out['unit'], brief)
        except Exception as e:  # Claude runs; only the first message failed
            out = dict(out, brief_error=str(e))
            from . import swarm_parking as sp
            if pr and sp.trust_blocked(e):
                out['trust_told'] = needs_input(PLATFORM, pr, out.get('pane'), str(e))
            return 'launched', out
    return 'launched', out


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-launch', description=__doc__.split('\n', 1)[0])
    ap.add_argument('branch', nargs='?')
    ap.add_argument('window', nargs='?')
    ap.add_argument('--pr', type=int)
    ap.add_argument('--brief', help='brief file; the new Claude is told to read it')
    ap.add_argument('--memory', action='store_true', help='print the worker memory and exit')
    a = ap.parse_args(argv)
    try:
        if a.memory:
            print(describe(memory()) + ('; admits a launch' if admits(memory()) else '; holds launches'))
            return 0
        if not a.branch:
            ap.error('BRANCH is required')
        if a.brief and not Path(a.brief).is_file():
            ap.error(f'{a.brief} is not a file')
        from . import slots, startgate
        k = startgate.key(PLATFORM, a.pr) if a.pr else str(worktree_of(a.branch))
        with slots.start_slot(k) as hold:  # tangentswarm #955: a start by hand uses the same gate
            if hold:
                what, out = 'held', dict(held=True, branch=a.branch, why=hold)
            else:
                what, out = launch(a.branch, a.window, a.pr, a.brief and str(Path(a.brief).resolve()))
                if what == 'launched':
                    startgate.started(k)
        print(json.dumps(dict(what=what, **out)))
        return {'launched': 0, 'held': HELD}.get(what, 1)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
        print(f"swarm-launch error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
