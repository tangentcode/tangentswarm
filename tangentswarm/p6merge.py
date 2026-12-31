"""Project 6 worker done: verify, merge and clean up on the server, with no AI (tangentswarm #89).

Before, a Project 6 (tangentswarm, methodology) worker's done report POSTed to MethBot and an
LLM run did fixed steps. Now the swarm does them. Triggers:
  done          the worker MCP handoff in a Project 6 worktree (worker_mcp.p6_done)
  comment       a fallback: the worker's PR comment whose first line is `MERGE-READY <sha>`
                (swarm-webhook, action p6merge)
  merged        the PR's merge event (swarm-webhook do_merged): never a merge; the cleanup of a
                merge the run could not confirm (a merge queue) or one done by hand, or only
                the MethBot POSTs still pending

A done report whose every failing check is only a wait for review (waits(): a draft, no Codex
result on the head yet, required CI still running) is no exception (tangentswarm #270): hold()
makes the PR ready, asks Codex, moves the card to Auto Review and parks the worker.
tangentswarm #486: swarm-webhook runs the same steps when Codex is clean on the head of a draft
whose card is in In Progress or Auto Review (ready_draft, trigger codex-clean): a worker that
pushed, asked Codex itself and ended its turn makes no done report. That clean result is not
final (draftclean): the PR waits for a Codex review after it was marked ready.

A done report, a MERGE-READY comment or the draft-ready step (tangentswarm #492) first
resolves the Codex threads the worker addressed (tangentswarm #454, addressed_threads): Codex is clean on the head, and a worker reply in the
thread names a fix commit on the branch. Workers never resolve threads themselves (the Claude
Code auto-mode classifier denies resolveReviewThread). Then the checks are read again.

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
    state-matrix test, tests/test_*matrix*.py (statematrix.pr_problem, tangentswarm #243; the
    Ready merge path, readymerge, runs the same check)
  - the PR is not stacked on unmerged work: not many times more commits against main than its
    own (tangentswarm #164, stacked.problem)
The review threads are read in full: read() follows the earlier pages (all_threads,
tangentswarm #516), so a PR with more than 100 threads is checked as any other.
A read that may be cut off fails closed: a thread page that cannot be read or more than 100
CI checks is a reason (so are more than 100 changed files with no matrix test among them), and a Codex
summary or worker reply that is not in the read is not clean.
tangentswarm #977: a tangentswarm PR that passes all of them also needs the deploy's test suite to
pass on its head merged onto the main of now (mergesuite). When there is no result yet, the run
starts and the PR goes to Ready (to_ready): the Ready sweep merges it when the suite passes, or
sends it back to its worker with the log. A failed suite is a reason.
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
  - the Project 6 Backlog pull: about p6cap.LIVE_TARGET live workers (launches still queued count
    too); the next Backlog issues of every swarm-flow board in the cross-board order
    (board.cross_board_key, tangentswarm #355: the methodology board first, then fast-track
    issues of other boards, then regular ones; board.pick_key inside each) are each queued as
    one Project 6 launch (tslaunch, tangentswarm #98: branch, draft PR, cards, brief,
    worktree, window and Claude, with no AI). Triage is never read, so tickets made from
    proposals stay there. A launch that fails is one MethBot exception (tslaunch.execute).
    The same pull also runs after a park or worker exit and on swarm-promoted's tick
    (tangentswarm #282: backlog_pull, pull_all), one pull at a time under the pull lock.

Any check fails: no merge, and one exception POST to MethBot's alert URL with the reasons,
once per PR and head (alerts.tell_methbot 'exception'). The whole run holds the once-lock of
the PR and head, so the done report and the comment cannot both merge. A MethBot POST after
the merge (a cleanup exception) that fails stays in a pending file of the PR and
head; the next done report or MERGE-READY comment of that head sends it, with no new merge.
"""
import copy
import json
import os
import re
import time
from pathlib import Path

from . import alerts, board, localcfg, p6cap, readyreview, stacked, statematrix

# tangentswarm #220: the repos are those of every board that runs the swarm flow
# (board.flow_repos(), read at call time); a "manager" board's bot merges its own PRs.
# tangentswarm #285: the worker cap (LIVE_TARGET) is in p6cap.
MERGEABLE_TRIES = 3     # reads of an UNKNOWN mergeable before it fails
MERGEABLE_WAIT = 3.0    # s between those reads
WORKER_LOGIN = localcfg.HUMAN_LOGIN  # the workers' gh identity (webhook.MICHAL)
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
MERGE_READY_RE = re.compile(r'^\s*MERGE-READY\s+([0-9a-f]{40})\b')
CI_OK = ('SUCCESS', 'NEUTRAL', 'SKIPPED')
SHA_WORD_RE = re.compile(r'\b[0-9a-f]{7,40}\b')
CLEAN_TRIGGER = 'codex-clean'  # tangentswarm #486: Codex clean on a draft's head (ready_draft)
RESOLVE_TRIGGERS = ('done', 'comment')  # the worker's own done reports (tangentswarm #454)
RESOLVE_Q = 'mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}'

# tangentswarm #516: one review thread, as the first read and each older page read it
THREAD_NODES = 'nodes{id isResolved isOutdated comments(first:30){nodes{author{login} originalCommit{oid} body}}}'
THREAD_PAGE = 100       # threads in one page (GitHub's limit for one connection read)
THREAD_PAGES_MAX = 50   # older pages that one read follows; more is a reason (it fails closed)
THREADS_CUT = 'the review threads cannot all be read'

FIELDS = """number state isDraft baseRefName headRefOid headRefName headRepository{nameWithOwner} mergeable
 %s
 labels(first:50){nodes{name}}
 closingIssuesReferences(first:10){nodes{number state repository{nameWithOwner}}}
 comments(last:60){nodes{author{login} body createdAt}}
 reviews(last:30){nodes{author{login} submittedAt commit{oid} comments(first:20){totalCount nodes{body}}}}
 reviewThreads(last:100){pageInfo{hasPreviousPage startCursor}
  """ + THREAD_NODES + """}
 branchCommits: commits(last:100){nodes{commit{oid}}}
 commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:100){pageInfo{hasNextPage} nodes{__typename
  ...on CheckRun{name status conclusion isRequired(pullRequestNumber:%d)}
  ...on StatusContext{context state isRequired(pullRequestNumber:%d)}}}}}}}""" + ' ' + stacked.FIELDS + ' ' + readyreview.FIELDS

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
    q = f'query{{repository(owner:"{owner}",name:"{name}"){{p: pullRequest(number:{int(n)}){{{FIELDS % (statematrix.FILES_FIELD, int(n), int(n))}}}}}}}'
    d = gql(q)
    return all_threads(gql, repo, n, ((d or {}).get('repository') or {}).get('p') or {})


def threads_query(repo, n, before):
    """The read of one older page of PR n's review threads: the THREAD_PAGE threads before
    cursor before. The cursor is in the query text as a JSON string (a gh -F variable would
    change the type of a cursor that looks like a number). It reads the state and the head
    too, so a page of another head is never joined."""
    owner, name = repo.split('/')
    return (f'query{{repository(owner:"{owner}",name:"{name}"){{p: pullRequest(number:{int(n)}){{'
            f'state headRefOid reviewThreads(last:{THREAD_PAGE},before:{json.dumps(str(before))}){{'
            f'pageInfo{{hasPreviousPage startCursor}} {THREAD_NODES}}}}}}}}}')


