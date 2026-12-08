"""The plain Ready merge: no AI, no bot tokens (tangentswarm #414).

Before, a card that entered Ready woke the board's owner bot (minbot on Project 4, MethBot on
Project 6), and an AI run reviewed the PR and called swarm-ready-merge. Now the swarm does it
with this plain script. Michal 2026-12-08: "automate this and stop burning tokens".

    swarm-advance --ready-sweep N     one sweep of board N's Ready column, under the gate lock

Which boards: the platform board (Project 4, with staging) and each board that runs the swarm
flow (Project 6). A board with its own owner_bot key (a manager board) keeps its bot's wake
(readywake.post_bot). sweeps(b) decides it.

Triggers (all go through the gate queue, so one sweep runs at a time with the other board
moves, and a request while one runs waits for the next drain):
  - readywake.wake: the card's move to Ready (the webhook's projects_v2_item event, and the
    swarm's own moves to Ready: the Staging place and the MinBot pass). It queues
    `swarm-advance --ready-sweep N` (one queue file per board: a second request is the same).
  - swarm-promoted: every SWEEP_EVERY s, for each swept board (the periodic fallback).

One sweep: the Ready PRs of the board, one at a time, top first. For each, readymerge.ReadyMerge
with plain=True reads the card and the PR again and checks, on one fresh read:
  1. the head equals the reviewed head (the staged record: the MinBot pass or the Staging
     place's pass); a PR routed to Human Review needs Michal's own move to Ready at that head;
  2. GitHub says MERGEABLE (UNKNOWN is read again a few times), base main, not a draft;
  3. CI passed on the head (Project 4: real Linux rs and mna runs; Project 6: the required
     checks; see readymerge.ReadyMerge.ci_problem);
  4. no unresolved review thread;
  5. the PR closes at least one issue;
  6. no `blocked` label (and no hold_merge on the repo).
All pass: `gh pr merge --merge --match-head-commit <head>` (merge_method=merge, sha=head), a
read that shows it MERGED at the head, then the readymerge after-merge steps (the branch is
deleted; on Project 6 the p6merge cleanup moves the PR and issue cards to Done and cleans up
the worker window and worktree). After a merge the column is read again, and each PR left is
checked against the new main before the next merge.

A PR that fails any check stays in Ready. The reason is recorded: one events DB row
('ready-sweep'), and one one-line card note (a PR comment "Ready check: ...", posted as minbot with
the NOTE_MARK marker: tangentswarm #441) once per PR,
head and reason. A reason that needs judgment (not only a wait: a wait is CI still running,
GitHub's UNKNOWN, Michal's approval, a `blocked` hold) also goes to the board owner bot as one
exception (alerts.tell_owner_bot, once per PR, head and reason). A board with no owner bot
(Project 4), or a bot POST that fails, sends it to swarmbot (webhook.wake_exception) instead. The bot gets no 'ready' or
'done' event any more.
"""
import hashlib
import os
import time

from . import board

SWEEP_EVERY = int(os.environ.get('SWARM_READY_SWEEP_EVERY', '300'))  # s between periodic sweeps
NOTE_PREFIX = 'Ready check: '
# tangentswarm #441: the note's machine marker. The Staging gate's row 8 ("no later human
# request") and the relays skip a comment with it (is_note). The note is one line, so the
# marker ends that line; GitHub does not show an HTML comment.
NOTE_MARK = '<!-- swarm-ready-check -->'


def note_body(why):
    """The one-line card note of reason why, with the machine marker."""
    return f"{NOTE_PREFIX}{' '.join((why or '').split())[:600]} {NOTE_MARK}"


def note_argv(repo, n, body):
    """The note goes out as minbot (tangentcode-minbot[bot], the swarm's GitHub App), never
    as tangentstorm: a tangentstorm comment after the head reads as Michal's request in the
    live hr-gate row 8 (tangentswarm #441)."""
    from .advance import MINBOT
    return [MINBOT, '--apply', 'comment', str(n), '--repo', repo, '--body', body]


def is_note(body):
    """True when body is a Ready sweep note: it has the marker, or it is a note from before
    the marker (one line that starts with NOTE_PREFIX, posted as tangentstorm, platform #733)."""
    b = (body or '').strip()
    return NOTE_MARK in b or (b.startswith(NOTE_PREFIX) and '\n' not in b)


def sweeps(b):
    """True when board b's Ready column is merged by this sweep: the platform board (with
    staging) or a board that runs the swarm flow, and no own owner bot (a manager board's bot
    merges its own PRs)."""
    return b is not None and not b.owner_bot and (b.staging or b.swarm_flow)


def swept_boards():
    """The boards to sweep, read at call time (tests replace board.BOARDS)."""
    return [b for b in board.BOARDS if sweeps(b)]


def _hash(text):
    return hashlib.sha1(text.encode()).hexdigest()[:12]


