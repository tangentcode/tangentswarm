"""swarm-stop-hook: the Claude Code Stop hook of each swarm worktree (tangentswarm #28).

When a swarm Claude finishes and has pushed, nothing advanced its pull request until the
15-minute swarm-tick ran. On 2026-11-14/15 that cost 387 minutes: platform #495 sat 192
minutes Codex-clean in In Progress, #513 123 minutes and #514 71 minutes not marked ready.
Now the Stop hook does the handoff at once; the pane watcher (panewatch) is the backstop.

    swarm-stop-hook                 the hook (stdin: the Stop event JSON). It returns at once:
                                    it only writes a request into the spool (tangentswarm.spool).
                                    The swarm-promoted daemon, outside swarm-workers.slice
                                    (where sudo and so the gh shim fail), runs the handoff.
    swarm-stop-hook run CWD [--dry-run]
                                    the handoff for the worktree CWD (also by hand)
    swarm-stop-hook install WORKTREE... | --all
                                    add the hook to WORKTREE/.claude/settings.local.json (the
                                    file git ignores; other keys are kept)

The handoff (run), only for a worker worktree ~/ver/platform.<slug>:
  1. The worktree is clean (tracked files) and its HEAD is the pushed branch head
     (git ls-remote). Else: nothing (the Claude has not finished).
  2. Once per branch head: the same head on a later Stop does nothing, unless the last run
     of this head handed it off and the card is in In Progress again (tangentswarm #267,
     platform #795: the worker was started again on a head handed off two days before; the
     card was back in In Progress as a draft, and the hook skipped it until the pane
     watcher ran the handoff). A head left in In Progress on purpose (Codex findings, a
     main conflict) stays skipped.
  3. The open PR of the worktree, from the board snapshot (column by option id): the PR the
     swarm assigned to it, else the one its folder is named after, else the branch
     (tangentswarm #168). A worktree on another branch (a speculative -vN copy) is never
     handed off as the PR. Only a card in In Progress or Auto Review is handled. A card in a
     hold column (board.HOLD_COLS: Deferred, Blocked, Discuss, Needs Input, Triage) is held on
     purpose (tangentswarm #404): no handoff, and the outcome is 'held', so the pane watcher
     parks the worker and files no incident. tangentswarm #450: a Needs Input card whose
     question has an answer (Michal's, or the board owner bot's) is not held: it moves to In
     Progress first (release_answered), and the handoff runs.
  4. Codex findings open AND Codex already reviewed this exact head: nothing (mn-workflow
     relays them). Findings from an older head, with a new push Codex has not reviewed: the
     handoff goes on, so Codex reviews the fix (MethBot 2026-11-15: #518, #524, #525 sat
     61-75 min as idle drafts). A head that does not merge cleanly onto origin/main: not
     marked ready; the hook itself sends the worker a merge-main relay, once per head
     (tangentswarm #148: swarm-tick, which used to send that relay, is gone). When no
     worker takes it (tangentswarm #403): a worker launched seconds ago gets it once more
     after a short wait (registry lag); else a parked Claude is resumed with it; else a
     worker start is queued with it as the brief. Only when all fail is an incident opened.
  4b. A dev server or other background process still runs in the worktree: no handoff; the
     worker is asked to stop it (workerprocs), and its next Stop runs the handoff.
  5. Mark the PR ready (if it is a draft); move the card In Progress -> Auto Review.
  0. One run at a time per worktree (a lock). FIRST, whatever the head: the Claude's last
     message ends with a question, or says partial scope or that it waits for a decision:
     the card moves to Needs Input, the question goes on the issue, and nothing else runs
     (platform #541, 2026-11-15). It is never marked ready.
  0b. No done report, only the Start commit, and the newest answer says "close without merging"
     (tangentswarm #987, platform #1413): the hook closes the PR (closeanswer.honor). This goes
     before the question check: the last text of such a worker often asks for that close.
  6. Codex already clean on the head: `swarm-advance --minbot N` (the MinBot check: CI
     green, mergeable, not a draft; on the platform board a pass keeps the card in Auto
     Review, where it waits for its Merging turn; on a board without staging it moves the
     card to Ready or Human Review; a busy lock queues it for swarm-promoted). Else post "@codex review" once per head through
     codexrounds.ask(), the one guarded poster (tangentswarm #63).
Each run writes one line to LOG, for example:
  #514 head 7f3a1c2 pushed. Marked the pull request ready, posted "@codex review", and moved
  the card to Auto Review.
"""
import argparse
import contextvars
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import board, fetchretry, localcfg, negation

HOME = Path.home()
STATE_DIR = Path(os.environ.get('SWARM_FLOW_STATE', str(HOME / '.local' / 'state' / 'swarm-flow' / 'pull.json'))).parent
LOG = Path(os.environ.get('SWARM_STOP_HOOK_LOG', str(STATE_DIR / 'stop-hook.log')))
SEEN = Path(os.environ.get('SWARM_STOP_HOOK_SEEN', str(STATE_DIR / 'stop-hook-seen.json')))
LOCKS = Path(os.environ.get('SWARM_STOP_HOOK_LOCKS', str(Path.home() / '.cache' / 'swarm-stop-hook-locks')))
REPO = board.PLATFORM_REPO
HANDED = 'handed:'  # SEEN key prefix: this head's last run ended in a handoff
HEAD_TRIES, HEAD_WAIT = 4, 5  # GitHub may show the new head a few seconds after the push


def bin_dir():
    from .promoted import BIN
    return BIN


_LINES = contextvars.ContextVar('stophook_lines', default=None)


def say(line, out=None):
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo('America/New_York'))
    except Exception:
        now = datetime.now()
    if _LINES.get() is not None:
        _LINES.get().append(line)  # the events DB row of this hook run (tangentswarm #32)
    line = f"{now.strftime('%Y-%m-%d %H:%M:%S')} {line}"
    if out:
        out(line)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, 'a') as f:
            f.write(line + '\n')
    except OSError:
        pass
    return line


def git(cwd, *args, timeout=120):
    def run():
        return subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, text=True, timeout=timeout)
    # tangentswarm #916: a fetch that lost a ref-lock race to another worktree runs again
    r = fetchretry.process(run) if args[0] == 'fetch' else run()
    return r.returncode, (r.stdout or '').strip()


def seen(key, path=None):
    return seen_at(key, path) is not None


def seen_at(key, path=None):
    """When key was marked (a time), or None."""
    try:
        t = json.loads((path or SEEN).read_text()).get(key)
        return float(t) if t is not None else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def handed_back(key, col):
    """tangentswarm #267: the head of key was handed off (its last run ended in a handoff,
    HANDED + key), and the card is in In Progress again (a restarted worker, a move back):
    the once-per-head key must not stop the next Stop."""
    done, last = seen_at(HANDED + key), seen_at(key)
    return col == board.IN_PROGRESS and done is not None and last is not None and done >= last


