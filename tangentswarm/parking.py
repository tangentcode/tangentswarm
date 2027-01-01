"""Park a worker session, and resume it before work reaches it (tangentswarm #219).

Spec: methodology workflow.md, "Park a worker session"
(https://github.com/tangentcode/methodology/blob/main/workflow.md#park-a-worker-session).
Michal 2026-12-05 9:00 PM ET: "if a Claude is idle, it should not be running. Every idle
Claude should be paused." 9:24 PM ET: parking is a swarm step that the board event starts.

  park   A card leaves In Progress (swarm-webhook queues the spool op 'park'), or the idle
         backup pass finds an idle Claude. When the Claude is idle (no tool or child process
         other than MCP servers, an empty input box, no dialog, a quiet screen), the session
         is recorded first, then `/exit` goes in through tell_agent. The tmux window, its
         bash, the worktree and the branch stay. A pane that Claude was the top process of is
         kept with remain-on-exit and gets a bash again (respawn-pane, never a kill). Then
         the bash prints `# parked; to resume: claude --resume <session>` (an echo that runs),
         so a person can copy it and the input line stays empty for swarm-resume (#244).
  wake   Before a relay reaches a worker (tell_agent, the Codex relay, comment forwarding,
         swarm-revive) or when its card goes back to In Progress: if the pane runs a shell
         and has a parked record, a typed resume line (left by a park before #244) is
         cleared (C-u, only when the line is exactly a resume line), Claude is started with
         --resume in its own scope in swarm-workers.slice (swarm_parking's launch, as
         swarm-resume does), and the wake waits for its empty prompt. Then the relay is sent.
  drop   The merge cleanup (Done) drops the record of the worktree it removes.

The record RECORD is ours (tab separated, append only, one row per event): at, event
(park, live, drop), session, pane, window, cwd, branch, repo, pr, note. The last row of a
worktree tells its state: 'park' means parked. The first record (LEGACY, written by hand on
2026-12-05 and by ~/bin/swarm-park-idle) is read too, as park rows.

tangentswarm #367 (Michal 2026-12-07 6:19 PM ET): a worker Claude never sits idle for more
than a few seconds. swarm-promoted runs the fast pass (fast_pass) every FAST_EVERY s: a worker
Claude (in a worktree of a swarm repo) that is idle by every test of the backup, with a screen
unchanged for FAST_IDLE s, is parked at once. Before the /exit, every park saves the whole pane
with its colors (capture-pane -e -p -S -) in SCREENS, with a .meta record next to it (window,
ticket, PR, session id, worktree, time), and the park row names that file. A park that cannot
save the screen does not park.

A parked session that can be resumed (its worktree and its transcript exist) counts as a
live worker for the sanity check (parked_branches). It does not count toward the Claude cap:
slots.live_claudes counts only running Claude processes.

    swarm-park PANE [--repo R --pr N] [--wait S]   park the Claude of one pane
    swarm-park --idle [--dry-run] [--min-idle MIN]  the backup pass (a 5-minute timer)
    swarm-park --fast [--dry-run]                  the fast worker pass (swarm-promoted, every 5 s)
    swarm-park --exited [--dry-run]                park the worker windows whose Claude exited (#547)
    swarm-park --wake PANE [TEXT ...]              resume a parked pane, then send TEXT
    swarm-park --list                              the parked worker sessions
"""
import argparse
import contextlib
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import exitmenu, localcfg
from .exitmenu import NOT_IN_TABLE
from .registry import as_pid

HOME = Path.home()
STATE_DIR = HOME / '.local' / 'state' / 'swarm-flow'
RECORD = Path(os.environ.get('SWARM_PARKED_RECORD', str(STATE_DIR / 'parked.tsv')))
LEGACY = Path(os.environ.get('SWARM_PARKED_LEGACY', str(HOME / 'var' / 'claude-parked.tsv')))
INTENT = Path(os.environ.get('SWARM_PARK_INTENT', str(STATE_DIR / 'park-intent.json')))
IDLE_STATE = Path(os.environ.get('SWARM_PARK_IDLE_STATE', str(STATE_DIR / 'park-idle.json')))
EXCLUDE = Path(os.environ.get('SWARM_PARK_EXCLUDE', str(HOME / '.config' / 'swarm-park-idle' / 'exclude')))
PENDING = Path(os.environ.get('SWARM_PARK_PENDING', str(STATE_DIR / 'park-pending.json')))
RETRY_EVERY = int(os.environ.get('SWARM_PARK_RETRY', '60'))     # s between two passes of the held wakes
# tangentswarm #568 (Michal 2026-12-13 7:50 PM ET): a held wake whose PR has no parked session
# and no live Claude has nothing to wake or send to, so its PR and card are not read every pass (15
# held Dependabot and cross-owner records cost about 25 points a minute, 1,500 an hour). Such a
# record is read only this often, so a merged or closed PR is still dropped.
IDLE_GATE_EVERY = int(os.environ.get('SWARM_PARK_IDLE_GATE', '1800'))
PENDING_TEXTS = 5                                               # relays kept per PR while its wake is held
LOCKS = Path(os.environ.get('SWARM_PARK_LOCKS', str(STATE_DIR / 'park-locks')))  # one lock per pane
# tangentswarm #367: the last screens, where the status page (#368) reads them
SCREENS = Path(os.environ.get('SWARM_PARK_SCREENS', str(HOME / 'srv' / 'parked-screens')))
FAST_STATE = Path(os.environ.get('SWARM_PARK_FAST_STATE', str(STATE_DIR / 'park-fast.json')))
FAST_EVERY = float(os.environ.get('SWARM_PARK_FAST_EVERY', '5'))   # s between two fast passes
FAST_IDLE = int(os.environ.get('SWARM_PARK_FAST_IDLE', '10'))      # s unchanged before the fast pass parks
FAST_SETTLE = 3.0                                               # s the fast park checks the screen again
FAST_SAMPLE = 2.0                                               # s of the fast pass's CPU sample
FAST = os.environ.get('SWARM_PARK_FAST', '1') not in ('0', '', 'no', 'off')  # swarm-promoted runs fast_pass
MIN_AGE = 60.0                                                  # s: a younger Claude is starting up
# 'ticket' and 'screen' came last (tangentswarm #367): an older row has them empty
FIELDS = ('at', 'event', 'session', 'pane', 'window', 'cwd', 'branch', 'repo', 'pr', 'note', 'ticket', 'screen')
EVENTS = ('park', 'live', 'drop')
SESSION = 'agents'
SHELLS = ('bash', 'zsh', 'sh', 'dash', 'fish')
PARK_WAIT = int(os.environ.get('SWARM_PARK_WAIT', '600'))       # s a board-event park waits for idle
SETTLE = float(os.environ.get('SWARM_PARK_SETTLE', '10'))       # s the screen must stay the same
EXIT_WAIT = 30.0                                                # s for Claude to end after /exit
POLL = 3.0
WAKE_LOCK_WAIT = 300                                            # s a wake waits for another resume
MIN_IDLE = int(os.environ.get('SWARM_PARK_MIN_IDLE', str(15 * 60)))  # s unchanged before the backup parks
# tangentswarm #743: an unsubmitted coordinator paste that sat this long (s, screen unchanged) is
# cleared, and the Claude parked; its text is kept in CLEARED_PASTES
STALE_PASTE_IDLE = int(os.environ.get('SWARM_PARK_STALE_PASTE_IDLE', str(10 * 60)))
STALE_PASTE_PREFIX = 'Coordinator:'
CLEARED_PASTES = Path(os.environ.get('SWARM_PARK_CLEARED_PASTES', str(STATE_DIR / 'cleared-pastes')))
SAMPLE = 5.0                                                    # s of the backup's CPU sample
CPU_MAX = 3.0                                                   # % of one core over SAMPLE
CPU_SINCE_MAX = 1.0                                             # % of one core since the last pass
NEVER_PIDS = {int(x) for x in os.environ.get('SWARM_PARK_NEVER_PIDS', '').split(',') if x.isdigit()}
# the sessions and directories (globs) of Claudes that the swarm never parks
NEVER_SESSIONS = localcfg.words('parking', 'never_sessions')
NEVER_CWDS = localcfg.words('parking', 'never_cwds')
MCP_RE = re.compile(r'mcp', re.I)
DIALOG_RE = re.compile(r'(do you want to|esc to cancel|enter to select|press enter to|\(y/n\)|\[y/n\]|'
                       r'allow once|always allow|trust the files|esc to interrupt|ctrl\+c to)', re.I)
UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
TYPED_RE = re.compile(r'(?:^|[$#>] )claude --resume (' + UUID + r') *$')


def resume_line(sid):
    return f'claude --resume {sid}'


def utc_now():
    return time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())


def at_key(r):
    """The 'at' of a row as epoch seconds, for a sort (tangentswarm #373). The record mixes
    '... UTC', '...Z', '+00:00' and '-05:00' times: as text, an older -05:00 row sorted after a
    newer UTC row, so swarm-park --wake found the stale row. A time with no zone is UTC. An
    unreadable or empty time sorts first (0.0)."""
    from datetime import datetime, timezone
    t = str((r or {}).get('at') or '').strip()
    if not t:
        return 0.0
    t = re.sub(r'\s*(?:UTC|Z)$', '+00:00', t)
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return 0.0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


# -- the record ----------------------------------------------------------------------------

@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


_held = threading.local()


@contextlib.contextmanager
def hold(pane, timeout=None):
    """The pane's lock (Codex on PR #262): a park holds it from its last idle check until the
    resume hint is printed; a relay or a wake holds it while it resumes and sends. So a relay
    never types into a Claude that a park is closing, and a park never closes one that a relay
    just told. Re-entrant in one thread. Yields False when timeout (s, default WAKE_LOCK_WAIT;
    0: no wait) ends first."""
    timeout = WAKE_LOCK_WAIT if timeout is None else timeout
    mine = getattr(_held, 'panes', None)
    if mine is None:
        mine = _held.panes = {}
    if not pane or mine.get(pane):
        yield True
        return
    LOCKS.mkdir(parents=True, exist_ok=True)
    name = re.sub(r'[^A-Za-z0-9_.-]', '_', pane)
    with open(LOCKS / f'{name}.lock', 'a') as f:
        end = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    yield False
                    return
                time.sleep(0.2)
        mine[pane] = True
        try:
            yield True
        finally:
            mine.pop(pane, None)
            fcntl.flock(f, fcntl.LOCK_UN)


def _cell(v):
    return ' '.join(str(v if v is not None else '').split())


def append(event, path=None, when=None, **rec):
    """Add one row (append only). Returns the row. when(): read under the lock of the record; when
    it is false, nothing is written and None is returned (tangentswarm #1013)."""
    if event not in EVENTS:
        raise ValueError(f'unknown park event {event!r}')
    path = path or RECORD
    row = dict({k: '' for k in FIELDS}, **{k: v for k, v in rec.items() if k in FIELDS})
    row.update(at=rec.get('at') or utc_now(), event=event)
    with _locked(path):
        if when and not when():
            return None
        new = not path.exists() or path.stat().st_size == 0
        with open(path, 'a') as f:
            if new:
                f.write('\t'.join(FIELDS) + '\n')
            f.write('\t'.join(_cell(row[k]) for k in FIELDS) + '\n')
    return row


def _carry(rec, **over):
    """The identity of a row (not its time, event or note) for a new row, with over on top."""
    return dict({k: v for k, v in rec.items() if k in FIELDS and k not in ('at', 'event', 'note')}, **over)


def read_rows(path=None):
    try:
        lines = (path or RECORD).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines[1:]:
        cells = line.split('\t')
        if len(cells) >= 2:
            out.append(dict(zip(FIELDS, cells + [''] * (len(FIELDS) - len(cells)))))
    return out


def _repo_of(cwd):
    from . import slots
    if slots.is_platform_worktree(cwd):
        return slots.REPO
    return slots.project6_repo(cwd) or ''


def legacy_rows(path=None):
    """The first record (~/var/claude-parked.tsv: parked_at, session_id, pane, window, cwd,
    branch, 'PR #n', rss_kb, resume_cmd) as park rows."""
    try:
        lines = (path or LEGACY).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines[1:]:
        c = line.split('\t')
        if len(c) < 6 or not re.fullmatch(UUID, c[1]):
            continue
        m = re.search(r'(\d+)', c[6]) if len(c) > 6 else None
        out.append(dict(at=c[0], event='park', session=c[1], pane=c[2], window=c[3], cwd=c[4], branch=c[5],
                        repo=_repo_of(c[4]), pr=m.group(1) if m else '', note='legacy record'))
    return out


