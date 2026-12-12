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
     place's pass); a PR routed to Human Review needs a move from Human Review to Ready at that head
     (whoever made it, tangentswarm #487);
  2. GitHub says MERGEABLE (UNKNOWN is read again a few times), base main, not a draft;
  3. CI passed on the head (Project 4: real Linux rs, mna and web runs; Project 6: the required
     checks; see readymerge.ReadyMerge.ci_problem);
  4. no unresolved review thread;
  5. the PR closes at least one issue;
  6. no `blocked` label (and no hold_merge on the repo).
All pass: `gh pr merge --merge --match-head-commit <head>` (merge_method=merge, sha=head), a
read that shows it MERGED at the head, then the readymerge after-merge steps (the branch is
deleted; on Project 6 the p6merge cleanup moves the PR and issue cards to Done and cleans up
the worker window and worktree). After a merge the column is read again, and each PR left is
checked against the new main before the next merge.

tangentswarm #467: a PR that fails only for a reason its worker can fix (no closing link, or
no state-matrix test) does not stay: ReadyMerge sends it back to In Progress (a comment, then
the move; swarm-webhook relays the comment to the worker and resumes it). So it does not hold
the one-at-a-time place in Ready.

A PR that fails any other check stays in Ready. The reason is recorded: one events DB row
('ready-sweep'), and one one-line card note (a PR comment "Ready check: ...", posted as minbot with
the NOTE_MARK marker: tangentswarm #441) once per PR,
head and reason. A reason that needs judgment (not only a wait: a wait is CI still running,
GitHub's UNKNOWN, Michal's approval, a `blocked` hold) also goes to the board owner bot as one
exception (alerts.tell_owner_bot, once per PR, head and reason). tangentswarm #439: the bot is
the board's exception_bot (minbot on Project 4), else its owner bot (alerts.exception_bot).
An exception_bot does not turn the sweep off: only owner_bot does. A board with neither, or a
bot POST that fails, sends it to swarmbot (webhook.wake_exception) instead. The bot gets no
'ready' or 'done' event any more.

The backfill (tangentswarm #439): PRs that reached Ready under the old flow have no staged
head, so the sweep never merges them. One command fixes them, under the gate lock:

    swarm-advance --ready-backfill N [--dry-run]

For each Ready PR of board N (a board with staging) with no staged record, on a fresh read
of the card and the PR: a head that is already in the staging branch (work) gets its staged
record (readymerge.note_staged, with its review route), so the next sweep can merge it. A
human-review PR with no approval at that head goes to Human Review for its move to Ready.
Any other PR goes back to Auto Review: the MinBot pass queues it for the Staging place, which
takes one PR at a time.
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
            if self._tell:
                sent = self._tell('exception', repo, n, head=head, key=f"ready-{_hash(why)}", reason=reason)
            else:  # tangentswarm #439: the board's exception bot (minbot on Project 4), else its owner bot
                sent = alerts.tell_owner_bot('exception', repo, n, head=head, key=f"ready-{_hash(why)}",
                                             reason=reason, bot=alerts.exception_bot(repo))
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


# -- the backfill of legacy Ready PRs (tangentswarm #439) -----------------------------------

class Backfill:
    """One backfill pass of board b's Ready column (see the module doc). Every side effect goes
    through gql, sh, move or the readymerge records, so tests use fakes. ready: the Ready
    cards; card: a fresh read of one card, (column, card dict); staged_in: True when the head
    is in the staging branch, False when it is not, None when it cannot be told."""

    def __init__(self, b, gql=None, sh=None, move=None, ready=None, card=None, staged_in=None, dry=False,
                 out=print):
        self.b, self._gql, self._sh, self._move = b, gql, sh, move
        self._ready, self._card, self._staged_in = ready, card, staged_in
        self.dry, self.out = dry, out
        self.results = []

    def gql(self, q, **v):
        if self._gql is None:
            from .advance import hr_gate
            self._gql = hr_gate()['gql']
        return self._gql(q, **v)

    def ready(self):
        if self._ready:
            return self._ready()
        from . import boards
        return [p for p in boards.open_prs(self.gql, self.b).get(board.READY, []) if p.get('repo') in self.b.repos]

    def card(self, p):
        """(column, card) of card p, read now from its own item (never the board read)."""
        if self._card:
            return self._card(p)
        from . import boards
        return boards.item_card(self.gql, self.b, p['item'])

    def staged_in(self, repo, head):
        """True when head is in the staging branch (work) of repo: work is at head or ahead of
        it. False when GitHub says it is not. None when it cannot be told (an error)."""
        if self._staged_in:
            return self._staged_in(repo, head)
        from .flow import WORK
        try:
            out = self.sh(['gh', 'api', f'repos/{repo}/compare/{head}...{WORK}', '--jq', '.status'])
        except Exception:
            return None
        status = (out or '').strip()
        if status in ('ahead', 'identical'):
            return True
        if status in ('behind', 'diverged'):
            return False
        return None

    def sh(self, argv):
        if self._sh:
            return self._sh(argv)
        from . import tick
        return tick.sh(argv, check=True).stdout

    def move(self, p, to):
        """The card from Ready to column to. Raises when the move failed."""
        if self._move:
            return self._move(p, to)
        from . import moves
        from .advance import hr_gate
        board.move_card(hr_gate(), p['item'], to, n=p['number'], b=self.b, repo=p['repo'], frm=board.READY)
        moves.log_move(p['number'], board.READY, to, p.get('head') or '', note='Ready backfill (tangentswarm #439)')

    def run(self):
        """Each Ready PR with no staged record, one at a time. Returns [(repo, n, outcome, why)]."""
        from . import readymerge
        if not self.b.staging:
            self.out(f"board {self.b.number}: no staging branch: nothing to backfill")
            return []
        for p in self.ready():
            repo, n = p['repo'], int(p['number'])
            if readymerge.staged(repo, n):
                continue  # the sweep judges it (a head moved since is its refusal, not ours)
            try:
                res = self.one(p)
            except Exception as e:  # one PR's failure never stops the pass
                res = ('error', f"{type(e).__name__}: {str(e)[:200]}")
            self.results.append((repo, n) + res)
            self.out(f"ready backfill: {repo}#{n}: {res[0]}: {res[1]}")
        return self.results

    def one(self, p):
        """(outcome, why) for one Ready card p with no staged record. Every GitHub read comes
        first (the staging-branch check, then the review route, which reads the PR again for a
        cut card); then the card is read one last time, and the record or the move follows with
        no GitHub call between (Codex on PR #440). The column, the head and the labels must match
        that last read, so a push, a move or a new `human-review` label meanwhile is never acted on. A card that
        left Ready, a head that moved or a record written meanwhile is left alone. A record is
        written only after the check that backs it, and a move is logged only after it went
        through."""
        from . import boards, readymerge
        repo, n = p['repo'], int(p['number'])
        why = self.changed(p, *self.card(p))
        if why:
            return 'skipped', why
        head = p['head']
        inside = self.staged_in(repo, head)
        if inside is None:
            return 'skipped', f"cannot tell if {head[:8]} is in the staging branch: the next run tries again"
        col, c = self.card(p)
        why = self.changed(p, col, c)
        if why:
            return 'skipped', why + ' (after the staging-branch check)'
        route = boards.review_route(self.gql, c, repo)  # a cut card reads the PR again (GitHub calls)
        # Codex on PR #440: the last read, after every GitHub call; the action uses it and makes
        # no GitHub call before the record or the move
        col, last = self.card(p)
        why = self.changed(p, col, last)
        if why:
            return 'skipped', why + ' (after the route read)'
        if _route_view(last) != _route_view(c):
            return 'skipped', 'its labels changed during the route read: the next run reads them again'
        c = last
        if inside:
            if route == board.READY or readymerge.approved_head(repo, n) == head:
                if self.dry:
                    return 'dry', f"would record {head[:8]} as staged (route {route})"
                readymerge.note_staged(repo, n, head, route)
                return 'staged', f"{head[:8]} is in the staging branch: the sweep can merge it"
            if self.dry:
                return 'dry', f"would move it to Human Review: no approval at {head[:8]}"
            # a human-review PR needs a move from Human Review to Ready at this head (anyone's, #487)
            self.move(c, board.HUMAN_REVIEW)
            readymerge.note_staged(repo, n, head, board.HUMAN_REVIEW)
            return 'to-human-review', (f"{head[:8]} is in the staging branch, but no move from Human Review "
                                       "approved it at that head: it goes to Human Review for its move to Ready")
        if self.dry:
            return 'dry', f"would move it to Auto Review: {head[:8]} is not in the staging branch"
        self.move(c, board.AUTO_REVIEW)
        return 'sent-back', (f"{head[:8]} is not in the staging branch: it goes back to Auto Review; the "
                             "MinBot pass queues it for the Staging place (one PR at a time)")

    @staticmethod
    def changed(p, col, c):
        """Why the fresh read (col, c) of card p no longer matches the board read, or None."""
        from . import readymerge
        if col != board.READY or not c:
            return f"it is in {col or 'no column'} now, not in Ready"
        head = c.get('head') or ''
        if head != p.get('head') or len(head) != 40:
            return f"its head moved since the board read ({(p.get('head') or '?')[:8]} -> {head[:8]})"
        if readymerge.staged(p['repo'], int(p['number'])):
            return 'it has a staged record now'
        return None


def _route_view(c):
    """What the review route of card c is read from (boards.route_fields and the card labels)."""
    return (sorted(c.get('labels') or []), sorted(c.get('review_labels') or []), c.get('route_complete', True))


def backfill(board_number, **kw):
    b = board.by_number(board_number)
    if b is None:
        raise ValueError(f"no board {board_number}")
    return Backfill(b, **kw).run()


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