def _mark_seen(key, path=None, keep=400):
    """Mark key now. The hook runs of all worktrees share this file: one lock across the
    read, the change and the write (tangentswarm #267: a lost HANDED mark is a missed
    handoff), and a temp file of this process only."""
    import fcntl
    path = path or SEEN
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            d = json.loads(path.read_text())
        except (OSError, ValueError):
            d = {}
        if not isinstance(d, dict):
            d = {}
        d.pop(key, None)  # to the end: the oldest marks go first
        d[key] = time.time()
        while len(d) > keep:
            del d[next(iter(d))]
        tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d))
        os.replace(tmp, path)


def repo_of(cwd):
    """owner/name of the repo of worktree cwd, or None: a swarm-flow worker tree by its folder
    name (slots.project6_repo), a platform worker tree, else the origin remote (a tree of a
    manager board, or a plain checkout)."""
    from . import slots
    return slots.project6_repo(cwd) or (REPO if slots.is_platform_worktree(cwd) else board.origin_repo(cwd))


def default_branch(cwd):
    """The branch origin/HEAD of cwd points at, or None when it is not set. No network."""
    rc, ref = git(cwd, 'symbolic-ref', '--short', '-q', 'refs/remotes/origin/HEAD')
    return ref.split('/', 1)[1] if not rc and '/' in ref else None


def protected_branches(cwd):
    """The branch names that are never a PR head in worktree cwd (tangentswarm #563): per
    repo (board.protected_branches), plus the default branch of the tree's origin. So work is
    refused in a platform tree only, and it is an ordinary branch in a tanco tree."""
    return board.protected_branches(repo_of(cwd), default_branch(cwd))


def pushed_head(cwd):
    """(branch, head) when the worktree is clean (tracked files) and HEAD is the pushed
    branch head; else (branch or None, why it is not finished)."""
    rc, branch = git(cwd, 'symbolic-ref', '--short', '-q', 'HEAD')
    if rc or not branch:
        return None, 'detached HEAD'
    if branch in protected_branches(cwd):
        return None, f'on {branch}'
    rc, dirty = git(cwd, 'status', '--porcelain', '--untracked-files=no')
    if rc or dirty:
        return branch, 'uncommitted changes'
    _, head = git(cwd, 'rev-parse', 'HEAD')
    rc, remote = git(cwd, 'ls-remote', 'origin', f'refs/heads/{branch}', timeout=60)
    remote = (remote.split() or [''])[0]
    if rc or remote != head:
        return branch, f"HEAD {head[:8]} is not pushed (origin has {remote[:8] or 'no branch'})"
    return branch, head


def branch_slug(branch):
    """A branch as a worktree folder or window names it: '/' becomes '-' (swarm_parking.branch_slug)."""
    return (branch or '').replace('/', '-')


def worktree_prefixes():
    """'<repo name>.' of every repo whose workers have ~/ver/<repo name>.<slug> trees: the
    board repos, read at call time (tangentswarm #364, Codex on #385: a
    minbot worker on a -vN copy was not found by its folder)."""
    return tuple(dict.fromkeys(f"{board._name(r)}." for r in board.all_repos()))


def folder_slug(cwd):
    """The branch slug in a worker worktree's folder name: ~/ver/<repo name>.<slug> for
    platform, tangentswarm, methodology or any other board repo (worktree_prefixes), else None.
    The swarm names the folder after the PR's branch when it makes the worktree, and the folder
    never changes, also when the worker checks out a speculative copy such as <slug>-v38
    (tangentswarm #168)."""
    name = Path(str(cwd or '')).name
    return next((name[len(p):] for p in worktree_prefixes() if name.lower().startswith(p) and len(name) > len(p)), None)


def read_registry():
    """swarm_parking's registry rows (window, worktree, branch, pr, ...)."""
    from . import slots
    return slots.parking().read_registry()


def assigned_prs(cwd, slots_path=None, registry=None):
    """The PR numbers the swarm recorded for the worktree cwd (tangentswarm #168): its rework
    and parked entries in slots.json, then swarm_parking's registry rows. Newest kind first;
    no number twice. Never raises: a missing or broken record gives nothing."""
    from . import slots
    wt, out = str(cwd), []
    try:
        st = slots.load(slots_path)
        for kind in ('rework', 'parked'):
            out += [k for k, r in st[kind].items() if (r or {}).get('worktree') == wt]
    except Exception:
        pass
    try:
        rows = (registry or read_registry)()
        out += [r.get('pr') for r in rows if r.get('worktree') == wt]
    except Exception:
        pass
    seen_, nums = set(), []
    for k in out:
        if str(k or '').isdigit() and int(k) not in seen_:
            seen_.add(int(k))
            nums.append(int(k))
    return nums


def owns_worktree(cwd, n, branch, assigned=None, slots_path=None):
    """True when the worktree cwd belongs to PR n (head branch branch), whatever branch it has
    checked out (tangentswarm #168, Codex on #171): the swarm assigned it to n, or, with no
    assignment, its folder is named after the PR branch. The same order as pr_matchers, so a
    worktree that find_pr gives to PR n is also one that revive may resume for n."""
    nums = assigned_prs(cwd, slots_path) if assigned is None else [int(k) for k in assigned]
    if nums:
        return int(n) in nums
    slug = folder_slug(cwd)
    return bool(slug) and slug == branch_slug(branch)


def pr_matchers(cwd=None, branch=None, assigned=None):
    """[(how, test(number, head branch))] in the order find_pr tries them. With cwd
    (tangentswarm #168): the PR the swarm assigned to the worktree, then the PR whose branch
    the worktree folder is named after, then the checked-out branch. Never a suffix strip:
    a worker on a -vN copy is found by its worktree, not by guessing at its branch name."""
    out = []
    if cwd is not None:
        for n in (assigned_prs(cwd) if assigned is None else assigned):
            out.append((f'assigned #{n}', lambda num, b, n=int(n): num == n))
        slug = folder_slug(cwd)
        if slug:
            out.append((f'folder {Path(str(cwd)).name}', lambda num, b, s=slug: branch_slug(b) == s))
    if branch:
        out.append((f'branch {branch}', lambda num, b, br=branch: b == br))
    return out


def find_pr(g, branch=None, max_age=None, issues=False, cwd=None, assigned=None):
    """(number, item id, column, draft[, closed issue numbers]) of the open platform PR of a
    worker: with cwd, the PR of that worktree (pr_matchers: the assigned PR, the folder name,
    then the branch; tangentswarm #168), else the PR whose head branch is branch."""
    from . import boardcache
    tests = pr_matchers(cwd, branch, assigned)
    if not tests:
        return None
    for age in ((max_age,) if max_age is not None else (None, 0)):  # a stale snapshot: read once more
        snap = boardcache.snapshot(g['gql'], max_age=age)
        prs = list(boardcache.open_prs(snap))
        for _, test in tests:
            for it, c in prs:
                if test(c.get('number'), c.get('headRefName') or ''):
                    row = (c['number'], it['id'], boardcache.col(it), bool(c.get('isDraft')))
                    return row + ([i['number'] for i in boardcache.closes(c)],) if issues else row
    return None


def pr_branch_of(g, n):
    """The head branch of open PR n on the board snapshot, or None."""
    from . import boardcache
    snap = boardcache.snapshot(g['gql'])
    return next((c.get('headRefName') for _, c in boardcache.open_prs(snap) if c.get('number') == n), None)


