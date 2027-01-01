"""swarm-advance: ONE step from the end of the line, then exit. No LLM in the path.

The swarmbot loop ran flow-status, then decided by hand which card to move. This does
the first useful step, nearest Human Review first:

  1. promote   a Merging PR passes the cheap check (tangentswarm #210: it moves on by its
               label, human-review to Human Review with no cap, else Ready)
               (tangentswarm.promoted fast path: gate pass at this head, open, not a
               draft, not stacked, no later human comment, staging serves the head,
               clean merge with main and each Human Review head): move it.
  2. pull      a pull is running, or Merging is short and Ready has a PR: the swarm-flow
               pull step (one work merge, then hr-gate --apply on the pulled head, which
               checks the image URLs and the static .deploy-sha) or its advance.
  3. minbot    an Auto Review PR passes minbot_check (tangentswarm #154: the head Codex
               reviewed, not a draft, no open question for Michal, no conflict with main,
               no open Codex thread on the head, Codex clean on it, every CI job green)
               and hr-gate rows 1, 2, 3 and 5: the card stays in Auto Review and waits for
               its Merging turn (the Merging place, tangentswarm #211, #381). hr-gate condition 4
               runs the same minbot_check on the head itself, so no pass comment is posted
               and nothing waits on one. An Auto Review PR that stays only because of an
               open Codex thread on its head or a conflict with main goes back to rework
               (tangentswarm #102): draft, In Progress, and its Claude revived with the
               finding (or queued until a rework slot frees).

Nothing to do: exit 0 with one summary line.

    swarm-advance [--dry-run]
Exit 0 = a step ran or nothing to do, 75 = busy (queued: the swarm-promoted daemon runs it
under the lock) or a GraphQL rate limit (queued again, due after the reset: tangentswarm
#411), 2 = error.

    swarm-advance --cascade [--dry-run]
The merge or reject event runs this: the whole just-in-time cascade (see Cascade) in one
serial run under ~/.cache/swarm-serial.lock. A caller that finds the lock busy writes the
rerun flag (~/.cache/swarm-serial.rerun), queues `swarm-advance --cascade --if-flagged` for
the daemon, and exits 0. The holder runs the cascade again until no flag is left, then
releases the lock. Lines for swarmbot: START_CLAUDE n=K issues=#A,#B ..., NEEDS_REWORK and RELAY.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import board, codexsummary, gatelock, gqlmeter, localcfg, nocode, proc, readyreview, samerounds, settledq, stacked
from .runners import TEST_RULE  # tangentswarm #746
from .gatechecks import CI_RUNNING  # gatechecks.ci_wait: a row 4 fail with it is a wait

REPO = localcfg.MAIN_REPO
CODEX = 'chatgpt-codex-connector'
MINBOT = os.environ.get('SWARM_MINBOT', 'minbot')
MINBOT_ROWS = ('1 ', '2 ', '3 ', '5 ')  # not draft, mergeable, Codex clean, Linux CI

READY_TARGET = int(os.environ.get("SWARM_READY_TARGET", "6"))      # Ready short: one more new-work slot (slots.NEW_SLOTS_SHORT)
BUDGET = int(os.environ.get('SWARM_CASCADE_BUDGET', '780'))   # whole run; the tick kills it at 900 s
EXIT_TIMEOUT = 124
DEADLINE = None  # time.monotonic() deadline of this process (watchdog)
CASCADE_LOG = Path(os.environ.get('SWARM_CASCADE_LOG', str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'cascade.log')))
MAX_PASSES = int(os.environ.get('SWARM_CASCADE_MAX_PASSES', '10'))  # cascade passes per lock hold
RERUN = Path(os.environ.get('SWARM_CASCADE_RERUN', str(gatelock.LOCK.with_name('swarm-serial.rerun'))))
DEPLOY_FALLBACK = int(os.environ.get('SWARM_DEPLOY_FALLBACK', '180'))  # then accept a .deploy-sha that contains the head

# tangentswarm #621: the node fields of the two connections that stale_summary needs in full.
# fill_pages reads their older pages with the same fields.
REVIEW_NODES = 'nodes{author{login} submittedAt commit{oid} comments(first:20){totalCount nodes{body}}}'
THREAD_NODES = 'nodes{id isResolved isOutdated comments(first:1){nodes{author{login} originalCommit{oid} path body}}}'
COMMENT_NODES = 'nodes{author{__typename login} body createdAt updatedAt}'
PAGE = 100       # nodes in one older page (GitHub's limit for one connection read)
PAGES_MAX = 20   # older pages that one read follows; more fails closed (hasPreviousPage stays)
READ_TRIES = 3   # whole reads when a page shows another head; then the read is {} (no head)


class HeadMoved(Exception):
    """tangentswarm #621 (Codex on PR #622): a page read showed another head than the first
    read. The whole snapshot is of an old head: it is thrown away, never joined or kept."""

CODEX_FIELDS = """number state isDraft author{__typename login} headRefOid headRefName baseRefName mergeable body changedFiles
 closingIssuesReferences(first:3){nodes{number repository{nameWithOwner} comments(last:1){nodes{body createdAt}}}}
 comments(last:40){nodes{author{__typename login} body createdAt updatedAt} pageInfo{hasPreviousPage startCursor}}
 repository{nameWithOwner}
 commits(last:1){nodes{commit{committedDate}}}
 reviews(last:30){pageInfo{hasPreviousPage startCursor} """ + REVIEW_NODES + """}
 reviewThreads(last:60){pageInfo{hasPreviousPage startCursor} """ + THREAD_NODES + """}
 """ + stacked.FIELDS + ' ' + readyreview.FIELDS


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
    resolves it (addressed_threads). tangentswarm #413: a summary of the head with findings
    flags is clean when they only come from older-head threads (stale_summary).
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
        if not stale_summary(pr):
            return 'findings', f'the Codex summary of {head[:8]} has findings'
        return 'clean', f'Codex clean on {head[:8]} (receipt); the summary flags are from older-head threads'
    if summary == codexsummary.CLEAN or reviews \
            or any(_codex(c) and _receipt(c.get('body') or '', head) for c in comments):
        return 'clean', f'Codex clean on {head[:8]}'
    if carry:
        from . import codexcarry
        frm = codexcarry.carried(pr)
        if frm:
            return 'clean', f'Codex clean on {frm[:8]}, carried to {head[:8]} ({codexcarry.how(pr)})'
    return 'pending', f'no Codex result on {head[:8]}'


def stale_summary(pr):
    """tangentswarm #413 (platform #835, head b905ead5): Codex's review-state summary of the
    head said has_any_findings and has_unresolved_findings true, but its receipt for the same
    head was clean. The flags are for the whole PR: they came from unresolved Codex threads on
    the older head f14e6418. The summary then said findings, so the MinBot pass did not resolve
    those threads (addressed_threads needs Codex clean), and back_to_rework did not fire (no
    thread on the head): a deadlock.
    True when the summary findings are only that: a clean Codex receipt names the head, no
    Codex review of the head has a comment, every unresolved Codex thread (outdated or not) has
    a known commit that is not the head, and at least one Codex thread is from an older head
    (resolved or not: Codex does not edit the flags when the MinBot pass resolves the thread).
    Both the reviews and the review threads must be read in full (Codex on PR #428: a review
    of the head with findings, or a thread on the head, can be cut off by the last:N window):
    a read with no pageInfo, or with hasPreviousPage, is not known complete.
    Anything else keeps the summary's findings (fail closed)."""
    head = pr.get('headRefOid') or ''
    if not head or not (_read_whole(pr, 'reviews') and _read_whole(pr, 'reviewThreads')):
        return False
    comments = (pr.get('comments') or {}).get('nodes') or []
    if not any(_codex(c) and _receipt(c.get('body') or '', head) for c in comments):
        return False
    if any(_codex(r) and (r.get('commit') or {}).get('oid') == head and _review_comments(r)
           for r in (pr.get('reviews') or {}).get('nodes') or []):
        return False
    older = False
    for t in (pr.get('reviewThreads') or {}).get('nodes') or []:
        if not _codex(((t.get('comments') or {}).get('nodes') or [{}])[0]):
            continue
        commit = _thread_commit(t)
        if commit in (head, None):
            if not t.get('isResolved'):
                return False
            continue
        older = True
    return older


def _read_whole(pr, key):
    """True when the read of connection key has every node: its pageInfo says there is no
    earlier page. No pageInfo (a reader that did not ask for it) is not known complete."""
    info = (pr.get(key) or {}).get('pageInfo')
    return isinstance(info, dict) and info.get('hasPreviousPage') is False


def page_query(repo, n, key, before):
    """tangentswarm #621: the read of one older page of connection key ('reviews',
    'reviewThreads' or 'comments') of PR n: the PAGE nodes before cursor before. The cursor is in the query
    text as a JSON string. It reads the head too, so a page of another head is never joined."""
    owner, name = repo.split('/', 1)
    nodes = {'reviews': REVIEW_NODES, 'reviewThreads': THREAD_NODES, 'comments': COMMENT_NODES}[key]
    return (f'query{{repository(owner:{json.dumps(owner)},name:{json.dumps(name)}){{p: pullRequest(number:{int(n)}){{'
            f'headRefOid {key}(last:{PAGE},before:{json.dumps(str(before))}){{'
            f'pageInfo{{hasPreviousPage startCursor}} {nodes}}}}}}}}}')


def fill_pages(gql, repo, n, pr):
    """tangentswarm #621 (platform #125: 46 reviews, the reviews(last:30) read had an earlier
    page, so stale_summary failed closed for ever): PR read pr with every review and every
    review thread. A connection whose pageInfo says there is an earlier page is followed back,
    one page per read (page_query), until GitHub says there is none. It then has every node,
    oldest first, and hasPreviousPage False, so _read_whole is True.
    It fails closed: when a page read raises, has no page info or no cursor, repeats a cursor,
    or PAGES_MAX pages are not enough, that connection stays as it was read (hasPreviousPage
    still True) with the reason in its 'cut'. A page that shows another head raises HeadMoved:
    the whole snapshot is old (its receipt, reviews and comments are of the old head), so the
    caller reads the PR again (read_whole). A GraphQL rate limit is raised (the caller queues
    the run). Other errors are never raised. tangentswarm #946: a Start-only PR with no changed
    file gets every comment too, since its no-code waiver (nocode.waived) is only a comment.
    tangentswarm #976: a PR held by a Needs Input question gets the facts of settledq too."""
    if not isinstance(pr, dict) or not pr:
        return pr
    for key in ('reviews', 'reviewThreads'):
        pr = _fill(gql, repo, n, pr, key)
    if empty_diff(pr) and start_only(pr):  # tangentswarm #946: a no-code waiver can be an old comment
        pr = _fill(gql, repo, n, pr, 'comments')
    return settledq.add(gql, repo, n, pr)  # tangentswarm #976: only for a PR that a question holds