def all_threads(gql, repo, n, pr):
    """tangentswarm #516 (platform #116: 105 threads held Ready for hours): PR read pr with
    every review thread. A read of the last THREAD_PAGE threads that says there is an earlier
    page (pageInfo.hasPreviousPage) is followed back, one page per read (threads_query), until
    GitHub says there is none. The result then has every thread, oldest first, and
    hasPreviousPage False.
    It fails closed: when a page read raises, has no pageInfo or no cursor, repeats a cursor,
    shows another head than the first read, or THREAD_PAGES_MAX pages are not enough, pr comes
    back as it was read (hasPreviousPage still set) with the reason in reviewThreads['cut'],
    and threads_problem names it. Never raises."""
    rt = pr.get('reviewThreads') if isinstance(pr, dict) else None
    info = (rt or {}).get('pageInfo') if isinstance(rt, dict) else None
    if not isinstance(info, dict) or not info.get('hasPreviousPage'):
        return pr
    head, nodes, cursor, seen, why = pr.get('headRefOid') or '', list(rt.get('nodes') or []), info.get('startCursor'), set(), ''
    try:
        for _ in range(THREAD_PAGES_MAX):
            if not cursor or cursor in seen:
                why = 'GitHub gave no new cursor for the older threads'
                break
            seen.add(cursor)
            p = ((gql(threads_query(repo, n, cursor)) or {}).get('repository') or {}).get('p') or {}
            page = p.get('reviewThreads')
            pinfo = page.get('pageInfo') if isinstance(page, dict) else None
            if (p.get('headRefOid') or '') != head:
                why = f"the head moved during the read ({head[:8] or '?'} -> {(p.get('headRefOid') or '?')[:8]})"
                break
            if not isinstance(pinfo, dict) or not isinstance(pinfo.get('hasPreviousPage'), bool):
                why = 'a page of older threads came with no page info'
                break
            nodes = list(page.get('nodes') or []) + nodes
            if not pinfo['hasPreviousPage']:
                return dict(pr, reviewThreads=dict(rt, nodes=[t for t in nodes if t], pageInfo={
                    'hasPreviousPage': False, 'startCursor': pinfo.get('startCursor')}))
            cursor = pinfo.get('startCursor')
        else:
            why = f"more than {(THREAD_PAGES_MAX + 1) * THREAD_PAGE} review threads"
    except Exception as e:
        why = f"a page read failed: {type(e).__name__}: {str(e)[:120]}"
    return dict(pr, reviewThreads=dict(rt, cut=why))


def threads_problem(pr):
    """Why the review threads of PR read pr are not all read, or None (tangentswarm #516). A
    read that all_threads completed has no earlier page. One that it could not complete names
    why; one that nothing followed (a reader without all_threads) says so."""
    rt = pr.get('reviewThreads') or {}
    if not (rt.get('pageInfo') or {}).get('hasPreviousPage'):
        return None
    return f"{THREADS_CUT}: {rt.get('cut') or 'the read has an earlier page that was not read'}"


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
        replied = any(_login(c).lower() == WORKER_LOGIN for c in cs[1:])
        if t.get('isOutdated') and replied:
            continue
        out.append(t.get('id') or '?')
    return out


def _branch_oids(pr):
    """The PR's commit oids, oldest first (the last 100: an older commit is not found, so its
    thread stays open)."""
    return [((x or {}).get('commit') or {}).get('oid') or ''
            for x in ((pr.get('branchCommits') or {}).get('nodes') or [])]


def named_fix(replies, oids, orig):
    """The full oid of the fix commit that a worker reply names, or None. The reply must be by
    WORKER_LOGIN; the named sha (7 to 40 hex digits) must be one commit of the branch (a
    prefix of exactly one oid in oids), not the commit Codex reviewed (orig), and after orig
    when orig is still on the branch."""
    at = oids.index(orig) if orig in oids else -1
    for c in replies:
        if _login(c).lower() != WORKER_LOGIN:
            continue
        for word in SHA_WORD_RE.findall(c.get('body') or ''):
            hits = [i for i, o in enumerate(oids) if o and o.startswith(word)]
            if len(hits) == 1 and hits[0] > at and oids[hits[0]] != orig:
                return oids[hits[0]]
    return None


def addressed_threads(pr, head):
    """[(thread id, fix oid)] of the open Codex threads that the worker addressed (tangentswarm
    #454): the PR is open at head, Codex is clean on head (codex_problem), the thread was
    opened by Codex on an older commit, and a worker reply in it names a fix commit that is on
    the branch (named_fix). Anything else stays open."""
    from . import advance
    if not pr or pr.get('state') != 'OPEN' or (pr.get('headRefOid') or '') != head:
        return []
    if codex_problem(pr, head):
        return []
    oids = _branch_oids(pr)
    if head not in oids:
        return []  # the commit read is not of this head
    out = []
    for t in (pr.get('reviewThreads') or {}).get('nodes') or []:
        cs = (t.get('comments') or {}).get('nodes') or []
        if t.get('isResolved') or not t.get('id') or not cs or not advance._codex(cs[0]):
            continue
        orig = (cs[0].get('originalCommit') or {}).get('oid')
        if not orig or orig == head:
            continue
        fix = named_fix(cs[1:], oids, orig)
        if fix:
            out.append((t['id'], fix))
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


CI_RED = ('FAILURE', 'TIMED_OUT', 'ERROR')  # a required check that ran and failed (tangentswarm #531)
RUN_URL = re.compile(r'/actions/runs/(\d+)')


def failed_checks(pr, head):
    """tangentswarm #531: the required checks on head that ran and failed (CI_RED; a cancelled
    or skipped one is not a test failure): [{name, conclusion, html_url, id}]. html_url is the
    check's page (detailsUrl or targetUrl, when the read has it) and id the workflow run in
    it, so the failing log can be read. [] when the CI read is not for head."""
    commit = (((pr.get('commits') or {}).get('nodes') or [{}])[-1].get('commit') or {})
    if commit.get('oid') and commit['oid'] != head:
        return []
    out = []
    for c in ((commit.get('statusCheckRollup') or {}).get('contexts') or {}).get('nodes') or []:
        if not c.get('isRequired'):
            continue
        status = c.get('__typename') == 'StatusContext'
        state = (c.get('state') if status else c.get('conclusion')) or ''
        if state.upper() not in CI_RED or (not status and (c.get('status') or '').upper() != 'COMPLETED'):
            continue
        url = (c.get('targetUrl') if status else c.get('detailsUrl')) or ''
        m = RUN_URL.search(url)
        out.append({'name': c.get('context') if status else c.get('name'), 'conclusion': state.lower(),
                    'html_url': url, 'id': int(m.group(1)) if m else None})
    return out


def waits(pr, head, repo=None):
    """The reasons of problems(pr, head, repo=repo) that are only a wait for review (tangentswarm
    #270): the PR is a draft, Codex has no result on the head yet (no review, or a running or
    missing summary), Codex has not reviewed the head since the swarm marked the draft ready
    (draftclean, tangentswarm #486) or its own review of the ready PR can still come
    (readyreview, tangentswarm #889), required CI still runs. A failed check, Codex findings or
    anything else is not a wait."""
    if not pr or pr.get('state') != 'OPEN' or (pr.get('headRefOid') or '') != head:
        return []
    from . import advance
    out = ['the PR is a draft'] if pr.get('isDraft') else []
    why = codex_problem(pr, head)
    if why and advance.codex_decision(pr)[0] in ('pending', 'clean'):  # clean with no completed summary: running
        out.append(why)
    why = ci_problem(pr, head)
    if why and why.startswith('required CI is still running'):
        out.append(why)
    why = fresh_problem(pr, head, repo)
    if why:
        out.append(why)
    return out


def fresh_problem(pr, head, repo):
    """Why the Codex result on head is not final yet, or None: the swarm readied it on a
    draft-time result (draftclean, tangentswarm #486; needs repo), or it waits for the review
    that Codex starts when a draft is marked ready (readyreview, tangentswarm #889)."""
    if (pr.get('headRefOid') or '') != head:
        return None
    from . import draftclean
    return (draftclean.problem(pr, repo) if repo else None) or readyreview.problem(pr)