def merges_onto_main(cwd, head):
    git(cwd, 'fetch', '-q', 'origin', 'main', timeout=120)
    rc, _ = git(cwd, 'merge-tree', '--write-tree', '--no-messages', 'origin/main', head)
    return rc == 0


def hr_gate():
    from .advance import hr_gate as load
    return load()


def minbot_check(n):
    """swarm-advance --minbot N; returns its last output line."""
    r = subprocess.run([str(bin_dir() / 'swarm-advance'), '--minbot', str(n)],
                       capture_output=True, text=True, timeout=900)
    return ([l for l in (r.stdout + r.stderr).splitlines() if l.strip()] or [f'rc={r.returncode}'])[-1]


# "before I go on" asks only after a word that asks Michal in the same sentence ("confirm ...
# before I go on"). Alone it is a status note: "I wait for the test run before I go on" is not a
# question (tangentswarm #698, platform #1144).
# "Question for Michal" asks only as a lead-in with a colon: "Question for Michal:", also bold
# or as a heading ("**Questions for Michal**:", "## Question for Michal:"). A mention in prose
# or in quotes ('the PR body still says "question for Michal"') is a status note, not an ask
# (tangentswarm #808, platform #1072).
# A negated ask ("I do not need a decision from Michal") is a status note (tangentswarm #886): the
# group verb can be negated.
WAITING_RE = negation.Asks(
    r'partial scope|(?P<verb>waiting (?:for|on) (?:a |your |' + localcfg.HUMAN_RE + r'.s )?decision|'
    r'needs? (?:a |your |' + localcfg.HUMAN_RE + r'.s )?decision)|'
    r'(?<!["\'`\u201c\u2018])(?<!["\'`\u201c\u2018][*_])(?<!["\'`\u201c\u2018][*_]{2})\bquestions? for ' + localcfg.HUMAN_RE + r'(?:\*\*|__|\*|_)?[ \t]*:|'
    r'(?:confirm|answer|decide|approve|tell me|let me know|your (?:ok|okay|go-ahead|answer|decision|input|approval)|'
    + localcfg.HUMAN_RE + r')[^.?!\n]{0,120}before i (?:go on|continue)')
QUESTION_MARK = '<!-- swarm-needs-input -->'


def last_question(transcript):
    """The question in the last assistant text of a Claude transcript (JSONL), else None: the
    text, without its follow-up parts, asks when its last non-empty line ends with "?" or its
    end holds waiting words (WAITING_RE). A long finish summary gives only the part that asks
    (questioncard.question_part, tangentswarm #463)."""
    from . import questioncard as qc
    text = last_text(transcript)
    return qc.question_part(text, WAITING_RE) if text else None


def looks_like_asking(text):
    """True when text, read whole, ends in "?" or holds waiting words at its end: the old test
    for a question, before follow-up parts were dropped (tangentswarm #463). A text that passes
    this but has no question part is a status report for the owner bot (#449)."""
    return bool(text) and (ends_in_question(text) or bool(WAITING_RE.search(text, max(0, len(text) - 600))))


def last_text(transcript):
    """The last assistant text of a Claude transcript (JSONL), or None."""
    try:
        lines = Path(transcript).read_text(errors='replace').splitlines()[-400:]
    except (OSError, TypeError):
        return None
    for raw in reversed(lines):
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        msg = d.get('message') or {}
        if d.get('type') != 'assistant' or msg.get('role', 'assistant') != 'assistant':
            continue
        content = msg.get('content')
        texts = [c.get('text') or '' for c in content if isinstance(c, dict) and c.get('type') == 'text'] \
            if isinstance(content, list) else [content or '']
        text = '\n'.join(t for t in texts if t).strip()
        if not text:
            continue  # a tool call: look further back
        return text
    return None


# The columns a question for Michal moves to Needs Input. Ready too (tangentswarm #168: platform
# #643's worker asked from a speculative copy while its card was in Ready; the card stayed there
# and the swarm kept moving it). Human Review and later are left alone.
# tangentswarm #741 (Codex on PR #742): Merge Queue too. Its PRs waited in Auto Review before; a
# worker that asks while its PR waits for the Merging place must still put it on hold.
ASK_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.READY)


# The marks of one question's card move, next to its post marks in SEEN (Codex on #171). The
# Stop hook and agent_report's Reporter use the same question key, so they share them.
MOVED, MOVE_FAILED = ':moved', ':move-failed'


def answered(key, col):
    """True when the card of question key went to Needs Input before (or was there when it was
    asked) and has left it since: Michal answered and the card moved on. A late retry or a
    duplicate report of that question must not move the card back (Codex on #171)."""
    return col != board.NEEDS_INPUT and seen(key + MOVED)


def move_card(g, item, col, sh, *, n, sleep=None, expect=None):
    board.move_card(g, item, col, sh, n=n, sleep=sleep, expect=expect)


