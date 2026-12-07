"""Project 6 worker done: verify, merge and clean up on the server, with no AI (tangentswarm #89).

Before, a Project 6 (tangentswarm, methodology) worker's done report POSTed to MethBot and an
LLM run did fixed steps. Now the swarm does them. Triggers:
  done          the worker MCP handoff in a Project 6 worktree (worker_mcp.p6_done)
  comment       a fallback: the worker's PR comment whose first line is `MERGE-READY <sha>`
                (swarm-webhook, action p6merge)
  merged        the PR's merge event (swarm-webhook do_merged): never a merge; the cleanup of a
                merge the run could not confirm (a merge queue) or one done by hand, or only
                the MethBot POSTs still pending

Verify, all on the exact reported head (problems() lists every check that fails):
  - the PR is open, not a draft, and its base is main
  - head == the reported sha
  - Codex is clean on that head (advance.codex_decision, and the review-state summary of the
    head is completed with has_any_findings and has_unresolved_findings both false: #75/#81;
    Codex's "create an environment" review comment is information, not a finding: #160)
  - no unresolved review thread; an outdated thread counts too, unless the worker replied
  - every required CI check on the head is green
  - GitHub says the PR is MERGEABLE (UNKNOWN is read again a few times, then fails)
  - a tangentswarm PR that changes a board-flow file (fill.py, promoted.py, ...) also changes a
    state-matrix test, tests/test_*matrix*.py (statematrix, tangentswarm #243)
A read that may be cut off fails closed: more than 100 review threads or CI checks is a
reason (so are more than 100 changed files with no matrix test among them), and a Codex
summary or worker reply that is not in the read is not clean.
A PR that is already MERGED at the head into main gets the cleanup with no merge; one
merged into another base is a reason.

All pass: `gh pr merge --merge --match-head-commit <sha>`. Only when a new read shows the PR
MERGED at the head (a merge queue may only queue it), then (each step on its own; a failed
step is reported and the rest go on):
  - the PR card and the closed issue cards go to Done on Project 6 (an issue of the other
    Project 6 repo too, closed in its own repo: tangentswarm #114)
  - the worker cleanup (mergecleanup, tangentswarm #118): an idle Claude in the worktree is
    ended with /exit, the PR's tmux windows (<code>-<PR>-*: swarm for tangentswarm, meth for
    methodology) close, a clean worktree is removed and the local branch deleted. A busy
    worker is never killed: the cleanup stays pending and swarm-promoted retries it. A dirty
    worktree is kept and reported once. Only for a head branch in this repo (never a fork's),
    and only when the local branch has no commit that the merged head does not have
  - one events DB row
  - no deploy note: swarm-webhook starts the deploy of a tangentswarm merge itself
    (tangentswarm.deploy, #113)
  - the Project 6 Backlog pull: about LIVE_TARGET live workers (launches still queued count
    too); the next Backlog issues in the strict pick order (board.pick_key) are each queued as
    one Project 6 launch (p6launch, tangentswarm #98: branch, draft PR, cards, brief,
    worktree, window and Claude, with no AI). Triage is never read, so tickets made from
    proposals stay there. A launch that fails is one MethBot exception (p6launch.execute).

Any check fails: no merge, and one exception POST to MethBot's alert URL with the reasons,
once per PR and head (alerts.tell_methbot 'exception'). The whole run holds the once-lock of
the PR and head, so the done report and the comment cannot both merge. A MethBot POST after
the merge (a cleanup exception) that fails stays in a pending file of the PR and
head; the next done report or MERGE-READY comment of that head sends it, with no new merge.
"""
import os
import re
import time
from pathlib import Path

from . import alerts, board

# tangentswarm #220: the repos are those of every board that runs the swarm flow
# (board.flow_repos(), read at call time); a "manager" board's bot merges its own PRs.
LIVE_TARGET = int(os.environ.get('SWARM_P6_LIVE_TARGET', '4'))
MERGEABLE_TRIES = 3     # reads of an UNKNOWN mergeable before it fails
MERGEABLE_WAIT = 3.0    # s between those reads
WORKER_LOGIN = 'tangentstorm'  # the workers' gh identity (webhook.MICHAL)
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
MERGE_READY_RE = re.compile(r'^\s*MERGE-READY\s+([0-9a-f]{40})\b')
CI_OK = ('SUCCESS', 'NEUTRAL', 'SKIPPED')