def _fill(gql, repo, n, pr, key, until=None):
    """fill_pages of one connection. until(nodes) (tangentswarm #1053): stop when the nodes read so
    far, oldest first, are enough; pageInfo then still tells of the pages that were not read."""
    conn = pr.get(key)
    info = conn.get('pageInfo') if isinstance(conn, dict) else None
    if not isinstance(info, dict) or info.get('hasPreviousPage') is not True:
        return pr
    if until and until([x for x in conn.get('nodes') or [] if x]):
        return pr
    head = pr.get('headRefOid') or ''
    nodes, cursor, seen, why = list(conn.get('nodes') or []), info.get('startCursor'), set(), ''
    try:
        for _ in range(PAGES_MAX):
            if not cursor or cursor in seen:
                why = f'GitHub gave no new cursor for the older {key}'
                break
            seen.add(cursor)
            p = ((gql(page_query(repo, n, key, cursor)) or {}).get('repository') or {}).get('p') or {}
            if not head or (p.get('headRefOid') or '') != head:
                raise HeadMoved(f"the head moved during the read ({head[:8] or '?'} -> {(p.get('headRefOid') or '?')[:8]})")
            page = p.get(key)
            pinfo = page.get('pageInfo') if isinstance(page, dict) else None
            if not isinstance(pinfo, dict) or not isinstance(pinfo.get('hasPreviousPage'), bool):
                why = f'a page of older {key} came with no page info'
                break
            nodes = list(page.get('nodes') or []) + nodes
            if not pinfo['hasPreviousPage'] or until and until([x for x in nodes if x]):
                return dict(pr, **{key: dict(conn, nodes=[x for x in nodes if x], pageInfo={
                    'hasPreviousPage': pinfo['hasPreviousPage'], 'startCursor': pinfo.get('startCursor')})})
            cursor = pinfo.get('startCursor')
        else:
            why = f'more than {PAGES_MAX} older pages of {key}'
    except Exception as e:
        if isinstance(e, HeadMoved) or gqlmeter.limited(e):
            raise
        why = f'a page read failed: {type(e).__name__}: {str(e)[:120]}'
    return dict(pr, **{key: dict(conn, cut=why)})


def fill_comments(gql, repo, n, pr, until):
    """tangentswarm #1053: PR read pr with its older comments, back to where until(nodes) is true
    or to the first one. Raises when a page cannot be read: the caller keeps its hold."""
    pr = _fill(gql, repo, n, pr, 'comments', until)
    conn = pr.get('comments') or {}
    if (conn.get('pageInfo') or {}).get('hasPreviousPage') is True and not until([x for x in conn.get('nodes') or [] if x]):
        raise RuntimeError(f"{repo}#{n}: the older comments were not read: {conn.get('cut') or 'unknown'}")
    return pr


def codex_clean(pr):
    """hr-gate condition 3 on the exact head: codex_decision() is clean."""
    return codex_decision(pr)[0] == 'clean'


def codex_details(gql, n, repo=REPO):
    """The CODEX_FIELDS of PR n, read now (one GraphQL read), or {}. tangentswarm #568: the
    answer is kept for the readers that may use a short-lived one (codex_cached)."""
    from . import prcache
    for _ in range(READ_TRIES):
        try:
            return prcache.read(gql, repo, n, CODEX_FIELDS, complete=lambda k, node: fill_pages(gql, repo, k, node))[0]
        except HeadMoved:
            continue  # nothing was kept: read the whole PR again
    return {}  # the head kept moving: no read (codex_decision: pending, no head)


def _completed(gql, repo, n, node):
    """fill_pages of a read of PR n that another query made; when a page shows another head,
    a fresh whole read (codex_details) in its place (Codex on PR #622)."""
    try:
        return fill_pages(gql, repo, n, node)
    except HeadMoved:
        return codex_details(gql, n, repo)


def codex_cached(gql, repo, numbers, max_age=None):
    """tangentswarm #568: ({number: CODEX_FIELDS}, the numbers answered from the cache) of the
    PRs numbers of repo. A kept answer younger than max_age s (default prcache.TTL) is used;
    the other PRs are read with ONE aliased query. Only to find that there is nothing to do:
    read the PR again (codex_details) before any move, relay or comment (AGENTS.md class 1)."""
    from . import prcache
    return prcache.read_many(gql, repo, numbers, CODEX_FIELDS, max_age=prcache.TTL if max_age is None else max_age,
                             one=lambda n: codex_details(gql, n, repo),
                             complete=lambda k, node: _completed(gql, repo, k, node))


def addressed_threads(pr):
    """The ids of open Codex threads from an older head, once Codex is clean on the head."""
    if not codex_clean(pr):
        return []
    head = pr.get('headRefOid') or ''
    return [t['id'] for t in _open_codex_threads(pr) if t.get('id') and _thread_commit(t) not in (head, None)]


OPEN_QUESTION_RE = re.compile(r'(?im)^\s*(?:#+\s*|\*\*)?(?:open\s+)?questions?\s+for\s+' + localcfg.HUMAN_RE)


def open_question(pr, repo=None):
    """platform #541 (2026-11-15): no MinBot pass while the PR has an open question for Michal:
    a "Question(s) for Michal" heading or line in the PR body, or a linked issue whose
    latest comment is the Stop hook's Needs Input question (nobody answered after it).
    tangentswarm #156: the question is on the PR too, so an answer there answers the issue's
    question as well, but only an answer after that issue question (answered_on_pr).
    tangentswarm #450: repo (default: the PR's own repository, else platform) picks the board
    owner bot whose answer counts too.
    tangentswarm #976: a move of the card out of Needs Input after the question, or an answer on a
    linked tangentswarm ticket, answers it too (settledq.why, from the facts of fill_pages).
    tangentswarm #1053: so does an answer that is older than the comments of this read."""
    from .stophook import QUESTION_MARK
    repo = repo or (pr.get('repository') or {}).get('nameWithOwner') or REPO
    if OPEN_QUESTION_RE.search(pr.get('body') or ''):
        return f'the PR body has an open question for {localcfg.HUMAN}'
    for i in ((pr.get('closingIssuesReferences') or {}).get('nodes') or []):
        last = ((i.get('comments') or {}).get('nodes') or [{}])[-1]
        if QUESTION_MARK in (last.get('body') or '') and not answered_on_pr(pr, last.get('createdAt'), repo) \
                and not settledq.why(pr, i, repo):
            return f"issue #{i.get('number')} has an unanswered question for {localcfg.HUMAN}"
    return None


def answered_on_pr(pr, asked_at, repo=None):
    """True when Michal commented on the PR after the issue question of asked_at (an ISO
    time) and after the PR's own last Needs Input question (Codex on PR #159: an answer to an
    older question must not clear a newer one). No time: False (the hold stays). Only Michal's
    own comments count, as in webhook.comments_since_head and issue_answers, and since
    tangentswarm #450 the answers of the board's owner bot (webhook.answer_said: minbot on the
    platform board, MethBot on Project 6): never another bot (Codex, github-actions, a deploy
    bot), never a swarm comment and never a worker status line."""
    from .stophook import QUESTION_MARK
    from .webhook import answer_said, worker_status
    repo = repo or (pr.get('repository') or {}).get('nameWithOwner') or REPO
    if not asked_at:
        return False
    cs = (pr.get('comments') or {}).get('nodes') or []
    asked = [k for k, c in enumerate(cs) if QUESTION_MARK in (c.get('body') or '')]
    after = cs[asked[-1] + 1:] if asked else cs
    return any((c.get('createdAt') or '') > asked_at and answer_said(c, repo)
               and not worker_status(c.get('body')) for c in after)