def last_rows(path=None, legacy=None):
    """{cwd: the last row of the worktree}, of any event."""
    rows = legacy_rows(legacy) + read_rows(path)
    rows.sort(key=at_key)  # stable: the same time keeps the file order
    last = {}
    for r in rows:
        k = r.get('cwd') or r.get('pane')
        if k:
            last[k] = r
    return last


def active(path=None, legacy=None):
    """{cwd: row} of the parked worker sessions: the last row of each worktree is a park."""
    last = last_rows(path, legacy)
    return {k: r for k, r in last.items() if r['event'] == 'park'}


def find(pane=None, cwd=None, repo=None, branch=None, window=None, path=None, legacy=None):
    """The newest parked row that matches every given key, or None."""
    want = dict(pane=pane, cwd=cwd, repo=repo, branch=branch, window=window)
    hits = [r for r in active(path, legacy).values()
            if all(v is None or r.get(k) == str(v) for k, v in want.items())]
    return max(hits, key=at_key) if hits else None


def find_of_pr(repo=None, branch=None, path=None, legacy=None):
    """The newest parked row of the PR whose head branch is branch (tangentswarm #168): on that
    branch, else in the worktree named after it (~/ver/<repo>.<branch slug>). A park records the
    checked-out branch, so a worker parked on a speculative copy <branch>-v38 is found by its
    folder, as stophook.find_pr finds its PR. No suffix stripping."""
    from .stophook import branch_slug, folder_slug
    rec = find(repo=repo, branch=branch, path=path, legacy=legacy)
    if rec or not branch:
        return rec
    hits = [r for r in active(path, legacy).values()
            if (repo is None or r.get('repo') == str(repo)) and folder_slug(r.get('cwd')) == branch_slug(branch)]
    return max(hits, key=at_key) if hits else None


def mark_live(cwd, note='', path=None, legacy=None):
    """Claude runs again in cwd: end its parked state (a 'live' row), if it had one."""
    rec = find(cwd=cwd, path=path, legacy=legacy)
    if rec:
        append('live', path=path, **_carry(rec, note=note))
    return rec


def drop(cwd, note='', path=None, legacy=None):
    """The worktree is removed (Done): drop its parked record, if it had one."""
    rec = find(cwd=cwd, path=path, legacy=legacy)
    if rec:
        append('drop', path=path, **_carry(rec, note=note or 'worktree removed'))
    return rec


def transcript(cwd, sid, projects=None):
    from . import slots
    return (projects or slots.PROJECTS) / re.sub(r'[^A-Za-z0-9]', '-', str(cwd)) / f'{sid}.jsonl'


def resumable(rec, projects=None):
    """True when the parked session can be resumed: its worktree and its transcript exist."""
    sid, cwd = rec.get('session') or '', rec.get('cwd') or ''
    return bool(sid and cwd and Path(cwd).is_dir() and transcript(cwd, sid, projects).exists())


def parked_branches(path=None, legacy=None, projects=None, slots_state=None, info=None):
    """{(repo name, branch)} of the parked sessions that can be resumed: live workers for the
    sanity check. Each also gives (repo name, the branch slug of its worktree folder), so a session
    parked on a -vN copy counts for its PR (tangentswarm #168). Also the platform parks of slots.json (swarm-revive resumes them)."""
    from . import sanity, slots
    from .stophook import folder_slug
    info = info or (lambda cwd: sanity.git_info(sanity.worktree_root(cwd) or cwd))
    recs = list(active(path, legacy).values())
    st = slots.load() if slots_state is None else slots_state
    recs += [dict(r, cwd=r.get('worktree') or '') for r in (st.get('parked') or {}).values()]
    from . import cloudworkers  # tangentswarm #1030: a cloud run, or a thread that can be resumed
    out = {(sanity._repo_name(repo), branch) for repo, branch in cloudworkers.worker_branches()}
    for r in recs:
        if not resumable(r, projects):
            continue
        repo, branch = info(r['cwd'])
        branch = branch or r.get('branch')
        repo = repo or r.get('repo')
        if branch:
            out.add((sanity._repo_name(repo), branch))
        slug = folder_slug(r['cwd'])  # tangentswarm #168: a session parked on a -vN copy counts for its PR
        if slug:
            out.add((sanity._repo_name(repo), slug))
    return out


# -- intent: a park waits; work that comes back meanwhile cancels it --------------------------

def _key(repo, n):
    return f"{repo}#{int(str(n).lstrip('#'))}"


def intend(repo, n, what, path=None, now=None):
    """Note what PR n's worker should be now: 'park' (its card left In Progress) or 'wake'
    (work came back). A waiting park goes on only while the intent is still 'park'."""
    path = path or INTENT
    with _locked(path):
        try:
            d = json.loads(path.read_text())
        except (OSError, ValueError):
            d = {}
        d[_key(repo, n)] = dict(what=what, at=time.time() if now is None else now)
        tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d, sort_keys=True))
        os.replace(tmp, path)


def intent(repo, n, path=None):
    try:
        return (json.loads((path or INTENT).read_text()).get(_key(repo, n)) or {}).get('what')
    except (OSError, ValueError):
        return None


# -- held wakes: a resume that the Claude cap or the slice memory held is kept and retried ----------

def is_held(note):
    """True for a wake note that only means "no capacity now" (admit): try again later."""
    return 'held:' in (note or '')


def _pending_rw(path, fn):
    path = path or PENDING
    with _locked(path):
        try:
            d = json.loads(path.read_text())
        except (OSError, ValueError):
            d = {}
        out = fn(d)
        tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d, sort_keys=True))
        os.replace(tmp, path)
    return out


def hold_wake(repo, n, branch, text=None, why='', path=None, now=None, not_ready=False, only=False):
    """Keep the wake of PR n (Codex on PR #262: a board-triggered or relayed wake that capacity
    held was consumed once and lost). text: a relay to send once it resumes (the last
    PENDING_TEXTS are kept, in order). tangentswarm #335: a text that is kept already is not
    kept twice (a duplicate Codex event). not_ready: the relay failed because the worker's
    prompt was not empty; the not-ready spell starts now, if none runs (retry_held tells the
    coordinator when it lasts). only (tangentswarm #1013): the text is not added when any relay is
    kept already, so it never pushes one out. Returns True when the text was added, False when it was kept
    already (or no text was given)."""
    t = time.time() if now is None else now

    def add(d):
        k = _key(repo, n)
        rec = d.get(k) or dict(repo=repo, pr=int(str(n).lstrip('#')), branch=branch, texts=[], at=t)
        rec['branch'] = branch or rec.get('branch') or ''
        rec['why'] = str(why)[:200]
        if not_ready:
            rec.setdefault('not_ready_since', t)
        added = bool(text) and not any(only or x.get('text') == text for x in rec.get('texts') or [])
        if added:  # each relay has an id: a retry acknowledges only the ones it sent
            rec['texts'] = (rec.get('texts') or [])[-(PENDING_TEXTS - 1):] + [
                dict(id=f"{time.time_ns()}-{os.getpid()}-{threading.get_ident()}", text=text)]
        d[k] = rec
        return added
    return _pending_rw(path, add)


def is_kept(repo, n, text, path=None):
    """True when the relay text of PR n is kept already (tangentswarm #335)."""
    rec = pending(path).get(_key(repo, n)) or {}
    return any(x.get('text') == text for x in rec.get('texts') or [])


# -- tangentswarm #335: a relay to a worker whose prompt is not empty ------------------------------

def not_ready(note):
    """True when a relay or an /exit failed only because the worker's prompt was not empty, or
    its Claude shows a dialog (the AgentNotReady family; slots.clear_and_retry's stuck line)."""
    from . import slots, stuck
    s = str(note or '')
    return stuck.not_ready(s) or slots.input_not_empty(s) or 'input box is not empty' in s


def blocked(note):
    """True when the note names a blocking screen (agents.AgentBlocked, the /exit menu, park's
    busy check): no user is typing there, so the coordinator is told at once."""
    from . import stuck
    s = str(note or '')
    return any(w in s for w in ('AgentBlocked', 'agent is on the ', stuck.EXIT_MENU, 'a blocking screen'))


def pr_head(repo, n):
    """The full head sha of PR repo#n through REST (one try), or None."""
    from . import ghretry

    def sh(argv):
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True).stdout
    try:
        _, head = ghretry.pr_head(sh, repo, int(n))
    except Exception:
        return None
    return head if head and len(head) == 40 else None


def tell_coordinator(repo, n, key, reason, head_fn=None, tell=None):
    """(ok, note): one MethBot exception for PR repo#n (tslaunch.tell_kept: kept on disk until
    the POST goes through, once per repo, PR, head and key). Codex on PR #392: a head sha that
    cannot be read now is read again by tslaunch.retry_pending (resolve_head), so the tell is
    kept, not lost. ok is True once it is sent or kept on disk."""
    from . import alerts
    bot = alerts.coordinator_bot(repo)  # tangentswarm #519: minbot on Project 4, not only an owner bot
    if bot is None:  # no coordinator bot on this board: nothing to keep
        return True, f"{repo or 'no repo'} has no board owner bot: nobody is told"
    from . import tslaunch
    x = {'repo': repo, 'pr': int(n), 'head': '', 'key': key, 'reason': reason, 'resolve_head': True}
    sent = tslaunch.tell_kept(x, tell=tell, head_fn=head_fn)
    return True, (f"{bot['name']} was told" if tslaunch._delivered(sent) else f"kept for {bot['name']} ({sent})")


def pr_gate(repo, n, state_fn=None, col_fn=None, gql=None):
    """Codex on PR #392: why a kept relay or wake of PR repo#n must not go in now, or None.
    The guard of webhook.Executor.back_to_work, read again just before the wake and the send
    (AGENTS.md class 1): a merged or closed PR, or a card in Done, Canceled or Blocked, is
    dropped ('drop: ...'); a read that fails keeps it for the next pass ('wait: ...')."""
    from . import board
    try:
        if state_fn is None or col_fn is None:
            from . import advance, webhook
            ex = webhook.Executor(dry=False)
            ex.repo = repo
            ex.board_ = board.for_repo(repo) or ex.board_
        if state_fn is None and col_fn is None:
            # tangentswarm #568: one small read (about 1 point) for the state and the column.
            # Before, the state came from the whole Codex read (2 points) and the column from
            # a second read, for each kept record, every minute.
            state, col = ex.pr_state_card(int(n), repo)
        else:
            state = (state_fn or (lambda r, k: advance.codex_details(ex.g['gql'], k, r).get('state')))(repo, int(n))
            col = (col_fn or (lambda r, k: ex.card_direct(k, r)[1]))(repo, int(n))
    except Exception as e:
        return f"wait: the PR or its card could not be read ({type(e).__name__}: {str(e)[:120]})"
    if not state:
        return "wait: the PR state could not be read"
    if state != 'OPEN' or col in (board.DONE, board.CANCELED, board.BLOCKED):
        return f"drop: the PR is {state.lower()} and its card is in {col}"
    try:  # tangentswarm #1017: a card that was opted out since the wake was kept
        from . import tracking
        b = board.for_repo(repo)
        if getattr(b, 'tracking_only', False):
            from .advance import hr_gate
            if tracking.read_alone(gql or hr_gate()['gql'], b, repo, n):
                return f"drop: {tracking.why(b, repo, n)}"
    except Exception as e:
        return f"wait: the labels could not be read ({type(e).__name__}: {str(e)[:120]})"
    return None


still_wanted = pr_gate  # what retry_held calls (looked up at call time; tests replace it)


def closing_relay(text):
    """True when kept relay text is a closing-link relay (readymerge.closing_text, or the plain
    Ready merge's send-back): it names readymerge.NO_CLOSING."""
    from . import readymerge
    return readymerge.NO_CLOSING in str(text or '')


def _closing_read(repo, n):
    """The PR read that readymerge.closing_problem judges (advance.CODEX_FIELDS: it has the
    author and the closing issues), read now."""
    from . import advance, webhook
    ex = webhook.Executor(dry=False)
    ex.repo = repo
    return advance.codex_details(ex.g['gql'], int(n), repo)


def relay_wanted(repo, n, text, read=None):
    """tangentswarm #599: why kept relay text of PR repo#n must not go in now, or None (send it).
    A relay can be kept for hours (no Claude took it), and its reason can go away meanwhile:
    tangentstorm/b4#63 got a closing-link relay that was kept at 00:10 UTC, before #576 exempted
    Dependabot PRs, and sent 17 hours later to the worker that the sweep started. So a
    closing-link relay is judged again on a PR read now (AGENTS.md class 1): no closing problem
    (a Dependabot PR, or a closing link was added) is 'drop: ...'; a read that fails or has no
    closing issues field cannot tell and keeps it ('wait: ...', AGENTS.md class 3). Any other
    relay: None. read(repo, n): the PR read (default _closing_read; tests replace it)."""
    if not closing_relay(text):
        return None
    from . import noissue, readymerge
    try:
        pr = (read or _closing_read)(repo, int(n))
    except Exception as e:
        return f"wait: the PR could not be read ({type(e).__name__}: {str(e)[:120]})"
    if not isinstance(pr, dict) or 'closingIssuesReferences' not in pr:
        return "wait: the PR read has no closing issues"
    if readymerge.closing_problem(pr):
        return None
    if noissue.exempt(pr):
        return "drop: a Dependabot PR needs no closing link (tangentswarm #576)"
    return "drop: the PR closes an issue now"


