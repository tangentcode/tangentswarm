"""Claude slots: new-work and rework (Michal 2026-11-14 8:43 PM ET).

Of the usual 5 to 8 running Claudes:
  new work  3 to 4 slots. First implementations of Backlog issues, each on its own branch.
            Never stopped. Finished PRs pile up in Ready, which is the buffer.
  rework    2 to 3 slots. A parked Claude is revived with `claude --resume SESSION` plus
            feedback (swarm-revive).

  (a) park     A PR in Ready: its Claude exits (/exit, through swarm_parking.park_one, which
               needs an idle Claude at an empty prompt and a clean, pushed worktree). The
               tmux window, the bash shell, the branch and the worktree stay. The Claude
               session id is recorded first, so that swarm-revive can resume it.
  (b) revive   swarm-revive PR FEEDBACK: resume that session in the PR's window in a rework
               slot, then send the feedback as one line.
  (c) signal   START_CLAUDE while fewer than NEW_SLOTS new-work Claudes run and Backlog issues
               without a PR exist (up to NEW_SLOTS_SHORT while Ready is short). The picker
               (backlog_issues) takes only the Backlog column, never Blocked or Triage, and
               never an issue with the label "triage" (no ticket number is held in
               code, tangentswarm #873). Order: launch_key, a pure sort (fast-track label,
               then the nearest milestone due date, then the lowest number).
               A slow-track issue waits in reserve until slow-track pickup is on, and then
               comes last (slowtrack, tangentswarm #218).

A running Claude is found from ~/.claude/sessions/<pid>.json (pid, sessionId, cwd, tmux
pane); only live Claudes in platform worktrees (~/ver/platform.*) take a slot. A rework Claude is
one swarm-revive started; every other one is new work. The cap MAX_CLAUDES is wider: it counts
every running Claude on the host (claude_counts).

State: ~/.local/state/swarm-flow/slots.json
  parked  {PR: {session, window, pane, worktree, branch, head, parked_at}}
  rework  {PR: {session, window, pane, worktree, branch, head, started, feedback}}
  relayed {PR: head} the head a rework relay was sent for (the cascade sends one per head)
  queued  {PR: {text, why, at}} a revive held for a rework slot (tangentswarm #102), or a
          conflicting In Progress PR that waits for a Claude (tangentswarm #101); the cascade
          runs it after its park step, in pick order, when a slot is free (run_queued)
  cursor  {PR: {agent, branch, status, ...}} a Cursor cloud agent worker (tangentswarm #188,
          tangentswarm.cursor_workers): tell_worker and revive send it a follow-up instead
  cursor_ended  {PR: record} a cloud worker whose agent ended; the PR goes back to the local path

    swarm-slots              the running Claudes by slot, and the parked sessions
    swarm-slots --park [--dry-run]   park the Claude of each PR in Ready now
    swarm-revive PR TEXT...  resume PR's Claude in a rework slot and send TEXT (- reads stdin)
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import board, localcfg

HOME = Path.home()
REPO = localcfg.MAIN_REPO
STATE = Path(os.environ.get('SWARM_SLOTS_STATE', str(HOME / '.local' / 'state' / 'swarm-flow' / 'slots.json')))
SESSIONS = Path(os.environ.get('SWARM_CLAUDE_SESSIONS', str(HOME / '.claude' / 'sessions')))
PROC = Path('/proc')  # where claude_counts finds the running Claudes; the tests set an empty one
PROJECTS = Path(os.environ.get('SWARM_CLAUDE_PROJECTS', str(HOME / '.claude' / 'projects')))
WORKTREE_PARENT = Path(os.environ.get('SWARM_WORKTREE_PARENT', str(localcfg.WORKTREES)))
NEW_SLOTS = int(os.environ.get('SWARM_NEW_SLOTS', '3'))              # new-work Claudes to keep running
NEW_SLOTS_SHORT = int(os.environ.get('SWARM_NEW_SLOTS_SHORT', '4'))  # ... while Ready is short
REWORK_SLOTS = int(os.environ.get('SWARM_REWORK_SLOTS', '3'))
LAUNCH_GRACE = int(os.environ.get('SWARM_LAUNCH_GRACE', '2700'))  # s: a named issue is not named again
LAUNCHING_TTL = int(os.environ.get('SWARM_LAUNCHING_TTL', '1800'))  # s: a queued launch, until its PR exists
# Every live Claude on the host counts. The default is the value that ~/bin/swarm-advance sets for
# the cascade, so the cascade, the launcher and the status page use one cap (tangentswarm #956).
MAX_CLAUDES = int(os.environ.get('SWARM_MAX_CLAUDES', '9'))
# tangentswarm #65 (Michal 2026-11-16 3:17 PM ET): a conflict fix for fill never waits for
# a rework slot; the only limits are the live Claudes and the host MemAvailable.
CONFLICT_MAX_CLAUDES = int(os.environ.get('SWARM_CONFLICT_MAX_CLAUDES', '9'))
CONFLICT_AVAIL_MIN = int(float(os.environ.get('SWARM_CONFLICT_AVAIL_MIN_GB', '1.5')) * 1024 ** 3)
TMUX_SESSION = 'agents'
FEEDBACK_MAX = 4000
QUEUE_REFUSALS = int(os.environ.get('SWARM_QUEUE_REFUSALS', '3'))  # refusals before a waiting PR is flagged
# tangentswarm #498: after QUEUE_REFUSALS refusals in a row, a queued revive is tried again only
# every QUEUE_RETRY seconds, not on every cascade pass (platform #120: 81 refusals in two hours).
QUEUE_RETRY = int(os.environ.get('SWARM_QUEUE_RETRY', '1800'))
NO_CONVERSATION = 'No conversation found'  # Claude's answer to --resume/--continue with no session


# -- state ------------------------------------------------------------------------

def load(path=None):
    try:
        d = json.loads((path or STATE).read_text())
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    return {'parked': dict(d.get('parked') or {}), 'rework': dict(d.get('rework') or {}),
            'relayed': dict(d.get('relayed') or {}), 'named': dict(d.get('named') or {}),
            'launching': dict(d.get('launching') or {}), 'unstarted': dict(d.get('unstarted') or {}),
            'told': dict(d.get('told') or {}), 'queued': dict(d.get('queued') or {}),
            'stuck': dict(d.get('stuck') or {}),
            'cursor': dict(d.get('cursor') or {}), 'cursor_ended': dict(d.get('cursor_ended') or {}),
            'cursor_hold': dict(d.get('cursor_hold') or {}),  # tangentswarm #708
            'refused': dict(d.get('refused') or {})}  # tangentswarm #994: start_refused


def save(d, path=None):
    path = path or STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')  # one per writer
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


@contextlib.contextmanager
def update(path=None):
    """The state for one read-modify-write, under an interprocess lock (Codex on PR #26: the
    spool's launchers, the cascade and park wrote the file at the same time, and one could
    drop another's unstarted or parked record). It is saved on exit when it changed. Never
    nest two update() blocks: flock on a second fd of the same file would wait for itself."""
    path = path or STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = load(path)
            before = json.dumps(d, sort_keys=True)
            yield d
            if json.dumps(d, sort_keys=True) != before:
                save(d, path)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


@contextlib.contextmanager
def delivering(n, path=None):
    """tangentswarm #826 (Codex on PR #827): the delivery claim of the queued revive of PR n.
    Yields True when this caller holds it, False when another delivery of n runs now (it is
    never waited for: that one sends the report). Every consumer of a queued entry (the
    cascade's run_queued, the pane watcher's redelivery) re-reads the entry, revives and drops
    it while it holds the claim, so one entry is delivered once. The lock file is its own, so
    update() can run inside it. The claim is released on every path (class 6)."""
    path = path or STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f"{path.name}.deliver-{int(str(n).lstrip('#'))}.lock"), 'a') as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def deliver_queued(n, check, send, path=None):
    """tangentswarm #826 (Codex on PR #827): deliver the queued revive of PR n once. Under the
    delivery claim (delivering): read the entry again, and when check(entry) holds, return
    send(entry), else None. send drops the entry on success (revive does) before the claim is
    released. None also when another delivery of n runs now."""
    with delivering(n, path) as got:
        if not got:
            return None
        rec = load(path)['queued'].get(str(int(str(n).lstrip('#'))))
        if not rec or not check(rec):
            return None
        return send(rec)


def et_now():
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M ET')
    except Exception:
        return datetime.now().strftime('%Y-%m-%d %H:%M')


# -- running Claudes ----------------------------------------------------------------

def is_platform_worktree(cwd):
    """A worker worktree ~/ver/platform.<slug> (the main checkout ~/ver/platform is not one)."""
    p = Path(cwd or '')
    return p.parent == WORKTREE_PARENT and p.name.startswith(localcfg.MAIN_TREE_PREFIX)


def _alive(pid):
    """True while pid is a live claude process (a reused pid runs something else)."""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
        if stat.rsplit(')', 1)[1].split()[0] in ('Z', 'X'):
            return False
        return b'claude' in Path(f'/proc/{pid}/cmdline').read_bytes()
    except (OSError, IndexError):
        return False


def _git(cwd, *args):
    try:
        r = subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return r.stdout.strip() if r.returncode == 0 else ''


def _branch_of(cwd):
    """The branch of the worktree that holds cwd, or ''. During a rebase HEAD is detached, so
    then it is the branch that is rebased (#94: a worker mid-rebase still owns its PR)."""
    b = _git(cwd, 'symbolic-ref', '--short', '-q', 'HEAD')
    if b:
        return b
    from . import sanity
    root = sanity.worktree_root(str(cwd))
    return (sanity.git_info(root)[1] or '') if root else ''


def project6_repo(cwd):
    """The repo of a swarm-flow worker worktree ~/ver/<repo name>.<slug> (tangentswarm #19:
    tangentswarm and methodology; #220: any repo of a board that runs the swarm flow,
    board.worktree_repo), else None. The main checkouts are not ones."""
    from . import board
    p = Path(cwd or '')
    if p.parent != WORKTREE_PARENT:
        return None
    return board.worktree_repo(p.name, p)


def running(sessions=None, alive=None, branch_of=None, where=None):
    """[{pid, session, cwd, pane, status, branch}] for live Claudes in platform worktrees.
    where: another test of the session's cwd (tangentswarm #99: a Project 6 repo's worktrees)."""
    branch_of = branch_of or _branch_of
    alive = alive or _alive
    where = where or is_platform_worktree
    out = []
    for f in sorted((sessions or SESSIONS).glob('*.json')):
        try:
            d = json.loads(f.read_text())
            pid = int(d.get('pid') or f.stem)
        except (OSError, ValueError, TypeError):
            continue
        if not where(d.get('cwd')) or not alive(pid):
            continue
        tm = d.get('tmux') or ''  # "agents:@<window>.%<pane>"
        pane = tm.rsplit('.', 1)[-1] if tm.startswith(TMUX_SESSION + ':') else ''
        out.append(dict(pid=pid, session=d.get('sessionId') or '', cwd=d['cwd'], pane=pane,
                        status=d.get('status') or '', branch=branch_of(d['cwd']),
                        started=_started(d)))
    stuck = stuck_panes()
    for c in out:  # tangentswarm #168: a stuck worker is not a live worker of its PR
        c['stuck'] = bool(c['pane']) and c['pane'] in stuck
    return out


def _started(d):
    """The start time (epoch s) of a Claude session file: its startedAt is in ms. 0 when unknown."""
    try:
        return float(d.get('startedAt') or 0) / 1000
    except (TypeError, ValueError):
        return 0.0


def attach_prs(claudes, prs):
    """Set c['pr'] and c['col'] from the open PR whose head branch the worktree is on, else
    (tangentswarm #168: a worker on a speculative -vN copy) the PR whose branch the worktree
    folder is named after (None: no PR yet)."""
    from .stophook import branch_slug, folder_slug
    open_ = {n: p for n, p in prs.items() if p.get('state', 'OPEN') == 'OPEN'}
    by_branch = {p.get('branch'): n for n, p in open_.items()}
    by_slug = {branch_slug(p.get('branch')): n for n, p in open_.items() if p.get('branch')}
    for c in claudes:
        c['pr'] = by_branch.get(c.get('branch')) or by_slug.get(folder_slug(c.get('cwd')))
        c['col'] = (prs.get(c['pr']) or {}).get('col')
    return claudes


DONE_COLS = (board.READY, board.STAGING, board.HUMAN_REVIEW)


def kinds(claudes, state):
    """{'new', 'rework', 'done'}: rework when swarm-revive started it; done when its PR is in
    Ready or later and it waits to be parked (it holds no new-work slot); else new work."""
    rw = state.get('rework') or {}
    out = {'new': [], 'rework': [], 'done': []}
    for c in claudes:
        r = rw.get(str(c.get('pr'))) or {}
        mine = r and (r.get('worktree') == c.get('cwd') or (r.get('session') and r.get('session') == c.get('session')))
        out['rework' if mine else 'done' if c.get('col') in DONE_COLS or c.get('stuck') else 'new'].append(c)
    return out


def rework_holders(st, claudes, skip=None):
    """[(PR key, claude)]: the live Claudes that hold a rework slot. A rework record's Claude
    holds one, except (tangentswarm #707: 3 stuck workers held all 3 slots for 19 to 37 hours,
    and the revive queue never drained):
      - a stuck Claude (its pane is in st['stuck'], or c['stuck']): it cannot take a relay,
        finish or park, the same rule as kinds() (tangentswarm #168);
      - the Claude of a PR whose card is in Blocked (the record's 'blocked' flag, set by the
        cascade's park step, park_ready).
    skip: the PR being revived (its own Claude is not a rival)."""
    stuck = {r.get('pane') for r in (st.get('stuck') or {}).values() if r.get('pane')}
    by_wt = {r.get('worktree'): k for k, r in (st.get('rework') or {}).items()
             if k != str(skip) and not r.get('blocked') and r.get('worktree')}
    return [(by_wt[c['cwd']], c) for c in claudes if c.get('cwd') in by_wt
            and not c.get('stuck') and not (c.get('pane') and c['pane'] in stuck)]


def latest_session(worktree, projects=None):
    """The newest Claude session id for a worktree, from ~/.claude/projects (a fallback when
    nothing was recorded at park time)."""
    d = (projects or PROJECTS) / re.sub(r'[^A-Za-z0-9]', '-', str(worktree))
    try:
        files = sorted(d.glob('*.jsonl'), key=lambda f: f.stat().st_mtime)
    except OSError:
        return None
    return files[-1].stem if files else None


# -- (c) Backlog issues without a PR: the launch picker ----------------------------------------------------

def launch_key(issue):
    """The launch sort key of one issue (Michal 2026-11-15 12:31 AM ET: a deterministic sort,
    no LLM choice). A pure function of {number, labels, milestone, due}:
      (1) fast-track first (the label "fast-track", or the active fast-track: issue['ft']);
      (2) then the milestone due date, nearest first; a milestone without a due date after
          every dated one; no milestone last;
      (3) then the lowest issue number."""
    return board.pick_key(issue)  # the one shared pick order (tangentswarm #35)


def key_text(issue):
    """The sort key as START_CLAUDE prints it, e.g. #507=(ft:no,due:2026-11-20 ptw 15,n:507)."""
    ft, _, _, n = launch_key(issue)
    due = (issue.get('due') or '')[:10]  # from the issue: a fast-track key holds no due date
    when = f"{due} {issue.get('milestone')}" if due else f"none {issue.get('milestone')}" if issue.get('milestone') else 'none'
    return f"#{n}=(ft:{'yes' if ft == 0 else 'no'},due:{when},n:{n})"


def taken_issues(snap, prs=None):
    """The issues an open PR closes (board snapshot and board PRs)."""
    from . import boardcache
    taken = {i['number'] for _, c in boardcache.open_prs(snap) for i in boardcache.closes(c)}
    return taken | {i for p in (prs or {}).values() if p.get('state', 'OPEN') == 'OPEN' for i in p.get('closes') or ()}


def backlog_issues(snap, active_ft=None, prs=None, named=None, now=None, launching=None, slow=None):
    """The launch picker (Michal 2026-11-15 12:16 AM ET: START_CLAUDE named Parked #344 while
    Backlog held the approved issues). Open platform issues in the BACKLOG column (by option
    id; so never Triage, Inbox, Discuss, Active or Blocked) that no open PR closes, without the
    label "triage", and not named by START_CLAUDE in the last
    LAUNCH_GRACE s (named: {number: time}; its Claude has no PR yet). Sorted by launch_key.
    A plan issue (umbrella.is_plan) is never picked (tangentswarm #982). Nor is a card for the
    cloud or for another agent than Claude (workeragent.is_local_default, tangentswarm #1029).
    A slow-track issue is left out unless slow-track pickup is on (slow, default
    slowtrack.enabled()); then it comes after every other issue (tangentswarm #218).
    snap: the board snapshot (boardcache); prs: board PRs ({n: {closes}})."""
    from . import boardcache, umbrella, workeragent
    now = time.time() if now is None else now
    taken = taken_issues(snap, prs)
    recent = {int(k) for k, t in (named or {}).items() if now - float(t) < LAUNCH_GRACE}
    recent |= {int(k) for k, t in (launching or {}).items() if now - float(t) < LAUNCHING_TTL}
    out = []
    for it, c in boardcache.open_issues(snap):
        n = c['number']
        if boardcache.col(it) != board.BACKLOG or n in taken or n in recent:
            continue
        labels = [l['name'] for l in (c.get('labels') or {}).get('nodes') or []]
        if 'triage' in {l.lower() for l in labels} or umbrella.is_plan(c):
            continue
        if not workeragent.is_local_default(labels, (it.get('agent') or {}).get('name')):
            continue
        m = c.get('milestone') or {}
        out.append(dict(number=n, title=c.get('title') or '', labels=labels, milestone=m.get('title'),
                        due=m.get('dueOn'), ft=board.is_active_fast_track(n, (), active_ft)))
    from . import slowtrack  # tangentswarm #218: slow-track issues wait in reserve
    return slowtrack.order(out, launch_key, slow)


def launch_mark(numbers, path=None, now=None):
    """Issues whose launch is queued: the picker skips them until the launch ends."""
    now = time.time() if now is None else now
    with update(path) as d:
        d['launching'] = {k: t for k, t in d['launching'].items() if now - float(t) < LAUNCHING_TTL}
        d['launching'].update({str(n): now for n in numbers})


def unstarted_add(pr, path=None, now=None, **rec):
    """A launch made the PR and its window: until a claude runs there, the PR is unstarted.
    Each signal pass retries it, and it takes a new-work slot meanwhile."""
    with update(path) as d:
        d['unstarted'][str(pr)] = dict(rec, at=time.time() if now is None else now, queued=0)


def brief_pending(pr, pane, unit, brief, branch='', issue=None, path=None, now=None):
    """Its Claude runs, but the brief line was not sent (Codex on PR #26: the launch counted
    as done and the Claude had no task). The unstarted record keeps the pane, so the start
    retry (retry_starts -> start_existing) sends only the brief line."""
    with update(path) as d:
        rec = d['unstarted'].setdefault(str(pr), {})
        rec.update(branch=branch or rec.get('branch', ''), brief=str(brief), setup='done', brief_pane=pane,
                   unit=unit, at=time.time() if now is None else now, queued=0)
        if issue is not None:
            rec['issue'] = issue


def claude_runs(d, n, pane):
    """tangentswarm #151 (platform #567): a resume (or a feedback to a running Claude) gave PR n
    a Claude in pane. Its unstarted record must not start another worker (swarm-start-scoped
    refuses: one Claude per worktree, and the retry ran forever). A record with a brief keeps
    it for this pane only (brief_pane: the start retry sends the brief line); one with no brief
    goes. A record whose setup is not done stays as it is (Codex on PR #253): the start retry
    finishes the setup, then sends the brief to the live Claude (Launcher.brief_to_live).
    d: the slots state inside update()."""
    rec = d['unstarted'].get(str(n))
    if rec is None or rec.get('cloud') or rec.get('setup', 'done') != 'done':
        return
    if rec.get('brief'):
        rec.update(brief_pane=pane, unit=None, setup='done')
    else:
        d['unstarted'].pop(str(n), None)


def unstarted_done(pr, path=None):
    with update(path) as d:
        d['unstarted'].pop(str(pr), None)


def unstarted_retry(pr, path=None):
    """The retry failed: it may be queued again on a later pass."""
    with update(path) as d:
        if str(pr) in d['unstarted']:
            d['unstarted'][str(pr)]['queued'] = 0


def launch_done(n, path=None, refused=None):
    """The launch of issue n ended (its draft PR exists, or it failed and may be tried again).
    refused: why a capacity gate refused it (tangentswarm #994, start_refused). Both go in one
    write: a signal pass that sees the record also sees the issue as free to pick."""
    with update(path) as d:
        d['launching'].pop(str(n), None)
        if refused:
            d['refused'][REPO] = dict(at=time.time(), why=str(refused)[:300])


def start_refused(why, path=None, now=None):
    """tangentswarm #994: a capacity gate (the load, the memory or the Claude cap) refused a
    new-work start of REPO while a slot was free and Backlog had work. No event comes when the
    capacity is back, so the record makes swarm-promoted run the cascade then
    (promoted.waiters_due). Keyed by owner/repo."""
    with update(path) as d:
        d['refused'][REPO] = dict(at=time.time() if now is None else now, why=str(why)[:300])


def start_not_refused(seen, path=None):
    """The signal pass that read the record `seen` refused no start: drop it. A record that a
    launch wrote after that read stays (tangentswarm #994)."""
    if not seen:
        return
    with update(path) as d:
        if d['refused'].get(REPO) == seen:
            d['refused'].pop(REPO)


def live_claudes(sessions=None, pids=None):
    """How many Claudes count against the MAX_CLAUDES cap: every running Claude of ours, busy or
    idle, a worker or not (Michal 2026-12-29 2:13 AM ET, tangentswarm #956: an idle Claude that
    is not on a ticket, such as the live slot, counts too)."""
    return claude_counts(sessions, pids)[0]


def claude_counts(sessions=None, pids=None):
    """(counted, working): counted is live_claudes, and working is how many of the counted
    Claudes are not idle at their prompt (tangentswarm #745), so working is never more than
    counted. /proc says which Claudes run (sanity.claude_pids; pids: that list, for a test). The
    session files give only the status: a Claude with no session file or no status is idle."""
    from . import livestate, sanity
    pids = sanity.claude_pids(PROC) if pids is None else pids
    recs = livestate.sessions(sessions)
    return len(pids), sum((recs.get(p, {}).get('status') or 'idle') != 'idle' for p in pids)


def claude_load(spool=None):
    """What a new Claude start is admitted against (MAX_CLAUDES), from live state only
    (tangentswarm #44, Michal 2026-11-15 7:17 PM ET: never from reservations or held
    lists): the Claudes that run now, plus the launch and start requests waiting or
    running in the spool (each is a Claude about to start). A cloud request starts a Cursor
    agent, not a Claude on this host (tangentswarm #188): it does not count."""
    from . import spool as _spool
    return live_claudes() + len([r for r in _spool.in_flight(spool=spool) if not r.get('cloud')])


def mem_available(meminfo=None):
    """The host MemAvailable in bytes, read live from /proc/meminfo, or None when unreadable."""
    try:
        text = meminfo() if meminfo else Path('/proc/meminfo').read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) * 1024
    return None


def conflict_capacity(load=None, avail=None):
    """(ok, why): may a conflict fix start a Claude? Only CONFLICT_MAX_CLAUDES live Claudes
    (claude_load: running plus starts in the spool) and CONFLICT_AVAIL_MIN host MemAvailable
    hold it (tangentswarm #65); no rework-slot limit."""
    busy = claude_load() if load is None else load
    if busy >= CONFLICT_MAX_CLAUDES:
        return False, f"{busy} Claudes run or start (cap {CONFLICT_MAX_CLAUDES})"
    avail = mem_available() if avail is None else avail
    if avail is not None and avail < CONFLICT_AVAIL_MIN:
        return False, f"MemAvailable {avail // 1024 ** 2} MB (needs {CONFLICT_AVAIL_MIN // 1024 ** 2} MB)"
    return True, ''


def worker_memory():
    """The worker slice memory, read live (launches.memory), or None when unknown."""
    from . import launches
    return launches.memory()


def _start_state(mem=None):
    """The host state of the start gate: worker_memory(), or only the CPU load when the memory
    cannot be read (the load and the Claude count still cap)."""
    try:
        return (mem or worker_memory)()
    except Exception:
        return dict(load=list(os.getloadavg()), cpus=os.cpu_count() or 1)


def capacity(spool=None, mem=None, mine=0):
    """(free Claude starts, why none): MAX_CLAUDES minus claude_load(), and no more than the
    worker memory and the CPU load admit (launches.start_room, read live). tangentswarm #955:
    the starts that the load does not show yet (startgate.starting) take their part of the load.
    mine: requests of the caller's own that claude_load() already counts (a launch checking its
    own capacity). Such a caller takes its part of the load with start_slot, so the other
    starts are counted there and not here."""
    from . import launches, startgate
    m, room = _start_state(mem), None
    if m is not None:
        try:
            starting = 0 if mine else startgate.starting(spool)
        except OSError as e:  # fail closed, like the Project 6 gate
            return 0, f"cannot read the recent starts ({type(e).__name__}: {str(e)[:120]})"
        room, why = launches.start_room(m, starting)
        if room == 0:
            return 0, why
    load = claude_load(spool) - mine
    if load >= MAX_CLAUDES:
        return 0, f"{load} Claudes run or start (cap {MAX_CLAUDES})"
    free = MAX_CLAUDES - load
    return (free if room is None else min(free, room)), ''


def start_slot(k, also=()):
    """tangentswarm #955: the start gate of one platform worker (startgate.slot): the memory and
    the load, read now, with the claimed and recent starts of the others counted. A context
    manager that yields why the start is held, or None when it is claimed. MAX_CLAUDES is not
    checked here: capacity() did that, and claude_load() counts a worker that runs while its
    request is still in the spool twice."""
    from . import launches, startgate

    def check(others):
        m = _start_state()
        return None if m is None else launches.start_room(m, others)[1]
    return startgate.slot(k, check, also)


def prune_named(taken, path=None, now=None):
    """Drop stale 'named' entries: an issue named by a pass that never launched it (before
    the launcher) has no open PR, and its entry hid it from the picker for 45 minutes
    (2026-11-15: #399-#431, #502, #503). Named means "its draft PR exists", so an entry
    whose issue no open PR closes (and older than 10 minutes: a new PR can lag in the board
    snapshot) is dropped. Returns the dropped issue numbers."""
    now = time.time() if now is None else now
    with update(path) as d:
        drop = [k for k, t in d['named'].items()
                if int(k) not in taken and now - float(t) > 600]  # a new PR may lag in the snapshot
        for k in drop:
            d['named'].pop(k)
    return sorted(int(k) for k in drop)


def mark_named(numbers, path=None, now=None):
    """Keep the issues START_CLAUDE named, so the next pass does not name them again while
    their Claude has no PR yet. Entries older than LAUNCH_GRACE are dropped."""
    now = time.time() if now is None else now
    with update(path) as d:
        d['named'] = {k: t for k, t in d['named'].items() if now - float(t) < LAUNCH_GRACE}
        d['named'].update({str(n): now for n in numbers})


def start_plan(new_running, issues, ready, ready_target):
    """(n, target): how many new-work Claudes to start. The target is NEW_SLOTS, or
    NEW_SLOTS_SHORT while Ready is below ready_target; never more than the issues waiting."""
    target = NEW_SLOTS_SHORT if ready < ready_target else NEW_SLOTS
    return max(0, min(target - new_running, len(issues))), target


# -- (a) park the Claude of a PR in Ready ------------------------------------------------

def parking():
    """tangentswarm.swarm_parking: tmux, /exit and launch mechanics, with its own checks (idle
    Claude at an empty prompt, clean and pushed worktree, no test slot). It was the untracked
    ~/bin/swarm_parking.py until tangentswarm #214."""
    from . import swarm_parking
    return swarm_parking


# swarm_parking.Host drives tmux with the deployed tangentswarm checkout (agents, registry,
# tmux: the bash-shell launch rules). A caller that puts another checkout first on sys.path
# (the swarm-advance and swarm-revive wrappers) would give it older modules, so the Host gets
# them from TMUX_SRC under their own package name.
TMUX_SRC = Path(os.environ.get('SWARM_TMUX_SRC', str(HOME / 'srv' / 'swarm-tmux')))
TMUX_PKG = 'swarm_tmux_live'


def _tmux_modules(src=None):
    import importlib
    import importlib.util
    if TMUX_PKG not in sys.modules:
        init = (src or TMUX_SRC) / 'tangentswarm' / '__init__.py'
        spec = importlib.util.spec_from_file_location(TMUX_PKG, init, submodule_search_locations=[str(init.parent)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[TMUX_PKG] = mod
        spec.loader.exec_module(mod)
    return [importlib.import_module(f'{TMUX_PKG}.{m}') for m in ('agents', 'registry', 'tmux')]


PLATFORM_REPO = localcfg.MAIN_REPO  # the repo rest_pr_branch reads (platform workers only)


def make_host(sp):
    """swarm_parking.Host with the deployed tmux modules (see TMUX_SRC); sp.Host() when that
    checkout is missing. Either way its pr_branch reads through REST (rest_pr_branch)."""
    if not (TMUX_SRC / 'tangentswarm' / 'registry.py').exists():
        return rest_pr_branch(sp.Host())
    agents, registry, tmux = _tmux_modules()
    h = sp.Host.__new__(sp.Host)
    h.agents, h.tmux, h.registry = agents, tmux, registry
    h.tmux_run = tmux.run_checked
    h.env = dict(os.environ, XDG_RUNTIME_DIR=sp.RUNTIME_DIR)
    return rest_pr_branch(h)


def rest_pr_branch(h, sleep=time.sleep):
    """tangentswarm #259: host h with a pr_branch that cannot mistake a rate limit for "no
    PR". swarm_parking's own pr_branch reads `gh pr view` (GraphQL) and gives None for any
    error, so resolve refused a relay for platform #759 with "not in the registry and gh has
    no PR #759" while GraphQL was rate-limited. This one reads REST, retries a rate limit with
    a backoff (ghretry), gives None only for a 404, and raises RateLimited when the limit
    holds; resolve passes that up, and the relay stays queued (Flow.to_worker)."""
    from . import ghretry

    def sh(argv):
        return h.run(*argv).stdout  # Host.run raises with the gh error text

    h.pr_branch = lambda pr: ghretry.pr_branch(sh, PLATFORM_REPO, pr, sleep=sleep)
    return h


def _park(c, out):
    """/exit the Claude in pane c['pane'] through swarm_parking.park_one. Sets c['window'].
    Its last screen is saved first (parking.save_for). Returns None when parked, else why not."""
    sp = parking()
    host = make_host(sp)
    with sp.flocked('park.lock', timeout=120) as got:
        if not got:
            return 'another swarm-park holds the park lock'
        p = next((p for p in host.panes() if p['pane'] == c['pane']), None)
        if not p:
            return f"pane {c['pane']} is not in the {sp.SESSION} tmux session"
        c['window'] = p['window']
        from .agent_report import close_menu, still_running
        try:  # tangentswarm #307: park_one's /exit would stop on Claude's exit menu
            screen = host.screen(c['pane'])[0]
        except Exception as e:
            return f"pane {c['pane']}: screen not read ({e}); not parked"
        menu = close_menu(c, screen)  # tangentswarm #366: it already sits on that menu
        if menu is not False:
            return menu
        bg = still_running(screen)
        if bg:
            return bg
        from . import parking as parking_mod  # tangentswarm #367: the last screen first; no screen, no park
        saved, bad = parking_mod.save_for(c, note='parked (swarm_parking.park_one)')
        if bad:
            return f"pane {c['pane']}: {bad}; not parked"
        out(f"park: pane {c['pane']}: last screen saved in {saved}")
        try:
            sp.park_one(host, p, log=lambda s: out('park: ' + s))
        except sp.Refused as e:
            return str(e)
    return None


IDLE_PARK = int(os.environ.get('SWARM_IDLE_PARK', '1800'))  # s idle before a non-PR worker is parked
# code-nnn-branch. The code is a window code (board.window_code): one or more parts joined by a
# hyphen, each a letter and then letters or digits (imp, b4, b4-gd). nnn is the first all-digit
# part, and a branch part must follow it (tangentswarm #537).
WORKER_WINDOW = re.compile(r'^[a-z][a-z0-9]*(?:-[a-z][a-z0-9]*)*-\d+-.')
NO_PARK_PREFIXES = tuple(os.environ.get('SWARM_NO_PARK', 'meth-').split(','))  # coordinator sessions


def idle_others(sessions=None, alive=None, now=None, windows=None):
    """Michal 2026-11-15 4:40 AM ET: idle agents are closed with /exit, keeping the window. The
    Claudes that no PR card governs: a live Claude outside the platform worktrees, in a
    worker window (code-nnn-branch, such as imp-22-rtl-eval or b4-48-fix) of the agents tmux session,
    idle for IDLE_PARK s or more (statusUpdatedAt). Coordinator windows (NO_PARK_PREFIXES)
    are never parked. Returns [{pid, session, cwd, pane, window, idle_s}]."""
    alive = alive or _alive
    now = time.time() if now is None else now
    windows = windows if windows is not None else _pane_windows()
    out = []
    for f in sorted((sessions or SESSIONS).glob('*.json')):
        try:
            d = json.loads(f.read_text())
            pid = int(d.get('pid') or f.stem)
        except (OSError, ValueError, TypeError):
            continue
        if not alive(pid) or is_platform_worktree(d.get('cwd')) or d.get('status') != 'idle':
            continue
        tm = d.get('tmux') or ''
        if not tm.startswith(TMUX_SESSION + ':'):
            continue
        pane = tm.rsplit('.', 1)[-1]
        window = windows.get(pane, '')
        if not WORKER_WINDOW.match(window) or window.startswith(NO_PARK_PREFIXES):
            continue
        idle = now - float(d.get('statusUpdatedAt') or d.get('updatedAt') or now * 1000) / 1000
        if idle >= IDLE_PARK:
            out.append(dict(pid=pid, session=d.get('sessionId') or '', cwd=d.get('cwd') or '', pane=pane,
                            window=window, idle_s=int(idle)))
    return out


def _pane_windows():
    r = subprocess.run(['tmux', 'list-panes', '-s', '-t', TMUX_SESSION, '-F', '#{pane_id} #{window_name}'],
                       capture_output=True, text=True, timeout=30)
    return dict(line.split(' ', 1) for line in (r.stdout or '').splitlines() if ' ' in line)


def park_idle_others(dry=False, out=print, found=None, park=None):
    """/exit each idle non-PR worker (idle_others), keeping its window and session record.
    Returns the parked windows."""
    done = []
    for c in (idle_others() if found is None else found):
        mins = c['idle_s'] // 60
        if dry:
            out(f"park: would park {c['window']} ({c['pane']}): idle {mins} min, no PR card")
            continue
        why = (park or _park)(c, out)
        if why:
            out(f"park: {c['window']} not parked: {why}")
            continue
        with update() as st:
            st['parked'][c['window']] = dict(session=c['session'], pane=c['pane'], worktree=c['cwd'],
                                             window=c['window'], parked_at=et_now())
        done.append(c['window'])
        out(f"park: {c['window']} parked after {mins} min idle; session {c['session']} kept; its window stays")
        _event('park', actor=c['window'], notes=[f"idle {mins} min, no PR card; session {c['session']}"])
    return done


def revive_reason(text):
    """Why a Claude was revived, from its feedback: 'shots' for the screenshot job."""
    return 'shots' if 'needs screenshots before Human Review' in (text or '') else 'rework'


def shots_waived(n):
    """True when the screenshots of platform PR n are waived (shotswaiver). A failed read is
    False: the worker keeps running and the next pass reads again."""
    if not n:
        return False
    from . import shotswaiver
    try:
        return bool(shotswaiver.waiver(REPO, n))
    except Exception:
        return False


def rework_open(rw, pr, head, n=None):
    """Why a rework Claude whose PR is in Ready must keep running, or None (park it).
    MethBot 2026-11-15 3:35 AM ET: #519's worker added the screenshots to the body (no new
    head) and stayed in a rework slot, so rework=3/3 held #516 with NEEDS_WORKER.
      - revived for the screenshot job: it runs until the body has an image, or until Michal
        or the owner bot waived the screenshots of the PR (tangentswarm #938);
      - revived for anything else: the card is back in Ready, so the reason is gone."""
    if not rw:
        return None
    if (rw.get('reason') or revive_reason(rw.get('feedback'))) == 'shots':
        from .gatechecks import image_urls
        if not image_urls(pr.get('body') or '') and not shots_waived(n):
            return 'its PR body has no screenshot yet'
    return None


def park_ready(prs, cols, dry=False, out=print, claudes=None, park=None, path=None, table=None):
    """(a) Park the Claude of each PR in Ready, Merging or Human Review: record its session
    id, then /exit it (swarm_parking.park_one parks only an idle Claude at an empty prompt).
    MethBot 2026-11-15 4:13 AM ET: #531 and #532 sat in Merging with idle Claudes that held
    two of the cap slots, because park looked only at Ready. The tmux window, its shell, the
    branch and the worktree stay. A rework Claude keeps running only while the reason it was
    revived for is open (rework_open). Returns the parked PR numbers."""
    ready = {p['number']: col for col in DONE_COLS for p in cols.get(col, [])}
    claudes = attach_prs(running() if claudes is None else claudes, prs)
    st = load(path)
    gone = [k for k in st['rework'] if prs and (prs.get(int(k)) or {}).get('state', 'GONE') != 'OPEN']  # closed, merged
    if gone and not dry:
        with update(path) as st:
            for k in gone:
                st['rework'].pop(k, None)
    if prs and not dry:
        mark_blocked(prs, out=out, path=path)
        st = load(path)
    done = []
    for c in claudes:
        n = c.get('pr')
        if n not in ready:
            continue
        head = (prs.get(n) or {}).get('head') or ''
        rw = st['rework'].get(str(n))
        keep = rework_open(rw, prs.get(n) or {}, head, n)
        if keep:
            out(f"park: #{n} is in rework and {keep}: it keeps running")
            continue
        from . import parking as parking_rule  # tangentswarm #475: the one park rule of every path
        if table is None:  # read once, only when a Claude may be parked (Codex on PR #481)
            from . import livestate
            table = livestate.procs()
        keep = parking_rule.hold_reason(REPO, n, cwd=c.get('cwd'), table=table, root=c.get('pid'))
        if keep:
            out(f"park: #{n}: {keep}: it keeps running")
            continue
        if not c.get('pane'):
            out(f"park: #{n} Claude pid {c['pid']} is not in the {TMUX_SESSION} tmux session: not parked")
            continue
        col = board.shown(ready[n])
        if ready[n] != board.READY and c.get('status') not in (None, 'idle'):
            continue  # MethBot 4:13 AM ET: past Ready, park only an idle Claude
        if dry:
            out(f"park: would park #{n} (pane {c['pane']}, session {c['session'][:8]}): its PR is in {col}")
            continue
        with update(path) as st:  # record the session first: the revive needs it even if the /exit fails
            st['parked'][str(n)] = dict(session=c['session'], pane=c['pane'], worktree=c['cwd'],
                                        branch=c.get('branch') or '', head=head, parked_at=et_now())
        try:
            why = (park or _park)(c, out)
        except Exception as e:  # the cascade goes on
            why = f"{type(e).__name__}: {e}"
        if why:
            out(f"park: #{n} not parked: {why}")
            if 'process' in why:
                try:
                    relay_leftovers(n, c['cwd'], out=out, path=path)
                except Exception as e:
                    out(f"park: #{n}: leftover relay failed: {type(e).__name__}: {str(e)[:120]}")
            continue
        with update(path) as st:
            st['parked'].setdefault(str(n), {})['window'] = c.get('window', '')
            st['rework'].pop(str(n), None)
        done.append(n)
        out(f"park: #{n} parked; session {c['session']} kept for swarm-revive {n}")
        _event('park', pr=n, actor=c.get('window'), notes=[f"its PR is in {col}; session {c['session']}"])
    return done


def mark_blocked(prs, out=print, path=None):
    """tangentswarm #707 (#1081 on 2026-12-18: its card went to Blocked and its Claude held a
    rework slot for 37 hours): set the 'blocked' flag of each rework record whose PR card is in
    Blocked, and clear it when the card left Blocked. rework_holders does not count a flagged
    record. prs: the open board PRs of this pass ({n: {col}}); the flags are set under the
    state lock from the record as it is then (AGENTS.md classes 1 and 2). Returns the PR keys
    that changed."""
    changed = []
    with update(path) as st:
        for k, r in st['rework'].items():
            p = prs.get(int(k)) if str(k).isdigit() else None
            if p is None:
                continue  # not on this read: keep the flag as it is
            now_blocked = p.get('col') == board.BLOCKED
            if bool(r.get('blocked')) != now_blocked:
                if now_blocked:
                    r['blocked'] = True
                else:
                    r.pop('blocked', None)
                changed.append(k)
    for k in changed:
        flag = (st['rework'].get(k) or {}).get('blocked')
        out(f"park: #{k} is {'in Blocked: its rework Claude no longer holds a rework slot' if flag else 'out of Blocked: its rework Claude holds a rework slot again'}")
    return changed


def resolve(sp, host, n, wt=None, path=None):
    """(window, worktree, branch, registry entry or None) of platform PR n.

    1. swarm_parking.resolve: the parking registry, then the worktree on the PR's head branch
       (its branch read from GitHub through REST, resume_resolve.pr_branch).
    2. tangentswarm #453 (platform #789): when that fails (no registry row, no worktree on the
       head branch, or GitHub could not be read), the worktree is found without it:
       a. the slots.json parked record of n with a Claude session (agent_report.close keeps
          it there, not in the registry), when its worktree is still there;
       b. wt, the worktree the caller already knows (the needs_input tool gives its own;
          the report check then matches it to the PR's board card);
       c. tangentswarm #168: the folder ~/ver/platform.<slug of the PR branch> (a worker on a
          speculative copy <branch>-v38 is not "on" the PR branch). The branch is read again
          through REST here.
       The window is the live window of that worktree's repo (resume_resolve.same_repo_panes:
       methodology #789 is not platform #789), else its canonical name. Nothing is
       written to the registry: it lists parked workers, and the close (parking) records
       the worker there when it parks it.
    When all fail, the refusal names each lookup that was tried and why it failed. A first
    error that was not a refusal (a rate limit) is raised as it is, so a relay stays queued."""
    from . import resume_resolve
    try:
        return sp.resolve(host, str(n))
    except Exception as e:
        first = e
    tried = [f"registry and PR branch: {str(first)[:300]}"]
    for how, find in (('parked record', lambda: _parked_worktree(n, path)),
                      ('worktree of the report', lambda: _hint_worktree(wt)),
                      ('folder of the PR branch', lambda: _folder_worktree(host, n))):
        try:
            got = find()
        except Exception as e:
            tried.append(f"{how}: {type(e).__name__}: {str(e)[:160]}")
            continue
        if isinstance(got, str):
            tried.append(f"{how}: {got}")
            continue
        found, branch = got
        try:  # Codex on #458: only this repo's panes (a bare PR number is not unique across repos)
            panes = resume_resolve.same_repo_panes(host.panes(), found, WORKTREE_PARENT)
            live = sp.pick_live_window(panes, pr=str(n), branch=branch, wt=found)
        except Exception:
            live = None
        window = live['window'] if live else sp.canonical_window_name(found, branch, str(n), host)
        return window, str(found), branch, None
    if not isinstance(first, sp.Refused):
        raise first
    raise sp.Refused('; '.join(tried))


def _is_worker_tree(p):
    return bool(p) and is_platform_worktree(p) and Path(p).is_dir()


def _parked_worktree(n, path=None):
    """(worktree, branch) of PR n's slots.json parked record with a Claude session, or why not."""
    rec = load(path)['parked'].get(str(n)) or {}
    if not rec.get('session'):
        return 'none with a Claude session'
    wt, branch = rec.get('worktree') or '', rec.get('branch') or ''
    if not _is_worker_tree(wt) or not branch:
        return f"its worktree {wt or '-'} is not a platform worker worktree that is still there"
    return wt, branch


def _hint_worktree(wt):
    """(worktree, branch) of the worktree the caller gave, or why not."""
    if not wt:
        return 'none given'
    if not _is_worker_tree(wt):
        return f"{wt} is not a platform worker worktree that is still there"
    branch = _branch_of(wt)
    return (wt, branch) if branch else f"{wt} has no branch checked out"


def _folder_worktree(host, n):
    """(worktree, PR branch) of the folder ~/ver/platform.<slug of PR n's branch>, or why not."""
    from .stophook import branch_slug
    branch = host.pr_branch(str(n))
    if not branch:
        return 'GitHub has no PR'
    wt = WORKTREE_PARENT / (localcfg.MAIN_TREE_PREFIX + branch_slug(branch))
    return (str(wt), branch) if wt.is_dir() else f"no folder {wt}"


def tell_worker(n, text, sp=None, host=None, out=print, wake=None):
    """Send one line to PR n's running Claude (not a revive: no rework slot). Returns True
    when it was sent. A PR with a Cursor cloud worker gets a follow-up (tangentswarm #188).
    A parked Claude in the PR's window is resumed first (tangentswarm #219)."""
    from . import cursor_workers
    if cursor_workers.record(n):
        ok, note = cursor_workers.tell(n, one_line(text))
        out(note)
        return ok
    sp = sp or parking()
    host = host or make_host(sp)
    window, wt, branch, entry = resolve(sp, host, n)
    existing = sp.live_pane(host, window)
    from . import parking as parked
    with parked.hold((existing or {}).get('pane')) as got:  # a park of this pane ends first
        if not got:
            out(f"#{n}: a park or a wake held pane {existing['pane']}: not told")
            return False
        existing = sp.live_pane(host, window) if existing else existing
        if existing and not existing.get('agent') and parked.find(pane=existing['pane']):
            ok, note = (wake or parked.wake)(existing['pane'])  # tangentswarm #219: resume first
            out(note)
            existing = sp.live_pane(host, window) if ok else existing
        if not (existing and existing.get('agent') == 'claude'):
            out(f"#{n}: no running Claude in {window}: not told")
            return False
        pane = existing['pane']  # tangentswarm #168: a non-empty input is cleared once, then stuck
        why = clear_and_retry(n, pane, window, tell_attempt(host.tell, pane, one_line(text)),
                              lambda: clear_claude_input(host, pane), out)
        if why:
            out(f"#{n}: not told: {why}")
            return False
    _event('tell', pr=n, actor=window, notes=[one_line(text)[:600]])
    return True


# -- tangentswarm #168: a relay refused because the input box is not empty ----------------------
# An unsent line (for example `claude --resume ...` left in the shell after /exit) made every
# relay to platform #643 fail with "the input buffer is not empty", pass after pass. Now the
# input is cleared once and the relay tried again; refused again, the worker is marked stuck
# (it stops counting as a live worker of its PR: running() flags it, kinds() gives it no
# new-work slot, p6_worker skips it) and swarmbot gets one report. A later relay does not
# clear a stuck pane again; it only checks it, and a pane that is empty again is unstuck.

NOT_EMPTY = ('input buffer', 'empty prompt', 'prompt is not empty')


def input_not_empty(why):
    """True when a refusal means only that the pane's input is not empty."""
    return any(w in str(why or '') for w in NOT_EMPTY)


def clear_input(host, pane):
    """Clear the typed text of pane's input line once: Ctrl-E (end of line), then Ctrl-U
    (delete to the line start), in bash readline and in Claude Code's input box."""
    host.run('tmux', 'send-keys', '-t', pane, 'C-e', 'C-u', check=False)


def clear_claude_input(host, pane):
    """tangentswarm #828: clear the input box of pane's Claude once, before a relay is sent
    again. The host's TUI clear (Host.clear_agent_input: Ctrl-E Ctrl-U, then one Ctrl-C when
    the box still holds text and only the footer sits below it) also clears a long one-line
    relay whose box top is above the screen, which Ctrl-U alone left in the box. Without
    that method, or when it fails, the keys of clear_input."""
    clear = getattr(host, 'clear_agent_input', None)
    if clear is not None:
        try:
            if clear(pane):
                return
        except Exception:
            pass
    clear_input(host, pane)


def tell_attempt(send, pane, text):
    """An attempt for clear_and_retry: send(pane, text) (a Host.tell), None when sent; the refusal text when the
    prompt is not empty; any other error is raised as before."""
    def attempt():
        try:
            send(pane, text)
        except Exception as e:
            if input_not_empty(str(e)):
                return f"{type(e).__name__}: {str(e)[:200]}"
            raise
        return None
    return attempt


def stuck_panes(path=None):
    return {r.get('pane') for r in load(path)['stuck'].values() if r.get('pane')}


def clear_and_retry(n, pane, window, attempt, clear, out=print, path=None, owner=None):
    """Run attempt() (None when it went through, else why not). A refusal for a non-empty
    input: clear the input once and try again; refused again: mark PR n's worker stuck and
    report it once to swarmbot. clear(): clears the pane's input (clear_input). Returns None
    when it went through, else why not."""
    why = attempt()
    if not why:
        unstick(n, path)
        return None
    if not input_not_empty(why):
        return why
    rec = load(path)['stuck'].get(str(n)) or {}
    if rec.get('pane') == pane:
        return f"the worker of #{n} in {pane} is stuck: its input is not empty ({why}); swarmbot was told"
    clear()
    out(f"#{n}: the input of {pane} was not empty ({why[:160]}): cleared it once; trying again")
    why = attempt()
    if not why:
        unstick(n, path)
        return None
    if not input_not_empty(why):
        return why
    t = time.time()
    with update(path) as st:
        st['stuck'][str(n)] = dict(pane=pane, window=window, why=str(why)[:300], at=et_now(), since=t)
    text = (f"#{n}: the worker in {window} ({pane}) is stuck: its input is still not empty after one clear "
            f"({why}). Relays to it fail; it no longer counts as a live worker of #{n}, and it holds no "
            f"rework slot. Please look at the pane.")
    repo, num = stuck_key(n)  # Codex on PR #715: a Project 6 worker's key is "owner/repo#n"
    try:
        if owner is not None:
            sent = owner(text, f"stuck:{n}:{pane}", pr=num)
        else:
            sent = stuck_alert(text, f"stuck:{n}:{pane}", pr=num, repo=repo)
    except Exception as e:
        sent = f"not reported: {type(e).__name__}: {str(e)[:120]}"
    if sent is True:  # AGENTS.md class 3: the time of a delivered alert only (stuck_followup)
        with update(path) as st:
            r = st['stuck'].get(str(n))
            if r and r.get('pane') == pane:
                r['told_at'] = t
    _event('stuck', pr=num, repo=repo, actor=window, notes=[text[:600]])
    out(text + (' Reported to the board bot (alerts.stall_bot, else swarmbot).' if sent is True else f' ({sent})' if isinstance(sent, str) else ''))
    return f"the worker of #{n} in {pane} is stuck: its input is not empty after one clear ({why})"


def stuck_key(n):
    """(repo, PR number or None) of a stuck record key: a bare number is a platform PR
    (REPO); "owner/repo#n" (_tell_p6) is a PR of that repo."""
    k = str(n).strip().lstrip('#')
    if k.isdigit():
        return REPO, int(k)
    repo, sep, num = k.rpartition('#')
    if sep and '/' in repo and num.isdigit():
        return repo, int(num)
    return REPO, None


def stuck_alert(text, key, pr=None, repo=REPO):
    """tangentswarm #707: tell the stall bot of repo's board (alerts.stall_bot) that a worker is
    stuck; with none (the platform board by default), wake SwarmBot (alerts.alert, once per
    key). True when delivered (or queued for swarmbot), else why not (a str) or False (the key
    was sent before)."""
    from . import alerts, stall
    if alerts.stall_bot(repo) is None:
        return alerts.alert(text, key, pr=pr)
    ok, note = stall.send(text, key, pr=pr, kind='stuck', repo=repo)
    return True if ok else note


STUCK_REALERT = int(os.environ.get('SWARM_STUCK_REALERT', '14400'))  # s: a stuck worker is told again


def _et_epoch(at):
    """The epoch time of an et_now() stamp ('2026-12-18 01:26 ET'), or None."""
    from datetime import datetime
    try:
        d = datetime.strptime(str(at or '')[:16], '%Y-%m-%d %H:%M')
        from zoneinfo import ZoneInfo
        return d.replace(tzinfo=ZoneInfo('America/New_York')).timestamp()
    except Exception:
        return None


def stuck_followup(out=print, path=None, now=None, claudes=None, prs=None, send=None, dry=False):
    """tangentswarm #707 (Michal 2026-12-19: a worker stuck for 19 to 37 hours was told once):
    each worker in st['stuck'] whose Claude still runs in its pane and that was last told
    STUCK_REALERT s ago or more is reported again to its board's bot (stuck_alert). It already
    holds no rework slot (rework_holders). The time is claimed under the state lock before the
    send and given back when the send fails (AGENTS.md classes 2, 3 and 6), so two passes do
    not both send it and a failed send is tried on the next pass. A record of an older version
    has no since: its 'at' stamp is used. prs: the open board PRs; a PR not open is skipped.
    Returns the PR keys that were told again."""
    t = time.time() if now is None else now
    st = load(path)
    if not st['stuck']:
        return []
    claudes = running() if claudes is None else claudes
    live = {c.get('pane') for c in claudes if c.get('pane')}
    done = []
    for k, rec in sorted(st['stuck'].items()):
        pane = rec.get('pane')
        since = rec.get('since') or _et_epoch(rec.get('at')) or t
        told = float(rec.get('told_at') or since)
        if t - told < STUCK_REALERT or pane not in live:
            continue
        repo, num = stuck_key(k)
        # prs: the platform board's open PRs; a Project 6 key is not on that read
        if prs is not None and repo == REPO and num is not None \
                and (prs.get(num) or {}).get('state', 'GONE') != 'OPEN':
            continue
        hours = int(t - float(since)) // 3600
        text = (f"#{k}: the worker in {rec.get('window') or '?'} ({pane}) is still stuck after {hours} h: its "
                f"input is not empty ({str(rec.get('why') or '')[:200]}). It holds no rework slot, and relays to "
                f"it fail. Please look at the pane, then answer or close that Claude.")
        if dry:
            out(f"stuck: would tell again: {text}")
            continue
        with update(path) as d:  # claim: the record as it is now, the same pane, still due
            r = d['stuck'].get(k)
            if not r or r.get('pane') != pane or t - float(r.get('told_at') or since) < STUCK_REALERT:
                continue
            old = r.get('told_at')
            r['told_at'] = t
            r.setdefault('since', since)
        try:
            if send is not None:
                sent = send(text, f"stuck:{k}:{pane}:again@{int(t)}", pr=num)
            else:
                sent = stuck_alert(text, f"stuck:{k}:{pane}:again@{int(t)}", pr=num, repo=repo)
        except Exception as e:
            sent = f"{type(e).__name__}: {str(e)[:120]}"
        if sent is not True:
            with update(path) as d:  # give the claim back: the next pass tries again
                r = d['stuck'].get(k)
                if r and r.get('pane') == pane and r.get('told_at') == t:
                    if old is None:
                        r.pop('told_at', None)
                    else:
                        r['told_at'] = old
            out(f"stuck: #{k} still stuck after {hours} h; not told again ({sent}); the next pass tries again")
            continue
        _event('stuck', pr=num, repo=repo, actor=rec.get('window'), notes=[text[:600]])
        out(f"stuck: {text} Reported again.")
        done.append(k)
    return done


def unstick(n, path=None):
    if str(n) in load(path)['stuck']:
        with update(path) as st:
            st['stuck'].pop(str(n), None)


def p6_worker(repo, branch, claudes=None, sessions=None, alive=None, branch_of=None, recover=False):
    """The live Claude of a Project 6 PR (tangentswarm #99): the one in a worktree of repo
    whose branch is the PR's head branch and that runs in a pane of the agents session.
    (claude, None), or (None, why not). A stuck Claude is not live. recover=True (a relay,
    tell_p6): with no other Claude, the stuck one is returned, so that clear_and_retry checks
    its pane once and unsticks it when its input is empty again (Codex on #171)."""
    if not branch:
        return None, 'the PR head branch is unknown'
    if claudes is None:
        claudes = running(sessions, alive, branch_of, where=lambda cwd: project6_repo(cwd) == repo)
    from .stophook import branch_slug, folder_slug

    def of_pr(c):  # tangentswarm #168: on the PR branch, or in the worktree named after it (a -vN copy)
        return c.get('branch') == branch or folder_slug(c.get('cwd')) == branch_slug(branch)
    stuck = [c for c in claudes if of_pr(c) and c.get('stuck')]
    mine = [c for c in claudes if of_pr(c) and not c.get('stuck')]
    if not mine and recover:
        mine = stuck
    if not mine:
        if stuck:  # tangentswarm #168: its input box would not clear; swarmbot has it
            return None, f"the Claude of branch {branch} in {stuck[0].get('pane')} is stuck (its input is not empty)"
        return None, f"no live Claude in a {repo} worktree on branch {branch}"
    with_pane = [c for c in mine if c.get('pane')]
    if not with_pane:
        return None, f"the Claude of branch {branch} ({mine[0]['cwd']}) has no {TMUX_SESSION} pane"
    if len(with_pane) > 1:
        return None, f"{len(with_pane)} live Claudes on branch {branch}: " + ', '.join(c['cwd'] for c in with_pane)
    return with_pane[0], None


def tell_p6(repo, n, branch, text, claudes=None, tell=None, wake=None, find_parked=None, clear=None, keep=False,
            keep_resumed=False, pane_claude=None):
    """(ok, note): send one line to the live Claude of Project 6 PR repo#n (tangentswarm #99).
    No rework slot. tangentswarm #219: a parked worker session on the PR's branch (parking) is
    resumed first, and waits for its empty prompt; a worker with no session is not started.
    tell(pane, text): the send (tests); else swarm_parking's Host.tell (an empty prompt first).
    keep (the Codex relay, tangentswarm #335): a send that fails because the worker's prompt is
    not empty is kept as a held wake (parking.hold_wake) and sent by parking.retry_held, and a
    relay that is kept already is not sent or kept again (a duplicate Codex event).
    keep_resumed (revive_p6, the idle sweep: tangentswarm #710): a line that is not sent after
    this call resumed the parked session is kept as a held wake with the reason, so the resumed
    worker is not parked again with no record, and parking.retry_held sends it (it resumes the
    session again when the fast pass parked it). pane_claude(pane): the cwd of the Claude that
    runs in pane, or None (tests; default _pane_claude)."""
    from . import parking as parked
    try:
        text = one_line(text)
    except ValueError as e:
        return False, f"refused: {e}"
    from . import cloudworkers  # tangentswarm #1030: a cloud worker is resumed by its thread, not by a pane
    cloud = cloudworkers.find(repo, n) if tell is None else None  # #1054: also one that a person started
    if cloud:
        return cloudworkers.send(cloud, text)
    if keep and branch and parked.is_kept(repo, n, text):
        return True, f"{repo}#{n}: the same relay is kept already; it is sent when the worker's prompt is empty"
    done = {}
    ok, note = _tell_p6(parked, repo, n, branch, text, claudes, tell, wake, find_parked, clear, pane_claude, done)
    if not ok and keep_resumed and branch and done.get('resumed'):
        parked.hold_wake(repo, n, branch, text=text, why=f"resumed, the line was not sent: {note}",
                         not_ready=parked.not_ready(note))
        _event('resumed-unsent', pr=int(n), actor=f"{repo} {done['resumed']}", notes=[f"{note}"[:600]])
        return True, (f"{note}; the parked session was resumed but the line was not sent: it is kept "
                      "and sent by parking.retry_held")
    if not ok and keep and branch and parked.not_ready(note):
        parked.hold_wake(repo, n, branch, text=text, why=note, not_ready=True)
        return True, f"{note}; the relay is kept and sent when its prompt is empty (parking.retry_held)"
    return ok, note


WAKE_NEW_PANE = re.compile(r'\(new pane (%\d+)\)')  # parking.wake's note for a resume in a fresh window


def _pane_claude(pane):
    """The cwd of the Claude that runs in tmux pane, or None (no Claude, or unreadable)."""
    from . import parking as parked
    ops = parked.Ops()
    agent, pid = ops.agent(pane)
    if agent != 'claude' or not pid:
        return None
    return ops.cwd_of(int(pid)) or None


def _unseen(why):
    """True when p6_worker found no Claude it can use from the session files alone: none on the
    branch, or one whose session file names no agents pane. Never for a stuck Claude or two."""
    return str(why or '').startswith('no live Claude') or f"has no {TMUX_SESSION} pane" in str(why or '')


def woken_claude(rec, note, pane_claude=None):
    """tangentswarm #710: the Claude that parking.wake just resumed for park record rec, found by
    its pane: dict(pane, cwd), or None. p6_worker reads Claude's session files, and right after a
    resume they need not name the new Claude yet, while the wake already saw it at an empty
    prompt in the pane (tangentswarm#619, bex#43, bex#44: resumed, then 'no live Claude', and the
    line never went in). The pane is the new one of the wake note, else the parked one; its
    Claude must run in the parked worktree."""
    m = WAKE_NEW_PANE.search(str(note or ''))
    pane = m.group(1) if m else (rec or {}).get('pane')
    wt = (rec or {}).get('cwd')
    if not pane or not wt:
        return None
    try:
        cwd = (pane_claude or _pane_claude)(pane)
    except Exception:
        return None
    if not cwd:
        return None
    try:
        inside = Path(cwd).resolve().is_relative_to(Path(wt).resolve())
    except (OSError, ValueError):
        return None
    return dict(pane=pane, cwd=wt) if inside else None


def _tell_p6(parked, repo, n, branch, text, claudes, tell, wake, find_parked, clear, pane_claude=None, done=None):
    done = {} if done is None else done
    if branch:
        parked.intend(repo, n, 'wake')  # a park that waits for idle stops: work came back
    c, why = p6_worker(repo, branch, claudes, recover=True)
    rec = (find_parked or parked.find_of_pr)(repo=repo, branch=branch) if c is None and branch else None
    if c is None and branch and not rec:
        # tangentswarm #592: no park row. The newest transcript of its worktree gives the session
        # (never when slots.json has a parked record of the worktree: that record comes first).
        # The park row is written now, and the wake below reads it.
        rec = parked.adopt_safe(repo, branch)
    pane = c['pane'] if c else (rec or {}).get('pane')
    if not pane:
        return False, why
    # Codex on PR #262: under the pane lock, so a park that is closing this Claude ends first
    # and a park never closes it while the line goes in
    with parked.hold(pane) as got:
        if not got:
            return False, f"{pane}: a park or a wake held the pane: not sent"
        c, why = p6_worker(repo, branch, claudes, recover=True)
        if c is None and branch:
            rec = (find_parked or parked.find_of_pr)(repo=repo, branch=branch)
            if rec:
                ok, note = (wake or parked.wake)(rec['pane'])
                from . import cloudworkers
                if not ok and (parked.is_held(note) or cloudworkers.UNREAD in note):
                    # Codex on PR #262: kept, sent on resume (#1062: also when the labels were not read)
                    parked.hold_wake(repo, n, branch, text=text, why=note)
                    return True, (f"{note}; the relay is kept and sent when the session resumes "
                                  "(parking.retry_held)")
                if not ok:
                    return False, f"{why}; the parked session was not resumed: {note}"
                done['resumed'] = rec['pane']
                c, why = p6_worker(repo, branch, claudes, recover=True)
                if c is None and _unseen(why):  # tangentswarm #710: its session file may come later
                    c = woken_claude(rec, note, pane_claude)
                    if c is None:
                        why = f"{why}; the session was resumed ({note}), but its pane runs no Claude in {rec.get('cwd')}"
        if c is None:
            return False, why
        try:
            if tell:
                send, clear = tell, (clear or (lambda: None))
            else:
                host = make_host(parking())
                send, clear = host.tell, (clear or (lambda: clear_claude_input(host, c['pane'])))
            # tangentswarm #168: a non-empty input is cleared once; refused again: stuck, swarmbot told.
            # A stuck Claude (recover=True) gets one check with no clear, and is unstuck when it takes it.
            why = clear_and_retry(f"{repo}#{n}", c['pane'], c['pane'], tell_attempt(send, c['pane'], text), clear,
                                  out=lambda s: None)
        except Exception as e:
            return False, f"{c['pane']}: not sent: {type(e).__name__}: {str(e)[:160]}"
        if why:
            return False, f"{c['pane']}: not sent: {why}"
    _event('tell', pr=int(n), actor=f"{repo} {c['pane']}", notes=[text[:600]])
    return True, f"sent to the live Claude of {repo}#{n} in {c['pane']} ({c['cwd']})"


def relay_leftovers(n, cwd, out=print, path=None, find=None, tell=None):
    """Park was refused because a process of the worker still runs: name the leftovers to
    the worker once per set of pids (MethBot 2026-11-15 4:31 AM ET: no human kill)."""
    from . import workerprocs
    left = (find or workerprocs.leftovers)(cwd)
    if not left:
        return None
    key = ','.join(str(p) for p, _ in left)
    if load(path)['told'].get(str(n)) == key:
        return None
    (tell or tell_worker)(n, workerprocs.stop_text(n, left))
    with update(path) as st:
        st['told'][str(n)] = key
    out(f"park: #{n}: asked its worker to stop {len(left)} leftover process(es): {key}")
    return key


# -- (b) revive a parked Claude with feedback -------------------------------------------------

def one_line(text):
    """The feedback as one line: each newline would submit a separate prompt."""
    t = ' '.join((text or '').split())
    if not t:
        raise ValueError('the feedback is empty')
    if len(t) > FEEDBACK_MAX:
        raise ValueError(f'the feedback is {len(t)} chars; max {FEEDBACK_MAX}')
    return t


def _event(event, **kw):
    from . import eventdb
    eventdb.log_event(event, source='slots', **kw)


def revive(n, text, dry=False, out=print, sp=None, host=None, claudes=None, path=None, refuse=None,
           priority=False, capacity=None, queue=False):
    """(b) Resume PR n's Claude (claude --resume SESSION) in its window, in a rework slot,
    and send the feedback. 0 done, 1 refused or failed, 3 held (no rework slot or memory).
    queue (tangentswarm #102): a held revive is kept in the queue, and the cascade runs it
    when a rework slot frees (run_queued). A held swarm-revive ran nowhere before.
    Every non-dry call is one events DB row: 'resume' (a new Claude), 'feedback' (to a
    running one), or the hold or refusal (tangentswarm #32). priority (a conflict fix for fill,
    tangentswarm #65): no rework-slot wait; a new Claude starts only within conflict_capacity
    (capacity: its stand-in for tests)."""
    lines = []

    def said(line):
        lines.append(line)
        out(line)
    rc, error = None, None
    try:
        rc = _revive(n, text, dry, said, sp, host, claudes, path, refuse, priority, capacity)
        if rc == 3 and queue and not dry:
            queue_revive(n, text, lines[-1] if lines else 'held', path=path)
            said(f"queued: #{n} is revived when a rework slot frees (the cascade runs the queue)")
        elif rc == 0 and not dry and str(n).lstrip('#').isdigit():
            unqueue(int(str(n).lstrip('#')), path=path)  # its Claude has feedback now: no stale retry
        return rc
    except Exception as e:
        error = f'{type(e).__name__}: {str(e)[:300]}'
        raise
    finally:
        if not dry:
            ev = 'feedback' if any('already runs' in l for l in lines) else 'resume'
            _event(ev, action={0: 'done', 1: 'refused', 3: 'held'}.get(rc, 'failed'),
                   pr=int(str(n).lstrip('#')) if str(n).lstrip('#').isdigit() else None,
                   notes=lines[-3:] + [one_line_safe(text)[:600]], error=error)


def queue_revive(n, text, why='', path=None, now=None, branch=None, relay=None, keep=False):
    """Keep a held revive of PR n (tangentswarm #102). One entry per PR: a newer feedback
    replaces the older one, and the entry keeps its place in the queue. branch and relay
    (the relay file; tangentswarm #101) let run_queued turn it into a worker start when the
    worktree is gone; an earlier value is kept when none is given. keep (tangentswarm #1013): an
    entry that waits already is not changed, read under the same lock. Returns True when text
    was queued."""
    n = int(str(n).lstrip('#'))
    with update(path) as st:
        old = st['queued'].get(str(n)) or {}
        if keep and old:
            return False
        rec = dict(text=text, why=str(why)[:200], at=old.get('at') or (time.time() if now is None else now))
        for k, v in (('branch', branch), ('relay', relay)):
            if v or old.get(k):
                rec[k] = v or old[k]
        st['queued'][str(n)] = rec
    return True


CONFLICT_RELAY = re.compile(r'relay-\d+-(premerge|merge-main|mergemain|conflict)(-\d+)?\.md$')


def conflict_relay(relay):
    """'premerge' (resolve on the <branch>-premerge preview branch only), 'main' (merge main into the PR branch), or
    None: the kind of a conflict relay file (flow.vn_worker, Flow.fail, mainmerge, the Auto
    Review rework)."""
    m = CONFLICT_RELAY.search(Path(str(relay or '')).name)
    return None if not m else 'premerge' if m.group(1) == 'premerge' else 'main'


def start_in_flight(n, in_flight=None):
    """True when a spool start of PR n waits or runs now: it may have read its unstarted
    record (and its brief) already, and it drops that record when it ends (Codex on PR #415)."""
    if in_flight is None:
        from . import spool
        in_flight = lambda: spool.in_flight(('start',))  # noqa: E731
    return any(str(r.get('pr') or '') == str(int(str(n).lstrip('#'))) for r in in_flight())


def one_conflict_relay(n, relay, path=None, in_flight=None):
    """tangentswarm #151 item 3 (platform #567): one relay per conflict. A PR's worker resolves
    a conflict either on its preview branch (premerge, a Ready PR) or by merging main into its branch (an In
    Progress PR), never both. When relay (the one being sent) is a conflict relay, a waiting
    relay of the other kind (an unstarted record's brief, a queued revive's relay) is dropped.
    Codex on PR #415: an unstarted record whose spool start is in flight (in_flight, read
    under the lock) is kept: that start has its brief, and a record put in its place would be
    dropped when it ends, with the new relay unsent. Returns the dropped relay paths."""
    kind = conflict_relay(relay)
    if kind is None:
        return []
    n, dropped = int(str(n).lstrip('#')), []
    with update(path) as st:  # saved only when a record went
        for table, k in (('unstarted', 'brief'), ('queued', 'relay')):
            rec = st[table].get(str(n))
            if table == 'unstarted' and rec and start_in_flight(n, in_flight):
                continue
            if rec and conflict_relay(rec.get(k)) not in (None, kind):
                st[table].pop(str(n))
                dropped.append(str(rec[k]))
    return dropped


def start_later(n, branch, brief, path=None):
    """Record a worker start for PR n with brief (a relay file) as its brief: the cascade's
    start retry starts it when capacity frees (tangentswarm #101). The relay goes with the
    start, so a queued revive of n is dropped. False, and nothing recorded, with no branch
    (Codex on PR #109: the launcher cannot start a worker on an empty branch).
    Codex on PR #415: a start of n queued already counts only when it carries brief
    (start_carries; a pre-merge brief is replaced while no spool start of n is in flight).
    Else False, and the queued revive with its relay is kept, so the relay is not lost."""
    if not branch:
        return False
    n = int(str(n).lstrip('#'))
    with update(path) as d:
        added = str(n) not in d['unstarted']
        if added:
            d['unstarted'][str(n)] = dict(branch=branch, brief=str(brief), setup='done', issue=None,
                                          at=time.time(), queued=0)
    if not added and not start_carries(n, brief, path):
        return False
    unqueue(n, path)
    return True


def start_carries(n, brief, path=None, in_flight=None):
    """tangentswarm #153 (platform #567): True when the queued worker start of PR n has brief (a
    relay file) as its brief, so the new Claude gets that text. A start queued with another
    brief ("its worker start is already queued") does not carry it. A pre-merge relay brief
    (conflict_relay 'premerge') is replaced by brief, but only while no spool start of n is in
    flight (in_flight: the spool's start requests, read under the lock): a running start has read
    its record already. Any other brief (a launcher brief, another relay) is kept."""
    n, brief = int(str(n).lstrip('#')), str(brief)
    with update(path) as st:
        rec = st['unstarted'].get(str(n))
        if not rec:
            return False
        if str(rec.get('brief') or '') == brief:
            return True
        if conflict_relay(rec.get('brief')) != 'premerge':
            return False
        if in_flight is None:
            from . import spool
            in_flight = lambda: spool.in_flight(('start',))  # noqa: E731
        if any(int(r.get('pr') or 0) == n for r in in_flight()):
            return False
        rec['brief'] = brief
        return True


def waiting(path=None, st=None):
    """{PR number} of the PRs that wait for a Claude: a queued revive or an unstarted worker
    (tangentswarm #101), or a PR whose worker is a Cursor cloud agent that has not ended
    (tangentswarm #188). An In Progress card of such a PR is valid with no live Claude. A
    queued revive refused QUEUE_REFUSALS times in a row does not count: it is still retried
    (every QUEUE_RETRY seconds, tangentswarm #498), but swarm-tick and the sanity check flag it, so a person looks at it.
    st: the slots state when the caller has it."""
    st = load(path) if st is None else st
    queued = [k for k, r in (st.get('queued') or {}).items() if int(r.get('refused') or 0) < QUEUE_REFUSALS]
    from . import cursor_workers  # tangentswarm #188: a cloud worker has no Claude on tcode
    return {int(k) for k in queued + list(st.get('unstarted') or {}) if str(k).isdigit()} | \
        cursor_workers.has_worker(st)


def unqueue(n, path=None):
    if str(n) not in load(path)['queued']:
        return
    with update(path) as st:
        st['queued'].pop(str(n), None)


def wait_order(recs, prs=None):
    """[(PR text, record)] of {PR: record} in the shared pick order (board.pick_key; tangentswarm
    #101: Claudes start for waiting In Progress PRs in pick order). A PR that is not in prs
    (the open board PRs, or None) goes after them, oldest record first."""
    prs, ft = prs or {}, board.active_fast_track()

    def key(kv):
        p = prs.get(int(kv[0])) if str(kv[0]).isdigit() else None
        if p is not None and 'number' in p:
            return (0, board.pick_key(p, ft), 0.0)
        return (1, (), float(kv[1].get('at') or 0))
    return sorted(recs.items(), key=key)


def backing_off(rec, now=None):
    """Seconds until a queued revive may be tried again, or 0 (tangentswarm #498). A revive
    refused QUEUE_REFUSALS times in a row waits QUEUE_RETRY seconds after its last refusal. A
    new feedback for the PR (queue_revive) makes a new record, so it is tried on the next pass."""
    if int(rec.get('refused') or 0) < QUEUE_REFUSALS:
        return 0
    now = time.time() if now is None else now
    try:
        since = now - float(rec.get('refused_at') or 0)
    except (TypeError, ValueError):
        return 0
    return 0 if since < 0 else max(0, int(QUEUE_RETRY - since))


def run_queued(out=print, prs=None, dry=False, path=None, revive_fn=None, now=None):
    """Run the held revives in pick order (wait_order; tangentswarm #102: #539 stayed held
    after swarm-revive exited 3, and nothing retried it; tangentswarm #101: a conflicting PR
    waits for its Claude here in In Progress). The cascade calls this after its park step, so
    a slot that a park freed is used in the same pass. prs: the open board PRs; a queued PR
    that is not open any more is dropped. The first revive that is still held ends the run:
    the slots are full. Returns the PR numbers that were revived.
    tangentswarm #498: a revive refused QUEUE_REFUSALS times in a row is not tried on every
    pass: it waits QUEUE_RETRY seconds between tries (backing_off), with no line per pass."""
    q = load(path)['queued']
    done = []
    for k, rec in wait_order(q, prs):
        n = int(k)
        wait = backing_off(rec, now)
        if wait and (prs is None or (prs.get(n) or {}).get('state', 'GONE') == 'OPEN'):
            if dry:
                out(f"revive queue: #{n} was refused {rec.get('refused')} times; the next try is in {wait}s")
            continue
        if prs is not None and (prs.get(n) or {}).get('state', 'GONE') != 'OPEN':
            out(f"revive queue: #{n} is not an open board PR: dropped")
            if not dry:
                unqueue(n, path)
            continue
        if dry:
            out(f"revive queue: would revive #{n} ({(rec.get('why') or '')[:80]})")
            continue
        # tangentswarm #826 (class 1; Codex on PR #827): the entry is read again, revived and
        # dropped under its delivery claim. The pane watcher may have delivered it since the
        # queue was read, or may deliver it now: then it is skipped
        lines = []
        rc = deliver_queued(n, lambda cur: cur.get('text') == rec.get('text'),
                            lambda cur: (revive_fn or revive)(n, cur.get('text') or '', out=lines.append, path=path),
                            path=path)
        if rc is None:
            continue
        last = lines[-1] if lines else f'rc={rc}'
        from . import stuck  # tangentswarm #207: not ready for 10 min, or the /exit menu
        why = stuck.check(n, '' if rc == 0 else last)
        if rc == 3:
            out(f"revive queue: #{n} still held ({last}); {len(q) - len(done)} wait")
            break
        if rc == 0:
            unqueue(n, path)
            done.append(n)
            out(f"revive queue: #{n} revived ({last})")
            continue
        # Codex on PR #109: a refusal never drops the saved feedback. No worktree: a worker
        # start with the relay. Else it stays queued, and the next pass tries again.
        from .flow import head_branch, no_worker
        if no_worker(last) and rec.get('relay') and start_later(n, rec.get('branch') or head_branch(n),
                                                                  rec['relay'], path=path):
            out(f"revive queue: #{n} has no worktree ({last}); a worker start with its relay is queued")
            continue
        with update(path) as st:
            # the record that was tried (same text): a newer feedback starts its own count
            if str(n) in st['queued'] and st['queued'][str(n)].get('text') == rec.get('text'):
                st['queued'][str(n)]['refused'] = int(st['queued'][str(n)].get('refused') or 0) + 1
                st['queued'][str(n)]['refused_at'] = time.time() if now is None else now
                st['queued'][str(n)]['why'] = str(last)[:200]
        if why:
            out(f"STUCK_WORKER #{n}: {why} ({last}); it stays queued and the queue goes on")
            continue
        out(f"NEEDS_WORKER #{n}: the queued revive was refused ({last}); it stays queued")
    return done


def one_line_safe(text):
    try:
        return one_line(text)
    except ValueError:
        return str(text or '')[:200]


def _revive(n, text, dry=False, out=print, sp=None, host=None, claudes=None, path=None, refuse=None,
            priority=False, capacity=None):
    n = int(str(n).lstrip('#'))
    try:
        text = one_line(text)
    except ValueError as e:
        out(f"refused: {e}")
        return 1
    from . import cursor_workers  # tangentswarm #188: a cloud worker gets a follow-up, no slot
    if cursor_workers.record(n, path):
        ok, note = cursor_workers.tell(n, text, path=path, dry=dry)
        out(note if ok else f"refused: {note}")
        return 0 if ok else 1
    from . import cloudworkers  # tangentswarm #1062: a cloud worker that was adopted gets it on its thread
    if cloudworkers.owns(REPO, n):
        ok, note = (True, f"would send the feedback to the cloud worker of #{n}") if dry else \
            cloudworkers.tell(REPO, n, text)
        out(note if ok else f"refused: {note}")
        return 0 if ok else 1
    sp = sp or parking()
    try:
        host = host or make_host(sp)
        window, wt, branch, entry = resolve(sp, host, n)
        wt = str(wt)

        def cloud():  # tangentswarm #1062: never a local session beside a cloud run
            """None when a local session can be resumed, else the rc: a cloud thread got the text."""
            why = cloudworkers.blocks_wake(REPO, branch, n)
            w = cloudworkers.find(REPO, n) if why else None
            if why and not (w and w['thread']):
                raise sp.Refused(f"{window}: {why}")
            if not w:
                return None
            ok, note = (True, f"would send the feedback to the cloud worker of #{n}") if dry else \
                cloudworkers.send(w, text)
            out(note if ok else f"refused: {note}")
            return 0 if ok else 1
        st = load(path)
        claudes = running() if claudes is None else claudes
        mine = [c for c in claudes if c['cwd'] == wt]
        busy = rework_holders(st, claudes, skip=n)  # tangentswarm #707: not a stuck or Blocked one
        if not mine and not priority and len(busy) >= REWORK_SLOTS:
            out(f"held: the {REWORK_SLOTS} rework slots are in use ("
                + ', '.join(sorted({'#' + k for k, _ in busy}, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0))
                + "); try again when one is parked")
            return 3
        rec = st['parked'].get(str(n)) or {}
        sid = rec.get('session') if rec.get('worktree') in (None, wt) else None
        sid = sid or latest_session(wt)

        def mark(pane):
            if dry:
                return
            head = _git(wt, 'rev-parse', 'HEAD')
            with update(path) as d:
                d['rework'][str(n)] = dict(session=sid or '', window=window, pane=pane, worktree=wt, branch=branch,
                                           head=head, started=et_now(), feedback=text[:200],
                                           reason=revive_reason(text))
                d['parked'].pop(str(n), None)
                claude_runs(d, n, pane)

        with sp.flocked(sp.resume_lock(window), blocking=False) as got:
            if not got:
                raise sp.Refused(f"{window}: another resume of this window is running")
            existing = sp.live_pane(host, window)
            if existing and existing['agent'] == 'claude':  # still running: only send the feedback
                if dry:
                    out(f"would send the feedback to the running Claude of #{n} in {existing['pane']}")
                    return 0
                why = clear_and_retry(n, existing['pane'], window, tell_attempt(host.tell, existing['pane'], text),
                                      lambda: clear_claude_input(host, existing['pane']), out, path)
                if why:
                    raise sp.Refused(f"{window}: {why}")
                mark(existing['pane'])
                out(f"#{n}: Claude already runs in {window} ({existing['pane']}); feedback sent; it holds a rework slot")
                return 0
            if existing and existing['agent']:
                raise sp.Refused(f"{window}: runs {existing['agent']}, not Claude; not launching into it")
            from . import workerprocs  # tangentswarm #40: never a second Claude in one worktree
            second = (refuse or workerprocs.refuse_second_claude)(wt)
            if second:
                raise sp.Refused(f"{window}: {second}")
            if not Path(wt).is_dir():
                raise sp.Refused(f"{window}: worktree {wt} is gone")
            cur = _git(wt, 'symbolic-ref', '--short', '-q', 'HEAD')
            from .stophook import owns_worktree
            if cur != branch and not (cur and owns_worktree(wt, n, branch, slots_path=path)):
                # tangentswarm #168 (Codex on #171): the worktree of PR n (assigned to it, or named
                # after its branch) resumes on a -vN copy too, as resolve() found it. A detached
                # HEAD, or a worktree of another PR, is still refused.
                raise sp.Refused(f"{window}: {wt} is on {cur or 'a detached HEAD'}, expected {branch}")
            if existing:
                from . import parking as parked  # tangentswarm #219: the line typed at the prompt
                if not dry:
                    parked.clear_typed_on(host, existing['pane'])
                # tangentswarm #168: anything else in the input is cleared once, then the worker is stuck
                check = lambda: sp.idle_shell_problem(host, existing, wt)  # noqa: E731
                why = check() if dry else clear_and_retry(n, existing['pane'], window, check,
                                                          lambda: clear_input(host, existing['pane']), out, path)
                if why:
                    raise sp.Refused(f"{window}: window {existing['pane']} is not an idle shell in {wt} ({why})")
            argv, unit = sp.scoped_command(window, resume=False)
            # tangentswarm #498: no saved session for the worktree (none recorded, no transcript
            # under ~/.claude/projects): a fresh Claude. "claude --continue" exits there at once
            # ("No conversation found to continue"), and every pass failed the same way.
            line = sp.launch_line(argv + (['--resume', sid] if sid else []))
            how = f"session {sid}" if sid else "no saved session: a fresh Claude"
            if dry:
                rc = cloud()
                if rc is not None:
                    return rc
                out(f"would resume #{n} in {window} ({how}) in "
                    f"{'its idle shell ' + existing['pane'] if existing else 'a new shell window'}: {line}")
                out(f"would then send: {text[:120]}")
                return 0
            if priority:  # tangentswarm #65: only the live Claudes and MemAvailable hold it
                ok, why = (capacity or conflict_capacity)()
                if not ok:
                    out(f"held: {why}; #{n} resumes on the next pass")
                    return 3
            busy = 0 if priority else claude_load()
            if busy >= MAX_CLAUDES:  # Codex on PR #26: a resume started a Claude over the global cap
                out(f"held: {busy} Claudes run or are reserved (cap {MAX_CLAUDES}); #{n} resumes when one ends")
                return 3
            room = None if priority else sp.headroom(host)
            if room is not None and room < sp.RESUME_PARK_NEED_MB * sp.MB:
                out(f"headroom {room // sp.MB} MB; asking swarm-park for {sp.RESUME_PARK_NEED_MB} MB")
                host.run_park(sp.RESUME_PARK_NEED_MB)
                room = sp.headroom(host)
            if room is not None and room < sp.RESUME_MIN_MB * sp.MB:
                out(f"held: {window} needs {sp.RESUME_MIN_MB} MB under {sp.SLICE} MemoryHigh, have {room // sp.MB} MB")
                return 3
            rc = cloud()  # after the holds: a revive that waits for a slot reads nothing
            if rc is not None:
                return rc
            pane, reused = sp.shell_for(host, window, wt, existing)
            sp.pretrust(wt, log=out)  # tangentswarm #549: before the launch line
            host.type_line(pane, line)
            out(f"#{n}: resuming in {'reused' if reused else 'new'} shell {pane} ({how}) as {unit}")
            ok, why = sp.wait_ready(host, pane, unit)
            # Codex on PR #499: no match on the text of why. A Claude that exits between two
            # polls of wait_ready gives "the launch line never left the shell". The evidence is
            # the screen after this launch line, and a shell that is idle again.
            if not ok and sid and no_conversation(host, pane, unit) \
                    and not sp.idle_shell_problem(host, dict(existing or {}, pane=pane), wt):
                # the recorded session has no transcript any more: the same failure, one fresh start
                out(f"#{n}: session {sid} is not saved ({why}); starting a fresh Claude in {pane}")
                sid = ''
                argv, unit = sp.scoped_command(window, resume=False)  # a new scope unit name
                host.type_line(pane, sp.launch_line(argv))
                ok, why = sp.wait_ready(host, pane, unit)
            if not ok:
                out(f"failed: #{n}: {why}")
                return 1
            mark(pane)
            unstick(n, path)  # a new Claude in the window: the old stuck input is gone
            from . import parking as parked
            parked.mark_live(wt, 'resumed by swarm-revive')
            if entry:
                sp.remove_window(window)
            host.tell(pane, text)
            out(f"#{n}: Claude {'resumed' if sid else 'started fresh'} in {window} ({pane}) in a rework slot; "
                "feedback sent")
            return 0
    except sp.Refused as e:
        out(f"refused: {e}")
        return 1
    except Exception as e:
        if not is_not_ready(e):
            raise
        out(f"not ready: {e}")  # tangentswarm #207: a refusal, so the queue goes on (stuck.check)
        return 1


def no_conversation(host, pane, unit=None):
    """True when the pane shows Claude's "No conversation found" answer: the session that
    --resume named is not saved (tangentswarm #498). False when the screen cannot be read.
    unit: the scope unit of the launch line. Only the text after its last mention counts, so
    the answer to an earlier launch in the same pane is not read as the answer to this one."""
    try:
        text = host.screen(pane)[0] or ''
    except Exception:
        return False
    if unit and unit in text:
        text = text.rsplit(unit, 1)[1]
    return NO_CONVERSATION in text


def is_not_ready(e):
    """True for the AgentNotReady family of agents.py: the Claude runs but its prompt is not
    empty, or it is on a dialog. Host.tell raises it from the deployed tmux modules (another
    package name), so the class is matched by name."""
    return any(c.__name__ == 'AgentNotReady' for c in type(e).__mro__)


# -- CLI ------------------------------------------------------------------------------

def report(out=print, path=None):
    st = load(path)
    claudes = running()
    rw = {r.get('worktree'): k for k, r in st['rework'].items()}
    for c in claudes:
        k = rw.get(c['cwd'])
        out(f"{'rework #' + k if k else 'new work':12} pid {c['pid']} {c['pane'] or '-':6} {c['status']:6} "
            f"{c['branch']} (session {c['session'][:8]})")
    nr = sum(1 for c in claudes if c['cwd'] in rw)
    held = len(rework_holders(st, claudes))  # tangentswarm #707: a stuck or Blocked one holds none
    out(f"running: {len(claudes) - nr} not rework (new work, or done and waiting to be parked; "
        f"keep {NEW_SLOTS} new), {nr} rework, {held}/{REWORK_SLOTS} rework slots held")
    for k, r in sorted(st['parked'].items(), key=lambda kv: (not kv[0].isdigit(), int(kv[0]) if kv[0].isdigit() else kv[0])):
        label = f"#{k}" if k.isdigit() else k
        out(f"parked {label} {r.get('window') or r.get('pane')} session {r.get('session')} since {r.get('parked_at')}")
    for k, r in sorted(st['queued'].items(), key=lambda kv: float(kv[1].get('at') or 0)):
        out(f"queued revive #{k}: {(r.get('why') or 'held')[:100]}")
    if st['cursor']:
        from . import cursor_workers
        cursor_workers.report(out, path)
    return 0


def board_now():
    """(open board PRs {n: pr}, columns) from Project 4, as the cascade reads them."""
    import runpy
    from . import tick
    from .promoted import BIN
    g = runpy.run_path(str(BIN / 'hr-gate'), run_name='swarm_slots')
    prs = tick.board_prs_open({'gql': g['gql']})
    cols = {}
    for p in prs.values():
        cols.setdefault(p['col'], []).append(p)
    return prs, cols


def main(argv=None):
    """swarm-slots: the running Claudes by slot, and the parked sessions."""
    ap = argparse.ArgumentParser(prog='swarm-slots', description=main.__doc__)
    ap.add_argument('--park', action='store_true', help='park the Claude of each PR in Ready (the cascade does this)')
    ap.add_argument('--dry-run', action='store_true', help='with --park: print what it would park')
    a = ap.parse_args(argv)
    if a.park:
        prs, cols = board_now()
        park_ready(prs, cols, dry=a.dry_run)
        run_queued(prs=prs, dry=a.dry_run)  # tangentswarm #102: a park frees a rework slot
    return report()


# -- tangentswarm #364: swarm-revive for every board repo ------------------------------------

def revive_target(arg, repos=None):
    """(repo, n) of a swarm-revive target. '480' or '#480' is a platform PR (REPO). '<repo>#<N>'
    or '<owner>/<repo>#<N>' names a board repo (board.all_repos): methodology#12, minbot#7.
    Raises ValueError for any other text, a repo that is on no board, or a name that two
    board repos share under two owners (then the owner must be given)."""
    from .resume_resolve import split_repo_key
    want, num = split_repo_key(str(arg or '').strip().lstrip('#'))
    if not num:
        raise ValueError(f"{arg}: give a PR number, <repo>#<N> or <owner>/<repo>#<N>")
    if want is None:
        return REPO, int(num)
    repos = board.all_repos() if repos is None else tuple(repos)
    if '/' in want:
        hits = [r for r in repos if r.lower() == want.lower()]
    else:
        hits = [r for r in repos if board._name(r) == want.lower()]
    if not hits:
        raise ValueError(f"{arg}: {want} is not a board repo ({', '.join(repos)})")
    if len(hits) > 1:
        raise ValueError(f"{arg}: {want} names more than one board repo ({', '.join(hits)}); "
                         "give <owner>/<repo>#<N>")
    return hits[0], int(num)


def gh_pr_branch(repo, n):
    """The head branch of PR repo#n through REST (ghretry: a rate limit is never "no PR")."""
    from . import ghretry

    def sh(argv):
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout or f'rc={r.returncode}').strip())
        return r.stdout
    return ghretry.pr_branch(sh, repo, n)


def closed_record(repo, n, branch, path=None):
    """The slots.json parked record of Project 6 PR repo#n, or None. agent_report.close records
    a worker it closes after its report there (keyed by the bare number), not in the parking
    log, so tell_p6 did not find it (tangentswarm #364). Platform #n has the same key: only a
    record whose worktree is a worktree of repo, on the PR's branch or in the folder named
    after it (tangentswarm #168: a -vN copy), counts."""
    from .stophook import branch_slug, folder_slug
    rec = load(path)['parked'].get(str(n))
    if not rec or not rec.get('session') or not rec.get('pane'):
        return None
    wt = rec.get('worktree') or ''
    if project6_repo(wt) != repo:
        return None
    if rec.get('branch') != branch and folder_slug(wt) != branch_slug(branch):
        return None
    return rec


def revive_p6(repo, n, text, dry=False, out=print, path=None, branch_of=None, claudes=None, tell=None,
              wake=None, find_parked=None, pane_claude=None):
    """swarm-revive for Project 6 PR repo#n (tangentswarm #364): send one line to its live
    Claude, or resume its parked session first (tell_p6: no rework slot; the Project 6 worker
    cap holds a resume). A worker that agent_report closed after its report is only in
    slots.json: that record goes into the parking log first, so the wake finds it.
    tangentswarm #710: a line that is not sent after the resume is kept (tell_p6 keep_resumed).
    0 sent (or held and kept for the resume), 1 refused or failed."""
    from . import parking as parked
    where = f"{repo}#{n}"
    try:
        text = one_line(text)
    except ValueError as e:
        out(f"refused: {e}")
        return 1
    try:
        branch = (branch_of or gh_pr_branch)(repo, n)
    except Exception as e:
        out(f"refused: {where}: its head branch was not read ({type(e).__name__}: {str(e)[:160]})")
        return 1
    if not branch:
        out(f"refused: {where}: GitHub has no such PR")
        return 1
    from . import cloudworkers  # tangentswarm #1030
    cloud = cloudworkers.find(repo, n) if tell is None else None
    if cloud:
        ok, note = (True, f"would send the feedback to the cloud worker of {where}") if dry else \
            cloudworkers.send(cloud, text)
        out(note)
        return 0 if ok else 1
    find = find_parked or parked.find_of_pr
    c, why = p6_worker(repo, branch, claudes, recover=True)
    rec = None if c else find(repo=repo, branch=branch)
    closed = None if (c or rec) else closed_record(repo, n, branch, path)
    if dry and not (c or rec or closed):  # tangentswarm #592: the session found from the transcript
        rec = parked.adopt_safe(repo, branch, dry=True)
    if dry:
        if c:
            out(f"would send the feedback to the live Claude of {where} in {c['pane']}")
        elif rec or closed:
            r = rec or dict(closed, cwd=closed.get('worktree'))
            out(f"would resume the parked session {r.get('session')} of {where} in {r.get('pane')} "
                f"({r.get('cwd')}) and send the feedback")
        else:
            out(f"refused: {where}: {why}, and it has no parked session")
            return 1
        return 0
    send = lambda: tell_p6(repo, n, branch, text, claudes=claudes, tell=tell, wake=wake,  # noqa: E731
                           find_parked=find_parked, keep_resumed=True, pane_claude=pane_claude)
    if not closed:
        ok, note = send()
    else:
        # Under the pane lock (re-entrant: tell_p6 takes it too), and read again: a Claude
        # that came back, or a park row written meanwhile, wins over the old slots.json record.
        with parked.hold(closed['pane']) as got:
            if not got:
                out(f"refused: {where}: {closed['pane']}: a park or a wake held the pane: not sent")
                return 1
            c, _ = p6_worker(repo, branch, claudes, recover=True)
            closed = None if (c or find(repo=repo, branch=branch)) else closed_record(repo, n, branch, path)
            if closed:
                parked.append('park', session=closed['session'], pane=closed['pane'],
                              window=closed.get('window') or '', cwd=closed['worktree'],
                              branch=closed.get('branch') or branch, repo=repo, pr=str(n),
                              note='closed after its report (slots.json); swarm-revive')
            ok, note = send()
            if ok and closed:
                with update(path) as st:  # the parking log has it now; only the record that was read goes
                    if st['parked'].get(str(n)) == closed:
                        st['parked'].pop(str(n), None)
    out(note if ok else f"refused: {where}: {note}")
    return 0 if ok else 1


def revive_main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-revive', description=
        "Resume a PR's parked Claude (claude --resume SESSION) and send it feedback. A platform PR "
        "takes a rework slot; a Project 6 PR (<repo>#<N>) is resumed under the Project 6 worker cap.")
    ap.add_argument('pr', help='platform PR number (480 or #480), or <repo>#<N> or <owner>/<repo>#<N> '
                               'for any board repo (tangentswarm#173, methodology#12, minbot#7)')
    ap.add_argument('feedback', nargs='+', help="the feedback text; '-' reads it from stdin")
    ap.add_argument('--dry-run', action='store_true', help='check and print the launch line; change nothing')
    a = ap.parse_args(argv)
    try:
        repo, n = revive_target(a.pr)
    except ValueError as e:
        print(f"refused: {e}")
        return 1
    text = sys.stdin.read() if a.feedback == ['-'] else ' '.join(a.feedback)
    # tangentswarm #774: free-text feedback (minbot, a human) that asks for the other update
    # method than the PR's brief gets the brief's method, so the worker does not stop on a menu.
    # Only here: the swarm's own relays already name the right method and can quote code text.
    from . import updaterule
    text = updaterule.guard(text, merge=(repo == REPO))
    if repo != REPO:
        if not board.is_flow_repo(repo):
            print(f"refused: {repo} is not on a board that runs the swarm flow; swarm-revive has no worker there")
            return 1
        return revive_p6(repo, n, text, dry=a.dry_run)
    return revive(n, text, dry=a.dry_run, queue=True)  # tangentswarm #102: exit 3 = held and queued


if __name__ == '__main__':
    sys.exit(main())
