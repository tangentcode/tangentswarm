"""Agent status reports (tangentswarm #53): an agent tells the swarm it is done, needs input,
is blocked or is working, through swarm-agent's report_status tool over MCP HTTP.

Michal 2026-11-15 7:54 PM ET: "We want an agent to be able to message us and tell us that it's
done, rather than having to wait one minute and then see if its screen has changed ... any
agent should be able to tell us. And it should do it through the MCP server over HTTP."

Two halves:
  accept()   the HTTP side (swarm-agent). It checks the report, writes one events DB row
             ('agent-report', the action is the state) and queues the spool op 'report'.
             The agent needs only the HTTP endpoint: no tmux, no files on its machine.
  execute()  the daemon side (swarm-promoted serves the spool outside swarm-workers.slice,
             where gh works). It checks the identity, acts, and writes one more events DB row
             ('agent-report', '<state> handled') with what it did.

Identity: a report names its PR and its tmux window. The window must be the one the swarm
gives that PR (swarm_parking.resolve), and an MCP session is bound to one PR@window.

Actions:
  done         the worktree must be clean and pushed (else the worker is told why, and it
               keeps running). The Stop-hook handoff advances the card (ready, "@codex
               review", Auto Review; a Codex-clean head gets the MinBot check). Then the
               Claude is closed with /exit once idle (slots park: the window and its shell
               stay, the session is kept for swarm-revive).
  needs-input  the question goes on the PR and on its issue (with the Stop hook's QUESTION_MARK,
               so the MinBot pass waits; questioncard, tangentswarm #156: it stands on its own,
               names a conflict with main, and a brief-only PR body gets a summary), the card
               moves to Needs Input, and the Claude is closed
               with /exit (a dirty worktree is fine). When Michal comments on the PR, or
               moves the card to Active or In Progress, swarm-webhook resumes it once with
               his answer (tangentswarm #176).
  blocked      the blocker goes on the PR and its issue the same way and the card moves to Needs Input; the Claude
               keeps running, so a reply can unblock it.
  working      the row only (progress).

The #40 watchdog's pane capture is the fallback only: last_report(pr) tells it that an agent
reported recently, so it does not guess from an unchanged screen.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from . import localcfg, questioncard

STATES = ('done', 'needs-input', 'blocked', 'working')
ALIASES = {'needs_input': 'needs-input', 'question': 'needs-input', 'input': 'needs-input',
           'blocker': 'blocked', 'status': 'working', 'progress': 'working'}
EVENT = 'agent-report'
TEXT_MAX = 4000
CLOSE_WAIT = 600   # s the daemon waits for the reporting Claude to end its turn (< spool.RUN_STALE)
POLL = 3
WINDOW_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:+-]{0,99}')
BLOCKED_MARK = '<!-- swarm-blocked -->'


class ReportError(ValueError):
    """A report the swarm refuses (bad state, PR or window, or a missing question)."""


def state_of(state):
    s = (state or '').strip().lower().replace(' ', '-')
    s = ALIASES.get(s, s)
    if s not in STATES:
        raise ReportError(f"state must be one of {', '.join(STATES)} (got {state!r})")
    return s


def check(state, pr, window, message=None, question=None):
    """The normalized report {state, pr, window, message, question}, or ReportError."""
    s = state_of(state)
    try:
        n = int(str(pr).lstrip('#'))
    except (TypeError, ValueError):
        raise ReportError(f"pr must be your PR number (got {pr!r})") from None
    if n <= 0:
        raise ReportError(f"pr must be your PR number (got {pr!r})")
    w = (window or '').strip()
    if not WINDOW_RE.fullmatch(w):
        raise ReportError("window must be your tmux window name (tmux display-message -p '#W')")
    message = (message or '').strip()[:TEXT_MAX]
    question = (question or '').strip()[:TEXT_MAX]
    if s == 'needs-input' and not (question or message):
        raise ReportError('needs-input needs the question: pass question="..."')
    if s == 'needs-input' and questioncard.pointer_only(question or message):
        raise ReportError(f'the question only points elsewhere: {questioncard.HOW}')
    if s == 'needs-input' and questioncard.asks_nothing(question or message):  # tangentswarm #442
        raise ReportError(questioncard.NO_QUESTION)
    if s == 'blocked' and not message:
        raise ReportError('blocked needs the reason: pass message="..."')
    return dict(state=s, pr=n, window=w, message=message, question=question or (message if s == 'needs-input' else ''))


# -- the events DB -------------------------------------------------------------------------

def log(action, pr, actor, notes=(), error=None, detail=None):
    """One events DB row (source 'mcp'). Uses #32's log_event when it is there, else the
    webhook EventStore's plain add(). Never raises: a report must not fail on its log."""
    from . import eventdb
    notes = [str(x)[:2000] for x in notes]
    try:
        if hasattr(eventdb, 'log_event'):
            return eventdb.log_event(EVENT, source='mcp', action=action, pr=pr, actor=actor, notes=notes,
                                     error=error, detail=detail)
        return eventdb.store().add('event', None, EVENT, decisions=[action], notes=[f"{actor}: {action}"] + notes,
                                   error=error, pr=pr)
    except Exception:
        return None