def _relays_now(repo, n, texts, relay_gate=None):
    """(the kept relays to send now, the ids to drop, why one waits or None) of held wake
    texts of PR repo#n (relay_wanted on each; the PR is read at most once for them)."""
    memo = {}

    def read(r, k):
        if 'pr' not in memo:
            memo['pr'] = _closing_read(r, k)
        return memo['pr']
    gate = relay_gate or (lambda r, k, x: relay_wanted(r, k, x, read=read))
    keep, drop = [], []
    for t in texts:
        why = gate(repo, n, t.get('text'))
        if why and why.startswith('drop:'):
            drop.append((t['id'], why[6:]))
        elif why:
            return keep, drop, why[6:] if why.startswith('wait:') else why
        else:
            keep.append(t)
    return keep, drop, None


def _spell(key, t, path=None, end=False):
    """The not-ready spell of held wake key: start it at t if none runs, or end it (end=True).
    Returns (since, told) of the spell, or (None, None)."""
    def run(d):
        rec = d.get(key)
        if rec is None:
            return None, None
        if end:
            rec.pop('not_ready_since', None)
            rec.pop('not_ready_told', None)
            return None, None
        rec.setdefault('not_ready_since', t)
        return rec['not_ready_since'], rec.get('not_ready_told')
    return _pending_rw(path, run)


def _mark_told(key, since, path=None):
    def run(d):
        rec = d.get(key)
        if rec is not None and rec.get('not_ready_since') == since:
            rec['not_ready_told'] = since
    _pending_rw(path, run)


def check_not_ready(key, rec, note, now=None, path=None, coord=None, out=print):
    """A kept relay of held wake key failed again (note). A not-ready failure keeps or starts
    the spell; any other failure ends it. The coordinator (MethBot) is told once per spell when
    the spell lasts stuck.STUCK_AFTER s, or at once for a blocking screen. Returns the note
    of the tell, or None when nobody was told."""
    from . import stuck
    t = time.time() if now is None else now
    if not not_ready(note):
        _spell(key, t, path, end=True)
        return None
    since, told = _spell(key, t, path)
    if since is None or told == since:
        return None
    age = t - float(since)
    if blocked(note):
        why = 'its Claude shows a blocking screen'
    elif age >= stuck.STUCK_AFTER:
        why = f"its prompt was not empty for {int(age) // 60} minutes"
    else:
        return None
    reason = (f"A Codex relay to the worker of {rec['repo']}#{rec['pr']} (branch {rec.get('branch') or '?'}) "
              f"is not delivered: {why} ({str(note)[:300]}). The relay is kept and sent when its prompt is "
              f"empty. Please look at the worker's pane.")
    ok, said = (coord or tell_coordinator)(rec['repo'], rec['pr'], f"relay-not-ready@{int(float(since))}", reason)
    if ok:
        _mark_told(key, since, path)
    _event('relay-not-ready', pr=int(rec['pr']), repo=rec['repo'], notes=[reason[:600], said[:200]])
    out(f"held wake {key}: {why}: {said}")
    return said


def pending(path=None):
    try:
        return json.loads((path or PENDING).read_text())
    except (OSError, ValueError):
        return {}


def ack(key, ids=(), path=None, only_if_empty=False):
    """Atomically take the sent relays (by id) off held wake key, and drop the record when no
    relay is left (Codex on PR #262: a relay kept while a retry ran was lost when the retry
    deleted or replaced the whole record). only_if_empty: send nothing, and drop the record
    only if no relay was kept meanwhile. Returns True when the record is gone."""
    ids = set(ids)

    def take(d):
        rec = d.get(key)
        if rec is None:
            return True
        left = [t for t in rec.get('texts') or [] if t.get('id') not in ids]
        if left:
            rec['texts'] = left
            return False
        if only_if_empty and rec.get('texts'):
            return False
        d.pop(key, None)
        return True
    return _pending_rw(path, take)


def has_worker(repo, branch):
    """True when PR branch has a parked session or a live (or stuck) Claude on this host: a local
    look (the parked record, the process table), no GitHub read."""
    from . import cloudworkers, slots
    if find_of_pr(repo=repo, branch=branch) or cloudworkers.can_take(repo, branch):  # tangentswarm #1030
        return True
    try:
        c, _ = slots.p6_worker(repo, branch, recover=True)
    except Exception:
        return True  # unknown: read and try, as before
    return c is not None


def no_worker(repo, branch):
    """tangentswarm #942: True only when PR branch surely has no parked session and no Claude, so no
    pass of retry_held can deliver its kept relay. A Claude that a relay cannot use now (stuck, two
    on the branch, no agents pane) is a worker, and so is a read that fails."""
    if not branch:
        return False
    from . import slots
    try:
        from . import cloudworkers
        if find_of_pr(repo=repo, branch=branch) or cloudworkers.can_take(repo, branch):  # tangentswarm #1030
            return False
        c, why = slots.p6_worker(repo, branch, recover=True)
    except Exception:
        return False
    return c is None and str(why or '').startswith('no live Claude')


def retry_held(path=None, wake_fn=None, tell_fn=None, out=print, intent_path=None, now=None,
               coord=None, gate=None, live_fn=None, relay_gate=None):
    """Run the held wakes, oldest first (swarm-promoted, every RETRY_EVERY s). A wake that is
    still held ends the pass (no capacity). After a resume, the kept relays are sent. A wake
    whose card left In Progress again (intent 'park') with no relay kept is dropped, and so is
    one with nothing parked and no live worker. tangentswarm #335: a relay that fails because
    the worker's prompt is not empty is kept, and the coordinator is told once when that lasts
    (check_not_ready; coord: its tell, for tests). Codex on PR #392: before the wake and the
    send, the PR and its card are read again (pr_gate; gate: for tests): a merged or closed PR
    or a card in Done, Canceled or Blocked drops the record. tangentswarm #599: then each kept
    relay is judged again (relay_wanted; relay_gate: for tests): a relay whose reason went away
    is dropped, and one that cannot be judged now keeps the record for the next pass. A record
    whose relays were all dropped wakes nothing. Returns (done, left)."""
    from . import cloudworkers, slots
    # tangentswarm #568: the local worker look runs in real use (default wake and send) or when
    # a test passes live_fn; a test that passes its own wake or send has its worker already
    live = live_fn if live_fn is not None else (has_worker if wake_fn is None and tell_fn is None else None)
    t_now = time.time() if now is None else now
    tell_fn = tell_fn or (lambda repo, n, branch, text: slots.tell_p6(repo, n, branch, text))
    done = []
    for key, rec in sorted(pending(path).items(), key=lambda kv: kv[1].get('at') or 0):
        repo, n, branch, texts = rec['repo'], rec['pr'], rec.get('branch') or '', rec.get('texts') or []
        if not texts and intent(repo, n, intent_path) == 'park':
            if ack(key, path=path, only_if_empty=True):
                out(f"held wake {key}: its card left In Progress again: dropped")
            continue
        owned = cloudworkers.owns(repo, n)  # tangentswarm #1062: its relays go to the cloud worker, with no wake
        if not owned and cloudworkers.label_seen(repo, branch, n):
            continue  # its `cloud` label was seen a short time ago: no wake, so the PR is not read
        if live is not None and texts and branch and not live(repo, branch):
            # tangentswarm #568: no parked session and no live Claude: nothing is woken or sent, so
            # the PR is not read, except every IDLE_GATE_EVERY s (a merged or closed PR is dropped)
            last = rec.get('idle_gate_at')
            if last is not None and t_now - last < IDLE_GATE_EVERY:
                continue
            _pending_rw(path, lambda d: d.get(key) is not None and d[key].update(idle_gate_at=t_now))
        stop = (gate or still_wanted)(repo, n)  # Codex on PR #392: read again just before the wake
        if stop and stop.startswith('drop:'):
            _pending_rw(path, lambda d: d.pop(key, None))
            out(f"held wake {key}: {stop[6:]}: dropped with {len(texts)} relay(s)")
            continue
        if stop:
            out(f"held wake {key}: {stop[6:]}; kept")
            continue
        if texts:  # tangentswarm #599: a kept relay whose reason went away is not sent
            keep, drop, wait = _relays_now(repo, n, texts, relay_gate)
            for i, why in drop:
                ack(key, [i], path)  # each at once, as a send is (a crash keeps no dropped relay)
                out(f"held wake {key}: a kept relay is dropped: {why}")
            if wait:
                out(f"held wake {key}: a kept relay cannot be judged now ({wait}); kept")
                continue
            if not keep:
                if ack(key, [], path):  # gone, unless a relay was kept while this pass ran
                    done.append(key)
                out(f"held wake {key}: {len(drop)} kept relay(s) dropped; nothing to send, no wake")
                continue
            texts = keep
        parked = None if owned else find_of_pr(repo=repo, branch=branch)  # #168: a -vN copy too
        if parked:
            ok, note = (wake_fn or wake)(parked['pane'])
            if not ok:
                if is_held(note):
                    out(f"held wake {key}: still held ({note})")
                    break
                # #1062: a cloud thread that a person started and named in a comment takes the relays
                if not (texts and cloudworkers.UNREAD not in note and cloudworkers.find(repo, n)):
                    out(f"held wake {key}: not resumed ({note}); kept")
                    continue
                parked = None
        sent = []
        for t in texts:
            ok, note = tell_fn(repo, n, branch, t['text'])
            if not ok:
                break
            sent.append(t['id'])
            ack(key, [t['id']], path)  # at once: a crash after this never sends it again
        if sent:  # tangentswarm #335: a relay went in, so a not-ready spell ended
            _spell(key, 0, path, end=True)
        if len(sent) < len(texts):
            out(f"held wake {key}: {len(sent)} of {len(texts)} relay(s) sent; the rest kept ({note})")
            check_not_ready(key, rec, note, now=now, path=path, coord=coord, out=out)
            continue
        if not ack(key, sent, path):  # relays kept while this pass ran wait for the next pass
            out(f"held wake {key}: {len(sent)} relay(s) sent; newer ones kept for the next pass")
            continue
        done.append(key)
        out(f"held wake {key}: " + ('resumed' if parked else 'nothing parked') + f"; {len(sent)} relay(s) sent")
    return done, len(pending(path))


# -- the host: tmux, /proc, Claude's session files --------------------------------------------

