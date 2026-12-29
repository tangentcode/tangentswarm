"""swarm-tick: one deterministic pass of the tangentcode/platform swarm loop (no LLM).

A routine runs it every 15 minutes, so the board keeps moving without a person or a
bot holding it together by hand. Each pass:

  1. Reads Project 4 and every pane in the tmux session `agents`. Each pane that sits
     in a platform worktree gets one class:
       working     Claude shows "esc to interrupt" (stuck if its screen is unchanged
                   for STUCK_MINUTES)
       finished    Claude is idle at an empty prompt, the worktree is clean and the
                   local HEAD is the pushed PR head
       idle-dirty  Claude is idle, but the worktree is dirty or HEAD is not pushed
       asking      Claude is idle and its last lines end in a question
       input       Claude is idle with text typed in its prompt that was not sent (this pass submits it)
       menu        Claude shows a numbered choice menu (a permission prompt and so on)
       limit       Claude shows its usage-limit screen and continues by itself at the
                   reset (tangentswarm #611: its "esc to cancel" footer is not a menu)
       exited      a shell where Claude ran, while the PR is still open
  1b. For each open PR in In Progress or Auto Review whose body has no brief section,
     writes the coordinator's brief file into the body (tangentswarm.brief). A PR with
     no brief file is reported for judgment.
  2. For an In Progress PR whose Claude is finished, with no open Codex findings and a
     head that merges cleanly onto origin/main: marks the PR ready, moves the card to
     Auto Review and posts "@codex review" (once per head).
  3. (Retired by methodology#56: Ready PRs get no gate. Only the flow step's one pulled
     PR is gated.)
  3b. (Retired by tangentswarm #40: there is no held-launch list; the Backlog column is
     the queue, and the cascade retries a launched PR's worker start.)
  4. Runs `active-gate --sweep --demote --promote-missing` (one board read, #968).
  4b. Each flow-column PR that does not belong to exactly one Active issue: flag it to Needs
     Input, retarget it to its refiled issue, reopen its closed issue, link the issue its Refs
     line, title or branch names, or file one (tangentswarm #264, #407, tangentswarm.oneactive).
  5. Runs one swarm-flow step (tangentswarm.flow): move each gated Merging PR on by its
     label (Human Review or Ready, tangentswarm #210), and pull one Ready PR into Merging.
  6. Closes every tmux window in session `agents` that belongs to a MERGED or CLOSED
     PR (the numbered name, a legacy name without the number, or a pane in that
     branch's worktree), except a window whose foreground command is claude or node,
     or whose worktree has uncommitted or unpushed changes. Then prints one "did: ..."
     line per change, then one line per item that needs judgment:
     "#PR %pane window: reason". With nothing done and nothing to judge it prints nothing.

--dry-run changes nothing on GitHub, the board or tmux, and writes no state file. It
prints "would: ..." for steps 2-6 instead (pending-promote --dry-run may still write
its /tmp relay files).
--verbose also prints every pane's class and the full output of each tool.

Hard rules, enforced here: it never merges, never deploys, never types new text into
a pane, never types over a menu, never kills a process, never closes a window whose
foreground command is claude or node, and never reads a credential file. When a Claude
is idle with text already typed in its prompt (a relay that was not sent), it submits
that text by pressing Enter. GitHub access goes through `gh`. Card moves
into Human Review go only through hr-gate.
Every change and tool output is appended to ~/.local/state/swarm-tick/tick.log.
Exit 0 = pass finished (items may still need judgment), 2 = tool error.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import board, brief, codexcarry, codexsummary, flow, gatelock, gitahead, localcfg, negation, usagelimit

ET = ZoneInfo('America/New_York')
HOME = Path.home()
BIN = Path(os.environ.get('SWARM_TICK_BIN', str(HOME / 'bin')))
STATE_DIR = Path(os.environ.get('SWARM_TICK_STATE', str(HOME / '.local' / 'state' / 'swarm-tick')))
LOCK = HOME / '.cache' / 'swarm-tick.lock'
MN_STATE = HOME / '.local' / 'state' / 'mn-workflow' / 'state.json'
PARK_REGISTRY = HOME / 'var' / 'swarm-parked.tsv'
PLATFORM_GIT = localcfg.MAIN_CLONE
REPO = localcfg.MAIN_REPO
SESSION = os.environ.get('SWARM_TICK_SESSION', 'agents')
CODEX = 'chatgpt-codex-connector'
PRIORITY_MILESTONES = {m.strip().lower() for m in
                       (os.environ['SWARM_PRIORITY_MILESTONES'].split(',') if 'SWARM_PRIORITY_MILESTONES' in os.environ
                        else localcfg.words('project', 'priority_milestones')) if m.strip()}
WORKING_COLS = ('In Progress', 'Auto Review')
LATER_COLS = ('Pending', 'Human Review', 'Done', 'Canceled')
SHELLS = {'bash', 'sh', 'zsh', 'fish', 'dash'}
STUCK_MINUTES = 20
SETTLE = 1.5

# ---------------------------------------------------------------------------
# pure helpers (unit-tested without tmux or GitHub)

BUSY_RE = re.compile(r'esc to interrupt|ctrl\+c to interrupt', re.I)
MENU_RE = re.compile(r'^\s*[❯>]\s*1\.\s|Enter to confirm|Esc to cancel|'
                     r'^\s*Do you want to (?:proceed|make this edit|create|run|allow)', re.M | re.I)
WINDOW_PR_RE = re.compile(r'^[a-z/]+-(\d+)-')
DIGITS_RE = re.compile(r'\d+')
SCAFFOLD_RE = re.compile(r'^Start #\d+\s*$')


def _bars(lines):
    return [i for i, line in enumerate(lines) if '─' in line and len(line.replace('─', '').strip()) < 15]


def _above_input(screen):
    lines = screen.rstrip('\n').split('\n')
    bars = _bars(lines)
    top = bars[-2] if len(bars) >= 2 else len(lines)
    body = [l.strip() for l in lines[:top] if l.strip()]
    return [l for l in body if not l.startswith(('⎿', '✻', '● Compacted', '●  Compacted'))]


def message_tail(screen, n=4):
    """The last n non-empty lines above Claude's input box."""
    return _above_input(screen)[-n:]


