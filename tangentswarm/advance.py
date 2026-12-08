"""swarm-advance: ONE step from the end of the line, then exit. No LLM in the path.

The swarmbot loop ran flow-status, then decided by hand which card to move. This does
the first useful step, nearest Human Review first:

  1. promote   a Staging PR passes the cheap check (tangentswarm #210: it moves on by its
               label, human-review to Human Review with no cap, else Ready)
               (tangentswarm.promoted fast path: gate pass at this head, open, not a
               draft, not stacked, no later human comment, staging serves the head,
               clean merge with main and each Human Review head): move it.
  2. pull      a pull is running, or Staging is short and Ready has a PR: the swarm-flow
               pull step (one work merge, then hr-gate --apply on the pulled head, which
               checks the image URLs and the static .deploy-sha) or its advance.
  3. minbot    an Auto Review PR passes minbot_check (tangentswarm #154: the head Codex
               reviewed, not a draft, no open question for Michal, no conflict with main,
               no open Codex thread on the head, Codex clean on it, every CI job green)
               and hr-gate rows 1, 2, 3 and 5: move the card to Ready. hr-gate condition 4
               runs the same minbot_check on the head itself, so no pass comment is posted
               and nothing waits on one. An Auto Review PR that stays only because of an
               open Codex thread on its head or a conflict with main goes back to rework
               (tangentswarm #102): draft, In Progress, and its Claude revived with the
               finding (or queued until a rework slot frees).

Nothing to do: exit 0 with one summary line.

    swarm-advance [--dry-run]
Exit 0 = a step ran or nothing to do, 75 = busy (queued: the swarm-promoted daemon runs it
under the lock), 2 = error.

    swarm-advance --cascade [--dry-run]
The merge or reject event runs this: the whole just-in-time cascade (see Cascade) in one
serial run under ~/.cache/swarm-serial.lock. A caller that finds the lock busy writes the
rerun flag (~/.cache/swarm-serial.rerun), queues `swarm-advance --cascade --if-flagged` for
the daemon, and exits 0. The holder runs the cascade again until no flag is left, then
releases the lock. Lines for swarmbot: START_CLAUDE n=K issues=#A,#B ..., NEEDS_REWORK, RELAY,
STALLED and REDEPLOY_LATE.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import board, boards, codexsummary, gatelock, gqlmeter, proc, stacked
from .gatechecks import CI_RUNNING  # gatechecks.ci_wait: a row 4 fail with it is a wait

REPO = 'tangentcode/platform'
CODEX = 'chatgpt-codex-connector'
MINBOT = os.environ.get('SWARM_MINBOT', 'minbot')
MINBOT_ROWS = ('1 ', '2 ', '3 ', '5 ')  # not draft, mergeable, Codex clean, Linux CI

# --cascade (Michal 2026-11-14)
# the Staging WIP target (tangentswarm #65: never pulled past; SWARM_STAGING_TARGET, --floor)
FLOOR = int(os.environ.get('SWARM_STAGING_FLOOR', os.environ.get('SWARM_STAGING_TARGET', '2')))
READY_TARGET = int(os.environ.get("SWARM_READY_TARGET", "6"))      # Ready short: one more new-work slot (slots.NEW_SLOTS_SHORT)
BUDGET = int(os.environ.get('SWARM_CASCADE_BUDGET', '780'))   # whole run; the tick kills it at 900 s
STEP_TIMEOUT = int(os.environ.get('SWARM_CASCADE_STEP_TIMEOUT', '300'))  # one hr-gate --apply run
EXIT_TIMEOUT = 124
DEADLINE = None  # time.monotonic() deadline of this process (watchdog)
CASCADE_LOG = Path(os.environ.get('SWARM_CASCADE_LOG', str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'cascade.log')))
# tangentswarm #260: tests on a -vN tip that run for less than this are a wait, not a stall
TIP_CI_GRACE = int(os.environ.get('SWARM_STALL_CI_GRACE', '1800'))
MAX_PASSES = int(os.environ.get('SWARM_CASCADE_MAX_PASSES', '10'))  # cascade passes per lock hold
RERUN = Path(os.environ.get('SWARM_CASCADE_RERUN', str(gatelock.LOCK.with_name('swarm-serial.rerun'))))
REDEPLOY_LATE = int(os.environ.get('SWARM_REDEPLOY_LATE', '600'))  # lag warning only after this (Michal 2026-11-15)
DEPLOY_FALLBACK = int(os.environ.get('SWARM_DEPLOY_FALLBACK', '180'))  # then accept a .deploy-sha that contains the head

CODEX_FIELDS = """number state isDraft headRefOid headRefName baseRefName mergeable body changedFiles
 closingIssuesReferences(first:3){nodes{number comments(last:1){nodes{body createdAt}}}}
 comments(last:40){nodes{author{login} body createdAt}}
 commits(last:1){nodes{commit{committedDate}}}
 reviews(last:30){nodes{author{login} commit{oid} comments(first:20){totalCount nodes{body}}}}
 reviewThreads(last:60){nodes{id isResolved isOutdated comments(first:1){nodes{author{login} originalCommit{oid} path body}}}}
 """ + stacked.FIELDS


def _codex(node):
    return ((node or {}).get('author') or {}).get('login', '').startswith(CODEX)


def _thread_commit(t):
    first = ((t.get('comments') or {}).get('nodes') or [{}])[0]
    return (first.get('originalCommit') or {}).get('oid')


def _open_codex_threads(pr):
    return [t for t in (pr.get('reviewThreads') or {}).get('nodes') or []
            if not t.get('isResolved') and not t.get('isOutdated')
            and _codex(((t.get('comments') or {}).get('nodes') or [{}])[0])]


def head_threads(pr):
    """The open, not outdated Codex threads on the head (or of unknown commit)."""
    head = pr.get('headRefOid') or ''
    return [t for t in _open_codex_threads(pr) if _thread_commit(t) in (head, None)]


# tangentswarm #160: Codex posts this notice as a review comment when the repo has no Codex
# environment (tangentswarm#159, head 5fcc1eaa: a reply in a resolved thread). It is
# information, not a finding. Only a comment that is the notice and nothing else matches.
ENV_NOTICE_RE = re.compile(
    r'^\s*To use Codex here,\s*\[?create an environment for this repo\]?(?:\(\s*\S*\s*\))?\.?\s*$', re.I)


def env_notice(body):
    """True when a Codex comment body is only the "create an environment" notice."""
    return bool(ENV_NOTICE_RE.match(body or ''))


def _notice_only(r):
    """True when a review's only comments are the environment notice: not a Codex result."""
    cs = r.get('comments') or {}
    return _review_comments(r) == 0 and bool(cs.get('totalCount') or cs.get('nodes'))


def _review_comments(r):
    """The findings comments of a review: every comment that is not the environment notice.
    A comment that is not in the read (no bodies read, or more than were read) counts, so a
    cut-off read fails closed."""
    cs = r.get('comments') or {}
    nodes = cs.get('nodes') or []
    total = max(cs.get('totalCount') or 0, len(nodes))
    return total - sum(1 for c in nodes if env_notice(c.get('body')))


def _receipt(body, head):
    return 'Reviewed commit' in body and head[:8] in body and "Didn't find any major issues" in body


def codex_decision(pr, carry=True):
    """('clean' | 'findings' | 'pending', detail) on the exact head, for every reader that acts
    on a Codex result (the MinBot pass, swarm-webhook, its replay).
    Findings are only on the head: an open Codex thread on it (or of unknown commit), a Codex
    review of the head with comments, or a review-state summary of the head with findings.
    Findings win over every clean signal (tangentswarm #75). The "create an environment"
    notice is not a finding (tangentswarm #160, env_notice).
    Clean is a clean receipt, a completed summary of the head with both findings flags false,
    or a Codex review of the head with no comment. A review of the head with only the notice
    is no result: it is neither a finding nor clean. A running summary, null flags or another
    sha is never clean (codexsummary.result). An open thread from an OLDER head does not
    count once Codex is clean on the head (MethBot 2026-11-15; Codex on PR #26: the webhook
    relayed already-fixed findings from an older head and demoted the PR); the MinBot pass
    resolves it (addressed_threads).
    tangentswarm #162: with no Codex result on the head, a swarm carry marker for the head is
    clean when Codex is clean on its "from" head in this read (codexcarry.carried). carry=False
    reads real Codex results only."""
    head = pr.get('headRefOid') or ''
    if not head:
        return 'pending', 'no head'
    on_head = head_threads(pr)
    if on_head:
        return 'findings', f'{len(on_head)} open Codex thread(s) on {head[:8]}'
    reviews = [r for r in (pr.get('reviews') or {}).get('nodes') or []
               if _codex(r) and (r.get('commit') or {}).get('oid') == head]
    if any(_review_comments(r) for r in reviews):
        return 'findings', f'a Codex review of {head[:8]} has comments'
    reviews = [r for r in reviews if not _notice_only(r)]
    comments = (pr.get('comments') or {}).get('nodes') or []
    summary = codexsummary.on_head(comments, head, _codex)
    if summary == codexsummary.FINDINGS:
        return 'findings', f'the Codex summary of {head[:8]} has findings'
    if summary == codexsummary.CLEAN or reviews \
            or any(_codex(c) and _receipt(c.get('body') or '', head) for c in comments):
        return 'clean', f'Codex clean on {head[:8]}'
    if carry:
        from . import codexcarry
        frm = codexcarry.carried(pr)
        if frm:
            return 'clean', f'Codex clean on {frm[:8]}, carried to {head[:8]} (same patch)'
    return 'pending', f'no Codex result on {head[:8]}'


def codex_clean(pr):
    """hr-gate condition 3 on the exact head: codex_decision() is clean."""
    return codex_decision(pr)[0] == 'clean'


def codex_details(gql, n, repo=REPO):
    """The CODEX_FIELDS of PR n (one GraphQL read), or {}."""
    owner, name = repo.split('/')
    d = gql(f'query{{repository(owner:"{owner}",name:"{name}"){{p: pullRequest(number:{int(n)}){{{CODEX_FIELDS}}}}}}}')
    return ((d or {}).get('repository') or {}).get('p') or {}


def addressed_threads(pr):
    """The ids of open Codex threads from an older head, once Codex is clean on the head."""
    if not codex_clean(pr):
        return []
    head = pr.get('headRefOid') or ''
    return [t['id'] for t in _open_codex_threads(pr) if t.get('id') and _thread_commit(t) not in (head, None)]


OPEN_QUESTION_RE = re.compile(r'(?im)^\s*(?:#+\s*|\*\*)?(?:open\s+)?questions?\s+for\s+michal')


def open_question(pr):
    """platform #541 (2026-11-15): no MinBot pass while the PR has an open question for Michal:
    a "Question(s) for Michal" heading or line in the PR body, or a linked issue whose
    latest comment is the Stop hook's Needs Input question (nobody answered after it).
    tangentswarm #156: the question is on the PR too, so an answer there answers the issue's
    question as well, but only an answer after that issue question (answered_on_pr)."""
    from .stophook import QUESTION_MARK
    if OPEN_QUESTION_RE.search(pr.get('body') or ''):
        return 'the PR body has an open question for Michal'
    for i in ((pr.get('closingIssuesReferences') or {}).get('nodes') or []):
        last = ((i.get('comments') or {}).get('nodes') or [{}])[-1]
        if QUESTION_MARK in (last.get('body') or '') and not answered_on_pr(pr, last.get('createdAt')):
            return f"issue #{i.get('number')} has an unanswered question for Michal"
    return None


def answered_on_pr(pr, asked_at):
    """True when Michal commented on the PR after the issue question of asked_at (an ISO
    time) and after the PR's own last Needs Input question (Codex on PR #159: an answer to an
    older question must not clear a newer one). No time: False (the hold stays). Only Michal's
    own comments count, as in webhook.comments_since_head and issue_answers: never a bot
    (Codex, MinBot, github-actions, a deploy bot) and never a swarm comment."""
    from .stophook import QUESTION_MARK
    from .webhook import MICHAL, login, ours, worker_status
    if not asked_at:
        return False
    cs = (pr.get('comments') or {}).get('nodes') or []
    asked = [k for k, c in enumerate(cs) if QUESTION_MARK in (c.get('body') or '')]
    after = cs[asked[-1] + 1:] if asked else cs
    return any((c.get('createdAt') or '') > asked_at and login(c.get('author')) == MICHAL
               and not ours(c.get('body')) and not worker_status(c.get('body')) for c in after)