class Ops:
    """Real tmux and /proc. Every method is replaced in tests."""

    def __init__(self):
        from . import agents
        self.agents = agents

    def tmux(self, *args):
        r = subprocess.run(['tmux', *args], capture_output=True, text=True, timeout=30)
        return r.stdout if r.returncode == 0 else ''

    def show(self, pane, fmt):
        return self.tmux('display-message', '-p', '-t', pane, fmt).strip()

    def agent(self, pane):
        try:
            info = self.agents.pane_agent(pane)
        except Exception:
            return None, None
        return info.get('agent'), info.get('agent_pid')

    def raw(self, pane):
        return self.tmux('capture-pane', '-p', '-e', '-t', pane)

    def history(self, pane):
        return capture_pane(pane)

    def age(self, pid):
        """s since pid started, or None when unreadable."""
        try:
            start = int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19])
            up = float(Path('/proc/uptime').read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None
        return up - start / os.sysconf('SC_CLK_TCK')

    def footer_tasks(self, raw):
        """The background tasks Claude's footer lists ('1 shell', ...), or ''."""
        return self.agents.background_tasks(self.agents.strip_ansi(raw))

    def blank(self, raw):
        return self.agents.claude_prompt_blank(self.agents.input_view(raw))

    def clear_input(self, pane):
        """tangentswarm #743: clear Claude's input box (the box may sit above the screen)."""
        return self.agents.ClaudeTui(pane).clear_input(offscreen=True)

    def blocking(self, raw):
        return self.agents.blocking_screen(self.agents.strip_ansi(raw), 'claude')

    def plain(self, raw):
        return self.agents.strip_ansi(raw)

    def cursor_line(self, pane):
        return logical_cursor_line(pane)

    def idle_shell_problem(self, pane, cwd):
        from . import registry, tmux
        return registry.shell_problem(pane, cwd, tmux.run_checked)

    def second_claude(self, cwd):
        """Why no Claude may start in worktree cwd (one runs there already), or None."""
        from . import workerprocs
        return workerprocs.refuse_second_claude(cwd)

    def type_checked(self, pane, line):
        from . import registry, tmux
        registry.type_launch_line(pane, line, tmux.run_checked)

    def procs(self):
        from . import livestate
        return livestate.procs()

    def alive(self, pid):
        try:
            stat = Path(f'/proc/{pid}/stat').read_text()
        except OSError:
            return False
        return stat.rsplit(')', 1)[1].split()[0] not in ('Z', 'X')

    def cwd_of(self, pid):
        try:
            return os.readlink(f'/proc/{pid}/cwd')
        except OSError:
            return ''

    def session_of(self, pid, cwd):
        """The session id of Claude pid: ~/.claude/sessions/<pid>.json, else the newest
        transcript of its cwd."""
        from . import slots
        try:
            sid = json.loads((slots.SESSIONS / f'{pid}.json').read_text()).get('sessionId')
        except (OSError, ValueError):
            sid = None
        return sid or slots.latest_session(cwd)

    def tell(self, pane, text):
        self.agents.tell_agent(pane, text, require_empty_prompt=True)

    def sleep(self, s):
        time.sleep(s)

    def now(self):
        return time.monotonic()


def split_children(table, root):
    """(MCP server pids, other pids) among the descendants of root."""
    from .registry import as_pid
    root = as_pid(root)  # tangentswarm #475: a str pid found no children in the int-keyed table
    kids = {}
    for pid, p in table.items():
        kids.setdefault(p['ppid'], []).append(pid)
    mcp, other = [], []

    def walk(p, in_mcp):
        for c in kids.get(p, []):
            q = table[c]
            toks = [os.path.basename(t) for t in (q.get('cmd') or '').split()[:3]]
            is_mcp = in_mcp or any(MCP_RE.search(t) for t in toks) or bool(MCP_RE.search(q.get('comm') or ''))
            (mcp if is_mcp else other).append(c)
            walk(c, is_mcp)
    walk(root, False)
    return mcp, other


TEST_SLOT_HOLD = 'a test-slot run in flight'
TEST_SLOT_RE = re.compile(r'(^|[\s/])test-slot(\s|$)|tangentswarm\.testslot\b')


def test_slot_runs(table, root):
    """The pids under root (in the process table) that run test-slot (tangentswarm #475)."""
    from .livestate import tree
    root = as_pid(root)
    return [q for q in tree(table, root)[1:]
            if TEST_SLOT_RE.search(table[q].get('cmd') or '') or (table[q].get('comm') or '') == 'test-slot']


def _same_repo(a, b):
    return bool(a) and bool(b) and str(a).lower() == str(b).lower()


def hold_reason(repo=None, pr=None, cwd=None, table=None, root=None):
    """tangentswarm #475: the one park rule of every park path (the watch, the Stop hook and
    close, the idle sweep, the flow's park). Why the worker must not be parked or get /exit
    now, or None:
      - its PR holds the Merging place with an open worker job (stagingplace.job_holder),
        found by repo and PR number, or by the repo and branch of its worktree cwd (a path,
        or a function that returns it);
      - table and root given: its Claude (root: the Claude pid or the pane's shell) still has
        a test-slot run in flight.
    Keys are repo-qualified: #864 of another repo is not the place's #864."""
    from . import stagingplace
    where = None  # tangentswarm #795: the PR in the place, then each Pre-Merge PR with a job
    for h in stagingplace.job_holders():
        mine = str(pr or '') == str(h['pr']) and _same_repo(repo, h['repo'])
        if not mine and cwd and h['branch']:
            if where is None:  # read only when the place waits on a job, and only once
                cwd = cwd() if callable(cwd) else cwd
                from . import sanity
                top = sanity.worktree_root(str(cwd)) if cwd else None
                where = sanity.git_info(top) if top else (None, None)
            r, b = where
            mine = b == h['branch'] and _same_repo(r, h['repo'])
        if mine:
            what = 'holds the Merging place' if h['where'] == 'place' else 'is in Pre-Merge'
            return f"its PR {h['repo']}#{h['pr']} {what} with an open worker job ({', '.join(h['jobs'])})"
    if table is not None and root:
        runs = test_slot_runs(table, root)
        if runs:
            return f"its Claude still has {TEST_SLOT_HOLD} (pid {runs[0]})"
    return None


INPUT_NOT_EMPTY = 'the input box is not empty (typed or pasted text, a menu or a dialog)'


def busy(ops, pane, pid, raw=None, table=None):
    """Why the Claude (pid) in pane must not be parked now, or None: its PR holds the Merging
    place with an open worker job (hold_reason, tangentswarm #475), a child process other than
    MCP servers (a tool, a test, a shell), work on screen, text in the input box, a dialog."""
    held = hold_reason(cwd=lambda: ops.cwd_of(pid))
    if held:
        return held
    table = ops.procs() if table is None else table
    _, other = split_children(table, pid)
    if other:
        names = ','.join(sorted({table[c].get('comm') or '?' for c in other}))[:80]
        return f"busy: {len(other)} child process(es) other than MCP servers ({names})"
    raw = ops.raw(pane) if raw is None else raw
    plain = ops.plain(raw)
    if 'esc to interrupt' in plain:
        return "busy: 'esc to interrupt' on screen"
    bg = ops.footer_tasks(raw)  # tangentswarm #307/#367: in-process tasks have no child process
    if bg:
        return f"busy: background tasks still listed ({bg})"
    if not ops.blank(raw):
        return INPUT_NOT_EMPTY
    if ops.blocking(raw):
        return 'a blocking screen (login, trust, update or a dialog)'
    tail = [l for l in plain.split('\n') if l.strip()][-14:]
    m = DIALOG_RE.search('\n'.join(tail))
    if m:
        return f"dialog text on screen: {m.group(0)!r}"
    return None


def _hash(text):
    return hashlib.sha256((text or '').encode('utf-8', 'replace')).hexdigest()


# -- tangentswarm #743: an unsubmitted coordinator paste in the input box ----------------------------

def stale_paste(ops, pane):
    """The text of an unsubmitted 'Coordinator:' message in the Claude input box of pane, or
    None. It reads the whole pane with its scrollback (ops.history), so it finds a box that a
    long paste pushed above the screen too. The box must be the last thing on the pane
    (agents.box_is_last: it ends at the lowest bar, and below it sits only Claude's footer, no
    glyph, menu option or dialog text): with a dialog below the box this is None (Codex on
    PR #747)."""
    from . import agents
    try:
        text = ops.history(pane)
    except Exception:
        return None
    span = agents.box_is_last(agents.input_view(text or ''), '❯', framed=True)
    if span is None:
        return None
    box = span[2].strip()
    return box if box.startswith(STALE_PASTE_PREFIX) else None


def save_cleared(text, pane, window, at=None):
    """Keep the text of a cleared paste in CLEARED_PASTES (atomic write). Returns the path."""
    at = at or utc_now()
    name = re.sub(r'[^A-Za-z0-9_.-]', '_', f"{at.replace(' ', 'T')}-{window or pane}-{pane}") + '.txt'
    CLEARED_PASTES.mkdir(parents=True, exist_ok=True)
    path = CLEARED_PASTES / name
    _write_atomic(path, f"# {at} pane {pane} window {window}\n{text}\n")
    return path


def clear_stale_paste(ops, pane, pid, window, paste, out=print):
    """tangentswarm #743: clear the unsubmitted coordinator paste (stale_paste) from the input
    box of the idle Claude pid in pane. Under the pane lock (a relay or a park holds it), the
    pane is read again right before the keys: the same paste, still the only reason the Claude
    is not idle, no blocking screen. The paste is saved and the clear is logged only after the
    prompt reads blank. Returns None when cleared, else why it was kept."""
    with hold(pane, timeout=0) as mine:
        if not mine:
            return 'a relay, a wake or a park holds the pane'
        raw = ops.raw(pane)
        why = busy(ops, pane, pid, raw)
        if why != INPUT_NOT_EMPTY:
            return why or 'the input box is empty now'
        if ops.blocking(raw):
            return 'a blocking screen (login, trust, update or a dialog)'
        if stale_paste(ops, pane) != paste:
            return 'the input box changed'
        try:
            ok = ops.clear_input(pane)
        except Exception as e:
            ok, err = False, f"{type(e).__name__}: {str(e)[:120]}"
        else:
            err = ''
        if not ok:
            note = f"a stale coordinator paste ({len(paste)} chars) could not be cleared {err}".strip()
            _event('stale-paste', actor=window, action='clear-failed', notes=[note, paste[:600]])
            return note
    try:
        where = str(save_cleared(paste, pane, window))
    except OSError as e:
        where = f"not saved ({type(e).__name__})"
    first = paste.split('\n', 1)[0][:160]
    _event('stale-paste', actor=window, action='cleared', notes=[f"saved: {where}", paste[:600]])
    out(f"cleared {pane} {window}: an unsubmitted coordinator paste ({len(paste)} chars, saved: {where}): {first}")
    return None


def _event(event, **kw):
    try:
        from . import eventdb
        eventdb.log_event(event, source='parking', **kw)
    except Exception:
        pass


def window_pr(window, repo, branch):
    """The PR number of a worker window named <code>-<PR>-<branch> (launcher.runnerfield_window,
    swarm-start-scoped), when <code> is repo's window code and the rest is branch ('/' as '-').
    Else None. tangentswarm #718: the park and resume rows name the PR, so the timeline of the
    status page sees the worker stop and start again."""
    if not window or not repo or not branch:
        return None
    try:
        from . import board
        code = board.window_code(repo)
    except Exception:
        return None
    m = re.fullmatch(re.escape(code or '') + r'-(\d+)-(.+)', window) if code else None
    return int(m.group(1)) if m and m.group(2) == branch.replace('/', '-') else None


def worker_pr(pr, repo, window):
    """The PR number of a worker: the recorded one, else the one of its window <code>-<PR>-..., also on a -vN
    copy, whose branch is not in the window name (window_pr needs the branch). Else None."""
    from . import board
    from .swarm_parking import parse_window_name
    if str(pr or '').lstrip('#').isdigit():
        return int(str(pr).lstrip('#'))
    got = parse_window_name(window)
    try:
        return got[1] if got and got[0] == board.window_code(repo) else None
    except Exception:
        return None


def event_pr(pr, repo, branch, window):
    """The PR of a park or resume row: the given one, else the one of its window (window_pr)."""
    return int(pr) if str(pr or '').isdigit() else window_pr(window, repo, branch)


def _resume_lock(window):
    """The window's resume lock of swarm_parking (a context manager that yields False when
    another resume holds it), or a stand-in that always yields True when it is missing."""
    try:
        from . import slots
        sp = slots.parking()
        return sp.flocked(sp.resume_lock(window), blocking=False)
    except Exception:
        return contextlib.nullcontext(True)


# -- the last screen (tangentswarm #367) ----------------------------------------------------------

TICKET_RE = re.compile(r'\bissue #(\d+)')


def ticket_of(window, briefs=None):
    """The ticket (issue number) of a worker window, from the first line of its brief
    (BRIEF_DIR/<window>.md: '# <repo> PR #<pr> / <repo> issue #<n>: ...'), or ''."""
    if not window:
        return ''
    if briefs is None:
        from . import brief
        briefs = brief.BRIEF_DIR
    try:
        with open(Path(briefs) / f'{window}.md') as f:
            first = f.readline()
    except OSError:
        return ''
    m = TICKET_RE.search(first)
    return m.group(1) if m else ''


def _write_atomic(path, text):
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(text)
    os.replace(tmp, path)


def _iso(at):
    """'2026-12-07 23:20:27 UTC' -> '2026-12-07T23:20:27+00:00'."""
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.strptime(at, '%Y-%m-%d %H:%M:%S UTC'))
    except ValueError:
        return at


def save_screen(text, rec, at=None, root=None):
    """Store the pane text (with its colors) of a Claude that is about to be parked as
    <key>.ansi, and its record next to it as <key>.meta (key=value lines: window, pane,
    worktree, session, parked, and ticket, pr, repo, branch, note, resume): the format the
    status page reads (tangentswarm #368; it lists the .meta files, written last and
    atomically). key: <window>-<YYYYmmdd-HHMMSS>. Returns the path
    of the screen file. Raises ValueError when there is no text: a park must not go on
    without its screen."""
    if not (text or '').strip():
        raise ValueError('the pane capture is empty')
    root = Path(root or SCREENS)
    root.mkdir(parents=True, exist_ok=True)
    at = at or utc_now()
    sid = rec.get('session') or ''
    d = re.sub(r'[^0-9]', '', at)[:14]
    key = re.sub(r'[^A-Za-z0-9_.-]', '_', f"{rec.get('window') or 'pane'}-{d[:8]}-{d[8:]}")[:180]
    n, base = 1, key
    while True:  # claim the name (exclusive create): never overwrite a screen, even in a race
        screen = root / f'{key}.ansi'
        try:
            with open(screen, 'x') as f:
                f.write(text)
            break
        except FileExistsError:
            n += 1
            key = f'{base}.{n}'
    meta = [('window', rec.get('window')), ('pane', rec.get('pane')), ('worktree', rec.get('cwd')),
            ('session', sid), ('parked', _iso(at)), ('ticket', rec.get('ticket')), ('pr', rec.get('pr')),
            ('repo', rec.get('repo')), ('branch', rec.get('branch')), ('note', rec.get('note')),
            ('resume', resume_line(sid) if sid else '')]
    _write_atomic(root / f'{key}.meta', ''.join(f'{k}={_cell(v)}\n' for k, v in meta))
    return str(screen)