FIELDS = """number state isDraft baseRefName headRefOid headRefName headRepository{nameWithOwner} mergeable
 files(first:100){totalCount nodes{path}}
 closingIssuesReferences(first:10){nodes{number state repository{nameWithOwner}}}
 comments(last:60){nodes{author{login} body createdAt}}
 reviews(last:30){nodes{author{login} commit{oid} comments(first:20){totalCount nodes{body}}}}
 reviewThreads(last:100){pageInfo{hasPreviousPage}
  nodes{id isResolved isOutdated comments(first:30){nodes{author{login} originalCommit{oid}}}}}
 commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:100){pageInfo{hasNextPage} nodes{__typename
  ...on CheckRun{name status conclusion isRequired(pullRequestNumber:%d)}
  ...on StatusContext{context state isRequired(pullRequestNumber:%d)}}}}}}}"""

CARD_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  issueOrPullRequest(number:$n){...on PullRequest{projectItems(first:20){nodes{id project{id}}}}
  ...on Issue{projectItems(first:20){nodes{id project{id}}}}}}}"""


def merge_ready_sha(body):
    """The sha of a comment whose first line is `MERGE-READY <full sha>`, else None."""
    first = next((line for line in (body or '').splitlines() if line.strip()), '')
    m = MERGE_READY_RE.match(first)
    return m.group(1) if m else None


def read(gql, repo, n):
    """The PR's FIELDS (one GraphQL read), or {}."""
    owner, name = repo.split('/')
    q = f'query{{repository(owner:"{owner}",name:"{name}"){{p: pullRequest(number:{int(n)}){{{FIELDS % (int(n), int(n))}}}}}}}'
    d = gql(q)
    return ((d or {}).get('repository') or {}).get('p') or {}


def _login(node):
    return (((node or {}).get('author') or {}).get('login') or '').lower()


def unresolved_threads(pr):
    """The review threads that block a merge: every thread that is not resolved. An outdated
    thread counts too, unless the worker replied in it (a comment after the first by
    WORKER_LOGIN, the gh identity the workers post as). Other reviewers' replies do not count."""
    out = []
    for t in (pr.get('reviewThreads') or {}).get('nodes') or []:
        if t.get('isResolved'):
            continue
        cs = (t.get('comments') or {}).get('nodes') or []
        # Codex on PR #90: only the worker's own login (its gh identity) is a worker reply
        replied = any(_login(c) == WORKER_LOGIN for c in cs[1:])
        if t.get('isOutdated') and replied:
            continue
        out.append(t.get('id') or '?')
    return out


def codex_problem(pr, head):
    """Why Codex is not clean on head, or None (the #75/#81 logic: advance.codex_decision is
    clean, and the head's review-state summary is completed with both findings flags false)."""
    from . import advance, codexcarry, codexsummary
    decision, detail = advance.codex_decision(pr)
    if decision != 'clean':
        return f"Codex is not clean on {head[:8]}: {detail}"
    # tangentswarm #162: a result carried to the head needs the summary on its "from" head
    seen = codexcarry.carried(pr) if advance.codex_decision(pr, carry=False)[0] != 'clean' else None
    summary = codexsummary.on_head((pr.get('comments') or {}).get('nodes') or [], seen or head, advance._codex)
    if summary != codexsummary.CLEAN:
        return (f"Codex is not clean on {head[:8]}: no completed review-state summary of the head with "
                f"has_any_findings and has_unresolved_findings false ({summary or 'no summary'})")
    return None