def reports(pr=None, since=0.0, path=None):
    """The 'agent-report' rows (oldest first), of one PR and newer than since (epoch s)."""
    from . import eventdb
    st = eventdb.EventStore(path) if path else eventdb.store()
    where, args = "event=? AND received>=?", [EVENT, since]
    if pr is not None:
        where += " AND pr=?"
        args.append(int(pr))
    return st.rows(where, tuple(args))


def _act(r):
    """The action of a report row: the state ('done', ...) or '<state> handled' and so on."""
    return r.get('action') or next(iter(json.loads(r.get('decisions') or '[]')), '') or ''


def last_report(pr, within=3600, now=None, path=None):
    """The newest report an agent sent for PR pr in the last `within` s (not the daemon's
    'handled' rows), or None. The #40 watchdog asks this before it guesses from the pane."""
    now = time.time() if now is None else now
    for r in reversed(reports(pr, now - within, path)):
        if _act(r) in STATES:
            return r
    return None


PENDING_TTL = 3600  # s: a report the daemon never handled stops holding the handoff


def pending_input(pr, within=PENDING_TTL, now=None, path=None):
    """The needs-input or blocked report of PR pr that the daemon has not handled yet, or
    None. The Stop-hook handoff waits for it (Codex on PR #54: spool requests run in
    parallel, so the handoff could move the card to Ready before the question was posted).
    The newest row that is not 'working' decides; the row is written before the agent gets
    its answer, so it is there before the agent's turn can end."""
    now = time.time() if now is None else now
    try:
        rows = reports(pr, now - within, path)
    except Exception:
        return None
    for r in reversed(rows):
        a = _act(r)
        if a == 'working':
            continue
        return r if a in ('needs-input', 'blocked') else None
    return None


# -- the HTTP side -------------------------------------------------------------------------

def accept(state, pr, window, message=None, question=None, agent=None, principal=None, submit=None, worktree=None):
    """Check, log and queue one report. Returns the answer for the agent. worktree (tangentswarm
    #453): the reporting worker's own worktree, when the caller knows it (the needs_input
    tool). The daemon finds the window by it when the registry and GitHub do not give one."""
    rep = check(state, pr, window, message, question)
    detail = dict(rep, agent=agent, principal=principal)
    if worktree:
        detail['worktree'] = str(worktree)
    text = rep['question'] if rep['state'] == 'needs-input' else rep['message']
    row = log(rep['state'], rep['pr'], rep['window'], [text] if text else [], detail=detail)
    if rep['state'] == 'working':
        return dict(ok=True, state='working', pr=rep['pr'], event=row, next='noted; keep working')
    if submit is None:
        from . import spool
        submit = spool.submit
    try:
        q = submit('report', '', **dict(detail, event=row))
    except Exception as e:
        log(f"{rep['state']} not queued", rep['pr'], rep['window'], error=f'{type(e).__name__}: {str(e)[:300]}')
        return dict(ok=False, state=rep['state'], pr=rep['pr'], event=row,
                    error=f'the report was logged but its action was not queued: {type(e).__name__}: {e}')
    stop = ('; run nothing after this report: no background task, polling loop or watcher may be left '
            '(stop any you started first), or the close cannot /exit')  # tangentswarm #307
    nxt = {'done': 'end your turn now: once you are idle the swarm hands off the PR and closes this Claude '
                   'with /exit (the window stays)' + stop,
           'needs-input': 'end your turn now: the question goes on the ticket, the card moves to Needs Input, '
                          f'and this Claude is closed until {localcfg.HUMAN} answers; the answer resumes you' + stop,
           'blocked': 'the blocker goes on the ticket and the card moves to Needs Input; wait for a reply'}
    return dict(ok=True, state=rep['state'], pr=rep['pr'], event=row, queued=q.get('queued'), next=nxt[rep['state']])