def minbot_order(prs, active=None):
    """Auto Review PRs to try, in the shared pick order (board.pick_key; tangentswarm #35)."""
    return sorted(prs, key=lambda p: board.pick_key(p, active))


CI_BAD = ('failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale')


def check_runs(head, repo=None):
    """[{name, status, conclusion}] of the latest check runs on the exact head (REST, the
    minbot App quota through the gh shim). tangentswarm #205: a timeout or a truncated
    --paginate reply is read again with a backoff, and stays a RuntimeError (never a red CI)."""
    pages = proc.read_json('gh', 'api', '--paginate', '--slurp',
                           f'repos/{repo or REPO}/commits/{head}/check-runs?per_page=100&filter=latest',
                           who='swarm-advance', what=f"check runs of {head[:8]}")
    return [c for page in pages or [] for c in page.get('check_runs', [])]


def ci_problem(runs):
    """tangentswarm #30: why CI on the head is not green, or None. A failed, cancelled or
    timed-out job is never green (platform #516: "Linux mna tests" failed at 10:17 PM ET and
    a MinBot pass at 10:20 PM ET still said "CI green (5 checks)"); a job still running is
    not green yet. Skipped and neutral jobs are fine."""
    bad = [f'"{c.get("name")}" {c.get("conclusion")}' for c in runs
           if c.get('status') == 'completed' and c.get('conclusion') in CI_BAD]
    if bad:
        return 'CI is not green: ' + ', '.join(bad) + ' on this head'
    running = [c.get('name') for c in runs if c.get('status') != 'completed']
    if running:
        return CI_RUNNING + ': ' + ', '.join(f'"{n}"' for n in running)
    return None


# tangentswarm #174 (Michal 2026-12-01): two plain checks with no AI and no comment.
# Platform #611 ended with an empty diff: #613 had pulled in #611's branch on Nov 27, then
# #613 merged and #611's worker merged main. Nothing caught it.
EMPTY_QUESTION = ("This PR has no changes left, probably because another PR already merged them. "
                  "Close it as superseded?")
EMPTY_WHY = 'the diff against its base is empty'
OPEN_PRS_Q = """query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){
 pullRequests(states:OPEN,first:100,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){
 pageInfo{hasNextPage endCursor} nodes{number headRefOid baseRefName changedFiles
 commits(last:100){totalCount nodes{commit{oid}}}}}}}"""
OPEN_PRS_PAGES = 50  # 5000 open PRs: a read past this fails instead of returning a part (Codex on PR #175)


def empty_diff(d):
    """True when GitHub says PR d changes no file against its base (changedFiles is 0). A
    read with no changedFiles is not empty."""
    return d.get('changedFiles') == 0


def open_pr_commits(repo=None, gql=None):
    """[{number, head, base, changed, total, commits}] of ALL the open PRs of repo (one
    GraphQL read per 100 PRs). commits: the set of the last 100 commit ids of the PR, the
    commits GitHub lists for it, which are the ones not on its base yet; total: how many
    commits GitHub lists for it (not capped). Codex on PR #175: a part of the list is never
    returned as the whole list; a page that cannot be read, or more pages than
    OPEN_PRS_PAGES, raises."""
    from . import gatechecks
    owner, name = (repo or REPO).split('/')
    out, after = [], None
    for _ in range(OPEN_PRS_PAGES):
        data = (gql or gatechecks._gql)(OPEN_PRS_Q, owner=owner, name=name, after=after)
        page = (((data or {}).get('repository') or {}).get('pullRequests')) or {}
        for p in page.get('nodes') or []:
            if not p:
                continue
            cs = p.get('commits') or {}
            commits = {(c.get('commit') or {}).get('oid') for c in cs.get('nodes') or []} - {None}
            out.append(dict(number=p['number'], head=p.get('headRefOid') or '', base=p.get('baseRefName') or '',
                            changed=p.get('changedFiles'), total=cs.get('totalCount', len(commits)),
                            commits=commits))
        info = page.get('pageInfo') or {}
        if not info.get('hasNextPage'):
            return out
        after = info.get('endCursor')
        if not after:
            raise RuntimeError('open PR read: GitHub says there is a next page but gives no cursor')
    raise RuntimeError(f'open PR read: more than {OPEN_PRS_PAGES * 100} open PRs; not checked')


def land_order(p):
    """The key of PR record p in the one order in which PRs that share work land (tangentswarm
    #174, Codex on PR #175): fewer commits first, then the lower number. A PR whose head is in
    another PR has fewer commits than it (its commits are a part of the other's), so a PR
    that merged another open PR's branch lands after it. It is one total order over all the
    open PRs, so the holds can never make a cycle."""
    return (p.get('total', len(p.get('commits') or ())), p['number'])


def carried(n, prs):
    """The numbers of the other open PRs whose commits PR n carries (tangentswarm #174), in
    order. prs: open_pr_commits(). Two PRs that share a commit (one not on main yet: GitHub
    lists only those) have one owner of the shared work: the one that is first in land_order
    (fewer commits, so the PR whose branch the other merged; else the lower number, the
    one opened first: platform #611 and #613). One order for all the PRs (Codex on PR #175:
    a rule per pair held three PRs in a cycle), so the first PR of each group can land.
    A PR that is not in prs (a whole read: it is not open) carries nothing."""
    me = next((p for p in prs if p['number'] == n), None)
    if not me or not me['commits']:
        return []
    return sorted(o['number'] for o in prs
                  if o['number'] != n and me['commits'] & o['commits'] and land_order(o) < land_order(me))


def carried_why(others):
    nums = ', '.join(f'#{m}' for m in others)
    return (f"it carries commits of open PR {nums} that are not on main yet: {nums} has to land first "
            "(tangentswarm #174)")


def minbot_check(d, head, repo=None, runs=None, prs=None, gql=None, wf_runs=None):
    """tangentswarm #154: THE MinBot check of PR d (a codex_details read) at head. The
    MinBot step (Advance.minbot_pass, swarm-advance --minbot) and hr-gate condition 4
    (gatechecks.minbot_pass) both run it, so a head that holds these facts passes the gate
    in any column (platform #613: a fix in place in Ready, head f89bf1d8, had no pass
    comment and failed condition 4). The facts, in order:
      head      the PR head is still head (the one the caller checks)
      draft     the PR is not a draft
      question  no open question for Michal on the PR or its linked issue
      conflict  GitHub does not say it conflicts with main
      stacked   the PR is not stacked on unmerged work: it does not have many times more
                commits against its base than its own (tangentswarm #164, stacked.problem)
      threads   no open, not outdated Codex thread on the head
      codex     Codex is clean on the head
      ci        every check run on the head is completed and green
      startup   no workflow's newest run on the head failed to start (tangentswarm #163:
                a startup_failure runs no test, so it is never green; wf_runs reads the
                workflow runs, default startupfail.head_runs)
    tangentswarm #174 adds two facts, with no AI and no comment:
      empty     the diff against the base is not empty (else: Needs Input, close as
                superseded? superseded_to_needs_input)
      carries   it carries no commit of another open PR that is not on main yet (carried);
                the reason names that PR, which has to land first
    prs: open_pr_commits(), or a function that returns it (default: one read of the repo's
    open PRs, through gql).
    Returns None when they all hold, else (kind, why) for the first that does not."""
    now = d.get('headRefOid') or ''
    if not head or now != head:
        return 'head', f"head moved to {now[:8] or '-'}, not {(head or '-')[:8]}"
    if empty_diff(d):
        return 'empty', f"{EMPTY_WHY} at {head[:8]}"
    if d.get('isDraft'):
        return 'draft', 'draft'
    q = open_question(d)
    if q:
        return 'question', q
    if d.get('mergeable') == 'CONFLICTING':
        return 'conflict', 'conflicts with main (GitHub mergeable)'
    b = board.for_repo(repo) if repo else None
    why = stacked.problem(d, base=b.base_for(repo) if b else 'main')
    if why:
        return 'stacked', why
    threads = head_threads(d)
    if threads:
        return 'threads', f"has {len(threads)} open Codex thread(s) on {head[:8]}"
    if not codex_clean(d):
        return 'codex', f"not Codex-clean on {head[:8]}"
    n = d.get('number')
    if n is not None:
        # Codex on PR #175: open_pr_commits reads every page or raises, so a list is never a part
        prs = prs() if callable(prs) else prs if prs is not None else open_pr_commits(repo, gql=gql)
        others = carried(int(n), prs)
        if others:
            return 'carries', carried_why(others)
    ci = ci_problem((runs or check_runs)(head, repo or REPO))
    if ci:
        return 'ci', ci
    from . import startupfail
    failed = startupfail.failed_to_start((wf_runs or startupfail.head_runs)(head, repo or REPO), head)
    if failed:
        return 'startup', startupfail.why(failed)
    return None


MINBOT_FAILED = None  # the failed-check store; None: tick.STATE_DIR / 'minbot-failed.json'


def _failed_path():
    from . import tick
    return Path(MINBOT_FAILED or (tick.STATE_DIR / 'minbot-failed.json'))


def minbot_state(d, resolved=(), waits=None):
    """tangentswarm #185: the facts of a codex_details read that a retry of a failed MinBot
    check waits on: the head, the Codex decision on it, the Codex results (each comment's
    time and a hash of its body, since Codex edits its summary comment in place when a
    review ends (Codex on PR #221); each review's commit and comment count) and the open
    Codex threads (less `resolved`, the ones this run resolved). waits (tangentswarm #174,
    Codex on PR #175): the open PRs it waits on (carried), for a failure of kind carries;
    that fact is outside the PR, so the record names it, and the retry sees the change
    when one of them lands or closes. A JSON-ready dict."""
    import hashlib
    comments = (d.get('comments') or {}).get('nodes') or []
    reviews = (d.get('reviews') or {}).get('nodes') or []
    extra = {} if waits is None else {'waits': sorted(int(m) for m in waits)}
    return {**extra, 'head': d.get('headRefOid') or '',
            'decision': codex_decision(d)[0],
            'codex': sorted([c.get('createdAt') or '', hashlib.sha1((c.get('body') or '').encode()).hexdigest()[:12]]
                            for c in comments if _codex(c)),
            'reviews': sorted([(r.get('commit') or {}).get('oid') or '', _review_comments(r)]
                              for r in reviews if _codex(r)),
            'threads': sorted(t.get('id') or '' for t in _open_codex_threads(d) if t.get('id') not in resolved)}