def read_meta(path):
    """The key=value record of a saved screen (<key>.meta) as a dict."""
    out = {}
    for line in Path(path).read_text().splitlines():
        k, sep, v = line.partition('=')
        if sep:
            out[k.strip()] = v.strip()
    return out


def capture_pane(pane):
    """The whole pane with its colors: the scrollback and the screen (tangentswarm #367:
    tmux capture-pane -e -p -S -). '' when tmux fails."""
    r = subprocess.run(['tmux', 'capture-pane', '-e', '-p', '-S', '-', '-t', pane], capture_output=True,
                       text=True, timeout=30)
    return r.stdout if r.returncode == 0 else ''


def save_for(c, note='', history=None):
    """Save the last screen of the Claude c ({pane, session, cwd or worktree, window, branch,
    pr}) before another close path sends it /exit (agent_report.exit_idle, slots._park:
    tangentswarm #367, every closed worker keeps its screen). Returns (path, None) or (None, why)."""
    cwd = c.get('cwd') or c.get('worktree') or ''
    window = c.get('window') or ''
    rec = dict(session=c.get('session') or '', pane=c.get('pane') or '', window=window, cwd=cwd,
               branch=c.get('branch') or '', repo=c.get('repo') or _repo_of(cwd), pr=str(c.get('pr') or ''),
               ticket=ticket_of(window), note=note)
    return capture_for_park(history or capture_pane, rec['pane'], rec)


def capture_for_park(history, pane, rec, at=None):
    """history(pane) -> the pane text; save it for rec (save_screen). Returns (path, None), or
    (None, why) when it could not be read or saved."""
    try:
        return save_screen(history(pane), rec, at=at), None
    except Exception as e:
        return None, f"the last screen was not saved ({type(e).__name__}: {str(e)[:120]})"


# -- park ------------------------------------------------------------------------------------

def park(pane, repo='', pr='', why='', ops=None, wait=0, settle=None, path=None, keep=None, lock=None):
    """Park the Claude of pane. Waits up to `wait` s for it to be idle, then the screen must
    stay the same for `settle` s. keep(): a reason to stop waiting and keep it running (work
    came back), or None. Returns (ok, note)."""
    ops = ops or Ops()
    settle = SETTLE if settle is None else settle
    end = ops.now() + wait
    while True:
        agent, pid = ops.agent(pane)
        pid = as_pid(pid)
        if agent != 'claude' or not pid:
            if not agent and find(pane=pane, path=path):
                return True, f"{pane}: already parked"
            return False, f"{pane}: no Claude runs in the foreground ({agent or 'none'})"
        stop = keep() if keep else None
        if stop:
            return False, f"{pane}: not parked: {stop}"
        held = hold_reason(repo, pr, cwd=lambda: ops.cwd_of(pid))
        if held:  # tangentswarm #475: it must keep running; on the /exit menu: 'Stay' (Esc)
            on = exitmenu.on_menu(ops.plain(ops.raw(pane)))
            return False, f"{pane}: not parked: {held}; " + (stay(ops, pane) if on else 'it keeps running')
        raw = ops.raw(pane)
        if exitmenu.on_menu(ops.plain(raw)):  # tangentswarm #366: Claude's /exit menu
            done, why_not = _menu_park(ops, pane, pid, raw, repo, pr, why, path, lock, keep, settle)
            if done is not None:
                return done
            if NOT_IN_TABLE in why_not and ops.alive(pid):  # tangentswarm #475: a bug, not a wait
                pid_bug(ops, pane, pid, repo, pr)
                return False, f"{pane}: not parked: {why_not} (a swarm bug: the owner was told once)"
            if TEST_SLOT_HOLD in why_not:  # Codex on PR #481: it must keep running: 'Stay' (Esc)
                return False, f"{pane}: not parked: {why_not}; " + stay(ops, pane)

            if ops.now() >= end:
                return False, f"{pane}: not parked: {why_not}"
            ops.sleep(POLL)
            continue
        why_not = busy(ops, pane, pid, raw)
        if why_not is None and settle:
            ops.sleep(settle)
            raw2 = ops.raw(pane)
            why_not = busy(ops, pane, pid, raw2) or (
                'the screen changed while it settled' if _hash(ops.plain(raw)) != _hash(ops.plain(raw2)) else None)
        if why_not is None:
            stop = keep() if keep else None
            if stop:
                return False, f"{pane}: not parked: {stop}"
            done = _exit(ops, pane, pid, repo, pr, why, path, lock, keep)
            if done is not None:
                return done
            why_not = 'a relay or a wake holds the pane, or it became busy'
        if ops.now() >= end:
            return False, f"{pane}: not parked: {why_not}"
        ops.sleep(POLL)


def stay(ops, pane):
    """tangentswarm #475: leave Claude's /exit menu with Esc ('Stay'), so the Claude keeps
    running and reads its finished background work (platform #864: Esc at 3:47 PM let the
    worker read its test run after 15 hours on the menu). The screen is read again right
    before the key. Returns a note."""
    if not exitmenu.on_menu(ops.plain(ops.raw(pane))):
        return "it left the /exit menu already"
    ops.tmux('send-keys', '-t', pane, 'Escape')
    return "pressed Esc on Claude's /exit menu (Stay), so it keeps running"


def pid_bug(ops, pane, pid, repo='', pr=''):
    """tangentswarm #475: the Claude pid of pane is alive, but it is not in the process table
    (platform #864: a str pid against the int-keyed table; the park retried every 5 s for 15
    hours). That is a swarm bug, not a wait: one alert per pane and pid, and an event row."""
    text = (f"A swarm bug: the park of tmux pane {pane} (Claude pid {pid}{f', {repo}#{pr}' if pr else ''}) "
            f"sees a live Claude that {NOT_IN_TABLE}, so it cannot answer Claude's /exit menu. "
            "The park stops retrying. Answer the menu by hand, and fix the process table lookup.")
    _event('park-pid-bug', pr=int(pr) if str(pr or '').isdigit() else None, repo=repo or None, actor=pane,
           notes=[text[:600]])
    try:
        from . import alerts
        alerts.alert(text, f"park-pid-bug:{pane}:{pid}", pr=int(pr) if str(pr or '').isdigit() else None)
    except Exception:  # an alert never stops the park
        pass


def menu_problem(ops, pane, pid, raw=None, table=None):
    """tangentswarm #366: why the /exit menu of pane must not be answered now, or None: the
    screen is not the menu any more, the menu has no 'Exit and stop tasks' line, or Claude
    still runs work that is not a watcher while its worktree is dirty or not pushed
    (exitmenu.problem; tangentswarm #406), or its PR holds the Merging place with an open
    worker job (hold_reason, tangentswarm #475: the worker must keep running)."""
    raw = ops.raw(pane) if raw is None else raw
    if not exitmenu.on_menu(ops.plain(raw)):
        return "it left Claude's /exit menu"
    if not exitmenu.keys(ops.plain(raw)):
        return f"no '{exitmenu.EXIT_OPTION}' line on Claude's /exit menu"
    table = ops.procs() if table is None else table
    held = hold_reason(cwd=lambda: ops.cwd_of(pid), table=table, root=pid)  # Codex on PR #481: test-slot too
    if held:
        return f"on Claude's /exit menu: {held}"
    why = exitmenu.problem(table, pid, cwd=ops.cwd_of(pid) if exitmenu.work(table, pid) else None)
    return f"on Claude's /exit menu: {why}" if why else None


def _menu_park(ops, pane, pid, raw, repo, pr, why, path, lock, keep, settle):
    """(result or None, why not) for a Claude on the /exit menu: it must still be on the menu
    with only watchers after settle s (the menu text may count time, so the screen need not
    stay the same), then _exit answers the menu instead of typing /exit."""
    why_not = menu_problem(ops, pane, pid, raw)
    if why_not is None and settle:
        ops.sleep(settle)
        why_not = menu_problem(ops, pane, pid)
    if why_not is not None:
        return None, why_not
    stop = keep() if keep else None
    if stop:
        return (False, f"{pane}: not parked: {stop}"), stop
    done = _exit(ops, pane, pid, repo, pr, why, path, lock, keep, menu=True)
    return done, 'a relay or a wake holds the pane, or it left the /exit menu'


def _exit(ops, pane, pid, repo, pr, why, path, lock=None, keep=None, menu=False):
    """Record, /exit, a bash back, the resume hint printed; under the pane lock (hold) and the
    window's resume lock. None: the lock is busy or the Claude became busy (park waits on)."""
    with hold(pane, timeout=0) as mine:
        if not mine or (menu_problem(ops, pane, pid) if menu else busy(ops, pane, pid)):
            return None
        stop = keep() if keep else None
        if stop:
            return False, f"{pane}: not parked: {stop}"
        return _exit_locked(ops, pane, pid, repo, pr, why, path, lock, menu)


def exit_refused(note):
    """tangentswarm #335: True when the /exit send was refused before it typed anything: the
    prompt never became empty (AgentNotReady) or a blocking screen shows (AgentBlocked). A
    SubmitError after /exit was typed is not a refusal: the process tells the outcome."""
    s = str(note or '')
    return 'never reached an empty prompt' in s or 'agent is on the ' in s


def _send_exit(ops, pane, pid, menu):
    """Type /exit, or (menu) answer Claude's /exit menu with 'Exit and stop tasks'. The menu is
    read again right before each key (tangentswarm #366). Returns a note: '' when sent; a note
    that starts with 'menu not answered' only when no key was sent. Once a key was sent, the
    caller judges the outcome by the Claude process alone (Codex on PR #393: the digit may
    already have ended Claude, or the menu may close while Claude shuts down)."""
    if not menu:
        try:
            ops.tell(pane, '/exit')
        except Exception as e:  # the input box can vanish as Claude exits: judge by the process
            return str(e).splitlines()[0][:120] if str(e) else type(e).__name__
        return ''
    key, why = _menu_key(ops, pane, pid)
    if why:
        return f"menu not answered: {why}"
    if key != 'Enter':  # a digit may only move the menu cursor: confirm once it is on the line
        ops.sleep(1)
        if ops.alive(pid):
            key, why = _menu_key(ops, pane, pid, only='Enter')
            if why:  # Codex on PR #393: no Enter now, but the digit was sent: judge by the process
                return f"(no confirming Enter: {why})"
    return ''


def _menu_key(ops, pane, pid, only=None):
    """Send one menu key, after the full check (menu_problem: the screen and the process table,
    read now). Every key that answers the menu goes through here (Codex on PR #393: the
    confirming Enter once skipped the process check). only: send only this key, else none.
    Returns (key sent or None, why not or None)."""
    raw = ops.raw(pane)
    why = menu_problem(ops, pane, pid, raw)
    if why:
        return None, why
    key = exitmenu.keys(ops.plain(raw))
    if only and key != only:
        return None, None
    ops.tmux('send-keys', '-t', pane, key)
    return key, None