def only_waits(pr, head, why, repo=None):
    """True when there are reasons and each one is a wait (waits())."""
    w = set(waits(pr, head, repo))
    return bool(why) and all(x in w for x in why)


def problems(pr, head, base='main', repo=None):
    """Every reason PR pr of repo may not merge at head; [] when it may. base: the board's base branch."""
    if not pr:
        return ['the PR could not be read']
    out = []
    if pr.get('state') != 'OPEN':
        out.append(f"the PR is {(pr.get('state') or 'not open').lower()}")
    if pr.get('isDraft'):
        out.append('the PR is a draft')
    from . import blocked
    if blocked.is_blocked(x.get('name') for x in (pr.get('labels') or {}).get('nodes') or []):
        out.append(f"the PR has the {blocked.LABEL} label (a bot holds the merge; see its \"Blocked by:\" comment)")
    if pr.get('baseRefName') and pr.get('baseRefName') != base:
        out.append(f"the PR targets {pr.get('baseRefName')}, not {base}")
    now = pr.get('headRefOid') or ''
    if now != head:
        out.append(f"the PR head is {now[:8] or 'unknown'}, not the reported {head[:8]}")
        return out  # the other checks would read another head
    why = codex_problem(pr, head) or fresh_problem(pr, head, repo)
    if why:
        out.append(why)
    why = stacked.problem(pr, base=base)  # tangentswarm #164
    if why:
        out.append(f"the PR is {why}")
    why = threads_problem(pr)  # Codex on PR #90: no part read; tangentswarm #516: read() follows the pages
    if why:
        out.append(why)
    threads = unresolved_threads(pr)
    if threads:
        out.append(f"{len(threads)} unresolved review thread(s)")
    why = ci_problem(pr, head)
    if why:
        out.append(why)
    why = statematrix.pr_problem(pr, repo)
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
                 inflight=None, retry=None, ask=None, park=None):
        self.repo, self.n, self.head, self.trigger = repo, int(n), head, trigger
        self._gql, self._sh, self.tell = gql, sh, tell or alerts.tell_owner_bot
        self.wake = wake or (lambda why, key, pr: alerts.wake_swarmbot(why, key, pr=pr))
        self._cleanup, self._retry = cleanup, retry  # mergecleanup.after_merge and .retry (tangentswarm #118)
        self._live, self._backlog = live, backlog
        self._launch, self._inflight = launch, inflight
        self._ask, self._park = ask, park  # codexrounds.ask and the park request (hold, tangentswarm #270)
        self._card_now = None
        self.sleep, self.wt, self.st, self.now = sleep, wt, st, now
        self.notes = []

    # -- tools ------------------------------------------------------------------------------
    def gql(self, q, /, **v):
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

    def held(self):
        """True when this repo's board holds its PRs from the automatic merge (tangentswarm #356)."""
        b = board.for_repo(self.repo)
        return bool(b and b.holds_merge(self.repo))

    def alone(self):
        """Why the swarm leaves this PR alone (a tracking-only board, tangentswarm #1017), or ''.
        Its labels are read now."""
        from . import tracking
        b = board.for_repo(self.repo)
        return tracking.why(b, self.repo, self.n) if tracking.read_alone(self.gql, b, self.repo, self.n) else ''

    # -- the run ----------------------------------------------------------------------------
    def run(self):
        if not board.is_flow_repo(self.repo):
            return {'merged': False, 'why': f"{self.repo} is not on a board that runs the swarm flow (no automatic merge)"}
        if not SHA_RE.match(self.head or ''):
            return {'merged': False, 'why': f"the full head sha is needed (got {self.head!r})"}
        alone = self.trigger != 'merged' and self.alone()
        if alone:
            return {'merged': False, 'why': alone}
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
            # Codex on PR #459: also when every check passes (an outdated thread the worker
            # replied in does not block the merge, but it must not stay open)
            if self.trigger in RESOLVE_TRIGGERS and self.resolve_addressed(pr):
                pr, why = self.verify()  # the resolves changed the threads: read it all again
            # merged at this head into main (Codex on PR #90: a merge into another base is not done)
            elsewhere = self.merged_here(pr)
            if not elsewhere and self.held():
                # tangentswarm #356: Michal merges this repo's PRs by hand; his merge event
                # comes back here as 'merged' (elsewhere) and runs the cleanup
                why = [f"{self.repo} has hold_merge: the swarm never merges its PRs; {localcfg.HUMAN} merges by hand"] + why
            if why and not elsewhere:
                return self.stopped(pr, why)
            if elsewhere:
                self.note(f"{self.repo}#{self.n} was already merged at {self.head[:8]}: cleanup only")
            else:
                from . import mergesuite
                kind, why, _ = mergesuite.problem(self.repo, self.n, self.head)  # tangentswarm #977
                if kind:
                    return self.to_ready(why) if kind == 'wait' else self.refuse([why])
                late, why = [], None
                with mergesuite.merging(self.repo, self.n, self.head) as moved:  # until main has the merge
                    if mergesuite.applies(self.repo):
                        # Codex on PR #980: the lock and the read of main took time, so every
                        # blocker is read again: a new `blocked` label or thread moves no sha
                        pr, late = self.verify()
                        if self.merged_here(pr):  # the Ready sweep merged it while this run waited
                            moved, late = None, []
                    if not moved and not late and not self.merged_here(pr):
                        late = [x for x in [self.alone()] if x]  # Codex on PR #1034: on every repo
                    if not moved and not late and not self.merged_here(pr):
                        try:
                            self.sh(['gh', 'pr', 'merge', str(self.n), '-R', self.repo, '--merge',
                                     '--match-head-commit', self.head])
                        except Exception as e:
                            return self.refuse([f"gh pr merge failed: {type(e).__name__}: {str(e)[:200]}"])
                        why = self.confirm_merged()
                if late:
                    return self.stopped(pr, late)
                if moved:
                    return self.to_ready(moved)
                if why:  # Codex on PR #90: a merge queue only queues it; no cleanup until GitHub merged it
                    return self.refuse([why])
                self.note(f"merged {self.repo}#{self.n} at {self.head[:8]}")
            st.mark(once)
        self.after_merge(pr)
        return {'merged': True, 'pr': self.n, 'repo': self.repo, 'head': self.head, 'notes': self.notes}

    def merged_here(self, pr):
        """True when PR read pr is merged at this run's head into the board's base."""
        return (pr.get('state') == 'MERGED' and pr.get('headRefOid') == self.head
                and pr.get('baseRefName') == self.base())

    def stopped(self, pr, why):
        """The result of a run with the reasons why: a done report that only waits for review is
        held (tangentswarm #270), anything else is refused."""
        if self.trigger == 'done' and only_waits(pr, self.head, why, self.repo):
            return self.hold(pr, why)
        return self.refuse(why)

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

    def resolve_addressed(self, pr):
        """tangentswarm #454: resolve the Codex threads the worker addressed (addressed_threads
        of pr, a fresh verify read), so workers never call resolveReviewThread (the auto-mode
        classifier denies it). Only a thread GitHub then shows resolved counts. Returns how many
        were resolved; a failure is a note, never fatal."""
        done = 0
        threads = addressed_threads(pr, self.head)
        if threads and self.alone():  # tangentswarm #1017: opted out while the PR was read
            return 0
        for tid, fix in threads:
            try:
                r = self.gql(RESOLVE_Q, id=tid)
            except Exception as e:
                self.note(f"Codex thread {tid} not resolved: {type(e).__name__}: {str(e)[:120]}")
                continue
            if (((r or {}).get('resolveReviewThread') or {}).get('thread') or {}).get('isResolved'):
                done += 1
                self.note(f"resolved Codex thread {tid} (fixed in {fix[:8]}; Codex clean on {self.head[:8]})")
            else:
                self.note(f"Codex thread {tid} not resolved: GitHub did not confirm it")
        return done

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

    HOLD_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW)  # the columns a done report holds from

    def hold(self, pr, why):
        """tangentswarm #270: a done report whose every reason is a wait (waits(): a draft, no
        Codex result on the head yet, required CI still running) is no exception. Before, every
        check failed, MethBot got one exception, and the PR stayed a draft in In Progress with
        no Codex ask and an idle worker (2026-12-07: #171, #173, #175, #192, #193). Now: the PR
        is made ready, "@codex review" is asked once for the head, the card goes to Auto Review,
        and the worker is parked (parking, tangentswarm #219: the session is recorded, /exit,
        the worktree stays). From there the normal flow runs: Codex clean -> the MinBot check ->
        Ready -> MethBot's merge; Codex findings -> back to In Progress, which wakes the parked
        worker with them.

        The park comes last, and only when every step before it worked (Codex on PR #272): a
        card that a person moved out of In Progress or Auto Review (Needs Input, Blocked,
        Canceled, ...), a new head, a failed `gh pr ready` or a failed card move stops the hold
        with no park and no exception (not_held), so the live worker can call handoff again.
        The card is read fresh before the first step and again right before the move; the merge
        blockers are read again right before the move and right before the park request, and
        Codex findings or red CI that came meanwhile stop it too. Only the
        Codex ask may fail and the hold go on: the ready_for_review event asks too, and
        codexrounds retries an ask with no answer."""
        from . import eventdb
        b = board.for_repo(self.repo)
        why_not = self.hold_blocker(b)
        if why_not:
            return self.not_held(why, why_not)
        card = self._card_now
        if self.trigger == CLEAN_TRIGGER and not card['draft']:  # a duplicate run, or a person, readied it
            return self.not_held(why, 'the PR is not a draft any more: left as it is')
        if card['draft']:
            from . import draftclean
            # tangentswarm #486: marked first, so no MinBot check counts the draft's result as final
            tok = draftclean.mark(self.repo, self.n, self.head) if self.trigger == CLEAN_TRIGGER else None
            try:
                self.sh(['gh', 'pr', 'ready', str(self.n), '-R', self.repo])
                self.note(f"{self.repo}#{self.n} marked ready")
            except Exception as e:
                if tok is not None:
                    draftclean.unmark(self.repo, self.n, tok)
                return self.not_held(why, f"gh pr ready failed: {type(e).__name__}: {str(e)[:160]}")
        try:
            from . import advance, codexrounds
            full = advance.codex_details(self.gql, self.n, self.repo)  # a fresh read for the ask
            # tangentswarm #486: the draft's clean result is not final: ask once more
            again = {'again': True} if self.trigger == CLEAN_TRIGGER else {}
            res = (self._ask or codexrounds.ask)(self.n, self.head, 'p6merge', full, repo=self.repo, sh=self.sh,
                                                 **again)
            self.note(f'posted "@codex review" for {self.head[:8]}' if res.get('posted')
                      else f"no Codex ask for {self.head[:8]}: {res.get('why')}")
        except Exception as e:
            self.note(f"Codex ask failed: {type(e).__name__}: {str(e)[:160]}")
        why_not = self.hold_blocker(b, review=True)  # read again right before the move
        if why_not:
            return self.not_held(why, why_not)
        card = self._card_now
        if card['col'] == board.IN_PROGRESS:
            try:
                board.move_card({'gql': self.gql}, card['item'], board.AUTO_REVIEW, self.sh, n=self.n, b=b, repo=self.repo,
                                frm=board.IN_PROGRESS)
                self.note(f"PR #{self.n} card {board.IN_PROGRESS} -> {board.AUTO_REVIEW}")
            except Exception as e:
                return self.not_held(why, f"card move failed: {type(e).__name__}: {str(e)[:160]}")
        else:
            self.note(f"PR #{self.n} card is already in {board.AUTO_REVIEW}")
        why_not = self.review_blocker()  # and right before the park request
        if why_not:
            return self.not_held(why, why_not + ' (the card was moved; a move back to In Progress wakes you)')
        try:  # the card move parks it too (swarm-webhook 'park'); a second request finds it parked
            self.note((self._park or self.request_park)(pr))
        except Exception as e:
            self.note(f"park request failed: {type(e).__name__}: {str(e)[:160]}; the card move parks it")
        text = '; '.join(why)
        eventdb.log_event('p6-merge', source='p6merge', action='ready', pr=self.n, repo=self.repo,
                          notes=[text] + self.notes, detail={'head': self.head, 'trigger': self.trigger})
        return {'merged': False, 'ready': True, 'pr': self.n, 'repo': self.repo, 'head': self.head,
                'notes': self.notes, 'why': f"it waits for review ({text}): " + '; '.join(self.notes)}

    def only_waits(self, pr, why):
        return only_waits(pr, self.head, why, self.repo)

    def ready_draft(self):
        """tangentswarm #486: Codex is clean on the head of this draft PR. A worker that pushed,
        asked Codex itself and ended its turn made no done report, so nothing marked the PR ready
        (#480, #482, #484, #485). When the PR is an open draft at the head, Codex is clean on it
        and every other reason is a wait, run the hold() steps: mark it ready, ask Codex once
        more (the draft's result is not final: draftclean), move the card from In Progress to
        Auto Review (or leave it there) and park the worker. Never a merge and never an
        exception to MethBot: anything else is a note, and the worker's own flow goes on. Runs
        under a lock of the PR and head, so a duplicate Codex event waits and then finds the PR
        ready (hold() stops it)."""
        if not board.is_flow_repo(self.repo):
            return {'ready': False, 'why': f"{self.repo} is not on a board that runs the swarm flow"}
        if not SHA_RE.match(self.head or ''):
            return {'ready': False, 'why': f"the full head sha is needed (got {self.head!r})"}
        alone = self.alone()
        if alone:
            return {'ready': False, 'why': alone}
        from . import advance
        with alerts.once_lock(f"p6ready:{self.repo}#{self.n}@{self.head}"):
            pr, why = self.verify()
            stop = self.draft_stop(pr, advance)
            if stop:
                return stop
            # tangentswarm #492: resolve the Codex threads the worker addressed, as a done report
            # does (resolve_addressed); a thread the worker did not address still blocks
            if self.resolve_addressed(pr):
                pr, why = self.verify()  # the resolves changed the threads: read it all again
                stop = self.draft_stop(pr, advance)
                if stop:
                    return stop
            if not self.only_waits(pr, why):
                return {'ready': False, 'why': 'it does not only wait for review: ' + '; '.join(why)}
            return self.hold(pr, why)

    def draft_stop(self, pr, advance):
        """The ready_draft result when pr (a fresh read) must be left as it is, else None."""
        if not pr.get('isDraft') or (pr.get('headRefOid') or '') != self.head:
            return {'ready': False, 'why': f"{self.repo}#{self.n} is not a draft at {self.head[:8]}: nothing to do"}
        if advance.codex_decision(pr)[0] != 'clean':
            return {'ready': False, 'why': f"Codex is not clean on {self.head[:8]}: nothing to do"}
        if self.held():
            return {'ready': False, 'why': f"{self.repo} has hold_merge: left as it is"}
        return None

    def review_blocker(self):
        """Why the hold must stop now, from a fresh read of the merge blockers (verify(): the
        same read and UNKNOWN retries as the run), or None. Codex on PR #272: Codex findings or
        red CI that came while the hold ran are not a wait, so the worker must not be parked."""
        pr, why = self.verify()
        if why and not self.only_waits(pr, why):
            return 'it no longer only waits for review: ' + '; '.join(why)
        return None

    def hold_blocker(self, b, review=False):
        """Why the hold must stop now, from a fresh read of the PR and its card (board.pr_card),
        and with review also of its merge blockers (review_blocker), or None. Sets
        self._card_now."""
        try:
            card = board.pr_card(self.gql, self.repo, self.n, b)
        except Exception as e:
            return f"the PR and its card could not be read: {type(e).__name__}: {str(e)[:160]}"
        self._card_now = card
        if not card:
            return 'the PR could not be read'
        if card['state'] != 'OPEN':
            return f"the PR is {(card['state'] or 'not open').lower()}"
        if card['head'] != self.head:
            return f"the PR head is {card['head'][:8] or 'unknown'} now, not {self.head[:8]}"
        if not card['item']:
            return 'the PR has no card on its board'
        if card['col'] not in self.HOLD_COLS:
            return f"its card is in {card['col']}, not {' or '.join(self.HOLD_COLS)}: left as it is"
        return self.review_blocker() if review else None

    def not_held(self, why, stop):
        """The hold stopped before the park: no exception, no park; the worker is told why and
        may call handoff again."""
        from . import eventdb
        text = '; '.join(why)
        eventdb.log_event('p6-merge', source='p6merge', action='not-held', pr=self.n, repo=self.repo,
                          notes=[stop, text] + self.notes, detail={'head': self.head, 'trigger': self.trigger})
        return {'merged': False, 'ready': False, 'pr': self.n, 'repo': self.repo, 'head': self.head,
                'notes': self.notes, 'why': f"it waits for review ({text}), but the hold stopped: {stop}"
                + ''.join(f"; {x}" for x in self.notes) + '; you are not parked: call handoff again when it is fixed'}

    def to_ready(self, why):
        """tangentswarm #977: every check passes, and only the deploy's test suite has no result
        yet. The PR goes to Ready with its staged record, as the MinBot pass does it; from there
        the Ready sweep reads the result, and merges the PR or sends it back. The blockers and
        then the card are read fresh right before the move (the suite check took time). A card in another column (Human Review, Needs Input, ...) is
        there on purpose: it is not moved, and the reason goes out as an exception."""
        from . import eventdb, readymerge, readywake
        b = board.for_repo(self.repo)
        pr, late = self.verify()
        if self.merged_here(pr):  # the Ready sweep merged it meanwhile: its merge event cleans up
            return {'merged': False, 'waiting': True, 'pr': self.n, 'repo': self.repo, 'head': self.head,
                    'notes': self.notes, 'why': 'it was merged meanwhile; the merge event does the cleanup'}
        if late:
            return self.stopped(pr, late)
        try:
            card = board.pr_card(self.gql, self.repo, self.n, b)
            if not card or not card['item'] or card['state'] != 'OPEN' or card['head'] != self.head:
                return self.refuse([why, 'its card, or the PR at this head, was not found: not moved to Ready'])
            if card['col'] in self.HOLD_COLS:
                # the record first: the move wakes the sweep, and a Ready PR with no record is a question
                readymerge.note_staged(self.repo, self.n, self.head, board.READY)
                board.move_card({'gql': self.gql}, card['item'], board.READY, self.sh, n=self.n, b=b, repo=self.repo, frm=card['col'])
                self.note(f"PR #{self.n} card {card['col']} -> {board.READY}")
                self.note(readywake.wake(b.number, self.repo, self.n, self.head))
            elif card['col'] != board.READY:
                return self.refuse([why, f"its card is in {card['col']}: not moved to Ready"])
        except Exception as e:
            return self.refuse([why, f"not moved to Ready: {type(e).__name__}: {str(e)[:160]}"])
        eventdb.log_event('p6-merge', source='p6merge', action='waiting', pr=self.n, repo=self.repo,
                          notes=[why] + self.notes, detail={'head': self.head, 'trigger': self.trigger})
        return {'merged': False, 'waiting': True, 'pr': self.n, 'repo': self.repo, 'head': self.head,
                'notes': self.notes, 'why': why}

    def request_park(self, pr):
        """Queue the park of this PR's worker (the spool op 'park', as swarm-webhook does when a
        card leaves In Progress). The park waits until the worker is idle: it is in its own
        handoff call now."""
        from . import parking, spool
        parking.intend(self.repo, self.n, 'park')
        spool.submit('park', str(Path.home()), mode='park', repo=self.repo, pr=self.n,
                     branch=pr.get('headRefName') or '',
                     why=('Codex was clean on its draft: made ready, it waits for review (tangentswarm #486)'
                          if self.trigger == CLEAN_TRIGGER else 'its done report waits for review (tangentswarm #270)'))
        return f"queued the park of the worker of {self.repo}#{self.n}"

    def refuse(self, why):
        """No merge: one exception to MethBot (once per PR and head) and an events row."""
        from . import eventdb
        text = '; '.join(why)
        try:
            alone = self.trigger != 'merged' and self.alone()
        except Exception:
            alone = ''  # not known: the exception goes out, as on any board
        if alone:  # tangentswarm #1017: opted out meanwhile: a card that nobody asked about wakes nobody
            return {'merged': False, 'pr': self.n, 'repo': self.repo, 'head': self.head, 'why': alone}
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
                    self.note(f"owner bot {x['kind']} sent")
                else:
                    left.append(x)
                    self.note(f"owner bot {x['kind']} not sent: {sent}; it is sent again on the next report")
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
        """The item id of PR or issue n of repo (default: this PR's repo) on its board, or None.
        tangentswarm #851: a repo of another owner than the board's is also looked up in the
        project's own items (boards.content_item), as board.pr_card does."""
        repo = repo or self.repo
        b = board.for_repo(repo)
        owner, name = repo.split('/')
        d = self.gql(CARD_Q, owner=owner, name=name, n=int(n))
        node = (((d or {}).get('repository') or {}).get('issueOrPullRequest') or {})
        for it in (node.get('projectItems') or {}).get('nodes') or []:
            if b is not None and ((it.get('project') or {}).get('id')) == b.id:
                return it['id']
        from . import boards
        return boards.content_item(self.gql, b, repo, n)[0] if boards.cross_owner(b, repo) else None

    def to_done(self, n, what, repo=None):
        repo = repo or self.repo
        name = f"{what} #{n}" if repo == self.repo else f"{what} {repo}#{n}"
        item = self.card(n, repo)
        if not item:
            return self.note(f"{name} has no Project 6 card")
        board.move_card({'gql': self.gql}, item, board.DONE, self.sh, n=n, b=board.for_repo(repo), repo=repo)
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
                try:  # tangentswarm #259: REST state first, and a rate limit is retried
                    from . import ghretry
                    ghretry.close_issue(self.sh, repo, num, sleep=self.sleep)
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
        from . import worktrees
        out = finishing()
        if board.is_flow_repo(self.repo) and pr.get('headRefName'):
            try:
                out.add(f"{self.repo.split('/')[1]}.{worktrees.branch_slug(pr['headRefName'])}")
            except Exception:
                pass
        return out

    def pull(self, pr):
        """The Project 6 Backlog pull after a merge (backlog_pull). The merged PR's worker, and
        the workers of pending cleanups, hold no slot (finished). Returns no notices: a launch
        that fails tells MethBot itself; a pick that could not be queued raises, and
        after_merge reports it as a cleanup exception."""
        b = board.for_repo(self.repo)
        if b is None or not b.swarm_flow:  # tangentswarm #220: a manager board launches its own workers
            return self.note(f"Backlog pull: {self.repo} is not on a board that runs the swarm flow: none pulled")
        after = {'repo': self.repo, 'pr': self.n, 'head': self.head}
        launch = self._launch or (lambda i: tslaunch_queue(i, after))
        res = backlog_pull(b, self.gql, live=self._live or (lambda: live_workers(exclude=self.finished(pr))),
                           inflight=self._inflight, backlog=self._backlog, launch=launch)
        self.note(res['note'])
        if res['failed']:
            raise RuntimeError('Backlog pull: not queued: ' + ', '.join(res['failed']))
        return []