def load_failed():
    """{str(n): minbot_state} of the Auto Review PRs whose last MinBot check failed."""
    try:
        data = json.loads(_failed_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_failed(n, state):
    """Record (state) or drop (None) the failed MinBot check of PR n. The MinBot step, the
    webhook and the cascade share the file: a locked read-merge-write of one key."""
    import fcntl
    path = _failed_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = load_failed()
            if state is None:
                if str(n) not in data:
                    return
                data.pop(str(n))
            else:
                data[str(n)] = state
            tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            os.replace(tmp, path)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def minbot_facts(head):
    """The one-line summary of a passed minbot_check (hr-gate's row 4 text, the event row)."""
    return (f"MinBot check passed on {head[:8]}: a diff that is not empty, not a draft, no open question, "
            "no conflict with main, Codex clean with no open Codex thread, no commit of another open PR, "
            "every CI job green")


def superseded_text(n, head, base='main'):
    """The Needs Input question on an empty PR (tangentswarm #174). It carries the Stop
    hook's QUESTION_MARK, so it is a Needs Input question like a worker's."""
    from .stophook import QUESTION_MARK
    return (f"{QUESTION_MARK}\n**Question on #{n}** (the card is in Needs Input; swarm-advance, mechanical).\n\n"
            f"> {EMPTY_QUESTION}\n\nThe diff of head `{head[:10]}` against `{base or 'main'}` is empty: the PR "
            "changes no file. To answer: close the PR as superseded, or reply here and move the card back to "
            "In Progress.")


def superseded_to_needs_input(g, n, item, col, head, base='main', dry=False, out=print, sh=None, repo=None):
    """tangentswarm #174: PR n has an empty diff against its base. Move its card from col to
    Needs Input and ask the question (EMPTY_QUESTION) on the PR, once per head. Returns the
    line it said. sh(argv) posts the comment (default: gh through proc.sh)."""
    from . import moves, tick
    if dry:
        line = f"#{n} would go {col} -> Needs Input: {EMPTY_WHY} at {head[:8]}; would ask to close it as superseded"
        out(line)
        return line
    if col != board.NEEDS_INPUT:
        board.move_card(g, item, board.NEEDS_INPUT, n=n)
        moves.log_move(n, col, 'Needs Input', head, note=f"swarm-advance: {EMPTY_WHY}")
    state = tick.State(tick.STATE_DIR / 'state.json')
    key = f"superseded:{n}@{head}"
    asked = ''
    if not state.done(key):
        (sh or (lambda argv: proc.sh(*argv, who='swarm-advance')))(
            ['gh', 'pr', 'comment', str(n), '-R', repo or REPO, '--body', superseded_text(n, head, base)])
        state.mark(key)
        asked = ' and asked to close it as superseded'
    line = f"#{n} {col} -> Needs Input: {EMPTY_WHY} at {head[:8]}{asked}"
    out(line)
    return line


THREAD_TEXT_MAX = 600  # chars of one Codex thread in the rework feedback (slots.FEEDBACK_MAX is 4000)


def thread_rework_text(n, head, threads):
    """tangentswarm #102: the feedback for an Auto Review PR held by open Codex threads on its
    head: the finding text of each thread, then the root-cause rule."""
    from .webhook import ROOT_CAUSE
    parts = []
    for t in threads:
        first = ((t.get('comments') or {}).get('nodes') or [{}])[0]
        body = ' '.join((first.get('body') or '(no text)').split())
        parts.append(f"[{first.get('path') or 'PR'}] {body[:THREAD_TEXT_MAX]}")
    head_txt = (f"Coordinator: #{n} cannot leave Auto Review: {len(threads)} open Codex thread(s) on your head "
                f"{head[:8]}. ")
    tail = f" Read them with: gh pr view {n} --comments (and the review threads). {ROOT_CAUSE}"
    room = 3800 - len(head_txt) - len(tail)
    found = ' '.join(f"({i}) {x}" for i, x in enumerate(parts, 1))
    return head_txt + (found if len(found) <= room else found[:room - 3] + '...') + tail


def conflict_rework_text(n, head):
    """tangentswarm #102: the feedback for an Auto Review PR that conflicts with main."""
    return (f"Coordinator: #{n} cannot leave Auto Review: your head {head[:8]} conflicts with main "
            "(GitHub mergeable is CONFLICTING). Merge origin/main and resolve the conflicts "
            "(git fetch origin; git merge origin/main). Do not rebase and do not force-push. Run the tests, "
            "push, and report the new head and the test counts.")


def check_text(head, why):
    if why.startswith('it carries commits'):  # tangentswarm #174: a Ready card is held where it is
        return f"This PR: {why}.\nIt is held back from Ready, Staging and Human Review (swarm-advance, mechanical)."
    return f"{why}.\nThe card stays out of Ready (swarm-advance, mechanical)."


class Advance:
    def __init__(self, g=None, dry_run=False, out=print, minbot=None):
        self.g = g if g is not None else hr_gate()
        self.dry, self.out = dry_run, out
        self.minbot = minbot or self._minbot
        self.why = []  # why each step had nothing to do, for the summary line
        self.moved = []  # PRs the promote step moved (or would move) to Human Review

    def _minbot(self, *args):
        argv = [MINBOT, *(['--apply'] if not self.dry else []), *map(str, args)]
        r = proc.sh(*argv, check=False, who='swarm-advance')
        if r.returncode:
            raise RuntimeError(f"minbot {' '.join(map(str, args[:2]))} failed: {(r.stderr or r.stdout).strip()[:200]}")
        return r.stdout

    # 1 ---------------------------------------------------------------------
    def promote(self, cols):
        from . import promoted
        hr, st = cols.get(board.HUMAN_REVIEW, []), cols.get(board.STAGING, [])
        if not promoted.needs_promotion(cols):
            self.why.append(f"Human Review {len(hr)} (no cap), Staging empty")
            return False
        lines = []
        p = promoted.Promoter(g=self.g, dry_run=self.dry)
        old, promoted.say = promoted.say, lines.append
        try:
            moved = p.fast_path(cols)
        finally:
            promoted.say = old
        self.moved = list(moved or [])
        if moved:
            for line in lines:
                if 'Staging ->' in line and ('moved' in line or 'would move' in line):
                    self.out(line)
            return True
        self.why.append(f"Staging {len(st)}: no Staging PR passes the cheap check ("
                        + '; '.join(f"#{n}: {w}" for n, _, w in p.left)[:300] + ')')
        return False

    # 2 ---------------------------------------------------------------------
    def pull(self, cols):
        from . import fill, flow, promoted
        staged = fill.staged_by_log(cols, self.g)  # tangentswarm #210: on staging, waiting for its merge
        st = cols.get(board.STAGING, [])
        ready = [p for p in cols.get(board.READY, []) if p['number'] not in staged]
        running = flow.load_pull()
        need = fill.plan(cols, staging_target=flow.STAGING_MIN).pull
        if not running and (not need or not ready):  # tangentswarm #144: the one fill routine
            self.why.append(f"Staging {len(st)}/{flow.STAGING_MIN}, Ready {len(ready)}")
            return False
        f = flow.Flow(dry_run=self.dry, out=lambda line: None, g=self.g)
        f.step(promote=False)
        for line in f.did:
            self.out('pull: ' + line)
        if f.did:
            return True
        self.why.append('pull: ' + ('; '.join(f.notes)[:300] or 'nothing moved'))
        return False

    # 3 ---------------------------------------------------------------------
    def minbot_pass(self, cols, details=None, prs=None):
        """The MinBot step on Auto Review: minbot_check (the same check as hr-gate condition
        4), then hr-gate rows 1, 2, 3 and 5. The addressed Codex threads (older heads, Codex
        clean on the head) are resolved before the hr-gate rows run (tangentswarm #185). A
        pass moves the card to Ready; no comment is needed (tangentswarm #154). A conflict or
        an open Codex thread on the head sends the PR back to rework; a red job gets the
        "MinBot check" comment once per head. A failed check is recorded (note_failed), so
        the cascade retries it when the PR changes. `details` is a codex_details read of the
        PRs that the caller already has (the cascade). `prs`: the caller's open_prs_once
        (the retry), so the check uses the read that the retry compared."""
        ar = cols.get(board.AUTO_REVIEW, [])
        if not ar:
            self.why.append('Auto Review empty')
            return False
        from . import stagingplace
        if stagingplace.enabled():  # tangentswarm #211: a PR that waits for the place is not checked again
            waits = [p for p in ar if stagingplace.waiting_on(p['number'], p.get('head'))]
            ar = [p for p in ar if p not in waits]
            if not ar:
                self.why.append('Auto Review: ' + ', '.join(f"#{p['number']} waits for the Staging place"
                                                            for p in waits))
                return False
        details = self.details(ar) if details is None else details
        skipped = []
        inventory = prs or self.open_prs_once()  # tangentswarm #174: one open PR read for the pass
        for p in minbot_order(ar, board.active_fast_track()):
            n, d = p['number'], details.get(p['number']) or {}
            fail = minbot_check(d, p['head'], prs=inventory, gql=self.g.get('gql'))
            if fail and fail[0] in ('conflict', 'stacked', 'threads'):
                back = self.back_to_rework(p, d)
                if back:
                    skipped.append(f"#{n} {back}")
                    continue
            if fail:
                kind, why = fail
                skipped.append(f"#{n} {'head moved' if kind == 'head' else why}")
                if kind == 'empty':
                    self.superseded(p, d, board.AUTO_REVIEW)
                if kind in ('ci', 'carries'):
                    self.ci_check_comment(p, why)
                if kind == 'startup':  # tangentswarm #163: no worker can fix it; tell Michal
                    self.tell_startup(p)
                # a startup failure is retried every pass: a re-run that starts changes no
                # fact of minbot_state, and an undelivered notice must be sent again.
                # tangentswarm #174 (Codex on PR #175): a carries failure records the PRs it
                # waits on from the SAME read the check used, so a PR that lands between
                # two reads can never make the record say it waits on nothing.
                extra = {'startup': p['head']} if kind == 'startup' else \
                    {'waits': carried(n, inventory())} if kind == 'carries' else None
                self.note_failed(n, d, extra=extra)
                continue
            # tangentswarm #185: Codex is clean on the head (minbot_check), so the open Codex
            # threads from older heads are addressed. Resolve them BEFORE hr-gate row 3 counts
            # them, or the check fails on them for ever (platform #665).
            gone = self.resolve_addressed(n, d)
            why = self.full_check(n)
            if why:
                skipped.append(f"#{n} {why}")
                self.note_failed(n, d, resolved=gone)
                continue
            self.apply_pass(p, d)
            self.note_failed(n, None)
            return True
        self.why.append('Auto Review: ' + ', '.join(skipped))
        return False

    def details(self, prs):
        """{n: codex_details} of the PRs, in one GraphQL read."""
        owner, name = REPO.split('/')
        parts = ' '.join(f'p{p["number"]}: pullRequest(number:{int(p["number"])}){{{CODEX_FIELDS}}}' for p in prs)
        data = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}')['repository']
        return {int(k[1:]): v for k, v in data.items() if v}

    def minbot_one(self, n):
        """swarm-advance --minbot N (the Stop hook, tangentswarm #28; the webhook on a clean
        Codex result or green CI): the MinBot check of one PR. In Auto Review a pass moves the
        card to Ready. In Ready (a fix in place, tangentswarm #154) the card stays; a pass
        resolves the addressed Codex threads and wakes the cascade, since hr-gate condition 4
        now runs the same check. Every run writes one minbot-check event row."""
        from .promoted import read_columns
        from . import eventdb
        cols = read_columns(self.g['gql'])  # tangentswarm #116: the event-fed board cache
        col, card = next(((c, p) for c in (board.AUTO_REVIEW, board.READY)
                          for p in cols.get(c, []) if p['number'] == n), (None, None))

        def log(action, note):
            if not self.dry:
                eventdb.log_event('minbot-check', source='cascade', action=action, pr=n, notes=[note])
        if card is None:
            self.out(f"#{n} is not in Auto Review or Ready: no MinBot check")
            log('skip', 'not in Auto Review or Ready')
            return 0
        if col == board.READY:
            return self.minbot_ready(card, log)
        if not self.minbot_pass({board.AUTO_REVIEW: [card]}):
            why = self.why[-1] if self.why else 'no MinBot pass'
            self.out(f"#{n} stays in Auto Review: " + why)
            log('no pass', why)
            return 0
        from . import stagingplace
        place = stagingplace.enabled()
        log('pass', 'waits for the Staging place' if place else 'Auto Review -> Ready')
        if not self.dry:  # Codex on PR #26: a new Ready PR may fill Staging now, not at the next tick
            flag_rerun(by=f'MinBot pass #{n}')
            self.out(f"#{n} {'waits for the Staging place' if place else 'reached Ready'}: cascade {queue_cascade()}")
        return 0

    def minbot_ready(self, p, log):
        """The MinBot check of a Ready PR (a fix in place, tangentswarm #146, #154) on its
        current head. Nothing moves: a pass resolves the addressed Codex threads and queues the
        cascade (the pull runs hr-gate, whose condition 4 runs the same check). A failure is
        logged; a red job gets the "MinBot check" comment once per head. Codex findings and
        red CI on a Ready head go back to work through the webhook, a conflict through the
        pull's pre-merge."""
        n = p['number']
        d = self.details([p]).get(n) or {}
        head = d.get('headRefOid') or p.get('head') or ''
        fail = minbot_check(d, head, gql=self.g.get('gql'))
        if fail:
            kind, why = fail
            if kind == 'empty':
                self.superseded(dict(p, head=head), d, board.READY)
            if kind in ('ci', 'carries'):
                self.ci_check_comment(dict(p, head=head), why)
            if kind == 'startup':
                self.tell_startup(dict(p, head=head))
            self.out(f"#{n} in Ready: no MinBot pass on {head[:8]}: {why}")
            log('no pass', f"Ready: {why}")
            return 0
        self.resolve_addressed(n, d)  # tangentswarm #185: before hr-gate row 3 counts them
        why = self.full_check(n)
        if why:
            self.out(f"#{n} in Ready: no MinBot pass on {head[:8]}: {why}")
            log('no pass', f"Ready: {why}")
            return 0
        self.out(f"{'would pass' if self.dry else 'passed'} the MinBot check of #{n} at {head[:8]}: "
                 "the card stays in Ready")
        log('pass', f"Ready at {head[:8]}: stays in Ready")
        if not self.dry:
            flag_rerun(by=f'MinBot pass #{n} in Ready')
            self.out(f"#{n} passed in Ready: cascade {queue_cascade()}")
        return 0

    def open_prs_once(self):
        """A function that reads the open PRs (open_pr_commits) the first time it is called
        and returns that same list after. A failed read raises and is not kept, so the next
        call reads again. The check of a PR and the record of its failure use the same list
        (Codex on PR #175)."""
        got = []

        def read():
            if not got:
                got.append(open_pr_commits(REPO, gql=self.g.get('gql')))
            return got[0]
        return read

    def waits_of(self, n, prs=None):
        """The open PRs that PR n waits on (carried), for the failed-check record. prs: a list,
        a function that reads it, or None (read now). A read that fails, or one that does not
        list n: [n], a value that a good read never gives, so a later cascade retries."""
        try:
            prs = prs() if callable(prs) else prs if prs is not None else open_pr_commits(REPO, gql=self.g.get('gql'))
            if not any(o['number'] == n for o in prs):
                return [n]
            return carried(n, prs)
        except Exception as e:
            self.out(f"#{n}: the open PR read failed: {type(e).__name__}: {str(e)[:120]}; retry next cascade")
            return [n]

    def retry_minbot(self, p, d, was, prs=None):
        """tangentswarm #185 (platform #665 sat in Auto Review for 8 hours after a failed
        MinBot check): retry the MinBot check of an Auto Review PR whose last check failed,
        once its state changed since (minbot_state: a new head, a new Codex result, a resolved
        or new thread). A PR with no failed check, or with nothing new, is left alone. A pass
        moves the card to Ready and flags one more cascade pass, so the fill can pull it."""
        n = p['number']
        if was is None:
            return False
        waits = None
        if 'waits' in was:  # tangentswarm #174 (Codex on PR #175): it waits on other open PRs
            waits = self.waits_of(n, prs)
        if was == minbot_state(d, waits=waits):
            return False
        self.out(f"#{n} changed since its failed MinBot check: retry")
        if self.minbot_pass({board.AUTO_REVIEW: [p]}, details={n: d}, prs=prs if callable(prs) else None):
            if not self.dry:
                flag_rerun(by=f'MinBot retry pass #{n}')
            return True
        self.out(f"#{n} stays in Auto Review: " + (self.why[-1] if self.why else 'no MinBot pass'))
        return False

    def back_to_rework(self, p, d):
        """tangentswarm #102 (methodology #106: platform #528 and #546 sat in Auto Review for
        hours with an open Codex thread on the head, #539 with a conflict with main): an Auto
        Review PR that stays only because of an open, not outdated Codex thread on its head,
        or because GitHub says it conflicts with main, or because it is stacked on unmerged work
        (tangentswarm #164, stacked.problem), goes back to rework. Its Claude is revived with the
        finding text, "merge origin/main and resolve the conflicts", or stacked.rework_text;
        the card moves to In Progress, and the PR becomes a draft (board.move_card). tangentswarm
        #101 (drop parking): when no Claude can take it now, the feedback waits for a Claude
        (Flow.to_worker: a queued revive, or a worker start with the relay as its brief), and
        the card moves too. One revive per head and reason. Returns the skip note, or None
        when no reason holds."""
        n, head = p['number'], p.get('head') or ''
        stack = stacked.problem(d)
        if d.get('mergeable') == 'CONFLICTING':
            kind, why, text = 'conflict', 'conflicts with main (GitHub mergeable)', conflict_rework_text(n, head)
        elif stack:  # tangentswarm #164: stacked on unmerged work
            kind, why, text = 'stacked', stack, stacked.rework_text(REPO, n, head, stack)
        else:
            threads = head_threads(d)
            if not threads:
                return None
            kind, why, text = 'codex', f"has {len(threads)} open Codex thread(s) on {head[:8]}", \
                thread_rework_text(n, head, threads)
        if self.dry:
            self.out(f"would send #{n} back to rework ({why}): draft, Auto Review -> In Progress, revive")
            return f"{why}: would go back to rework"
        from . import flow, moves, tick
        state = tick.State(tick.STATE_DIR / 'state.json')
        key = f"ar-rework:{n}@{head}:{kind}"
        if not state.done(key):
            relay_path = flow.RELAY_DIR / f"relay-{n}-{kind}.md"
            try:
                relay_path.write_text(text + '\n')
            except OSError:
                pass
            # Codex on PR #109: the board record has no branch; a deferred start needs it
            pb = dict(p, branch=p.get('branch') or d.get('headRefName') or '')
            waiting, said = flow.Flow(dry_run=False, out=lambda l: None, g=self.g).to_worker(pb, text, relay_path)
            state.mark(key)
            self.out(f"#{n} {why}: " + (f"WAITING_FOR_CLAUDE: {said}" if waiting else f"its Claude has the feedback ({said})"))
        board.move_card(self.g, p['item'], board.IN_PROGRESS, n=n, repo=REPO)
        moves.log_move(n, 'Auto Review', 'In Progress', head, note=f"swarm-advance: {why}"[:120])
        self.out(f"NEEDS_REWORK #{n} {why}: Auto Review -> In Progress, draft")
        return f"{why}: sent back to rework"

    def full_check(self, n):
        """None if hr-gate conditions 1, 2, 3 and 5 pass on the head, else the failed rows."""
        full = self.g['fetch'](n, refresh=True)
        with self.g['ScratchRepo']() as scratch:
            rows, _ = self.g['evaluate'](full, hr_peers=self.g['list_hr_prs'](), scratch=scratch)
        bad = [f"{name.strip()}: {why[:80]}" for name, ok, why in rows if name.startswith(MINBOT_ROWS) and not ok]
        return '; '.join(bad) if bad else None

    def resolve_addressed(self, n, d):
        """Resolve the open Codex threads from older heads (the worker pushed the fix; Codex
        is clean on the new head). The MinBot step runs it before hr-gate, whose row 3 counts
        every open Codex thread (tangentswarm #185). Returns the ids it resolved."""
        ids = addressed_threads(d)
        if not ids:
            return []
        if self.dry:
            self.out(f"#{n} would resolve {len(ids)} addressed Codex thread(s) from an older head")
            return []
        done = []
        for tid in ids:
            try:
                self.g['gql']('mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}',
                              id=tid)
                done.append(tid)
            except Exception as e:
                self.out(f"#{n} thread {tid} not resolved: {type(e).__name__}: {str(e)[:120]}")
        self.out(f"#{n} resolved {len(done)} addressed Codex thread(s) from an older head")
        return done

    def tell_startup(self, p):
        """tangentswarm #163: GitHub could not start the checks on p's head. Tell Michal once
        per repo, PR and head (startupfail.tell_once); a dry run only says so."""
        from . import startupfail
        repo, n, head = p.get('repo') or REPO, p['number'], p['head']
        if self.dry:
            return self.out(f"#{n}: would tell Michal that GitHub could not start the checks on {head[:8]}")
        try:
            failed = startupfail.failed_to_start(startupfail.head_runs(head, repo), head)
            self.out(f"#{n}: {startupfail.tell_once(repo, n, head, failed)}")
        except Exception as e:
            self.out(f"#{n}: startup-failure notice not sent: {type(e).__name__}: {str(e)[:160]}")

    def note_failed(self, n, d, resolved=(), extra=None):
        """tangentswarm #185: record the PR state of a failed MinBot check of Auto Review PR n
        (d a codex_details read; the threads this run resolved count as resolved), so the
        cascade retries it once that state changes. d None: the check passed; drop the record.
        A dry run records nothing."""
        if self.dry:
            return
        try:
            save_failed(n, None if d is None else dict(minbot_state(d, resolved), **(extra or {})))
        except OSError as e:
            self.out(f"#{n} failed MinBot check not recorded: {e}")

    def superseded(self, p, d, col):
        """tangentswarm #174: an empty PR goes to Needs Input with the close-as-superseded
        question. A failure is said, never fatal."""
        try:
            superseded_to_needs_input(self.g, p['number'], p['item'], col, p['head'],
                                      base=d.get('baseRefName') or 'main', dry=self.dry, out=self.out)
        except Exception as e:
            self.out(f"#{p['number']}: not moved to Needs Input ({EMPTY_WHY}): {type(e).__name__}: {str(e)[:160]}")

    def ci_check_comment(self, p, why):
        """Post the "MinBot check" comment once per head when a job failed (#30 mockup), or
        when the PR carries another open PR's commits (tangentswarm #174: the comment names
        the PR that has to land first)."""
        from . import tick
        if not why.startswith(('CI is not green', 'it carries commits')):
            return
        state = tick.State(tick.STATE_DIR / 'state.json')
        key = f"minbot-check:{p['number']}@{p['head']}"
        if state.done(key):
            return
        self.minbot('evidence', p['number'], '--repo', REPO, '--title', 'MinBot check', '--commit', p['head'],
                    '--body', check_text(p['head'], why))
        if not self.dry:
            state.mark(key)

    def apply_pass(self, p, d=None):
        """The card to Ready. No pass comment (tangentswarm #154): hr-gate condition 4 runs
        minbot_check on the head itself, so nothing waits on a comment. tangentswarm #211: with
        the Staging place on, the card stays in Auto Review and waits for the place on this head."""
        n, head = p['number'], p['head']
        from . import stagingplace
        if stagingplace.enabled():
            if not self.dry:
                stagingplace.note_waiting(n, head)
            self.out(f"{'would ' if self.dry else ''}MinBot-pass #{n} at {head[:8]}: waits in Auto Review "
                     "for the Staging place")
            return
        if not self.dry:
            board.move_card(self.g, p['item'], board.READY, n=n, frm=board.AUTO_REVIEW)
            from . import moves
            moves.log_move(n, 'Auto Review', 'Ready', head, note='swarm-advance MinBot pass')
        self.out(f"{'would ' if self.dry else ''}MinBot-pass #{n} at {head[:8]}: Auto Review -> Ready")
        if not self.dry:
            from . import readywake  # tangentswarm #208: a backup of the webhook's wake (once per head)
            self.out(readywake.wake(board.DEFAULT.number, REPO, n, head))
        self.shots_on_ready(n, head)

    def shots_on_ready(self, n, head):
        """Michal 2026-11-15 2:23 AM ET (#519): a UI PR that reaches Ready with no screenshot
        gets the screenshot job now (its worker is woken or resumed), not a demote 90 min
        later. api-only and docs-only PRs need none (gatechecks.needs_screenshots)."""
        from . import flow, gatechecks
        try:
            full = self.g['fetch'](n)
            paths = [f.get('path') or '' for f in ((full.get('files') or {}).get('nodes') or [])]
            body = full.get('body') or ''
        except Exception as e:
            self.out(f"#{n} screenshot check skipped: {type(e).__name__}: {str(e)[:120]}")
            return
        if not gatechecks.needs_screenshots(paths, body) or gatechecks.image_urls(body):
            return
        f = flow.Flow(dry_run=self.dry, out=lambda line: None, g=self.g)
        f.screenshot_job(n, head, full)
        for line in f.did + f.notes:
            self.out(line)

    # the step ----------------------------------------------------------------
    def step(self):
        from .promoted import read_columns
        cols = read_columns(self.g['gql'])
        for fn in (self.promote, self.pull, self.minbot_pass):
            if fn(cols):
                return 0
        self.out('nothing to do: ' + '; '.join(self.why))
        return 0