def ci_problem(pr, head):
    """Why the required CI on head is not green, or None. Only required checks count; a
    repo with none required passes."""
    commit = (((pr.get('commits') or {}).get('nodes') or [{}])[-1].get('commit') or {})
    if commit.get('oid') and commit['oid'] != head:
        return f"the CI read is for {commit['oid'][:8]}, not {head[:8]}"
    contexts = (commit.get('statusCheckRollup') or {}).get('contexts') or {}
    if (contexts.get('pageInfo') or {}).get('hasNextPage'):  # a required check may be on the next page
        return 'more than 100 CI checks on the head: the required ones cannot all be read'
    ctx = contexts.get('nodes') or []
    bad, running = [], []
    for c in ctx:
        if not c.get('isRequired'):
            continue
        if c.get('__typename') == 'StatusContext':
            name, state = c.get('context'), (c.get('state') or '').upper()
            if state in ('PENDING', 'EXPECTED'):
                running.append(name)
            elif state != 'SUCCESS':
                bad.append(f'"{name}" {state.lower()}')
            continue
        name = c.get('name')
        if (c.get('status') or '').upper() != 'COMPLETED':
            running.append(name)
        elif (c.get('conclusion') or '').upper() not in CI_OK:
            bad.append(f'"{name}" {(c.get("conclusion") or "no result").lower()}')
    if bad:
        return 'required CI is not green: ' + ', '.join(bad)
    if running:
        return 'required CI is still running: ' + ', '.join(f'"{x}"' for x in running)
    return None


def matrix_problem(pr, repo):
    """Why a tangentswarm PR fails the state-matrix rule (tangentswarm #243), or None: it
    changes a board-flow file and no tests/test_*matrix*.py file. A files list that is cut off
    fails closed unless a matrix test is in it."""
    from . import statematrix
    if repo != statematrix.REPO:
        return None
    files = pr.get('files') or {}
    paths = [(f or {}).get('path') or '' for f in files.get('nodes') or []]
    total = files.get('totalCount')
    return statematrix.missing_matrix_test(paths, complete=total is None or total <= len(paths))


def problems(pr, head, base='main', repo=None):
    """Every reason PR pr of repo may not merge at head; [] when it may. base: the board's base branch."""
    if not pr:
        return ['the PR could not be read']
    out = []
    if pr.get('state') != 'OPEN':
        out.append(f"the PR is {(pr.get('state') or 'not open').lower()}")
    if pr.get('isDraft'):
        out.append('the PR is a draft')
    if pr.get('baseRefName') and pr.get('baseRefName') != base:
        out.append(f"the PR targets {pr.get('baseRefName')}, not {base}")
    now = pr.get('headRefOid') or ''
    if now != head:
        out.append(f"the PR head is {now[:8] or 'unknown'}, not the reported {head[:8]}")
        return out  # the other checks would read another head
    why = codex_problem(pr, head)
    if why:
        out.append(why)
    if ((pr.get('reviewThreads') or {}).get('pageInfo') or {}).get('hasPreviousPage'):
        out.append('more than 100 review threads: they cannot all be read')  # Codex on PR #90: no part read
    threads = unresolved_threads(pr)
    if threads:
        out.append(f"{len(threads)} unresolved review thread(s)")
    why = ci_problem(pr, head)
    if why:
        out.append(why)
    why = matrix_problem(pr, repo)
    if why:
        out.append(why)
    m = pr.get('mergeable')
    if m != 'MERGEABLE':
        out.append('the PR conflicts with main' if m == 'CONFLICTING'
                   else f"GitHub has not confirmed the PR merges cleanly (mergeable {m})")
    return out