def last_message(screen):
    """Lines of Claude's last message: from the last '●' bullet to the input box."""
    body = _above_input(screen)
    starts = [i for i, l in enumerate(body) if l.startswith('●')]
    return body[starts[-1]:] if starts else body[-12:]


# "no decision needed" and "not waiting on Michal" ask nothing (tangentswarm #886).
ASK_RE = negation.Asks(r'\?\s*$|(?P<noun>decision needed)|^\W*you:|do you want|should i\b|would you like|^not done\b|'
                       r'(?P<verb>waiting (?:on|for) (?:you|' + localcfg.HUMAN_RE + r')|\bstill owed\b|'
                       r'\bblocked (?:on|by)\b)')


def question_line(screen):
    """The line where Claude's last message asks for a decision or an action, else None."""
    prev = ''
    for line in last_message(screen):
        # a line that starts with a small letter is the wrapped rest of the line before it
        if ASK_RE.search(line, before=prev + ' ' if line[:1].islower() else ''):
            return line.lstrip('●- ').strip()
        prev = line
    return None


def typed_prompt(screen):
    """Text currently typed in Claude's input box, or '' if the box is empty or missing."""
    lines = screen.rstrip('\n').split('\n')
    bars = _bars(lines)
    if len(bars) < 2:
        return ''
    block = [l for l in lines[bars[-2] + 1:bars[-1]]]
    if not block:
        return ''
    first = block[0].lstrip()
    if first.startswith('❯'):
        first = first[1:].lstrip()
        block = [first, *block[1:]]
    return '\n'.join(block).strip()


def classify_screen(screen, prompt_blank):
    """Class of a live Claude screen: working, limit, menu, input, asking or idle.
    A blank prompt wins over 'input' only after the ghost suggestion is masked (input_view)."""
    tail = '\n'.join(screen.rstrip('\n').split('\n')[-40:])
    if BUSY_RE.search(tail):
        return 'working'
    if usagelimit.on_screen(tail):  # tangentswarm #611: before 'menu', which it also looks like
        return 'limit'
    if MENU_RE.search(tail):
        return 'menu'
    if question_line(screen):
        return 'asking'
    if not prompt_blank:
        return 'input'
    return 'idle'


def screen_key(screen):
    """Hash of a screen without its spinner/timer line and digits, to spot a stuck Claude."""
    lines = [l for l in screen.split('\n') if not BUSY_RE.search(l)]
    return hashlib.sha256(DIGITS_RE.sub('', '\n'.join(lines)).encode()).hexdigest()[:16]


def window_pr(window):
    """PR number from a window name such as code-382-avo-youtube-publish or ptw-352-..."""
    m = WINDOW_PR_RE.match(window or '')
    return int(m.group(1)) if m else None


def normalize_pane_path(path):
    """Strip tmux's ' (deleted)' suffix from a pane path."""
    return (path or '').removesuffix(' (deleted)')


def is_platform_worktree_path(path):
    """True if path is ~/ver/platform or a ~/ver/platform.<slug> worktree (possibly deleted)."""
    p = normalize_pane_path(path)
    root = str(PLATFORM_GIT)
    return p == root or p.startswith(root + '.') or p.startswith(root + '/')


def branch_slug(branch):
    return (branch or '').replace('/', '-')


def window_matches_pr(window, path, pr):
    """True if this agents window belongs to the PR: numbered name, legacy name, or worktree path."""
    number = pr['number']
    slug = branch_slug(pr.get('branch'))
    name = window or ''
    path = normalize_pane_path(path)
    if window_pr(name) == number:
        return True
    if slug and name in (slug, pr.get('branch'), 'claude-' + slug):
        return True
    if slug and path.rstrip('/').endswith('/platform.' + slug):
        return True
    return False


def windows_to_close(panes, prs):
    """Idle panes that belong to a MERGED or CLOSED PR and are safe to close.

    Never includes a pane whose command is claude or node, or whose worktree is
    dirty or ahead of its upstream. A missing worktree (already removed) is safe.
    """
    closed = {n: pr for n, pr in prs.items() if (pr.get('state') or '').upper() in ('MERGED', 'CLOSED')}
    out = []
    seen = set()

    def safe(p):
        wt = p.get('wt') or {}
        return not (p.get('claude') or (p.get('command') or '') in ('claude', 'node')
                    or wt.get('dirty') or (wt.get('ahead') or 0) > 0)

    def wkey(p):
        return p.get('widx') if p.get('widx') is not None else p.get('window')
    # Codex on PR #26: kill-window closes the whole window, so every pane in it must be safe,
    # and a window with a pane tick does not track (another directory) is never closed.
    unsafe = {wkey(p) for p in panes if not safe(p) or p.get('window_others')}
    for p in panes:
        if wkey(p) in unsafe or ('w', wkey(p)) in seen:
            continue
        for pr in closed.values():
            if window_matches_pr(p.get('window'), p.get('path'), pr):
                seen.add(('w', wkey(p)))  # one kill-window per window
                out.append((p, pr))
                break
                break
    return out


def milestone_rank(milestones):
    """0 if any of the milestone titles is a priority milestone, else 1."""
    return 0 if any((t or '').strip().lower() in PRIORITY_MILESTONES for t in milestones) else 1


def menu_line(screen):
    for line in reversed(screen.rstrip('\n').split('\n')[-30:]):
        s = line.strip()
        if s.endswith('?') or s.lower().startswith('do you want'):
            return s[:90]
    return 'numbered choice menu'