class Cascade(Advance):
    """swarm-advance --cascade: the whole just-in-time cascade in one serial run.

      1. promote   the fast path moves each gated Staging PR on, by its label (tangentswarm
                   #210): human-review to Human Review (no cap), else Ready.
      2. fill      Staging stocking (Michal 2026-11-15; before: 2026-11-14 7:16 PM ET).
                   (A) Each pull in flight gets ONE served check, never a wait: when its
                   priority staging site serves it, a pre-merged Ready PR moves into Staging
                   with no gate re-run (tangentswarm #136: Flow.stage; an older pull record
                   still gets hr-gate --apply). The serial lock is never held for a redeploy,
                   so a promote never waits on one. Each push to work starts the ptw deploy
                   at once (tangentswarm.stagingdeploy), and the swarm-promoted daemon queues
                   the next cascade within a second of a staging .deploy-sha change. (B) Every pass pre-merges the top
                   Ready PRs onto future main (main + Human Review + Staging heads, in
                   that order) on its one preview branch <branch>-premerge (Flow.premerge,
                   tangentswarm #65; #172: each rebuild resets that same branch): a
                   clean one gets the label merge-ready; a real conflict gets pre-merging
                   and a worker resolves it on the preview branch only (never on the PR branch).
                   tangentswarm #111: only the TOP Ready PR (not in a pull) is
                   pre-merged and checked against main; the rest of Ready is never re-checked.
                   A pre-merge whose queue ahead only lost PRs that merged into main as
                   their heads is kept as is (Flow.assumed: no probe, no write).
                   (C) While fill.plan (tangentswarm #144, the one fill routine) says the
                   board needs pulls (Staging short of FLOOR: default 2; --floor, SWARM_STAGING_FLOOR or
                   SWARM_STAGING_TARGET; less the pulls in flight), the
                   Ready PRs are pulled in strict pick order, up to the target, as their
                   preview tips in ONE work push (Flow.pull_batch), so one redeploy covers all
                   of them. The first PR that is not merge-ready stops the pull: nothing
                   behind it is pulled, and nothing is pulled past the target, also for
                   fast-track. The promote ran first in the pass, so a promote frees a slot
                   and the next pull starts in the same pass (Michal
                   2026-11-14 8:43 PM). Each move goes to the move log (tangentswarm.moves).
      auto review  (tangentswarm #102) an Auto Review PR held by an open Codex thread on its
                   head or a conflict with main goes back to rework (back_to_rework).
                   (tangentswarm #185) an Auto Review PR whose last MinBot check failed gets
                   the check again once it changed (retry_minbot).
      park         (tangentswarm.slots) the Claude of each PR in Ready exits; its tmux
                   window, branch and worktree stay, and its session id is kept so that
                   swarm-revive PR FEEDBACK can resume it in a rework slot. Then the queued
                   revives run while a rework slot is free (slots.run_queued).
      sweep        (tangentswarm #250, tangentswarm.sweep) on every board: a draft with no
                   pre-check, or an In Progress card, with no live or parked worker and
                   idle for sweep.IDLE_HOURS (2) gets a worker. At most every sweep.EVERY s.
      3. signal    (tangentswarm.slots) fewer than NEW_SLOTS new-work Claudes run and Active
                   issues without a PR exist: print one START_CLAUDE line for swarmbot that
                   names the issues to start, in Ready order.
    """

    def __init__(self, g=None, dry_run=False, out=print, sleep=time.sleep, clock=time.monotonic, **kw):
        super().__init__(g=g, dry_run=dry_run, out=out, **kw)
        from . import flow
        self.sleep, self.clock = sleep, clock
        self.f = flow.Flow(dry_run=dry_run, out=lambda line: None, g=self.g)
        self.f.tool_timeout = STEP_TIMEOUT
        self.f.stale_ok = True  # tangentswarm #136: promote and fill never wait on a board read
        self._seen = [0, 0]
        # one deadline per PROCESS (watchdog sets it): a rerun pass must not start a fresh budget
        self.deadline = DEADLINE if DEADLINE is not None and clock is time.monotonic else self.clock() + BUDGET

    def flush(self):
        """Print the Flow lines (did/would, then notes) not printed yet."""
        for i, (tag, lines) in enumerate((('pull: ', self.f.did), ('note: ', self.f.notes))):
            for line in lines[self._seen[i]:]:
                self.out(tag + line)
            self._seen[i] = len(lines)

    # -- served check -----------------------------------------------------------
    def touches_served(self, n):
        """True if PR n changes served files (web/, app/, api/): every staging site serves them."""
        from . import gatechecks
        full = self.g['fetch'](n)
        return any(gatechecks.SERVED_RE.search(f.get('path') or '')
                   for f in ((full.get('files') or {}).get('nodes') or []))

    def lagging(self, d):
        return lagging(self.g, d)

    # -- the pulls in flight: one check, never a wait (Michal 2026-11-15) ---------------------
    def gate_pulls(self, prs, scratch, only=None):
        """ONE served check for each pull in flight, no wait: the serial lock is never held for
        a redeploy, so a promote never waits on one (Human Review sat empty about 15 min twice on
        2026-11-14 while pulls of #495 and #514 waited on a PTW redeploy). A pull whose head
        the priority staging site serves moves on: a pre-merged Ready PR goes to Staging with
        no gate re-run (Flow.stage, tangentswarm #136); an older pull record gets hr-gate
        --apply. The push to work starts the ptw deploy at once (tangentswarm.stagingdeploy;
        the timer is the backup), and swarm-promoted queues the next cascade within a second
        of a staging .deploy-sha change (Promoter.deploy_watch). A pull not served after REDEPLOY_LATE s
        prints REDEPLOY_LATE. Returns the PRs whose pull ended (moved or failed)."""
        from . import flow
        ended = []
        for d in flow.load_pulls():
            n, head = d['pr'], d['head']
            if only is not None and n not in only:
                continue
            if self.touches_served(n):
                lag = self.lagging(d)
                if lag:
                    age = int(max(0, time.time() - float(d.get('started') or 0)))
                    sites = '; '.join(f"{h} ({x[:8] if x else (e or 'empty')[:60]})" for _, h, x, e in lag)
                    if age < REDEPLOY_LATE:  # a normal redeploy (2 to 4 min): no warning
                        self.out(f"waiting: #{n} {head[:8]} not served yet by {sites}; pulled {_age(age)} ago; "
                                 "no wait: a .deploy-sha change queues the next cascade")
                    else:
                        logs = deploy_logs()
                        see = [logs[k] for k, *_ in lag if k in logs]
                        self.out(f"REDEPLOY_LATE: #{n} {head[:8]} (work {str(d.get('work'))[:8]}) is not served "
                                 f"by {sites} {_age(age)} after the work merge"
                                 + (f"; see {', '.join(see)}" if see else ''))
                    continue
                self.out(f"served: the priority staging site serves #{n} {head[:8]} (the others roll out in the background)")
            before = len(self.f.did)
            self.out(f"stage: #{n} {head[:8]} is pre-merged: Ready -> Staging, no gate re-run (tangentswarm #136)"
                     if d.get('pre_merged') else f"gate: hr-gate on #{n} {head[:8]} (timeout {STEP_TIMEOUT}s)")
            self.f.advance(d, prs, scratch, served=True)  # the served check above (tangentswarm #136)
            self.flush()
            if (len(self.f.did) > before) if self.dry else n not in flow.pulled_prs():
                ended.append(n)
        return ended

    def _staged(self, cols, nums):
        """Dry run: count the PRs a gate would move from Ready into Staging (fill.landing:
        always Staging, tangentswarm #210)."""
        done = [q for q in cols.get(board.READY, []) if q['number'] in nums]
        return dict(cols, **{board.READY: [q for q in cols.get(board.READY, []) if q not in done],
                             board.STAGING: cols.get(board.STAGING, []) + done})

    # -- 2. fill ------------------------------------------------------------------
    def fill(self):
        """Staging stocking (Michal 2026-11-15). (A) gate the pulls in flight that staging
        serves (no wait). (C) While Staging + pulls in flight < FLOOR (the WIP target,
        default 2), pull Ready PRs in strict pick order, up to the target, in ONE work push,
        so one redeploy covers them; the first one that is not merge-ready stops the pull
        (no queue-jumping, never past the target, also for fast-track). (B) Then pre-merge
        the top Ready PRs onto future main (Flow.premerge, every pass; tangentswarm #65), on
        the queue with this pass's pulls in it (tangentswarm #69). The promote ran
        first in this pass, so a promote frees a slot and the next pull starts in the same
        pass; the pull's redeploy never holds the lock."""
        from . import fill, flow
        prs, cols = self.columns()
        cols = self.main_check(cols)
        if self.dry and self.moved:  # the promote step only said "would move" (by label, #210)
            up = [p for p in cols.get(board.STAGING, []) if p['number'] in self.moved]
            cols[board.STAGING] = [p for p in cols.get(board.STAGING, []) if p not in up]
            for p in up:
                cols.setdefault(boards.review_route(self.g['gql'], p, REPO), []).append(p)
        with self.g['ScratchRepo']() as scratch:
            ended = self.gate_pulls(prs, scratch) if flow.load_pulls() else []
            if ended and self.dry:
                gated = [n for n in ended if any(f"#{n} hr-gate --apply" in line or f"#{n} Ready -> " in line
                                                 for line in self.f.did)]
                cols = self._staged(cols, gated)
            elif ended:
                prs, cols = self.columns()
            st = cols.get(board.STAGING, [])
            pulls = flow.load_pulls()
            flying = ({d['pr'] for d in pulls} - (set(ended) if self.dry else set())
                      - {p['number'] for p in st})
            # tangentswarm #149: a pull that waits only on its worker's PR body job holds no slot
            held = {d['pr'] for d in pulls if flow.body_blocked(d)} & flying
            fl = f" + {len(flying - held)} in flight ({', '.join('#' + str(n) for n in sorted(flying - held))})" \
                if flying - held else ''
            if held:
                fl += f" ({', '.join('#' + str(n) for n in sorted(held))} waits on its PR body: not counted)"
            staged = fill.staged_by_log(cols, self.g)  # tangentswarm #210: on staging already
            ready = [p for p in cols.get(board.READY, []) if not p.get('draft') and p['number'] not in flying | staged]
            if getattr(self, 'waiting', None):  # tangentswarm #144, #146: the top PR is fixed in place
                self.out(f"fill: #{self.waiting} (the top Ready PR) is fixed in place (pre-merging): the fill "
                         "waits; nothing behind it is pulled or pre-merged in this pass")
                self.pulled = getattr(self, 'pulled', [])
                return cols
            cols = self._fill_pull(prs, cols, scratch, st, fl, ready, flying - held)
            # tangentswarm #65 (Michal 2026-11-16 3:22 PM ET): every pass keeps the top Ready
            # PRs pre-merged onto future main, so a freed Staging slot refills at once.
            # tangentswarm #69: AFTER the pull, so the pre-merge uses the queue with the pulled
            # PRs in it, never the queue from before the pull (a preview tip that is stale at once).
            try:
                self.f.premerge(cols, scratch)
            finally:
                self.flush()
        return cols

    def _fill_pull(self, prs, cols, scratch, st, fl, ready, flying):
        """(C) of fill: the pull. tangentswarm #144: the one fill routine (fill.plan) sets the
        room: the Staging gap, less the
        pulls in flight. A pulled PR lands in Staging (fill.landing, tangentswarm #210: never
        straight into Human Review). Fixed WIP: never past the target, also for a fast-track
        PR (it goes first in the order). Returns the columns after it."""
        from . import fill
        pl = fill.plan(cols, flying, staging_target=FLOOR)
        if not pl.pull:
            self.out(f"fill: Staging {len(st)}{fl}, target {FLOOR}: no pull needed")
            return cols
        if not ready:
            self.out(f"fill: Staging {len(st)}{fl}, Ready 0: Ready is empty")
            return cols
        pick, room = dict(cols, **{board.READY: ready}), pl.pull
        batch = self.f.pull_batch(prs, pick, scratch, room)
        self.flush()
        if not batch:
            self.out(f"fill: Staging {len(st)}{fl}: the next Ready PR is not merge-ready; nothing is pulled "
                     "past it (strict order)")
            return cols
        nums = [p['number'] for p in batch]
        getattr(self, 'pulled', []).extend(nums)
        ft = ' (fast-track)' if any(board.item_fast_track(p, board.active_fast_track()) for p in batch) else ''
        self.out(f"fill: {', '.join('#' + str(n) for n in nums)} pulled in one work merge{ft}: "
                 f"Staging {len(st)}{fl} + {len(batch)}, target {FLOOR}")
        if self.dry:  # nothing was pushed: show the rest of the chain, then count them in Staging
            work = getattr(self.f, 'last_work', None)
            served = [p for p in batch if self.touches_served(p['number'])]
            if served:
                p = served[0]
                lag = self.lagging(dict(pr=p['number'], head=p['head'], work=work))
                self.out("would gate each one when its priority staging site serves the batch (no wait; the "
                         "daemon queues a cascade on a .deploy-sha change)"
                         + (f" (now lagging: {', '.join(h for _, h, _, _ in lag)})" if lag else ''))
            for p in batch:
                self.out(f"would run hr-gate --apply {p['number']} (Ready -> Staging when it passes)")
            return dict(cols, **{board.READY: [q for q in cols.get(board.READY, []) if q not in batch],
                                 board.STAGING: st + batch})
        # one check now, no wait (a PR without served files is gated at once)
        if self.gate_pulls(prs, scratch, only=set(nums)):
            prs, cols = self.columns()
        return cols

    # -- the top Ready PR: checked against main, fixed in place (tangentswarm #144, #146) ---------
    def copy_fast_track(self):
        """tangentswarm #155: every pass fixes fast-track drift. A PR whose closing issue has a
        fast-track label that the PR lacks (also a label added to the issue after the PR was
        opened) gets it. The board snapshot only finds the PRs; swarm-label-sync reads each one
        again live and adds only the fast-track label that is still missing, so a label taken off the issue since
        the snapshot is not copied. A failed write records nothing: the next pass sees the
        same drift and tries again. Returns the PR numbers it found."""
        from . import labels
        drift = sorted(n for n, p in (getattr(self, 'prs', None) or {}).items()
                       if p.get('state', 'OPEN') == 'OPEN'
                       and labels.missing_fast_track(p.get('own_labels'), p.get('close_labels')))
        if not drift:
            return []
        try:
            labels.Sync(apply=not self.dry, out=lambda line: self.out('fast-track: ' + line),
                        repo=REPO, only=board.is_fast_track).main(drift)  # the board snapshot's repo
        except (RuntimeError, OSError, ValueError, KeyError) as e:
            self.out(f"fast-track: label copy to {', '.join('#' + str(n) for n in drift)} failed: "
                     f"{str(e)[:200]}; the next pass tries again")
        return drift

    def main_check(self, cols):
        """(1) The TOP Ready PR only (fill.top: the shared pick order, not in a pull) against
        origin/main with git merge-tree (local, kept per SHA pair: no GraphQL). tangentswarm #146
        (Michal 2026-11-18 2:18 PM ET: "it shouldn't be fixed in by moving it back to in
        progress. It should just be fixed in place."): a conflict keeps the card in Ready with
        the label pre-merging, and its worker gets the fix relay (Flow.fix_in_place). The fill
        WAITS on it (self.waiting): no pull and no pre-merge, never a skip to the second Ready
        PR (Michal 2026-11-18 2:09 PM ET: "we should just do the first ticket. In ready.").
        A new head pushed for the fix stays in Ready (swarm-webhook handoff) and must be Codex
        clean before it moves on (Flow.fixed_head). Nothing else in Ready is checked (tangentswarm
        #111). tangentswarm #207: when its worker is stuck (stuck.check), Flow.fix_in_place moves
        the card to In Progress and the fill does not wait. Returns cols (the top PR stays in
        Ready, or goes to In Progress when its worker is stuck)."""
        from . import fill, flow
        self.waiting = None
        fixes = flow.load_fixes()
        elsewhere = {q['number'] for c, qs in cols.items() if c != board.READY for q in qs}
        for k in [k for k in fixes if k.isdigit() and int(k) in elsewhere and not self.dry]:
            flow.drop_fix(int(k))  # it left Ready (a Codex finding, a merge): no fix in place now
        p = fill.top(cols, {d['pr'] for d in flow.load_pulls()}, fill.staged_by_log(cols, self.g))
        if p is None:
            return cols
        n = p['number']
        why = self.f.fixed_head(p)  # tangentswarm #146: a fix head waits for Codex
        if why:
            self.waiting = n
            self.out(f"main check: #{n} {why}: the fill waits")
            return cols
        with self.g['ScratchRepo']() as scratch:
            scratch.ensure_main()
            main = self.f.sha_of(scratch, scratch.main)
            scratch.ensure(p['head'])
            clean = self.f.clean(scratch, main, p['head'])
            files = [] if clean else self.f.files(scratch, main, p['head'])
        self.f.cmap.save()
        if clean:
            if not self.dry and flow.clear_main_conflict(n, p['head']):  # tangentswarm #153: the conflict is gone
                self.out(f"main check: #{n} head {p['head'][:8]} merges with origin/main now: no conflict with "
                         "main is on record")
            return cols
        self.out(f"NEEDS_FIX #{n} {' '.join(files) or '(files unknown)'}")
        self.f.fix_in_place(p, 'conflict', f"it conflicts with main in {', '.join(files) or 'files unknown'}", files)
        self.flush()
        if n in getattr(self.f, 'stuck', ()):  # tangentswarm #207: its worker is stuck: the card went to In Progress
            self.out(f"main check: #{n} conflicts with origin/main and its worker is stuck: the card went to "
                     "In Progress; the fill does not wait on it")
            return dict(cols, **{board.READY: [q for q in cols.get(board.READY, []) if q['number'] != n],
                                 board.IN_PROGRESS: cols.get(board.IN_PROGRESS, []) + [p]})
        self.waiting = n
        self.out(f"main check: #{n} conflicts with origin/main: it stays in Ready (pre-merging) and its worker "
                 "fixes it in place; the fill waits (no PR further down Ready is checked or pulled)")
        return cols

    def unblock(self, cols, pulled):
        """(2) Human Review or Staging is empty and no Ready PR could be pulled: never end
        quietly. tangentswarm #65 (Michal 2026-11-16 3:22 PM ET): strict order, so the line
        names the NEXT Ready PR in the pick order and its pre-merge state; its conflict is
        resolved by its worker on its <branch>-premerge (Flow.premerge), never on its own branch. A
        conflict with origin/main itself is fixed in place (main_check)."""
        from . import fill, flow, promoted
        hr, st = cols.get(board.HUMAN_REVIEW, []), cols.get(board.STAGING, [])
        staged = fill.staged_by_log(cols, self.g)  # tangentswarm #210: on staging already
        ready = [p for p in cols.get(board.READY, []) if not p.get('draft') and p['number'] not in staged]
        need = fill.plan(cols, staging_target=FLOOR).pull
        if pulled or flow.load_pulls() or not need:  # tangentswarm #144: no pull was wanted
            return
        if getattr(self, 'waiting', None):  # tangentswarm #146: the fill waits on the top PR's fix (said)
            return
        if not ready:
            self.out(f"STALLED: Human Review {len(hr)}, Staging {len(st)}, Ready empty: new work must reach Ready")
            return
        p = flow.ready_order(ready)[0]
        rec = flow.load_premerge().get(str(p['number'])) or {}
        if rec.get('head') != p.get('head'):
            how = 'not pre-merged yet'
        elif rec.get('status') == 'ready':
            how = f"merge-ready on {rec.get('vbranch')}; its pull did not go through (see the notes above)"
        else:
            how = (f"pre-merging: its worker resolves the conflict on {rec.get('vbranch')}"
                   + ('' if str(rec.get('relayed') or '').startswith(str(rec.get('vbranch'))) else ' (no worker has the relay yet)'))
        self.out(f"STALLED: Human Review {len(hr)}, Staging {len(st)}, no Ready PR was pulled; "
                 f"next in order #{p['number']}: {how}")

    def stall(self, cols):
        """tangentswarm #146 (Michal 2026-11-18 2:17 PM ET: "you need to tell me right away,
        explain what's happening that is preventing the flow"): Staging is short of its target
        (FLOOR), Ready holds a PR that is not on staging yet, and no pull in flight fills the
        gap. One plain-English notice through the stall webhook (tangentswarm.stall) names
        the blocked PR and why, once per stall. tangentswarm #210: Human Review has no target,
        so its count is never a stall. Returns the notice text, or None."""
        from . import fill, flow, stall
        st = cols.get(board.STAGING, [])
        on_board = {q['number'] for q in st}
        flying = {d['pr'] for d in flow.load_pulls()} - on_board
        if self.dry:
            flying |= set(getattr(self, 'pulled', []) or []) - on_board
        top = fill.top(cols, flying, fill.staged_by_log(cols, self.g))
        if len(st) + len(flying) >= FLOOR or top is None:
            if not self.dry:
                stall.clear()
            return None
        n = top['number']
        why = self.f.blocked.get(n) or 'it is not merge-ready yet (see the cascade log)'
        why = self.tip_stall(n, why)
        if why is None:
            return None
        text = (f"The flow into Staging is stalled: Staging has {len(st)} of {FLOOR}"
                + (f", {len(flying)} on the way" if flying else '') + '. '
                + f"#{n} (the top Ready PR) blocks it: {why}.")
        key = stall.key(n, top.get('head'), why)
        if self.dry:
            self.out(f"STALL_NOTICE (would send): {text}")
            return text
        self.out(f"STALL_NOTICE: {text} ({stall.notify(text, key, pr=n)})")
        return text

    def tip_stall(self, n, why):
        """tangentswarm #260 (platform #813 and #736, 2026-12-07 12:33 and 12:38 PM ET): the
        notice said "CI is still running" 8 s after the tests on the -vN tip started, from the
        reason read earlier in the pass, while the PR head's own CI was green. When top Ready PR
        n only waits for its tip tests, read them again now (Flow.tip_ci_now). Returns None
        (no notice) when they pass now, or when they still run and started less than
        TIP_CI_GRACE s ago: tests that run are a wait, not a stall. Else the reason for the
        notice, from the fresh read; it names the -vN tip, so it is not read as the PR head."""
        w = self.f.tip_ci_now(n)
        if w is None:
            return why
        tip = f"{w['vn']} {w['tip'][:8]}"
        if w['why'] is None:
            self.out(f"STALL_CHECK: #{n}: its tests on {tip} pass now: no stall; the next pass moves it up")
            return None
        if not w['why'].startswith(CI_RUNNING):
            if w['why'].startswith('CI is not green: '):
                return f"its tests fail after the update onto main ({tip}): {w['why'][len('CI is not green: '):]}"
            return w['why']
        age = None if w['since'] is None else max(0, self.f.now() - float(w['since']))
        if age is not None and age < TIP_CI_GRACE:
            self.out(f"STALL_CHECK: #{n}: its tests on {tip} started {int(age // 60)} min ago and still run "
                     f"({w['why']}): a wait, not a stall")
            return None
        ran = f" for {int(age // 60)} min" if age is not None else ''
        return (f"it is being updated onto main; its tests on {tip} (its update onto main, not the PR head) "
                f"still run{ran} ({w['why']})")

    def columns(self):
        """Flow.columns, and keep the PRs for the park and signal steps."""
        self.prs, cols = self.f.columns()
        return self.prs, cols

    # -- Auto Review: back to rework (tangentswarm #102) -----------------------------
    def auto_review(self, cols):
        """Each Auto Review PR that stays only because of an open Codex thread on its head or
        a conflict with main goes back to rework (Advance.back_to_rework). Each other one whose
        last MinBot check failed gets the check again when it changed since (retry_minbot,
        tangentswarm #185). One GraphQL read for all of them. A failure here never stops the
        cascade."""
        ar = cols.get(board.AUTO_REVIEW, [])
        if not ar:
            return
        try:
            owner, name = REPO.split('/')
            parts = ' '.join(f'p{p["number"]}: pullRequest(number:{int(p["number"])}){{{CODEX_FIELDS}}}' for p in ar)
            data = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}')['repository']
            details = {int(k[1:]): v for k, v in data.items() if v}
            failed = load_failed()
            prs = self.open_prs_once()  # tangentswarm #174: one read per cascade, only if a PR waits
            for p in ar:
                d = details.get(p['number']) or {}
                if d.get('state', 'OPEN') != 'OPEN' or d.get('headRefOid') != p.get('head') \
                        or d.get('isDraft') or open_question(d):
                    continue
                if self.back_to_rework(p, d):
                    continue
                self.retry_minbot(p, d, failed.get(str(p['number'])), prs=prs)
        except Exception as e:
            self.out(f"auto review: skipped: {type(e).__name__}: {str(e)[:200]}")

    def revive_queue(self):
        """tangentswarm #102: the revives held for a rework slot run once a slot is free."""
        from . import slots
        try:
            slots.run_queued(out=self.out, prs=getattr(self, 'prs', None), dry=self.dry)
        except Exception as e:
            self.out(f"revive queue: skipped: {type(e).__name__}: {str(e)[:200]}")

    def sweep(self):
        """tangentswarm #250: the idle sweep of every board (tangentswarm.sweep): a draft with
        no pre-check, or an In Progress card, with no live or parked worker and idle for
        sweep.IDLE_HOURS, gets a worker. At most once every sweep.EVERY s. Never stops the
        cascade."""
        from . import sweep
        try:
            sweep.run(self.g['gql'], dry=self.dry, out=self.out)
        except Exception as e:
            self.out(f"sweep: skipped: {type(e).__name__}: {str(e)[:200]}")

    # -- park --------------------------------------------------------------------
    def park(self, cols):
        """(a) Michal 2026-11-14 8:43 PM ET: the Claude of a PR in Ready exits (its window,
        branch and worktree stay; its session id is kept for swarm-revive)."""
        from . import slots
        try:
            slots.park_ready(getattr(self, 'prs', None) or {}, cols, dry=self.dry, out=self.out)
        except Exception as e:  # parking must not stop the signal step
            self.out(f"park: skipped: {type(e).__name__}: {str(e)[:200]}")
        try:  # Michal 2026-11-15 4:40 AM ET: idle non-PR workers too (/exit, the window stays)
            slots.park_idle_others(dry=self.dry, out=self.out)
        except Exception as e:
            self.out(f"park: idle workers skipped: {type(e).__name__}: {str(e)[:200]}")

    # -- 3. signal ----------------------------------------------------------------
    def signal(self, cols):
        """(c) Michal 2026-11-14 8:43 PM ET: START_CLAUDE whenever fewer than slots.NEW_SLOTS
        new-work Claudes run and Backlog issues without a PR exist (slots.NEW_SLOTS_SHORT while
        Ready is short). The line names the issues to start, from slots.backlog_issues (Michal
        2026-11-15: never Parked, Triage or #377). A named issue is kept for
        slots.LAUNCH_GRACE s, so the next pass does not name it again before its PR exists."""
        from . import slots
        prs = getattr(self, 'prs', None) or {}
        ready = len([p for p in cols.get(board.READY, []) if not p.get('draft')])
        k = slots.kinds(slots.attach_prs(slots.running(), prs), slots.load())
        from . import boardcache
        snap = boardcache.snapshot(self.g['gql'])
        if not self.dry:
            dropped = slots.prune_named(slots.taken_issues(snap, prs))
            if dropped:
                self.out(f"signal: dropped stale named entries (no draft PR): "
                         f"{', '.join('#' + str(x) for x in dropped)}")
        st = slots.load()
        issues = slots.backlog_issues(snap, board.active_fast_track(), prs,
                                      named=st['named'], launching=st['launching'])
        # tangentswarm #44: capacity from live state (running Claudes, launch and start
        # requests in the spool, worker memory), never from reservations or held lists
        from . import spool
        live = slots.live_claudes()
        flying = [r for r in spool.in_flight(('launch',))]
        cap, why_none = slots.capacity()
        unstarted = st['unstarted']
        cap = self.retry_starts(unstarted, cap)  # launched PRs with no Claude first
        busy = len(k['new']) + len(unstarted) + len(flying)
        blocked, backlog = [], len(issues)
        room = slots.start_plan(busy, issues, ready, READY_TARGET)[0]
        from . import cursor_workers
        local = min(room, max(cap, 0))  # the issues the tcode slots can take now
        cloud_need = min(room - local, len(cursor_workers.cloud_picks(issues, st))) if room > local else 0
        if local or cloud_need:  # nothing can be picked: no read (the "no capacity" line stays true)
            # tangentswarm #189: an issue with an open blocker is not picked (cached reads, only
            # when a slot is free); the launch reads its blockers again before it makes anything.
            # Codex on PR #324: the scan stops once the picks are found: `local` unblocked issues
            # for the tcode slots, then the cloud-eligible ones the cloud picks may take.
            from . import blockers

            def enough(kept):
                return len(kept) >= local and \
                    sum(1 for i in kept[local:] if cursor_workers.eligible(i)[0]) >= cloud_need
            issues = blockers.unblocked(issues, lambda i: slots.REPO, out=blocked.append, enough=enough)
            for line in blocked:
                self.out(f"signal: {line}")
            blocked = [x for x in blocked if ' skipped: ' in x]
        n, target = slots.start_plan(busy, issues, ready, READY_TARGET)
        facts = (f"new={len(k['new'])}/{target} rework={len(k['rework'])}/{slots.REWORK_SLOTS} "
                 f"ready={ready}/{READY_TARGET} backlog_without_pr={backlog} "
                 + (f"blocked={len(blocked)} " if blocked else '')
                 + f"claudes={live}/{slots.MAX_CLAUDES} launching={len(flying)} "
                 f"unstarted={len(unstarted)}")
        want, n = n, min(n, cap)
        # tangentswarm #188: a fast-track issue that gets no tcode slot starts as a Cursor
        # cloud agent, when a key is set on this host (cursor_workers.cloud_picks)
        from . import cursor_workers
        # Codex on #195: look past the issues that need a local worker, then cap at the free slots
        cloud = cursor_workers.cloud_picks(issues[n:], st)[:want - n] if want > n else []
        if want and not n and not cloud:
            self.out(f"signal: {want} new-work slot(s) free, but no capacity: {why_none or 'cap used'} "
                     f"({facts})")
            return
        if n:
            pick = issues[:n]
            self.out(f"START_CLAUDE n={n} issues={','.join('#' + str(i['number']) for i in pick)} {facts} "
                     f"keys={';'.join(slots.key_text(i) for i in pick)}")
            self.launch(pick)
        if cloud:
            self.out(f"START_CURSOR n={len(cloud)} issues={','.join('#' + str(i['number']) for i in cloud)}: "
                     f"fast-track with no tcode slot ({why_none or 'cap used'}); {facts}")
            self.launch(cloud, cloud=True)
        if n or cloud:
            return
        if not issues:
            self.out(f"signal: no Backlog issue without a PR ({facts}): no START_CLAUDE")
        else:
            self.out(f"signal: the new-work slots are full ({facts}): no START_CLAUDE")

    def retry_starts(self, unstarted, cap):
        """Queue a worker start for each launched PR whose worktree has no Claude (in pick order,
        within the Claude cap; one queued start per PR at a time). Returns the cap left.
        tangentswarm #101: a conflicting PR with no worktree waits here in In Progress, so the
        order is the shared pick order (slots.wait_order), not the record age."""
        from . import launches, slots, spool
        reqs = spool.in_flight(('start', 'launch'))  # live: in the spool now
        flying = {int(r['pr']) for r in reqs if r.get('op') == 'start' and r.get('pr')}
        launching = {int(r['issue']) for r in reqs if r.get('op') == 'launch' and r.get('issue')}
        for pr, rec in slots.wait_order(unstarted, getattr(self, 'prs', None)):
            brief_only = bool(rec.get('brief_pane'))  # its Claude runs: only the brief line is sent
            cloud = bool(rec.get('cloud'))  # tangentswarm #188: a Cursor agent needs no tcode capacity
            if int(pr) in flying or int(rec.get('issue') or 0) in launching:
                continue  # its start or its launch runs (capacity() already counts it)
            # tangentswarm #151: look, do not assume: a Claude may already run in its worktree
            # (a resume made it); then the launcher sends it the brief and starts nothing
            live = not (brief_only or cloud) and rec.get('branch') and launches.claude_live(rec['branch'])
            if cap <= 0 and not (brief_only or cloud or live):  # Codex on PR #26: a brief retry needs no capacity
                continue
            what = 'brief line' if brief_only else 'cloud worker start' if cloud else 'brief' if live else 'worker start'
            if self.dry:
                self.out(f"start: would queue the {what} of #{pr} ({rec.get('branch')})")
            else:
                spool.submit('start', '', pr=int(pr), **({'cloud': True} if cloud else {}))
                why = ('' if brief_only or cloud else ': a Claude runs in the worktree; sending the brief' if live
                       else ': its worktree has no Claude')
                self.out(f"start: queued the {what} of #{pr} ({rec.get('branch')}){why}")
            cap -= 0 if brief_only or cloud or live else 1
        return cap

    def launch(self, pick, cloud=False):
        """MethBot 2026-11-15 3:35 AM ET: nothing consumed START_CLAUDE. Queue each named issue
        for tangentswarm.launcher (branch, draft PR "Fixes #N", brief, worker), which the
        swarm-promoted daemon runs outside the serial lock. The picker skips a queued issue
        until its launch ends; it counts as named only once its draft PR exists. cloud: the
        worker is a Cursor cloud agent (tangentswarm #188)."""
        from . import slots, spool
        if self.dry:
            for i in pick:
                self.out(f"launch: would queue #{i['number']} ({i['title'][:60]})" + (' as a cloud worker' if cloud else ''))
            return
        queued = []
        for i in pick:
            try:
                spool.submit('launch', '', issue=i['number'], title=i['title'], **({'cloud': True} if cloud else {}))
                queued.append(i['number'])
            except (OSError, ValueError) as e:
                self.out(f"launch: #{i['number']} NOT queued: {e}")
        if queued:
            slots.launch_mark(queued)
            self.out(f"launch: queued {', '.join('#' + str(x) for x in queued)} for swarm-promoted "
                     "(branch, draft PR, brief, worker)")

    def run(self):
        from .promoted import read_columns
        t0 = self.clock()
        os.environ[gqlmeter.PASS_ENV] = f"{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"  # hr-gate children log it too
        mark = dict(gqlmeter.TALLY)
        self.out(f"cascade: start{' (dry run)' if self.dry else ''}; budget {BUDGET}s; "
                 f"pass {os.environ[gqlmeter.PASS_ENV]}")
        lines, out, error = [], self.out, None

        def keep(line):
            lines.append(str(line))
            out(line)
        self.out = keep
        try:
            return self._run(t0)
        except Exception as e:
            error = f'{type(e).__name__}: {str(e)[:300]}'
            raise
        finally:
            self.out = out
            calls, pts = gqlmeter.since_mark(mark)
            self.out(f"graphql: {pts} points in {calls} queries in this process "
                     f"(remaining {gqlmeter.TALLY['remaining']}); per pass with hr-gate: "
                     f"python -m tangentswarm.gqlmeter --passes")
            if not self.dry:  # one events DB row per cascade pass (tangentswarm #32)
                from . import eventdb
                eventdb.log_event('cascade', source='cascade', actor=os.environ[gqlmeter.PASS_ENV],
                                  notes=[l for l in lines if not l.endswith('reading the board')][:80], error=error)

    def place(self):
        """tangentswarm #211: one pass of the Staging place (stagingplace.Place) in place of the
        promote and the fill. A failure here never stops the cascade."""
        from . import stagingplace
        from .promoted import read_columns
        self.out("place: reading the board")
        cols = read_columns(self.g['gql'])
        try:
            stagingplace.Place(self.g, self.f, dry_run=self.dry, out=self.out).run(cols, board.active_fast_track())
        except Exception as e:
            self.out(f"place: skipped: {type(e).__name__}: {str(e)[:200]}")
        return cols

    def _run(self, t0):
        from . import stagingplace
        from .promoted import read_columns
        if stagingplace.enabled():
            self.place()
            _, cols = self.columns()
            self.auto_review(cols)
            self.park(cols)
            self.revive_queue()
            self.flush()
            self.signal(cols)
            self.out(f"cascade: done in {int(self.clock() - t0)}s")
            return 0
        self.out("promote: reading the board")
        if not self.promote(read_columns(self.g['gql'])):  # the event-fed board cache (tangentswarm #116)
            self.out('promote: ' + self.why[-1])
        self.out("fill: reading the board")
        self.pulled = []
        cols = self.fill()
        self.copy_fast_track()
        self.unblock(cols, self.pulled)
        self.stall(cols)
        self.auto_review(cols)
        self.park(cols)
        self.revive_queue()  # after park: a parked worker may have freed a rework slot
        self.sweep()  # before signal: its platform starts go through the start retry there
        self.flush()
        self.signal(cols)
        self.out(f"cascade: done in {int(self.clock() - t0)}s")
        return 0