# -- the daemon side -----------------------------------------------------------------------

class Reporter:
    """Runs one report. Every outside call is injectable for tests."""

    def __init__(self, g=None, sh=None, resolve=None, running=None, handoff=None, park=None, exit_claude=None,
                 tell=None, pushed_head=None, sleep=time.sleep, clock=time.monotonic, close_wait=CLOSE_WAIT,
                 slots_path=None, lock=None, merges=None, owner=None):
        self._g, self.sh = g, sh
        self._owner = owner
        self._merges = merges
        self._resolve, self._running, self._handoff = resolve, running, handoff
        self._park, self._exit, self._tell, self._pushed = park, exit_claude, tell, pushed_head
        self.sleep, self.clock, self.close_wait = sleep, clock, close_wait
        self.slots_path = slots_path
        self._lock = lock
        self.lines = []

    # outside calls
    @property
    def g(self):
        if self._g is None:
            from .stophook import hr_gate
            self._g = hr_gate()
        return self._g

    def run_sh(self, argv):
        if self.sh:
            return self.sh(argv)
        from . import tick
        return tick.sh(argv, check=True)

    def resolve(self, pr, wt=None):
        """(window, worktree, branch) the swarm gives PR pr. wt (tangentswarm #453): the
        worktree the report came from; slots.resolve uses it when the registry and GitHub fail."""
        if self._resolve:
            return self._resolve(pr, wt) if wt else self._resolve(pr)
        from . import slots
        sp = slots.parking()
        window, wt, branch, _ = slots.resolve(sp, slots.make_host(sp), pr, wt=wt)  # tangentswarm #168
        return window, str(wt), branch

    def claude(self, wt):
        from . import slots
        return next((c for c in (self._running or slots.running)() if c.get('cwd') == str(wt)), None)

    def pushed_head(self, wt):
        from . import stophook
        return (self._pushed or stophook.pushed_head)(wt)

    def handoff(self, wt):
        if self._handoff:
            return self._handoff(wt)
        from . import stophook
        return stophook.run(wt, g=self.g, sh=self.sh, force=True)  # tangentswarm #120: done even with no new push

    def tell(self, pr, text):
        try:
            if self._tell:
                return self._tell(pr, text)
            from . import slots
            return slots.tell_worker(pr, text, out=self.say)
        except Exception as e:
            self.say(f"#{pr}: could not tell the worker: {type(e).__name__}: {str(e)[:160]}")
            return False

    def say(self, line):
        self.lines.append(line)

    # the report
    def identify(self, rep):
        """(worktree, branch); raises ReportError when the window is not the PR's window."""
        try:
            window, wt, branch = self.resolve(rep['pr'], rep.get('worktree'))
        except Exception as e:
            raise ReportError(f"#{rep['pr']}: no swarm window or worktree: {str(e)[:200]}") from None
        if window != rep['window']:
            raise ReportError(f"#{rep['pr']} belongs to window {window}, not {rep['window']}: report refused")
        return wt, branch

    def card(self, branch, wt=None):
        """The board row of the PR of worktree wt (tangentswarm #168: by the worktree, also when
        it is on a speculative -vN copy), else of branch."""
        from . import stophook
        found = stophook.find_pr(self.g, branch, issues=True, cwd=wt)
        if not found:
            raise ReportError(f"no open PR on the board has branch {branch}"
                              + (f" or worktree {Path(str(wt)).name}" if wt else ''))
        return found

    def run(self, rep):
        wt, branch = self.identify(rep)
        n, item, col, _, issues = self.card(branch, wt)
        if n != rep['pr']:
            raise ReportError(f"worktree {Path(str(wt)).name} (branch {branch}) is PR #{n}, not #{rep['pr']}: "
                              "report refused")
        getattr(self, 'do_' + rep['state'].replace('-', '_'))(rep, wt, branch, item, col, issues)
        return self.lines

    def do_done(self, rep, wt, branch, item, col, issues):
        n = rep['pr']
        b, head = self.pushed_head(wt)
        if not b or len(head or '') != 40:
            self.say(f"#{n} reported done, but it is not finished: {head}; the Claude keeps running")
            self.tell(n, f"Coordinator: your done report for #{n} was refused: {head}. Commit and push, "
                         "then call report_status(state='done') again.")
            return
        line = self.handoff(wt)
        self.say(f"#{n} done at {head[:7]}: " + (line or 'the handoff had nothing to do (already handed off)'))
        self.close(rep, wt, branch, head, strict=True)

    def post(self, rep, wt, branch, item, issues, kind, text, mark):
        """Post text on the PR and on its first issue, once each (keyed by its hash, never by
        the card column: Codex on PR #54), and move the card to Needs Input unless it is there
        already. The comment stands on its own and a brief-only PR body gets a summary first
        (tangentswarm #156).

        tangentswarm #168: a question never silently disappears. The card moves first (from
        Ready too: stophook.ASK_COLS). A comment that fails does not stop the others: when
        the PR comment fails, the issue comment still carries the question. Any failure, and a
        card in a column the swarm does not move from, is reported once to the board's owning
        bot (swarmbot) with the question. Codex on #171: the move is remembered (stophook.MOVED,
        MOVE_FAILED). A move that failed is retried by the next report of the same question,
        even when its comments are posted. A question whose card went to Needs Input and has left
        it since (answered) is never moved back, and not posted again: then it returns None, so
        that do_needs_input does not close the worker that got the answer. Returns False when
        nothing was moved or posted."""
        from . import board, questioncard as qc, stophook
        n = rep['pr']
        key = f"{kind[0]}:{branch}:{hashlib.sha1(text.encode()).hexdigest()[:12]}"
        failed = []
        with stophook.branch_lock(wt):  # the Stop hook's own question path holds it too
            col = self.card(branch, wt)[2]  # under the lock: the Stop hook may have moved it
            todo = [t for t in qc.targets(n, issues) if not stophook.seen(key + t[2])]
            if stophook.answered(key, col):
                self.say(f"#{n}: this {kind} went to Needs Input before and the card is now in {col} "
                         "(answered): not moved again, not posted again")
                return None  # not False (a failed ask) and not True: the worker is not closed again
            retry_move = stophook.seen(key + stophook.MOVE_FAILED) and not stophook.seen(key + stophook.MOVED)
            if not todo and not (retry_move and col in stophook.ASK_COLS):
                self.say(f"#{n}: this {kind} was already posted")
                return True
            if col not in stophook.ASK_COLS + (board.NEEDS_INPUT,):
                self.say(f"#{n} reported {rep['state']}, but its card is in {col}: not moved, not posted")
                self.tell_owner(n, key, f"#{n} reported {rep['state']} while its card is in {col}; the swarm does "
                                        f"not move it from there, so the {kind} is not on the ticket: {text}")
                return False
            moved = col != board.NEEDS_INPUT
            if moved:
                try:
                    stophook.move_card(self.g, item, board.NEEDS_INPUT, self.run_sh, n=n)
                except Exception as e:
                    moved = False
                    failed.append(f"the move to Needs Input: {type(e).__name__}: {str(e)[:160]}")
                    stophook._mark_seen(key + stophook.MOVE_FAILED)
            if moved or col == board.NEEDS_INPUT:
                stophook._mark_seen(key + stophook.MOVED)
            if not todo:  # Codex on #171: the comments went out before, but the move failed then
                self.say(f"#{n}: this {kind} was already posted; " + ('moved the card to Needs Input now'
                                                                      if moved else 'the card was NOT moved'))
                if failed:
                    self.tell_owner(n, key + ':move', f"#{n} {rep['state']}: the {kind} is posted, but "
                                    + '; '.join(failed) + f". The card is still in {col}. The {kind}: {text}")
                return True
            try:
                pr = qc.info(self.g, n, stophook.REPO)
            except Exception as e:  # the comment still goes out, with less context
                pr = {}
                failed.append(f"the PR details: {type(e).__name__}: {str(e)[:160]}")
            self.summarize(n, pr, issues, kind)
            try:
                _, head = self.pushed_head(wt)
                conflict = qc.conflicts(pr, wt, head, self._merges or stophook.merges_onto_main)
            except Exception:
                conflict = None
            body = qc.body(mark, n, text, pr, issues, conflict, kind, how='reported with report_status')
            posted = []
            for noun, number, suffix in todo:
                try:
                    self.run_sh(qc.comment_argv(noun, number, stophook.REPO, body))
                except Exception as e:
                    failed.append(f"the comment on {'issue ' if noun == 'issue' else ''}#{number}: "
                                  f"{type(e).__name__}: {str(e)[:160]}")
                    continue
                stophook._mark_seen(key + suffix)
                posted.append((noun, number))
        on = ' and '.join(f"{'issue ' if noun == 'issue' else ''}#{number}" for noun, number in posted)
        self.say(f"#{n} {rep['state']}: " + ('moved the card to Needs Input and ' if moved else
                                             'the card was already in Needs Input; ' if col == board.NEEDS_INPUT
                                             else 'the card was NOT moved; ')
                 + (f"posted the {kind} on {on}" if posted else f"the {kind} was NOT posted")
                 + (' (it also conflicts with main: the worker fixes that after the answer)' if conflict else ''))
        if failed:
            self.say(f"#{n}: failed: " + '; '.join(failed))
            self.tell_owner(n, key, f"#{n} {rep['state']}: " + '; '.join(failed)
                            + (f". Posted on {on} instead." if posted else '. Nothing was posted.')
                            + (' The card is in Needs Input.' if moved or col == board.NEEDS_INPUT else
                               f' The card is still in {col}.') + f" The {kind}: {text}")
        return bool(moved or posted or col == board.NEEDS_INPUT)

    def tell_owner(self, n, key, text):
        """Report a failed ask once (per PR and question) to the board's owning bot: swarmbot
        for the platform board (alerts.alert, tangentswarm #168). Never raises."""
        try:
            sent = (self._owner or owner_alert)(text, f"ask-failed:{n}:{key}", n)
        except Exception as e:
            self.say(f"#{n}: the failure was not reported: {type(e).__name__}: {str(e)[:160]}")
            return False
        if sent:
            self.say(f"#{n}: reported the failure to swarmbot")
        return sent

    def summarize(self, n, pr, issues, kind):
        """A short summary at the top of a brief-only PR body (tangentswarm #156). A failed
        edit is said, never fatal: the question must still be posted."""
        from . import questioncard as qc, stophook
        try:
            if qc.summarize(n, pr, issues, stophook.REPO, self.run_sh, kind):
                self.say(f"#{n}: the PR body was only the brief: added a short summary at the top")
        except Exception as e:
            self.say(f"#{n}: the summary was not added to the PR body: {type(e).__name__}: {str(e)[:160]}")

    def do_needs_input(self, rep, wt, branch, item, col, issues):
        from . import stophook
        if not self.post(rep, wt, branch, item, issues, 'question', rep['question'], stophook.QUESTION_MARK):
            return
        _, head = self.pushed_head(wt)
        self.close(rep, wt, branch, head if len(head or '') == 40 else '', strict=False)

    def do_blocked(self, rep, wt, branch, item, col, issues):
        from . import stophook
        n = rep['pr']
        if self.post(rep, wt, branch, item, issues, 'blocker', rep['message'], f"{stophook.QUESTION_MARK}\n{BLOCKED_MARK}"):
            self.say(f"#{n}: the Claude keeps running")

    def do_working(self, rep, *_):
        self.say(f"#{rep['pr']} working")

    # /exit, keeping the window
    def resume_lock(self, window):
        """The window's resume lock (slots.revive holds it while it resumes or tells the
        Claude); a context manager that yields False when someone else holds it."""
        if self._lock:
            return self._lock(window)
        from . import slots
        sp = slots.parking()
        return sp.flocked(sp.resume_lock(window), blocking=False)

    def superseded(self, rep, branch, rework_before):
        """Why the close is stale, or None (Codex on PR #54): an answer or a relay reached the
        worker while the close waited for it to go idle (slots.revive records a rework entry),
        or the needs-input card was moved out of Needs Input (Michal answered)."""
        from . import board, slots
        if slots.load(self.slots_path)['rework'].get(str(rep['pr'])) != rework_before:
            return 'swarm-revive gave the worker new work while the close waited'
        if rep['state'] == 'needs-input':
            col = self.card(branch)[2]
            if col != board.NEEDS_INPUT:
                return f'the card moved to {col} (answered) while the close waited'
        return None

    def close(self, rep, wt, branch, head, strict):
        """Wait until the Claude of wt is idle (its turn with the report_status call ended),
        record its session for swarm-revive, then /exit it. strict: through slots park
        (clean and pushed worktree; park_one refuses while a resume holds the window); else
        any idle Claude, under the window's resume lock. A close made stale by an answer or
        a revive while it waited is dropped."""
        import contextlib
        from . import slots
        n = rep['pr']
        rework_before = slots.load(self.slots_path)['rework'].get(str(n))
        end = self.clock() + self.close_wait
        while True:
            c = self.claude(wt)
            if not c:
                self.say(f"#{n}: no running Claude in {wt}: nothing to close")
                return False
            if c.get('status') in (None, '', 'idle'):
                c['pr'] = n
                c.setdefault('window', rep['window'])
                with (contextlib.nullcontext(True) if strict else self.resume_lock(rep['window'])) as got:
                    if not got:
                        why = 'not idle: a resume of this window is running'
                    else:
                        stale = self.superseded(rep, branch, rework_before)
                        if stale:
                            self.say(f"#{n}: the Claude was not closed: {stale}")
                            return False
                        with slots.update(self.slots_path) as st:  # first: the revive needs it if /exit fails
                            st['parked'][str(n)] = dict(session=c.get('session') or '', pane=c.get('pane') or '',
                                                        worktree=str(wt), branch=branch, head=head or '',
                                                        window=rep['window'], parked_at=slots.et_now(),
                                                        reason=rep['state'])
                        why = ((self._park or slots._park)(c, self.say) if strict
                               else (self._exit or exit_idle)(c, self.say))
                        if not why:  # Codex on PR #54: only once closed, under the lock, and only the
                            with slots.update(self.slots_path) as st:  # entry it held (never a new revive's)
                                if st['rework'].get(str(n)) == rework_before:
                                    st['rework'].pop(str(n), None)
                if not why:
                    self.say(f"#{n}: closed the Claude with /exit; window {rep['window']} stays; "
                             f"session {(c.get('session') or '?')[:8]} kept for swarm-revive")
                    return True
                if not busy(why) or self.clock() >= end:
                    self.say(not_closed(n, why))
                    return False
            elif self.clock() >= end:
                self.say(f"#{n}: the Claude stayed busy for {self.close_wait}s: not closed")
                return False
            self.sleep(POLL)


