"""The merge side of Ready (tangentswarm #212, the staging-first flow of methodology PR #205).

Ready is the board owner bot's column (minbot on Project 4, MethBot on Project 6). The swarm
wakes the bot when a card enters Ready (readywake, #208). The bot reviews the PR on staging,
then calls this tool:

    swarm-ready-merge OWNER/REPO PR [--head SHA]           merge the staged head to main
    swarm-ready-merge OWNER/REPO PR --send-back "WHY"       send the PR back to In Progress

The merge, on a fresh read, in this order:
  1. The PR's card is in Ready on its board, and the PR is open. Else no change.
  2. The staged record: the head and the route (Ready or Human Review, board.after_staging)
     that the swarm recorded when the card left the Merging step (note_staged). No record:
     the PR was never on staging, so no change.
  3. The head changed since the Merging step (the PR head, or the --head the bot reviewed, is
     not the staged head): the card goes back to In Progress (see the send-back).
  4. A PR that went to Human Review after staging needs a move of its card from Human Review
     to Ready at that head (note_approved, from the webhook). Whoever made the move counts
     (Michal or a bot such as minbot, tangentswarm #487); board.move_card refuses that move
     for every swarm tool (#210). The recorded
     route decides it, not a second label read, so the merge and the routing always agree.
  5. No `blocked` label (tangentswarm #245: a bot holds the merge), not a draft, base main (the
     board's base, tangentswarm #220), and GitHub says MERGEABLE (UNKNOWN is read again a few
     times). A tangentswarm PR that changes a board-flow file also changes a state-matrix test
     (statematrix.pr_problem, tangentswarm #243), on the same read.
  6. `gh pr merge --merge --match-head-commit <staged head>`, then a new read must show the PR
     MERGED at that head. It never waits on any other PR in Ready or Human Review.
     tangentswarm #977: for a tangentswarm PR the deploy's test suite must have passed on this
     head merged onto the main of now (mergesuite). No result yet: it stays in Ready, and the run
     starts. A failed suite is a failed test run (self.red, below).
  7. After the merge: the head branch is deleted (a branch of this repo only, never main). The
     merge event does the rest, as for every merge: swarm-webhook closes the issues, moves the
     cards to Done, runs the cascade (so the next PR may enter Merging) and the worker cleanup
     (mergecleanup: the worker's window closes and its worktree is retired). For a Project 6
     repo this tool also runs that cleanup itself (p6merge, once per PR and head).

The plain sweep (tangentswarm #414, swarm-advance --ready-sweep, readysweep): the swarm itself
merges each Ready PR with this class and no AI (plain=True). Then a head that changed after
the Merging step is no send-back: the PR stays in Ready with the reason. Step 5 also needs, on
the same read: the closing link (the PR closes at least one issue), no unresolved review
thread, and CI passed on the head (plain_problem). Every review thread is read (tangentswarm
#516: read follows the earlier pages of a PR with more than 100, p6merge.all_threads); only a
page that cannot be read is a refusal (self.unfinished). An outdated Codex thread does not block when
Codex's latest receipt on the head reports no major issues and Codex has no finding on the head
(tangentswarm #445, passed_outdated), or when the head has no receipt and its clean result is
carried from a head with the same patch (tangentswarm #504, codexcarry.carried); right before the merge the sweep resolves such a thread
and replies with a note that points to the receipt. A thread that is not outdated still blocks. CI on a board with staging (Project 4): a
real run of each Linux test workflow (stagingplace.TESTS: rs.yml, mna.yml and web.yml) that applies
concluded success on the head; a skipped or cancelled run is no pass. A workflow whose
pull_request path filters skip every changed file does not apply (stagingplace.applies, as
the Merging place decides it). An applicable workflow with no run on the head is started once
per head (dispatch). CI on a board without staging
(Project 6): every required check on the head passed (p6merge.ci_problem); a workflow whose
path filters exclude every changed file makes no check on the head, so it is not applicable.

The send-back (and step 3): one PR comment with the reason, then the card to In Progress (a
draft). swarm-webhook's sendback action relays that comment to the worker.

tangentswarm #531: in the plain sweep a test run on the head that failed (failure or timed_out;
on Project 6 a required check that failed: self.red) is a send-back too, with the end of the
failing log in the comment (red_log). The card and the PR are read again first; a run that a
rerun turned green meanwhile is no send-back. A cancelled or skipped run is no pass and no
test failure: that PR stays in Ready with the reason.

tangentswarm #467 (platform #783 held Ready for hours with no closing link): in the plain sweep,
a refusal that the worker can fix (no closing link, or no state-matrix test: self.fixable) is a
send-back too, after a fresh read of the card and the PR shows the same head and the same kind
of reason. So the PR gives up the place, and the next one can enter Merging.
tangentswarm #576: a Dependabot PR needs no closing link (noissue.exempt): closing_problem
passes it, and every other check here is the same as for any PR.

tangentswarm #586 (tangentstorm/b4 #80 sat in Ready all night with a conflict with main, and
the sweep refused it every 5 minutes): on a board without staging, a Ready PR whose head
conflicts with its base goes back to its worker (send_back_conflict), from the sweep and from
a bot's call alike. The relay goes to its Claude (a parked session is resumed; a relay that
no Claude takes now is kept), then the card goes to In Progress (a draft), and a PR with no
worker at all gets one. No PR comment is needed for it. The conflict is read before the
plain checks: a head that conflicts cannot merge, whatever they say. On the platform board
the merge-to-main pass (promoted.main_pass) sends such a PR back, as before.

Every swarm move out of Merging calls note_staged: the Merging place's pass on Project 4
(stagingplace.Place.leave, tangentswarm #381; the old promoted fast path is gone); on a board without a staging site (Project 6), the MinBot pass that
routes the card is that step.
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys
import time
from pathlib import Path

from . import board, localcfg, statematrix

MERGEABLE_TRIES = 3
MERGEABLE_WAIT = 3.0

FIELDS = ("number state isDraft author{__typename login} baseRefName headRefOid headRefName headRepository{nameWithOwner} mergeable "
          "labels(first:50){nodes{name}} " + statematrix.FILES_FIELD)
# tangentswarm #414: the plain sweep reads the closing links, the review threads and the
# required checks of the head too (the same shapes p6merge reads)
PLAIN_FIELDS = FIELDS + """ closingIssuesReferences(first:10){nodes{number state repository{nameWithOwner}}}
 reviewThreads(last:100){pageInfo{hasPreviousPage startCursor}
  nodes{id isResolved isOutdated comments(first:30){nodes{author{login} originalCommit{oid} body}}}}
 comments(last:60){nodes{author{login} body url createdAt}}
 reviews(last:30){nodes{author{login} commit{oid} comments(first:20){totalCount nodes{body}}}}
 commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:100){pageInfo{hasNextPage} nodes{__typename
  ...on CheckRun{name status conclusion detailsUrl isRequired(pullRequestNumber:%d)}
  ...on StatusContext{context state targetUrl isRequired(pullRequestNumber:%d)}}}}}}}"""
LINUX_OK = ('success',)  # tangentswarm #414: a skipped or cancelled Linux run does not count
# tangentswarm #531: a test run that ran and failed is the worker's job: the plain sweep sends
# the PR back to In Progress with the failing log. A cancelled or skipped run is no pass, but
# it is no test failure either: it stays a judgment, as before.
LINUX_RED = ('failure', 'timed_out')
# the words of a red-CI send-back comment: swarm-webhook's sendback relay reads them (it tells
# the worker to fix the tests on this PR, and it never adds the "Codex passed" rule to it)
CI_RED = 'CI failed at the Ready merge'
RESOLVE_Q = 'mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}'
REPLY_Q = ('mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply('
           'input:{pullRequestReviewThreadId:$id,body:$body}){comment{id}}}')


NO_CLOSING = 'the PR body lists no issue that it closes (no closing link)'


def conflict_text(repo, n, head, base='main'):
    """tangentswarm #586: the worker relay of a Ready PR on a board without staging whose head
    conflicts with its base. Such a worker rebases (its brief: never merge main into the
    branch; boardflow.conflict_text says the same for Auto Review)."""
    return (f"Coordinator: {repo}#{n} cannot merge from Ready: your head {head[:8]} conflicts with {base} "
            f"(GitHub mergeable is CONFLICTING), so it is back in In Progress. Rebase on origin/{base} and "
            f"resolve the conflicts (git fetch origin; git rebase origin/{base}). Do not merge {base} into the "
            "branch. Run the tests, push with --force-with-lease, then follow your brief for the next review.")


def closing_problem(pr):
    """tangentswarm #467 (platform #783): NO_CLOSING when PR read pr closes no issue, else None.
    A read without the closingIssuesReferences field cannot tell: None (the next read that
    has it decides). tangentswarm #576: a Dependabot PR needs no closing issue (noissue.exempt
    reads the author of the same read): None."""
    from . import noissue
    if not isinstance(pr, dict) or 'closingIssuesReferences' not in pr:
        return None
    if noissue.exempt(pr):
        return None
    if [i for i in (pr.get('closingIssuesReferences') or {}).get('nodes') or [] if i]:
        return None
    return NO_CLOSING


def closing_text(repo, n, head, frm):
    """tangentswarm #467: the worker relay of a PR that may not leave column frm because it
    closes no issue (closing_problem)."""
    return (f"Coordinator: {repo}#{n} cannot leave {frm}: {NO_CLOSING}, so the swarm cannot merge it "
            f"(head {head[:8]}). Add a closing line for the issue that this PR builds to the PR body, "
            "for example \"Closes #N\" (or \"Closes OWNER/REPO#N\" for an issue in another repo). "
            "Then follow your brief for the next review.")


def latest_receipt(pr, head):
    """tangentswarm #445: Codex's latest receipt comment on head (a Codex PR comment that names
    "Reviewed commit" and head[:8]), or None."""
    from . import advance
    if not head:
        return None
    got = [c for c in (pr.get('comments') or {}).get('nodes') or []
           if advance._codex(c) and 'Reviewed commit' in (c.get('body') or '') and head[:8] in (c.get('body') or '')]
    return got[-1] if got else None


def passed_outdated(pr, head):
    """tangentswarm #445: (thread ids, receipt) of the unresolved, outdated Codex threads that
    do not block the Ready check, because Codex's latest receipt on head reports no major issues
    and Codex has no finding on head (advance.codex_decision with no carry). Else ([], None).
    A thread that is not outdated, or not Codex's, still blocks.
    tangentswarm #504 (platform #458 held Ready 10 hours): a head with no Codex receipt of its
    own, whose clean result the swarm carried from a head with the same patch
    (codexcarry.carried), passes on the receipt of that head. The receipt then has the key
    'carried_from'. A receipt on head itself always decides first."""
    from . import advance, codexcarry
    rec = latest_receipt(pr, head)
    if rec:
        if not advance._receipt(rec.get('body') or '', head):
            return [], None
        if advance.codex_decision(pr, carry=False)[0] != 'clean':
            return [], None
    else:
        frm = codexcarry.carried(pr) if head else None
        rec = latest_receipt(pr, frm) if frm else None
        if not rec or not advance._receipt(rec.get('body') or '', frm):
            return [], None
        if advance.codex_decision(pr, carry=True)[0] != 'clean':
            return [], None
        rec = dict(rec, carried_from=frm, selection_only=codexcarry.selection_only(pr))
    ids = [t.get('id') for t in (pr.get('reviewThreads') or {}).get('nodes') or []
           if t.get('id') and not t.get('isResolved') and t.get('isOutdated')
           and advance._codex(((t.get('comments') or {}).get('nodes') or [{}])[0])]
    return ids, rec


# -- the records: the staged head and Michal's approval ------------------------------------

def store_path():
    """Read at call time (tests move HOME)."""
    return Path(os.environ.get('SWARM_READY_MERGE_STORE')
                or Path.home() / '.local' / 'state' / 'swarm-flow' / 'ready-merge.json')


def _load():
    try:
        d = json.loads(store_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=0, sort_keys=True))
    os.replace(tmp, path)


@contextlib.contextmanager
def _locked():
    """An interprocess lock of the whole load, update and save (Codex on PR #236: the webhook's
    approval and the promote's staged head must not overwrite each other)."""
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix('.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _note(kind, repo, n, head, now=None, **extra):
    """Never raises: a record must never stop a move."""
    if not head:
        return
    try:
        with _locked():
            d = _load()
            d.setdefault(kind, {})[f"{repo}#{int(n)}"] = dict(extra, head=head, at=time.time() if now is None else now)
            _save(d)
    except (OSError, ValueError, TypeError):
        pass


def _rec(kind, repo, n):
    return (_load().get(kind) or {}).get(f"{repo}#{int(n)}") or {}


def note_staged(repo, n, head, to, now=None):
    """The swarm moved PR n out of the Merging step at head, to column to (board.READY, or
    board.HUMAN_REVIEW for a human-review PR: board.after_staging decided it)."""
    _note('staged', repo, n, head, now, to=to)


def staged(repo, n):
    """{head, to, at} of the last move out of Merging, or {}."""
    return _rec('staged', repo, n)


def staged_head(repo, n):
    return staged(repo, n).get('head')


def note_approved(repo, n, head, now=None):
    """PR n moved from Human Review to Ready at head (the webhook; whoever moved it, #487;
    never a swarm tool, #210)."""
    _note('approved', repo, n, head, now)


def approved_head(repo, n):
    return _rec('approved', repo, n).get('head')


# -- the run --------------------------------------------------------------------------------

class ReadyMerge:
    """One call of the board owner bot for one PR. Every side effect goes through gql, sh or
    the executor (webhook.Executor: card reads, moves and the worker relay), so tests use fakes."""

    def __init__(self, repo, n, head=None, send_back=None, gql=None, sh=None, ex=None, p6cleanup=None,
                 sleep=time.sleep, dry=False, plain=False, runs=None, doc=None, dispatch=None, log=None,
                 relay=None, start=None):
        self.repo, self.n, self.head, self.why_back = repo, int(n), head or None, send_back
        self._gql, self._sh, self._ex, self._p6cleanup = gql, sh, ex, p6cleanup
        self.sleep, self.dry = sleep, dry
        self.plain, self._runs = plain, runs  # tangentswarm #414: the swarm's own sweep, no AI
        self._doc, self._dispatch = doc, dispatch  # the workflow YAML read and the workflow start
        self.wait = False  # a refusal that only waits (CI running, the approval, a hold): no judgment needed
        self.passed = ([], None, '')  # tangentswarm #445: outdated Codex threads the head's receipt passed
        self.gone = False  # the card left Ready or the PR is not open: nothing to record
        # tangentswarm #467: a refusal its worker can fix (no closing link, no state-matrix
        # test): the plain sweep sends the PR back, so it does not hold the place in Ready
        self.fixable = False
        # tangentswarm #516: a refusal because the check could not finish (the review threads
        # could not all be read): a limit of the tool, not a judgment of the PR
        self.unfinished = False
        # tangentswarm #531: the test runs on the head that failed ([{name, conclusion, id,
        # html_url}]). CI red at the merge is rework for the worker, not a question for a bot
        # or for Michal: the plain sweep sends the PR back to In Progress with the failing log
        self.red = []
        self._log = log  # the failing log read (stagingplace.failed_log)
        # tangentswarm #586: the head conflicts with the base, on a board without staging: the
        # PR goes back to its worker (send_back_conflict). relay(repo, n, branch, text): the
        # worker relay (tests), (ok, note)
        self.conflict = False
        self._relay, self._start = relay, start  # start(repo, n, branch, head, text, why): the worker start (tests)
        self.notes = []

    # -- tools ------------------------------------------------------------------------------
    def base(self):
        """The base branch of this repo's board (tangentswarm #220, Codex on PR #276: the MinBot
        gate takes the board's base, so this merge must take the same one; default main)."""
        b = board.for_repo(self.repo)
        return b.base_for(self.repo) if b else 'main'

    @property
    def ex(self):
        if self._ex is None:
            from . import webhook
            self._ex = webhook.Executor(dry=self.dry, sh=self._sh)
        self._ex.repo, self._ex.board_ = self.repo, self.b
        return self._ex

    def gql(self, q, /, **v):
        if self._gql is None:
            self._gql = self.ex.g['gql']
        return self._gql(q, **v)

    def sh(self, argv):
        if self._sh:
            return self._sh(argv)
        from . import tick
        return tick.sh(argv, check=True).stdout

    def note(self, line):
        self.notes.append(line)

    def result(self, state, why=''):
        from . import eventdb
        eventdb.log_event('ready-merge', source='readymerge', action=state, pr=self.n, repo=self.repo,
                          notes=self.notes + ([why] if why else []), detail={'head': self.head})
        return {'state': state, 'repo': self.repo, 'pr': self.n, 'why': why, 'notes': self.notes}

    def read(self, threads=True):
        """One fresh read of the PR. The plain read has the review threads: every one of them
        (tangentswarm #516: p6merge.all_threads follows the earlier pages of a PR with more
        than 100). threads=False skips those page reads (a read that only needs the state)."""
        owner, name = self.repo.split('/')
        fields = PLAIN_FIELDS % (self.n, self.n) if self.plain else FIELDS
        d = self.gql(f'query{{repository(owner:"{owner}",name:"{name}"){{p: pullRequest(number:{self.n}){{{fields}}}}}}}')
        pr = ((d or {}).get('repository') or {}).get('p') or {}
        if self.plain and threads:
            from . import p6merge
            pr = p6merge.all_threads(self.gql, self.repo, self.n, pr)
        return pr

    # -- the steps --------------------------------------------------------------------------
    def opted_out(self):
        """Why the swarm leaves this PR alone now (a tracking-only board, tangentswarm #1017), or None.
        Its labels are read now: before the first step and right before each action."""
        from . import tracking
        if not tracking.read_alone(self.gql, self.b, self.repo, self.n):
            return None
        self.wait = self.gone = True
        return tracking.why(self.b, self.repo, self.n)

    def run(self):
        self.b = board.for_repo(self.repo)
        if self.b is None:
            return self.result('refused', f"{self.repo} is not on a swarm board")
        out = self.opted_out()
        if out:
            return self.result('refused', out)
        item, col = self.ex.card_direct(self.n)
        if col != board.READY:
            self.wait = self.gone = True  # it left Ready: nothing to judge here
            return self.result('refused', f"{self.repo}#{self.n} is in {col or 'no column'}, not in Ready: no change")
        pr = self.read()
        if pr.get('state') != 'OPEN':
            self.wait = self.gone = True
            return self.result('refused', f"{self.repo}#{self.n} is {(pr.get('state') or 'not readable').lower()}: no change")
        now = pr.get('headRefOid') or ''
        if self.why_back:
            return self.send_back(item, self.why_back)
        if self.b.holds_merge(self.repo):  # tangentswarm #356: Michal merges this repo by hand
            self.wait = True
            return self.result('refused', f"{self.repo} has hold_merge: no tool merges its PRs; {localcfg.HUMAN} merges "
                                          f"#{self.n} by hand: it stays in Ready")
        rec = staged(self.repo, self.n)
        staged_at = rec.get('head')
        if not staged_at:
            return self.result('refused', f"{self.repo}#{self.n} has no staged head: it was never on staging; "
                                          "it stays in Ready")
        if now != staged_at or (self.head and self.head != staged_at):
            seen = self.head if self.head and self.head != staged_at else now
            if self.plain:  # tangentswarm #414: the reviewed head is not the head: it stays in Ready
                return self.result('refused', f"{self.repo}#{self.n} head {seen[:8]} is not the reviewed head "
                                              f"{staged_at[:8]} (the MinBot pass or Merging receipt): it stays in Ready")
            return self.send_back(item, f"the head changed after the Merging step (staged {staged_at[:8]}, "
                                        f"now {seen[:8]}): it goes back to In Progress, not to {self.base()}")
        # Rule 2: the route the swarm took decides it, not a second label read (the two reads
        # could disagree, Codex on PR #236). A PR sent to Human Review needs a move from Human Review to Ready.
        if rec.get('to') != board.READY and approved_head(self.repo, self.n) != staged_at:
            self.wait = True  # a move from Human Review to Ready approves it
            return self.result('refused', f"{self.repo}#{self.n} went to Human Review after staging, and no move "
                                          f"from Human Review to Ready approved it at {staged_at[:8]}: it stays in Ready")
        why = self.merge_problem(pr)
        if why and self.conflict:  # tangentswarm #586: on every board without staging, plain or not
            return self.send_back_conflict(item, staged_at)
        if why and self.plain and (self.fixable or self.red):  # red: tangentswarm #531
            return self.send_back_fixable(item, staged_at, why)
        if why:
            return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: {why}: it stays in Ready")
        if self.dry:
            return self.result('dry', f"would merge {self.repo}#{self.n} at {staged_at[:8]} to {self.base()}")
        why = self.recheck_passed(staged_at)  # Codex on PR #448: a fresh read right before the resolve
        if why:
            return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: {why}: it stays in Ready")
        out = self.opted_out()  # Codex on PR #1034: the checks took time (UNKNOWN is read again)
        if out:
            return self.result('refused', out)
        self.resolve_passed()
        from . import mergesuite
        with mergesuite.merging(self.repo, self.n, staged_at) as moved:  # tangentswarm #977: until main has it
            if moved:
                self.wait = True
                return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: {moved}: it stays in Ready")
            why = self.late_problem(staged_at) if mergesuite.applies(self.repo) else None
            if why:
                return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: {why}: not merged; "
                                              "the next sweep reads it again")
            out = self.opted_out()  # on every repo, right before the merge
            if out:
                return self.result('refused', out)
            try:
                self.sh(['gh', 'pr', 'merge', str(self.n), '-R', self.repo, '--merge', '--match-head-commit', staged_at])
            except Exception as e:
                return self.result('refused', f"gh pr merge failed: {type(e).__name__}: {str(e)[:200]}")
            why = self.confirm_merged(staged_at)
        if why:
            return self.result('queued', why)
        self.note(f"merged {self.repo}#{self.n} at {staged_at[:8]} to {self.base()}")
        self.after_merge(pr, staged_at)
        return self.result('merged')

    def merge_problem(self, pr, suite=True):
        """Why it may not merge now, or None. UNKNOWN mergeable is read again; each read
        is checked again in full, the state-matrix rule and the blocked label too
        (tangentswarm #243, #245). tangentswarm #586: on a board without staging a head that
        conflicts with the base is read before the plain checks (self.conflict): it cannot
        merge whatever they say, and it must not wait in Ready for one of them. suite False:
        without the deploy's test suite, which the caller has read under the merge lock (#977)."""
        for i in range(MERGEABLE_TRIES):
            why = self.first_problem(pr)
            if why:
                return why
            why = self.plain_problem(pr) if self.plain else None
            if why:
                return why
            if pr.get('mergeable') == 'MERGEABLE':
                return self.suite_problem(pr) if suite else None
            if pr.get('mergeable') != 'UNKNOWN' or i + 1 == MERGEABLE_TRIES:
                break
            self.sleep(MERGEABLE_WAIT)
            pr = self.read()
        self.wait = pr.get('mergeable') == 'UNKNOWN'  # GitHub still computes it: the next pass reads again
        if pr.get('mergeable') == 'CONFLICTING':
            return f"it conflicts with {self.base()} (mergeable CONFLICTING)"
        return f"GitHub does not confirm that it merges cleanly (mergeable {pr.get('mergeable')})"

    def late_problem(self, staged_at):
        """Why the PR may not merge any more, or None: a fresh read of its card, its record and
        every blocker, after the wait for the merge lock and the read of main (Codex on PR #980:
        a `blocked` label or a review thread that came meanwhile changes neither the head nor
        main). It is a wait: the next sweep judges the new reason, and sends it back if needed."""
        _, col = self.ex.card_direct(self.n)
        pr = self.read()
        if col != board.READY or pr.get('state') != 'OPEN':
            self.wait = self.gone = True
            return f"it is {(pr.get('state') or 'not readable').lower()} in {col or 'no column'} now"
        rec = staged(self.repo, self.n)
        if (pr.get('headRefOid') or '') != staged_at or rec.get('head') != staged_at:
            why = f"the head or its staged record changed (the head is {(pr.get('headRefOid') or '?')[:8]})"
        elif rec.get('to') != board.READY and approved_head(self.repo, self.n) != staged_at:
            why = 'its approval from Human Review is gone'
        else:
            why = self.merge_problem(pr, suite=False)
        self.wait = True
        return why

    def suite_problem(self, pr):
        """tangentswarm #977: why the deploy's test suite does not let this head merge, or None.
        The last check, because it starts a run of some minutes: only a PR that passes every
        other check gets one. A failed suite is rework, as red CI is (self.red, #531)."""
        from . import mergesuite
        head = pr.get('headRefOid') or ''
        kind, why, rec = mergesuite.problem(self.repo, self.n, head, dry=self.dry)
        self.wait = kind == 'wait'
        if kind == 'red':
            self.red = [mergesuite.red(self.repo, head, rec)]
        return why or None

    def first_problem(self, pr):
        """The checks of read pr that come before the plain checks, in order, or None: the
        `blocked` label (tangentswarm #245), the state-matrix rule (#243), a draft, the base,
        and on a board without staging a conflict with the base (#586: self.conflict). It
        sets the flags of this read. It makes no read and never waits, so the conflict
        send-back runs it again on each fresh read (Codex on PR #588: a hold that appears
        after the first check must stop the relay and the move too)."""
        from . import blocked
        self.wait = self.fixable = self.unfinished = self.conflict = False
        self.red = []
        if blocked.is_blocked(x.get('name') for x in (pr.get('labels') or {}).get('nodes') or []):
            self.wait = True  # a bot holds it on purpose; the hold's lift wakes it
            return (f"it has the {blocked.LABEL} label (a bot holds the merge; see its "
                    "\"Blocked by:\" comment)")  # tangentswarm #245, on each fresh read
        why = statematrix.pr_problem(pr, self.repo)
        if why:
            self.fixable = True  # tangentswarm #467: the worker adds the matrix test
            return why
        if pr.get('isDraft'):
            return 'it is a draft'
        if pr.get('baseRefName') != self.base():
            return f"it targets {pr.get('baseRefName')}, not {self.base()}"
        if pr.get('mergeable') == 'CONFLICTING' and not self.b.staging:
            self.conflict = True
            return f"it conflicts with {self.base()} (mergeable CONFLICTING)"
        return None

    def applying(self, pr, head):
        """The Linux test workflows (stagingplace.TESTS) that apply to this PR: those whose
        pull_request path filters do not skip every changed file (stagingplace.applies, the
        same rule the Merging place uses; Codex on PR #416: a skipped workflow is never
        started, so it must not be waited for). A file list that is cut, or none, applies all."""
        from . import stagingplace
        files = pr.get('files') or {}
        paths = [f.get('path') or '' for f in files.get('nodes') or []]
        if not paths or (files.get('totalCount') or 0) > len(paths):
            return list(stagingplace.TESTS)
        doc = self._doc or stagingplace.workflow_doc
        return [w for w in stagingplace.TESTS if stagingplace.applies(doc(self.repo, w, head), paths)]

    def dispatch(self, pr, head, workflows):
        """Start each applicable Linux workflow that has no run on the head, once per repo,
        PR, head and workflow (Codex on PR #416: nothing else starts it, so the PR would wait
        in Ready forever). The run goes on the head branch (a branch of this repo only); a run on a
        newer tip is read for that tip, never for this head. Marked only after the start went
        through. Never raises."""
        from . import alerts, flow
        branch = pr.get('headRefName') or ''
        if self.dry or not branch or (pr.get('headRepository') or {}).get('nameWithOwner') != self.repo:
            return
        st = alerts.state()
        for w in workflows:
            once = f"ready-dispatch:{self.repo}#{self.n}@{head}:{w}"
            try:
                with alerts.once_lock(once):
                    if alerts.done_now(st, once):
                        continue
                    errs = (self._dispatch or (lambda ref, wfs, repo: flow.dispatch_tests(ref, wfs, repo=repo)))(
                        branch, [w], self.repo)
                    if errs:
                        self.note(f"{w} not started on {head[:8]}: {'; '.join(errs)[:160]}")
                        continue
                    st.mark(once)
                    self.note(f"started {w} on {branch} at {head[:8]}: it had no run on the head")
            except Exception as e:
                self.note(f"{w} not started on {head[:8]}: {type(e).__name__}: {str(e)[:120]}")

    def plain_problem(self, pr):
        """tangentswarm #414: the checks the plain sweep adds, on the same read, or None: the
        closing link, no unresolved review thread, and CI passed on the head (ci_problem)."""
        from . import p6merge
        if closing_problem(dict(pr, closingIssuesReferences=pr.get('closingIssuesReferences'))):  # PLAIN_FIELDS has it
            self.fixable = True  # tangentswarm #467: the worker fixes it; it must not hold the place
            return NO_CLOSING
        why = p6merge.threads_problem(pr)  # tangentswarm #516: read() followed the pages; a failed page read
        if why:
            self.unfinished = True  # no judgment of the PR: the check could not finish
            return why
        threads = p6merge.unresolved_threads(pr)
        head = pr.get('headRefOid') or ''
        ids, rec = passed_outdated(pr, head)
        self.passed = ([t for t in threads if t in ids], rec, head)
        threads = [t for t in threads if t not in ids]
        if threads:
            return f"{len(threads)} unresolved review thread(s)"
        return self.ci_problem(pr)

    def recheck_passed(self, staged_at):
        """Codex on PR #448: the CI reads after plain_problem take time, and Codex can post a
        findings receipt on the same head meanwhile. So when there are outdated threads to
        resolve, read the PR again right before the resolve and run the thread rule again on
        that read. Why it may not go on, or None (then self.passed is from the new read)."""
        from . import p6merge
        if not self.passed[0]:
            return None  # nothing to resolve: the merge does not depend on a receipt
        pr = self.read()
        head = pr.get('headRefOid') or ''
        if pr.get('state') != 'OPEN' or head != staged_at:
            self.passed = ([], None, '')
            return (f"the PR changed before the outdated Codex threads were resolved "
                    f"({(pr.get('state') or '?').lower()} at {head[:8] or '?'})")
        why = p6merge.threads_problem(pr)
        if why:
            self.passed, self.unfinished = ([], None, ''), True
            return why
        threads = p6merge.unresolved_threads(pr)
        ids, rec = passed_outdated(pr, head)
        self.passed = ([t for t in threads if t in ids], rec, head)
        left = [t for t in threads if t not in ids]
        if left:
            self.passed = ([], None, '')
            return f"{len(left)} unresolved review thread(s) (read again right before the resolve)"
        return None

    def resolve_passed(self):
        """tangentswarm #445: resolve each outdated Codex thread that the head's passing receipt
        let through (plain_problem, on the last read), then reply with a short note that points
        to the receipt. The reply goes only after the resolve went through, so a failed resolve
        is tried again on the next pass and a thread gets one note. Each step on its own: a
        failure is a note and never stops the merge (the thread does not block it)."""
        ids, rec, head = self.passed
        url = (rec or {}).get('url') or 'its receipt comment'
        for tid in ids:
            try:
                self.gql(RESOLVE_Q, id=tid)
            except Exception as e:
                self.note(f"outdated Codex thread {tid} not resolved: {type(e).__name__}: {str(e)[:120]}")
                continue
            try:
                frm = (rec or {}).get('carried_from')
                same = ("differs from it only in the test selection (affected-tests)"
                        if (rec or {}).get('selection_only') else "has the same patch (only the base moved)")
                what = (f"Codex passed {frm[:8]} with no major issues ({url}), and the head {head[:8]} {same}" if frm
                        else f"Codex passed the head {head[:8]} with no major issues ({url})")
                self.gql(REPLY_Q, id=tid, body=f"Outdated. {what}. The Ready sweep resolved this thread.")
            except Exception as e:
                self.note(f"outdated Codex thread {tid} resolved, but the note failed: {type(e).__name__}")
            self.note(f"resolved the outdated Codex thread {tid}: Codex passed {head[:8]}")

    def ci_problem(self, pr):
        """Why CI on the head is not passed, or None. A board with staging (Project 4): a real
        run of each Linux test workflow (stagingplace.TESTS) concluded success on the head. A
        board without staging (Project 6): every required check on the head passed
        (p6merge.ci_problem; a path-filtered workflow that did not run is not applicable).
        Sets self.wait when CI only still runs."""
        from . import p6merge
        head = pr.get('headRefOid') or ''
        if not self.b.staging:
            why = p6merge.ci_problem(pr, head)
            self.wait = bool(why) and why.startswith('required CI is still running')
            if why and not self.wait:  # tangentswarm #531: a required check that failed is rework
                self.red = p6merge.failed_checks(pr, head)
            return why
        from . import flow, localtests, stagingplace
        if localtests.is_local(self.repo):
            return self.ci_problem_local(pr, head)
        try:
            want = self.applying(pr, head)
            runs = (self._runs or (lambda h, repo, wfs: flow.tip_runs(h, repo=repo, workflows=wfs, full=True)))(
                head, self.repo, want) if want else []
        except Exception as e:
            self.wait = True
            return f"the Linux test runs of {head[:8]} could not be read: {type(e).__name__}: {str(e)[:120]}"
        by = {r.get('name'): r for r in runs or []}
        missing = [w for w in want if w not in by]
        running = [w for w in want if w in by and by[w].get('status') != 'completed']
        bad = [f"{w}={by[w].get('conclusion')}" for w in want
               if w in by and by[w].get('status') == 'completed' and by[w].get('conclusion') not in LINUX_OK]
        if bad:
            self.red = [by[w] for w in want if w in by and by[w].get('status') == 'completed'
                        and by[w].get('conclusion') in LINUX_RED]
            return f"Linux tests did not pass on {head[:8]}: {', '.join(bad)} (a skipped or cancelled run is no pass)"
        if missing:
            self.dispatch(pr, head, missing)
        if missing or running:
            self.wait = True
            return (f"Linux tests on {head[:8]} have not passed yet: "
                    + ', '.join([f"{w} has no run" for w in missing] + [f"{w} still runs" for w in running]))
        return None

    def github_green(self, pr, head):
        """True when every Linux test workflow that applies to pr has a successful GitHub run on
        head, or none applies. It only reads; a failed read is False."""
        from . import flow
        try:
            want = self.applying(pr, head)
            if not want:
                return True
            runs = (self._runs or (lambda h, repo, wfs: flow.tip_runs(h, repo=repo, workflows=wfs, full=True)))(
                head, self.repo, want)
            by = {r.get('name'): r for r in runs or []}
            return all(w in by and by[w].get('status') == 'completed' and by[w].get('conclusion') in LINUX_OK
                       for w in want)
        except Exception:
            return False

    def ci_problem_local(self, pr, head):
        from . import localtests
        kind, st = localtests.verdict(self.repo, head)
        if kind == 'pass':
            return None
        if kind == 'fail' and localtests.is_timeout(st) and self.github_green(pr, head):
            # tangentswarm #837: Merging passed this head on the GitHub runs that the removed #735
            # fallback had started. Only a read: a timeout never starts GitHub Actions.
            return None
        if kind == 'fail':  # Codex on PR #677: a failed local run is rework, as a red GitHub run is (#531)
            self.red = [local_red(self.repo, head, st)]
            return f"Local Linux tests failed on {head[:8]}: {st.get('error') or st.get('failed_group') or 'failed'}"
        if kind == 'error':  # tangentswarm #712, #752: the runner's setup failed or it died, not the PR: a wait, no rework
            if not self.dry:
                localtests.start(self.repo, pr.get('number') or self.n, head, pr.get('headRefName') or '')
            self.wait = True
            return f"Local Linux tests on {head[:8]} wait for the runner: {st.get('error') or 'runner setup error'}"
        if kind == 'running':
            self.wait = True
            return f"Local Linux tests on {head[:8]} are still running"
        if self.github_green(pr, head):
            return None
        if not self.dry:
            localtests.start(self.repo, pr.get('number') or self.n, head, pr.get('headRefName') or '')
        self.wait = True
        return f"Local Linux tests on {head[:8]} started"

    def confirm_merged(self, head):
        state = '?'
        for i in range(MERGEABLE_TRIES):
            pr = self.read(threads=False)
            if pr.get('state') == 'MERGED' and pr.get('headRefOid') == head:
                return None
            state = f"{(pr.get('state') or '?').lower()} at {(pr.get('headRefOid') or '?')[:8]}"
            if i + 1 < MERGEABLE_TRIES:
                self.sleep(MERGEABLE_WAIT)
        return (f"gh pr merge ran, but GitHub does not show {self.repo}#{self.n} merged at {head[:8]} "
                f"(it is {state}; a merge queue?): the merge event finishes it")

    def send_back(self, item, why, detail=None, bot=False):
        """The reason as one PR comment, then the card to In Progress (a draft). The comment
        goes first: swarm-webhook's sendback action (tangentswarm #210) relays the comments
        since the head and before the move to the worker, so this tool sends no relay itself.
        detail: more lines of the comment, after the one-line reason (tangentswarm #531: the
        end of the failing log). bot: the comment goes out as minbot (the swarm's GitHub App),
        so the sendback action relays it on every board: on the platform repo the comment relay
        takes a tangentstorm comment for Michal's words and relays it as a request."""
        if self.dry:
            return self.result('dry', f"would send {self.repo}#{self.n} back to In Progress: {why}")
        out = self.opted_out()
        if out:
            return self.result('refused', out)
        body = f"Sent back from Ready: {why}" + (f"\n\n{detail}" if detail else '')
        if bot:
            from .advance import MINBOT
            self.sh([MINBOT, '--apply', 'comment', str(self.n), '--repo', self.repo, '--body', body])
        else:
            self.sh(['gh', 'pr', 'comment', str(self.n), '-R', self.repo, '--body', body])
        if not self.moved(item):
            return self.result('refused', f"{self.repo}#{self.n}: the card was not moved to In Progress (the move "
                                          f"was skipped: see the notes): no send-back ({why})")
        return self.result('sent-back', why)

    def moved(self, item):
        """Move the card to In Progress: True when it moved. Codex on PR #588 (AGENTS.md class
        3): webhook.Executor.move returns False, and does not raise, when the move was skipped
        (an archived card, tangentswarm #177). Then nothing was sent back: no 'sent-back'
        result and no worker start. The card is not in Ready any more (self.gone). A move that
        fails raises, as before."""
        if self.ex.move(self.n, item, board.IN_PROGRESS) is False:
            self.wait = self.gone = True
            self.notes.extend(x for x in getattr(self.ex, 'done', None) or [] if 'not moved' in str(x)
                              and x not in self.notes)
            return False
        return True

    def send_back_fixable(self, item, staged_at, why):
        """tangentswarm #467 (platform #783 held Ready for hours with no closing link, and 11 PRs
        waited behind it): a plain-sweep refusal that its worker can fix (self.fixable) sends
        the PR back to In Progress, so it gives up the place. tangentswarm #531: so does a test
        run on the head that failed (self.red), with the end of its failing log in the
        comment: red CI at the merge is rework, never a question. The card and the PR are read
        again right before the send-back (AGENTS.md class 1): a card that left Ready, a new
        head or a reason that went away meanwhile is left alone, and the next sweep judges it
        again. The send-back comment goes first; swarm-webhook relays it to the worker and
        resumes it. The failing log is read first (it takes seconds), so nothing slow runs
        between those reads and the send-back; it is used only when its run is still red on
        the new read."""
        run, log = self.red_log() if self.red and not self.fixable else (None, '')
        item2, col = self.ex.card_direct(self.n)
        if col != board.READY:
            self.wait = self.gone = True
            return self.result('refused', f"{self.repo}#{self.n} is in {col or 'no column'} now, not in Ready: "
                                          "no send-back")
        pr = self.read()
        if pr.get('state') != 'OPEN' or (pr.get('headRefOid') or '') != staged_at:
            return self.result('refused', f"{self.repo}#{self.n} changed before the send-back "
                                          f"({(pr.get('state') or '?').lower()} at {(pr.get('headRefOid') or '?')[:8]}): "
                                          "it stays in Ready; the next sweep reads it again")
        now = self.merge_problem(pr)
        if now and self.red and not self.fixable:
            return self.send_back(item2 or item, f"{CI_RED}: {now}: the plain Ready merge cannot merge "
                                                 f"{staged_at[:8]}; {self.red_fix()}, then follow your brief "
                                                 "for the next review",
                                  detail=log if run in self.red else '', bot=True)
        if not (now and self.fixable):
            return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: the reason changed before the "
                                          f"send-back ({now or 'none now'}): it stays in Ready; the next sweep "
                                          "reads it again")
        fix = (f"add a closing line for the issue it builds (for example \"Closes #N\") to the PR body"
               if now == NO_CLOSING else "fix it and push")
        return self.send_back(item2 or item, f"{now}: the plain Ready merge cannot merge {staged_at[:8]}; "
                                             f"{fix}, then follow your brief for the next review")

    def send_back_conflict(self, item, staged_at):
        """tangentswarm #586 (tangentstorm/b4 #80 sat in Ready all night, refused every sweep):
        a Ready PR on a board without staging whose head conflicts with its base goes back to
        its worker. As boardflow.back_to_rework does for Auto Review: the relay goes to its
        Claude (tell_worker), once per repo, PR and head (a once-key, marked only after the
        relay went in or was kept); then the card moves to In Progress (the move makes the PR
        a draft), and a PR with no worker at all gets one (boardflow.start_rework_worker).
        The card and the PR are read again right before the relay and right before the move
        (AGENTS.md class 1): a card that left Ready, a new head or a conflict that went away is
        left alone. A move that fails raises: the key keeps the relay from a second send, and
        the next sweep moves the card."""
        from . import alerts
        if self.dry:
            return self.result('dry', f"would send {self.repo}#{self.n} back to In Progress: it conflicts with "
                                      f"{self.base()} at {staged_at[:8]}")
        item, pr, why = self.conflict_now(item, staged_at, 'before the send-back')
        if pr is None:
            return self.result('refused', why)
        branch, base = pr.get('headRefName') or '', self.base()
        text = conflict_text(self.repo, self.n, staged_at, base)
        once = f"ready-conflict:{self.repo}#{self.n}@{staged_at}"
        st = alerts.state()
        with alerts.once_lock(once):
            if not alerts.done_now(st, once):
                ok, said = self.tell_worker(branch, text)
                if not ok:
                    return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: it conflicts with {base}, "
                                                  f"and the relay to its worker did not go in and cannot be kept "
                                                  f"({said}): it stays in Ready; the next sweep tries again")
                st.mark(once)
                self.note(f"{self.repo}#{self.n}: the conflict relay: {said}")
        item, pr, why = self.conflict_now(item, staged_at, 'during the relay')
        if pr is None:
            return self.result('refused', why)
        if not self.moved(item):
            return self.result('refused', f"{self.repo}#{self.n}: the card was not moved to In Progress (the move "
                                          "was skipped: see the notes): no send-back, no worker start")
        why = f"it conflicts with {base} at {staged_at[:8]} (mergeable CONFLICTING): its worker has the relay"
        self.start_worker(pr, branch, staged_at, text, why)
        return self.result('sent-back', why)

    def conflict_now(self, item, staged_at, when):
        """(item, PR read, None) when, on a fresh read of the card and the PR, the card is in
        Ready and the open PR at staged_at still has the conflict as its first problem
        (first_problem: a `blocked` label, a missing state-matrix test, a draft or another
        base that appeared meanwhile decides first); else (item, None, why not)."""
        item2, col = self.ex.card_direct(self.n)
        if col != board.READY:
            self.wait = self.gone = True
            return item, None, (f"{self.repo}#{self.n} is in {col or 'no column'} now, not in Ready ({when}): "
                                "no send-back")
        out = self.opted_out()  # before the relay, and again before the move
        if out:
            return item, None, out
        pr = self.read(threads=False)
        if pr.get('state') != 'OPEN' or (pr.get('headRefOid') or '') != staged_at:
            return item, None, (f"{self.repo}#{self.n} changed {when} ({(pr.get('state') or '?').lower()} at "
                                f"{(pr.get('headRefOid') or '?')[:8]}): it stays in Ready; the next sweep reads it again")
        why = self.first_problem(pr)  # the hold, the matrix rule, a draft and the base come first, as in run()
        if not self.conflict:
            self.wait = self.wait or pr.get('mergeable') == 'UNKNOWN'
            return item, None, (f"{self.repo}#{self.n} at {staged_at[:8]}: the conflict is not confirmed {when} "
                                f"({why or 'mergeable ' + str(pr.get('mergeable'))}): it stays in Ready; "
                                "the next sweep reads it again")
        return item2 or item, pr, None

    def tell_worker(self, branch, text):
        """(ok, note): the relay to the PR's Claude (slots.tell_p6: a parked session is resumed
        first; a prompt that is not empty keeps the relay). When no Claude can take it now, the
        relay is kept (parking.hold_wake) and parking.retry_held sends it later."""
        if self._relay:
            return self._relay(self.repo, self.n, branch, text)
        from . import parking, slots
        ok, said = slots.tell_p6(self.repo, self.n, branch, text, keep=True)
        if not ok and branch:
            parking.hold_wake(self.repo, self.n, branch, text=slots.one_line(text), why=said)
            return True, f"no Claude took it now ({said}); the relay is kept (parking.retry_held)"
        return ok, said

    def start_worker(self, pr, branch, head, text, why):
        """A PR with no live Claude and no parked session gets a worker with the relay text as
        its brief (boardflow.start_rework_worker: once per repo, PR, head and reason; only on a
        board that runs the swarm flow). Never raises: the card has moved."""
        import types
        from . import boardflow, noissue
        try:
            if self._start:
                return self._start(self.repo, self.n, branch, head, text, why)
            boardflow.start_rework_worker(types.SimpleNamespace(out=self.note), self.repo, self.n, branch, head,
                                          'ready-conflict', text, why, pr.get('url') or '',
                                          no_issue=noissue.exempt(pr), by='The Ready merge')
        except Exception as e:
            self.note(f"{self.repo}#{self.n}: the worker start for the conflict failed ({type(e).__name__}: "
                      f"{str(e)[:160]}); the idle sweep starts one later")

    def red_fix(self):
        """What the worker does about the failed runs (self.red): where their logs are."""
        urls = [r['html_url'] for r in self.red if r.get('html_url')]
        logs = [r['local']['log'] for r in self.red if (r.get('local') or {}).get('log')]
        where = urls[0] if urls else (f"local log {logs[0]}" if logs else '')
        return ("the tests failed on the exact head that would merge: read the failing log"
                + (f" ({where})" if where else '') + ", fix the root cause and push")

    def red_log(self):
        """(run, text): the end of the failing log of the first failed run that has one, as
        the last part of the send-back comment ((None, '') when no log can be read: the reason names the run). A
        read that fails is a note and never stops the send-back. A log with a mark of the
        swarm's own comments in it (webhook.ours: the sendback relay skips such a comment, so
        the worker would get nothing) is left out too."""
        from . import localtests, stagingplace, webhook
        for r in self.red:
            try:
                log = (localtests.fail_log(r['local']) if r.get('local')
                       else (self._log or stagingplace.failed_log)(self.repo, r))
            except Exception as e:
                self.note(f"failing log of {r.get('name')} not read: {type(e).__name__}: {str(e)[:120]}")
                continue
            if log and webhook.ours(log):
                self.note(f"failing log of {r.get('name')} left out: it has a mark of the swarm's own comments")
            elif log:
                return r, f"{r.get('name')}: " + stagingplace.log_block(log)
        return None, ''

    def after_merge(self, pr, head):
        """Each step on its own: a failed step is a note, and the rest go on."""
        branch, own = pr.get('headRefName') or '', (pr.get('headRepository') or {}).get('nameWithOwner')
        if branch and own == self.repo and branch not in ('main', self.base()):  # never the base branch
            try:  # GitHub may have deleted it already (delete-branch-on-merge): that is fine
                self.sh(['gh', 'api', '-X', 'DELETE', f'repos/{self.repo}/git/refs/heads/{branch}'])
                self.note(f"deleted the branch {branch}")
            except Exception as e:
                self.note(f"branch {branch} not deleted ({type(e).__name__}: {str(e)[:120]}); "
                          "GitHub may have deleted it on merge")
        from . import p6merge
        if board.is_flow_repo(self.repo):  # tangentswarm #220: a board that runs the swarm flow
            try:
                res = (self._p6cleanup or p6merge.run)(self.repo, self.n, head, 'merged', gql=self.gql, sh=self.sh)
                self.note('Project 6 cleanup: ' + ('; '.join(res.get('notes') or []) or res.get('why') or 'done'))
            except Exception as e:
                self.note(f"Project 6 cleanup failed: {type(e).__name__}: {str(e)[:160]}; the merge event retries it")
        else:
            self.note('the merge event closes the issues, moves the cards to Done, runs the cascade and '
                      'cleans up the worker')