def hr_gate():
    """The live hr-gate namespace (its GraphQL, fetch, served_all, contains helpers)."""
    import runpy
    from .promoted import BIN
    # tangentswarm #205: hr-gate's own sh() kills and reaps the whole group on a timeout
    return proc.harden(runpy.run_path(str(BIN / 'hr-gate'), run_name='swarm_advance'))


def priority_host(n, gql=None):
    """tangentswarm #116: the host of PR n's priority staging site, picked by its milestones
    (and those of the issues it closes) in the board cache; else the configured default."""
    from . import boardcache, gatechecks
    titles = []
    try:
        if gql is not None:
            for _, c in boardcache.open_prs(boardcache.snapshot(gql, stale_ok=True)):
                if c.get('number') == n:
                    titles = boardcache.milestones(c)
    except Exception:
        titles = []
    try:
        return gatechecks.priority_host(titles)
    except Exception:
        return None


_PRIORITY = object()


def lagging(g, d, now=time.time, priority=_PRIORITY):
    """[(site key, host, static sha, err)] for each staging site that does not serve the
    pulled head yet. tangentswarm #116 (Michal 2026-11-17 11:14 AM ET): only the PR's
    PRIORITY site counts (priority_host; `priority` overrides it): the other sites roll out
    in the background and never hold the card. With no priority site among the sites, every
    site counts (platform #493). "Deployed" is the .deploy-sha EQUAL to the pull's work
    commit: file reads only. After DEPLOY_FALLBACK s it falls back to "the .deploy-sha
    contains the head" (git), for a site that already serves a newer work commit."""
    sites = g['served_all']()
    if priority is _PRIORITY:
        priority = priority_host(d.get('pr'), g.get('gql') if hasattr(g, 'get') else None)
    first = [x for x in sites if priority and x[1] == priority]
    sites = first or sites
    exact = [(k, host, sha, err) for k, host, sha, err in sites if not (sha and sha == d.get('work'))]
    if not exact or now() - float(d.get('started') or 0) < DEPLOY_FALLBACK:
        return exact
    if isinstance(g.get('_fetched'), list):
        g['_fetched'].clear()  # fetch work again: a served commit may be new
    return [(k, host, sha, err) for k, host, sha, err in exact if not (sha and g['contains'](d['head'], sha))]