def needs_input(cwd, branch, transcript, g=None, dry=False, out=None, sh=None, merges=None, question=None,
                tell=None, force=False, outcome=None):
    """A Claude that stops with a question for Michal (a final "?", or partial scope, or
    waiting for a decision) goes to Needs Input, ALWAYS before any handoff, even with a clean,
    pushed head (platform #541, 2026-11-15: the hook marked it ready, asked Codex, the MinBot
    pass moved it to Ready, and only a racing later run moved it to Needs Input). The card
    moves from In Progress or Auto Review to Needs Input; the question is posted on the PR and
    on its issue (with QUESTION_MARK, which the MinBot pass reads; tangentswarm #156: the
    comment stands on its own and a brief-only PR body gets a summary); once per question and
    target. Never ready. question: the question text itself (a Cursor cloud agent, tangentswarm
    #188: no transcript; cwd is None, so only GitHub's mergeable state says it conflicts).
    A question about the worker's own next routine step is not for Michal (tangentswarm #762):
    own_step() tells the worker to go on, or hands it to the owner bot. tell, force, outcome:
    as for run()."""
    import hashlib
    from . import questioncard as qc
    text = None if question else last_text(transcript)
    # tangentswarm #463: the question part of the text, not the whole finish summary
    q = question or (qc.question_part(text, WAITING_RE) if text else None)
    if not q and not looks_like_asking(text):
        return None
    follow_up_only = not q  # it asks only in a follow-up part: a status report, the owner bot is told (#449)
    q = q or text
    key = f"q:{branch}:{hashlib.sha1(q.encode()).hexdigest()[:12]}"
    g = g if g is not None else hr_gate()
    if sh is None:  # Codex on #195: a caller with no runner (the cloud poll) posts for real, as run() does
        from . import tick
        sh = lambda argv: tick.sh(argv, check=True)
    # tangentswarm #168: a -vN copy still finds its PR by its worktree; a cloud agent (cwd None): the branch
    found = find_pr(g, branch, issues=True, cwd=cwd)
    if not found:
        return None
    n, item, col, _, issues = found
    if question is None:  # the worker's own last text (tangentswarm #449): a status report asks nothing
        why = ('its only ask is in a follow-up part (a status report)' if follow_up_only else
               no_question(q, col, f"{branch}@{pushed_head(cwd)[1]}" if cwd else None))
        if why:
            return not_asked(n, col, q, why, dry, out)
        if qc.self_step(q, WAITING_RE):  # tangentswarm #762: not a question for Michal
            return own_step(n, col, key, q, dry, out, tell or tell_worker, force, outcome)
    every = qc.targets(n, issues)
    todo = [t for t in every if not seen(key + t[2])]
    if not todo:
        return say(f"{branch}: the question was already handed to {localcfg.HUMAN}: no handoff", out)
    if answered(key, col):  # Codex on #171: a post retry after the answer never moves the card back
        return say(f"#{n}: the question went to Needs Input before and the card is now in {col} "
                   "(answered): not moved again, not posted again", out)
    # a retry: the move (and maybe a post) went through before, but not every post (Codex on
    # #195: a failure after the move must not leave the question unposted for good)
    partial = len(todo) < len(every) or seen(key + MOVED)
    if col not in ASK_COLS and not (col == board.NEEDS_INPUT and partial):  # #168: from Ready too
        return say(f"#{n}: the Claude asks a question, but the card is in {col}: not moved", out)
    where = ' and '.join(f"{'issue ' if noun == 'issue' else ''}#{num}" for noun, num, _ in todo)
    if not dry:
        if col != board.NEEDS_INPUT:
            move_card(g, item, board.NEEDS_INPUT, sh, n=n)
        _mark_seen(key + MOVED)
        pr = qc.info(g, n, REPO)
        try:
            qc.summarize(n, pr, issues, REPO, sh)
        except Exception as e:
            say(f"#{n}: the summary was not added to the PR body: {type(e).__name__}: {str(e)[:160]}", out)
        _, head = pushed_head(cwd) if cwd else (None, '')
        conflict = qc.conflicts(pr, cwd, head, merges or merges_onto_main)
        # tangentswarm #909: a question asked on purpose says so; falsequestion never releases it
        body = qc.body(QUESTION_MARK, n, q, pr, issues, conflict, how='asked for the worker' if question else '')
        for noun, num, suffix in todo:
            sh(qc.comment_argv(noun, num, REPO, body))
            _mark_seen(key + suffix)
    short = qc.tail_words(q, 160)  # #463: never cut mid-word
    return say(f"#{n} the {'Claude' if cwd else 'worker'} stopped with a question: ...{short} Moved the card to Needs Input and posted "
               f"the question on {where}; not marked ready." + (' (dry run)' if dry else ''), out)


def no_question(q, col, key=None):
    """Why the Claude's last text q is not a question for Michal, or None when it asks
    (tangentswarm #449, platform #826: a merge and test report whose only open point was a
    "Possible follow-up" that "needs a decision, so I did not change it" went to Needs Input):
      - it asks nothing: no "?", and no ask words (questioncard.ASK_RE) or waiting words
        (WAITING_RE) outside its follow-up parts (questioncard.open_part);
      - its head (key, branch@head) was handed off and the card is in Auto Review: only a text
        whose last line ends in "?" pulls the card back; a report at the next Stop does not."""
    from . import questioncard as qc
    if qc.asks_nothing(q) and not WAITING_RE.search(qc.open_part(q)):
        return 'it asks nothing outside its follow-up parts (a status report)'
    if key and col == board.AUTO_REVIEW and seen(HANDED + key) and not ends_in_question(q):
        return 'this head was handed off and the card is in Auto Review; the text does not end in a question'
    return None


def ends_in_question(text):
    lines = [l for l in (text or '').splitlines() if l.strip()]
    return bool(lines) and lines[-1].strip().rstrip('*_` ').endswith('?')


def not_asked(n, col, q, why, dry, out):
    """The Stop hook does not take q as a question: nothing posted, the card not moved, and
    the handoff goes on. When the card is in a column a question moves (ASK_COLS), the owner
    bot gets an exception once per PR and text, as for needs_input with no question (#442)."""
    import hashlib
    from . import agent_report
    short = ' '.join(q.split())
    if not dry and col in ASK_COLS:
        agent_report.owner_alert(
            f"#{n}: the Claude stopped with text that is not a question ({why}): the card stays in {col} "
            f"and nothing was posted. Check any follow-up in it: {short[:600]}",
            f"no-question:{REPO}#{n}:{hashlib.sha1(q.encode()).hexdigest()[:12]}", n)
    say(f"#{n}: the Claude stopped with text that is not a question ({why}): ...{short[-160:]} "
        f"Not posted; the card stays in {col}." + (' (dry run)' if dry else ''), out)
    return None


GONE_ON = ':go-on'  # tangentswarm #762: the worker was told to go on with this own-step question
GO_ON = (f"#{{n}}: your last text asks only about your own next step: {{q}} That is not a question for {localcfg.HUMAN} "
         f"(Needs Input is only for a real question for {localcfg.HUMAN}). Do not ask it: do the step yourself. Run "
         "tests in the foreground, so that nothing of yours runs after your turn. Then push and call "
         f"handoff. Ask with needs_input only when {localcfg.HUMAN} must decide or approve something.")


def own_step(n, col, key, q, dry, out, tell, force, outcome):
    """The Claude's last text q asks only about its own next routine step (tangentswarm #762,
    platform #1110: "Should I start that one test run in the foreground ...?", #1191: "Should I
    take the local screenshots ...?"). The card is not moved and nothing is posted.
      - The Stop hook (not force), the first time for this question: the worker is told to go
        on (GO_ON), and this Stop does no handoff: its step is still to do. Marked GONE_ON only
        after the tell went through (outcome 'told'); a failed tell leaves no mark.
      - Else (a done report, force; the same question again after GONE_ON; a failed tell): as
        not_asked: the owner bot gets it, and the handoff goes on."""
    if not force and col in ASK_COLS and not seen(key + GONE_ON):
        short = ' '.join(q.split())[-300:]
        if dry:
            return say(f"#{n}: the Claude asks only about its own next step: ...{short} Would tell it to go on; "
                       "not moved, no handoff (dry run)", out)
        try:
            sent = tell(n, GO_ON.format(n=n, q=short))
        except Exception as e:
            sent = False
            say(f"#{n}: the go-on tell failed: {type(e).__name__}: {str(e)[:120]}", out)
        if sent:
            _mark_seen(key + GONE_ON)
            if outcome is not None:
                outcome['state'] = 'told'
            return say(f"#{n}: the Claude asks only about its own next step: ...{short} Told it to go on; "
                       f"the card stays in {col}, nothing posted, no handoff yet", out)
        why = 'it asks only about its own next step, and the worker could not be told to go on'
    elif force:
        why = 'it asks only about its own next step, and the worker reports done'
    else:
        why = 'it asks only about its own next step' + (', again after it was told to go on'
                                                         if seen(key + GONE_ON) else '')
    return not_asked(n, col, q, why, dry, out)


def tell_worker(n, text):
    from . import slots
    return slots.tell_worker(n, text)