def tslaunch_queue(i, after=None):
    from . import tslaunch
    # tangentswarm #420: by 'pull', so a failed launch with no merge still tells MethBot
    return tslaunch.queue(i['repo'], i['number'], i.get('title') or '', after=after or {}, by='pull')


# -- the Backlog pull: after a merge, after a park or worker exit, and on the daemon tick
# (tangentswarm #282). Before, only after_merge ran it, so a slot that a park, a Needs Input
# exit or a Claude ending freed stayed empty until the next Project 6 merge.

PULL_EVERY = int(os.environ.get('SWARM_P6_PULL_EVERY', '300'))  # s between two timed pulls (swarm-promoted)
PULL_LOCK_WAIT = 120  # s a pull after a merge waits for another pull to end


def pull_lock_path():
    return Path(alerts.STATE).parent / 'p6-pull.lock'  # read at call time: tests move STATE


def pull_due_path():
    return Path(alerts.STATE).parent / 'p6-pull-due'


def request_pull(why, path=None):
    """Ask swarm-promoted for a Backlog pull soon (a Project 6 worker parked or ended). The
    request is a file; a new request replaces an older one. Never raises: the timed pull is
    the backup. Returns True when the request is written."""
    import uuid
    path = Path(path or pull_due_path())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
        tmp.write_text(f"{time.time():.0f} {uuid.uuid4().hex} {str(why)[:200]}")
        tmp.replace(path)
        return True
    except OSError:
        return False