def codex_status(pr):
    """('clean' | 'findings' | 'pending', detail) for a PR from hr-gate's fetch().

    Findings only while an inline Codex thread is open (not resolved, not outdated) on the
    head: a thread whose originalCommit is an older head does not count (the MinBot pass
    resolves it once Codex is clean on the head).
    A review-state summary of the head with findings is findings too, and it wins over every
    clean signal (tangentswarm #75). The summary is read by codexsummary.result, the same
    parser as advance.codex_decision: a running summary or null flags is never clean.
    tangentswarm #413: not when its flags only come from older-head threads and the receipt
    for the head is clean (advance.stale_summary).
    Clean (Michal 2026-11-15: #518/#520/#521 were sent back to In Progress at 12:53 AM ET
    because a reader took Codex's review-summary comment as findings):
      - a completed codex-review-state summary for the head with both findings flags false, or
      - the "Didn't find any major issues" receipt for the head, or
      - a Codex review of the head with no open inline thread, or
      - a swarm carry marker for the head from a Codex-clean head (tangentswarm #162).
    Else pending."""
    head = pr['headRefOid']
    def is_codex(node):
        return ((node.get('author') or {}).get('login') or '').startswith(CODEX)

    def on_head(t):  # Codex on PR #26: a thread from an older head is not a finding on this head
        oid = ((t['comments']['nodes'][0].get('originalCommit') or {}).get('oid'))
        return oid in (head, None)  # unknown commit: counts, as before
    open_thr = [t for t in pr['reviewThreads']['nodes'] if not t['isResolved'] and not t['isOutdated']
                and t['comments']['nodes'] and is_codex(t['comments']['nodes'][0]) and on_head(t)]
    if open_thr:
        return 'findings', f"{len(open_thr)} open Codex thread(s)"
    comments = pr['comments']['nodes']
    summary = codexsummary.on_head(comments, head, is_codex)
    if summary == codexsummary.FINDINGS:
        from . import advance  # tangentswarm #413: flags only from older-head threads are stale
        if not advance.stale_summary(pr):
            return 'findings', 'review-state findings on head'
    for c in comments:
        body = c.get('body') or ''
        if is_codex(c) and 'Reviewed commit' in body and head[:8] in body and "Didn't find any major issues" in body:
            return 'clean', 'clean receipt on head'
    if summary == codexsummary.CLEAN:
        return 'clean', 'review-state clean on head'
    if any(is_codex(r) and (r.get('commit') or {}).get('oid') == head for r in pr['reviews']['nodes']):
        return 'clean', 'Codex reviewed the head; no open inline thread'
    frm = codexcarry.carried(pr)
    if frm:
        return 'clean', f'Codex clean on {frm[:8]}, carried to the head ({codexcarry.how(pr)})'
    return 'pending', 'no Codex result on head'


def codex_reviewed_head(pr):
    """True when Codex has given a result for the exact head: a review of the head, a
    completed review-state summary of it or a receipt that names it, or a clean result
    carried to the head (tangentswarm #162)."""
    head = pr['headRefOid']
    for r in pr['reviews']['nodes']:
        if ((r.get('author') or {}).get('login') or '').startswith(CODEX) and \
                (r.get('commit') or {}).get('oid') == head:
            return True
    for c in pr['comments']['nodes']:
        if not ((c.get('author') or {}).get('login') or '').startswith(CODEX):
            continue
        body = c.get('body') or ''
        if 'Reviewed commit' in body and head[:8] in body:
            return True
        if codexsummary.result(body, head) in (codexsummary.CLEAN, codexsummary.FINDINGS):
            return True  # tangentswarm #75: a running summary of the head is not a result yet
    return bool(codexcarry.carried(pr))


ROW_REASONS = {
    '2 ': 'head conflicts with origin/main: needs a merge-main',
    '4 ': 'the MinBot check fails on this head (tangentswarm #154)',
    '5 ': 'Linux CI not green',
    '6 ': 'staging redeploy needed (served commit lacks head, or body names none)',
    '7a': 'screenshots missing or do not render: use absolute https image URLs (user-attachments or '
          'the swarm-shots branch), never a relative file name or an outside image host',
    '7b': 'PR body does not match the template (tangentswarm.prbody)',
    '8 ': f'{localcfg.HUMAN} commented after the head',
}


def gate_reasons(rows):
    """Judgment reasons for hr-gate rows 1-8 that fail. A CI run still going is not one."""
    from .gatechecks import ci_wait
    out = []
    for name, ok, why in rows:
        if ok or name.startswith(('1 ', '3 ', '9 ')):
            continue
        if ci_wait(name, why):  # rows 4 and 5: CI not done on the head (tangentswarm #154)
            continue
        key = next((k for k in ROW_REASONS if name.startswith(k)), None)
        out.append(f"{ROW_REASONS.get(key, name)} ({why[:110]})")
    return out


# ---------------------------------------------------------------------------
# shell, state and log

def sh(argv, check=False, timeout=300):
    from . import eventdb, gqlmeter, proc  # tangentswarm #205: a timeout kills and reaps the whole group
    argv = gqlmeter.prepare([str(a) for a in argv])  # tangentswarm #903: a query also asks for its cost
    r = proc.run_group(argv, capture_output=True, text=True, timeout=timeout)
    eventdb.log_command(argv, r.returncode, '', r.stderr or r.stdout)  # tangentswarm #32: minbot calls, gh writes
    gqlmeter.meter(argv, r)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(str(a) for a in argv[:3])}...: {(r.stderr or r.stdout).strip()[:200]}")
    return r


def now_et():
    return datetime.now(ET).isoformat(timespec='seconds')