def run(cwd, g=None, dry=False, out=None, sh=None, sleep=time.sleep, merges=merges_onto_main, minbot=minbot_check,
        transcript=None, procs=None, tell=None, force=False, outcome=None):
    """The handoff for one worktree. Returns the logged line, or None when nothing was due.

    force (tangentswarm #120): a worker that says it is done (report_status done, the handoff
    tool) or the pane watcher that finds it idle with a clean, pushed head: the head may have
    been handed off before (a Codex finding sent it back and the worker changed nothing), so
    the once-per-head key and the open Codex findings on the head do not stop it: the PR is
    marked ready, the card goes to Auto Review and Codex is asked again. outcome: a dict that
    gets 'state': 'handed' (ready, Auto Review, Codex asked or clean) or 'question' (the
    transcript asks; Needs Input) or 'held' (the card is in a hold column, tangentswarm #404) or
    'closed' (an answer said to close the PR without merging, tangentswarm #987)."""
    from . import slots, tick, workerprocs
    sh = sh or (lambda argv: tick.sh(argv, check=True))
    procs = procs or workerprocs.leftovers
    tell = tell or tell_worker
    cwd = Path(cwd)
    if not slots.is_platform_worktree(cwd):
        return None
    from . import eventdb
    lines, error, token = [], None, _LINES.set([])
    lines = _LINES.get()
    try:
        with branch_lock(cwd):  # platform #541: two hook runs for one PR must never race
            return _run(cwd, g, dry, out, sh, sleep, merges, minbot, transcript, procs, tell, force,
                        outcome if outcome is not None else {})
    except Exception as e:
        error = f'{type(e).__name__}: {str(e)[:300]}'
        raise
    finally:
        _LINES.reset(token)
        if not dry and (lines or error):  # one row per hook run with its decision
            m = re.search(r'#(\d+)', ' '.join(lines))
            eventdb.log_event('stop', source='stop-hook', actor=cwd.name, pr=int(m.group(1)) if m else None,
                              notes=lines, error=error)


def branch_lock(cwd):
    """An exclusive lock per worktree (one PR): a second hook run waits for the first."""
    import contextlib
    import fcntl

    @contextlib.contextmanager
    def held():
        LOCKS.mkdir(parents=True, exist_ok=True)
        with open(LOCKS / f"{Path(cwd).name}.lock", 'w') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
    return held()


def _run(cwd, g, dry, out, sh, sleep, merges, minbot, transcript, procs, tell, force, outcome):
    from . import tick, workerprocs
    branch, head = pushed_head(cwd)
    if branch and len(head) == 40 and not (force and not transcript):  # force with no transcript: a done report
        closed = honor_close(cwd, branch, head, g, dry, out, sh, sleep, outcome)
        if closed:
            return closed
    if branch and transcript:  # a question for Michal goes first, whatever the head
        asked = needs_input(cwd, branch, transcript, g=g, dry=dry, out=out, sh=sh, merges=merges,
                            tell=tell, force=force, outcome=outcome)
        if asked:
            outcome.setdefault('state', 'question')  # #762: 'told' when the worker was told to go on
            return asked
    if branch is None or len(head) != 40:
        return say(f"{cwd.name}: not finished: {head}", out) if branch else None
    key = f"{branch}@{head}"
    again = seen(key) and not force
    mark_seen = (lambda k: None) if dry else _mark_seen  # a dry run records nothing
    g = g if g is not None else hr_gate()
    if again:  # one snapshot read, no second read for a PR that is gone
        from . import boardcache
        found = find_pr(g, branch, max_age=boardcache.MAX_AGE, cwd=cwd)
        if not (found and handed_back(key, found[2])):
            return None  # this head was handled before, and no handoff of it was undone since
    else:
        found = find_pr(g, branch, cwd=cwd)  # tangentswarm #168: the PR of the worktree
    if not found:
        return say(f"{branch} head {head[:7]} pushed, but no open PR on the board has this branch "
                   f"or this worktree ({cwd.name})", out)
    n, item, col, _ = found
    pr_branch = pr_branch_of(g, n)
    if pr_branch and pr_branch != branch:  # tangentswarm #168: a -vN copy is never handed off as the PR
        mark_seen(key)
        return say(f"#{n}: the worktree is on {branch}, not the PR branch {pr_branch}: no handoff", out)
    from . import agent_report
    if agent_report.pending_input(n):  # tangentswarm #53: the report goes first; not marked seen
        return say(f"#{n} head {head[:7]} pushed, but its worker reported needs-input or blocked and the "
                   "report is not handled yet: no handoff", out)
    if col == board.NEEDS_INPUT:  # tangentswarm #450: an answered question ends the hold
        col = release_answered(g, n, item, sh, dry, out) or col
    if col in board.HOLD_COLS:  # tangentswarm #404: held on purpose: handled, not a missed handoff
        # Codex on PR #418: not marked seen: a hold ends, and a later Stop at this head with the
        # card back in In Progress must run the handoff
        outcome['state'] = 'held'
        return say(f"#{n} head {head[:7]} pushed; the card is in {col} (held): no handoff; "
                   "the worker is parked", out)
    if col not in (board.IN_PROGRESS, board.AUTO_REVIEW):
        mark_seen(key)
        return say(f"#{n} head {head[:7]} pushed; the card is in {col}: nothing to do", out)
    left = procs(cwd)
    if left:  # MethBot 2026-11-15: stop dev servers before the handoff; no human kill
        if not dry:
            tell(n, workerprocs.stop_text(n, left))
        return say(f"#{n} head {head[:7]} pushed, but {len(left)} process(es) still run in the worktree "
                   f"({', '.join(str(p) for p, _ in left[:5])}): asked the worker to stop them; no handoff yet", out)
    full = None
    from . import ghretry
    for i in range(HEAD_TRIES):
        full = ghretry.retry(lambda: g['fetch'](n, refresh=True), sleep)  # tangentswarm #284
        if full.get('headRefOid') == head:
            break
        sleep(HEAD_WAIT)
    else:
        return say(f"#{n} head {head[:7]} pushed, but GitHub still shows {str(full.get('headRefOid'))[:7]}: "
                   "the pane watcher tries again", out)
    return _hand(n, item, col, head, full, key, g, sh, dry, out, minbot, force, outcome, mark_seen,
                 lambda: merges(cwd, head), branch=branch, tell=tell, sleep=sleep)


def honor_close(cwd, branch, head, g, dry, out, sh, sleep, outcome):
    """tangentswarm #987: the line when the PR of worktree cwd was closed as its newest answer says
    (closeanswer.honor), else None. GitHub is read only when the head is the Start commit. An answer
    can come after a head was handled, so the once-per-head key does not stop this."""
    from . import closeanswer
    if not closeanswer.start_head(git(cwd, 'log', '-1', '--format=%s', head)[1]):
        return None
    g = g if g is not None else hr_gate()
    found = find_pr(g, branch, cwd=cwd)
    if not found:
        return None
    line = closeanswer.honor(g, REPO, found[0], found[1], head, sh, lambda t: say(t, out), dry, sleep, Path(cwd).name)
    if line:
        outcome['state'] = 'closed'
        if not dry:
            _mark_seen(f'{branch}@{head}')
    return line