class Sweep:
    """One sweep of board b's Ready column. Every side effect goes through gql, sh, merge,
    tell or note, so tests use fakes."""

    def __init__(self, b, gql=None, sh=None, merge=None, tell=None, ready=None, dry=False, out=print, st=None,
                 fallback=None):
        self.b, self._gql, self._sh, self._fallback = b, gql, sh, fallback
        self._merge, self._tell, self._ready = merge, tell, ready
        self.dry, self.out, self.st = dry, out, st
        self.results = []

    def gql(self, q, **v):
        if self._gql is None:
            from .advance import hr_gate
            self._gql = hr_gate()['gql']
        return self._gql(q, **v)

    def sh(self, argv):
        if self._sh:
            return self._sh(argv)
        from . import tick
        return tick.sh(argv, check=True).stdout

    def ready(self):
        """The board's Ready PR cards, top first: [{number, repo, head, ...}]. Read fresh."""
        if self._ready:
            return self._ready()
        from . import boards
        return [p for p in boards.open_prs(self.gql, self.b).get(board.READY, []) if p.get('repo') in self.b.repos]

    def merge(self, p):
        """One plain ReadyMerge run of card p: its result dict, with 'wait'."""
        if self._merge:
            return self._merge(p)
        from . import readymerge
        m = readymerge.ReadyMerge(p['repo'], p['number'], gql=self.gql, sh=self.sh, dry=self.dry, plain=True)
        res = m.run()
        res['wait'], res['gone'] = m.wait, m.gone
        return res

    def run(self):
        """Merge each Ready PR that passes, one at a time. After a merge the column is read
        again: the PRs left are checked against the new main. Each (repo, PR, head) is tried
        once per sweep. Returns the results."""
        if not sweeps(self.b):
            self.out(f"board {self.b.number}: not swept (its own owner bot merges it)")
            return []
        tried = set()
        cards = self.ready()
        while True:
            p = next((c for c in cards if (c['repo'], c['number'], c.get('head')) not in tried), None)
            if p is None:
                break
            tried.add((p['repo'], p['number'], p.get('head')))
            try:
                res = self.merge(p)
            except Exception as e:  # one PR's failure never stops the sweep
                res = {'state': 'refused', 'repo': p['repo'], 'pr': p['number'], 'wait': False,
                       'why': f"the Ready check failed: {type(e).__name__}: {str(e)[:200]}", 'notes': []}
            res.setdefault('head', p.get('head'))
            self.results.append(res)
            self.out(f"ready sweep: {p['repo']}#{p['number']}: {res['state']}: {res.get('why') or ''}".rstrip(': '))
            if res['state'] == 'merged':
                cards = self.ready()  # the new main: read the column again
            elif res['state'] == 'refused' and not self.dry and not res.get('gone'):
                self.record(p, res)
        return self.results

    def record(self, p, res):
        """A PR that stays in Ready: the card note (once per PR, head and reason) and, for a
        reason that needs judgment, one exception to the board owner bot. The events DB row is
        ReadyMerge.result's. Never raises."""
        from . import alerts
        repo, n, head, why = p['repo'], int(p['number']), p.get('head') or '', res.get('why') or ''
        if not why or not head:
            return
        once = f"ready-note:{repo}#{n}@{head}:{_hash(why)}"
        try:
            st = self.st or alerts.state()
            with alerts.once_lock(once):
                if not alerts.done_now(st, once):
                    self.sh(note_argv(repo, n, note_body(why)))
                    st.mark(once)  # only after the comment went through
        except Exception as e:
            self.out(f"ready sweep: {repo}#{n}: card note not posted: {type(e).__name__}: {str(e)[:120]}")
        if res.get('wait'):
            return
        reason = f"{repo}#{n} stays in Ready at {head[:8]}: the plain Ready merge needs a judgment: {why}"
        try:
            sent = (self._tell or alerts.tell_owner_bot)('exception', repo, n, head=head, key=f"ready-{_hash(why)}",
                                                         reason=reason)
        except Exception as e:
            sent = f"{type(e).__name__}: {str(e)[:120]}"
        if sent is True or sent == 'already sent':
            return
        # Codex on PR #416: Project 4 has no owner bot (and a bot POST can fail): the judgment
        # goes to swarmbot through the exception wake, once per PR, head and reason
        self.escalate(repo, n, head, why, reason, sent)

    def escalate(self, repo, n, head, why, reason, sent):
        """The swarmbot exception wake (webhook.wake_exception, which dedupes and keeps it) of
        a judgment no owner bot took. Marked only after the wake returned. Never raises."""
        from . import alerts
        once = f"ready-judgment:{repo}#{n}@{head}:{_hash(why)}"
        try:
            st = self.st or alerts.state()
            with alerts.once_lock(once):
                if alerts.done_now(st, once):
                    return
                if self._fallback:
                    self._fallback(n, reason, once)
                else:
                    from . import webhook
                    webhook.wake_exception(n, reason, key=once, source='swarm-ready-sweep')
                st.mark(once)
            self.out(f"ready sweep: {repo}#{n}: judgment sent to swarmbot (owner bot: {sent})")
        except Exception as e:
            self.out(f"ready sweep: {repo}#{n}: judgment not sent: {type(e).__name__}: {str(e)[:120]}")


def run(board_number, **kw):
    b = board.by_number(board_number)
    if b is None:
        raise ValueError(f"no board {board_number}")
    return Sweep(b, **kw).run()


# -- the queue: the triggers ------------------------------------------------------------------

def argv(board_number):
    """The gate-queue request of one sweep of board board_number."""
    from pathlib import Path
    bin_ = Path(os.environ.get('SWARM_TICK_BIN', str(Path.home() / 'bin')))  # as promoted.BIN, read at call time
    return [str(bin_ / 'swarm-advance'), '--ready-sweep', str(int(board_number))]


def queue(board_number, by='ready-wake'):
    """Queue one sweep of the board (one queue file per board: a repeat is the same request).
    Returns the queue file."""
    from . import gatelock
    return gatelock.enqueue(argv(board_number), by=by)


def periodic(now=None, last=None, enqueue=None):
    """The fallback of swarm-promoted: queue a sweep of each swept board when SWEEP_EVERY s
    passed since last. Returns the boards queued."""
    now = time.time() if now is None else now
    if now - (last or 0.0) < SWEEP_EVERY:
        return []
    out = []
    for b in swept_boards():
        (enqueue or queue)(b.number, by='swarm-promoted')
        out.append(b.number)
    return out