class State:
    """Small JSON file: once-keys for one-shot actions and per-pane screen hashes."""

    def __init__(self, path):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault('done', {})
        self.data.setdefault('screens', {})

    def done(self, key):
        return key in self.data['done']

    def mark(self, key):
        self.data['done'][key] = now_et()
        self.save()

    def save(self):
        """Write under an interprocess lock, merged with the file as it is now (Codex on PR
        #26: the Stop hooks, the webhook, the cascade and the tick share this file, and a
        stale full rewrite erased another process's once-keys). The once-keys are a union
        (never removed); every other key is this process's value. One tmp file per writer."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_name(self.path.name + '.lock'), 'a') as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                try:
                    disk = json.loads(self.path.read_text())
                except (OSError, ValueError):
                    disk = {}
                done = dict(disk.get('done') or {})
                done.update(self.data['done'])
                self.data['done'] = done
                tmp = self.path.with_name(f'{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
                tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
                os.replace(tmp, self.path)
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)


def log(line):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(STATE_DIR / 'tick.log', 'a') as f:
        f.write(f"{now_et()}\t{line}\n")


def mn_relayed(n, head):
    """True if mn-workflow already sent this head's Codex findings to the Claude."""
    try:
        done = json.loads(MN_STATE.read_text()).get('done', {})
    except (OSError, ValueError):
        return False
    return f"codex_findings:tell:{REPO}#{n}@{head}" in done


def parked_windows():
    """swarm-park registry: {window: pr number as text ('' if none)}."""
    try:
        lines = PARK_REGISTRY.read_text().splitlines()
    except OSError:
        return {}
    rows = [l.split('\t') for l in lines if l and not l.startswith('#')]
    return {r[0]: (r[5] if len(r) > 5 else '') for r in rows}


# ---------------------------------------------------------------------------
# board

