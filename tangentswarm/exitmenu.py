"""Claude's /exit menu 'Background work is running' (tangentswarm #366).

On 2026-12-07 six Project 6 workers sat for about 3.5 hours on this menu:

    Background work is running
    ...
    1. Exit and stop tasks
    2. Move to background and exit
    3. Stay

Each had started its own wait-for-Codex shell (before #307 forbade that), and then got /exit.
Nothing relayed their Codex findings, and the status views showed the windows as idle.

The rules:

  1. The menu is a blocked screen, not an idle one: tmux_status and livestate show it as
     'blocked', and the sanity check reports it (rule exit-menu).
  2. The park step answers it (parking.park, so the close step, the board-event park and the
     backup pass all do): it picks 'Exit and stop tasks' when every process that Claude
     still runs (MCP servers left out) is a watcher (WATCHERS: shells, sleep, gh, ...), the
     waits #307 forbids. The park records the session first, so swarm-resume (parking.wake)
     can bring it back. Any other process (a test, a build, a server) is real work: the menu
     is answered only when the worktree is clean and its HEAD is pushed (unpushed() is None;
     tangentswarm #406: a test run still queued for the test slot after the handoff). Then
     the work is committed and nothing is lost; the park note names what was stopped. A dirty
     or unpushed worktree needs a person.
  3. The backup pass (swarm-park --idle, a 5-minute timer) answers a menu that stayed for
     MENU_WAIT s, and tells the board owner once per spell when a pane stays on it for
     ALERT_AFTER s or more (stall.send, the "tell me right away" channel).
"""
import os
import re
import subprocess

MENU_WAIT = int(os.environ.get('SWARM_EXIT_MENU_WAIT', '120'))      # s on the menu before the backup answers it
ALERT_AFTER = int(os.environ.get('SWARM_EXIT_MENU_ALERT', '300'))   # s on the menu before the owner alert
# the commands of a wait-for-Codex or wait-for-CI watcher: nothing in them is work to keep
WATCHERS = frozenset({'bash', 'sh', 'dash', 'zsh', 'fish', 'sleep', 'gh', 'timeout', 'tail', 'watch',
                      'inotifywait', 'curl', 'jq', 'grep', 'sed', 'awk', 'date', 'head', 'cat', 'wc', 'tr',
                      'cut', 'sort', 'true', 'test', 'env'})
EXIT_RE = re.compile(r'^\s*(?P<sel>❯|>|›)?\s*(?P<n>\d)\.\s+Exit and stop tasks\b')
EXIT_OPTION = 'Exit and stop tasks'
NOT_IN_TABLE = 'is not in the process table'


def on_menu(screen):
    """True when screen (plain or with escapes) is Claude's live /exit menu."""
    from . import agents
    b = agents.blocking_screen(agents.strip_ansi(screen or ''), 'claude')
    return bool(b) and b['kind'] == 'exit_menu'


def option(screen):
    """(digit, selected) of the 'Exit and stop tasks' line of the menu, or None."""
    from . import agents
    for line in reversed(agents.strip_ansi(screen or '').split('\n')):
        m = EXIT_RE.match(line)
        if m:
            return m.group('n'), bool(m.group('sel'))
    return None


def keys(screen):
    """The key that picks 'Exit and stop tasks': Enter when the menu cursor is on it, else
    its digit. None when the line is not on the screen."""
    o = option(screen)
    if not o:
        return None
    return 'Enter' if o[1] else o[0]


def background(table, pid):
    """The command names of what Claude pid still runs, MCP servers left out (sorted, unique)."""
    from .parking import split_children
    _, other = split_children(table, pid)
    return sorted({(table[c].get('comm') or '?') for c in other})


def work(table, pid):
    """The command names of what Claude pid still runs that are not watchers (sorted, unique)."""
    return [n for n in background(table, pid) if n not in WATCHERS]


