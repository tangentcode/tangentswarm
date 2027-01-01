"""The pane watcher (tangentswarm #40 items 1, 4 and 8): capture every swarm pane once a
minute, compare it with the last capture, classify the panes that did not change, and act.

No LLM. A working Claude shows a running timer, so its screen changes between two
captures; a screen that did not change for a minute has finished or stopped. The latest
capture of every pane is kept (REPORT) so it can be read at any moment (`swarm-watch
--panes`).

Classes: shell (no Claude), new (first capture), working (changed since the last
capture), frozen (the busy line is on screen but nothing moved for FROZEN_S), dialog (the
trust-folder dialog), resume (Claude's resume dialog, tangentswarm #476), limit (Claude's
usage-limit screen, tangentswarm #611), menu (a choice or permission menu), asking (the last
message asks Michal something), input (unsent text in the prompt), idle (an empty prompt).

Agents report their own state (report_status, tangentswarm #53), so the pane capture is
the fallback: a PR whose agent reported in the last REPORT_QUIET s is left to that report.

Actions on a worker pane (~/ver/platform.<slug>, not a coordinator window):
  input     press Enter (a relay that was typed but not sent)
  asking    a bug (a Claude never asks in its pane): routed as a needs-input report
            (agent_report: question on the ticket, card to Needs Input, /exit), and an
            incident ticket
  idle      card in a hold column (board.HOLD_COLS: Deferred, Blocked, Discuss, Triage;
            tangentswarm #404) with a clean, pushed head: handled. The worker is parked
            (parking.park); no handoff and no incident
            card in Needs Input (dirty work is fine: --resume brings it back), or the work
            is handed off (card past In Progress, PR closed, no PR): /exit, the window and
            its shell stay; never while its PR holds the Merging place with an open worker
            job or its Claude has a test-slot run in flight (parking.hold_reason, #475)
            card In Progress or draft with a clean, pushed head that the Merging place sent
            back (stagingplace.sent_back_head, tangentswarm #826): no handoff. A failure report
            that still waits in the revive queue (refused or cleared) is delivered now
            (slots.revive), tried again every REWORK_RETRY s; not delivered in HANDOFF_WAIT:
            swarmbot. A delivered report: the fix is left to the worker
            card In Progress or draft with any other clean, pushed head: the Stop hook missed it,
            so the pane watcher runs the handoff itself, right then (tangentswarm #120: mark
            ready, Auto Review, ask Codex, even for a head handed off before), and an
            incident ticket; a handoff that cannot finish in HANDOFF_WAIT goes to swarmbot
            dirty or unpushed: while the worker's own processes (a test run that waits for
            a test slot) still run in its worktree, it waits for them, up to BUSY_WAIT s of an
            unchanged screen (with no limit while a test-slot job waits or runs, tangentswarm
            #909); then one nudge to commit and push or call needs_input. Only a
            worker still idle in the same state NUDGE_WAIT s after the nudge goes once to
            swarmbot (the board's bot) with an incident ticket (tangentswarm #479: a nudge that
            works wakes no one)
  dialog    answer Claude's trust prompt with Yes (trustprompt, tangentswarm #585: its cursor
            starts on 'No, exit', so never a bare Enter); a prompt that stays goes to swarmbot
  resume    answer Claude's resume dialog (resumedialog: the full session, or the summary when
            the session is large); a dialog that stays goes to swarmbot like a menu
  limit     nothing, until the reset time on the screen plus LIMIT_GRACE (or LIMIT_WAIT after
            the screen came, when it names no time): Claude continues by itself at the reset.
            No keys are sent and no incident is filed (tangentswarm #611: its "esc to cancel"
            footer filed seven "menu" incidents, methodology #387 to #393). The report notes
            the reset time. A screen still there after that is a stall: like a menu, once
  menu      Claude's permission prompt for an rm that it cannot check (rmprompt, tangentswarm
            #1066), on a worker of any swarm board: No, then a message that says how to remove
            the path. The worker goes on, and no incident is filed. A prompt that stays, comes
            back too often, or a message that does not arrive goes to the board's bot
  menu, frozen   swarmbot diagnoses (a wake with the capture), and an incident ticket

Incident tickets (tangentswarm #180): the findings of one pass go into ONE combined incident
at the end of the pass (file_findings). A finding that was filed is never filed again; a
failed incident keeps its findings and is tried again after INCIDENT_RETRY.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from . import board, resumedialog, rmprompt, trustprompt, usagelimit

HOME = Path.home()
SESSION = os.environ.get('SWARM_TICK_SESSION', 'agents')
REPORT = Path(os.environ.get('SWARM_PANES_REPORT', str(HOME / '.local' / 'state' / 'swarm-flow' / 'panes.json')))
INTERVAL = int(os.environ.get('SWARM_WATCH_INTERVAL', '60'))
FROZEN_S = int(os.environ.get('SWARM_FROZEN_S', '600'))
COORDINATOR_PREFIXES = tuple(p for p in os.environ.get('SWARM_NO_PARK', 'meth-').split(',') if p)
SHELLS = {'bash', 'sh', 'zsh', 'fish', 'dash'}
PANE_FMT = '\t'.join(['#{pane_id}', '#{window_index}', '#{window_name}', '#{pane_current_command}',
                      '#{pane_current_path}', '#{pane_dead}', '#{pane_pid}'])
TRUST_RE = re.compile(r'Do you trust the files in this folder|trust this folder', re.I)
HANDOFF_WAIT = int(os.environ.get('SWARM_HANDOFF_WAIT', '900'))  # s a missed handoff is retried before swarmbot gets it
REWORK_RETRY = int(os.environ.get('SWARM_REWORK_RETRY', '300'))  # s between two tries of an undelivered failure report
NUDGE_WAIT = int(os.environ.get('SWARM_NUDGE_WAIT', '600'))  # s after a nudge before an idle dirty worker goes to swarmbot
BUSY_WAIT = int(os.environ.get('SWARM_BUSY_WAIT', '1800'))  # s an idle dirty worker with its own processes running is left alone
REPORT_QUIET = int(os.environ.get('SWARM_REPORT_QUIET', '600'))  # s an agent's own report holds the watcher off
LIMIT_GRACE = int(os.environ.get('SWARM_LIMIT_GRACE', '900'))  # s past the reset before a usage-limit screen is a stall
LIMIT_WAIT = int(os.environ.get('SWARM_LIMIT_WAIT', '18000'))  # s a usage-limit screen that names no reset time waits
INCIDENT_RETRY = int(os.environ.get('SWARM_PANE_INCIDENT_RETRY', '300'))  # s before a failed combined incident is tried again
INCIDENT_BODY_MAX = 60000  # GitHub takes at most 65536 characters in an issue body
INCIDENT_MAX_FINDINGS = 20  # findings in one incident; the rest wait in the queue for the next one
NUDGE = ("Coordinator: #{n}: you stopped with {bits} in your worktree. Commit and push your work. "
         "Waiting for the test slot is not a question: do not report it as one. Only for a real question, call the "
         "needs_input tool of the tangentswarm MCP server; never ask here.")


# -- pure ------------------------------------------------------------------------------

def screen_hash(screen):
    return hashlib.sha256((screen or '').encode('utf-8', 'replace')).hexdigest()[:16]


def compare(prev, cur, now):
    """Carry the change time: a new screen hash starts a new change_at. Returns cur with
    changed_at and unchanged_s set (prev None: a first capture, unchanged_s None)."""
    h = cur['hash']
    if prev and prev.get('hash') == h:
        cur['changed_at'] = prev.get('changed_at', now)
        cur['unchanged_s'] = now - cur['changed_at']
    else:
        cur['changed_at'] = now
        cur['unchanged_s'] = None if prev is None else 0
    return cur


def asked(screen):
    """The question when the last message asks for a decision (its last line ends with "?",
    or it says it waits for a decision), else None."""
    from . import stophook, tick
    lines = tick.last_message(screen or '')
    if not lines:
        return None
    last = lines[-1].strip().rstrip('*_` ')
    text = '\n'.join(lines)
    if last.endswith('?') or stophook.WAITING_RE.search(text, max(0, len(text) - 600)):
        return ' '.join(l.lstrip('●- ').strip() for l in lines)[-1200:]
    return None


def classify(screen, blank, claude, unchanged_s, frozen_s=FROZEN_S):
    from . import tick
    if not claude:
        return 'shell'
    if unchanged_s is None:
        return 'new'
    tail = '\n'.join((screen or '').rstrip('\n').split('\n')[-40:])
    if unchanged_s < INTERVAL * 0.5:
        return 'working'
    if tick.BUSY_RE.search(tail):
        return 'frozen' if unchanged_s >= frozen_s else 'working'
    if usagelimit.on_screen(tail):  # tangentswarm #611: before 'menu': its "esc to cancel" matches MENU_RE
        return 'limit'
    if resumedialog.on_dialog(tail):  # tangentswarm #476: before 'menu', which it also looks like
        return 'resume'
    if TRUST_RE.search(tail):
        return 'dialog'
    if tick.MENU_RE.search(tail):
        return 'menu'
    if not blank:  # Codex on PR #51: a typed answer under an old question is input to send
        return 'input'
    if asked(screen):
        return 'asking'
    return 'idle'


def is_worker(p):
    from . import slots
    top = (p.get('wt') or {}).get('top') or p.get('path')
    return slots.is_platform_worktree(top) and not (p.get('window') or '').startswith(COORDINATOR_PREFIXES)


def rm_repo(p):
    """The repo of the worker in pane p for an answer of the rm prompt (tangentswarm #1066), or
    None for a pane that is not a swarm worker's. Not only platform: a worker tree that the
    swarm made for another board, in a window that names its PR."""
    from . import slots, stophook, tick
    if is_worker(p):
        return stophook.REPO
    window = p.get('window') or ''
    if window.startswith(COORDINATOR_PREFIXES) or tick.window_pr(window) is None:
        return None
    return slots.project6_repo(p.get('path'))


def dirty_bits(wt):
    return ((['uncommitted changes'] if wt.get('dirty') else []) +
            ([f"{wt['ahead']} unpushed commit(s)"] if wt.get('ahead') else []) +
            (['no upstream'] if wt.get('ahead') is None else []))


def decide(p, pr):
    """[(action, detail)] for one pane. p: the pane (cls, wt, screen); pr: its open board PR
    {number, col, draft, head} or None."""
    cls, wt = p.get('cls'), p.get('wt') or {}
    if cls == 'menu' and rmprompt.on_prompt(p.get('screen')):  # tangentswarm #1066: every board
        repo = rm_repo(p)
        return [('rm', repo)] if repo else []
    if not is_worker(p) or cls in ('shell', 'new', 'working'):
        return []
    if cls == 'limit':  # tangentswarm #611: never keys; act waits for the reset on the screen
        return [('limit', '')]
    if cls == 'input':
        return [('submit', '')]
    if cls == 'dialog':
        return [('trust', '')]
    if cls == 'resume':
        return [('resume', '')]
    if cls in ('menu', 'frozen'):
        return [(cls, '')]
    if pr and pr.get('col') == board.NEEDS_INPUT:  # the question is on the ticket already
        return [('exit', 'card in Needs Input')]
    if cls == 'asking':
        return [('ask', asked(p.get('screen')) or '')]
    bits = dirty_bits(wt)
    if bits:
        return [('nudge', ', '.join(bits))]
    if pr is None:
        return [('exit', 'no open PR for this branch')]
    if wt.get('scaffold'):
        return []  # a new worker before its brief: the cascade's start retry sends it
    if pr.get('col') in board.HOLD_COLS:  # tangentswarm #404: held on purpose: handled, no handoff
        if wt.get('head') != pr.get('head'):
            return [('nudge', f"local HEAD {(wt.get('head') or '?')[:8]} that is not the PR head")]
        return [('park', f"card in {pr.get('col')} (held)")]
    if pr.get('col') == board.IN_PROGRESS or pr.get('draft'):
        if wt.get('head') != pr.get('head'):
            return [('nudge', f"local HEAD {(wt.get('head') or '?')[:8]} that is not the PR head")]
        where = f"card {pr.get('col')}{', draft' if pr.get('draft') else ''}"
        if pr.get('head') and pr.get('sent_back') == pr.get('head'):
            # tangentswarm #826: the Merging place sent this head back for rework. Its worker has
            # a failure to fix; a handoff would send the same failing head through Merging again
            return [('rework', f"{where}: the Merging place sent head {pr['head'][:8]} back")]
        return [('handoff', where)]
    return [('exit', f"card in {pr.get('col')}")]


# -- reading tmux ------------------------------------------------------------------------

def _sh(argv, timeout=30):
    from . import tick
    return tick.sh(argv, timeout=timeout)


def list_panes(sh=_sh):
    r = sh(['tmux', 'list-panes', '-s', '-t', SESSION, '-F', PANE_FMT])
    if r.returncode:
        return []
    out = []
    for line in r.stdout.splitlines():
        f = line.split('\t')
        if len(f) < 7 or f[5] not in ('', '0'):
            continue
        out.append(dict(id=f[0], widx=f[1], window=f[2], command=f[3], path=f[4], pane_pid=f[6]))
    return out


def capture(pane_id, sh=_sh):
    from . import agents
    raw = sh(['tmux', 'capture-pane', '-p', '-e', '-t', pane_id]).stdout or ''
    return agents.strip_ansi(raw), agents.claude_prompt_blank(agents.input_view(raw))


def worktree(path):
    """tick.worktree_facts plus 'scaffold' (the head is the "Start #N" commit)."""
    from . import tick
    wt = tick.worktree_facts(path)
    if wt:
        wt['scaffold'] = bool(tick.SCAFFOLD_RE.match(tick.git(wt['top'] or path, 'log', '-1', '--format=%s') or ''))
    return wt


def root_is_shell(pane_pid):
    """True when the pane's own process is a shell: /exit then leaves the window open."""
    try:
        return Path(f'/proc/{int(pane_pid)}/comm').read_text().strip() in SHELLS
    except (OSError, ValueError):
        return False


def run_in_thread(fn):
    """Run fn in a daemon thread. Returns a box that gets 'res' (fn's dict, or the error as
    {'done': False, 'why': ...}) when fn returns."""
    box = {}

    def go():
        try:
            box['res'] = fn() or {}
        except Exception as e:  # tried again next pass, until HANDOFF_WAIT
            box['res'] = {'done': False, 'why': f'{type(e).__name__}: {str(e)[:200]}'}
    threading.Thread(target=go, name='panewatch-handoff', daemon=True).start()
    return box


def transcript_of(worktree, projects=None):
    """The newest Claude transcript (JSONL) of a worktree, or None (slots.latest_session)."""
    from . import slots
    sid = slots.latest_session(worktree, projects)
    if not sid:
        return None
    return str((projects or slots.PROJECTS) / re.sub(r'[^A-Za-z0-9]', '-', str(worktree)) / f'{sid}.jsonl')


# -- the watcher -------------------------------------------------------------------------

class PaneWatch:
    """One pass a minute. Every side effect goes through an injectable hook for tests."""

    def __init__(self, dry=False, sh=_sh, panes=None, cap=None, facts=worktree, is_claude=None, tell=None,
                 handoff=None, route=None, reported=None, wake=None, incident=None, st=None, shell_root=root_is_shell,
                 report=None, transcript=None, spawn=None, park=None, held=None, procs=None, resume=None, trust=None,
                 sent_back=None, redeliver=None, slot_runs=None, rm=None, tell_bot=None):
        from . import alerts
        self.dry, self.sh = dry, sh
        self.panes_fn = panes or (lambda: list_panes(self.sh))
        self.cap = cap or (lambda pid: capture(pid, self.sh))
        self.facts = facts
        self.is_claude = is_claude or self._is_claude
        self.tell = tell or self._tell
        self.handoff = handoff or self._handoff
        self.park = park or self._park
        self.held = held or self._held
        self.said_held = {}  # pane id -> the hold reason last logged for it
        self.resume = resume or self._resume
        self.trust = trust or self._trust
        self.rm = rm or self._rm
        self.tell_bot = tell_bot or alerts.tell_methbot
        self.transcript = transcript or transcript_of
        self.procs = procs or self._procs
        self.slot_runs = slot_runs or self._slot_runs
        self.sent_back = sent_back or self._sent_back
        self.redeliver = redeliver or self._redeliver
        self.reworked = {}  # once-key -> the time of the last try to deliver a failure report
        self.nudged = {}  # nudge once-key -> the time the nudge was sent (or first seen sent, after a restart)
        self.tries = {}  # once-key -> the time of the first try of a handoff that did not finish
        self.jobs = {}  # once-key -> the box of a handoff running in its own thread ({'res': ...} when done)
        self.spawn = spawn or run_in_thread
        self.route = route or self._route
        self.reported = reported or self._reported
        self.wake = wake or alerts.wake_swarmbot
        self.st = st or alerts.state()
        self.incident = incident or (lambda *a, **k: alerts.incident(*a, st=self.st, **k))
        self.shell_root = shell_root
        self.report = REPORT if report is None else report
        self.latest = {}  # pane id -> the latest capture (reportable at any moment)

    # the default effects
    @staticmethod
    def _is_claude(p):
        from . import tick
        return tick.is_claude(p['id'], p['command'])

    def _tell(self, pane, text):
        from . import agents
        agents.tell_agent(pane, text)

    @staticmethod
    def _procs(top):
        """[(pid, command line)] of the worker's own processes still running in its worktree."""
        from . import workerprocs
        return workerprocs.leftovers(top)

    @staticmethod
    def _slot_runs(p):
        """The pids of the test-slot jobs under the pane's process (tangentswarm #909). procs
        does not list each one: it leaves out a command line that names "mcp"."""
        from . import livestate, parking
        return parking.test_slot_runs(livestate.procs(), p['pane_pid']) if p.get('pane_pid') else []

    @staticmethod
    def _handoff(wt, transcript):
        """Run the handoff now, in this process (tangentswarm #120: a queued request was
        answered "already handed off" and nothing moved). The watcher runs in swarm-promoted,
        outside swarm-workers.slice, so the GitHub calls work here. The transcript lets the
        Stop hook's own check run: a question, partial scope or a pending decision goes to
        Needs Input, never ready (Codex on PR #52). Returns worker_mcp.do_handoff's dict."""
        from . import worker_mcp
        return worker_mcp.do_handoff(wt, transcript=transcript)

    def _route(self, n, question, window):
        """A pane that asks: queue the needs-input report agent_report handles (tangentswarm #53)."""
        from . import agent_report
        out = agent_report.accept('needs-input', n, window, question=question, agent='pane-watch')
        if not out.get('ok'):
            raise RuntimeError(out.get('error') or 'the needs-input report was refused')
        return 'queued as a needs-input report (question on the ticket, card to Needs Input, /exit)'

    @staticmethod
    def _sent_back(n):
        """tangentswarm #826: the head the Merging place sent PR n back on, or None."""
        from . import stagingplace, stophook
        return stagingplace.sent_back_head(stophook.REPO, n)

    @staticmethod
    def _redeliver(n):
        """tangentswarm #826: (rc, last line) of a revive with the Merging failure report of PR n
        that still waits in the revive queue (refused or cleared: its worker never got it), or
        None when no such report waits. slots.revive takes the window's resume lock, keeps the
        report queued on a refusal and drops it from the queue once it went through."""
        from . import slots, stagingplace, stophook
        if not stagingplace.staging_relay_queued(stophook.REPO, n):
            return None
        lines = []
        # Codex on PR #827: under the delivery claim of the entry, so the cascade's queue run
        # never sends the same report again (slots.deliver_queued re-reads the entry)
        staging = f"relay-{n}-staging.md"
        rc = slots.deliver_queued(n, lambda rec: Path(str(rec.get('relay') or '')).name == staging,
                                  lambda rec: slots.revive(n, rec.get('text') or '', out=lines.append, queue=True))
        if rc is None:
            return None
        return rc, (lines[-1] if lines else f'rc={rc}')

    @staticmethod
    def _reported(n):
        from . import agent_report
        return agent_report.last_report(n, within=REPORT_QUIET) is not None

    def once(self, prs, now=None):
        """One capture of every pane. prs: {branch: {number, col, draft, head}} of the open
        board PRs. Returns the actions taken, as lines."""
        now = time.time() if now is None else now
        seen, done = {}, []
        from .agents import Listing
        look = Listing()  # tangentswarm #967: one ps for all panes; the actions read again
        for row in self.panes_fn():
            p = dict(row)
            with look:
                p['claude'] = bool(self.is_claude(p))
            screen, blank = self.cap(p['id']) if p['claude'] else ('', True)
            p.update(screen=screen, blank=blank, hash=screen_hash(screen), captured_at=now)
            prev = self.latest.get(p['id'])
            compare(prev, p, now)
            p['cls'] = classify(screen, blank, p['claude'], p['unchanged_s'])
            if not p['claude']:
                p['wt'] = None
            elif p['cls'] == 'working' and prev and prev.get('wt') and prev.get('path') == p['path']:
                p['wt'] = prev['wt']  # a working pane needs no git reads this minute
            else:
                p['wt'] = self.facts(p['path'])
            pr = prs.get((p['wt'] or {}).get('branch'))
            p['pr'] = pr['number'] if pr else None
            if pr and (pr.get('col') == board.IN_PROGRESS or pr.get('draft')) and is_worker(p):
                pr = dict(pr, sent_back=self.sent_back(pr['number']))  # read each pass (class 1)
            seen[p['id']] = p
            off_rm = not self.dry and not rmprompt.on_prompt(screen)
            if off_rm and p['claude'] and screen.strip() and rmprompt.stuck(p):  # a failed read says nothing
                with contextlib.suppress(OSError):  # one pane never stops the pass; tried again next pass
                    rmprompt.set_stuck(p, None)  # the next prompt of this pane is a new one
            if off_rm and rmprompt.owed(p):
                # tangentswarm #1066: before every other rule. Claude's "What should Claude do
                # instead?" after a No is no question, and /exit or a handoff would drop the job
                try:
                    line = self.rm_tell(p, now)
                except Exception as e:
                    line = f"{p['id']} {p['window']}: rm prompt message failed: {type(e).__name__}: {str(e)[:200]}"
                if line:
                    done.append(line)
                continue
            if pr and is_worker(p) and self.reported(pr['number']):
                p['note'] = 'its agent reported recently: left to the report'
                continue
            for action, detail in decide(p, pr):
                try:
                    line = self.act(action, detail, p, pr, now)
                except Exception as e:  # one pane failing never stops the others
                    line = f"{p['id']} {p['window']}: {action} failed: {type(e).__name__}: {str(e)[:200]}"
                if line:
                    done.append(line)
        self.latest = seen
        if seen and not self.dry:
            with contextlib.suppress(OSError):  # tried again next pass
                rmprompt.prune(seen.values(), now)
        self.save_report(now)
        if not self.dry:
            try:
                line = self.file_findings(now)
            except Exception as e:  # the pass and its report stand; the queue is tried again next pass
                line = f"pane watcher incident failed: {type(e).__name__}: {str(e)[:200]}"
            if line:
                done.append(line)
        return done

    # -- incidents: one combined ticket per pass, each finding once (tangentswarm #180) -------

    def finding(self, key, title, what, fix=None, now=None):
        """Queue one incident finding, on disk at once (Codex on PR #344: the action that found
        it is already marked, so a finding kept only in memory was lost when the watcher
        stopped before the end of the pass). file_findings files the queue as one incident at
        the end of the pass; a finding filed or queued before is never queued again."""
        if self.dry:
            return
        with queue_locked() as d:
            tried = d.get('tried') or {}
            have = {f['key'] for f in d['queued']} | {f['key'] for f in tried.get('findings', [])}
            if key in have or self.filed(key):
                return
            d['queued'].append({'key': key, 'title': title, 'what': what, 'fix': fix,
                                'at': time.time() if now is None else now})
            save_queue(d)

    def filed(self, key):
        """True when the finding key is in an incident that was filed (persisted; the state
        file is read again, as another watcher process may have filed it)."""
        from . import alerts
        return alerts.done_now(self.st, 'watch-incident:' + key)

    def file_findings(self, now):
        """File the queued findings (this pass and any passes before) as ONE incident
        (tangentswarm #180: methodology #148-#152 were five incidents of one pass), at most
        INCIDENT_MAX_FINDINGS of them, so every finding fits in the body; the rest stay queued.
        The batch and its incident key are saved as 'tried' BEFORE the filing (Codex on PR
        #344), so a watcher that stops during the filing retries the same batch with the same
        key, and alerts.incident reuses the issue it may have opened (tangentswarm #333). A
        finding is recorded as filed only after its incident was filed; a failed incident is
        tried again after INCIDENT_RETRY, and new findings wait for the try after it. The
        queue read, the filing and the write run under one lock. Returns a line on a failure,
        else None."""
        with queue_locked() as d:
            queued, tried = d['queued'], d.get('tried')
            if tried:
                if now < tried.get('next', 0):
                    save_queue(d)
                    return None
                batch, ikey = [f for f in tried['findings'] if not self.filed(f['key'])], tried['ikey']
                if not batch:  # another watcher process filed them all meanwhile
                    d['tried'] = None
                    save_queue(d)
                    return None
            else:
                fresh = [f for f in queued if not self.filed(f['key'])]  # another process filed the rest
                batch = fresh[:INCIDENT_MAX_FINDINGS]
                queued[:] = fresh[INCIDENT_MAX_FINDINGS:]
                if not batch:
                    save_queue(d)
                    return None
                ikey = 'panewatch:' + hashlib.sha1('|'.join(f"{f['key']}@{f['at']}" for f in batch)
                                                   .encode()).hexdigest()[:16]
            d['tried'] = {'ikey': ikey, 'findings': batch, 'next': now}  # saved before the filing
            save_queue(d)
            title, what, fix = combined(batch)
            try:
                got = self.incident(ikey, title, what, fix=fix)
            except Exception as e:
                got = f"failed: {type(e).__name__}: {str(e)[:160]}"
            if got == 'dup' or str(got).startswith('http'):
                for f in batch:
                    self.st.mark('watch-incident:' + f['key'])
                d['tried'] = None
                save_queue(d)
                return None
            d['tried'] = {'ikey': ikey, 'findings': batch, 'next': now + INCIDENT_RETRY}
            save_queue(d)
        return f"pane watcher incident not filed ({got}); retry: {len(batch)} finding(s)"

    def seen(self, key):
        """True when the action of key already succeeded (persisted)."""
        return self.st.done(key)

    def mark(self, key):
        """Record key only after its action succeeded (Codex on PR #51: a key saved before a
        failed route hid the question for good, so a failure is retried next pass)."""
        if not self.dry:
            self.st.mark(key)

    def keys(self, argv):
        r = self.sh(argv)
        if getattr(r, 'returncode', 0):
            raise RuntimeError(f"{' '.join(argv[:3])}: {(getattr(r, 'stderr', '') or '').strip()[:120] or r.returncode}")

    def act(self, action, detail, p, pr, now):
        n = pr['number'] if pr else None
        where = f"{p['id']} {p['window']}"
        tag = f"#{n} " if n else ''
        if action == 'limit':
            return self.limit(p, n, tag, where, now)
        if self.dry:
            return f"would {action} {tag}{where}: {detail}".rstrip(': ')
        if action == 'submit':
            key = f"watch-submit:{p['id']}:{p['hash']}"
            if self.seen(key):
                return None
            self.keys(['tmux', 'send-keys', '-t', p['id'], 'Enter'])
            self.mark(key)
            return f"{tag}{where}: submitted the unsent prompt"
        if action == 'trust' and trustprompt.on_prompt(p.get('screen')):
            # tangentswarm #585: Claude's own prompt. Its cursor starts on 'No, exit': a bare
            # Enter closed the worker. Yes is chosen and checked; a failure goes to swarmbot.
            res = self.trust(p['id'], n, (p.get('wt') or {}).get('top') or p.get('path'))
            if res is None:
                return None  # it left the prompt since the capture
            if res['answered']:
                return f"{tag}{where}: {trustprompt.note(res)}"
            return self.diagnose('dialog', p, n, trustprompt.note(res))
        if action == 'trust':  # a trust dialog of another form (its cursor is on Yes)
            key = f"watch-trust:{p['id']}:{p['hash']}"
            if self.seen(key):
                return self.diagnose('dialog', p, n, 'the trust dialog stayed after Enter')
            self.keys(['tmux', 'send-keys', '-t', p['id'], 'Enter'])
            self.mark(key)
            return f"{tag}{where}: accepted the trust dialog for its worktree"
        if action == 'resume':  # tangentswarm #476: answer it now; a failure goes to swarmbot
            res = self.resume(p['id'], n)
            if res is None:
                return None  # it left the dialog since the capture
            if res['answered']:
                return f"{tag}{where}: {resumedialog.note(res)}"
            return self.diagnose('resume', p, n, resumedialog.note(res))
        if action == 'rm':
            return self.refuse_rm(p, detail, now)
        if action in ('menu', 'frozen'):
            what = ('a menu blocks the Claude: ' + self._menu(p['screen'])) if action == 'menu' else \
                f"the busy screen has not changed for {int((p.get('unchanged_s') or 0) // 60)} min"
            return self.diagnose(action, p, n, what)
        if action == 'exit':
            return self.exit(p, tag, where, detail)
        if action == 'ask':
            if not n:
                return self.diagnose('asking', p, n, 'asks in its pane and has no open PR')
            key = f"watch-ask:{n}:{screen_hash(detail)}"
            if self.seen(key):
                return None
            note = self.route(n, detail, p['window'])
            self.finding(f"ask:{n}:{screen_hash(detail)}", f"#{n}: a worker asked in its pane",
                         f"The worker Claude of #{n} ({where}) asked in its pane instead of calling needs_input: "
                         f"{detail[:600]}", fix=f"The pane watcher routed it: {note}")
            self.mark(key)
            return f"{tag}{where}: asked in the pane (a bug): {note}"
        if action == 'handoff':
            return self.run_handoff(p, n, tag, where, detail, now)
        if action == 'rework':
            return self.rework(p, n, tag, where, detail, now)
        if action == 'park':
            return self.park_held(p, n, tag, where, detail)
        if action == 'nudge':
            return self.nudge(p, n, tag, where, detail, now)
        return None

    # -- Claude's rm permission prompt (tangentswarm #1066, rmprompt) ------------------------

    def refuse_rm(self, p, repo, now):
        """Answer No, then tell the worker how to go on. The message is owed on disk before the
        Enter and settled only after it was sent, so a failed send or a restart tries again."""
        if rmprompt.stuck(p):
            return None  # the bot has it: no more keys
        n = self.rm_pr(p)
        where = f"{p['id']} {p['window']}"
        given = rmprompt.noes(p, now)
        if given >= rmprompt.MAX_NOES:
            line = self.rm_stuck(p, repo, f"the worker is on Claude's rm permission prompt again after {given} "
                                 "answers with No, so the swarm left the prompt open")
            rmprompt.set_stuck(p, now)  # only after the bot was told
            return line
        res = self.rm(p['id'], n, repo, lambda reason: rmprompt.owe(p, reason, now))
        if res is None:
            return None  # it left the prompt since the capture
        if not res['answered']:
            rmprompt.settle(p)
            if not res['keys'] or res['keys'][-1] != 'Enter':
                # the screen changed, or another answer held the pane: look again before the bot gets it
                if not rmprompt.on_prompt(self.cap(p['id'])[0]):
                    return None
            line = self.rm_stuck(p, repo, rmprompt.note(res))
            rmprompt.set_stuck(p, now)
            return line
        rmprompt.count(p, now)
        said = self.rm_tell(p, now, fresh=True)
        return f"{where}: {rmprompt.note(res)}" + (f"; {said}" if said else '')

    def rm_tell(self, p, now, fresh=False):
        """Send the message that the worker of p is owed. fresh: right after the answer. Later
        passes come here first: a Claude that works again was told by someone else."""
        from . import tick
        rec = rmprompt.owed(p)
        if not rec:
            return None
        where = f"{p['id']} {p['window']}"
        if not fresh:
            if p.get('command') in SHELLS:  # the Claude ended
                rmprompt.settle(p)
                return None
            screen = self.cap(p['id'])[0] if p.get('claude') else ''  # now, not the pass's capture
            if not screen.strip() or rmprompt.on_prompt(screen):
                return None  # a failed read, or a prompt that the next pass answers: still owed
            if tick.BUSY_RE.search('\n'.join(screen.rstrip('\n').split('\n')[-40:])):
                rmprompt.settle(p)
                return None
        try:
            self.tell(p['id'], rmprompt.tell_text(rec.get('reason') or ''))
        except Exception as e:
            why = f"{type(e).__name__}: {str(e)[:200]}"
            if now - rec['owed'] < rmprompt.TELL_WAIT:
                return f"{where}: the message after the No did not arrive ({why}): tries again"
            line = self.rm_stuck(p, rm_repo(p), "the swarm answered Claude's rm permission prompt with No, but the "
                                 f"message that says how to go on did not reach the worker: {why}")
            rmprompt.settle(p)  # only after the bot was told
            return line
        rmprompt.settle(p)
        return f"{where}: told the worker to remove the literal path"

    @staticmethod
    def rm_pr(p):
        from . import tick
        return p.get('pr') or tick.window_pr(p.get('window'))

    def rm_stuck(self, p, repo, what):
        """The swarm cannot get this worker on: once per screen to the bot of its board. The
        platform board's is swarmbot (diagnose, with an incident). Another board's owner bot is
        told through its needs-input hook; when that fails, swarmbot gets it."""
        from . import stophook
        n = self.rm_pr(p)
        if not repo or repo == stophook.REPO:
            return self.diagnose('rm-prompt', p, n, what)
        key = f"watch-rm-stuck:{repo}#{n}:{rmprompt.key(p)}:{p['hash']}"
        if self.seen(key):
            return None
        said = self.tell_bot('needs-input', repo, n, question=(
            f"The worker of {repo}#{n} in tmux pane {p['id']} ({p['window']}) is stopped: {what}. Look at the pane "
            f"and get the worker going again. (screen {p['hash']})"))
        if said is not True and said != 'already sent':
            # no PR number here: swarmbot's wake reads a bare number as a platform PR
            return self.diagnose('rm-prompt', p, None, f"{repo}#{n}: {what}; its board's bot was not told: {said}")
        self.mark(key)
        return f"{p['id']} {p['window']}: {what}: told the bot of {repo}"

    @staticmethod
    def _rm(pane, n, repo, before):
        """Answer Claude's rm prompt on pane with No (rmprompt.answer_pane, logged)."""
        return rmprompt.answer_pane(pane, 'pane-watch', pr=n, repo=repo, before=before)

    def limit(self, p, n, tag, where, now):
        """Claude's usage-limit screen (tangentswarm #611). It is a wait, not a menu: Claude
        continues by itself at the reset time on the screen. Before that time plus LIMIT_GRACE
        (LIMIT_WAIT after the screen came, when it names no time) nothing is done: no keys and
        no incident; the report notes the reset. After it, the screen is a stall: swarmbot and
        one incident (diagnose: once per screen), only when a new capture still shows the same
        screen (the worker may have gone on since the capture)."""
        info = usagelimit.on_screen('\n'.join((p.get('screen') or '').rstrip('\n').split('\n')[-40:])) or {}
        anchor = p.get('changed_at') or now
        at = usagelimit.reset_at(info, anchor)
        reset = info.get('reset') or 'no reset time on the screen'
        due = (at if at is not None else anchor + LIMIT_WAIT) + LIMIT_GRACE
        p.update(limit_reset=reset, limit_reset_at=at, limit_due_at=due)
        if now < due:
            p['note'] = f"waits for its usage limit to reset ({reset})"
            return None
        what = (f"the usage-limit screen is still there {int((now - (at if at is not None else anchor)) // 60)} min "
                f"after its reset ({reset}): Claude did not continue")
        if self.dry:
            return f"would diagnose {tag}{where}: {what}"
        screen2, _ = self.cap(p['id'])  # the worker may have gone on since the capture
        if screen_hash(screen2) != p['hash']:
            return None
        return self.diagnose('limit', p, n, what)

    def nudge(self, p, n, tag, where, detail, now):
        """A worker idle with uncommitted or unpushed work (tangentswarm #479). In methodology
        #333, #334, #344 and #345 each worker had ended its turn while its own test run still
        waited for a test slot: it pushes only on green tests, and Claude Code resumes it when
        the run ends. So: while its own processes run in the worktree, the watcher waits, up to
        BUSY_WAIT s of an unchanged screen. Then one nudge. swarmbot is woken (with an incident)
        only when the worker is still idle in the same state NUDGE_WAIT s after the nudge, and
        no process of its own runs then (BUSY_WAIT does not end that wait: the watchdog kills a
        hung test run); a nudge that works wakes no one."""
        head = p['wt'].get('head')
        key = f"watch-nudge:{p['id']}:{head}:{detail}"
        told = f"watch-stuck:{p['id']}:{head}:{detail}"
        if self.seen(key) and self.seen(told):
            return None
        left = self.procs(p['wt'].get('top') or p.get('path'))
        nudged = self.seen(key)
        # tangentswarm #909: a push asked for now would be untested. test-slot ends a job at its max
        from .parking import TEST_SLOT_RE
        if any(TEST_SLOT_RE.search(cmd) for _, cmd in left) or self.slot_runs(p):
            p['note'] = f"idle with {detail}, but its test-slot job waits or runs: waits"
            return None
        # BUSY_WAIT bounds only the wait before the nudge; swarmbot is never woken while a
        # process of the worker's own still runs (Codex on PR #484; the watchdog kills hung runs)
        if left and (nudged or (p.get('unchanged_s') or 0) < BUSY_WAIT):
            p['note'] = f"idle with {detail}, but {len(left)} process(es) of its own still run in its worktree: waits"
            return None
        if not nudged:
            self.tell(p['id'], NUDGE.format(n=n or '?', bits=detail))
            self.mark(key)
            self.nudged[key] = now
            return f"{tag}{where}: idle with {detail}: nudged"
        since = self.nudged.setdefault(key, now)  # a restarted watcher waits a full NUDGE_WAIT again
        if now - since < NUDGE_WAIT:
            return None
        self.stuck(p, n, where, f"idle with {detail} in its worktree {NUDGE_WAIT // 60} min after a nudge",
                   'nudged the worker to commit and push')
        self.mark(told)  # Codex on PR #129: only after the escalation went through
        self.nudged.pop(key, None)
        return f"{tag}{where}: idle with {detail} {NUDGE_WAIT // 60} min after the nudge: swarmbot told"

    def run_handoff(self, p, n, tag, where, detail, now):
        head = p['wt'].get('head') or ''
        key = f"watch-handoff:{n}@{head}"
        if self.seen(key):
            return None
        t = self.transcript(p['wt']['top'])
        if not t:  # Codex on PR #52: no handoff without the Stop hook's question check
            nt = f"watch-handoff-nt:{n}@{head}"  # a later pass with a transcript still hands off
            if self.seen(nt):
                return None
            self.wake(f"#{n}: the worker is idle with its card {detail}, but no transcript was found for "
                      "the Stop hook's question check", nt, pr=n,
                      detail={'pane': p['id'], 'window': p['window'], 'path': p.get('path')})
            self.mark(nt)
            return f"{tag}{where}: finished but {detail}: no transcript for the question check: woke swarmbot"
        first = self.tries.setdefault(key, now)
        box = self.jobs.get(key)
        started = box is None
        if started:  # Codex on PR #129: in its own thread, so a slow handoff (the branch lock, a
            top = p['wt']['top']  # MinBot check) never holds up the watchdog and the other panes
            box = self.jobs[key] = self.spawn(lambda: self.handoff(top, t))
        if 'res' in box:
            del self.jobs[key]
            res = box['res'] or {}
        elif now - first < HANDOFF_WAIT:
            return f"{tag}{where}: finished but {detail}: running the handoff" if started else None
        else:
            res = {'done': False, 'why': 'still running'}
        log = str(res.get('log') or res.get('why') or 'nothing was due')[:300]
        if res.get('state') == 'held':  # tangentswarm #404: the card went to a hold column: handled
            # Codex on PR #418: no handoff happened, so the key is not marked: when the card comes
            # back to In Progress at the same head, the handoff runs then
            self.tries.pop(key, None)
            parked = self.park_held(p, n, tag, where, 'card held')
            return f"{tag}{where}: finished; the handoff found the card held ({log})" + \
                ('; parking the worker' if parked else '')
        if res.get('done'):
            self.tries.pop(key, None)
            self.finding(f"missed-handoff:{n}@{head[:12]}", f"#{n}: the Stop hook missed a finished worker",
                         f"The worker of #{n} ({where}) was idle with a clean, pushed head {head[:8]} and the card "
                         f"still {detail}.", fix=f"The pane watcher ran the handoff itself: {log}")
            self.mark(key)
            return f"{tag}{where}: finished but {detail}: ran the handoff (the Stop hook missed it): {log}"
        if now - first < HANDOFF_WAIT:
            return f"{tag}{where}: finished but {detail}: the handoff did not finish ({log}): tries again"
        self.jobs.pop(key, None)  # a thread still running is left to finish; no new one for this head
        self.stuck(p, n, where, f"idle with a clean, pushed head {head[:8]} and the card {detail}, but the "
                   f"handoff did not finish in {HANDOFF_WAIT // 60} min: {log}", 'the pane watcher tried the handoff')
        self.tries.pop(key, None)
        self.mark(key)  # Codex on PR #129: only after the escalation went through
        return f"{tag}{where}: the handoff did not finish in {HANDOFF_WAIT // 60} min ({log}): woke swarmbot"

    def rework(self, p, n, tag, where, detail, now):
        """tangentswarm #826 (platform #1227): a worker idle on a head that the Merging place
        sent back to In Progress. No handoff: that would send the same failing head through
        Merging again. When the failure report still waits in the revive queue (the send was
        refused, or its text was cleared from the input box), it is delivered now; a refusal
        is tried again every REWORK_RETRY s, and a report not delivered HANDOFF_WAIT s after the
        first try goes to swarmbot once. A delivered report, or one that another delivery
        sends now (Codex on PR #827: redeliver gives None): the fix is left to the worker."""
        head = p['wt'].get('head') or ''
        key = f"watch-rework:{n}@{head}"
        told = f"watch-rework-stuck:{n}@{head}"
        if self.seen(told):
            return None
        last = self.reworked.get(key)
        if last is not None and now - last < REWORK_RETRY:
            return None
        res = self.redeliver(n)  # reads the revive queue right before the send (class 1)
        if res is None:
            self.reworked.pop(key, None)
            self.tries.pop(key, None)
            p['note'] = f"{detail}: its worker has the failure report; the fix is left to it"
            return None
        rc, said = res
        if rc == 0:
            self.reworked.pop(key, None)
            self.tries.pop(key, None)
            return f"{tag}{where}: idle, {detail}: delivered the failure report it never got ({said})"
        self.reworked[key] = now
        first = self.tries.setdefault(key, now)
        if now - first < HANDOFF_WAIT:
            return f"{tag}{where}: idle, {detail}: the failure report did not reach it ({said}): it stays queued"
        self.stuck(p, n, where, f"idle on head {head[:8]}, which the Merging place sent back, and its failure "
                   f"report did not reach it in {HANDOFF_WAIT // 60} min: {said}",
                   'the pane watcher tried to deliver the failure report')
        self.mark(told)  # only after the escalation went through
        self.tries.pop(key, None)
        self.reworked.pop(key, None)
        return f"{tag}{where}: the failure report did not reach it in {HANDOFF_WAIT // 60} min ({said}): woke swarmbot"

    def park_held(self, p, n, tag, where, detail):
        """tangentswarm #404: a worker idle with a clean, pushed head on a held card (Deferred,
        Blocked, Discuss, Triage: board.HOLD_COLS) is handled. It is parked (parking.park in its
        own thread); no handoff runs and no incident is filed (platform #458-#463: methodology
        #295-#306). Nothing is recorded as done: while a park of the pane runs, the pass waits;
        a park that failed, or a Claude that runs idle there again, is parked on the next pass."""
        key = f"watch-park:{p['id']}"
        box = self.jobs.get(key)
        if box is not None and 'res' not in box:
            return None  # the park still runs
        res = (self.jobs.pop(key, None) or {}).get('res')
        again = f"; the last park did not park it ({res.get('note') or res.get('why')})" \
            if res and not res.get('ok') else ''
        pane, why = p['id'], f"#{n}: {detail}: a clean, pushed head on a held card"

        def go():
            ok, note = self.park(pane, n, why)
            return {'ok': ok, 'note': note}
        self.jobs[key] = self.spawn(go)
        return f"{tag}{where}: idle ({detail}): handled, parking the worker{again}"

    @staticmethod
    def _resume(pane, n):
        """Answer Claude's resume dialog on pane (resumedialog.answer_pane, logged)."""
        return resumedialog.answer_pane(pane, 'pane-watch', pr=n)

    @staticmethod
    def _trust(pane, n, wt):
        """Answer Claude's trust prompt on pane with Yes (trustprompt.answer_pane, logged)."""
        return trustprompt.answer_pane(pane, 'pane-watch', wt, pr=n)

    @staticmethod
    def _park(pane, n, why):
        """Park the Claude of pane (parking.park: the session is recorded, then /exit; the
        window and its shell stay). Returns (ok, note)."""
        from . import parking, stophook
        return parking.park(pane, repo=stophook.REPO, pr=n or '', why=why)

    def stuck(self, p, n, where, what, tried):
        """A worker the watcher cannot hand off: once to the board's bot (swarmbot, for the
        platform board) and an incident ticket (Michal, tangentswarm #120)."""
        key = f"stuck:{n}:{p['id']}:{(p['wt'] or {}).get('head')}"
        why = f"#{n or '?'} ({where}): {what}"
        self.wake(why, key, pr=n, detail={'pane': p['id'], 'window': p['window'], 'path': p.get('path')})
        self.finding(key, f"#{n or '?'}: a stopped worker the pane watcher could not hand off",
                     f"{why}.", fix=f"{tried[0].upper() + tried[1:]}; swarmbot was woken to diagnose and fix it "
                     "(tokens spent on the fix).")

    @staticmethod
    def _held(p, n):
        """tangentswarm #475: the one park rule (parking.hold_reason): why this worker must
        keep running (its PR holds the Merging place with an open worker job, or its Claude has
        a test-slot run in flight), or None."""
        from . import livestate, parking, stophook
        return parking.hold_reason(stophook.REPO, n, cwd=p.get('path'), table=livestate.procs(),
                                   root=p.get('pane_pid'))

    def exit(self, p, tag, where, why):
        held = self.held(p, p.get('pr'))
        if held:  # tangentswarm #475 (platform #864: /exit at 1:01 AM while its test run went on)
            if self.said_held.get(p['id']) == held:  # one log line per spell, not one a minute
                return None
            self.said_held[p['id']] = held
            return f"{tag}{where}: idle ({why}), but not closed: {held}"
        if not self.shell_root(p.get('pane_pid')):
            if self.seen(f"watch-noexit:{p['id']}"):
                return None
            self.mark(f"watch-noexit:{p['id']}")
            return f"{tag}{where}: idle ({why}), but Claude is the pane's own process: /exit would close the window"
        self.tell(p['id'], '/exit')
        return f"{tag}{where}: idle ({why}): sent /exit, the window stays"

    def diagnose(self, kind, p, n, what):
        key = f"{kind}:{p['id']}:{p['hash']}"
        if self.seen('watch-diagnose:' + key):
            return None
        capture_tail = '\n'.join((p.get('screen') or '').rstrip('\n').split('\n')[-60:])
        why = f"pane {p['id']} {p['window']}{' #' + str(n) if n else ''}: {what}"
        self.wake(why, key, pr=n, detail={'pane': p['id'], 'window': p['window'], 'path': p.get('path'),
                                          'capture': capture_tail})
        self.finding(key, f"{kind} in {p['window']}", f"{why}.\n\nPane capture:\n```\n{capture_tail[-3000:]}\n```")
        self.mark('watch-diagnose:' + key)
        return f"{why}: woke swarmbot to diagnose"

    @staticmethod
    def _menu(screen):
        from . import tick
        return tick.menu_line(screen or '')

    def save_report(self, now):
        if not self.report or self.dry:  # a dry run never replaces the daemon's report
            return
        rows = {k: {f: v for f, v in p.items() if f not in ('wt',)} | {'wt': p.get('wt')}
                for k, p in self.latest.items()}
        try:
            self.report.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.report.with_name(f'.{self.report.name}.{os.getpid()}')
            tmp.write_text(json.dumps({'at': now, 'panes': rows}, default=str))
            os.replace(tmp, self.report)
        except OSError:
            pass


def queue_path():
    from . import alerts
    return Path(alerts.STATE).with_name('panewatch-incidents.json')  # read at call time: tests move STATE


@contextlib.contextmanager
def queue_locked():
    """The pane watcher's incident queue, read under its lock and held until the block ends:
    {queued: [finding], tried: {ikey, findings, next} or None}."""
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                d = json.loads(path.read_text())
            except (OSError, ValueError):
                d = {}
            if not isinstance(d, dict):
                d = {}
            d['queued'] = list(d.get('queued') or [])
            d['path'] = str(path)
            yield d
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def save_queue(d):
    """Write the queue atomically. Call it inside queue_locked."""
    path = Path(d['path'])
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}')
    tmp.write_text(json.dumps({k: v for k, v in d.items() if k != 'path'}, indent=1, sort_keys=True))
    os.replace(tmp, path)


