"""The plain Ready merge: no AI, no bot tokens (tangentswarm #414).

Before, a card that entered Ready woke the board's owner bot (minbot on Project 4, MethBot on
Project 6), and an AI run reviewed the PR and called swarm-ready-merge. Now the swarm does it
with this plain script. Michal 2026-12-08: "automate this and stop burning tokens".

    swarm-advance --ready-sweep N     one sweep of board N's Ready column, under the gate lock

Which boards: the platform board (Project 4, with staging) and each board that runs the swarm
flow (Project 6). A board whose own owner bot merges (Board.bot_merges: an owner_bot key and
no merge = "script") keeps its bot's wake (readywake.post_bot). sweeps(b) decides it.
tangentswarm #539: a board with owner_bot and merge = "script" is swept, and its owner bot
gets every alert (the judgment exceptions of this sweep too).

Triggers (all go through the gate queue, so one sweep runs at a time with the other board
moves, and a request while one runs waits for the next drain):
  - readywake.wake: the card's move to Ready (the webhook's projects_v2_item event, and the
    swarm's own moves to Ready: the Merging place and the MinBot pass). It queues
    `swarm-advance --ready-sweep N` (one queue file per board: a second request is the same).
  - swarm-promoted: every SWEEP_EVERY s, for each swept board (the periodic fallback).

One sweep: the Ready PRs of the board, one at a time, top first. For each, readymerge.ReadyMerge
with plain=True reads the card and the PR again and checks, on one fresh read:
  1. the head equals the reviewed head (the staged record: the MinBot pass or the Merging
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

tangentswarm #531: a PR whose test run on the head failed (a failed Linux workflow run on
Project 4, a failed required check on Project 6) goes back to In Progress the same way, with
the end of the failing log in the comment. Red CI at the merge is rework: no bot is asked.

tangentswarm #586 (tangentstorm/b4 #80 sat in Ready all night with a conflict): on a board
without staging, a PR whose head conflicts with main goes back to In Progress too. Its worker
gets the relay (rebase on main and push), or a worker is started; no PR comment is needed. So
the sweep does not refuse the same conflicting head again. On the platform board the
merge-to-main pass (promoted.main_pass) sends such a PR back.

tangentswarm #504 (platform #458 held the place 10 hours over one outdated thread): a PR that
the sweep refuses does not hold the Merging place. Each sweep writes the refusal of each Ready
PR to the refusal store (note_refused: repo, PR, head, reason, wait or judgment, first and last
time), and drops the record of a PR that is merged, sent back or gone. The Merging place
(stagingplace.admit) reads released(): a Ready PR does not hold the place when its refusal at
its current head is fresh (a sweep wrote it in the last fresh_for() s) and is a judgment, or is
a wait that lasted HOLD_WAIT s. So the next PR enters, and the refused PR waits in Ready for
the bot or for Michal. A sweep that does not run releases nothing: the place holds as before.

A PR that fails any other check stays in Ready. The reason is recorded: one events DB row
('ready-sweep'), and one one-line card note (a PR comment "Ready check: ...", posted as minbot with
the NOTE_MARK marker: tangentswarm #441) once per PR,
head and reason. A reason that needs judgment (not only a wait: a wait is CI still running,
GitHub's UNKNOWN, Michal's approval, a `blocked` hold) also goes to the board owner bot as one
exception (alerts.tell_owner_bot, once per PR, head and reason). tangentswarm #439: the bot is
the board's exception_bot (minbot on Project 4), else its owner bot (alerts.exception_bot).
An exception_bot does not turn the sweep off: only an owner bot that merges does
(Board.bot_merges, tangentswarm #539). A board with neither, or a
bot POST that fails, sends it to swarmbot (webhook.wake_exception) instead. The bot gets no
'ready' or 'done' event any more.

tangentswarm #516 (platform #116 held Ready for hours with 105 review threads, and nobody was
told): the sweep reads every review thread (p6merge.all_threads follows the earlier pages).
A check that cannot finish (a thread page that cannot be read, a check that raised) is no
judgment of the PR: the board owner bot still gets it as one exception, and the text says
"could not finish its check". For the Merging place it counts as a wait. When neither the
owner bot nor swarmbot can be woken, the sweep writes one line "WAKE FAILED: ... NOBODY WAS
WOKEN ..." and one 'ready-wake-failed' events DB row, and marks nothing. The next sweep sends
the owner bot's wake again; the swarmbot wake goes again after webhook.WAKE_DEDUPE s
(Sweep.escalate, Sweep.undelivered).

The backfill (tangentswarm #439): PRs that reached Ready under the old flow have no staged
head, so the sweep never merges them. One command fixes them, under the gate lock:

    swarm-advance --ready-backfill N [--dry-run]

For each Ready PR of board N (a board with staging) with no staged record, on a fresh read
of the card and the PR: a head that is already in the staging branch (work) gets its staged
record (readymerge.note_staged, with its review route), so the next sweep can merge it. A
human-review PR with no approval at that head goes to Human Review for its move to Ready.
Any other PR goes back to Auto Review: the MinBot pass queues it for the Merging place, which
takes one PR at a time.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from . import board

SWEEP_EVERY = int(os.environ.get('SWARM_READY_SWEEP_EVERY', '300'))  # s between periodic sweeps
NOTE_PREFIX = 'Ready check: '
# tangentswarm #441: the note's machine marker. The Merging gate's row 8 ("no later human
# request") and the relays skip a comment with it (is_note). The note is one line, so the
# marker ends that line; GitHub does not show an HTML comment.
NOTE_MARK = '<!-- swarm-ready-check -->'


# tangentswarm #504: a refusal that only waits (CI still runs, GitHub's UNKNOWN, a `blocked`
# hold, a check that raised) holds the Merging place this long; then the next PR may enter.
HOLD_WAIT = int(os.environ.get('SWARM_READY_HOLD_WAIT', str(30 * 60)))


# -- the refusal store (tangentswarm #504) --------------------------------------------------

def refused_path():
    """Read at call time (tests move HOME)."""
    return Path(os.environ.get('SWARM_READY_REFUSED')
                or Path.home() / '.local' / 'state' / 'swarm-flow' / 'ready-refused.json')


def fresh_for():
    """s a refusal record counts after the sweep wrote it. The periodic sweep writes it again
    every SWEEP_EVERY s, so an older record means that no sweep ran: it releases nothing."""
    return max(3 * SWEEP_EVERY, 900)


def _key(repo, n):
    return f"{repo}#{int(n)}"


def _read_refused():
    try:
        d = json.loads(refused_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _refused_store():
    """The store dict under one interprocess lock across the read, the change and the write
    (AGENTS.md class 2); the write is atomic. The sweep and a manual run can overlap."""
    path = refused_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = _read_refused()
            before = json.dumps(d, sort_keys=True)
            yield d
            if json.dumps(d, sort_keys=True) != before:
                tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
                tmp.write_text(json.dumps(d, indent=0, sort_keys=True))
                os.replace(tmp, path)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def note_refused(repo, n, head, why, wait, now=None):
    """The sweep refused repo#n at head now. 'since' is the first refusal of this run of
    refusals at this head; a record that a newer sweep wrote is kept (AGENTS.md class 5)."""
    now = time.time() if now is None else now
    with _refused_store() as d:
        old = d.get(_key(repo, n)) or {}
        if float(old.get('at') or 0) > now:
            return
        since = old.get('since') if old.get('head') == head else None
        d[_key(repo, n)] = {'head': head, 'why': (why or '')[:300], 'wait': bool(wait),
                            'since': float(since) if since else now, 'at': now}


def clear_refused(repo, n):
    """repo#n is not refused in Ready any more (merged, sent back, gone, or it passes)."""
    with _refused_store() as d:
        d.pop(_key(repo, n), None)