def problem(table, pid, cwd=None):
    """None when the menu may be answered, else why not. It may be answered when Claude pid runs
    only watchers (or nothing) besides its MCP servers, or (cwd given; tangentswarm #406) when
    the worktree at cwd is clean and its HEAD is pushed: then the work is committed, and the
    rest (a queued test run, say) is not needed."""
    from .registry import as_pid
    pid = as_pid(pid)  # tangentswarm #475: the table is keyed by int; ps gives a str
    if pid not in table:
        return f"Claude pid {pid} {NOT_IN_TABLE}"
    w = work(table, pid)
    if not w:
        return None
    why = f"Claude still runs work that is not a watcher ({', '.join(w)[:80]})"
    held = unpushed(cwd) if cwd else 'its worktree is unknown'
    return f"{why}, and {held}" if held else None


def _git(cwd, *args):
    try:
        r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f"{type(e).__name__}"
    return r.returncode, r.stdout.strip()


def unpushed(cwd):
    """tangentswarm #406: None when the git worktree at cwd is clean (no change, no untracked
    file, whatever the git config says) and its HEAD is on its upstream (or origin/<branch>), else why not. Local refs only:
    no network. Read right before each menu key (parking.menu_problem)."""
    rc, _ = _git(cwd, 'rev-parse', '--show-toplevel')
    if rc:
        return f"{cwd} is not a git worktree"
    # Codex on PR #421: the flags are explicit, so no git config (status.showUntrackedFiles=no,
    # submodule.<name>.ignore, diff.ignoreSubmodules) can hide unfinished work from this check
    rc, out = _git(cwd, 'status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none')
    if rc:
        return "git status failed in its worktree"
    if out:
        return f"its worktree has uncommitted changes ({len(out.splitlines())} paths)"
    rc, branch = _git(cwd, 'symbolic-ref', '-q', '--short', 'HEAD')
    if rc or not branch:
        return "its worktree is not on a branch"
    rc, up = _git(cwd, 'rev-parse', '--verify', '-q', '@{upstream}')
    if rc or not up:
        rc, up = _git(cwd, 'rev-parse', '--verify', '-q', f'refs/remotes/origin/{branch}')
    if rc or not up:
        return f"its branch {branch} was never pushed"
    rc, _ = _git(cwd, 'merge-base', '--is-ancestor', 'HEAD', up)
    if rc:
        return f"its branch {branch} has commits that are not pushed"
    return None


def alert_text(pane, window, where, minutes, why):
    return (f"A worker Claude sits on Claude's /exit menu 'Background work is running' in tmux pane {pane} "
            f"(window {window}{', ' + where if where else ''}) for {minutes} minutes. "
            f"The swarm did not answer the menu: {why}. "
            f"Commit and push the work, or answer it by hand: '1. Exit and stop tasks' stops its background work; the swarm then resumes "
            f"the worker when work comes back (swarm-resume).")


def on_menu_panes(ops=None):
    """[{pane, window, cwd, repo, branch}] of the Claudes in the agents tmux session that sit on
    the /exit menu now. For the sanity check (rule exit-menu)."""
    from . import parking, sanity
    ops = ops or parking.Ops()
    out = []
    from .agents import Listing
    look = Listing()  # tangentswarm #967: one ps for all panes
    for p in parking.list_panes(ops):
        if p['dead'] or p['session'] != parking.SESSION:
            continue
        with look:
            agent, pid = ops.agent(p['pane'])
        if agent != 'claude' or not pid:
            continue
        if not on_menu(ops.plain(ops.raw(p['pane']))):
            continue
        cwd = ops.cwd_of(int(pid))
        root = sanity.worktree_root(cwd) if cwd else None
        repo, branch = sanity.git_info(root) if root else (None, None)
        out.append(dict(pane=p['pane'], window=p['window'], cwd=root or cwd or '', repo=repo or '',
                        branch=branch or ''))
    return out


REAL_ON_MENU_PANES = on_menu_panes  # tests patch on_menu_panes (no real tmux); this keeps the real one