def release_answered(g, n, item, sh, dry, out):
    """tangentswarm #450: board.IN_PROGRESS when PR n's card, in Needs Input, was moved to In
    Progress because its question has an answer (Michal's, or the board owner bot's:
    advance.read_answered, a fresh read), so the done report runs the handoff; else None (the
    card stays held). The column is read again from the item itself right before the move:
    a card that left Needs Input since is not moved (its new column decides). The worker
    reports done, so it has the answer: the answer is claimed first (webhook.claim_answer), and
    the webhook does not relay it to the worker again for this move. A failed read or move
    leaves the card held, and the next Stop tries again (nothing is marked seen); a failed
    move gives back the claim it took, so a later answer relay still revives the worker."""
    from . import advance, webhook
    try:
        ok, why = advance.read_answered(g['gql'], n, REPO)
    except Exception as e:
        say(f"#{n}: the card is in {board.NEEDS_INPUT}; the answer could not be read "
            f"({type(e).__name__}: {str(e)[:120]}): held", out)
        return None
    if not ok:
        return None
    if dry:
        say(f"#{n}: the question is {why}: would move the card {board.NEEDS_INPUT} -> {board.IN_PROGRESS}", out)
        return board.IN_PROGRESS
    try:
        now = board.item_column(g, item)
        if now != board.NEEDS_INPUT:
            say(f"#{n}: the question is {why}, but the card is in {now} now: not moved", out)
            return now
        claimed = webhook.claim_answer(REPO, n)
        try:
            move_card(g, item, board.IN_PROGRESS, sh, n=n, expect=(board.NEEDS_INPUT,))
        except BaseException:
            if claimed:  # Codex on PR #455: only this call's claim; a relay's own claim stays
                webhook.release_claim(REPO, n)
            raise
    except Exception as e:
        say(f"#{n}: the question is {why}, but the card did not move to {board.IN_PROGRESS} "
            f"({type(e).__name__}: {str(e)[:120]}): held; the next Stop tries again", out)
        return None
    say(f"#{n}: the question is {why}: moved the card {board.NEEDS_INPUT} -> {board.IN_PROGRESS}", out)
    return board.IN_PROGRESS


def hand_off_remote(branch, g=None, dry=False, out=None, sh=None, minbot=minbot_check, outcome=None):
    """The handoff of a worker with no worktree on tcode (a Cursor cloud agent, tangentswarm
    #188), from GitHub state only: the same steps as run() with force (the agent says it is
    done), for the open PR of branch. A head that GitHub reports CONFLICTING is not marked
    ready; an unknown mergeable state is left to the MinBot check."""
    from . import agent_report, tick
    sh = sh or (lambda argv: tick.sh(argv, check=True))
    outcome = outcome if outcome is not None else {}
    g = g if g is not None else hr_gate()
    found = find_pr(g, branch)
    if not found:
        return say(f"{branch}: the cloud worker finished, but no open PR on the board has this branch", out)
    n, item, col, _ = found
    if agent_report.pending_input(n):
        return say(f"#{n}: the cloud worker finished, but a needs-input report is not handled yet: no handoff", out)
    if col == board.NEEDS_INPUT:  # tangentswarm #450: an answered question ends the hold
        col = release_answered(g, n, item, sh, dry, out) or col
    if col in board.HOLD_COLS:  # tangentswarm #404: held on purpose: handled
        outcome['state'] = 'held'
        return say(f"#{n}: the cloud worker finished; the card is in {col} (held): no handoff", out)
    if col not in (board.IN_PROGRESS, board.AUTO_REVIEW):
        return say(f"#{n}: the cloud worker finished; the card is in {col}: nothing to do", out)
    from . import ghretry
    full = ghretry.retry(lambda: g['fetch'](n, refresh=True))  # tangentswarm #284
    head = full.get('headRefOid') or ''
    if len(head) != 40:
        return say(f"#{n}: the cloud worker finished, but GitHub shows no head: no handoff", out)
    from . import closeanswer  # tangentswarm #987: a cloud agent that ended made no done report
    closed = closeanswer.honor(g, REPO, n, item, head, sh, lambda t: say(t, out), dry)
    if closed:
        outcome['state'] = 'closed'
        return closed
    mark_seen = (lambda k: None) if dry else _mark_seen
    return _hand(n, item, col, head, full, f"{branch}@{head}", g, sh, dry, out, minbot, True, outcome, mark_seen,
                 lambda: full.get('mergeable') != 'CONFLICTING', branch=branch)


def open_incident(key, title, what, **kw):
    from . import alerts
    return alerts.incident(key, title, what, **kw)


def merge_main_text(n, branch, head):
    """The merge-main relay for a finished worker whose head conflicts with origin/main."""
    return (f"Coordinator: PR #{n} head {branch} {head[:8]} does not merge cleanly onto origin/main, so it was "
            f"not marked ready. On branch {branch} run git fetch origin, then git merge origin/main (a merge "
            "commit; NO rebase, NO force-push). Resolve the conflicts, run the directly relevant tests, and push "
            f"{branch}. Then report done again; the handoff runs on the new head.")


LAG_WINDOW = 120  # s (tangentswarm #403): a worker launched this recently may not be in the registry yet
LAG_WAIT = 20     # s: the wait before the one retry of the relay to such a worker


def _try_tell(tell, n, text):
    """(sent, why not) of one relay attempt."""
    try:
        return bool(tell(n, text)), 'no running worker took it'
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"


def recent_launch(n, branch, now=None, claudes=None, in_flight=None, unstarted=None):
    """tangentswarm #403 (platform #786): why the worker of PR n counts as launched less than
    LAG_WINDOW s ago, or None. Such a worker may not be in the registry yet, so a relay
    refused for it is registry lag, not a PR with no worker. Signs: a start or launch of n in
    the spool now, an unstarted record of n made in the window, or a live Claude in the
    worktree of the PR's branch that started in the window."""
    from . import slots, spool
    now = time.time() if now is None else now
    n = int(n)
    reqs = (in_flight or (lambda: spool.in_flight(('start', 'launch'))))()
    if any(str(r.get('pr') or '') == str(n) for r in reqs):
        return f"a worker start of #{n} runs now"
    rec = (slots.load()['unstarted'] if unstarted is None else unstarted).get(str(n)) or {}
    if rec.get('at') and now - float(rec['at']) < LAG_WINDOW:
        return f"a worker of #{n} was launched {int(now - float(rec['at']))} s ago"
    if branch:
        for c in (slots.running() if claudes is None else claudes):
            mine = c.get('branch') == branch or folder_slug(c.get('cwd')) == branch_slug(branch)
            started = float(c.get('started') or 0)
            if mine and started and now - started < LAG_WINDOW:
                return f"a Claude started {int(now - started)} s ago in {c.get('cwd')}"
    return None