def deploy_logs(env=os.environ):
    """{site key: deploy log path} from SWARM_DEPLOY_LOGS ("ptw=/path,work=/path"; set by the
    ~/bin wrapper, so no host path is in the repo). REDEPLOY_LATE names the log of each
    lagging site."""
    out = {}
    for part in (env.get('SWARM_DEPLOY_LOGS') or '').split(','):
        k, _, v = part.partition('=')
        if k.strip() and v.strip():
            out[k.strip()] = v.strip()
    return out


def _age(s):
    s = int(max(0, s))
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def queue_cascade(qdir=None):
    """Queue `swarm-advance --cascade --if-flagged` for the swarm-promoted daemon. A busy
    caller does this too: the lock holder may be hr-gate or pending-promote, which never
    read the rerun flag."""
    from .promoted import BIN
    try:
        gatelock.enqueue([str(BIN / 'swarm-advance'), '--cascade', '--if-flagged'],
                         by=f"pid {os.getpid()}", qdir=qdir)
        return 'queued for swarm-promoted'
    except (OSError, ValueError) as e:
        return f'NOT queued ({e})'


def flag_rerun(flag=None, by=''):
    flag = flag or RERUN
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(f"{by or 'pid ' + str(os.getpid())} {time.time():.0f}\n")


def run_locked(body, flag=None, lock=None, out=print, if_flagged=False, max_passes=None,
               env=os.environ, enqueue=queue_cascade):
    """Run body() under the serial lock until no rerun flag is left.

    A caller first writes the flag, then tries the lock. Busy: it exits 0 and the holder
    runs the cascade again. The holder removes the flag before each pass, so a flag
    written during a pass gives one more pass. After it releases the lock it looks again:
    a flag written between its last look and the release makes it take the lock again
    (busy then means a newer caller holds it and will see the flag)."""
    flag = flag or RERUN
    max_passes = MAX_PASSES if max_passes is None else max_passes
    if if_flagged:
        if not flag.exists():
            out('no rerun flag: nothing to do')
            return 0
    else:
        flag_rerun(flag)
    passes = 0
    while flag.exists():
        try:
            with gatelock.gate_lock('swarm-advance --cascade', lock=lock, env=env):
                while flag.exists():
                    if passes >= max_passes:
                        out(f"stopped after {passes} cascade passes; the rerun flag stays for the next run")
                        return 0
                    flag.unlink(missing_ok=True)
                    passes += 1
                    if passes > 1:
                        out(f"rerun flag found: cascade pass {passes}")
                    try:
                        body()
                    except BaseException as e:  # timeout, SIGTERM, error: keep the rerun; the with releases the lock
                        flag_rerun(flag, by='kept after ' + type(e).__name__)
                        if rate_limited(e):  # no busy retry: one rerun after the reset
                            out(f"stopped: GraphQL rate limit; it resets at {gqlmeter.when(getattr(e, 'reset', None))}; "
                                f"lock released, rerun flag kept; {schedule(e.reset)}")
                            return EXIT_RATELIMIT
                        out(f"stopped: {type(e).__name__}: {str(e)[:200]}; lock released, rerun flag kept")
                        if isinstance(e, CascadeTimeout):
                            return EXIT_TIMEOUT
                        raise
        except gatelock.Busy as e:
            out(f"busy: {e}; rerun flag set, the lock holder runs the cascade again; {enqueue()}")
            return 0
    return 0