def owner_alert(text, key, pr=None):
    """One report to the platform board's owning bot (swarmbot), once per key (alerts.alert).
    True when sent, False when that key was reported before."""
    from . import alerts
    return alerts.alert(text, key, pr=pr)


def ask_anyway(g, wt, n, issues, item, question, why, reporter=None):
    """tangentswarm #168: the needs_input report path failed (no window for the PR, the spool
    refused the report, ...). The question still goes on the ticket and the card still
    moves to Needs Input (Reporter.post: the PR comment, else the issue comment), and the
    failure is reported once to swarmbot. Returns (posted, lines)."""
    from . import stophook
    r = reporter or Reporter(g=g)
    branch = stophook.git(wt, 'symbolic-ref', '--short', '-q', 'HEAD')[1] or Path(str(wt)).name
    r.say(f"#{n}: the needs-input report did not go through ({str(why)[:200]}): posting the question directly")
    rep = {'pr': n, 'state': 'needs-input'}
    ok = r.post(rep, wt, branch, item, issues, 'question', question, stophook.QUESTION_MARK)
    key = f"q:{branch}:{hashlib.sha1(question.encode()).hexdigest()[:12]}"
    if ok is False:
        r.tell_owner(n, key + ':report', f"#{n} needs_input: the report path failed ({str(why)[:300]}); "
                                         'the question could NOT be posted; the worker was not closed. '
                                         'The question: ' + question)
        return ok, r.lines
    # tangentswarm #453: the question is on the ticket and the card is in Needs Input (or it was
    # answered before). That is no exception for swarmbot: the fast idle pass (parking.fast_pass,
    # #367) parks the worker that was not closed once it is idle, and records its session. The
    # failed lookup is logged with what was tried.
    r.say(f"#{n}: the report did not close the worker; the fast idle pass parks it once it is idle")
    log('needs-input report path failed', n, Path(str(wt)).name, r.lines, error=str(why)[:300],
        detail={'tried': str(why)[:1000], 'posted': ok})
    return ok, r.lines