class P6Merge:
    """One run for one PR and head. Every side effect is a method or an injected callable, so
    the tests run with no network, no tmux and no real git."""

    def __init__(self, repo, n, head, trigger, gql=None, sh=None, tell=None, wake=None, cleanup=None,
                 live=None, backlog=None, sleep=time.sleep, wt=None, st=None, now=time.time, launch=None,
                 inflight=None, retry=None):
        self.repo, self.n, self.head, self.trigger = repo, int(n), head, trigger
        self._gql, self._sh, self.tell = gql, sh, tell or alerts.tell_owner_bot
        self.wake = wake or (lambda why, key, pr: alerts.wake_swarmbot(why, key, pr=pr))
        self._cleanup, self._retry = cleanup, retry  # mergecleanup.after_merge and .retry (tangentswarm #118)
        self._live, self._backlog = live, backlog
        self._launch, self._inflight = launch, inflight
        self.sleep, self.wt, self.st, self.now = sleep, wt, st, now
        self.notes = []

    # -- tools ------------------------------------------------------------------------------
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

    def note(self, line):
        self.notes.append(line)

    def base(self):
        """The base branch of this repo's board (tangentswarm #220; default main)."""
        b = board.for_repo(self.repo)
        return b.base_for(self.repo) if b else 'main'

    # -- the run ----------------------------------------------------------------------------
    def run(self):
        if not board.is_flow_repo(self.repo):
            return {'merged': False, 'why': f"{self.repo} is not on a board that runs the swarm flow (no automatic merge)"}
        if not SHA_RE.match(self.head or ''):
            return {'merged': False, 'why': f"the full head sha is needed (got {self.head!r})"}
        st = self.st or alerts.state()
        once = f"p6merge:{self.repo}#{self.n}@{self.head}"
        with alerts.once_lock(once):
            if alerts.done_now(st, once):
                self.retry_cleanup()  # tangentswarm #118: a cleanup left busy is tried again
                left = self.deliver([])  # Codex on PR #90: a POST that failed after the merge goes now
                return {'merged': True, 'already': True, 'pr': self.n, 'repo': self.repo, 'head': self.head,
                        'notes': self.notes, 'undelivered': left,
                        'why': f"{self.repo}#{self.n} at {self.head[:8]} was already merged by the swarm"}
            pr, why = self.verify()
            # merged at this head into main (Codex on PR #90: a merge into another base is not done)
            elsewhere = pr.get('state') == 'MERGED' and pr.get('headRefOid') == self.head \
                and pr.get('baseRefName') == self.base()
            if why and not elsewhere:
                return self.refuse(why)
            if elsewhere:
                self.note(f"{self.repo}#{self.n} was already merged at {self.head[:8]}: cleanup only")
            else:
                try:
                    self.sh(['gh', 'pr', 'merge', str(self.n), '-R', self.repo, '--merge',
                             '--match-head-commit', self.head])
                except Exception as e:
                    return self.refuse([f"gh pr merge failed: {type(e).__name__}: {str(e)[:200]}"])
                why = self.confirm_merged()
                if why:  # Codex on PR #90: a merge queue only queues it; no cleanup until GitHub merged it
                    return self.refuse([why])
                self.note(f"merged {self.repo}#{self.n} at {self.head[:8]}")
            st.mark(once)
        self.after_merge(pr)
        return {'merged': True, 'pr': self.n, 'repo': self.repo, 'head': self.head, 'notes': self.notes}

    def verify(self):
        """(pr, [reasons]): a fresh read; GitHub's UNKNOWN mergeable is read again."""
        pr = {}
        for i in range(MERGEABLE_TRIES):
            try:
                pr = read(self.gql, self.repo, self.n)
            except Exception as e:
                return {}, [f"the PR could not be read: {type(e).__name__}: {str(e)[:160]}"]
            if pr.get('mergeable') != 'UNKNOWN' or pr.get('state') != 'OPEN':
                break
            if i + 1 < MERGEABLE_TRIES:
                self.sleep(MERGEABLE_WAIT)
        return pr, problems(pr, self.head, self.base(), self.repo)

    def confirm_merged(self):
        """None when GitHub shows the PR MERGED at the head (read again a few times), else why
        not. The merge command can end with the PR only in a merge queue."""
        state = '?'
        for i in range(MERGEABLE_TRIES):
            try:
                pr = read(self.gql, self.repo, self.n)
            except Exception as e:
                pr, state = {}, f"not readable ({type(e).__name__})"
            else:
                if pr.get('state') == 'MERGED' and pr.get('headRefOid') == self.head:
                    return None
                state = f"{(pr.get('state') or '?').lower()} at {(pr.get('headRefOid') or '?')[:8]}"
            if i + 1 < MERGEABLE_TRIES:
                self.sleep(MERGEABLE_WAIT)
        return (f"gh pr merge ran, but GitHub does not show the PR merged at {self.head[:8]} (it is {state}; "
                "a merge queue?): no cleanup yet; the next report of this head, or the merge event, finishes it")

    def refuse(self, why):
        """No merge: one exception to MethBot (once per PR and head) and an events row."""
        from . import eventdb
        text = '; '.join(why)
        sent = self.tell('exception', self.repo, self.n, head=self.head,
                         reason=f"{self.repo}#{self.n} was not merged at {self.head[:8]} ({self.trigger}): {text}")
        eventdb.log_event('p6-merge', source='p6merge', action='refused', pr=self.n, repo=self.repo,
                          notes=[text], detail={'head': self.head, 'trigger': self.trigger, 'methbot': str(sent)})
        return {'merged': False, 'pr': self.n, 'repo': self.repo, 'head': self.head, 'why': text,
                'methbot': sent is True or sent == 'already sent'}

    def after_merge(self, pr):
        from . import eventdb
        problems_, notices = [], []
        for step in (self.cards, self.cleanup):
            try:
                step(pr)
            except Exception as e:
                problems_.append(f"{step.__name__}: {type(e).__name__}: {str(e)[:200]}")
        eventdb.log_event('p6-merge', source='p6merge', action='merged', pr=self.n, repo=self.repo,
                          notes=self.notes + problems_, detail={'head': self.head, 'trigger': self.trigger})
        for step in (self.pull,):
            try:
                notices += step(pr) or []
            except Exception as e:
                problems_.append(f"{step.__name__}: {type(e).__name__}: {str(e)[:200]}")
        if problems_:
            self.notes += problems_
            notices.append({'kind': 'exception', 'key': 'cleanup',
                            'reason': f"{self.repo}#{self.n} merged at {self.head[:8]}, but: " + '; '.join(problems_)})
        self.deliver(notices)

    # -- MethBot POSTs after the merge: kept until delivered (Codex on PR #90) -------------------
    def pending_path(self):
        import hashlib
        key = hashlib.sha1(f"{self.repo}#{self.n}@{self.head}".encode()).hexdigest()[:20]
        return Path(alerts.STATE).parent / 'p6merge-pending' / f"{key}.json"  # read at call time: tests move STATE

    def deliver(self, new):
        """Add the new notices ({kind, key, reason}) to this PR and head's pending file, then
        POST each one. A delivered notice (or one MethBot already has) leaves the file; a
        failed POST stays for the next done report or MERGE-READY comment of this head, which
        never merges again. Returns the notices still pending."""
        import json
        path = self.pending_path()
        with alerts.once_lock(f"p6merge-pending:{self.repo}#{self.n}@{self.head}"):
            try:
                pending = json.loads(path.read_text())
            except (OSError, ValueError):
                pending = []
            pending += new
            left = []
            for x in pending:
                sent = self.tell(x['kind'], self.repo, self.n, head=self.head, reason=x['reason'], key=x.get('key', ''))
                if sent is True or sent == 'already sent':
                    self.note(f"MethBot {x['kind']} sent")
                else:
                    left.append(x)
                    self.note(f"MethBot {x['kind']} not sent: {sent}; it is sent again on the next report")
            if left:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix('.tmp')
                tmp.write_text(json.dumps(left))
                os.replace(tmp, path)
            else:
                path.unlink(missing_ok=True)
        return left

    # -- after the merge ----------------------------------------------------------------------
    def card(self, n, repo=None):
        """The item id of PR or issue n of repo (default: this PR's repo) on its board, or None."""
        repo = repo or self.repo
        b = board.for_repo(repo)
        owner, name = repo.split('/')
        d = self.gql(CARD_Q, owner=owner, name=name, n=int(n))
        node = (((d or {}).get('repository') or {}).get('issueOrPullRequest') or {})
        for it in (node.get('projectItems') or {}).get('nodes') or []:
            if b is not None and ((it.get('project') or {}).get('id')) == b.id:
                return it['id']
        return None

    def to_done(self, n, what, repo=None):
        repo = repo or self.repo
        name = f"{what} #{n}" if repo == self.repo else f"{what} {repo}#{n}"
        item = self.card(n, repo)
        if not item:
            return self.note(f"{name} has no Project 6 card")
        board.move_card({}, item, board.DONE, self.sh, n=n, b=board.for_repo(repo), repo=repo)
        self.note(f"{name} card -> Done")

    def cards(self, pr):
        """The PR card and the cards of the issues it closes go to Done. An issue of the other
        Project 6 repo is handled the same way, in its own repo (tangentswarm #114: a closing
        link across repos left tangentswarm #107 open in Active after methodology #111 merged).
        An issue of a repo not on this board is never closed or moved."""
        self.to_done(self.n, 'PR')
        mine = board.for_repo(self.repo)
        for i in (pr.get('closingIssuesReferences') or {}).get('nodes') or []:
            num = i.get('number')
            repo = (i.get('repository') or {}).get('nameWithOwner')
            if not num:
                continue
            if repo != self.repo and (mine is None or repo not in mine.repos):
                self.note(f"#{self.n} closes {repo}#{num}: not a Project 6 issue, left to GitHub")
                continue
            if i.get('state') == 'OPEN':  # GitHub closes it on the merge; this makes sure
                try:
                    self.sh(['gh', 'issue', 'close', str(num), '-R', repo, '--reason', 'completed'])
                except Exception as e:
                    self.note(f"issue {repo}#{num} close: {str(e)[:120]}")
            self.to_done(num, 'issue', repo)

    def cleanup(self, pr):
        """tangentswarm #118: end the worker and remove its worktree (mergecleanup): an idle
        Claude is ended with /exit, its windows close, a clean worktree is removed and the local
        branch deleted. A busy worker is never killed: the cleanup stays pending and
        swarm-promoted (or the next event of this head) tries again. A dirty worktree, or a local
        branch with commits the merged head does not have, is kept and raised once (a cleanup
        exception to MethBot)."""
        from . import mergecleanup
        branch = pr.get('headRefName') or ''
        head_repo = (pr.get('headRepository') or {}).get('nameWithOwner')
        if branch and head_repo != self.repo:  # Codex on PR #90: a fork's branch name says nothing about ours
            return self.note(f"the head branch is in {head_repo or 'an unknown repo'}, not {self.repo}: "
                             "no local worktree or branch is touched")
        if not branch:
            return self.note('no head branch name: worktree and branch left')
        reports = []
        res = (self._cleanup or mergecleanup.after_merge)(
            self.repo, self.n, branch, self.head, report=lambda repo, n, head, text, why: reports.append(text))
        self.notes += res.get('notes') or []
        if res.get('state') == mergecleanup.BUSY and not reports:
            self.note('the worker is busy: the cleanup is pending and is tried again')
        if reports:
            raise RuntimeError('; '.join(reports))

    def retry_cleanup(self):
        """Run this PR's pending cleanup again (mergecleanup.retry). Never raises."""
        from . import mergecleanup
        try:
            res = (self._retry or mergecleanup.retry)(self.repo, self.n)
        except Exception as e:
            return self.note(f"cleanup retry: {type(e).__name__}: {str(e)[:160]}")
        if res:
            self.note(f"cleanup retry: {res.get('state')}: " + '; '.join((res.get('notes') or [])[-3:]))

    def finished(self, pr):
        """The worktree names whose worker no longer counts as live for the pull: this PR's, and
        every Project 6 cleanup still pending (tangentswarm #118: a worker that was busy at the
        merge is ended later, so it must not hold a Backlog slot)."""
        from . import mergecleanup, worktrees
        out = set()
        recs = [dict(repo=self.repo, branch=pr.get('headRefName'))] + list(mergecleanup.load().values())
        for rec in recs:
            if board.is_flow_repo(rec.get('repo')) and rec.get('branch'):
                try:
                    out.add(f"{rec['repo'].split('/')[1]}.{worktrees.branch_slug(rec['branch'])}")
                except Exception:
                    pass
        return out

    def pull(self, pr):
        """The Project 6 Backlog pull: free = LIVE_TARGET - live workers - launches still queued;
        the next free Backlog issues in pick order (not one already queued) are each queued as
        one Project 6 launch (tangentswarm #98: before, they went to MethBot in a 'pull' POST).
        The daemon runs each launch in its own process, so this run does not wait for a Claude
        to start. Returns no notices: a launch that fails tells MethBot itself; a pick that
        could not be queued raises, and after_merge reports it as a cleanup exception."""
        from . import p6launch
        b = board.for_repo(self.repo)
        if b is None or not b.swarm_flow:  # tangentswarm #220: a manager board launches its own workers
            return self.note(f"Backlog pull: {self.repo} is not on a board that runs the swarm flow: none pulled")
        live = (self._live or (lambda: live_workers(exclude=self.finished(pr))))()
        queued = (self._inflight or p6launch.in_flight)()
        free = LIVE_TARGET - live - len(queued)
        if free <= 0:
            return self.note(f"Backlog pull: {live} live Project 6 workers and {len(queued)} queued launches "
                             f"(target {LIVE_TARGET}): none pulled")
        picks = [i for i in (self._backlog or (lambda: backlog_issues(self.gql, b)))()
                 if (i['repo'], int(i['number'])) not in queued][:free]
        if not picks:
            return self.note(f"Backlog pull: {live} live workers, no Project 6 Backlog issue to start")
        after = {'repo': self.repo, 'pr': self.n, 'head': self.head}
        launch = self._launch or (lambda i: p6launch.queue(i['repo'], i['number'], i.get('title') or '', after=after))
        done, failed = [], []
        for i in picks:
            name = f"{i['repo']}#{i['number']}"
            try:
                launch(i)
                done.append(name)
            except Exception as e:  # the next pick still goes
                failed.append(f"{name} ({type(e).__name__}: {str(e)[:120]})")
        if done:
            self.note(f"Backlog pull: queued launches of {', '.join(done)} ({live} live workers, target {LIVE_TARGET})")
        if failed:
            raise RuntimeError('Backlog pull: not queued: ' + ', '.join(failed))
        return []