def prune_refused(repos, keep):
    """Drop the records of repos whose PR is not in keep ({(repo, n)}: the Ready cards of
    this sweep)."""
    want = {_key(r, n) for r, n in keep}
    with _refused_store() as d:
        for k in [k for k in d if k.rsplit('#', 1)[0] in repos and k not in want]:
            d.pop(k)


def released(repo, n, head, now=None):
    """tangentswarm #504: why Ready PR repo#n at head does not hold the Merging place, or ''.
    Its refusal record must name this head (a new head is judged again first) and be fresh
    (fresh_for); it is a judgment, or a wait that lasted HOLD_WAIT s. Never raises: an
    unreadable store releases nothing."""
    now = time.time() if now is None else now
    try:
        rec = _read_refused().get(_key(repo, n)) or {}
        if not head or rec.get('head') != head:
            return ''
        at, since = float(rec.get('at') or 0), float(rec.get('since') or 0)
        if not 0 <= now - at <= fresh_for():
            return ''
        if not rec.get('wait'):
            return f"the Ready sweep refuses it at {head[:8]} (a judgment)"
        if now - since >= HOLD_WAIT:
            return f"the Ready sweep refuses it at {head[:8]} (it waits for {int((now - since) // 60)} min)"
    except (TypeError, ValueError, AttributeError):
        pass
    return ''