def _exit_locked(ops, pane, pid, repo, pr, why, path, lock=None, menu=False):
    window = ops.show(pane, '#{window_name}')
    with (lock or _resume_lock)(window) as got:
        if not got:
            return False, f"{pane}: not parked: a resume of {window} is running"
        cwd = ops.cwd_of(pid)
        sid = ops.session_of(pid, cwd)
        if not sid:
            return False, f"{pane}: not parked: no session id for {cwd}"
        from . import sanity
        root = sanity.worktree_root(cwd) or cwd
        repo_, branch = sanity.git_info(root) if root else (None, None)
        rec = dict(session=sid, pane=pane, window=window, cwd=root, branch=branch or '',
                   repo=repo or _repo_of(root) or repo_ or '', pr=str(pr or ''), note=why,
                   ticket=ticket_of(window))
        if menu:  # tangentswarm #406: the note (and the park event) names what the answer stops
            stopped = ', '.join(exitmenu.background(ops.procs(), pid))[:160] or 'nothing'
            rec['note'] = (f"{why}; answered Claude's /exit menu ({exitmenu.EXIT_OPTION}); "
                           f"stopped: {stopped}").strip('; ')
        at = utc_now()
        # tangentswarm #367: the last screen first; no screen, no park (nothing is recorded)
        rec['screen'], bad = capture_for_park(ops.history, pane, rec, at=at)
        if bad:
            return False, f"{pane}: not parked: {bad}"
        top = str(pid) == ops.show(pane, '#{pane_pid}')
        if top:  # the pane would close with Claude: keep it, a bash comes back below
            ops.tmux('set-option', '-p', '-t', pane, 'remain-on-exit', 'on')
        append('park', path=path, at=at, **rec)  # first: the resume needs it even if the /exit fails
        note = _send_exit(ops, pane, pid, menu)
        if note.startswith('menu not answered'):  # no key was sent: Claude runs on as it was
            append('live', path=path, **_carry(rec, note=note))
            return False, f"{pane}: not parked: {note}"
        # tangentswarm #335: the prompt was not empty (or a blocking screen), so /exit never went in
        refused = not menu and exit_refused(note)
        # tangentswarm #828: a refused /exit typed nothing, so Claude does not end: no wait
        # under the window's resume lock, which a queued revive needs
        end = ops.now() + (0 if refused else EXIT_WAIT)
        while ops.alive(pid) and ops.now() < end:
            ops.sleep(1)
        if ops.alive(pid):
            what = f"answered the /exit menu ({exitmenu.EXIT_OPTION})" if menu else 'sent /exit'
            append('live', path=path, **_carry(rec, note=f'{what} did not end it {note}'.strip()))
            if refused:
                return False, (f"{pane}: not parked: /exit was not sent: its prompt is not empty ({note}); "
                               f"Claude pid {pid} still runs")
            return False, f"{pane}: {what}, but Claude pid {pid} still runs after {EXIT_WAIT:.0f}s {note}".rstrip()
        if ops.show(pane, '#{pane_dead}') == '1':
            ops.tmux('respawn-pane', '-t', pane, '-c', root, 'bash -l')  # no -k: nothing is killed
        for _ in range(10):
            if ops.show(pane, '#{pane_current_command}') in SHELLS:
                break
            ops.sleep(1)
        shown = None
        if ops.show(pane, '#{pane_current_command}') in SHELLS:
            shown = show_hint(ops, pane, root, sid)
    _event('park', pr=event_pr(pr, rec['repo'], rec['branch'], window), repo=rec['repo'] or None, actor=window,
           notes=[f"session {sid}; screen {rec['screen']}; {rec['note']}".strip('; ')])
    from . import p6merge  # tangentswarm #282: the slot is free now; swarm-promoted pulls soon
    p6merge.request_pull(f"{window} parked")
    return True, (f"{pane} ({window}) parked: session {sid} recorded; "
                  + (shown or 'no bash prompt to print the resume hint at'))


def hint_command(sid):
    """The command that prints the resume hint (tangentswarm #244). The leading space keeps it
    out of a bash history that ignores space-led lines. Its output, not unsent input, holds
    'claude --resume <sid>', so the input line is empty again once it ran."""
    return f" echo '# parked; to resume: {resume_line(sid)}'"


def show_hint(ops, pane, cwd, sid):
    """Print the resume hint in the pane's bash, and leave its input line empty (tangentswarm
    #244: an unsent 'claude --resume' line made swarm-resume refuse the window). Uses the same
    checks as swarm-resume (Codex on PR #353: a suffix check took 'echo x #' for a prompt):
    registry.shell_problem must pass (the exact recorded prompt, cursor at its end, nothing
    below), and registry.type_launch_line presses Enter only when the line reads back as
    exactly that prompt plus the command. When the read-back fails, only the keys it typed
    are taken back. Returns the note."""
    why = ops.idle_shell_problem(pane, cwd)
    if why:
        return f"resume hint not printed: not an idle shell ({why})"
    cmd = hint_command(sid)
    try:
        ops.type_checked(pane, cmd)
    except Exception as e:
        ops.tmux('send-keys', '-t', pane, '-N', str(len(cmd)), 'BSpace')  # only the keys we typed
        return f"resume hint not printed: {str(e)[:160]}"
    return f"'{resume_line(sid)}' printed at the bash prompt"


# -- wake ------------------------------------------------------------------------------------

def logical_cursor_line(pane, run=None, registry=None):
    """The whole logical line at the cursor (Codex on PR #262: a prompt plus the resume line
    can wrap across rows), read the way registry.shell_problem reads it; '' when unreadable."""
    if registry is None:
        from . import registry
    if run is None:
        from . import tmux
        run = tmux.run_checked
    try:
        st = registry.shell_state(pane, run)
        line, _ = registry._cursor_line(run, st, need=len(resume_line('x' * 36)) + 400)
    except Exception:
        return ''
    return line or ''


def clear_typed(ops, pane, sid=None):
    """Clear the typed resume line at the bash prompt (C-u), only when the cursor line ends in
    exactly a resume line (of sid, when given). Returns True when it was cleared."""
    m = TYPED_RE.search(ops.cursor_line(pane).rstrip())
    if not m or (sid and m.group(1) != sid):
        return False
    ops.tmux('send-keys', '-t', pane, 'C-u')
    return True


def admit(sp, host):
    """Why a resume must wait, or None (Codex on PR #262: the same admission as slots._revive):
    the global Claude cap (slots.claude_load, MAX_CLAUDES) and the worker slice headroom."""
    from . import slots
    load = slots.claude_load()
    if load >= slots.MAX_CLAUDES:
        return f"{load} Claudes run or start (cap {slots.MAX_CLAUDES})"
    room = sp.headroom(host)
    if room is not None and room < sp.RESUME_MIN_MB * sp.MB:
        return f"{room // sp.MB} MB headroom under {sp.SLICE} (needs {sp.RESUME_MIN_MB} MB)"
    return None


@contextlib.contextmanager
def p6_slot(rec, lock_wait=WAKE_LOCK_WAIT, cap_fn=None):
    """tangentswarm #285: a resume of a Project 6 worker starts a live worker, so it takes the
    worker cap lock (p6cap.slot) across the check and the resume, like a launch. Yields why it
    is held, or None. A worktree of another repo yields None with no lock. tangentswarm #955: the
    resume is claimed (startgate, by its worktree) until the end of the block; the caller calls
    startgate.started when Claude runs."""
    from . import p6cap, startgate
    if not p6cap.is_p6(rec.get('repo') or _repo_of(rec.get('cwd'))):
        yield None
        return
    with p6cap.slot(timeout=lock_wait) as got:
        # tangentswarm #317: cap_fn only adds a hold; the gate (cap, memory, load) always runs
        if not got:
            yield "another worker start holds the Project 6 cap lock"
            return
        k = str(rec.get('cwd'))
        try:
            yield (cap_fn and cap_fn()) or p6cap.full(claim=k)
        finally:
            startgate.release(k)


def pane_gone(ops, pane):
    """True only when tmux lists its panes and pane is not one of them (tangentswarm #408: for
    a gone pane id, display-message prints empty fields with exit 0, so shell_state failed
    with "bad window_panes ''"). An empty or failed list is not proof: False."""
    ids = (ops.tmux('list-panes', '-a', '-F', '#{pane_id}') or '').split()
    return bool(ids) and pane not in ids


def wake(pane, ops=None, sp=None, host=None, path=None, legacy=None, lock_wait=WAKE_LOCK_WAIT, admit_fn=None,
         cap_fn=None):
    """Resume the parked Claude of pane and wait for its empty prompt. (ok, note): ok is True
    when Claude runs there now (it already ran, or it was resumed). Under the pane lock (hold):
    a park that is closing the Claude ends first (Codex on PR #262). A resume over the Claude
    cap or the slice memory is held, and so is one over the Project 6 worker cap (p6cap,
    tangentswarm #285): the session stays parked."""
    ops = ops or Ops()
    with hold(pane, timeout=lock_wait) as got:
        if not got:
            return False, f"{pane}: a park or another wake held the pane for {lock_wait}s"
        return _wake(pane, ops, sp, host, path, legacy, lock_wait, admit_fn, cap_fn)


def _wake(pane, ops, sp, host, path, legacy, lock_wait, admit_fn, cap_fn=None):
    agent, _ = ops.agent(pane)
    if agent == 'claude':
        return True, f"{pane}: Claude runs"
    if agent:
        return False, f"{pane}: runs {agent}, not Claude"
    rec = find(pane=pane, path=path, legacy=legacy)
    if not rec:
        return False, f"{pane}: no Claude runs and it has no parked record"
    if not resumable(rec):
        return False, f"{pane}: the parked session {rec['session']} cannot be resumed (worktree or transcript gone)"
    from . import cloudworkers, slots
    repo, branch = rec.get('repo') or _repo_of(rec.get('cwd')), rec.get('branch')
    pr = worker_pr(rec.get('pr'), repo, rec.get('window'))

    def cloud():  # tangentswarm #1030, #1062: never two workers on one branch
        return cloudworkers.blocks_wake(repo, branch, pr) if repo and branch else None
    why = cloud()
    if why:
        return False, f"{pane}: {why}"
    sp = sp or slots.parking()
    host = host or slots.make_host(sp)
    window = ops.show(pane, '#{window_name}') or rec['window']
    with sp.flocked(sp.resume_lock(window), timeout=lock_wait) as got:
        if not got:
            return False, f"{pane}: another resume of {window} held the lock for {lock_wait}s"
        agent, _ = ops.agent(pane)
        if agent == 'claude':  # another wake resumed it while this one waited
            return True, f"{pane}: Claude runs"
        held = (admit_fn or admit)(sp, host)
        if held:
            return False, f"{pane}: held: {held}; the session stays parked"
        with p6_slot(rec, lock_wait, cap_fn) as held:  # tangentswarm #285: the Project 6 worker cap
            if held:
                return False, f"{pane}: held: {held}; the session stays parked"
            why = cloud()  # read again before the launch and a new window: the waits can take minutes
            if why:
                return False, f"{pane}: {why}"
            at = pane
            if pane_gone(ops, pane):
                # tangentswarm #408: the parked pane is gone (tmux gave empty fields for it:
                # "bad window_panes ''"), so no idle shell can take the resume line there.
                # Fall back to a fresh shell window in the worktree, never a second Claude in it.
                second = ops.second_claude(rec['cwd'])
                if second:
                    return False, f"{pane}: the pane is gone and {second}"
                try:
                    at, _ = sp.shell_for(host, window, rec['cwd'], None)
                except sp.Refused as e:
                    return False, f"{pane}: the pane is gone; no new shell window: {e}"
            else:
                clear_typed(ops, pane, rec['session'])
                why = host.shell_problem(pane, rec['cwd'])
                if why:
                    return False, f"{pane}: not an idle shell in {rec['cwd']} ({why})"
            argv, unit = sp.scoped_command(window, resume=False)
            sp.pretrust(rec['cwd'])  # tangentswarm #549: before the launch line
            host.type_line(at, sp.launch_line(argv + ['--resume', rec['session']]))
            ok, why = sp.wait_ready(host, at, unit)
            if not ok:
                return False, f"{at}: resume failed: {why}"
            from . import startgate
            startgate.started(str(rec['cwd']))
        append('live', path=path, **_carry(rec, pane=at, window=window, note='resumed'))
    _event('resume', pr=event_pr(rec.get('pr'), rec.get('repo'), rec.get('branch'), rec.get('window') or window),
           repo=rec.get('repo') or None,
           actor=window, notes=[f"session {rec['session']}"])
    return True, f"{pane}: resumed session {rec['session']} in {window}" + (f" (new pane {at})" if at != pane else '')


def wake_if_parked(target, ops=None, wake_fn=None):
    """Resume the parked Claude of target's pane. Returns the wake note, or None when there
    was nothing to wake. Never raises: tell_agent then refuses a pane that still runs a shell."""
    ops = ops or Ops()
    try:
        info = ops.agents.pane_agent(target)
    except Exception:
        return None
    pane = info.get('pane_id')
    if info.get('agent') or not pane or not find(pane=pane):
        return None
    try:
        return (wake_fn or wake)(pane, ops=ops)[1]
    except Exception as e:
        return f"{pane}: the wake failed: {type(e).__name__}: {str(e)[:160]}"


def tell_target(target, send, ops=None, wake_fn=None, note=None):
    """Before tell_agent types into target (the MCP tool, swarm -c tell-agent): under the
    pane's lock, resume a parked Claude, then send(). note(text): the wake note, if any."""
    ops = ops or Ops()
    try:
        pane = ops.agents.pane_agent(target).get('pane_id')
    except Exception:
        pane = None
    with hold(pane):
        said = wake_if_parked(target, ops=ops, wake_fn=wake_fn)
        if said and note:
            note(said)
        return send()