def live_workers(panes=None, root=None, exclude=()):
    """The number of Project 6 worktrees with a live Claude in a tmux pane. exclude: worktree
    names (<repo>.<slug>) of merged PRs whose worker is still ending (tangentswarm #118)."""
    from . import registry
    root = Path(root or registry.agent_root())
    if panes is None:
        import subprocess
        r = subprocess.run(['tmux', 'list-panes', '-a', '-F', '#{pane_current_path}\t#{pane_current_command}'],
                           capture_output=True, text=True, timeout=30)
        panes = [tuple(line.split('\t', 1)) for line in r.stdout.splitlines() if '\t' in line]
    seen = set()
    for path, cmd in panes:
        p = Path(path)
        top = next((x for x in [p, *p.parents] if x.parent == root), None)
        if top is None or cmd not in ('claude', 'node'):
            continue
        if top.name in exclude:
            continue
        if board.worktree_repo(top.name, top):
            seen.add(top.name)
    return len(seen)


ISSUES_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename ...on Issue{number state title repository{nameWithOwner}
   milestone{title dueOn} labels(first:15){nodes{name}}}}}}}}}"""


def backlog_issues(gql, b, org=None, slow=None):
    """The OPEN issues of board b's repos in its Backlog column, in the strict pick order
    (board.pick_key: fast-track by the lowest number, then the milestone due date, then the
    number). Only Backlog: an issue in Triage (a ticket made from a proposal) is never pulled.
    A slow-track issue is left out unless slow-track pickup is on (slow, default
    slowtrack.enabled()); then it comes after every other issue (tangentswarm #218)."""
    out, cursor = [], None
    while True:
        d = gql(ISSUES_Q, org=org or b.owner, n=b.number, c=cursor)
        items = d['organization']['projectV2']['items']
        for it in items['nodes']:
            c = it.get('content') or {}
            repo = (c.get('repository') or {}).get('nameWithOwner')
            if c.get('__typename') != 'Issue' or c.get('state') != 'OPEN' or repo not in b.repos:
                continue
            if board.column(it.get('fieldValueByName')) != board.BACKLOG:
                continue
            names = [l['name'] for l in (c.get('labels') or {}).get('nodes') or []]
            due, ms = board.soonest_due([c.get('milestone') or {}])
            out.append(dict(number=c['number'], repo=repo, title=c.get('title') or '', item=it['id'],
                            labels=names, ft=board.is_fast_track(names), due=due, milestone=ms))
        if not items['pageInfo']['hasNextPage']:
            break
        cursor = items['pageInfo']['endCursor']
    from . import slowtrack
    return slowtrack.order(out, lambda i: board.pick_key(i, None), slow)


def run(repo, n, head, trigger, **kw):
    """Verify, merge and clean up one Project 6 PR at head. Never raises."""
    try:
        return P6Merge(repo, n, head, trigger, **kw).run()
    except Exception as e:
        from . import eventdb
        eventdb.log_event('p6-merge', source='p6merge', action='error', pr=int(n), repo=repo,
                          error=f"{type(e).__name__}: {str(e)[:300]}", detail={'head': head, 'trigger': trigger})
        return {'merged': False, 'pr': int(n), 'repo': repo, 'head': head,
                'why': f"the merge run failed: {type(e).__name__}: {str(e)[:200]}"}
