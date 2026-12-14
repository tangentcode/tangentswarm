"""Claude's trust prompt (tangentswarm #585).

A new Claude in a folder that its config does not trust stops on this prompt (Claude Code
2.1.346; tests/fixtures/claude_trust_2_1_346.ansi):

     Accessing workspace:
     /home/memnar/ver/minbot.minbot-acts-only-through
     Quick safety check: Is this a project you created or one you trust? ...
     This folder is part of the repository at:
     /home/memnar/ver/minbot
     Saying yes trusts that whole repository, including anything added there later, ...
     > No, exit
       Yes, I trust this folder and its repository
     enter to confirm - esc to cancel

On 2026-12-13 the worker of tangentcode/minbot #7 sat on it for 14 hours with no brief. It
was started by a swarm from before the pre-trust of #549, and the run again of its launch
found "another Claude is live" and did nothing.

The rules:

  1. The swarm pre-trusts the worktree before each launch (trust.py). Claude 2.1.346 still
     reads projects[<worktree path>].hasTrustDialogAccepted, so the key is the worktree path.
  2. When the prompt shows anyway, whoever finds it answers Yes: the launch while it waits for
     the prompt (swarm_parking.wait_ready), the run again of a Project 6 launch that finds the
     worker on the prompt (p6launch), and the pane watcher (panewatch). The brief line follows
     from the launch.
  3. Yes only for a swarm worker tree: a linked git worktree ~/ver/<repo>.<slug>
     (slots.WORKTREE_PARENT), and only when the folder and the repository that the prompt
     names are that tree and a folder in ~/ver. Any other prompt is left for a person.
  4. The cursor starts on 'No, exit', so a bare Enter closes Claude. The answer moves the
     cursor with Down or Up, reads the screen again, and sends Enter only when the cursor is
     on the Yes line and the prompt is still up. Each screen that is read is checked in full
     before the next key: it is the prompt, and rule 3 still allows it.
  5. One answer at a time per pane (resumedialog.pane_lock: the same lock as the resume
     dialog, so two answers of any dialog never type into one pane together). The screen is
     read only after the lock is held.
  6. Each answer is logged (eventdb event 'trust-prompt'). An answer that fails is a failed
     launch: the coordinator bot of the board is told through its needs-input hook
     (launches.trust_needs_input), and the launch is run again.
"""
import os
import re
import time

from . import resumedialog

YES = 'Yes'
NO = 'No'
# "> No, exit", "  Yes, I trust this folder and its repository", "> 1. Yes, proceed"
OPTION_RE = re.compile(r'^\s*(?P<sel>❯|>|›)?\s*(?:\d\.\s+)?(?P<label>Yes|No),')
WORKSPACE_RE = re.compile(r'^\s*Accessing workspace:\s*$')
REPO_RE = re.compile(r'^\s*This folder is part of the repository at:?\s*$')
KEY_WAIT = 1.0  # s after a key before the screen is read again
MAX_MOVES = 3   # cursor keys before the answer gives up (the prompt has two lines)


def _plain(screen):
    from . import agents
    return agents.strip_ansi(screen or '')


def on_prompt(screen):
    """True when screen (plain or with escapes) is Claude's live trust prompt."""
    from . import agents
    b = agents.blocking_screen(_plain(screen), 'claude')
    return bool(b) and b['kind'] == 'trust_prompt'


def options(screen):
    """{label: (line number, selected)} of the prompt's Yes and No lines (the lowest of each)."""
    out = {}
    for i, line in enumerate(_plain(screen).split('\n')):
        m = OPTION_RE.match(line)
        if m:
            out[m.group('label')] = (i, bool(m.group('sel')))
    return out


def _path_after(lines, head_re):
    """The path under the last header line that matches head_re: the lines that follow it (a
    long path wraps), joined, up to an empty line or a line of text. None with no header."""
    at = None
    for i, line in enumerate(lines):
        if head_re.match(line):
            at = i
    if at is None:
        return None
    i = at + 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    parts = []
    while i < len(lines) and lines[i].strip() and (not parts or ' ' not in lines[i].strip()):
        parts.append(lines[i].strip())
        i += 1
    path = ''.join(parts)
    return path if path.startswith('/') else None


def paths(screen):
    """(workspace, repository): the two folders that the prompt names, or None for each one
    that is not on the screen (an older Claude names no repository)."""
    lines = _plain(screen).split('\n')
    return _path_after(lines, WORKSPACE_RE), _path_after(lines, REPO_RE)


def _parent(parent=None):
    if parent is None:
        from . import slots
        parent = slots.WORKTREE_PARENT  # read at call time: tests move it
    return os.path.realpath(str(parent))


def tree_refusal(wt, parent=None):
    """Why the swarm does not say Yes for folder wt, or None when wt is a swarm worker tree:
    a linked git worktree <parent>/<repo>.<slug> (rule 3). The screen is not read."""
    from . import board
    if not wt:
        return 'the folder of the pane is not known'
    parent, real = _parent(parent), os.path.realpath(str(wt))
    if os.path.dirname(real) != parent:
        return f"{real} is not a folder in {parent}"
    if '.' not in os.path.basename(real).strip('.'):
        return f"{real} is not a worker tree named <repo>.<slug>"
    d = board.tree_gitdir(real)
    if d is None or not d.is_dir():
        return f"{real} is not a linked git worktree"
    return None