BG_TASKS = 'background tasks still listed'


def still_running(screen):
    """tangentswarm #307: why /exit must wait, or None. /exit while Claude lists a background
    task stops on its 'Background work is running' menu, and the worker sits there. So the close
    waits until the footer lists none (busy() retries this), and never sends /exit before."""
    from .agents import background_tasks
    bg = background_tasks(screen)
    return f"{BG_TASKS} ({bg})" if bg else None


def busy(why):
    """True for a park refusal that only means "not idle yet" (try again)."""
    return any(w in (why or '') for w in ('busy', 'prompt is not empty', 'screen changed', 'not idle', BG_TASKS))


def not_closed(n, why):
    """The line for a close that gave up. Background tasks at report time are a worker bug
    (Michal 2026-12-07: nothing may run after the report), so that line says so plainly."""
    if BG_TASKS in (why or ''):
        return (f"#{n}: WORKER BUG: the Claude was not closed: {why} after its report; nothing may run "
                "after a report, so /exit was not sent (it would stop on Claude's exit menu). Stop the "
                "task in the worker's pane, then close it")
    return f"#{n}: the Claude was not closed: {why}"


def close_menu(c, screen, park_fn=None):
    """tangentswarm #366: a Claude that sits on its /exit menu ('Background work is running') is
    closed by the park step (parking.park): it answers 'Exit and stop tasks' only when the
    Claude runs nothing but watchers, or its worktree is clean and pushed (#406), and records the session for swarm-resume. Returns False
    when screen is not the menu, None when it was closed, else why not."""
    from . import exitmenu
    if not exitmenu.on_menu(screen):
        return False
    if park_fn is None:
        from .parking import park as park_fn
    ok, note = park_fn(c['pane'], pr=str(c.get('pr') or ''), why="the close found Claude on its /exit menu")
    return None if ok else note