def combined(fs):
    """(title, what, fix) of the one incident for the findings fs. One finding keeps its own
    title and text; several are listed in one body, each with what the watcher did."""
    if len(fs) == 1:
        return fs[0]['title'], fs[0]['what'], fs[0].get('fix')
    head = (f"The pane watcher (tangentswarm #40) found {len(fs)} new finding(s) "
            f"(tangentswarm #180: one combined incident per pass):\n\n")
    per = (INCIDENT_BODY_MAX - len(head)) // len(fs) - 2  # every finding gets its share: none is cut off

    def row(i, f):
        tail = (f"\n\nWhat the pane watcher did: {(f.get('fix') or 'Pending.')[:600]}"
                f"\n\nFinding key `{f['key'][:200]}`.")
        top = f"### {i}. {f['title'][:200]}\n"
        return top + f['what'][:max(0, per - len(top) - len(tail))] + tail
    what = head + '\n\n'.join(row(i, f) for i, f in enumerate(fs, 1))
    title = f"pane watcher: {len(fs)} findings: {fs[0]['title']} (+{len(fs) - 1} more)"[:120]
    return title, what, 'Each finding above says what the pane watcher did.'


def read_report(path=None):
    try:
        return json.loads((path or REPORT).read_text())
    except (OSError, ValueError):
        return {'at': None, 'panes': {}}