def local_red(repo, head, st):
    """A failed local test run (localtests record st) as one entry of ReadyMerge.red, so it
    takes the send-back path of a red GitHub run (Codex on PR #677). Its fields come from the
    record only, so two reads of one unchanged record give equal entries (send_back_fixable
    checks that the run whose log it read is still red)."""
    st = st or {}
    return {'name': f"local tests ({st.get('failed_group') or 'failed'})", 'repo': repo, 'head': head,
            'status': 'completed', 'conclusion': 'failure', 'local': st}


def run(repo, n, **kw):
    return ReadyMerge(repo, n, **kw).run()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-ready-merge', description=__doc__.split('\n')[0])
    ap.add_argument('repo', help='OWNER/NAME')
    ap.add_argument('pr', type=int)
    ap.add_argument('--head', help='the full head sha the bot reviewed on staging')
    ap.add_argument('--send-back', metavar='WHY', help='send the PR back to In Progress with this reason')
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args(argv)
    try:
        res = run(a.repo, a.pr, head=a.head, send_back=a.send_back, dry=a.dry)
    finally:  # Codex on PR #416: the Project 6 cleanup's swarmbot wake POSTs in a daemon thread
        from . import webhook
        webhook.drain_posts()
    for line in res['notes']:
        print(line)
    print(f"{res['state']}: {res['why'] or res['repo'] + '#' + str(res['pr'])}")
    return 0 if res['state'] in ('merged', 'sent-back', 'dry') else 1


if __name__ == '__main__':
    sys.exit(main())