def claim_pull(path=None):
    """Take the pull request (rename it, so a request made while the pull runs is a new file
    and is not lost). Returns the claimed path, or None when no pull was requested."""
    path = Path(path or pull_due_path())
    claimed = path.with_name(path.name + '.claimed')
    try:
        os.replace(path, claimed)
    except FileNotFoundError:
        return None
    return claimed


def unclaim_pull(claimed, done, path=None):
    """After the pull: drop the claimed request when the pull ran (done), else put it back so
    the next pass tries again (unless a newer request is there already)."""
    if claimed is None:
        return
    path = Path(path or pull_due_path())
    try:
        if not done and not path.exists():
            os.replace(claimed, path)
        else:
            claimed.unlink(missing_ok=True)
    except OSError:
        pass


def finishing():
    """The worktree names (<repo>.<slug>) of the pending merge cleanups: their workers are
    ending and hold no Backlog slot (tangentswarm #118)."""
    from . import mergecleanup, worktrees
    out = set()
    for rec in mergecleanup.load().values():
        if board.is_flow_repo(rec.get('repo')) and rec.get('branch'):
            try:
                out.add(f"{rec['repo'].split('/')[1]}.{worktrees.branch_slug(rec['branch'])}")
            except Exception:
                pass
    return out


def backlog_pull(b, gql, live=None, inflight=None, backlog=None, launch=None, lock_wait=PULL_LOCK_WAIT,
                 lock_path=None, host=None, backoff=None, failed=None, fresh=None):
    """The Project 6 Backlog pull of board b: free = p6cap.headroom (tangentswarm #317): LIVE_TARGET
    - live workers - launches still queued or held (tslaunch.in_flight), and no more than the
    memory and the load of the host admit (host: the host state function, tests); the next free Backlog issues in pick order (not
    one already queued) are each queued as one Project 6 launch (tangentswarm #98). The daemon
    runs each launch in its own process, so this does not wait for a Claude to start.

    One pull at a time (the pull lock, tangentswarm #282): a merge, a park and the timed pass
    can run it together, and two pulls must not both queue the same free slot. The live count
    and the queued launches are read again after the Backlog read, right before the picks.
    The launch itself checks the cap again (p6cap), so a slot taken meanwhile holds it.

    tangentswarm #420: an issue whose launch failed is not picked until its backoff passes
    (backoff: {(repo, n)}, default tslaunch.backing_off, read right before the picks), and
    the note says how many launches failed in the last tslaunch.FAIL_WINDOW s (failed: the
    count function, default tslaunch.failed_since). Before, a launch that failed each time
    was queued again every pull, and the note said only "queued launches".

    tangentswarm #958: the held launches and the picks share the free starts in one pick order
    (behind_held), so a pull never takes the start that a held fast-track launch waits for.
    The labels and titles of the held launches are read again first (fresh, default
    tslaunch.read_pick with gql), as retry_held does; a failed read uses the kept ones.

    Returns {pulled: [repo#n], failed: [str], note: str, ran: bool}; ran is False when the
    lock was busy (another pull runs) or the live count could not be read."""
    from . import tslaunch, workeragent
    live = live or (lambda: live_workers(exclude=finishing()))
    inflight = inflight or tslaunch.in_flight
    launch = launch or tslaunch_queue
    backoff = backoff or tslaunch.backing_off
    failed = failed or tslaunch.failed_since

    def fails_note():
        try:
            k = int(failed())
        except Exception as e:  # the note only: the pull goes on
            return f" (failed launches not counted: {type(e).__name__})"
        return f" ({k} failed in the last {tslaunch.FAIL_WINDOW // 60} min)" if k else ''
    res = {'pulled': [], 'failed': [], 'note': '', 'ran': False}
    with p6cap.slot(timeout=lock_wait, path=lock_path or pull_lock_path()) as got:
        if not got:
            res['note'] = "Backlog pull: another pull is running: none pulled here"
            return res

        def free_now():
            n = live()
            q = inflight()
            here = q - tslaunch.cloud_flying()  # tangentswarm #1030: a cloud launch takes no slot
            free, why = p6cap.headroom(live=lambda: n, queued=len(here), host=host)
            return n, q, here, free, why
        try:
            n, queued, here, free, why = free_now()
        except Exception as e:  # fail closed: no count, no launch
            res['note'] = f"Backlog pull: cannot count the live workers ({type(e).__name__}: {str(e)[:120]}): none pulled"
            return res
        if free <= 0:
            res.update(ran=True, note=f"Backlog pull: {why}: none pulled")
            return res
        # tangentswarm #1030: a card for a cloud or another agent is never a pick for this host (cloud_pull)
        issues = [i for i in (backlog or (lambda: backlog_issues(gql, b)))()
                  if workeragent.is_local_default(i.get('labels'), i.get('agent'))]
        # before the counts, which are read right before the picks
        fields, unread = held_fields(fresh or (lambda recs: tslaunch.read_pick(recs, gql=gql) if gql else {})) \
            if issues else ({}, '')
        n, queued, here, free, why = free_now()  # again: the Backlog read can take seconds
        # tangentswarm #189: an issue with an open blocker is not picked (cached reads, and no
        # read past the last pick); the launch reads its blockers again before it makes anything
        from . import blockers, covered
        skipped, has_pr = [], []
        try:
            waiting = backoff()
        except Exception as e:  # fail closed: a backoff that cannot be read pulls nothing
            res['note'] = f"Backlog pull: cannot read the failed launches ({type(e).__name__}: {str(e)[:120]}): none pulled"
            return res
        backed = [i for i in issues if (i['repo'], int(i['number'])) in waiting
                  and (i['repo'], int(i['number'])) not in queued]
        # tangentswarm #517, #651: an issue that an open PR in another repo closes is not picked;
        # its card goes to Needs Input with a question for the board owner. One cached read per
        # repo, and only when a slot is free. The launch reads the open PRs again before it makes
        # anything.
        free_issues = [i for i in issues if (i['repo'], int(i['number'])) not in queued
                       and (i['repo'], int(i['number'])) not in waiting]
        if free > 0:
            free_issues = covered.uncovered(free_issues, lambda i: i['repo'], out=has_pr.append)
        picks = blockers.unblocked(free_issues, lambda i: i['repo'], limit=max(free, 0), out=skipped.append)
        try:
            picks, behind = behind_held(picks, n, here, host, fields)
        except Exception as e:  # fail closed, as for the counts above
            res['note'] = f"Backlog pull: cannot read the held launches ({type(e).__name__}: {str(e)[:120]}): none pulled"
            return res
        res['ran'] = True
        res['blocked'] = skipped
        res['covered'] = [x for x in has_pr if ' skipped: ' in x]  # #651: not the answered ones
        has_pr = res['covered']
        res['backoff'] = [f"{i['repo']}#{i['number']}" for i in backed]
        held_back = (f" ({len(backed)} in launch backoff: {', '.join(res['backoff'])[:200]})" if backed else '') + unread
        if free <= 0:
            res['note'] = f"Backlog pull: {why}: none pulled"
            return res
        if behind and not picks:
            res['note'] = f"Backlog pull: the free start goes to a held launch before {behind[0]}: none pulled{unread}"
            return res
        if not picks:
            res['note'] = f"Backlog pull: {n} live workers, no Project 6 Backlog issue to start" + (
                f" ({len(skipped)} blocked: {'; '.join(x.split(': ', 1)[-1] for x in skipped)[:300]})" if skipped else ''
            ) + (f" ({len(has_pr)} may have a PR: {'; '.join(x.split(': ', 1)[-1] for x in has_pr)[:300]})"
                 if has_pr else '') + held_back + fails_note()
            return res
        for i in picks:
            name = f"{i['repo']}#{i['number']}"
            try:
                launch(i)
                res['pulled'].append(name)
            except Exception as e:  # the next pick still goes
                res['failed'].append(f"{name} ({type(e).__name__}: {str(e)[:120]})")
        if res['pulled']:
            res['note'] = (f"Backlog pull: queued launches of {', '.join(res['pulled'])} "
                           f"({n} live workers, target {p6cap.LIVE_TARGET})" + held_back + fails_note())
        else:
            res['note'] = 'Backlog pull: none queued' + held_back + fails_note()
        return res