BOARD_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){items(first:100, after:$c){
 pageInfo{hasNextPage endCursor}
 nodes{id fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename
   ...on PullRequest{number state isDraft headRefName headRefOid title repository{nameWithOwner}
     body milestone{title dueOn} labels(first:20){nodes{name}}
     closingIssuesReferences(first:10){nodes{number repository{nameWithOwner} milestone{title dueOn} labels(first:20){nodes{name}}}}}}}}}}}"""


def board_prs_open(g, max_age=None, stale_ok=False):
    """board_prs for the OPEN PRs only, from the shared board snapshot (boardcache): one
    batched query per pass instead of a 4-page scan of the whole board. stale_ok: a mover
    (the cascade fill) uses a cache that is only stale (tangentswarm #136)."""
    from . import boardcache
    snap = boardcache.snapshot(g['gql'], max_age, stale_ok=stale_ok)
    active = board.active_fast_track()
    out = {}
    for it, c in boardcache.open_prs(snap):
        cl = boardcache.closes(c)
        miles = [(c.get('milestone') or {}).get('title')] + [(i.get('milestone') or {}).get('title') for i in cl]
        nums = [i.get('number') for i in cl]
        names = boardcache.pr_labels(c)  # tangentswarm #65: its own and its closing issues' labels
        ft = board.is_fast_track(names) or board.is_active_fast_track(c['number'], nums, active)
        out[c['number']] = dict(number=c['number'], state=c['state'], draft=c['isDraft'],
                                branch=c['headRefName'], head=c['headRefOid'], title=c['title'],
                                body=c.get('body') or '', updated=c.get('updatedAt'),
                                col=boardcache.col(it), item=it['id'], closes=nums, labels=names, own_labels=boardcache._names(c),
                                close_labels=[l for i in cl for l in boardcache._names(i)],
                                due=boardcache.pr_due(c)[0], milestone=boardcache.pr_due(c)[1],
                                ft=ft, rank=board.priority_rank(ft, milestone_rank(miles) == 0))
    return out


def board_prs(g):
    from . import boardcache
    out, cursor = {}, None
    active = board.active_fast_track()  # the ONE active fast-track ticket (kept by swarm-promoted)
    while True:
        data = g['gql'](BOARD_Q, org=board.DEFAULT.owner, n=board.DEFAULT.number,
                        c=cursor)['organization']['projectV2']['items']
        for it in data['nodes']:
            c = it.get('content') or {}
            if c.get('__typename') != 'PullRequest' or (c.get('repository') or {}).get('nameWithOwner') != REPO:
                continue
            col = board.column(it.get('fieldValueByName'))
            cl = boardcache.closes(c)  # this repo's issues only, as in board_prs_open
            nums = [i.get('number') for i in cl]
            miles = [(c.get('milestone') or {}).get('title')] + [(i.get('milestone') or {}).get('title') for i in cl]
            names = boardcache.pr_labels(c)  # tangentswarm #65: its own and its closing issues' labels
            ft = board.is_fast_track(names) or board.is_active_fast_track(c['number'], nums, active)
            due, milestone = boardcache.pr_due(c)
            out[c['number']] = dict(number=c['number'], state=c['state'], draft=c['isDraft'],
                                    branch=c['headRefName'], head=c['headRefOid'], title=c['title'],
                                    body=c.get('body') or '', col=col, item=it['id'], closes=nums, labels=names, own_labels=boardcache._names(c),
                                    due=due, milestone=milestone, ft=ft,
                                    rank=board.priority_rank(ft, milestone_rank(miles) == 0))
        if not data['pageInfo']['hasNextPage']:
            return out
        cursor = data['pageInfo']['endCursor']


# ---------------------------------------------------------------------------
# panes

PANE_FMT = '\t'.join(['#{pane_id}', '#{window_index}', '#{window_name}', '#{pane_current_command}',
                      '#{pane_current_path}', '#{pane_dead}'])


def git(path, *args):
    r = sh(['git', '-C', path, *args], timeout=60)
    return r.stdout.strip() if r.returncode == 0 else None


def worktree_facts(path):
    """Branch, HEAD, dirty and unpushed count for a platform worktree; None otherwise.
    ahead counts commits on neither the upstream nor origin/main (#451); None means no upstream."""
    if not path or path.endswith(' (deleted)') or not os.path.isdir(path):
        return None
    common = git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if not common or Path(common).resolve() != (PLATFORM_GIT / '.git').resolve():
        return None
    status = git(path, 'status', '--porcelain')
    ahead = git(path, *gitahead.unpushed_args())
    return dict(top=git(path, 'rev-parse', '--show-toplevel'),
                branch=git(path, 'symbolic-ref', '--short', '-q', 'HEAD'),
                head=git(path, 'rev-parse', 'HEAD'),
                dirty=status is None or bool(status),
                ahead=int(ahead) if ahead and ahead.isdigit() else None)


def capture(pane_id):
    from . import agents
    r = sh(['tmux', 'capture-pane', '-p', '-e', '-t', pane_id], timeout=30)
    raw = r.stdout or ''
    return agents.strip_ansi(raw), agents.claude_prompt_blank(agents.input_view(raw))


def is_claude(pane_id, command):
    if command == 'claude':
        return True
    if command in SHELLS:
        return False
    from . import agents
    try:
        return agents.pane_agent(pane_id).get('agent') == 'claude'
    except Exception:
        return False


def read_panes(state):
    r = sh(['tmux', 'list-panes', '-s', '-t', SESSION, '-F', PANE_FMT], timeout=30)
    if r.returncode:
        raise RuntimeError(f"cannot list tmux session {SESSION!r}: {r.stderr.strip()}")
    parked = parked_windows()
    panes, seen = [], set()
    now = time.time()
    others = {}  # window index -> live panes outside the platform worktrees (never closed)
    rows = []
    for line in r.stdout.splitlines():
        pid, widx, window, cmd, path, dead = line.split('\t')
        if dead not in ('', '0'):
            continue
        wt = worktree_facts(path)
        if wt is None and not is_platform_worktree_path(path):
            others[widx] = others.get(widx, 0) + 1
            continue
        rows.append((pid, widx, window, cmd, path, wt))
    from .agents import Listing
    look = Listing()  # tangentswarm #967: one ps for all panes
    for pid, widx, window, cmd, path, wt in rows:
        with look:
            claude = is_claude(pid, cmd)
        p = dict(id=pid, widx=widx, window=window, command=cmd, path=path, wt=wt, parked=window in parked,
                 claude=claude, cls=None, screen='', window_others=others.get(widx, 0))
        if p['claude']:
            screen, blank = capture(pid)
            cls = classify_screen(screen, blank)
            if cls in ('idle', 'asking'):
                time.sleep(SETTLE)
                screen2, blank2 = capture(pid)
                if screen2 != screen or classify_screen(screen2, blank2) != cls:
                    cls = 'working'
            p['screen'] = screen
            if cls == 'working':
                key = screen_key(screen)
                prev = state.data['screens'].get(pid)
                if prev and prev.get('key') == key:
                    p['stuck_min'] = int((now - prev['since']) / 60)
                else:
                    state.data['screens'][pid] = {'key': key, 'since': now}
                seen.add(pid)
            elif cls == 'idle':
                if wt is None:
                    cls = 'finished'
                else:
                    cls = 'finished' if not wt['dirty'] and wt['ahead'] == 0 else 'idle-dirty'
            p['cls'] = cls
        else:
            p['cls'] = 'shell'
        panes.append(p)
    state.data['screens'] = {k: v for k, v in state.data['screens'].items() if k in seen}
    return panes


def attach_prs(panes, prs):
    by_branch = {p['branch']: n for n, p in prs.items() if p['state'] == 'OPEN'}
    for p in panes:
        n = by_branch.get((p['wt'] or {}).get('branch'))
        if n is None:
            n = window_pr(p['window'])
            if n not in prs:
                n = None
        p['pr'] = n


# ---------------------------------------------------------------------------
# the pass

class Tick:
    gh_sleep = staticmethod(time.sleep)  # ghretry's backoff (tangentswarm #284); tests set a fake

    def __init__(self, dry_run=False, verbose=False, out=print):
        self.dry = dry_run
        self.verbose = verbose
        self.out = out
        self.did = []
        self.notes = []
        os.environ['PATH'] = f"{BIN}{os.pathsep}{os.environ.get('PATH', '')}"
        self.g = runpy.run_path(str(BIN / 'hr-gate'), run_name='swarm_tick')
        self.state = State(STATE_DIR / 'state.json')

    def note(self, n, pane, reason):
        where = f"{pane['id']} {pane['window']}" if pane else '-'
        self.notes.append((n, f"#{n} {where}: {reason}" if n else f"{where}: {reason}"))

    def change(self, text):
        self.did.append(('would: ' if self.dry else 'did: ') + text)
        if not self.dry:
            log('did\t' + text)

    def tool(self, argv):
        r = sh(argv, timeout=1800)
        out = (r.stdout or '') + (r.stderr or '')
        log(f"tool\t{' '.join(str(a) for a in argv)}\trc={r.returncode}\n" + out.rstrip())
        if self.verbose:
            self.out(f"--- {' '.join(str(a) for a in argv)} (rc={r.returncode})\n{out.rstrip()}")
        return r.returncode, out

    # step 1 ---------------------------------------------------------------
    def read(self):
        self.prs = board_prs(self.g)
        self.panes = read_panes(self.state)
        attach_prs(self.panes, self.prs)
        if self.verbose:
            for p in self.panes:
                col = self.prs[p['pr']]['col'] if p['pr'] else '-'
                wt = p['wt'] or {}
                self.out(f"pane {p['id']} {p['window']}: {p['cls']} pr={p['pr']} card={col} branch={wt.get('branch')} "
                         f"dirty={wt.get('dirty')} ahead={wt.get('ahead')}")

    # step 1b: every working PR carries its brief ---------------------------
    def brief_pass(self):
        working = {n: pr for n, pr in self.prs.items()
                   if pr['state'] == 'OPEN' and pr['col'] in WORKING_COLS}
        for n, has_file in brief.missing_briefs(working):
            if not has_file:
                self.note(n, None, f"{working[n]['col']} with no brief in the PR body and no brief file "
                                   f"{brief.brief_path(n)}: write the brief")
                continue
            if self.dry:
                self.change(f"#{n} write the brief into the PR body")
                continue
            try:
                what = brief.write_brief(n, REPO)
            except (RuntimeError, subprocess.TimeoutExpired) as e:
                self.note(n, None, f"failed to write the brief into the PR body: {e}")
                continue
            if what == 'wrote':
                self.change(f"#{n} wrote the brief into the PR body")

    # step 2 + pane judgment -------------------------------------------------
    def panes_pass(self, scratch):
        for n, pr in sorted(self.prs.items(), key=lambda kv: board.pick_key(kv[1])):
            if pr['state'] != 'OPEN' or pr['col'] not in WORKING_COLS:
                continue
            mine = [p for p in self.panes if p['pr'] == n]
            claudes = [p for p in mine if p['claude']]
            if len(claudes) > 1:
                self.note(n, claudes[0], 'duplicate Claudes on one PR: ' + ', '.join(p['id'] for p in claudes))
            if not claudes:
                self.no_claude(n, pr, mine)
                continue
            c = claudes[0]
            if c['cls'] == 'working':
                if c.get('stuck_min', 0) >= STUCK_MINUTES:
                    self.note(n, c, f"working but the screen has not changed for {c['stuck_min']} min (stuck?)")
            elif c['cls'] == 'menu':
                self.note(n, c, f"at a menu: {menu_line(c['screen'])}")
            elif c['cls'] == 'limit':  # tangentswarm #611: it continues by itself; the pane watcher files a stall
                pass
            elif c['cls'] == 'input':
                typed = typed_prompt(c.get('screen') or '')
                preview = (typed.replace('\n', ' ')[:110] or '(empty capture)')
                if self.dry:
                    self.change(f"#{n} submit typed prompt in {c['id']}: {preview}")
                else:
                    r = sh(['tmux', 'send-keys', '-t', c['id'], 'Enter'])
                    if r.returncode:
                        self.note(n, c, 'failed to submit typed prompt: '
                                        + ((r.stderr or r.stdout or '').strip()[:120] or f'rc={r.returncode}'))
                    else:
                        self.change(f"#{n} submitted typed prompt in {c['id']}: {preview}")
            elif c['cls'] == 'asking':
                self.note(n, c, 'idle, asks for a decision or action: ' + (question_line(c['screen']) or '?')[:110])
            elif c['cls'] == 'idle-dirty':
                bits = (['uncommitted changes'] if c['wt']['dirty'] else []) + \
                       ([f"{c['wt']['ahead']} unpushed commit(s)"] if c['wt']['ahead'] else []) + \
                       (['no upstream'] if c['wt']['ahead'] is None else [])
                self.note(n, c, 'idle with ' + ', '.join(bits))
            elif c['cls'] == 'finished':
                self.finished(n, pr, c, scratch)

    def no_claude(self, n, pr, mine):
        if pr['col'] != 'In Progress':
            return
        from . import slots
        if n in slots.waiting():  # tangentswarm #101: it waits for a Claude, with its feedback saved
            return
        shells = [p for p in mine if p['cls'] == 'shell']
        if not shells:
            parked = [w for w, num in parked_windows().items() if num == str(n)]
            if parked:
                self.note(n, None, f"parked by swarm-park (window {parked[0]} is gone) while In Progress: "
                                   f"resume it with swarm-resume, or mark it ready if the work is done")
            else:
                self.note(n, None, f"In Progress with no pane in tmux session {SESSION} (no Claude working on it)")
            return
        s = shells[0]
        wt = s['wt']
        if wt['dirty'] or wt['ahead']:
            self.note(n, s, 'Claude exited mid-work: worktree has uncommitted or unpushed changes')
        elif wt['head'] != pr['head']:
            self.note(n, s, f"Claude exited; local HEAD {(wt['head'] or '?')[:8]} is not PR head {pr['head'][:8]}")
        elif not s['parked'] and self.never_started(n, pr, s):
            return
        else:
            how = 'parked by swarm-park' if s['parked'] else 'exited'
            self.note(n, s, f"Claude {how}, worktree clean and pushed, PR still {'draft ' if pr['draft'] else ''}In Progress: resume with the open work, or mark ready")

    def never_started(self, n, pr, s):
        """A held launch left behind: an idle shell whose head is still the scaffold commit.

        swarm-start-scoped leaves the shell window when memory holds the launch. If the
        head is still the "Start #N" commit and a brief file exists, queue the launch."""
        subject = git(s['wt'].get('top') or s.get('path'), 'log', '-1', '--format=%s') or ''
        path = brief.brief_path(n)
        if not SCAFFOLD_RE.match(subject) or brief.read_brief(n) is None:
            return False
        if not self.dry:  # Codex on PR #46: make sure the cascade's start retry knows this PR
            from . import slots
            if str(n) not in slots.load()['unstarted']:
                slots.unstarted_add(n, branch=pr['branch'], brief=str(path),
                                    issue=(pr.get('closes') or [None])[0])
        self.note(n, s, f"launch not started yet (head is the scaffold commit, brief {path}): "
                        "the cascade's start retry starts it when capacity is free")
        return True

    def finished(self, n, pr, c, scratch):
        if c['wt']['head'] != pr['head']:
            self.note(n, c, f"idle; local HEAD {(c['wt']['head'] or '?')[:8]} is not PR head {pr['head'][:8]}")
            return
        full = self.g['fetch'](n)
        status, detail = codex_status(full)
        if status == 'findings':
            if mn_relayed(n, pr['head']):
                self.note(n, c, f"finished without a new push after mn-workflow relayed Codex findings ({detail})")
            else:
                self.note(n, c, f"Codex findings to relay ({detail})")
            return
        if pr['col'] != 'In Progress':
            return  # Auto Review: waiting on Codex; a clean result is handled by the hr-gate step
        try:
            scratch.ensure_main()
            scratch.ensure(pr['head'])
            clean = self.g['merge_tree_clean'](scratch.dir, scratch.main, pr['head'])
        except RuntimeError as e:
            self.note(n, c, f"finished, but the merge check failed: {e}")
            return
        if not clean:
            self.note(n, c, 'finished, but the head conflicts with origin/main (relay a merge-main)')
            return
        if status == 'clean' and not pr['draft']:
            return  # the hr-gate step handles a ready, Codex-clean PR
        self.ready_for_review(n, pr, full, codex_clean=status == 'clean')

    def ready_for_review(self, n, pr, full, codex_clean=False):
        head = pr['head']
        if not self.dry:
            live = self.g['fetch'](n, refresh=True)
            _, col = self.g['card'](live)
            if live['headRefOid'] != head or col != 'In Progress':
                log(f"skip\t#{n} changed during the pass (head {live['headRefOid'][:8]}, card {col})")
                return
            full = live
        from . import codexrounds  # tangentswarm #63: the one guarded poster
        if not codex_clean and codexrounds.ask(n, head, 'swarm-tick', full, state=self.state, dry=True)['kind'] == 'limit':
            res = codexrounds.ask(n, head, 'swarm-tick', full, state=self.state, dry=self.dry)
            self.change(f"#{n} not marked ready and no \"@codex review\" for head {head[:8]}: {res['why']}")
            return  # tangentswarm #183: at the round limit the PR goes to Needs Input
        if pr['draft']:
            if not self.dry:  # tangentswarm #284: a rate limit is tried again after a backoff
                from . import ghretry
                ghretry.mark_ready(lambda argv: sh(argv, check=True), REPO, n, sleep=self.gh_sleep,
                                   still=board.still_in(self.g, pr['item'], (board.IN_PROGRESS, board.AUTO_REVIEW)))
            self.change(f"#{n} marked ready (Claude finished, head {head[:8]} pushed)")
        if not self.dry:
            board.move_card(self.g, pr['item'], board.AUTO_REVIEW, n=pr.get('number'), sleep=self.gh_sleep,
                            expect=(board.IN_PROGRESS,))
        self.change(f"#{n} card In Progress -> Auto Review")
        if codex_clean:
            return
        # Codex on PR #329: a rate-limited ask is retried only while the card is still in In
        # Progress or Auto Review (a person's move to Needs Input, Blocked or Done wins)
        res = codexrounds.ask(n, head, 'swarm-tick', full, state=self.state, dry=self.dry, sleep=self.gh_sleep,
                              still=board.still_in(self.g, pr['item'], (board.IN_PROGRESS, board.AUTO_REVIEW)))
        if res['kind'] in ('skip', 'limit'):
            return
        if res['kind'] == 'carry':  # tangentswarm #162: the hr-gate step takes the clean head
            return self.change(f"#{n} Codex review of head {head[:8]} {res['why']}")
        retry = f" ({res['why']}: retry)" if res['kind'] == 'retry' else ''
        self.change(f"#{n} posted \"@codex review\" for head {head[:8]}{retry}")

    # step 3 ---------------------------------------------------------------
    def hr_pass(self, scratch):
        cands = []
        for n, pr in self.prs.items():
            if pr['state'] != 'OPEN' or pr['draft'] or pr['col'] not in WORKING_COLS:
                continue
            full = self.g['fetch'](n)
            if codex_status(full)[0] != 'clean':
                continue
            entered = self.g['entered_col'](full, (pr['col'],))
            cands.append((board.pick_key(pr), entered or datetime(1970, 1, 1, tzinfo=timezone.utc), n, full))
        cands.sort(key=lambda t: t[:3])  # the shared pick order (tangentswarm #35)
        hr_peers = self.g['list_hr_prs'](refresh=True)
        for _, _, n, full in cands:
            mine = sorted((p for p in self.panes if p['pr'] == n), key=lambda p: not p['claude'])
            pane = mine[0] if mine else None
            try:
                rows, _ = self.g['evaluate'](full, hr_peers=hr_peers, scratch=scratch)
            except RuntimeError as e:
                self.note(n, pane, f"hr-gate check failed: {e}")
                continue
            if not self.g['normal_gates_pass'](rows):
                for reason in gate_reasons(rows):
                    self.note(n, pane, 'Codex clean; ' + reason)
                continue
            from .gatechecks import check_status  # tangentswarm #130: hold; the body is never edited
            ok, why = check_status(n, full.get('body') or '', self.g.get('REPO', REPO),
                                   head=self.prs[n].get('head') or '', dry=self.dry)
            if not ok:
                self.note(n, pane, 'Codex clean; ' + why + ': the worker removes it')
                continue
            if self.dry:
                self.change(f"#{n} hr-gate --apply {n} (conditions 1-8 pass)")
                continue
            rc, out = self.tool([BIN / 'hr-gate', '--apply', str(n)])
            if rc == gatelock.EXIT_BUSY:
                self.note(None, None, f"hr-gate --apply {n} skipped, gate lock {out.strip()[:150]}; next pass retries")
                break
            msg = [l.strip() for l in out.splitlines() if re.match(r'\s+(moved|refused|stayed|stays|#\d+ has no)', l)]
            self.change(f"#{n} hr-gate --apply: " + (msg[-1] if msg else f"rc={rc}"))
            if any('stayed' in m and 'rebased onto' in m for m in msg):
                self.note(n, pane, f"needs a speculative vN branch: relay /tmp/relay-{n}-spec.md to its Claude")
            hr_peers = self.g['list_hr_prs'](refresh=True)

    # step 4 ---------------------------------------------------------------
    def active_pass(self):
        if self.dry:
            a = runpy.run_path(str(BIN / 'active-gate'), run_name='swarm_tick')
            for it in a['project_items']():
                typ, num, title, state, _nid, item_id, col = a['classify_item'](it)
                if col != 'Active':
                    continue
                ev = a['evaluate_item'](it)
                if ev['ok'] or ev['kind'] == 'unassigned':
                    continue
                dest = a['demote_status'](ev['kind'])
                if dest and dest != col:
                    self.change(f"#{num} active-gate: Active -> {dest} ({ev['kind']})")
            return
        from . import activegate
        gate = BIN / 'active-gate'
        runs = [self.tool([gate, *activegate.COMBINED])]
        if runs[0][0] == 2 and activegate.too_old(runs[0][1]):
            runs = (self.tool([gate, *argv]) for argv in activegate.SEPARATE)
        for rc, out in runs:
            cur = None
            for line in out.splitlines():
                m = re.match(r'^(?:PARKED )?#(\d+) ', line)  # PARKED: an installed copy from before #873
                if m:
                    cur = m.group(1)
                if '-> moved to' in line and cur:
                    self.change(f"#{cur} active-gate: Active {line.strip()[3:]}")
                elif '-> Active' in line:
                    self.change('active-gate: ' + ' '.join(line.split()))
            if rc == 2:
                lines = out.strip().splitlines()
                for line in [x for x in lines if x.startswith('active-gate error: ')] or lines[-1:] or [str(rc)]:
                    self.note(None, None, f"active-gate error: {line.removeprefix('active-gate error: ')[:150]}")

    # step 4b: one Active issue per flow PR (tangentswarm #264) -------------
    def one_active_pass(self):
        from . import boardcache, oneactive
        try:
            snap = boardcache.snapshot(self.g['gql'])
            done = oneactive.run(self.g, lambda argv: sh(argv, check=True).stdout, snap, dry=self.dry)
        except Exception as e:  # the board read failed: the next pass tries again
            self.note(None, None, f"one-active pass error: {type(e).__name__}: {str(e)[:150]}")
            return
        for n, v in done:
            if v['kind'] == 'error':
                self.note(n, None, f"one-active check failed: {v['why']}")
            elif v['kind'] == 'skip':
                continue
            for line in v.get('did') or []:
                self.change(f"#{line} (one Active issue: {v['why']})")

    # step 5: the just-in-time flow (methodology#56) --------------------------
    def flow_pass(self):
        """Promote into Human Review and pull one Ready PR into Merging (swarm-flow step)."""
        f = flow.Flow(dry_run=self.dry, out=lambda line: None, g=self.g)
        try:
            if self.dry:
                f.step()
            else:
                with gatelock.gate_lock('swarm-tick flow step'):
                    f.step()
        except gatelock.Busy as e:
            self.note(None, None, f"flow step skipped, gate lock busy: {e}; next pass retries")
            return
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
            self.note(None, None, f"flow step error: {e}")
            return
        for line in f.did:
            self.did.append(line)
        for line in f.notes:
            self.note(None, None, 'flow: ' + line)

    # retired by methodology#56: kept for reference, no longer called ------------
    def pending_pass(self):
        argv = [BIN / 'pending-promote', '--dry-run' if self.dry else '--apply']
        rc, out = self.tool(argv)
        if rc == gatelock.EXIT_BUSY:
            self.note(None, None, f"pending-promote skipped, gate lock {out.strip()[:150]}; next pass retries")
            return
        pat = (r'would run: hr-gate|would pass hr-gate|would enter STACKED|FORCE-PUSH STEPS'
               if self.dry else r'moved #|force-updated|saved \w|reset ')
        for line in out.splitlines():
            s = line.strip()
            if re.search(pat, s):
                self.change('pending-promote: ' + s)
            elif 'refill needed' in s and not any('refill needed' in t for _, t in self.notes):
                m = re.search(r'Pending \d+/\d+', s)
                self.note(None, None, (m.group(0) if m else 'Pending') + ': refill needed (launch approved briefs)')
            elif re.search(r'relay|not on origin yet|no vN tip', s, re.I) and '#' in s:
                self.note(None, None, 'pending-promote: ' + s[:150])
        if rc == 2:
            self.note(None, None, f"pending-promote error: {out.strip().splitlines()[-1][:150] if out.strip() else rc}")

    # step 6: finished Claudes whose PR has moved on -------------------------
    def closable(self):
        for p in self.panes:
            if not p['claude'] or p['cls'] != 'finished':
                continue
            pr = self.prs.get(p['pr']) if p['pr'] else None
            wt = p['wt'] or {}
            if pr is None:
                self.note(None, p, f"finished; no open board PR for branch {wt.get('branch')}: can be closed")
            elif pr['state'] != 'OPEN' or pr['col'] in LATER_COLS:
                where = pr['col'] if pr['state'] == 'OPEN' else pr['state'].lower()
                self.note(pr['number'], p, f"finished; PR is {where}: Claude can be closed")
        for p, pr in windows_to_close(self.panes, self.prs):
            label = f"window {p['window']} ({p['id']}) for {pr['state'].lower()} PR #{pr['number']}"
            if self.dry:
                self.change(f"close {label}")
                continue
            r = sh(['tmux', 'kill-window', '-t', p['id']])
            if r.returncode:
                self.note(pr['number'], p, f"failed to close window: {(r.stderr or r.stdout).strip()[:120]}")
            else:
                self.change(f"closed {label}")

    def run(self):
        self.read()
        self.brief_pass()
        with self.g['ScratchRepo']() as scratch:
            self.panes_pass(scratch)
        self.active_pass()
        self.one_active_pass()
        self.flow_pass()
        self.closable()
        if not self.dry:
            self.state.save()
        for line in self.did:
            self.out(line)
        seen = set()
        for _, line in sorted(self.notes, key=lambda t: (self.prs.get(t[0], {}).get('rank', 1), t[0] or 0)):
            if line not in seen:
                seen.add(line)
                self.out(line)
        return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-tick', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--dry-run', action='store_true', help='change nothing; print what would change')
    ap.add_argument('--verbose', action='store_true', help='print pane classes and tool output')
    a = ap.parse_args(argv)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    lock = open(LOCK, 'a+')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('swarm-tick: another pass is running', file=sys.stderr)
        return 0
    try:
        return Tick(dry_run=a.dry_run, verbose=a.verbose).run()
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"swarm-tick error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