def resume_worker(n, text):
    """(ok, note): tangentswarm #403 item 1: resume PR n's parked Claude (claude --resume
    SESSION) with text as its first message (slots.revive). A revive held for a rework slot
    is queued, and the cascade runs it when a slot frees: the relay waits for that Claude."""
    from . import slots
    lines = []
    try:
        rc = slots.revive(n, text, out=lines.append, queue=True)
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"
    said = lines[-1] if lines else f'rc={rc}'
    if rc == 0:
        return True, f"resumed its worker with the relay ({said})"
    if rc == 3:
        return True, f"its worker resumes with the relay when a rework slot frees ({said})"
    return False, said


def start_worker(n, branch, head, text):
    """(ok, note): tangentswarm #403 item 2: queue a normal worker start (swarm-start-scoped,
    by the cascade's start retry) with the merge-main relay as its brief. ok only when the
    queued start carries this relay (slots.start_later, start_carries): a start queued with
    another brief would leave the relay unsent (tangentswarm #153). ok is None while a spool
    start of n is in flight (Codex on PR #415): its record is not replaced, the head is not
    marked, no incident is opened, and the next Stop (its new Claude's) tries again."""
    from . import flow, slots
    if not branch:
        return False, 'the PR head branch is unknown, so no worker start can be queued'
    if slots.start_in_flight(n):  # Codex on PR #415: it has its brief; it is not replaced
        return None, (f"a worker start of #{n} runs now with its own brief; its Claude's Stop "
                      "sends the relay")
    path = flow.RELAY_DIR / f"relay-{n}-merge-main.md"
    try:
        path.write_text(text + '\n')
        slots.one_conflict_relay(n, path)  # tangentswarm #151: never both conflict relays
        if not slots.start_later(n, branch, path):
            return False, 'a worker start of the PR is queued already with another brief'
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:160]}"
    return True, f"queued a worker start with the relay {path.name} as its brief ({head[:8]})"


def relay_merge_main(n, branch, head, tell=None, dry=False, state=None, incident=None, sleep=time.sleep,
                     resume=None, start=None, lag=None):
    """tangentswarm #148: a handoff refused for a main conflict sends the worker the
    merge-main relay itself (swarm-tick, which used to, is gone). Once per head.
    tangentswarm #403: when no worker takes the relay (tell returns False or raises):
      3. the worker was launched less than LAG_WINDOW s ago (recent_launch: the registry
         lags): wait LAG_WAIT s and send the relay once more;
      1. else, or when that fails too: resume the PR's parked Claude with the relay
         (resume_worker);
      2. else: queue a normal worker start with the relay as its brief (start_worker).
    Only when all fail is an incident opened, so the PR never sits idle with no one told.
    Returns (done, a short phrase for the log line). done is False when neither the relay
    nor the incident went through (a failed or capped incident; Codex on PR #255): nothing
    is marked, so the next run tries again."""
    from . import tick
    if dry:
        return True, 'would send the worker a merge-main relay'
    state = state or tick.State(tick.STATE_DIR / 'state.json')
    key = f"merge-main:{n}@{head}"
    if state.done(key):
        return True, 'the worker already has a merge-main relay for this head'
    tell = tell or tell_worker
    text = merge_main_text(n, branch, head)
    sent, why = _try_tell(tell, n, text)
    if sent:
        state.mark(key)
        return True, 'sent the worker a merge-main relay'
    tried = [why]
    try:
        launched = (lag or recent_launch)(n, branch)
    except Exception as e:
        launched, _ = None, tried.append(f"the launch check failed: {type(e).__name__}: {str(e)[:120]}")
    if launched:
        sleep(LAG_WAIT)
        sent, again = _try_tell(tell, n, text)
        if sent:
            state.mark(key)
            return True, f"sent the worker a merge-main relay after {LAG_WAIT} s ({launched}; the registry lagged)"
        tried.append(f"after {LAG_WAIT} s ({launched}): {again}")
    for step in (lambda: (resume or resume_worker)(n, text), lambda: (start or start_worker)(n, branch, head, text)):
        try:
            ok, note = step()
        except Exception as e:
            ok, note = False, f"{type(e).__name__}: {str(e)[:160]}"
        if ok:
            state.mark(key)
            return True, f"no running worker took the merge-main relay ({why}): {note}"
        if ok is None:  # Codex on PR #415: a worker start runs now: nothing marked, no incident
            return False, f"no running worker took the merge-main relay ({why}): {note}; the next run tries again"
        tried.append(note)
    why = '; '.join(str(t) for t in tried)
    try:
        res = (incident or open_incident)(
            key, f"#{n}: no worker took the merge-main relay",
            f"The handoff of #{n} ({branch} {head[:8]}) was refused: the head does not merge cleanly onto "
            f"origin/main. The Stop hook tried to send its worker a merge-main relay, to resume its parked "
            f"session with it and to queue a worker start with it, but each failed: {why}.",
            fix='Pending: give the worker of the PR a merge-main relay by hand, or start a worker.')
    except Exception as e:
        res = f"failed: {type(e).__name__}: {str(e)[:160]}"
    res = str(res)
    if res == 'capped' or res.startswith(('failed', 'limited')):  # no ticket: the next run tries again
        return False, f"the merge-main relay failed ({why}) and no incident was opened ({res}); the next run tries again"
    state.mark(key)  # the incident is the escalation ('dup': it is open already): no new ticket per retry
    return True, f"the merge-main relay failed ({why}): opened an incident ({res})"