EXIT_RATELIMIT = 75  # EX_TEMPFAIL: the rerun is scheduled
RERUN_UNIT = 'swarm-cascade-after-ratelimit'
RERUN_SLACK = 60  # seconds after the reset
# the PATH the swarm services set (deploy/swarm-api.service, swarm-webhook); tangentswarm #323
RERUN_PATH = '{h}/bin/ghshim:{h}/bin:/usr/local/bin:/usr/bin:/bin'


def rerun_env():
    """The environment of the rerun unit: pinned to flow-live like every other swarm unit
    (tangentswarm #323). The user manager does not pass this process's environment on."""
    from .unitcheck import live_path
    return {'PYTHONPATH': live_path(), 'PATH': RERUN_PATH.format(h=os.path.expanduser('~')),
            'SWARM_FLOW_LIVE': live_path()}


def rate_limited(e):
    return isinstance(e, Exception) and gqlmeter.limited(e)


def schedule(reset, run=subprocess.run, now=time.time):
    """One `swarm-advance --cascade --if-flagged` after the reset (systemd-run --on-active). A
    timer that is already waiting is kept: one rerun, not one per caller."""
    from .promoted import BIN
    delay = int(max(0, (reset or now() + 3600) - now())) + RERUN_SLACK
    try:
        if run(['systemctl', '--user', 'is-active', '--quiet', RERUN_UNIT + '.timer'],
               capture_output=True, timeout=30).returncode == 0:
            return f"a rerun is already scheduled ({RERUN_UNIT}.timer)"
        r = run(['systemd-run', '--user', '--collect', f'--unit={RERUN_UNIT}', f'--on-active={delay}s',
                 *(f'--setenv={k}={v}' for k, v in sorted(rerun_env().items())),
                 str(BIN / 'swarm-advance'), '--cascade', '--if-flagged'],
                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"rerun NOT scheduled ({e})"
    if r.returncode:
        return f"rerun NOT scheduled ({(r.stderr or r.stdout).strip()[:160]})"
    return f"one rerun scheduled in {delay}s ({RERUN_UNIT}.timer)"


class CascadeTimeout(Exception):
    """The run budget ran out (SIGALRM) or the caller stopped us (SIGTERM)."""


def watchdog(budget=None):
    """SIGALRM after the budget and SIGTERM both raise CascadeTimeout in the main thread, so
    run_locked keeps the rerun flag and the lock is released (subprocess.run kills its child)."""
    import signal

    def stop(signum, frame):
        raise CascadeTimeout('run budget used up' if signum == signal.SIGALRM else f'signal {signum}')
    global DEADLINE
    budget = BUDGET if budget is None else budget
    signal.signal(signal.SIGALRM, stop)
    signal.signal(signal.SIGTERM, stop)
    DEADLINE = time.monotonic() + budget
    signal.alarm(budget)


def queue_self(args=(), qdir=None):
    """Queue `swarm-advance [ARGS]` (the ~/bin wrapper) for the daemon. Returns a note."""
    from .promoted import BIN
    try:
        gatelock.enqueue([str(BIN / 'swarm-advance'), *args], by=f"pid {os.getpid()}", qdir=qdir)
        return 'queued for swarm-promoted'
    except (OSError, ValueError) as e:
        return f'NOT queued ({e})'


def _say(line):
    """A progress line: ET time stamp, printed at once, and kept in CASCADE_LOG (a caller that
    pipes us through tail sees nothing until we exit)."""
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo('America/New_York'))
    except Exception:
        now = datetime.now()
    line = f"{now.strftime('%H:%M:%S')} {line}"
    print(line, flush=True)
    try:
        CASCADE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(CASCADE_LOG, 'a') as f:
            f.write(f"{now.strftime('%Y-%m-%d')} {line}\n")
    except OSError:
        pass