def exit_idle(c, out, wait=30.0, sleep=time.sleep, history=None):
    """/exit the Claude in pane c['pane'] when it is idle at an empty prompt, whatever its
    worktree (needs-input may leave work uncommitted; claude --resume brings it back). Its
    last screen is saved first (parking.save_for, tangentswarm #367); no screen, no /exit.
    Returns None when it exited, else why not."""
    from . import slots
    sp = slots.parking()
    host = slots.make_host(sp)
    agent, apid = host.agent(c['pane'])
    if agent != 'claude' or not apid:
        return f"pane {c['pane']} is not running Claude in the foreground ({agent or 'none'})"
    screen, blank = host.screen(c['pane'])
    menu = close_menu(c, screen)
    if menu is not False:
        return menu
    if 'esc to interrupt' in screen:
        return "busy (shows 'esc to interrupt')"
    if not blank:
        return 'prompt is not empty'
    bg = still_running(screen)
    if bg:
        return bg
    from . import parking
    saved, bad = parking.save_for(c, note='closed with /exit (exit_idle)', history=history)
    if bad:
        return bad
    out(f"pane {c['pane']}: last screen saved in {saved}")
    try:
        host.tell(c['pane'], '/exit')
    except Exception as e:
        return f"/exit not sent: {e}"
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not host.pid_alive(apid):
            from . import p6merge  # tangentswarm #282: the slot is free now; swarm-promoted pulls soon
            p6merge.request_pull(f"pane {c['pane']} exited (needs input)")
            return None
        sleep(1)
    return f"sent /exit but Claude pid {apid} is still running after {wait:.0f}s"


def execute(req, reporter=None):
    """The spool op 'report' (daemon side). Returns {ok, lines} or {ok: False, error}."""
    rep = {k: req.get(k) for k in ('state', 'pr', 'window', 'message', 'question', 'worktree')}
    r = reporter or Reporter()
    try:
        lines = r.run(rep)
    except ReportError as e:
        r.say(str(e))
        log(f"{rep['state']} refused", rep.get('pr'), rep.get('window'), r.lines, error=str(e)[:300],
            detail={'event': req.get('event')})
        return {'ok': False, 'error': str(e), 'lines': r.lines}
    except Exception as e:
        err = f'{type(e).__name__}: {str(e)[:300]}'
        log(f"{rep['state']} failed", rep.get('pr'), rep.get('window'), r.lines, error=err,
            detail={'event': req.get('event')})
        raise
    log(f"{rep['state']} handled", rep.get('pr'), rep.get('window'), lines, detail={'event': req.get('event')})
    from .stophook import say
    for line in lines:
        say(f"report: {line}")
    return {'ok': True, 'lines': lines}