def _hand(n, item, col, head, full, key, g, sh, dry, out, minbot, force, outcome, mark_seen, merges,
          branch=None, tell=None, incident=None, sleep=time.sleep):
    """The shared end of a handoff: Codex state, the merge check, ready, Auto Review, Codex.
    tangentswarm #284: ready, the "@codex review" comment (REST) and the card move try a
    rate-limited call again after each ghretry.BACKOFF delay (sleep), only while the card is
    still in col or Auto Review (Codex on PR #329: a person's move during the backoff wins)."""
    from . import ghretry, tick
    still = board.still_in(g, item, (col, board.AUTO_REVIEW))
    status, detail = tick.codex_status(full)
    pushed_after = status == 'findings' and not tick.codex_reviewed_head(full)
    if status == 'findings' and not pushed_after and not force:
        mark_seen(key)
        return say(f"#{n} head {head[:7]} pushed; Codex findings are open on this head ({detail}): "
                   "left to mn-workflow", out)
    if not merges():
        ok, what = relay_merge_main(n, branch or key.rsplit('@', 1)[0], head, tell=tell, dry=dry, incident=incident,
                                    sleep=sleep)
        if ok:  # Codex on PR #255: an unsent relay with no incident stays open to the next Stop
            mark_seen(key)
        return say(f"#{n} head {head[:7]} pushed, but it does not merge cleanly onto origin/main: "
                   f"not marked ready; {what}", out)
    if status != 'clean':  # tangentswarm #183: at the round limit, Needs Input, never ready
        from . import codexrounds
        if codexrounds.ask(n, head, 'stop-hook', full, sh=sh, dry=True, again=force)['kind'] == 'limit':
            res = codexrounds.ask(n, head, 'stop-hook', full, sh=sh, dry=dry, again=force)
            if res.get('sent'):  # Codex on PR #193: a failed Needs Input stays open to the next Stop
                mark_seen(key)
                outcome['state'] = 'question'
            return say(f"#{n} head {head[:7]} pushed. No Codex ask and not marked ready: {res['why']}"
                       + ('' if res.get('sent') or dry else '; the next Stop tries again')
                       + (' (dry run)' if dry else ''), out)
    did = []
    if full.get('isDraft'):
        if not dry:
            ghretry.mark_ready(sh, REPO, n, sleep=sleep, still=still)
        did.append('marked the pull request ready')
    if status == 'clean':
        if col == board.IN_PROGRESS and not dry:
            move_card(g, item, board.AUTO_REVIEW, sh, n=n, sleep=sleep, expect=(board.IN_PROGRESS,))
        last = minbot(n) if not dry else f'would run swarm-advance --minbot {n}'
        what = (', '.join(did) + ', and ' if did else '') + 'ran the MinBot check'
        line = f"#{n} head {head[:7]} is already Codex-clean. {what[0].upper() + what[1:]}: {last}"
    else:
        from . import codexrounds  # tangentswarm #63: the one guarded poster
        res = codexrounds.ask(n, head, 'stop-hook', full, sh=sh, dry=dry, again=force, sleep=sleep,
                              still=still)
        if res['kind'] == 'carry':  # tangentswarm #162: the same patch as a Codex-clean head
            did.append(f"carried the clean Codex result forward ({res['why']})")
        elif res['kind'] not in ('skip', 'limit'):
            did.append('posted "@codex review"')
        if col == board.IN_PROGRESS:
            if not dry:
                move_card(g, item, board.AUTO_REVIEW, sh, n=n, sleep=sleep, expect=(board.IN_PROGRESS,))
            did.append('moved the card to Auto Review')
        if res['kind'] == 'carry':  # as for a Codex-clean head: the MinBot check, in Auto Review
            did.append('ran the MinBot check: ' + (minbot(n) if not dry else f'would run swarm-advance --minbot {n}'))
        if not did:
            mark_seen(key)
            mark_seen(HANDED + key)
            outcome['state'] = 'handed'
            return say(f"#{n} head {head[:7]} pushed; already ready, in Auto Review and asked for a Codex review", out)
        what = ', '.join(did[:-1]) + (', and ' if len(did) > 1 else '') + did[-1]
        line = f"#{n} head {head[:7]} pushed. {what[0].upper() + what[1:]}." + (
            f" (Codex threads from an older head are open: {detail}; Codex re-reviews this head)"
            if pushed_after else '')
    mark_seen(key)
    mark_seen(HANDED + key)
    outcome['state'] = 'handed'
    return say(line + (' (dry run)' if dry else ''), out)


# -- install ---------------------------------------------------------------------------

def hook_command():
    return str(bin_dir() / 'swarm-stop-hook')


def linked_dirs(worktree):
    """The real paths of the top-level symlinks of a worktree that point outside it (such as
    node_modules -> the main checkout's node_modules, from .swarm.yaml)."""
    wt = Path(worktree).resolve()
    out = []
    try:
        entries = sorted(Path(worktree).iterdir())
    except OSError:
        return out
    for p in entries:
        if not p.is_symlink():
            continue
        real = Path(os.path.realpath(p))
        if real.is_dir() and wt not in real.parents and real != wt:
            out.append(str(real))
    return out


def install(worktree, command=None):
    """Write the worktree's .claude/settings.local.json (the file git ignores; other keys
    are kept): the Stop hook, and permissions.additionalDirectories for each linked directory
    outside the worktree (MethBot 2026-11-15 3:05 AM ET: the workers of ptw-521 and ptw-524
    stopped at a permission prompt for node_modules, a symlink to the main checkout).
    Returns 'added', 'present' or why not."""
    command = command or hook_command()
    path = Path(worktree) / '.claude' / 'settings.local.json'
    try:
        d = json.loads(path.read_text()) if path.exists() else {}
    except ValueError as e:
        return f'not changed: {path} is not JSON ({e})'
    if not isinstance(d, dict):
        return f'not changed: {path} is not a JSON object'
    changed = []
    stops = d.setdefault('hooks', {}).setdefault('Stop', [])
    if not any(h.get('command') == command for grp in stops for h in grp.get('hooks') or ()):
        stops.append({'hooks': [{'type': 'command', 'command': command}]})
        changed.append('stop hook')
    dirs = (d.get('permissions') or {}).get('additionalDirectories') or []
    new = [x for x in linked_dirs(worktree) if x not in dirs]
    if new:
        d.setdefault('permissions', {})['additionalDirectories'] = dirs + new
        changed.append('allowed ' + ', '.join(new))
    if not changed:
        return 'present'
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(json.dumps(d, indent=2) + '\n')
    os.replace(tmp, path)
    return 'added ' + '; '.join(changed)


def worktrees():
    from . import slots
    return sorted(p for p in slots.WORKTREE_PARENT.glob(localcfg.MAIN_TREE_PREFIX + '*') if p.is_dir())


# -- the hook ----------------------------------------------------------------------------

def hook(stdin=sys.stdin, submit=None):
    """The Stop hook: queue the handoff in the spool and return at once (exit 0, no output: a
    Stop hook must never block the Claude). It runs inside swarm-workers.slice, where sudo
    (and so every gh read through the minbot shim) fails: the swarm-promoted daemon runs
    the handoff outside the slice (tangentswarm.spool)."""
    from . import slots, spool
    try:
        event = json.loads(stdin.read() or '{}')
    except ValueError:
        event = {}
    cwd = event.get('cwd') or os.getcwd()
    if not slots.is_platform_worktree(Path(cwd)):
        return 0
    try:
        (submit or spool.submit)('stophook', cwd, transcript=event.get('transcript_path'))
    except (OSError, ValueError) as e:
        say(f"{Path(cwd).name}: stop hook not queued: {e}")
    return 0


def main(argv=None):
    from . import eventdb
    eventdb.set_source('stop-hook')
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        return hook()
    ap = argparse.ArgumentParser(prog='swarm-stop-hook', description=__doc__.split('\n', 1)[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('cwd')
    r.add_argument('--dry-run', action='store_true')
    r.add_argument('--transcript', help='the Claude transcript (JSONL): a final question moves the card to Needs Input')
    sv = sub.add_parser('serve', help='(the daemon) run one claimed spool request')
    sv.add_argument('file')
    i = sub.add_parser('install')
    i.add_argument('worktrees', nargs='*')
    i.add_argument('--all', action='store_true')
    a = ap.parse_args(argv)
    if a.cmd == 'serve':
        from . import spool
        return spool.serve(a.file)
    if a.cmd == 'run':
        try:
            line = run(a.cwd, dry=a.dry_run, out=print, transcript=a.transcript)
        except Exception as e:  # never a traceback into a Claude session
            say(f"{Path(a.cwd).name}: stop hook failed: {type(e).__name__}: {str(e)[:200]}", print)
            return 2
        if line is None:
            print('nothing to do')
        return 0
    targets = worktrees() if a.all else [Path(w) for w in a.worktrees]
    for w in targets:
        print(f"{w.name}: {install(w)}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