# tangentswarm #516: the swarmbot wake of a refusal failed, and webhook.wake_exception holds
# a repeat of the same key for webhook.WAKE_DEDUPE s
WAKE_HELD = 'the swarmbot wake of it failed before; it is tried again later'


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
    staging) or a board that runs the swarm flow, whose own owner bot does not merge it
    (Board.bot_merges, tangentswarm #539: an owner_bot key alone still means the bot merges;
    with merge = "script" the bot gets the alerts and this sweep merges)."""
    return b is not None and not b.bot_merges and (b.staging or b.swarm_flow)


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

    def gql(self, q, /, **v):  # positional-only: a GraphQL variable $q must not clash (#713)
        if self._gql is None:
            from .advance import hr_gate
            self._gql = hr_gate()['gql']
        return self._gql(q, **v)

    def sh(self, argv):
        if self._sh:
            return self._sh(argv)
        from . import tick
        return tick.sh(argv, check=True).stdout

    def ready(self, fresh=False):
        """The board's Ready PR cards, top first: [{number, repo, head, ...}]. tangentswarm #568:
        the list is the shared snapshot of the board (boards.snapshot: no board read while it
        is current; a card move or a delivery of the board marks it old). Each merge reads its
        own PR and card again (ReadyMerge), so an old list never merges a PR that left Ready.
        fresh (after a merge of this sweep): the board is read now."""
        if self._ready:
            return self._ready()
        from . import boards
        cols = boards.snapshot(self.gql, self.b, max_age=0) if fresh else boards.snapshot(self.gql, self.b)
        return [p for p in cols.get(board.READY, []) if p.get('repo') in self.b.repos]

    def merge(self, p):
        """One plain ReadyMerge run of card p: its result dict, with 'wait'."""
        if self._merge:
            return self._merge(p)
        from . import readymerge
        m = readymerge.ReadyMerge(p['repo'], p['number'], gql=self.gql, sh=self.sh, dry=self.dry, plain=True)
        res = m.run()
        res['wait'], res['gone'], res['unfinished'] = m.wait, m.gone, m.unfinished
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
                res = {'state': 'refused', 'repo': p['repo'], 'pr': p['number'], 'wait': False, 'error': True,
                       'unfinished': True,
                       'why': f"the Ready check failed: {type(e).__name__}: {str(e)[:200]}", 'notes': []}
            res.setdefault('head', p.get('head'))
            self.results.append(res)
            self.out(f"ready sweep: {p['repo']}#{p['number']}: {res['state']}: {res.get('why') or ''}".rstrip(': '))
            self.hold(p, res)
            if res['state'] == 'merged':
                cards = self.ready(fresh=True)  # the new main: read the column again
            elif res['state'] == 'refused' and not self.dry and not res.get('gone'):
                self.record(p, res)
        if not self.dry:
            try:  # tangentswarm #504: a PR that left Ready has no refusal any more
                prune_refused(set(self.b.repos), {(r, n) for r, n, _ in tried})
            except Exception as e:
                self.out(f"ready sweep: refusal store not pruned: {type(e).__name__}: {str(e)[:120]}")
        return self.results

    def hold(self, p, res):
        """tangentswarm #504: the refusal store of card p after its result res. A refusal of a
        PR still in Ready is written with its head (a check that raised or could not finish
        counts as a wait: one failed read must not release the place at once); any other result
        drops the record. Never raises."""
        if self.dry:
            return
        repo, n, head = p['repo'], int(p['number']), p.get('head') or ''
        try:
            if res['state'] == 'refused' and not res.get('gone') and head:
                note_refused(repo, n, head, res.get('why') or '',
                             bool(res.get('wait') or res.get('error') or res.get('unfinished')))
            else:
                clear_refused(repo, n)
        except Exception as e:
            self.out(f"ready sweep: {repo}#{n}: refusal not recorded: {type(e).__name__}: {str(e)[:120]}")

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
        # tangentswarm #516: a check that could not finish (a failed read, a read limit) is no
        # judgment of the PR; the board owner bot still gets it, and the text says which it is
        unfinished = bool(res.get('unfinished') or res.get('error'))
        reason = (f"{repo}#{n} stays in Ready at {head[:8]}: the plain Ready merge could not finish its check "
                  f"(a limit or a failed read, not a judgment of the PR): {why}" if unfinished else
                  f"{repo}#{n} stays in Ready at {head[:8]}: the plain Ready merge needs a judgment: {why}")
        bot = None
        try:
            if self._tell:
                sent = self._tell('exception', repo, n, head=head, key=f"ready-{_hash(why)}", reason=reason)
            else:  # tangentswarm #439: the board's exception bot (minbot on Project 4), else its owner bot
                bot = alerts.exception_bot(repo)
                sent = alerts.tell_owner_bot('exception', repo, n, head=head, key=f"ready-{_hash(why)}",
                                             reason=reason, bot=bot)
        except Exception as e:
            sent = f"{type(e).__name__}: {str(e)[:120]}"
        if sent is True or sent == 'already sent':
            return
        # Codex on PR #416: Project 4 has no owner bot (and a bot POST can fail): the judgment
        # goes to swarmbot through the exception wake, once per PR, head and reason
        self.escalate(repo, n, head, why, reason, sent, bot=bot, unfinished=unfinished)

    def escalate(self, repo, n, head, why, reason, sent, bot=None, unfinished=False):
        """The swarmbot exception wake of a refusal that no owner bot took (sent: why not).
        tangentswarm #516 (AGENTS.md class 3): the once-key is marked only when the wake was
        delivered or queued (wake_swarmbot). A wake that could not be sent is one clear failure
        line and one events DB row (undelivered), and it is tried again. Never raises."""
        from . import alerts
        once = f"ready-judgment:{repo}#{n}@{head}:{_hash(why)}"
        what = 'unfinished check' if unfinished else 'judgment'
        try:
            st = self.st or alerts.state()
            with alerts.once_lock(once):
                if alerts.done_now(st, once):
                    return
                extra = {'repo': repo, 'head': head, 'class': 'unfinished' if unfinished else 'judgment',
                         'owner_bot': (bot or {}).get('name'), 'owner_bot_result': str(sent)[:300]}
                got = self._fallback(n, reason, once) if self._fallback else self.wake_swarmbot(n, reason, once, extra)
                if got is False or (isinstance(got, str) and got):
                    return self.undelivered(repo, n, head, what, sent, got or 'the wake was not sent', bot)
                st.mark(once)
            self.out(f"ready sweep: {repo}#{n}: {what} sent to swarmbot (owner bot: {sent})")
        except Exception as e:
            self.undelivered(repo, n, head, what, sent, f"{type(e).__name__}: {str(e)[:120]}", bot)

    def wake_swarmbot(self, n, reason, once, extra=None):
        """The swarmbot exception wake (webhook.wake_exception, which dedupes by key and holds
        to one POST per webhook.WAKE_EVERY s), with the POST made now so its result is known.
        Returns None when swarmbot took it (a 2xx) or when the wake is queued (swarm-webhook
        sends its queue), else why it was not sent: no wake URL, every try failed, or the same
        wake failed a short time ago (the dedupe: it is tried again later)."""
        from . import webhook
        posts = []

        def post(payload):
            posts.append(webhook.post_wake(payload, background=False))

        note = webhook.wake_exception(n, reason, key=once, source='swarm-ready-sweep', post=post, extra=extra)
        if posts:
            return None if posts[0] is True else ('the POST to swarmbot failed (no wake URL in '
                                                 f"{webhook.WAKE_URL_FILE}, or every try failed; see the webhook log)")
        if (note or '').startswith('exception already sent'):
            return WAKE_HELD
        return None  # queued: one POST per WAKE_EVERY s

    def undelivered(self, repo, n, head, what, sent, got, bot=None):
        """tangentswarm #516: nobody was told that repo#n stays in Ready. One clear line (the
        sweep's log, cascade.log) and one events DB row ('ready-wake-failed'); the once-key
        stays unmarked, so the wakes are tried again (the owner bot's on the next sweep, the
        swarmbot wake after webhook.WAKE_DEDUPE s). Never raises."""
        from . import alerts
        where = f" Put the bot's wake URL in {bot['url_file']}." if (bot or {}).get('url_file') else ''
        line = (f"{repo}#{n} stays in Ready at {head[:8]} and NOBODY WAS WOKEN for its {what}: "
                f"the board owner bot: {sent}; swarmbot: {got}.{where}")
        self.out(f"ready sweep: WAKE FAILED: {line}")
        if got == WAKE_HELD:
            return  # the failed POST of this wake has its row already
        try:
            alerts.record('ready-wake-failed', line, pr=n, key=f"ready-wake-failed:{repo}#{n}@{head}", repo=repo)
        except Exception:
            pass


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

    def gql(self, q, /, **v):  # positional-only: a GraphQL variable $q must not clash (#713)
        if self._gql is None:
            from .advance import hr_gate
            self._gql = hr_gate()['gql']
        return self._gql(q, **v)

    def ready(self):
        if self._ready:
            return self._ready()
        from . import boards, tracking
        return [p for p in boards.open_prs(self.gql, self.b).get(board.READY, []) if p.get('repo') in self.b.repos
                and not tracking.alone(self.b, p.get('review_labels'))]  # tangentswarm #1017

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
                             "MinBot pass queues it for the Merging place (one PR at a time)")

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


def _parts(board_number, serves):
    """The boards a command for project board_number runs on (tangentswarm #594): the parts of
    the project that serves() holds for (Project 4: the staging board and its flow part, each
    with its own repos and flow); the first part when none does, so the command still says why
    it does nothing."""
    b = board.by_number(board_number)
    if b is None:
        raise ValueError(f"no board {board_number}")
    found = board.parts(b)
    return [x for x in found if serves(x)] or found[:1]


def backfill(board_number, **kw):
    out = []
    for b in _parts(board_number, lambda x: x.staging):
        out += Backfill(b, **kw).run()
    return out


def run(board_number, **kw):
    out = []
    for b in _parts(board_number, sweeps):
        out += Sweep(b, **kw).run()
    return out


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
    for n in dict.fromkeys(b.number for b in swept_boards()):  # one request a project (#594: two parts)
        (enqueue or queue)(n, by='swarm-promoted')
        out.append(n)
    return out