def cloud_pull(issues, launch=None, inflight=None, backoff=None, told=None, lock_wait=PULL_LOCK_WAIT,
               lock_path=None):
    """Queue the launch of each Backlog issue that asks for a cloud worker or another agent than the
    local Claude (tangentswarm #1030). These take no worker slot, so the worker cap, the memory and
    the load do not hold them. A card whose route is not set up is queued once: the launch reads the
    card again and puts the one comment on it (told: that comment is there). The blockers and the
    covered check hold them as they hold a local pick. issues: a function that reads the Backlog; it
    runs under the pull lock, so a card that another pull started is not seen here again. Returns the
    repo#n that were queued."""
    from . import blockers, cloudworkers, covered, tslaunch, workeragent
    with p6cap.slot(timeout=lock_wait, path=lock_path or pull_lock_path()) as got:  # one pull at a time
        if not got:
            raise RuntimeError('another pull is running')
        rows = [i for i in issues() if not workeragent.is_local_default(i.get('labels'), i.get('agent'))]
        if not rows:
            return []
        skip = set((inflight or tslaunch.in_flight)()) | set((backoff or tslaunch.backing_off)())
        want = []
        for i in rows:
            if (i['repo'], int(i['number'])) in skip:
                continue
            try:
                agent, cloud = workeragent.route(i.get('labels'), i.get('agent'))
            except workeragent.UnsupportedAgent:  # a bad name (#1029): its launch makes nothing and tells why
                want.append(i)
                continue
            if workeragent.not_set_up(agent, cloud, board.for_repo(i['repo']), i['repo']) \
                    and (told or cloudworkers.told_waiting)(i['repo'], i['number'], agent, cloud):
                continue
            want.append(i)
        want = covered.uncovered(want, lambda i: i['repo']) if want else []
        want = blockers.unblocked(want, lambda i: i['repo'], limit=len(want)) if want else []
        for i in want:
            (launch or (lambda i: tslaunch.queue(i['repo'], i['number'], i.get('title') or '', by='pull',
                                                 cloud=True)))(i)
        return [f"{i['repo']}#{i['number']}" for i in want]