def main(argv=None):
    global FLOOR
    ap = argparse.ArgumentParser(prog='swarm-advance', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--dry-run', action='store_true', help='print what it would do; change nothing')
    ap.add_argument('--cascade', action='store_true',
                    help='the whole cascade (promote, keep one ready PR in Staging, START_CLAUDE) under the lock')
    ap.add_argument('--if-flagged', action='store_true', help='--cascade: run only if the rerun flag is set')
    ap.add_argument('--minbot', type=int, metavar='N',
                    help='the MinBot check of one Auto Review PR, under the lock (the Stop hook)')
    ap.add_argument('--floor', type=int, help=f'--cascade: Staging floor (default {FLOOR}, env SWARM_STAGING_FLOOR)')
    ap.add_argument('--repo', help='--minbot: the PR\'s repository when it is not the platform repo (#45)')
    ap.add_argument('--promote-board', type=int, metavar='N',
                    help='a board without staging (Project 6, #45): Ready -> Human Review in pick order')
    ap.add_argument('--board-pass', action='store_true',
                    help='--promote-board: first the MinBot check of every Auto Review PR (the periodic pass)')
    a = ap.parse_args(argv)
    from . import eventdb
    eventdb.set_source('cascade')
    if a.floor is not None:
        FLOOR = a.floor
        os.environ['SWARM_STAGING_FLOOR'] = str(a.floor)  # the move log records it
    try:
        if (a.minbot and a.repo and a.repo != REPO) or a.promote_board:
            from . import boardflow
            lock = f"swarm-advance {'--minbot ' + str(a.minbot) + ' --repo ' + a.repo if a.minbot else '--promote-board ' + str(a.promote_board)}"
            if a.dry_run:
                return boardflow.main(a, Advance(dry_run=True))
            with gatelock.gate_lock(lock):
                return boardflow.main(a, Advance())
        if a.minbot:
            if a.dry_run:
                return Advance(dry_run=True).minbot_one(a.minbot)
            with gatelock.gate_lock(f'swarm-advance --minbot {a.minbot}'):
                return Advance().minbot_one(a.minbot)
        if a.cascade:
            watchdog()
            if a.dry_run:  # no lock, no flag: a dry run changes nothing
                return Cascade(dry_run=True, out=_say).run()
            return run_locked(lambda: Cascade(out=_say).run(), if_flagged=a.if_flagged, out=_say)
        if a.dry_run:
            return Advance(dry_run=True).step()
        with gatelock.gate_lock('swarm-advance'):
            return Advance().step()
    except gatelock.Busy as e:
        # No "busy, give up": the swarm-promoted daemon owns the queue and runs it under the lock.
        args = (['--minbot', str(a.minbot)] + (['--repo', a.repo] if a.repo else []) if a.minbot else []) + \
            (['--promote-board', str(a.promote_board)] if a.promote_board else []) + \
            (['--board-pass'] if a.board_pass else [])  # Codex on PR #47: keep them
        print(f"busy: {e}; " + queue_self(args))
        return gatelock.EXIT_BUSY
    except CascadeTimeout as e:  # a dry run (no lock, no flag)
        _say(f"stopped: {e}")
        return EXIT_TIMEOUT
    except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
        if rate_limited(e):  # a dry run or a plain step: no lock to keep, no rerun to schedule
            print(f"swarm-advance: GraphQL rate limit; it resets at {gqlmeter.when(getattr(e, 'reset', None))}; no retry",
                  file=sys.stderr)
            return EXIT_RATELIMIT
        print(f"swarm-advance error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