def clear_typed_on(host, pane, line=None):
    """clear_typed through a swarm_parking Host (its tmux runner and registry): for
    swarm-revive. Reads the whole logical line (a wrapped prompt, Codex on PR #262)."""
    run = getattr(host, 'tmux_run', None)
    if line is None:
        line = logical_cursor_line(pane, run, getattr(host, 'registry', None)) if run else ''
    if not TYPED_RE.search((line or '').rstrip()):
        return False
    host.run('tmux', 'send-keys', '-t', pane, 'C-u', check=False)
    return True



# -- the spool op 'park' (swarm-webhook queues it; swarm-promoted runs it) --------------------

def execute(req, find_worker=None, park_fn=None, wake_fn=None, path=None, intent_path=None, tell=None):
    """{op: 'park', mode: 'park'|'wake', repo, pr, branch}: park the PR's Claude, or resume it.
    A park waits for idle and stops when the intent turns to 'wake' (work came back).
    tangentswarm #335: a park that fails because the prompt is not empty (or a blocking
    screen) is logged and told to the coordinator (tell: tell_coordinator, for tests)."""
    from . import slots
    repo, n, branch = req.get('repo') or '', req.get('pr'), req.get('branch') or ''
    if req.get('mode') == 'wake':
        c, _ = (find_worker or slots.p6_worker)(repo, branch)
        if c:  # a park that is closing this Claude ends first (Codex on PR #262)
            with hold(c['pane']):
                pass
        rec = find_of_pr(repo=repo, branch=branch, path=path)  # #168: a -vN copy too
        if not rec:  # tangentswarm #592: no park row; the transcript of its worktree gives the session
            rec = adopt_safe(repo, branch, path=path)
        if not rec:
            from . import tslaunch
            h = tslaunch.held_pr(repo, n) if repo and str(n or '').isdigit() else None
            if h:  # tangentswarm #388: a held first start has no session; the held launch starts it
                return {'ok': True, 'note': f"{repo}#{n}: no session to wake: its first start is held "
                                            f"({h.get('why')}); the held launch starts it"}
            return {'ok': True, 'note': f"{repo}#{n}: nothing parked on branch {branch}"}
        from . import cloudworkers
        why = cloudworkers.blocks_wake(repo, branch, n)
        if why and cloudworkers.UNREAD not in why:  # tangentswarm #1030: the cloud worker gets the relays
            return {'ok': True, 'note': f"nothing to wake: {why}"}
        ok, note = (False, why) if why else (wake_fn or wake)(rec['pane'])
        if not ok and (is_held(note) or cloudworkers.UNREAD in note):
            # Codex on PR #262: kept, and retried when capacity frees (#1062: or when the labels can be read)
            hold_wake(repo, n, branch, why=note)
            return {'ok': True, 'note': f"{note}; the wake is kept and retried (retry_held)"}
        return {'ok': ok, 'note': note} if ok else {'ok': False, 'error': note}
    if intent(repo, n, intent_path) == 'wake':
        return {'ok': True, 'note': f"{repo}#{n}: work came back before the park: not parked"}
    c, why = (find_worker or slots.p6_worker)(repo, branch)
    if c is None:
        return {'ok': True, 'note': f"{repo}#{n}: nothing to park ({why})"}

    def keep():
        return 'work came back (wake)' if intent(repo, n, intent_path) == 'wake' else None
    ok, note = (park_fn or park)(c['pane'], repo=repo, pr=n, why=req.get('why') or 'its card left In Progress',
                                 wait=PARK_WAIT, keep=keep)
    if not ok and (not_ready(note) or blocked(note)):  # tangentswarm #335: say so, once per head
        reason = (f"The park of the worker of {repo}#{n} failed: {note}. Its Claude still runs in "
                  f"{c['pane']}, and Codex relays to it wait until its prompt is empty. Please look at the pane.")
        told, said = (tell or tell_coordinator)(repo, n, 'park-not-ready', reason)
        _event('park-failed', pr=int(n), repo=repo or None, actor=c['pane'], notes=[reason[:600], said[:200]])
        return {'ok': True, 'note': f"{note}; {said}", 'parked': False, 'told': told}
    return {'ok': True, 'note': note, 'parked': ok}


# -- the backup: park idle Claudes on a timer (no AI) ---------------------------------------------

def _excludes(path=None):
    try:
        lines = (path or EXCLUDE).read_text().splitlines()
    except OSError:
        return []
    return [s for s in (l.split('#', 1)[0].strip() for l in lines) if s]


def _never(p, cwd, table, pid, pats):
    if any(fnmatch.fnmatch(p['session'], g) for g in NEVER_SESSIONS):
        return f"session {p['session']} is never parked"
    if cwd and any(fnmatch.fnmatch(cwd, g) for g in NEVER_CWDS):
        return f"{cwd} is never parked"
    chain, q = set(), pid
    while q in table and q not in chain:
        chain.add(q)
        q = table[q]['ppid']
    from . import livestate
    hit = NEVER_PIDS & (chain | set(livestate.tree(table, pid)))
    if hit:
        return f"protected pid {sorted(hit)[0]}"
    for pat in pats:
        if pat in (p['pane'], p['window'], p['session']) or fnmatch.fnmatch(p['window'], pat) \
                or fnmatch.fnmatch(p['session'], pat) or (cwd and fnmatch.fnmatch(cwd, pat)):
            return f"excluded by {pat!r}"
    return None


def list_panes(ops):
    fmt = '\t'.join(['#{session_name}', '#{window_name}', '#{pane_id}', '#{pane_dead}', '#{window_panes}',
                     '#{window_activity}'])
    out = []
    for line in ops.tmux('list-panes', '-a', '-F', fmt).splitlines():
        c = line.split('\t')
        if len(c) == 6:
            out.append(dict(session=c[0], window=c[1], pane=c[2], dead=c[3] not in ('', '0'),
                            panes=int(c[4] or 1), activity=int(c[5] or 0)))
    return out


def _tree_ticks(table, pid):
    from . import livestate
    return sum(table[p].get('ticks', 0) for p in livestate.tree(table, pid) if p in table)


def idle_pass(ops=None, dry=False, min_idle=MIN_IDLE, out=print, state_path=None, now=None, park_fn=None,
              sample=SAMPLE, hz=None, excludes=None, alert=None, workers_only=False, settle=None,
              min_age=MIN_AGE, keep_out=None, park_why=None, menu_alerts=True):
    """The backup: park every Claude in the agents session that is idle by all of these: no
    child process other than MCP servers, CPU near zero (over a short sample, and since the
    last pass), the pane text unchanged for min_idle s, an empty input box, no dialog or
    spinner. A Claude on the /exit menu (tangentswarm #366) is parked once the menu stayed
    exitmenu.MENU_WAIT s and it runs only watchers or its worktree is clean and pushed; one on it for exitmenu.ALERT_AFTER s or
    more is told to the board owner (alert: stall.send's form), once per spell. Returns the
    parked panes. One pass at a time (the state file's lock).

    The pass also needs the Claude to have started min_age s ago or more. workers_only (the
    fast pass, tangentswarm #367): only a Claude in a worker worktree of a swarm repo
    (_repo_of). keep_out: where the 'keep' lines go (default out). settle: the park's settle.
    menu_alerts: False skips the /exit-menu alert (the backup pass sends it)."""
    state_path = state_path or IDLE_STATE
    with _locked(state_path):
        return _idle_pass(ops, dry, min_idle, out, state_path, now, park_fn, sample, hz, excludes, alert,
                          workers_only, settle, min_age, keep_out, park_why, menu_alerts)


def _menu_alert(ops, p, pid, since, why, now, alert):
    """Tell the board owner that pane p sits on the /exit menu. True when it was delivered."""
    from . import sanity
    cwd = ops.cwd_of(pid)
    root = sanity.worktree_root(cwd) if cwd else None
    repo, branch = sanity.git_info(root) if root else (None, None)
    where = ' '.join(x for x in (repo or '', branch or root or cwd or '') if x)
    text = exitmenu.alert_text(p['pane'], p['window'], where, int(now - since) // 60, why)
    if alert is None:
        from . import stall
        alert = stall.send
    try:
        ok, note = alert(text, f"exit-menu:{p['pane']}:{pid}@{int(since)}", pr=None, now=now, kind='exit-menu')
    except Exception as e:
        ok, note = False, f"{type(e).__name__}: {str(e)[:160]}"
    _event('exit-menu', actor=p['window'], notes=[text[:600]], action='alerted' if ok else 'alert-failed')
    return bool(ok), note


def _idle_pass(ops, dry, min_idle, out, state_path, now, park_fn, sample, hz, excludes, alert,
               workers_only=False, settle=None, min_age=MIN_AGE, keep_out=None, park_why=None, menu_alerts=True):
    ops = ops or Ops()
    keep_out = out if keep_out is None else keep_out
    now = time.time() if now is None else now
    hz = hz or os.sysconf('SC_CLK_TCK')
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    pats = _excludes() if excludes is None else excludes
    table = ops.procs()
    cands, cwd_of = [], {}
    from .agents import Listing
    look = Listing()  # tangentswarm #967: one ps for this look at all panes; park reads again
    for p in list_panes(ops):
        if p['dead'] or p['session'] != SESSION or p['panes'] != 1:
            continue
        with look:
            agent, pid = ops.agent(p['pane'])
        if agent != 'claude' or not pid:
            continue
        pid = int(pid)
        cwd = ops.cwd_of(pid)
        if workers_only and not _repo_of(cwd):
            continue
        why = _never(p, cwd, table, pid, pats)
        if not why and min_age:
            age = ops.age(pid)
            if age is None or age < min_age:  # starting up, or just resumed: its relay comes next
                why = 'it started less than %ds ago' % min_age if age is not None else 'its age is unknown'
        if why:
            keep_out(f"keep {p['pane']} {p['window']}: {why}")
            continue
        cands.append((p, pid))
        cwd_of[p['pane']] = cwd
    before = {pid: _tree_ticks(table, pid) for _, pid in cands}
    if cands and sample:
        ops.sleep(sample)
    table2 = ops.procs()
    new_state, todo, menus = {}, [], []
    for p, pid in cands:
        pane, win = p['pane'], p['window']
        if pid not in table2:
            continue
        raw = ops.raw(pane)
        h = _hash(ops.plain(raw))
        prev = state.get(pane) or {}
        ticks = _tree_ticks(table2, pid)
        if prev.get('hash') == h and prev.get('pid') == pid:
            since = prev['since']
        else:  # first sight: an old window_activity proves the screen was quiet that long
            since = min(now, p['activity']) if prev.get('pid') != pid and p['activity'] else now
        new_state[pane] = dict(hash=h, since=since, pid=pid, ticks=ticks, ts=now)
        if exitmenu.on_menu(ops.plain(raw)):  # tangentswarm #366: Claude's /exit menu
            # the spell: from the first pass that saw this Claude on the menu (the menu text may
            # count time, so the screen hash is not used); one alert per spell
            if prev.get('pid') == pid and prev.get('menu_since'):
                since = prev['menu_since']
                if prev.get('told'):
                    new_state[pane]['told'] = True
            new_state[pane]['menu_since'] = since
            why = menu_problem(ops, pane, pid, raw, table2)
            if why and not dry and hold_reason(cwd=cwd_of[pane], table=table2, root=pid):  # #475: keep it running
                why += '; ' + stay(ops, pane)
            if not why and now - since < exitmenu.MENU_WAIT:
                why = f"on Claude's /exit menu for {(now - since) / 60:.1f} min (answered after " \
                      f"{exitmenu.MENU_WAIT / 60:.0f})"
            menus.append((p, pid, since))
            if why:
                keep_out(f"keep {pane} {win}: {why}")
                continue
            todo.append((pane, win))
            continue
        pct = 100.0 * (ticks - before[pid]) / hz / max(sample, 0.1)
        since_pct = (100.0 * (ticks - prev['ticks']) / hz / (now - prev['ts'])
                     if prev.get('pid') == pid and now - prev.get('ts', now) >= 60 else None)
        why = busy(ops, pane, pid, raw, table2)
        # tangentswarm #743: an unsubmitted coordinator paste does not keep an idle Claude forever.
        # The scrollback is read only once the screen sat unchanged that long.
        paste = (stale_paste(ops, pane) if why == INPUT_NOT_EMPTY
                 and now - since >= max(min_idle, STALE_PASTE_IDLE) else None)
        if paste is not None:
            why = None
        if not why and (pct > CPU_MAX or (since_pct is not None and since_pct > CPU_SINCE_MAX)):
            why = f"CPU not near zero ({pct:.1f}%)"
        if not why and now - since < min_idle:
            why = f"the pane changed {(now - since) / 60:.1f} min ago (needs {min_idle / 60:.0f})"
        if not why and paste is not None:
            if dry:
                out(f"would clear an unsubmitted coordinator paste in {pane} {win}")
            else:
                why = clear_stale_paste(ops, pane, pid, win, paste, out=out)
        if why:
            keep_out(f"keep {pane} {win}: {why}")
            continue
        todo.append((pane, win))
    _write_state(state_path, new_state)
    done, notes = [], {}
    menu_panes = {p['pane'] for p, _, _ in menus}
    park_why = park_why or f'idle {min_idle // 60} min or more (backup pass)'
    for pane, win in todo:
        if dry:
            out(f"would park {pane} {win}")
            continue
        why = ("on Claude's /exit menu with only watchers running or its work committed and pushed"
               + (' (fast pass)' if workers_only else ' (backup pass)')
               if pane in menu_panes else park_why)
        kw = {} if settle is None else dict(settle=settle)
        ok, note = (park_fn or park)(pane, why=why, ops=ops, **kw)
        out(note)
        notes[pane] = note
        if ok:
            done.append(pane)
    told = False
    for p, pid, since in (menus if menu_alerts else []):
        pane = p['pane']
        if pane in done or new_state[pane].get('told') or now - since < exitmenu.ALERT_AFTER:
            continue
        if not exitmenu.on_menu(ops.plain(ops.raw(pane))):  # read again: it may have left the menu
            continue
        why = notes.get(pane) or menu_problem(ops, pane, pid) or 'it was not answered yet'
        if dry:
            out(f"would tell the board owner: {pane} {p['window']} on the /exit menu ({why})")
            continue
        ok, note = _menu_alert(ops, p, pid, since, why, now, alert)
        out(f"exit menu {pane} {p['window']}: " + ('owner told' if ok else f'owner alert failed ({note})'))
        if ok:  # recorded only once delivered: a failed alert is tried again on the next pass
            new_state[pane]['told'] = True
            told = True
    if told:
        _write_state(state_path, new_state)
    return done


def _write_state(path, d):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, sort_keys=True))
    os.replace(tmp, path)