def held_fields(fresh):
    """({key: pick fields}, note) of the waiting held launches, read now with fresh (Codex on PR
    #963: a label or a title changed after the hold). A failed read gives {} and a note: the
    fields kept at hold time then give the order, as in tslaunch.retry_held."""
    from . import tslaunch
    try:
        recs = [(tslaunch._held_key(r['repo'], r['issue']), r) for r in tslaunch.held_waiting()]
        return (fresh(recs) or {}) if recs else {}, ''
    except Exception as e:
        return {}, f" (held launches ordered by their kept labels: {type(e).__name__}: {str(e)[:120]})"


def behind_held(picks, n, queued, host=None, fields=None):
    """(picks, behind): the Backlog picks that may start now, and the repo#n of those that wait
    for a held launch (tangentswarm #958). The worker cap counts the held launches (queued), but
    the memory and the load do not: with room for one start, the pull took it before the held
    launch that was first in line. starts: what the cap, the memory and the load admit with
    the waiting held launches not counted; they and the picks share it in the pick order. A held
    launch that waits for its not_before takes no start. n: the live workers; queued: the
    {(repo, n)} in flight, read just before. fields: held_fields; a launch not in it uses its
    kept fields."""
    from . import slowtrack, tslaunch
    if not picks:
        return picks, []
    held = [r for r in tslaunch.held_waiting() if (r['repo'], int(r['issue'])) in queued and not r.get('cloud')]
    if not held:
        return picks, []
    keys = []
    for r in held:
        f = (fields or {}).get(tslaunch._held_key(r['repo'], r['issue']))
        keys.append((slowtrack.is_slow_track((f or r).get('labels')), tslaunch.held_pick_key(r, f)))
    starts, _ = p6cap.headroom(live=lambda: n, queued=len(queued) - len(held), host=host)
    ok = []
    for k, i in enumerate(picks):
        mine = (slowtrack.is_slow_track(i.get('labels')), board.cross_board_key(i, None))
        if len(ok) + sum(h <= mine for h in keys) >= starts:
            return ok, [f"{x['repo']}#{x['number']}" for x in picks[k:]]
        ok.append(i)
    return ok, []


def cross_board_backlog(gql, boards, out=print, read=None, slow=None):
    """The Backlog issues of every board in boards, in ONE cross-board order (tangentswarm #355,
    board.cross_board_key): the methodology board's issues first, then fast-track issues of
    the other boards, then their regular issues; slow-track issues last (slowtrack, #218).
    read(gql, b): one board's issues (default backlog_issues). A failed read of the
    methodology board raises: its issues come first, so nothing may be pulled ahead of them.
    A failed read of another board skips that board with one line; the rest still fill."""
    from . import slowtrack
    read = read or (lambda g, b: cached_backlog(g, b, slow=slow))
    issues = []
    for b in boards:
        try:
            issues += read(gql, b)
        except Exception as e:
            if board.is_methodology(b):
                raise
            out(f"Backlog pull: board {b.number} not read ({type(e).__name__}: {str(e)[:160]}); "
                "its issues wait for the next pull")
    return slowtrack.order(issues, lambda i: board.cross_board_key(i, None), on=True)