def refusal(wt, screen, parent=None):
    """Why the swarm does not say Yes to this prompt for folder wt, or None (rule 3)."""
    why = tree_refusal(wt, parent)
    if why:
        return why
    parent, real = _parent(parent), os.path.realpath(str(wt))
    workspace, repo = paths(screen)
    if workspace is not None and os.path.realpath(workspace) != real:
        return f"the prompt is for {workspace}, not for {real}"
    if repo is not None and os.path.dirname(os.path.realpath(repo)) != parent:
        return f"Yes would trust the repository {repo}, which is not a folder in {parent}"
    return None


def answer(read, send, sleep=time.sleep, *, pane, wt, lock_wait=None, parent=None):
    """Answer the trust prompt of pane with Yes, under its lock (rule 5). read() -> the pane's
    screen now; send(key) sends one tmux key; wt is the folder the pane's Claude runs in.
    Returns None when the screen is not the prompt (another caller may just have answered it),
    else {'answered', 'refused', 'why', 'keys'}: answered is True only when the prompt is gone
    after the keys; refused is True when rule 3 forbids the answer (no key was sent)."""
    why = tree_refusal(wt, parent)  # before the lock: a folder that is not ours is never typed into
    if why:
        return dict(answered=False, refused=True, why=why, keys=[]) if on_prompt(read()) else None
    with resumedialog.pane_lock(pane, lock_wait) as got:
        if not got:
            wait = resumedialog.LOCK_WAIT if lock_wait is None else lock_wait
            return dict(answered=False, refused=False, keys=[],
                        why=f"another answer held the pane {pane} for {wait:.0f}s")
        return _answer(read, send, sleep, wt, parent)


def _answer(read, send, sleep, wt, parent):
    screen = read()  # read only now that the lock is held
    if not on_prompt(screen):
        return None
    out = dict(answered=False, refused=False, why='', keys=[])
    while True:
        # Every key goes to a screen that was checked as a whole: it is the prompt, rule 3
        # allows it, and the cursor is where the key needs it. Codex on PR #589: a pane that
        # was started again in another folder during KEY_WAIT shows another trust prompt, and
        # the check of the first screen says nothing about that one.
        if not on_prompt(screen):
            out['why'] = 'the prompt went away after a cursor key and before Enter'
            return out
        why = refusal(wt, screen, parent)
        if why:
            out.update(refused=True, why=why)
            return out
        opts = options(screen)
        if YES not in opts:
            out['why'] = "no 'Yes' line on the prompt"
            return out
        at, selected = opts[YES]
        if selected:
            break
        cursor = [i for i, sel in opts.values() if sel]
        if not cursor:
            out['why'] = 'no cursor on the prompt'
            return out
        if len(out['keys']) >= MAX_MOVES:
            out['why'] = f"the cursor did not reach the Yes line after {MAX_MOVES} keys"
            return out
        key = 'Down' if at > cursor[0] else 'Up'
        send(key)
        out['keys'].append(key)
        sleep(KEY_WAIT)
        screen = read()  # rule 4: read again, and check all of it again, before the next key
    send('Enter')
    out['keys'].append('Enter')
    sleep(KEY_WAIT)
    out['answered'] = not on_prompt(read())
    out['why'] = f"{os.path.realpath(str(wt))} is a swarm worker tree" if out['answered'] else \
        'the prompt stayed after Enter on the Yes line'
    return out


def note(res):
    """One line about an answer() result. No parentheses: the launch puts it after the not-ready
    reason, whose hint stuck.BLOCKED_RE reads up to the last one."""
    if res is None:
        return "not on Claude's trust prompt"
    keys = ' '.join(res['keys']) or 'no key'
    if res['answered']:
        return f"answered Claude's trust prompt with Yes: {res['why']}; keys: {keys}"
    if res.get('refused'):
        return f"did not answer Claude's trust prompt: {res['why']}" + (f"; keys: {keys}" if res['keys'] else '')
    return f"tried to answer Claude's trust prompt with Yes: {res['why']}; keys: {keys}"


def log(res, pane, source, pr=None, repo=None):
    """Record the answer (rule 6). Never raises."""
    if res is None:
        return
    from . import eventdb
    eventdb.log_event('trust-prompt', source=source, action='answered' if res['answered'] else 'not-answered',
                      pr=pr, actor=pane, repo=repo, notes=[note(res)],
                      detail={'keys': res['keys'], 'refused': bool(res.get('refused'))})


def answer_pane(pane, source, wt, capture=None, sendkey=None, sleep=time.sleep, pr=None, repo=None):
    """answer() on a tmux pane, logged. Returns the result (None: not on the prompt)."""
    from . import tmux
    capture = capture or (lambda: tmux.capture_pane(pane, escapes=True))
    sendkey = sendkey or (lambda k: tmux.run_checked([tmux.TMUX, 'send-keys', '-t', pane, k]))
    res = answer(capture, sendkey, sleep, pane=pane, wt=wt)
    log(res, pane, source, pr=pr, repo=repo)
    return res