def fast_pass(ops=None, dry=False, out=print, now=None, park_fn=None, sample=FAST_SAMPLE, hz=None,
              excludes=None, verbose=False):
    """tangentswarm #367: park every idle worker Claude within seconds. The tests of the backup
    pass (idle_pass), for worker worktrees only, with a screen unchanged for FAST_IDLE s and a
    short settle. Only parks are logged (verbose: the 'keep' lines too). Returns the parked
    panes."""
    return idle_pass(ops=ops, dry=dry, min_idle=FAST_IDLE, out=out, state_path=FAST_STATE, now=now,
                     park_fn=park_fn, sample=sample, hz=hz, excludes=excludes, workers_only=True,
                     settle=FAST_SETTLE, keep_out=out if verbose else (lambda line: None),
                     park_why=f'idle {FAST_IDLE}s at its prompt (fast pass)', menu_alerts=False)


# -- tangentswarm #547: a worker window whose Claude exited by itself -------------------------

EXITED_NOTE = 'its Claude exited by itself (tangentswarm #547)'
# s with no window activity before a bash-only worker window counts as exited: a window that a
# launch just made, or that a person types in, is left alone
EXITED_QUIET = int(os.environ.get('SWARM_PARK_EXITED_QUIET', '600'))


def exited_worker(ops, p, table=None, pats=(), path=None, legacy=None, slots_state=None):
    """(rec, None) when pane p (a list_panes row) is a worker pane whose Claude exited with no
    park record: a shell in the foreground, no agent in the pane, the pane in a worker worktree
    of a swarm repo (_repo_of), no Claude anywhere in that worktree, no parked record of it
    (the park record or slots.json), and a saved session to resume. Else (None, why).
    rec: the park row of the pane (no screen yet)."""
    from . import sanity, slots
    pane = p['pane']
    cmd = ops.show(pane, '#{pane_current_command}')
    if cmd not in SHELLS:
        return None, f"its foreground is {cmd or 'unknown'}, not a shell"
    agent, _ = ops.agent(pane)
    if agent:
        return None, f"{agent} runs in it"
    cwd = ops.show(pane, '#{pane_current_path}')
    root = sanity.worktree_root(cwd) or cwd
    repo = _repo_of(root)
    if not repo:
        return None, f"{cwd or 'its directory'} is not a worker worktree"
    why = _never(p, root, table or {}, as_pid(ops.show(pane, '#{pane_pid}')) or 0, pats)
    if why:
        return None, why
    if find(cwd=root, path=path, legacy=legacy):
        return None, 'it has a parked record'
    st = slots.load() if slots_state is None else slots_state
    if any(r.get('worktree') == root and r.get('session') for r in (st.get('parked') or {}).values()):
        return None, 'it has a parked record (slots.json)'
    second = ops.second_claude(root)
    if second:
        return None, second
    sid = slots.latest_session(root)
    if not sid:
        return None, f"no saved session of {root}"
    window = p.get('window') or ops.show(pane, '#{window_name}')
    _, branch = sanity.git_info(root)
    return dict(session=sid, pane=pane, window=window, cwd=root, branch=branch or '', repo=repo, pr='',
                note=EXITED_NOTE, ticket=ticket_of(window)), None


def exited_pass(ops=None, dry=False, out=print, path=None, legacy=None, excludes=None, lock=None, now=None,
                quiet=None):
    """tangentswarm #547: park each worker window whose Claude exited by itself (a crash, a
    /exit by hand, a session limit). Such a window ran a plain bash for days with no park
    record, so nothing could resume it. For each one (exited_worker) the last screen is saved
    and a park row with the session id is written (tangentswarm #367), as for every other
    park: no screen, no row. The row is written under the pane lock and the window's resume
    lock, after a second read (a resume that started meanwhile wins). Nothing is sent to the
    pane. A window with activity in the last quiet s (default EXITED_QUIET) waits: a launch
    may be starting its Claude there. Returns the parked panes."""
    ops = ops or Ops()
    now = time.time() if now is None else now
    quiet = EXITED_QUIET if quiet is None else quiet
    pats = _excludes() if excludes is None else excludes
    table = ops.procs()
    done = []
    from .agents import Listing
    look = Listing()  # tangentswarm #967: one ps for the look; _record_exited reads again
    for p in list_panes(ops):
        if p['dead'] or p['session'] != SESSION or p['panes'] != 1 or now - p['activity'] < quiet:
            continue
        with look:
            rec, _ = exited_worker(ops, p, table, pats, path, legacy)
        if not rec:
            continue
        pane, window = p['pane'], rec['window']
        if dry:
            out(f"would park {pane} {window}: {EXITED_NOTE}; session {rec['session']}")
            continue
        if _record_exited(ops, p, table, pats, path, legacy, lock, out):
            done.append(pane)
    return done


def _record_exited(ops, p, table, pats, path, legacy, lock, out, want=None):
    """Write the park row of exited worker pane p (a list_panes row), with its last screen. Under
    the pane lock and the window's resume lock, after a second read of the pane (class 1). The
    row, or None when the pane is held, runs again, or its screen cannot be saved (class 3).
    want(rec): the caller's test of the worker it asked for (adopt_of_pr: the repo and branch
    of its PR). It runs on the second read too: a shell that went to another worktree between
    the look and the locks is another worker, and gets no row from this call."""
    pane, window = p['pane'], p.get('window') or ops.show(p['pane'], '#{window_name}')
    with hold(pane, timeout=0) as got, (lock or _resume_lock)(window) as free:
        if not got or not free:
            out(f"keep {pane} {window}: a park, a wake or a resume holds it")
            return None
        rec, why = exited_worker(ops, p, table, pats, path, legacy)  # read again: it may run now
        if not rec:
            out(f"keep {pane} {window}: {why}")
            return None
        if want and not want(rec):
            out(f"keep {pane} {window}: it is now in {rec['cwd']} ({rec['repo']}, branch {rec['branch']}), "
                "not the worker that was asked for")
            return None
        window = rec['window']
        at = utc_now()
        rec['screen'], bad = capture_for_park(ops.history, pane, rec, at=at)
        if bad:  # no screen, no park: the next pass tries again
            out(f"{pane} ({window}) not parked: {bad}")
            return None
        row = append('park', path=path, at=at, **rec)
    out(f"{pane} ({window}) parked: {EXITED_NOTE}; session {rec['session']} recorded")
    _event('park', pr=event_pr(rec.get('pr'), rec['repo'], rec['branch'], window), repo=rec['repo'] or None,
           actor=window, notes=[f"session {rec['session']}; screen {rec['screen']}; {EXITED_NOTE}"])
    return row


def adopt_of_pr(repo, branch, dry=False, ops=None, out=None, path=None, legacy=None, excludes=None, lock=None,
                now=None, quiet=None):
    """tangentswarm #592: the park row of the PR whose head branch is branch, made from the
    transcript of its worktree. `claude --resume` works in a worktree where Claude ran, also
    when the swarm recorded no session. So when no park row names the PR (find_of_pr gave
    None), its worker window is looked for: a window of the agents session that runs a plain
    shell in a worktree of repo on that branch (or in the folder named after it, #168), with no
    Claude and with a saved session (exited_worker: the newest transcript). The park row is
    then written with the last screen, as exited_pass does, and the resume goes on from it.
    A park row stays the first source: this is called only when there is none.
    dry: the row that would be written (no screen), and nothing is written. None when no
    such window exists, when it is busy or held, or when its screen cannot be saved."""
    from .stophook import branch_slug, folder_slug
    if not repo or not branch:
        return None
    ops = ops or Ops()
    out = out or (lambda line: None)
    now = time.time() if now is None else now
    quiet = EXITED_QUIET if quiet is None else quiet
    pats = _excludes() if excludes is None else excludes
    table = ops.procs()

    def mine(rec):  # the worker of this PR: its repo, and its branch or the folder named after it
        return rec['repo'] == repo and (rec['branch'] == branch or folder_slug(rec['cwd']) == branch_slug(branch))
    for p in list_panes(ops):
        if p['dead'] or p['session'] != SESSION or p['panes'] != 1 or now - p['activity'] < quiet:
            continue
        rec, _ = exited_worker(ops, p, table, pats, path, legacy)
        if not rec or not mine(rec):
            continue
        if dry:
            return rec
        row = _record_exited(ops, p, table, pats, path, legacy, lock, out, want=mine)
        if row:
            return row
    return None


def adopt_safe(repo, branch, **kw):
    """adopt_of_pr that never raises (a tmux or /proc read that fails is "nothing found")."""
    try:
        return adopt_of_pr(repo, branch, **kw)
    except Exception:
        return None


# -- the CLI ---------------------------------------------------------------------------------

def report(out=print, path=None, legacy=None):
    recs = sorted(active(path, legacy).values(), key=at_key)
    for r in recs:
        out('\t'.join([r['at'], r['pane'], r['window'], r['repo'] + ('#' + r['pr'] if r['pr'] else ''),
                       r['cwd'], resume_line(r['session']), r.get('screen') or '']))
    if not recs:
        out('(nothing parked)')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-park', description=__doc__.split('\n', 1)[0])
    ap.add_argument('pane', nargs='?', help='the pane id (%%N) to park, or with --wake to resume')
    ap.add_argument('text', nargs='*', help='with --wake: a line to send once Claude is ready')
    ap.add_argument('--repo', default='')
    ap.add_argument('--pr', default='')
    ap.add_argument('--wait', type=int, default=0, help='s to wait for the Claude to be idle')
    ap.add_argument('--idle', action='store_true', help='the backup pass: park every idle Claude')
    ap.add_argument('--fast', action='store_true', help='the fast pass: park every idle worker Claude now')
    ap.add_argument('--exited', action='store_true',
                    help='record a park for each worker window whose Claude exited by itself')
    ap.add_argument('--min-idle', type=float, default=MIN_IDLE / 60, metavar='MIN')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--wake', action='store_true', help='resume the parked Claude of PANE')
    ap.add_argument('--list', action='store_true', help='the parked worker sessions')
    a = ap.parse_args(argv)
    if a.list:
        return report()
    if a.idle:
        idle_pass(dry=a.dry_run, min_idle=int(a.min_idle * 60))
        return 0
    if a.fast:
        fast_pass(dry=a.dry_run, verbose=True)
        return 0
    if a.exited:
        exited_pass(dry=a.dry_run)
        return 0
    if not a.pane:
        ap.print_usage()
        return 2
    if a.wake:
        ok, note = wake(a.pane)
        print(note)
        if ok and a.text:
            from . import agents
            agents.tell_agent(a.pane, ' '.join(a.text))
            print(f"{a.pane}: sent")
        return 0 if ok else 1
    ok, note = park(a.pane, repo=a.repo, pr=a.pr, why='by hand (swarm-park)', wait=a.wait)
    print(note)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