def pull_all(gql, why='', out=print, boards=None, read=None, **kw):
    """The Backlog pull of the boards that run the swarm flow (swarm-promoted's tick, a park,
    a worker exit). They share one worker cap (p6cap), so ONE pull fills the free slots from
    every board in the cross-board order (cross_board_backlog, tangentswarm #355): the
    methodology board first, then fast-track issues of other boards, then regular ones.
    Before, each board pulled in turn, so the board listed first took every free slot.
    backlog: the merged issue list (tests). Never raises. Returns True when the pull ran
    with no failure."""
    flow = [b for b in (board.BOARDS if boards is None else boards) if b.swarm_flow]
    if not flow:
        return True
    names = ', '.join(str(b.number) for b in flow)
    cloud_ok = True
    if 'backlog' not in kw:
        rows = []  # the read of cloud_pull, for the local pull right after it: one read a pull

        def read_all():
            rows[:] = [cross_board_backlog(gql, flow, out=out, read=read)]
            return rows[0]
        kw['backlog'] = lambda: rows.pop() if rows else read_all()
        try:  # tangentswarm #1030: first, and also with no free slot (the Backlog is cached: #568)
            got = cloud_pull(read_all, **{k: kw[k] for k in ('launch', 'inflight', 'lock_wait', 'lock_path') if k in kw})
            if got:
                out(f"Backlog pull: queued {', '.join(got)} (cloud or another agent: no worker slot)")
        except Exception as e:
            out(f"Backlog pull: the cloud cards were not pulled ({type(e).__name__}: {str(e)[:200]})")
            cloud_ok = False
    try:
        res = backlog_pull(flow[0], gql, **kw)
    except Exception as e:
        out(f"Backlog pull (boards {names}{', ' + why if why else ''}): {type(e).__name__}: {str(e)[:200]}")
        return False
    if res['pulled'] or res['failed'] or not res['ran']:
        out(f"{res['note']} (boards {names}{', ' + why if why else ''})"
            + (f"; not queued: {', '.join(res['failed'])}" if res['failed'] else ''))
    return bool(res['ran'] and not res['failed'] and cloud_ok)


live_workers = p6cap.live_workers  # tangentswarm #285: moved to p6cap, the one cap check


# one board item with its issue: the same fields in the board read and in a one-item read (#902)
ISSUE_FIELDS = """ updatedAt isArchived
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  agent:fieldValueByName(name:"Agent"){...on ProjectV2ItemFieldSingleSelectValue{name}}
  content{__typename ...on Issue{number state title updatedAt body subIssuesSummary{total} repository{nameWithOwner}
   milestone{title dueOn} labels(first:100){nodes{name}}}}"""
ISSUES_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c, query:"is:issue is:open"){pageInfo{hasNextPage endCursor} nodes{id
%s}}}}}""" % ISSUE_FIELDS


# tangentswarm #568 (Michal 2026-12-13 7:50 PM ET): the Backlog pull runs at each park, worker
# exit and fall in the live count, so swarm-promoted read every board's Backlog (#b81e9, one
# point a board) every 15 s or so. One board's open issues are kept for BACKLOG_TTL s.
# tangentswarm #902: the events and the swarm's moves are folded into them from the journal of
# the board's file (boards.note_event), so a new issue, a card moved to Backlog or a close is
# seen at the next pull with no board read; a new card is read alone (about 1 point).
BACKLOG_TTL = float(os.environ.get('SWARM_P6_BACKLOG_TTL', '1800'))
_BACKLOG = {}  # (gql, owner, number, slow) -> (at, generation, open issue items)


def cached_backlog(gql, b, slow=None, now=time.time):
    """backlog_issues(gql, b), kept for BACKLOG_TTL s with the events and moves of board b
    folded in (tangentswarm #902). A failed read raises and keeps nothing new."""
    from . import boardfold, boards
    if slow is None:  # Codex on PR #579: the effective setting is part of the key
        from . import slowtrack
        slow = slowtrack.enabled()
    key = (gql, b.owner, b.number, bool(slow))
    d, t = boards._read_snap(boards.snap_path(b)), now()
    gen, hit = boards._gen(d), _BACKLOG.get(key)
    if BACKLOG_TTL > 0 and hit and 0 <= t - hit[0] < BACKLOG_TTL:
        recs, ops = hit[2], boards.since(d, hit[1])
        if ops:
            recs = boards.follow(gql, b, copy.deepcopy(recs), ops, boardfold.ISSUE, 'id' + ISSUE_FIELDS)
        if ops is not None and recs is not None:
            _BACKLOG[key] = (hit[0], gen, recs)
            return _backlog_rows(recs, b, slow)
    recs = _issue_recs(gql, b)
    _BACKLOG[key] = (t, gen, recs)  # gen is from before the read: the next pull folds what came since
    return _backlog_rows(recs, b, slow)


def backlog_issues(gql, b, org=None, slow=None):
    """The OPEN issues of board b's repos in its Backlog column, in the strict pick order
    (board.pick_key: fast-track by the lowest number, then the milestone due date, then the
    number). Only Backlog: an issue in Triage (a ticket made from a proposal) is never pulled.
    A plan issue (umbrella.is_plan) is never pulled (tangentswarm #982), and neither is an issue of a
    tracking-only board without the `swarm` label (tracking.alone, #1017).
    A slow-track issue is left out unless slow-track pickup is on (slow, default
    slowtrack.enabled()); then it comes after every other issue (tangentswarm #218)."""
    return _backlog_rows(_issue_recs(gql, b, org), b, slow)


def _issue_recs(gql, b, org=None):
    """{item id: item node} of the open issues on board b, one read of the board."""
    recs, cursor = {}, None
    while True:
        d = gql(ISSUES_Q, org=org or b.owner, n=b.number, c=cursor)
        items = d['organization']['projectV2']['items']
        recs.update((it['id'], it) for it in items['nodes'])
        if not items['pageInfo']['hasNextPage']:
            return recs
        cursor = items['pageInfo']['endCursor']


def _backlog_rows(recs, b, slow):
    from . import tracking, umbrella  # tangentswarm #982: a plan issue never gets a worker
    out = []
    for it in recs.values():
        c = it.get('content') or {}
        repo = (c.get('repository') or {}).get('nameWithOwner')
        if it.get('isArchived') or c.get('__typename') != 'Issue' or c.get('state') != 'OPEN' or repo not in b.repos:
            continue
        if board.column(it.get('fieldValueByName')) != board.BACKLOG or umbrella.is_plan(c):
            continue
        names = [l['name'] for l in (c.get('labels') or {}).get('nodes') or []]
        if tracking.alone(b, names):  # tangentswarm #1017
            continue
        due, ms = board.soonest_due([c.get('milestone') or {}])
        out.append(dict(number=c['number'], repo=repo, title=c.get('title') or '', item=it['id'],
                        labels=names, ft=board.starts_first(names, c.get('title')), due=due, milestone=ms,
                        agent=(it.get('agent') or {}).get('name')))
    from . import slowtrack
    return slowtrack.order(out, lambda i: board.pick_key(i, None), slow)


def ready_draft(repo, n, head, **kw):
    """tangentswarm #486: P6Merge.ready_draft for one PR and head. Never raises."""
    try:
        return P6Merge(repo, n, head, CLEAN_TRIGGER, **kw).ready_draft()
    except Exception as e:
        from . import eventdb
        eventdb.log_event('p6-merge', source='p6merge', action='error', pr=int(n), repo=repo,
                          error=f"{type(e).__name__}: {str(e)[:300]}", detail={'head': head, 'trigger': CLEAN_TRIGGER})
        return {'ready': False, 'why': f"the ready step failed: {type(e).__name__}: {str(e)[:200]}"}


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