ANSWERED_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 pullRequest(number:$n){body headRefOid comments(last:40){pageInfo{hasPreviousPage startCursor} """ + COMMENT_NODES + """}
  closingIssuesReferences(first:5){nodes{number comments(last:30){nodes{author{__typename login} body createdAt}}}}}}}"""


def question_answered(pr, repo=None):
    """tangentswarm #450: (True, why) when the Needs Input question of PR pr (an ANSWERED_Q
    read) has an answer, else (False, why). The question is the newest comment with
    QUESTION_MARK on the PR or on an issue it closes; the answer is a later comment on either
    one by Michal or by the board owner bot (webhook.answer_said), not a worker status line.
    No question found, or a "Question(s) for Michal" line in the PR body: not answered (the
    hold stays: a card that went to Needs Input with no question is not released here)."""
    from .stophook import QUESTION_MARK
    from .webhook import answer_said, worker_status
    repo = repo or REPO
    if OPEN_QUESTION_RE.search(pr.get('body') or ''):
        return False, f'the PR body has an open question for {localcfg.HUMAN}'
    cs = _pr_and_issue_comments(pr)
    asked = latest_question(pr)
    if not asked:
        return False, 'no Needs Input question found on the PR or its issue'
    for c in sorted(cs, key=lambda c: c.get('createdAt') or ''):
        if (c.get('createdAt') or '') > asked and answer_said(c, repo) and not worker_status(c.get('body')):
            who = ((c.get('author') or {}).get('login') or '?')
            return True, f"answered by {who} at {c.get('createdAt')}"
    return False, f"no answer after the question of {asked}"


def _pr_and_issue_comments(pr):
    cs = list((pr.get('comments') or {}).get('nodes') or [])
    for i in (pr.get('closingIssuesReferences') or {}).get('nodes') or []:
        cs += (i.get('comments') or {}).get('nodes') or []
    return cs


def latest_question(pr):
    """tangentswarm #450: the time (ISO) of the newest Needs Input question (QUESTION_MARK) on
    PR pr (an ANSWERED_Q read) or on an issue it closes, or '' when there is none."""
    from .stophook import QUESTION_MARK
    return max((c.get('createdAt') or '' for c in _pr_and_issue_comments(pr)
                if QUESTION_MARK in (c.get('body') or '')), default='')


def read_question_pr(gql, n, repo=None):
    """The ANSWERED_Q read of PR n of repo (fresh). tangentswarm #1053: when it shows a question,
    the PR comments go back to that question, or to a newer one on the PR, so neither an answer
    nor a newer question is missed. Raises when an older page cannot be read."""
    from .stophook import QUESTION_MARK
    repo = repo or REPO
    owner, name = repo.split('/')
    for _ in range(READ_TRIES):
        d = gql(ANSWERED_Q, owner=owner, name=name, n=int(n))
        pr = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        asked = latest_question(pr)
        if not asked:
            return pr
        try:
            return fill_comments(gql, repo, n, pr, lambda cs: settledq.reaches(cs, asked)
                                 or any(QUESTION_MARK in (c.get('body') or '') for c in cs))
        except HeadMoved:
            continue
    raise RuntimeError(f'{repo}#{n}: the head kept moving during the read of its question')


def read_answered(gql, n, repo=None):
    """question_answered of PR n of repo, from one fresh ANSWERED_Q read."""
    return question_answered(read_question_pr(gql, n, repo), repo or REPO)


def minbot_order(prs, active=None):
    """Auto Review PRs to try, in the shared pick order (board.pick_key; tangentswarm #35)."""
    return sorted(prs, key=lambda p: board.pick_key(p, active))


class Runs(list):
    """The check runs of a head, with the workflow runs of the same read (tangentswarm #957):
    minbot_check needs both, and read the workflow runs two times."""
    workflow_runs = None


CI_BAD = ('failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale')


def check_runs(head, repo=None):
    """[{name, status, conclusion, event, ...}] of every check run on the exact head (REST,
    the minbot App quota through the gh shim). tangentswarm #257: all runs, not filter=latest,
    and each run carries the event of its workflow run (pull_request, workflow_dispatch, ...;
    None for a check that is not from a workflow run we can see), so ci_problem can pick the
    run that counts for each check. tangentswarm #429: each also carries run_id and
    run_attempt of that workflow run (None when there is none), so a cancelled run can be rerun. tangentswarm #205: a timeout or a truncated --paginate
    reply is read again with a backoff, and stays a RuntimeError (never a red CI)."""
    repo = repo or REPO
    pages = proc.read_json('gh', 'api', '--paginate', '--slurp',
                           f'repos/{repo}/commits/{head}/check-runs?per_page=100&filter=all',
                           who='swarm-advance', what=f"check runs of {head[:8]}")
    runs = [c for page in pages or [] for c in page.get('check_runs', [])]
    pages = proc.read_json('gh', 'api', '--paginate', '--slurp',
                           f'repos/{repo}/actions/runs?head_sha={head}&per_page=100',
                           who='swarm-advance', what=f"workflow runs of {head[:8]}")
    out = Runs(runs)
    out.workflow_runs = [w for page in pages or [] for w in page.get('workflow_runs') or []]
    wruns = {x.get('check_suite_id'): x for x in out.workflow_runs if x.get('check_suite_id')}
    for c in runs:
        w = wruns.get((c.get('check_suite') or {}).get('id')) or {}
        # tangentswarm #429: the workflow run of the check, so a cancelled one can be rerun
        c['event'], c['run_id'], c['run_attempt'] = w.get('event'), w.get('id'), w.get('run_attempt')
    return out


DISPATCH = 'workflow_dispatch'
PR_EVENT = 'pull_request'


def _newest(c):
    """Codex on PR #288: a queued rerun has no started_at yet, so the order is the check run
    id (GitHub gives a newer run a higher id), and started_at only when a run has no id."""
    return (c.get('id') or 0, c.get('started_at') or '')


def counted_runs(runs):
    """tangentswarm #257: the one run of each check (by name) that the CI verdict reads.
    Platform PR #759 (head 4dd00284, Dec 7 12:06 PM ET) was blocked by a manual
    workflow_dispatch "Linux mna tests" run that was cancelled before any step ran, while the
    pull_request runs on the head passed. The rules:
      - a workflow_dispatch run never counts;
      - when a check has pull_request runs, only those count;
      - a cancelled run counts only when the check has no other run left (a check whose
        every run was cancelled is still not green);
      - of what is left, the newest run (id, then started_at) counts.
    A run with no event (a fake, a check that is not from a workflow run) is kept as it is."""
    by_name = {}
    for k, c in enumerate(runs):
        if c.get('event') == DISPATCH:
            continue
        by_name.setdefault(c.get('name'), []).append((k, c))
    out = []
    for name, cs in by_name.items():
        prs = [x for x in cs if x[1].get('event') == PR_EVENT]
        cs = prs or cs
        live = [x for x in cs if x[1].get('conclusion') != 'cancelled']
        cs = live or cs
        # newest first; on a tie the earlier list place wins (the API lists newest first)
        out.append(max(cs, key=lambda x: (_newest(x[1]), -x[0])))
    return [c for _, c in sorted(out, key=lambda x: x[0])]


def cancelled_only(runs):
    """tangentswarm #429 (platform #759): the counted runs (counted_runs) that were cancelled,
    when a cancelled run is the only reason CI on the head is not green; else []. A cancelled run
    is never a CI failure that a worker or Michal must fix: the webhook reruns it. When a counted
    run failed, timed out or similar, the result is [] and the usual "fix CI" path decides."""
    runs = counted_runs(runs)
    bad = [c for c in runs if c.get('status') == 'completed' and c.get('conclusion') in CI_BAD]
    if bad and all(c.get('conclusion') == 'cancelled' for c in bad):
        return bad
    return []


def ci_problem(runs):
    """tangentswarm #30: why CI on the head is not green, or None. A failed, cancelled or
    timed-out job is never green (platform #516: "Linux mna tests" failed at 10:17 PM ET and
    a MinBot pass at 10:20 PM ET still said "CI green (5 checks)"); a job still running is
    not green yet. Skipped and neutral jobs are fine here: the MinBot check does not start
    the tests (with SWARM_STAGING_PLACE=1 the Merging place does, tangentswarm #211). hr-gate
    row 5 needs real Linux mna and rs runs, and a skipped one fails it (row_text, #203).
    tangentswarm #257: only the run of each check that counted_runs picks is read."""
    runs = counted_runs(runs)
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
# tangentswarm #568: the age of a kept Auto Review read the cascade may use (prcache; events make it old)
AR_MAX_AGE = float(os.environ.get('SWARM_AR_CACHE_AGE', '900'))
OPEN_PRS_PAGES = 50  # 5000 open PRs: a read past this fails instead of returning a part (Codex on PR #175)


def empty_diff(d):
    """True when GitHub says PR d changes no file against its base (changedFiles is 0). A
    read with no changedFiles is not empty."""
    return d.get('changedFiles') == 0


# tangentswarm #432: platform #819, #823, #825, #828, #833 and #834 held only their empty
# "Start #N" commit. They were never built, so they are not superseded.
UNBUILT_WHY = 'its only commit is the empty Start commit: it was never built, not superseded'


def start_only(d):
    """True when PR d's only own commit is the launcher's empty Start commit (stacked.own_commits
    is 1: the head is the Start commit). A read with no commits is not start-only."""
    return stacked.own_commits(d) == 1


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


def read_open_prs(repo=None, gql=None):
    """open_pr_commits, and the ancestry of each PR that shares a commit with another one
    (ancestry.add, tangentswarm #1068). Every check of carried() uses this read."""
    from . import ancestry, gatechecks
    return ancestry.add(gql or gatechecks._gql, repo or REPO, open_pr_commits(repo, gql=gql))


def land_order(p):
    """The fallback order of PRs that share work (tangentswarm #174, Codex on PR #175), for two
    PRs whose ancestry does not show which one is the parent (ancestry.parent, tangentswarm
    #1068): fewer commits first, then the lower number. The count alone is no proof: a parent
    that merges main often gets more commits than the PR stacked on it (platform #1334/#1472)."""
    return (p.get('total', len(p.get('commits') or ())), p['number'])


def carried(n, prs, repo=None, dropped=None):
    """The numbers of the other open PRs whose commits PR n carries (tangentswarm #174), in
    order. prs: read_open_prs(). Two PRs that share a commit (one not on main yet: GitHub
    lists only those) have one owner of the shared work: the parent by ancestry (ancestry.parent,
    tangentswarm #1068: the PR that the other is stacked on, or whose branch the other merged,
    platform #611 and #613), else the one that is first in land_order. A parent never waits for
    its child. Holds of different kinds can still make a cycle: waitcycle finds it and drops
    a hold. dropped: those (waitcycle.drops()) of repo (default REPO).
    A PR that is not in prs (a whole read: it is not open) carries nothing."""
    from . import ancestry, waitcycle
    me = next((p for p in prs if p['number'] == n), None)
    if not me or not me['commits']:
        return []
    repo = repo or REPO
    dropped = waitcycle.drops() if dropped is None else dropped

    def first(o):
        up = ancestry.parent(me, o)
        return land_order(o) < land_order(me) if up is None else up == o['number']
    return sorted(o['number'] for o in prs if o['number'] != n and me['commits'] & o['commits'] and first(o)
                  and ((repo, n), (repo, o['number'])) not in dropped)


def carried_why(others):
    nums = ', '.join(f'#{m}' for m in others)
    return (f"it carries commits of open PR {nums} that are not on main yet: {nums} has to land first "
            "(tangentswarm #174)")


LINUX_ROW = '5 '
NO_LINUX = 'no Linux GitHub checks'


def plain_linux_why(why):
    """tangentswarm #203: hr-gate row 5 ("5 CI green (Linux)") in plain words. A skipped
    Linux mna or rs run is not a pass (platform #662: the Auto Review note said "5 CI green
    (Linux): Linux GitHub Linux rs tests=skipped", and the card sat for two days). The text
    names the skipped jobs and says that nothing ran on the head. Any other text is kept."""
    why = why or ''
    if why.startswith(NO_LINUX):
        return 'Linux tests did not run: no Linux mna or rs run on this exact head'
    m = re.match(r'Linux GitHub (.*?)(; other GitHub failures: .*)?$', why)
    if not m:
        return why
    jobs = [j.rsplit('=', 1) for j in m.group(1).split(', ')]
    if not all(len(j) == 2 for j in jobs):
        return why
    skipped = [n for n, state in jobs if state.lower() == 'skipped']
    if not skipped:
        return why
    rest = [f"{n}={state}" for n, state in jobs if state.lower() != 'skipped']
    text = 'Linux tests skipped, not a pass: ' + ', '.join(skipped) + ' (no real run on this head)'
    if rest:
        text = 'Linux tests not green: ' + ', '.join(rest) + '; ' + text
    return text + (m.group(2) or '')


MISSING_LINUX = re.compile(r'CI PR merged: missing Linux [a-z/]+ checks on this exact head$')


def linux_left_to_place(why):
    """tangentswarm #412 (platform #758): True when hr-gate row 5 fails only because no real
    Linux mna or rs run is on the head: every Linux job it names was skipped (no `run-ci`
    label, #203), or there is no Linux check at all. The Merging place runs those tests on
    the exact head (its step 1) and runs row 5 again at its gate (step 4), so the MinBot
    check in Auto Review does not wait for them. A red, cancelled or running Linux job, or
    other GitHub failures, still fail the row."""
    why = why or ''
    if why.startswith(NO_LINUX) or MISSING_LINUX.match(why):
        return True
    m = re.match(r'Linux GitHub (.*?)(; other GitHub failures: .*)?$', why)
    if not m or m.group(2):
        return False
    jobs = [j.rsplit('=', 1) for j in m.group(1).split(', ')]
    return all(len(j) == 2 and j[1].lower() == 'skipped' for j in jobs)


def row_text(name, why):
    """One failed hr-gate row for the Auto Review note: 'name: why'. Row 5 is in plain words
    (plain_linux_why) and named "5 Linux CI", since "CI green" on a failed row reads as a pass."""
    if name.startswith(LINUX_ROW):
        return f"5 Linux CI: {plain_linux_why(why)[:160]}"
    return f"{name.strip()}: {(why or '')[:80]}"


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
      codex     Codex is clean on the head, and it reviewed the head again after the swarm
                marked a draft ready on a draft-time clean result (draftclean, tangentswarm #486);
                a clean result older than the last ready event waits a short time for the review
                that Codex starts by itself (readyreview, tangentswarm #889)
      ci        every check run on the head is completed and green
      startup   no workflow's newest run on the head failed to start (tangentswarm #163:
                a startup_failure runs no test, so it is never green; wf_runs reads the
                workflow runs, default startupfail.head_runs)
    tangentswarm #174 adds two facts, with no AI and no comment:
      empty     the diff against the base is not empty (else: Needs Input, close as
                superseded? superseded_to_needs_input). tangentswarm #432: an empty PR whose
                only commit is the Start commit fails with kind 'unbuilt' instead: it was
                never built, so no superseded question. tangentswarm #946: unless it is a
                finished no-code PR (nocode.finished); then the facts below decide
      carries   it carries no commit of another open PR that is not on main yet (carried);
                the reason names that PR, which has to land first
    prs: read_open_prs(), or a function that returns it (default: one read of the repo's
    open PRs, through gql).
    Returns None when they all hold, else (kind, why) for the first that does not."""
    now = d.get('headRefOid') or ''
    if not head or now != head:
        return 'head', f"head moved to {now[:8] or '-'}, not {(head or '-')[:8]}"
    if empty_diff(d):
        if not start_only(d):
            return 'empty', f"{EMPTY_WHY} at {head[:8]}"
        if not nocode.finished(d, repo):  # tangentswarm #432: never asked "superseded?"; #946: work off-repo
            return 'unbuilt', f"{UNBUILT_WHY} at {head[:8]}; {nocode.HOW}"
    if d.get('isDraft'):
        return 'draft', 'draft'
    q = open_question(d, repo)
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
    from . import draftclean  # tangentswarm #486: a clean result on the draft is not final
    why = draftclean.problem(d, repo or REPO) or readyreview.problem(d)
    if why:
        return 'codex', why
    n = d.get('number')
    if n is not None:
        # Codex on PR #175: open_pr_commits reads every page or raises, so a list is never a part
        prs = prs() if callable(prs) else prs if prs is not None else read_open_prs(repo, gql=gql)
        others = carried(int(n), prs, repo=repo)
        if others:
            return 'carries', carried_why(others)
    got = (runs or check_runs)(head, repo or REPO)
    ci = ci_problem(got)
    if ci:
        return 'ci', ci
    from . import startupfail
    wf = getattr(got, 'workflow_runs', None) if wf_runs is None else None  # tangentswarm #957: read once
    failed = startupfail.failed_to_start(
        (wf_runs or startupfail.head_runs)(head, repo or REPO) if wf is None else wf, head)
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
    when one of them lands or closes. ready_wait (tangentswarm #889): while the check waits for
    the review that Codex starts when a draft is marked ready, the time the wait ends. The key
    is gone once the wait is over, so the retry sees that too. A JSON-ready dict."""
    import hashlib
    comments = (d.get('comments') or {}).get('nodes') or []
    reviews = (d.get('reviews') or {}).get('nodes') or []
    extra = {} if waits is None else {'waits': sorted(int(m) for m in waits)}
    end = readyreview.wait_end(d)
    if end is not None:
        extra['ready_wait'] = end
    done = nocode.finished(d) if empty_diff(d) and start_only(d) else None
    if done:  # tangentswarm #946: a report or waiver after an 'unbuilt' failure is a change
        extra['no_code'] = done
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
    return (f"MinBot check passed on {head[:8]}: a diff that is not empty (or a finished no-code PR), not a draft, no open question, "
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


def thread_rework_text(n, head, threads, repo=None, full=None):
    """tangentswarm #102: the feedback for an Auto Review PR held by open Codex threads on its
    head: the finding text of each thread, then the root-cause rule. repo (tangentswarm #408):
    a Project 6 PR; its worker gets the Project 6 rule (it replies on and resolves its own
    threads), and the gh command names the repo. full: the PR read; tangentswarm #583: the P0/P1
    titles of all its Codex findings so far go in too (edgecases.relay_lines)."""
    from . import edgecases
    from .webhook import ROOT_CAUSE, ROOT_CAUSE_P6
    parts = []
    for t in threads:
        first = ((t.get('comments') or {}).get('nodes') or [{}])[0]
        body = ' '.join((first.get('body') or '(no text)').split())
        parts.append(f"[{first.get('path') or 'PR'}] {body[:THREAD_TEXT_MAX]}")
    head_txt = (f"Coordinator: #{n} cannot leave Auto Review: {len(threads)} open Codex thread(s) on your head "
                f"{head[:8]}. ")
    classes = edgecases.relay_lines(full)
    tail = (f" Read them with: gh pr view {n}{f' -R {repo}' if repo else ''} --comments (and the review threads). "
            f"{ROOT_CAUSE_P6 if repo else ROOT_CAUSE}" + (f" {classes}" if classes else ''))
    room = 3800 - len(head_txt) - len(tail)
    found = ' '.join(f"({i}) {x}" for i, x in enumerate(parts, 1))
    return head_txt + (found if len(found) <= room else found[:room - 3] + '...') + tail


def conflict_rework_text(n, head):
    """tangentswarm #102: the feedback for an Auto Review PR that conflicts with main."""
    return (f"Coordinator: #{n} cannot leave Auto Review: your head {head[:8]} conflicts with main "
            "(GitHub mergeable is CONFLICTING). Merge origin/main and resolve the conflicts "
            "(git fetch origin; git merge origin/main). Do not rebase and do not force-push. "
            f"{TEST_RULE} Then push, and report the new head.")


def check_text(head, why):
    if why.startswith('it carries commits'):  # tangentswarm #174: a Ready card is held where it is
        return f"This PR: {why}.\nIt is held back from Ready, Merging and Human Review (swarm-advance, mechanical)."
    return f"{why}.\nThe card stays out of Ready (swarm-advance, mechanical)."


class Advance:
    def __init__(self, g=None, dry_run=False, out=print, minbot=None):
        self.g = g if g is not None else hr_gate()
        self.dry, self.out = dry_run, out
        self.minbot = minbot or self._minbot
        self.why = []  # why each step had nothing to do, for the summary line

    @property
    def missed(self):
        """tangentswarm #967: the steps that failed and did not stop the run (miss). A cascade
        with one is not complete (cascadegate.run_recorded)."""
        return self.__dict__.setdefault('missed_steps', [])

    def miss(self, line):
        """Say a step that failed but does not stop the run, and keep it."""
        self.missed.append(line)
        self.out(line)

    def _minbot(self, *args):
        argv = [MINBOT, *(['--apply'] if not self.dry else []), *map(str, args)]
        r = proc.sh(*argv, check=False, who='swarm-advance')
        if r.returncode:
            raise RuntimeError(f"minbot {' '.join(map(str, args[:2]))} failed: {(r.stderr or r.stdout).strip()[:200]}")
        return r.stdout

    # the MinBot step -------------------------------------------------------
    def minbot_pass(self, cols, details=None, prs=None):
        """The MinBot step on Auto Review: minbot_check (the same check as hr-gate condition
        4), then hr-gate rows 1, 2, 3 and 5. The addressed Codex threads (older heads, Codex
        clean on the head) are resolved before the hr-gate rows run (tangentswarm #185). A
        pass keeps the card in Auto Review, where it waits for the Merging place (apply_pass,
        tangentswarm #211, #381); no comment is needed (tangentswarm #154). A conflict or
        an open Codex thread on the head sends the PR back to rework; a red job gets the
        "MinBot check" comment once per head. A failed check is recorded (note_failed), so
        the cascade retries it when the PR changes. `details` is a codex_details read of the
        PRs that the caller already has (the cascade). `prs`: the caller's open_prs_once
        (the retry), so the check uses the read that the retry compared."""
        ar = cols.get(board.AUTO_REVIEW, [])
        if not ar:
            self.why.append('Auto Review empty')
            return False
        from . import stagingplace  # tangentswarm #211: a PR that waits for the place is not checked again
        waits = [p for p in ar if stagingplace.waiting_on(p['number'], p.get('head'))
                 or stagingplace.premerge_on(p['number'], p.get('head'))]  # tangentswarm #795
        ar = [p for p in ar if p not in waits]
        if not ar:
            self.why.append('Auto Review: ' + ', '.join(f"#{p['number']} waits for the Merging place"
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
                    stop = samerounds.hold(REPO, n, d, kind, why, dry=self.dry)  # tangentswarm #1068
                    if stop:
                        skipped[-1] += f" ({stop})"
                    else:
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
            back = self.no_closing(p, d)  # tangentswarm #467: never wait for the place without one
            if back:
                skipped.append(f"#{n} {back}")
                continue
            # tangentswarm #185: Codex is clean on the head (minbot_check), so the open Codex
            # threads from older heads are addressed. Resolve them BEFORE hr-gate row 3 counts
            # them, or the check fails on them for ever (platform #665).
            gone = self.resolve_addressed(n, d)
            why = self.full_check(n, place=True)
            if why:
                stop = samerounds.hold(REPO, n, d, 'gate', why, dry=self.dry)  # tangentswarm #1068
                skipped.append(f"#{n} {why}" + (f" ({stop})" if stop else ''))
                self.note_failed(n, d, resolved=gone)
                continue
            self.apply_pass(p, d)
            self.note_failed(n, None)
            if not self.dry:
                samerounds.clear(REPO, n)
            return True
        self.why.append('Auto Review: ' + ', '.join(skipped))
        return False

    def details(self, prs):
        """{n: codex_details} of the PRs, in one GraphQL read."""
        owner, name = REPO.split('/')
        parts = ' '.join(f'p{p["number"]}: pullRequest(number:{int(p["number"])}){{{CODEX_FIELDS}}}' for p in prs)
        data = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}')['repository']
        return {int(k[1:]): _completed(self.g['gql'], REPO, int(k[1:]), v) for k, v in data.items() if v}

    def minbot_one(self, n):
        """swarm-advance --minbot N (the Stop hook, tangentswarm #28; the webhook on a clean
        Codex result or green CI): the MinBot check of one PR. In Auto Review a pass keeps the
        card there: it waits for its Merging turn (tangentswarm #211, #381). In Ready (a fix in place, tangentswarm #154) the card stays; a pass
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
        then = ('the Pre-Merge checks run' if (board.for_repo(REPO) or board.DEFAULT).pre_merge
                else 'waits for the Merging place')  # tangentswarm #795
        log('pass', then)
        if not self.dry:  # Codex on PR #26: the place may take it now, not at the next tick
            flag_rerun(by=f'MinBot pass #{n}')
            self.out(f"#{n} {then}: cascade {queue_cascade()}")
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
        """A function that reads the open PRs (read_open_prs) the first time it is called
        and returns that same list after. A failed read raises and is not kept, so the next
        call reads again. The check of a PR and the record of its failure use the same list
        (Codex on PR #175)."""
        got = []

        def read():
            if not got:
                got.append(read_open_prs(REPO, gql=self.g.get('gql')))
            return got[0]
        return read

    def waits_of(self, n, prs=None):
        """The open PRs that PR n waits on (carried), for the failed-check record. prs: a list,
        a function that reads it, or None (read now). A read that fails, or one that does not
        list n: [n], a value that a good read never gives, so a later cascade retries."""
        try:
            prs = prs() if callable(prs) else prs if prs is not None else read_open_prs(REPO, gql=self.g.get('gql'))
            if not any(o['number'] == n for o in prs):
                return [n]
            return carried(n, prs)
        except Exception as e:
            self.miss(f"#{n}: the open PR read failed: {type(e).__name__}: {str(e)[:120]}; retry next cascade")
            return [n]

    def ar_details(self, ar):
        """tangentswarm #568: ({n: codex_details}, the numbers answered from the cache) of the Auto
        Review PRs ar. Each cascade pass read every Auto Review PR again (14-16 points each) when
        nothing had changed. The shared per-PR cache (prcache) is used while it is younger than
        AR_MAX_AGE s and no webhook delivery of the PR (a push, a review, a comment, a label,
        a thread) or of the repo came since; a kept answer whose head is not the card's head is
        read again. The others are read with ONE aliased query, as before."""
        details, cached = codex_cached(self.g['gql'], REPO, [p['number'] for p in ar], max_age=AR_MAX_AGE)
        moved = [p['number'] for p in ar if p['number'] in cached
                 and (details.get(p['number']) or {}).get('headRefOid') != p.get('head')]
        if moved:
            details.update(self.details([p for p in ar if p['number'] in moved]))
            cached = cached - set(moved)
        return details, cached

    def ar_acts(self, p, d, was, prs):
        """True when the auto_review step would act on PR p with read d: a rework reason, or a
        failed MinBot check whose facts changed (retry_minbot). Pure but for the open PR read
        of a carries record (prs: open_prs_once)."""
        back = self.rework_kind(p, d)
        if back:  # tangentswarm #1068: a stopped round has nothing left to do
            return not samerounds.stopped(REPO, p['number'], d, back[0], back[1])
        if was is None:
            return False
        waits = self.waits_of(p['number'], prs) if 'waits' in was else None
        return was != minbot_state(d, waits=waits)

    def retry_minbot(self, p, d, was, prs=None):
        """tangentswarm #185 (platform #665 sat in Auto Review for 8 hours after a failed
        MinBot check): retry the MinBot check of an Auto Review PR whose last check failed,
        once its state changed since (minbot_state: a new head, a new Codex result, a resolved
        or new thread). A PR with no failed check, or with nothing new, is left alone. A pass
        keeps the card in Auto Review, where it waits for the Merging place, and flags one more
        cascade pass, so the place can take it."""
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

    def lost_minbot(self, p, d):
        """tangentswarm #754 (platform #1144: a queued MinBot check was lost, and the PR sat 4 h):
        an Auto Review PR (not Merge Queue: it passed) that is Codex clean on its head and has no
        MinBot result for that head gets its check queued again once it stayed so for
        minbotnet.LOST_AFTER s. True while the PR waits for a check (the net keeps its record)."""
        from . import minbotnet, stagingplace
        n, head = p['number'], p.get('head') or ''
        if self.dry or p.get('col') in (board.PRE_MERGE, board.MERGE_QUEUE) or not head \
                or codex_decision(d)[0] != 'clean':
            return False

        def passed(m, h):  # tangentswarm #795: a Pre-Merge record is a MinBot pass too
            return stagingplace.waiting_on(m, h) or stagingplace.premerge_on(m, h)
        if not minbotnet.unchecked(n, head, load_failed(), passed):  # read now: the retry may have run
            return False
        from .promoted import BIN
        note = minbotnet.check(REPO, n, head, lambda: gatelock.enqueue(
            [str(BIN / 'swarm-advance'), '--minbot', str(n)], by='swarm-advance: MinBot safety net (#754)'))
        if note:
            self.out(note)
            from . import eventdb
            eventdb.log_event('minbot-net', source='cascade', action='NOT queued' if ' NOT ' in note else 'queued',
                              pr=n, repo=REPO, notes=[note])
        return True

    def no_closing(self, p, d):
        """tangentswarm #467 (platform #783 held the one-at-a-time place in Ready for hours): an
        Auto Review PR that passed minbot_check but closes no issue goes back to rework, so it
        never waits for the Merging place. Returns the skip note, or None when it closes one."""
        from . import readymerge
        why = readymerge.closing_problem(d)
        if not why:
            return None
        head = p.get('head') or ''
        kind = 'closing-' + hashlib.sha1((d.get('body') or '').encode()).hexdigest()[:8]  # a new body: a new relay
        return self.back_to_rework(p, d, reason=(kind, why, readymerge.closing_text(REPO, p['number'], head,
                                                                                    board.AUTO_REVIEW)))

    def rework_kind(self, p, d):
        """(kind, why, text) of the rework reason of Auto Review PR p on read d (a conflict with
        main, stacked on unmerged work, an open Codex thread on the head), or None."""
        n, head = p['number'], p.get('head') or ''
        if d.get('mergeable') == 'CONFLICTING':
            return 'conflict', 'conflicts with main (GitHub mergeable)', conflict_rework_text(n, head)
        stack = stacked.problem(d)
        if stack:  # tangentswarm #164: stacked on unmerged work
            return 'stacked', stack, stacked.rework_text(REPO, n, head, stack)
        threads = head_threads(d)
        if threads:
            return 'codex', f"has {len(threads)} open Codex thread(s) on {head[:8]}", thread_rework_text(n, head, threads, full=d)
        return None

    def reason_gone(self, kind, p, d):
        """Codex on PR #469: why the rework reason of kind no longer holds on the fresh read d
        of Auto Review PR p, or None when it still holds (boardflow.reason_gone, Project 4)."""
        from . import readymerge
        head = p.get('head') or ''
        if (d.get('headRefOid') or '') != head:
            return f"its head moved to {(d.get('headRefOid') or '?')[:8]}"
        if kind.startswith('closing'):
            return None if readymerge.closing_problem(d) else 'a closing link was added'
        return None if self.rework_kind(p, d) else 'the reason went away'

    def back_to_rework(self, p, d, reason=None):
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
        reason = reason or self.rework_kind(p, d)  # tangentswarm #467: or the caller's (kind, why, text)
        if not reason:
            return None
        kind, why, text = reason
        stop = samerounds.hold(REPO, n, d, kind, why, dry=self.dry)  # tangentswarm #1068
        if stop:
            return f"{why}: {stop}"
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
        # Codex on PR #469 (AGENTS.md class 1): the relay takes time, and the reason can go
        # away meanwhile with no new head (a "Closes #N" added, a thread resolved). Read the
        # PR again: a reason that went away is not acted on.
        gone = self.reason_gone(kind, p, (self.details([p]) or {}).get(n) or {})
        if gone:
            self.out(f"#{n} {why}: {gone} during the relay: not moved")
            return f"{why}: {gone}, not moved"
        frm = p.get('col') if p.get('col') in (board.PRE_MERGE, board.MERGE_QUEUE) else board.AUTO_REVIEW  # #741, #795
        board.move_card(self.g, p['item'], board.IN_PROGRESS, n=n, repo=REPO)
        moves.log_move(n, frm, 'In Progress', head, note=f"swarm-advance: {why}"[:120])
        self.out(f"NEEDS_REWORK #{n} {why}: {frm} -> In Progress, draft")
        return f"{why}: sent back to rework"

    def full_check(self, n, place=False):
        """None if hr-gate conditions 1, 2, 3 and 5 pass on the head, else the failed rows.
        place: the PR is in Auto Review and a pass makes it wait for the Merging place, which
        runs the Linux tests itself. Then a row 5 that fails only for skipped or absent Linux
        runs (linux_left_to_place) does not count (tangentswarm #412). A Ready PR has been
        through the place, so there row 5 counts in full."""
        full = self.g['fetch'](n, refresh=True)
        with self.g['ScratchRepo']() as scratch:
            rows, _ = self.g['evaluate'](full, hr_peers=human_review_heads(self.g), scratch=scratch)
        bad = []
        for name, ok, why in rows:
            if not name.startswith(MINBOT_ROWS) or ok:
                continue
            if place and name.startswith(LINUX_ROW) and linux_left_to_place(why):
                self.out(f"#{n} 5 Linux CI: {plain_linux_why(why)[:120]}; the Merging place runs them")
                continue
            bad.append(row_text(name, why))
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
        # tangentswarm #413: when Codex's summary of the head still has findings flags (they
        # are for the whole PR), say in each thread why the MinBot pass resolves it.
        head = d.get('headRefOid') or ''
        stale = codexsummary.on_head((d.get('comments') or {}).get('nodes') or [], head, _codex) \
            == codexsummary.FINDINGS
        commits = {t.get('id'): _thread_commit(t) for t in (d.get('reviewThreads') or {}).get('nodes') or []}
        done = []
        for tid in ids:
            try:
                self.g['gql']('mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}',
                              id=tid)
                done.append(tid)
            except Exception as e:
                self.out(f"#{n} thread {tid} not resolved: {type(e).__name__}: {str(e)[:120]}")
                continue
            if stale:  # after the resolve: a failed resolve is retried, and never gets two notes
                self.resolve_note(n, tid, head, commits.get(tid))
        self.out(f"#{n} resolved {len(done)} addressed Codex thread(s) from an older head")
        return done

    def resolve_note(self, n, tid, head, old):
        """tangentswarm #413: the MinBot note in an older-head Codex thread that the MinBot pass
        resolved while Codex's summary of the head still has findings flags. A failure is said,
        never fatal: the thread stays resolved."""
        body = (f"MinBot: Codex is clean on the head {head[:8]} (its receipt names it). This thread "
                f"is from the older head {(old or '?')[:8]}. The Codex summary still has findings "
                "flags, but they come from older-head threads like this one, so the MinBot pass "
                "resolves it (tangentswarm #413).")
        try:
            self.g['gql']('mutation($id:ID!,$body:String!){addPullRequestReviewThreadReply('
                          'input:{pullRequestReviewThreadId:$id,body:$body}){comment{id}}}', id=tid, body=body)
        except Exception as e:
            self.out(f"#{n} thread {tid}: no MinBot note: {type(e).__name__}: {str(e)[:120]}")

    def tell_startup(self, p):
        """tangentswarm #163: GitHub could not start the checks on p's head. Tell Michal once
        per repo, PR and head (startupfail.tell_once); a dry run only says so."""
        from . import startupfail
        repo, n, head = p.get('repo') or REPO, p['number'], p['head']
        if self.dry:
            return self.out(f"#{n}: would tell {localcfg.HUMAN} that GitHub could not start the checks on {head[:8]}")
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
        """No pass comment (tangentswarm #154): hr-gate condition 4 runs minbot_check on the head
        itself. tangentswarm #211, #381: the card stays in Auto Review and waits for the
        Merging place on this head. tangentswarm #795: on a board with Pre-Merge it goes there
        (note_premerge), and only the Pre-Merge pass of the place puts it in the queue."""
        n, head = p['number'], p['head']
        from . import stagingplace
        b = board.for_repo(REPO) or board.DEFAULT
        if not self.dry:
            if b.pre_merge:
                stagingplace.note_premerge(n, head, repo=REPO)
            else:
                stagingplace.note_waiting(n, head)
        if not b.merge_queue:
            self.out(f"{'would ' if self.dry else ''}MinBot-pass #{n} at {head[:8]}: waits in Auto Review "
                     "for the Merging place")
            return
        self.to_queue(p, b)

    def to_queue(self, p, b):
        """tangentswarm #741: a PR that passed the MinBot check waits for the Merging place in
        the Merge Queue column. The waiting record is written first (apply_pass); the card is
        read again right before the move (AGENTS.md class 1). A move that fails or does not
        happen is said, never fatal: the place's queue_sync moves the card on its next pass,
        since the waiting record names its head. tangentswarm #795: on a board with Pre-Merge
        the card goes there (b.pass_col), with its Pre-Merge record."""
        from . import moves
        n, head = p['number'], p['head']
        to = b.pass_col
        then = 'the Pre-Merge checks run' if to == board.PRE_MERGE else 'waits for the Merging place'
        if self.dry:
            return self.out(f"would MinBot-pass #{n} at {head[:8]}: {board.AUTO_REVIEW} -> {to}, {then}")
        try:
            now = board.pr_card(self.g['gql'], REPO, n, b) or {}
            if now.get('state') != 'OPEN' or now.get('col') != board.AUTO_REVIEW or now.get('head') != head \
                    or now.get('draft'):
                return self.out(f"MinBot-pass #{n} at {head[:8]}: not moved to {to}: it is in "
                                f"{now.get('col')} at {(now.get('head') or '')[:8]} now")
            board.move_card(self.g, now.get('item') or p['item'], to, n=n, b=b, repo=REPO,
                            frm=board.AUTO_REVIEW)
        except Exception as e:
            return self.out(f"MinBot-pass #{n} at {head[:8]}: {then}; the move to "
                            f"{to} failed ({type(e).__name__}: {str(e)[:120]}): the place moves it")
        moves.log_move(n, board.AUTO_REVIEW, to, head, note='swarm-advance: MinBot pass')
        self.out(f"MinBot-pass #{n} at {head[:8]}: {board.AUTO_REVIEW} -> {to}, {then}")

    # the step ----------------------------------------------------------------
    def step(self):
        from .promoted import read_columns
        cols = read_columns(self.g['gql'])
        if self.minbot_pass(cols):
            return 0
        self.out('nothing to do: ' + '; '.join(self.why))
        return 0


class Cascade(Advance):
    """swarm-advance --cascade: the whole just-in-time cascade in one serial run.

      1. place     the Merging place (tangentswarm #211, stagingplace.Place): one PR at a time
                   from Auto Review through Merging to Human Review or Ready, by its label. It
                   is the only Merging behavior (tangentswarm #381): no pull, no promote.
      fast-track   (tangentswarm #155) a PR whose closing issue has a fast-track label that
                   the PR lacks gets it (copy_fast_track).
      auto review  (tangentswarm #102) an Auto Review PR held by an open Codex thread on its
                   head or a conflict with main goes back to rework (back_to_rework).
                   (tangentswarm #185) an Auto Review PR whose last MinBot check failed gets
                   the check again once it changed (retry_minbot).
                   (tangentswarm #754) an Auto Review PR that is Codex clean on its head with
                   no MinBot result for it gets its check queued again (lost_minbot,
                   tangentswarm.minbotnet), well before the 4-hour sitting check.
      park         (tangentswarm.slots) the Claude of each PR in Ready exits; its tmux
                   window, branch and worktree stay, and its session id is kept so that
                   swarm-revive PR FEEDBACK can resume it in a rework slot. Then the queued
                   revives run while a rework slot is free (slots.run_queued).
      sweep        (tangentswarm #250, tangentswarm.sweep) on every board: a draft with no
                   pre-check, or an In Progress card, with no live or parked worker and
                   idle for sweep.IDLE_HOURS (2) gets a worker. At most every sweep.EVERY s.
      2. signal    (tangentswarm.slots) fewer than NEW_SLOTS new-work Claudes run and Active
                   issues without a PR exist: print one START_CLAUDE line for swarmbot that
                   names the issues to start, in Ready order.
    """

    def __init__(self, g=None, dry_run=False, out=print, sleep=time.sleep, clock=time.monotonic, **kw):
        super().__init__(g=g, dry_run=dry_run, out=out, **kw)
        from . import flow
        self.sleep, self.clock = sleep, clock
        self.f = flow.Flow(dry_run=dry_run, out=lambda line: None, g=self.g)
        self.f.stale_ok = True  # tangentswarm #136: the cascade never waits on a board read
        self._seen = [0, 0]
        # one deadline per PROCESS (watchdog sets it): a rerun pass must not start a fresh budget
        self.deadline = DEADLINE if DEADLINE is not None and clock is time.monotonic else self.clock() + BUDGET

    def flush(self):
        """Print the Flow lines (did/would, then notes) not printed yet."""
        for i, (tag, lines) in enumerate((('pull: ', self.f.did), ('note: ', self.f.notes))):
            for line in lines[self._seen[i]:]:
                self.out(tag + line)
            self._seen[i] = len(lines)

    # -- fast-track drift (tangentswarm #155) -------------------------------------------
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
            self.miss(f"fast-track: label copy to {', '.join('#' + str(n) for n in drift)} failed: "
                      f"{str(e)[:200]}; the next pass tries again")
        return drift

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
        cascade. tangentswarm #741: the Merge Queue PRs too: they waited in Auto Review before,
        and a conflict or a new Codex thread while they wait still sends them back."""
        ar = list(cols.get(board.AUTO_REVIEW, [])) + [dict(p, col=c) for c in (board.PRE_MERGE, board.MERGE_QUEUE)
                                                       for p in cols.get(c, [])]  # #741, #795
        if not ar:
            if not self.dry:  # tangentswarm #754: no PR waits: no net record may stay due
                try:
                    from . import minbotnet
                    minbotnet.prune(REPO, [])
                except Exception as e:
                    self.miss(f"auto review: MinBot net prune skipped: {type(e).__name__}: {str(e)[:200]}")
            return
        try:
            details, cached = self.ar_details(ar)
            failed = load_failed()
            prs = self.open_prs_once()  # tangentswarm #174: one read per cascade, only if a PR waits
            net = []  # tangentswarm #754: the PRs that wait for a MinBot result on their head
            for p in ar:
                d = details.get(p['number']) or {}
                if p['number'] in cached and self.ar_acts(p, d, failed.get(str(p['number'])), prs):
                    # AGENTS.md class 1: a kept answer only says "nothing to do"; read it now to act
                    d = self.details([p]).get(p['number']) or {}
                if d.get('state', 'OPEN') != 'OPEN' or d.get('headRefOid') != p.get('head') \
                        or d.get('isDraft') or open_question(d):
                    continue
                if self.back_to_rework(p, d):
                    continue
                self.retry_minbot(p, d, failed.get(str(p['number'])), prs=prs)
                if self.lost_minbot(p, d):
                    net.append(p['number'])
            if not self.dry:
                from . import minbotnet
                minbotnet.prune(REPO, net)
        except Exception as e:
            self.miss(f"auto review: skipped: {type(e).__name__}: {str(e)[:200]}")

    def revive_queue(self):
        """tangentswarm #102: the revives held for a rework slot run once a slot is free.
        tangentswarm #707: first, a worker that is still stuck long after its alert is told again."""
        from . import slots
        try:
            slots.stuck_followup(out=self.out, prs=getattr(self, 'prs', None), dry=self.dry)
        except Exception as e:
            self.miss(f"stuck: follow-up skipped: {type(e).__name__}: {str(e)[:200]}")
        try:
            slots.run_queued(out=self.out, prs=getattr(self, 'prs', None), dry=self.dry)
        except Exception as e:
            self.miss(f"revive queue: skipped: {type(e).__name__}: {str(e)[:200]}")

    def sweep(self):
        """tangentswarm #250: the idle sweep of every board (tangentswarm.sweep): a draft with
        no pre-check, or an In Progress card, with no live or parked worker and idle for
        sweep.IDLE_HOURS, gets a worker. At most once every sweep.EVERY s. Never stops the
        cascade."""
        from . import sweep
        try:
            sweep.run(self.g['gql'], dry=self.dry, out=self.out)
        except Exception as e:
            self.miss(f"sweep: skipped: {type(e).__name__}: {str(e)[:200]}")

    # -- park --------------------------------------------------------------------
    def park(self, cols):
        """(a) Michal 2026-11-14 8:43 PM ET: the Claude of a PR in Ready exits (its window,
        branch and worktree stay; its session id is kept for swarm-revive)."""
        from . import slots
        try:
            slots.park_ready(getattr(self, 'prs', None) or {}, cols, dry=self.dry, out=self.out)
        except Exception as e:  # parking must not stop the signal step
            self.miss(f"park: skipped: {type(e).__name__}: {str(e)[:200]}")
        try:  # Michal 2026-11-15 4:40 AM ET: idle non-PR workers too (/exit, the window stays)
            slots.park_idle_others(dry=self.dry, out=self.out)
        except Exception as e:
            self.miss(f"park: idle workers skipped: {type(e).__name__}: {str(e)[:200]}")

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
        blocked, covered_by, backlog = [], [], len(issues)
        waiting = backlog  # the issues that may start, before their blockers are read
        unread, missed = False, len(self.missed)  # tangentswarm #994: such a pass drops no refused record
        room = slots.start_plan(busy, issues, ready, READY_TARGET)[0]
        from . import cursor_workers
        local = min(room, max(cap, 0))  # the issues the tcode slots can take now
        cloud_need = min(room - local, len(cursor_workers.cloud_picks(issues, st))) if room > local else 0
        if local or cloud_need:  # nothing can be picked: no read (the "no capacity" line stays true)
            # tangentswarm #189: an issue with an open blocker is not picked (cached reads, only
            # when a slot is free); the launch reads its blockers again before it makes anything.
            # Codex on PR #324: the scan stops once the picks are found: `local` unblocked issues
            # for the tcode slots, then the cloud-eligible ones the cloud picks may take.
            from . import blockers, covered
            # tangentswarm #517, #651: an issue that an open PR in another repo closes is not
            # picked; its card goes to Needs Input with a question for the board owner. One
            # cached read per repo. The launch reads the open PRs again before it makes anything.
            issues = covered.uncovered(issues, lambda i: slots.REPO, out=covered_by.append, tell=not self.dry)
            for line in covered_by:
                self.out(f"signal: {line}")
            unread = any(' read (' in x for x in covered_by)  # "not read (", "could not be read ("
            covered_by = [x for x in covered_by if ' skipped: ' in x]
            waiting = len(issues)

            def enough(kept):
                return len(kept) >= local and \
                    sum(1 for i in kept[local:] if cursor_workers.eligible(i)[0]) >= cloud_need
            issues = blockers.unblocked(issues, lambda i: slots.REPO, out=blocked.append, enough=enough)
            for line in blocked:
                self.out(f"signal: {line}")
            unread = unread or any(' read (' in x for x in blocked)
            blocked = [x for x in blocked if ' skipped: ' in x]
        n, target = slots.start_plan(busy, issues, ready, READY_TARGET)
        facts = (f"new={len(k['new'])}/{target} rework={len(k['rework'])}/{slots.REWORK_SLOTS} "
                 f"ready={ready}/{READY_TARGET} backlog_without_pr={backlog} "
                 + (f"blocked={len(blocked)} " if blocked else '')
                 + (f"covered={len(covered_by)} " if covered_by else '')
                 + f"claudes={live}/{slots.MAX_CLAUDES} launching={len(flying)} "
                 f"unstarted={len(unstarted)}")
        want, n = n, min(n, cap)
        # tangentswarm #188: a fast-track issue that gets no tcode slot starts as a Cursor
        # cloud agent, when a key is set on this host (cursor_workers.cloud_picks)
        from . import cursor_workers
        # Codex on #195: look past the issues that need a local worker, then cap at the free slots
        cloud = cursor_workers.cloud_picks(issues[n:], st)[:want - n] if want > n else []
        # tangentswarm #994: the free slots that only the capacity keeps empty. The blocker scan
        # stops at `local` issues: fewer than that means that no other issue can start.
        short = min(room, waiting) - n - len(cloud) if cap < room and len(issues) >= local else 0
        if short > 0:  # before the launches: one that is refused later writes the newer record
            self.keep_refusal(lambda: slots.start_refused(why_none or 'cap used'))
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
                     f"fast-track with no {localcfg.HOST} slot ({why_none or 'cap used'}); {facts}")
            self.launch(cloud, cloud=True)
        if short <= 0 and not unread and len(self.missed) == missed:  # nothing refused, all queued
            self.keep_refusal(lambda: slots.start_not_refused(st['refused'].get(slots.REPO)))
        if n or cloud:
            return
        if not issues:
            self.out(f"signal: no Backlog issue without a PR ({facts}): no START_CLAUDE")
        else:
            self.out(f"signal: the new-work slots are full ({facts}): no START_CLAUDE")

    def keep_refusal(self, write):
        """tangentswarm #994: write or drop the record that a capacity gate refused a new-work
        start. With the record, swarm-promoted runs this step again when there is capacity, with
        no event. A failed write does not stop the launches."""
        if self.dry:
            return
        try:
            write()
        except OSError as e:
            self.miss(f"signal: the refused start is not recorded: {type(e).__name__}: {str(e)[:160]}")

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
                self.miss(f"launch: #{i['number']} NOT queued: {e}")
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
        """tangentswarm #211: one pass of the Merging place (stagingplace.Place) in place of the
        promote and the fill. A failure here never stops the cascade, but a rate limit or a busy
        lock does (tangentswarm #443): run_locked keeps the rerun flag and queues the rerun (after
        the reset), so the promote attempt is not dropped as "skipped". tangentswarm #520: the
        skipped pass is also kept on disk (limitq: the place keeps the pass of its PR; a board
        read that the limit stops is kept here as the pass itself), and the daemon runs it
        again as soon as the limit is over."""
        from . import stagingplace
        from .promoted import read_columns
        self.out("place: reading the board")
        try:
            cols = read_columns(self.g['gql'])
        except Exception as e:
            if rate_limited(e) and not self.dry:
                self.out('place: ' + keep_skipped(e))
            raise
        try:
            stagingplace.Place(self.g, self.f, dry_run=self.dry, out=self.out).run(cols, board.active_fast_track())
        except Exception as e:
            if isinstance(e, gatelock.Busy) or rate_limited(e):
                self.out(f"place: stopped: {type(e).__name__}: {str(e)[:200]}; the cascade runs again")
                raise
            self.miss(f"place: skipped: {type(e).__name__}: {str(e)[:200]}")
        return cols

    def _run(self, t0):
        """The Merging place (tangentswarm #211, #381: the only Merging behavior), then the
        rest of the cascade. There is no old fill: no pull, no hr-gate --apply, no promote."""
        self.place()
        _, cols = self.columns()
        self.copy_fast_track()
        self.auto_review(cols)
        self.park(cols)
        self.revive_queue()  # after park: a parked worker may have freed a rework slot
        self.sweep()  # before signal: its platform starts go through the start retry there
        self.flush()
        self.signal(cols)
        self.out(f"cascade: done in {int(self.clock() - t0)}s")
        return 0


def human_review_heads(g):
    """[{number, head}] of the open platform PRs in Human Review, from the board snapshot
    (tangentswarm #957). full_check judges only MINBOT_ROWS, and those rows use no more of a
    peer than its head. hr-gate's list_hr_prs read each peer in full: 10 gh process chains for
    each PR in Human Review, on each check. (hr_fit, for the row 9 that full_check does not
    judge, reads a peer itself when it needs the body.) list_hr_prs is the answer when the
    snapshot cannot be read."""
    from . import boardcache
    try:
        return sorted(({'number': c['number'], 'head': c['headRefOid']}
                       for it, c in boardcache.open_prs(boardcache.snapshot(g['gql']))
                       if boardcache.col(it) == board.HUMAN_REVIEW), key=lambda p: p['number'])
    except Exception:
        return g['list_hr_prs']()


_SHARED = {'on': False, 'g': None}  # tangentswarm #967: one hr-gate namespace for a --batch run


def hr_gate():
    """The live hr-gate namespace (its GraphQL, fetch, served_all, contains helpers). In a --batch
    run every request shares one, but each gets its own `git fetch` (_fetched)."""
    if not _SHARED['on']:
        return _load_gate()
    if _SHARED['g'] is None:
        _SHARED['g'] = _load_gate()
    g = _SHARED['g']
    if isinstance(g.get('_fetched'), list):
        g['_fetched'].clear()
    return g


def _load_gate():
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
    contains the head" (git), for a site that already serves a newer work commit.
    tangentswarm #1055: a frozen site is skipped; a PR whose priority site is frozen waits for
    every active site (gatechecks.active_sites)."""
    from . import gatechecks
    sites = gatechecks.active_sites(g['served_all'](), lambda x: x[:2])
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


def queue_cascade(qdir=None):
    """Queue `swarm-advance --cascade --if-flagged` for the swarm-promoted daemon, due at the end
    of the debounce window (tangentswarm #967; a request that waits already keeps its time). A busy
    caller does this too: the lock holder may be hr-gate or pending-promote, which never
    read the rerun flag."""
    from . import cascadegate
    from .promoted import BIN
    try:
        gatelock.enqueue([str(BIN / 'swarm-advance'), '--cascade', '--if-flagged'],
                         by=f"pid {os.getpid()}", qdir=qdir, after=time.time() + cascadegate.debounce())
        return 'queued for swarm-promoted'
    except (OSError, ValueError) as e:
        return f'NOT queued ({e})'


QUIET = 'quiet: '


def flag_rerun(flag=None, by='', quiet=False):
    """Write the rerun flag. quiet (tangentswarm #967): the caller knows no change that
    cascadegate.changed cannot see, so the cascade may be skipped. A quiet flag never replaces
    a flag that is there (O_EXCL, and an append); a normal one replaces a quiet one."""
    flag = flag or RERUN
    flag.parent.mkdir(parents=True, exist_ok=True)
    text = f"{by or 'pid ' + str(os.getpid())} {time.time():.0f}\n"
    if not quiet:
        flag.write_text(text)
        return
    try:
        fd = os.open(flag, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_APPEND, 0o664)
    except FileExistsError:
        return
    with os.fdopen(fd, 'w') as f:
        f.write(QUIET + text)


def run_locked(body, flag=None, lock=None, out=print, if_flagged=False, max_passes=None,
               env=os.environ, enqueue=queue_cascade, later=None):
    """Run body() under the serial lock until no rerun flag is left.

    A caller first writes the flag, then tries the lock. Busy: it exits 0 and the holder
    runs the cascade again. The holder removes the flag before each pass, so a flag
    written during a pass gives one more pass. After it releases the lock it looks again:
    a flag written between its last look and the release makes it take the lock again
    (busy then means a newer caller holds it and will see the flag).
    later (tangentswarm #967, the CLI): a flag written during a pass is not run at once: later()
    queues one cascade for the end of its debounce window. The loop stays as the way out when
    that request cannot be queued."""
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
                        if later and flag.exists():
                            note = later()
                            if note.startswith('queued'):
                                out(f"rerun flag found: one more cascade {note}")
                                return 0
                    except BaseException as e:  # timeout, SIGTERM, error: keep the rerun; the with releases the lock
                        flag_rerun(flag, by='kept after ' + type(e).__name__)
                        if rate_limited(e):  # no busy retry: one rerun after the reset
                            reset = getattr(e, 'reset', None)
                            # tangentswarm #443: also queued for after the reset, so a drained
                            # cascade is not retried by the drain's short backoff, and a rerun
                            # that systemd-run could not schedule is not lost
                            out(f"stopped: GraphQL rate limit; it resets at {gqlmeter.when(reset)}; "
                                f"lock released, rerun flag kept; {schedule(reset)}; "
                                f"{requeue_after(['--cascade', '--if-flagged'], reset)}")
                            return EXIT_RATELIMIT
                        out(f"stopped: {type(e).__name__}: {str(e)[:200]}; lock released, rerun flag kept")
                        if isinstance(e, CascadeTimeout):
                            return EXIT_TIMEOUT
                        raise
        except gatelock.Busy as e:
            out(f"busy: {e}; rerun flag set, the lock holder runs the cascade again; {enqueue()}")
            return 0
    return 0


def keep_skipped(e, repo=None):
    """tangentswarm #520: keep the place pass of repo that rate limit e stopped before the place
    had a PR (limitq, pr 0). Returns a note; never raises."""
    from . import limitq
    try:
        rec = limitq.note(repo or REPO, 0, '', e)
        return (f"the board read stopped on a rate limit; the pass is kept in the skipped-promote "
                f"queue, due at {gqlmeter.when(rec['retry_at'])}")
    except Exception as err:
        return f"skipped place pass NOT kept: {type(err).__name__}: {str(err)[:120]}"


def place_pass(dry_run=False, out=None, make=None):
    """swarm-advance --place (tangentswarm #520): one pass of the Merging place and nothing else
    of the cascade. The daemon queues it while GitHub's GraphQL limit is on: the place works by
    REST where it can (the entry, the tests), and the rest of the cascade would only meet the
    limit again. The caller holds the serial lock. Returns 0."""
    c = (make or Cascade)(dry_run=dry_run, out=out or _say)
    c.place()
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


def self_args(a):
    """The swarm-advance arguments that run the same request again (--cascade has its own
    rerun flag). Codex on PR #47: keep --repo and --board-pass."""
    return (['--minbot', str(a.minbot)] + (['--repo', a.repo] if a.repo else []) if a.minbot else []) + \
        (['--place'] if getattr(a, 'place', False) else []) + \
        (['--promote-board', str(a.promote_board)] if a.promote_board else []) + \
        (['--board-pass'] if a.board_pass else []) + \
        (['--ready-sweep', str(a.ready_sweep)] if a.ready_sweep else []) + \
        (['--ready-backfill', str(a.ready_backfill)] if getattr(a, 'ready_backfill', None) else [])


def requeue_after(args, reset, qdir=None, now=time.time):
    """tangentswarm #411: queue `swarm-advance ARGS` again, due RERUN_SLACK s after the
    GraphQL reset (in an hour when the reset is not known), the same wait as the cascade's
    rerun. The drain removes a request before it runs it, so without this a rate-limited
    --minbot check is lost. Returns a note."""
    from .promoted import BIN
    after = (reset or now() + 3600) + RERUN_SLACK
    try:
        gatelock.enqueue([str(BIN / 'swarm-advance'), *args], by=f"pid {os.getpid()} after a rate limit",
                         qdir=qdir, after=after)
    except (OSError, ValueError) as e:
        return f"NOT queued again ({e})"
    return f"queued again for swarm-promoted, due at {gqlmeter.when(after)}"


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
    """swarm-advance. Codex on PR #416: this is a short-lived process, and a swarmbot wake
    (webhook.wake_exception: the Ready sweep's judgment, or any other wake of a step) POSTs in a
    daemon thread that dies with it. So every run waits for its POSTs before it exits."""
    try:
        return _main(argv)
    finally:
        from . import webhook
        left = webhook.drain_posts(POST_DRAIN)
        if left:
            print(f"swarm-advance: {left} wake POST(s) still running at exit", file=sys.stderr)


POST_DRAIN = 300.0  # s main waits for its background wake POSTs (webhook.drain_posts' default)


def run_batch(folder, one=None):
    """swarm-advance --batch FOLDER (tangentswarm #967, gatelock.run_batch): run each request of
    the folder in this process, with one hr-gate namespace, and write its exit code when it ends.
    An error of one request never stops the next one. Returns 0."""
    folder = Path(folder)
    todo = json.loads((folder / gatelock.BATCH_IN).read_text())
    _SHARED.update(on=True, g=None)
    try:
        for i, args in enumerate(todo):
            try:
                rc = (one or _main)(args)
            except SystemExit as e:  # argparse
                rc = e.code if isinstance(e.code, int) else 2
            except Exception as e:
                print(f"swarm-advance {' '.join(args)}: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
                rc = 1
            with open(folder / gatelock.BATCH_OUT, 'a') as f:
                f.write(f"{i} {int(rc or 0)}\n")
    finally:
        _SHARED.update(on=False, g=None)
    return 0


def _main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-advance', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--dry-run', action='store_true', help='print what it would do; change nothing')
    ap.add_argument('--cascade', action='store_true',
                    help='the whole cascade (the Merging place, START_CLAUDE) under the lock')
    ap.add_argument('--if-flagged', action='store_true', help='--cascade: run only if the rerun flag is set')
    ap.add_argument('--place', action='store_true',
                    help='one pass of the Merging place only, under the lock (tangentswarm #520: the '
                         'daemon queues it while GitHub\'s GraphQL limit is on)')
    ap.add_argument('--minbot', type=int, metavar='N',
                    help='the MinBot check of one Auto Review PR, under the lock (the Stop hook)')
    ap.add_argument('--repo', help='--minbot: the PR\'s repository when it is not the platform repo (#45)')
    ap.add_argument('--promote-board', type=int, metavar='N',
                    help='a board without staging (Project 6, #45): Ready -> Human Review in pick order')
    ap.add_argument('--board-pass', action='store_true',
                    help='--promote-board: first the MinBot check of every Auto Review PR (the periodic pass)')
    ap.add_argument('--ready-sweep', type=int, metavar='N',
                    help='the plain Ready merge of board N under the lock (tangentswarm #414, no AI)')
    ap.add_argument('--ready-backfill', type=int, metavar='N',
                    help='once: record the staged head of each legacy Ready PR of board N that is already '
                         'in the staging branch; send the rest back through Merging (tangentswarm #439)')
    ap.add_argument('--batch', metavar='DIR',
                    help='run the per-board requests of DIR in this one process (gatelock.run_batch, #967)')
    a = ap.parse_args(argv)
    if a.batch:
        return run_batch(a.batch)
    from . import eventdb
    eventdb.set_source('cascade')
    try:
        if a.ready_backfill:
            from . import readysweep
            if a.dry_run:
                readysweep.backfill(a.ready_backfill, dry=True, out=_say)
                return 0
            with gatelock.gate_lock(f'swarm-advance --ready-backfill {a.ready_backfill}'):
                readysweep.backfill(a.ready_backfill, out=_say)
            try:  # the next sweep merges what got a record; the periodic sweep is the backup
                readysweep.queue(a.ready_backfill, by='ready-backfill')
            except (OSError, ValueError) as e:
                _say(f"ready backfill: sweep not queued ({e}); the periodic sweep runs it")
            return 0
        if a.ready_sweep:
            from . import readysweep
            if a.dry_run:
                readysweep.run(a.ready_sweep, dry=True, out=_say)
                return 0
            with gatelock.gate_lock(f'swarm-advance --ready-sweep {a.ready_sweep}'):
                readysweep.run(a.ready_sweep, out=_say)
            return 0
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
        if a.place:
            watchdog()
            if a.dry_run:
                return place_pass(dry_run=True)
            with gatelock.gate_lock('swarm-advance --place'):
                return place_pass()
        if a.cascade:
            watchdog()
            if a.dry_run:  # no lock, no flag: a dry run changes nothing
                return Cascade(dry_run=True, out=_say).run()
            from . import cascadegate
            return run_locked(lambda: cascadegate.run_recorded(Cascade(out=_say)), if_flagged=a.if_flagged,
                              out=_say, later=queue_cascade)
        if a.dry_run:
            return Advance(dry_run=True).step()
        with gatelock.gate_lock('swarm-advance'):
            return Advance().step()
    except gatelock.Busy as e:
        # No "busy, give up": the swarm-promoted daemon owns the queue and runs it under the lock.
        print(f"busy: {e}; " + queue_self(self_args(a)))
        return gatelock.EXIT_BUSY
    except CascadeTimeout as e:  # a dry run (no lock, no flag)
        _say(f"stopped: {e}")
        return EXIT_TIMEOUT
    except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
        if rate_limited(e):
            reset = getattr(e, 'reset', None)
            # tangentswarm #411: the gate queue removed our request before this run, so a run
            # that holds the lock (--minbot, --promote-board, a plain step) queues itself again
            # for after the reset. A dry run changes nothing.
            # tangentswarm #520: a --place pass is kept in the skipped-promote queue (limitq)
            note = ('no retry (dry run)' if a.dry_run else 'the rerun flag stays' if a.cascade
                    else 'the skipped promote is kept (limitq); swarm-promoted runs it again' if a.place
                    else requeue_after(self_args(a), reset))
            print(f"swarm-advance: GraphQL rate limit; it resets at {gqlmeter.when(reset)}; {note}",
                  file=sys.stderr)
            return EXIT_RATELIMIT
        print(f"swarm-advance error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
