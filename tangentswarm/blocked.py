"""The `blocked` label: a bot holds a PR or issue on purpose (tangentswarm #245, #431).

The hold has two parts, always together:
  - the `blocked` label on the PR or issue (the board card shows it);
  - the blockers: GitHub's native "Blocked by" relationships (issues/N/dependencies/blocked_by,
    the source of truth since 2026-12-07) of the item and, for a PR, of each issue it closes;
    and, as the fallback, a comment with one machine-readable line per blocker:
    `Blocked by: owner/repo#N`

The merge gates skip a `blocked` item: swarm-ready-merge and the Project 6 MERGE-READY merge
(p6merge) refuse it, and the flow (Flow.columns: the hr-gate pull to Merging) leaves it out,
as it does a parked PR.

This module is plain code, no AI step:

    swarm-blocked hold OWNER/REPO N --by owner/repo#M [--by ...] --reason "WHY"
                                              the issue gets the native link and the label first
                                              (tangentswarm #590: never a comment-only hold)
    swarm-blocked check OWNER/REPO N          lift the hold of one item if its blockers closed
    swarm-blocked sweep [--blocker owner/repo#M]   the same for every open `blocked` item
    swarm-blocked recheck owner/repo#M        check only what owner/repo#M blocks (native)
    swarm-blocked labels                      create or update the label on every swarm repo

The lift, when every blocker (native and named) is closed or merged: one comment that the
hold is lifted, then the label comes off, then the next step (next_step, a fresh card read):
  - an issue in Blocked goes to Backlog; an issue in Backlog stays there, and the pull picks it
    like any other unblocked Backlog card. An issue in Blocked or Backlog that an open PR on its
    board already closes (the PR in a flow column or in Blocked) goes to Active instead
    (tangentswarm #623: platform #974 went to Backlog while its PR #125 was in Auto Review);
  - a PR in Blocked goes to In Progress, and a PR in In Progress stays there; either way its
    worker is resumed, or started when it has none (resume_worker, tangentswarm #465: platform
    #748 sat as a draft in In Progress with no worker after its hold was lifted);
  - a PR in Needs Input stays with its worker (it waits for an answer);
  - a PR in a merge column gets the final-check wake (the owner bot of the item's board, else
    swarmbot/minbot through the exception wake).
A person who removes the label by hand lifts the hold too (tangentswarm #465): swarm-webhook
runs the same next step for an `unlabeled` event of the `blocked` label (unlabeled()). The
removal the lift makes itself is recorded first (own_unlabel), so that event is not a second
lift.
swarm-webhook pokes swarm-promoted with each close or merge in a swarm repo; it reads at once
what the closed item blocks (the reverse relationship, issues/N/dependencies/blocking, also
for the issues a merged PR closes) and checks only those, and the open PRs that close them
(recheck; tangentswarm #590: the PRs of an unblocked issue lose the label in the same pass). The full sweep runs every
SWEEP_EVERY s as the backstop, so a missed event or a blocker in another repo is caught too.
The pickers (blockers.py) skip an issue with an open native blocker, label or not.

tangentswarm #607: the PR of a held issue waits with it (follow, at the end of each sweep). An
issue with the label and an open PR in a flow column (not Needs Input): the PR gets a follow
comment and the label, and goes to Blocked, on a board with a Blocked column. When no issue
that PR closes has the label any more (a lift, or a person took it off), the PR loses the label
and gets the lift's next step (Blocked -> In Progress, its worker resumed). A hand removal from
an issue pokes a full sweep, so this comes at the next swarm-promoted pass.

tangentswarm #847: no PR stays in Blocked without the label (unheld, after the follow in each
sweep). A PR moved there by hand (from Needs Input, for example) with an open blocker is held
the right way: its issue gets the link and the label, and the PR gets the label. One with no
open blocker goes back to In Progress and its worker is resumed.

tangentswarm #898: a blocked item never sits in Backlog (hold_backlog). An issue or PR in Backlog
with the label, or with an open native blocker, goes to Blocked, and an issue with an open link
gets the label first. swarm-webhook runs it when the label is added and when a card comes into
Backlog by anyone's move; each sweep runs it on every Backlog card (backlog), which also finds a
link that was added to a card already in Backlog.

tangentswarm #1039: a label that a bot or person adds by hand gets its native link from the
`Blocked by:` comment (link_comment), whichever of the two came first. swarm-webhook runs it on
the label event and on the comment event, and each sweep runs it as the backstop. With no such
comment nothing is made: the sanity check reports the item (blocked-no-link).

tangentswarm #1047: an issue can wait on a pull request that no native link can name (said_states). Its
comment has a line that starts with "Blocked by #9" (also owner/repo#9, or the URL), and #9 is a PR;
or a `Blocked by:` line names a PR that closes no open issue. No link is made from it. The sanity
check leaves the issue alone while that PR is open and not approved. check() lifts the hold when the
PR is merged, or has an approving review of its current head, and the issue goes to Backlog. A PR
of the text form that is closed without a merge does not end the hold: the sanity check reports it.
Every hold comment of an issue counts, in either form (read_hold, tangentswarm #1052). Each name in it counts until it is known to have ended, an issue too, and
a name that cannot be read or is not there keeps the hold.

tangentswarm #1048: an issue can wait for a condition that is not a GitHub item (a network policy, an
account setting). Its comment names the condition in the same line, `Blocked by: the condition`, with no
issue or PR reference (condition_in). No link is possible, so the sanity check does not report it. The
swarm cannot see when the condition is met: a person removes the label then.

tangentswarm #1052 (platform #1334): the label comes off, and a card moves after a lift, only when the
full set of blockers has ended (all_blockers): the native links and every `Blocked by:` comment of the
item and, for a PR, of each issue it closes, all pages. A later comment adds blockers and never drops
one (read_hold). A `Blocked by:` line that names no item holds until a person takes the label off. An
open or unreadable blocker leaves the label and the card. The check, the sweep, the follow lift and the
retry of a kept wake use this one set, and read it again right before the removal and before the move.
A label that was put on after all of these closed waits for something that nothing records: it stays,
and the reason is logged.

The lift is safe to run again: a lift comment already posted after the latest hold comment is not posted twice,
and the label removal and the wake are tried again on the next pass until they are done.
"""
import argparse
import os
import re
import sys
import time
from pathlib import Path
from typing import NamedTuple

LABEL = 'blocked'
COLOR = 'B60205'
DESCRIPTION = 'A bot holds the merge on purpose. See the "Blocked by:" comment for the blocker and the reason.'
HOLD_MARK = '<!-- swarm-blocked-label -->'
LIFT_MARK = '<!-- swarm-blocked-lifted -->'
FOLLOW_LIFT_MARK = '<!-- swarm-blocked-follow-lifted -->'
LIFTED_RE = re.compile(r'([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+) is ')  # each blocker in lift_body
BLOCKED_BY_RE = re.compile(r'^[ \t>*_`-]*Blocked by:[ \t]*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)\b', re.M | re.I)
# tangentswarm #1047: a hold in plain text, "Blocked by #9, the proposal": the references right after the
# words, at the start of a line. A bare #N is in the repo of the item.
_TEXT_REF = (r'(?:https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:pull|issues)/\d+'
             r'|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+)\b')
_TEXT_WORDS = r'(?:(?:the|an?|open|draft|issue|PR|pull[ \t]+request)[ \t]+)*'
TEXT_HOLD_RE = re.compile(r'^[ \t>*_`-]*Blocked by\b[ \t:*_`]*(' + _TEXT_WORDS + _TEXT_REF +
                          r'(?:(?:[ \t]*,[ \t]*(?:and[ \t]+)?|[ \t]+and[ \t]+)' + _TEXT_WORDS + _TEXT_REF + r')*)', re.M | re.I)
TEXT_REF_RE = re.compile(r'(?:https://github\.com/)?(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?(?:#|/(?:pull|issues)/)(\d+)')
# tangentswarm #1048: any `Blocked by:` line, and the text that names a GitHub item (#N, owner/repo#N, a URL)
BLOCKED_BY_LINE_RE = re.compile(r'^[ \t>*_`-]*Blocked by:(.*)$', re.M | re.I)
ITEM_TEXT_RE = re.compile(r'#\d+\b|/(?:issues|pull)/\d+\b', re.I)
NO_CONDITION = ('', 'none', 'nothing', 'unknown', 'tbd', 'n/a', 'na')  # words that name no condition
REF_RE = re.compile(r'^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)$')
SWEEP_EVERY = 300  # s between the daemon's sweeps
# s a PR may sit in Blocked with no label before unheld() acts: a bot that makes a hold by hand
# moves the card first and adds the label next. Below the sanity check's grace with SWEEP_EVERY.
UNHELD_GRACE = 120

_CARD = ('projectItems(first:20){nodes{id project{id} '
         'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId updatedAt}}}}')
# tangentswarm #1052: the newest page of the comments and of the label changes; read_item reads the older pages
_TALK = ('closedAt comments(last:100){pageInfo{hasPreviousPage startCursor} nodes{id body createdAt}} '
         'timelineItems(last:100,itemTypes:[LABELED_EVENT,UNLABELED_EVENT]){pageInfo{hasPreviousPage startCursor} '
         'nodes{__typename ...on LabeledEvent{id createdAt label{name}} ...on UnlabeledEvent{id createdAt label{name}}}}')
ITEM_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 issueOrPullRequest(number:$n){__typename
  ...on Issue{state labels(first:100){nodes{name}} %s %s
   closedByPullRequestsReferences(first:20){nodes{number state repository{nameWithOwner} %s}}}
  ...on PullRequest{state latestOpinionatedReviews(first:50,writersOnly:true){nodes{state submittedAt commit{oid}}}
   author{__typename login} headRefOid headRefName url labels(first:50){nodes{name}} %s
   closingIssuesReferences(first:100){nodes{number title state repository{nameWithOwner} labels(first:50){nodes{name}}}} %s}}}}""" % (_TALK, _CARD, _CARD, _TALK, _CARD)

SEARCH_Q = """query($search:String!,$after:String){search(query:$search,type:ISSUE,first:100,after:$after){
 pageInfo{hasNextPage endCursor} nodes{
 ...on Issue{number repository{nameWithOwner} comments(last:100){pageInfo{hasPreviousPage} nodes{body}}}
 ...on PullRequest{number repository{nameWithOwner} comments(last:100){pageInfo{hasPreviousPage} nodes{body}}}}}}"""
SEARCH_PAGES = 10  # GitHub search gives at most 1000 results: 10 pages of 100


# tangentswarm #590: the open PRs that close an issue (recheck: its PRs lose the label with it)
PRS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issue(number:$n){
 closedByPullRequestsReferences(first:20){nodes{number state repository{nameWithOwner}}}}}}"""

# tangentswarm #590: every open `blocked` item, with the labels of the issues a PR closes (the sanity rules)
LABELED_Q = """query($search:String!,$after:String){search(query:$search,type:ISSUE,first:100,after:$after){
 pageInfo{hasNextPage endCursor} nodes{__typename
 ...on Issue{number repository{nameWithOwner}}
 ...on PullRequest{number repository{nameWithOwner}
  closingIssuesReferences(first:20){nodes{number repository{nameWithOwner} labels(first:50){nodes{name}}}}}}}}"""

# tangentswarm #1048: the comments of a `blocked` item, and when labels came off it.
# history() reads each one from the newest page back.
_HISTORY_Q = """query($owner:String!,$name:String!,$n:Int!,$before:String){repository(owner:$owner,name:$name){
 issueOrPullRequest(number:$n){__typename ...on Issue{%(h)s} ...on PullRequest{%(h)s}}}}"""


def _history_q(field, nodes):
    return _HISTORY_Q % {'h': '%s{pageInfo{hasPreviousPage startCursor} nodes{%s}}' % (field, nodes)}


CONDITION_Q = _history_q('comments(last:100,before:$before)', 'id body createdAt')
UNLABELED_Q = _history_q('timelineItems(last:100,before:$before,itemTypes:[UNLABELED_EVENT])',
                         '...on UnlabeledEvent{id createdAt label{name}}')
# tangentswarm #1052: the older pages of the label changes in ITEM_Q
LABELS_Q = _history_q('timelineItems(last:100,before:$before,itemTypes:[LABELED_EVENT,UNLABELED_EVENT])',
                      '__typename ...on LabeledEvent{id createdAt label{name}} '
                      '...on UnlabeledEvent{id createdAt label{name}}')
HISTORY_PAGES = 20  # a longer history is not read to its end: it raises

RULE_PR = 'blocked-pr-issue'  # sanity rule ids (tangentswarm #590)
RULE_ISSUE = 'blocked-no-link'


class HoldError(ValueError):
    pass


# -- pure helpers -----------------------------------------------------------------------------

def is_blocked(labels):
    """True when one of the label names is `blocked` (case ignored)."""
    return any((x or '').strip().lower() == LABEL for x in labels or ())


def parse_ref(ref):
    """'owner/repo#N' -> ('owner/repo', N), else HoldError."""
    m = REF_RE.match((ref or '').strip())
    if not m:
        raise HoldError(f"a blocker is owner/repo#N, not {ref!r}")
    return m.group(1), int(m.group(2))


def blockers_in(body):
    """[(repo, n)] of the `Blocked by:` lines of body, in order, without repeats."""
    out = []
    for m in BLOCKED_BY_RE.finditer(body or ''):
        ref = (m.group(1), int(m.group(2)))
        if ref not in out:
            out.append(ref)
    return out


def named_in(body, repo=None):
    """[(repo, n)] that a comment names as blockers: its `Blocked by:` lines, and with repo (the repo of
    an issue, tangentswarm #1047) the plain-text form "Blocked by #9" too. A lift comment names none."""
    body = body or ''
    if LIFT_MARK in body:
        return []
    text = [(m.group(1) or repo, int(m.group(2)))
            for t in (TEXT_HOLD_RE.finditer(body) if repo else ()) for m in TEXT_REF_RE.finditer(t.group(1))]
    return list(dict.fromkeys(blockers_in(body) + text))


def condition_in(body):
    """tangentswarm #1048: the condition that the `Blocked by:` lines of body name when it is not a
    GitHub item, else ''. Each such line must name a condition: a line with an issue or PR
    reference is a hold on that item (a native link, or the forms of tangentswarm #1047)."""
    said = [m.group(1).strip(' \t\r>*_`-.:?') for m in BLOCKED_BY_LINE_RE.finditer(body or '')]
    if TEXT_HOLD_RE.search(body or '') or any(s.lower() in NO_CONDITION or ITEM_TEXT_RE.search(s) for s in said):
        return ''
    return '; '.join(said)


def history(gql, query, field, repo, n, before=None):
    """The nodes of a CONDITION_Q or UNLABELED_Q read of repo#n, newest first, page by page: the next
    page is read only when the caller needs it. An item that is not there, or more than HISTORY_PAGES
    pages, raises: a part of the history must never read as all of it (Codex on PR #1051).
    before: start at the page before this cursor."""
    owner, name = repo.split('/')
    for _ in range(HISTORY_PAGES):
        d = gql(query, owner=owner, name=name, n=int(n), **({'before': before} if before else {}))
        node = ((d or {}).get('repository') or {}).get('issueOrPullRequest')
        if not node:
            raise HoldError(f"{repo}#{n} could not be read")
        page = node.get(field) or {}
        yield from (x for x in reversed(page.get('nodes') or []) if x)
        info = page.get('pageInfo') or {}
        before = info.get('startCursor') if info.get('hasPreviousPage') else None
        if not before:
            return
    raise RuntimeError(f"{repo}#{n} has more than {HISTORY_PAGES} pages of {field}: not all are read")


def read_condition(gql, repo, n):
    """tangentswarm #1048: the condition that holds the issue repo#n, read now, or ''. Only the latest
    comment that makes a hold counts (a `Blocked by:` line, or the plain-text form of tangentswarm
    #1047), and not when that hold is over: a lift comment came after it, or the
    label came off after it (a new label needs a new comment)."""
    said, at = '', ''
    for c in history(gql, CONDITION_Q, 'comments', repo, n):
        body = c.get('body') or ''
        if LIFT_MARK in body:
            return ''
        if BLOCKED_BY_LINE_RE.search(body) or named_in(body, repo):  # "Blocked by #9" has no colon (#1047)
            said, at = condition_in(body), c.get('createdAt') or ''
            break
    if not said:
        return ''
    for e in history(gql, UNLABELED_Q, 'timelineItems', repo, n):
        if (e.get('createdAt') or '') <= at:
            break
        if is_blocked([(e.get('label') or {}).get('name')]):
            return ''
    return said


def ref(r):
    return f"{r[0]}#{r[1]}"


def hold_body(blockers, reason):
    lines = [HOLD_MARK, f"Merge held: this item has the `{LABEL}` label. A bot holds the merge until "
                        f"{'the blocker closes' if len(blockers) == 1 else 'every blocker closes'}.", '',
             f"Reason: {reason.strip()}", '']
    lines += [f"Blocked by: {ref(b)}" for b in blockers]
    lines += ['', 'The swarm lifts the hold when the blocker closes or merges.']
    return '\n'.join(lines)


def lift_body(blockers, states):
    said = ', '.join(f"{ref(b)} is {states[b].lower()}" for b in blockers)
    if DROPPED in states.values():
        said += (' (dropped: that PR is built on this one and waits for it, so this hold made a wait cycle, '
                 'tangentswarm #1068)')
    return (f"{LIFT_MARK}{_tag_mark(_tag(blockers))}\nHold lifted: {said}. The `{LABEL}` label is removed, and the card goes back into "
            "the normal flow: an issue in Blocked goes to Backlog and an issue in Backlog stays there for the "
            "pull (an issue that an open PR already closes goes to Active); a PR in Blocked goes to In Progress; a PR in a merge column gets the board owner bot's "
            "final check and merge.")


class Hold(NamedTuple):
    """tangentswarm #1052: the hold that the comments of an item make (read_hold)."""
    names: list     # [(repo, n)]: every blocker that a comment of this hold names
    lines: list     # those that a `Blocked by: owner/repo#N` line names (a native link can name them)
    unread: list    # the text of each `Blocked by:` line that names no item: a person ends that hold
    at: dict        # the latest comment that makes a hold, also when that hold is over, or None
    lifted: bool    # a lift comment (of the check or the follow) that names every blocker came after it


def _line_names(line, repo):
    """[(repo, n)] that one `Blocked by:` line names. The colon form with a bare #N counts for a PR too."""
    return named_in(line, repo) if repo else blockers_in(line)


def _said_in(body, repo=None, text=False):
    """([(repo, n)], [text]) of a hold comment: the blockers it names, and its `Blocked by:` lines that
    name none. Both empty: the comment makes no hold."""
    said = [(m.group(0), m.group(1).strip(' \t\r>*_`-.:?')) for m in BLOCKED_BY_LINE_RE.finditer(body)]
    found = list(dict.fromkeys((named_in(body, repo) if text else blockers_in(body))
                               + [b for line, _ in said for b in _line_names(line, repo)]))
    return found, [t for line, t in said if t.lower() not in NO_CONDITION and not _line_names(line, repo)]


def _lifted_in(body):
    """[(repo, n)] of the blockers that a lift comment says have ended."""
    return [(m.group(1), int(m.group(2))) for m in LIFTED_RE.finditer(body)]


def read_hold(comments, repo=None, text=False, offs=None):
    """tangentswarm #1052: the Hold of the item's comments (oldest first). Each comment adds its blockers
    to the hold; a later comment never drops an earlier one. A blocker leaves the hold when:
      - a lift comment names it and the label then came off. A lift comment alone is not enough: the
        removal can fail, or a new hold can stop it. A blocker that the lift comment does not name
        stays, and so does one that a comment names again before the removal;
      - a person took the label off (no lift comment before it): that ends the whole hold.
    offs: the times the label came off (label_changes). None: not known; then a new hold comment
    after a complete lift comment starts a new hold. repo: the item's repo, for a bare #N.
    text: the plain-text form "Blocked by #9" counts too (an issue, tangentswarm #1047).
    GitHub's times are whole seconds, so a removal and a comment can have the same one (Codex on PR
    #1057). Then the removal comes before a hold comment (it never erases a hold that can be newer) and
    after a lift comment (the swarm posts that one first)."""
    names, lines, unread = [], [], []
    at, lifted, pending, left = None, False, None, sorted(offs or ())

    def off():
        nonlocal pending
        gone, told = pending if pending is not None else (list(names), list(unread))
        names[:] = [b for b in names if b not in gone]
        lines[:] = [b for b in lines if b not in gone]
        unread[:] = [t for t in unread if t not in told]
        pending = None

    def off_until(at, same):
        while left and (left[0] < at or same and left[0] == at):
            left.pop(0)
            off()
    for c in comments or ():
        off_until(c.get('createdAt') or '', same=False)
        body = c.get('body') or ''
        if LIFT_MARK in body:
            said = _lifted_in(body) or list(names)
            pending = (said, list(unread))
            lifted = at is not None and all(b in said for b in names)
            continue
        if FOLLOW_LIFT_MARK in body:
            # it ends only the own blockers that it names (Codex on PR #1057); an older one names none
            said, told = pending or ([], [])
            said = said + _lifted_in(body)
            pending = (said, told)
            lifted = at is not None and all(b in said for b in names) and all(t in told for t in unread)
            continue
        found, other = _said_in(body, repo, text)
        if not found and not other:
            continue
        off_until(c.get('createdAt') or '', same=True)
        if lifted and offs is None:
            names, lines, unread, pending = [], [], [], None
        if pending is not None:  # named again after the lift comment: this lift does not end it
            pending = ([b for b in pending[0] if b not in found], [t for t in pending[1] if t not in other])
        names += [b for b in found if b not in names]
        lines += [b for b in blockers_in(body) if b not in lines]
        unread += [t for t in other if t not in unread]
        at, lifted = c, False
    for _ in left:
        off()
    return Hold(names, lines, unread, at, lifted)


def hold_state(comments, repo=None):
    """(blockers, latest hold comment, lifted) from the item's comments alone, oldest first
    (read_hold). repo: given for an issue, whose plain-text holds count too."""
    h = read_hold(comments, repo, text=bool(repo))
    return h.names, h.at, h.lifted


def label_changes(item):
    """([time], [time]): when the `blocked` label went on and came off the item, oldest first."""
    on, off = [], []
    for e in ((item or {}).get('timelineItems') or {}).get('nodes') or []:
        if e and is_blocked([(e.get('label') or {}).get('name')]):
            (on if e.get('__typename') == 'LabeledEvent' else off).append(e.get('createdAt') or '')
    return on, off


def _removals(item):
    """The id of each removal of the `blocked` label. Two of them can have the same time."""
    return [e.get('id') or e.get('createdAt') for e in ((item or {}).get('timelineItems') or {}).get('nodes') or []
            if e and e.get('__typename') != 'LabeledEvent' and is_blocked([(e.get('label') or {}).get('name')])]


def _names(node):
    return [x.get('name') for x in ((node or {}).get('labels') or {}).get('nodes') or []]


def _comments(node):
    return ((node or {}).get('comments') or {}).get('nodes') or []


def _closes(node, repo):
    """[(repo, n)] of the issues that the PR node closes (closingIssuesReferences)."""
    out = []
    for i in ((node or {}).get('closingIssuesReferences') or {}).get('nodes') or []:
        if i.get('number') is None:
            continue
        r = ((i.get('repository') or {}).get('nameWithOwner') or repo, int(i['number']))
        if r not in out:
            out.append(r)
    return out


# tangentswarm #623: the PR columns that make a lifted issue Active. Blocked too: a PR that
# follows its issue's hold (tangentswarm #607) is still in Blocked when the issue is lifted.
# The keys are board's (Pending is the Merging column); work_prs also takes their other names.
# tangentswarm #741: Merge Queue (a PR that waits for the Merging place) is work too.
WORK_PR_COLS = ('In Progress', 'Auto Review', 'Pre-Merge', 'Merge Queue', 'Needs Input', 'Ready', 'Pending', 'Human Review',
                'Blocked')


def work_prs(node, repo):
    """tangentswarm #623: [(repo, n)] of the open PRs that close the issue node (an ITEM_Q read)
    and whose card is on the issue's board in WORK_PR_COLS. A PR of another board, with no card,
    or in Deferred, Done or Canceled does not count."""
    from . import board
    b = board.for_repo(repo)
    if b is None:
        return []
    out = []
    for p in ((node or {}).get('closedByPullRequestsReferences') or {}).get('nodes') or []:
        if not p or p.get('number') is None or (p.get('state') or '') != 'OPEN':
            continue
        r = ((p.get('repository') or {}).get('nameWithOwner') or repo, int(p['number']))
        cols = [board.column(it.get('fieldValueByName'))
                for it in ((p.get('projectItems') or {}).get('nodes') or [])
                if (it.get('project') or {}).get('id') == b.id]
        if any(c in board.event_names(*WORK_PR_COLS) for c in cols) and r not in out:
            out.append(r)
    return out


WORK2 = 'work2'  # the side lane: never in Active (bin/active-gate, sanity rule active-work2)


def may_be_active(node):
    """tangentswarm #623 (Codex on PR #624): the issue node may go to Active after a lift. Not
    with the work2 label (it stays in its side lane), and not with the `blocked` label (a new hold
    came in after the lift read it). Labels are matched without case, as active-gate does."""
    names = {(x or '').lower() for x in _names(node)}
    return WORK2 not in names and not is_blocked(_names(node))


def card_of(node, repo):
    """(project item id, column) of the item's card on its repo's board, or (None, None)."""
    from . import board
    b = board.for_repo(repo)
    for it in ((node or {}).get('projectItems') or {}).get('nodes') or []:
        if b is not None and (it.get('project') or {}).get('id') == b.id:
            return it.get('id'), board.column(it.get('fieldValueByName'))
    return None, None


def card_now(gql, item, repo, n):
    """card_of(), and for an issue of a repo with another owner than its board's, the card read from
    the project itself: GitHub leaves it out of the issue's projectItems (tangentswarm #544)."""
    from . import board, boards
    card, col = card_of(item, repo)
    b = board.for_repo(repo)
    if card is None and (item or {}).get('__typename') == 'Issue' and boards.cross_owner(b, repo):
        return boards.content_item(gql, b, repo, n)
    return card, col


# -- the side effects -------------------------------------------------------------------------

def _gql():
    from . import hookgate
    return hookgate.gql


def _sh(argv):
    from . import tick
    return tick.sh(argv, check=True).stdout


def search_all(gql, query, q, pages=None):
    """Every node of a search (SEARCH_Q, LABELED_Q), all pages (Codex on PR #591: the first 100
    are not all of them). More than `pages` pages raises: a short list must never read as the
    whole list (the caller's read failed, it did not find nothing)."""
    pages = SEARCH_PAGES if pages is None else pages
    out, after = [], None
    for _ in range(pages):
        # the variable is $search, not $q: hr-gate's gql(q, **v) takes q as its own first
        # parameter, so q=... raised "got multiple values for argument 'q'" (tangentswarm #713)
        d = gql(query, search=q, **({'after': after} if after else {}))
        s = (d or {}).get('search') or {}
        out += [x for x in s.get('nodes') or [] if x]
        info = s.get('pageInfo') or {}
        after = info.get('endCursor') if info.get('hasNextPage') else None
        if not after:
            return out
    raise RuntimeError(f"the search has more than {pages} pages ({len(out)} items read): not all items are read")


def _alone(gql, item, repo, n):
    """Why the swarm leaves the item (a read_item answer) alone, or '' (a card of a tracking-only
    board that is not opted in, tangentswarm #1017)."""
    from . import board, tracking
    b = board.for_repo(repo)
    # ITEM_Q can cut the labels or the closing issues: no label there is read again (Codex on PR #1034)
    return tracking.why(b, repo, n) if tracking.seen_alone(gql, b, repo, n, tracking.labels_of(item), False) else ''


def _act_item(gql, repo, n):
    """read_item for a step that is right before an action: {} (not there) when the swarm leaves the item
    alone now, so the step stops as for an item that is gone (tangentswarm #1017, Codex on PR #1034).
    A rollback and a read of another item (a blocker) use read_item."""
    item = read_item(gql, repo, n)
    return {} if item and _alone(gql, item, repo, n) else item


def read_item(gql, repo, n, full=True):
    """The item as read now, {} when it is not there. Its comments and label changes are complete (every
    page, tangentswarm #1052); more than HISTORY_PAGES pages raises. full=False: the newest page only,
    for a read that does not need them (a blocker's state)."""
    owner, name = repo.split('/')
    d = gql(ITEM_Q, owner=owner, name=name, n=int(n))
    item = ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}
    if not item or not full:
        return item
    for field, query in (('comments', CONDITION_Q), ('timelineItems', LABELS_Q)):
        info = (item.get(field) or {}).get('pageInfo') or {}
        if info.get('hasPreviousPage'):
            older = list(history(gql, query, field, repo, n, before=info.get('startCursor')))
            item = dict(item, **{field: {'nodes': older[::-1] + (item[field].get('nodes') or [])}})
    return _without_put_back(item, repo, n)


def ensure_label(repo, sh=None):
    """Create the label on repo, or update its color and description (gh --force)."""
    (sh or _sh)(['gh', 'label', 'create', LABEL, '-R', repo, '--color', COLOR,
                 '--description', DESCRIPTION, '--force'])


def hold(repo, n, blockers, reason, gql=None, sh=None, dry=False):
    """Put the hold on repo#n (tangentswarm #590: never a comment-only hold). The hold is on the
    issue: repo#n itself, or each issue that the PR repo#n closes. In this order:
      - each of those issues gets a native "Blocked by" link to each blocker (a blocker that is
        a PR counts as the issues it closes: a link names an issue), read back to confirm;
      - each of those issues gets the label;
      - the comment with the blockers and the reason goes on repo#n, then its label.
    A fresh read confirms the labels. A failed step raises, and the item's label is never on
    without the link and the issue label. Returns a note line; raises HoldError when the input
    is wrong, a PR closes no issue, or a link or label did not stick."""
    gql, sh = gql or _gql(), sh or _sh
    blockers = [parse_ref(b) if isinstance(b, str) else (b[0], int(b[1])) for b in blockers or ()]
    if not blockers:
        raise HoldError('name at least one blocker (owner/repo#N)')
    if not (reason or '').strip():
        raise HoldError('give the reason in one or two sentences')
    if (repo, int(n)) in blockers:
        raise HoldError(f"{repo}#{n} cannot block itself")
    body = hold_body(blockers, reason)
    if dry:
        issues, by = hold_plan(gql, repo, n, blockers)
        return (f"would hold {repo}#{n}: blocked by {', '.join(ref(b) for b in blockers)} "
                f"(label and links on {', '.join(ref(i) for i in issues)})")
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):  # never between a check's reads and its lift (Codex on PR #302)
        # Codex on PR #591: the issues come from a read under the lock, right before the links.
        # A closing link that changed while the lock was awaited is read as it is now.
        issues, by = hold_plan(gql, repo, n, blockers)
        return _hold(repo, n, blockers, reason, body, gql, sh, issues, by)


def hold_plan(gql, repo, n, blockers):
    """(issues, by) of a hold of repo#n, read now: the issues that carry it (hold_issues) and the
    issues that the links name (blocker_issues). The blockers are read first and the item last,
    so the item's closing links are as fresh as they can be. Raises HoldError when the item is
    not open or not readable, or when an issue would block itself."""
    by = blocker_issues(gql, blockers)
    item = read_item(gql, repo, n)
    if not item:
        raise HoldError(f"{repo}#{n} could not be read")
    if item.get('state') != 'OPEN':
        raise HoldError(f"{repo}#{n} is {(item.get('state') or '?').lower()}: no hold")
    issues = hold_issues(item, repo, n)
    both = [ref(i) for i in issues if i in by]
    if both:
        raise HoldError(f"{', '.join(both)} cannot block itself")
    return issues, by


def _lock_key(repo, n):
    return f"blocked-check:{repo}#{int(n)}"


def hold_issues(item, repo, n):
    """tangentswarm #590, rule 1: [(repo, n)] of the issues that carry the hold of the item: the
    issue itself, or the issues that the PR closes. A PR that closes no issue: HoldError."""
    if (item or {}).get('__typename') != 'PullRequest':
        return [(repo, int(n))]
    got = _closes(item, repo)
    if not got:
        raise HoldError(f"{repo}#{n} is a PR that closes no issue: the hold goes on its issue "
                        "(tangentswarm #590). Add a closing link first, or hold the issue")
    return got


def blocker_issues(gql, blockers):
    """[(repo, n)] of the issues that the native links name: each blocker that is an issue, and
    for a blocker that is a PR the issues it closes. A blocker that cannot be read, or a PR that
    closes no issue, is a HoldError: nothing could clear that hold."""
    out = []
    for b in blockers:
        it = read_item(gql, b[0], b[1], full=False)
        if not it:
            raise HoldError(f"the blocker {ref(b)} could not be read")
        got = [b]
        if it.get('__typename') == 'PullRequest':
            got = _closes(it, b[0])
            if not got:
                raise HoldError(f"the blocker {ref(b)} is a PR that closes no issue: a \"Blocked by\" "
                                "link names an issue. Name the issue instead")
        out += [g for g in got if g not in out]
    return out


def issue_id(sh, r):
    """The REST id of the issue r (the dependencies API takes it, not the number)."""
    out = (sh(['gh', 'api', '-X', 'GET', f'repos/{r[0]}/issues/{int(r[1])}', '--jq', '.id']) or '').strip()
    if not out.isdigit():
        raise HoldError(f"the id of {ref(r)} could not be read")
    return int(out)


def link(sh, issue, by, ok=None):
    """Give the issue a native "Blocked by" link to each issue of by that it does not have, and
    confirm on a fresh read. An existing link is not made twice. A missing link is a HoldError.
    ok(issue, b) is asked last before each link is made; when it says no, nothing more is made."""
    from . import blockers as N
    have = N.fetch_states(issue[0], issue[1], sh=sh)
    made = []
    for b in [b for b in by if b not in have]:
        x = issue_id(sh, b)
        if ok is not None and not ok(issue, b):
            by = made  # only these must be there
            break
        sh(['gh', 'api', '-X', 'POST', f'repos/{issue[0]}/issues/{int(issue[1])}/dependencies/blocked_by',
            '-F', f'issue_id={x}'])
        made.append(b)
    if made:
        have = N.fetch_states(issue[0], issue[1], sh=sh)
        N.forget(issue[0], issue[1])  # the pickers read its blockers again
    missing = [ref(b) for b in by if b not in have]
    if missing:
        raise HoldError(f"{ref(issue)}: the \"Blocked by\" link to {', '.join(missing)} is not on it")
    return made


def link_comment(repo, n, gql=None, sh=None):
    """tangentswarm #1039: give the open item repo#n with the label the native "Blocked by" links
    that its hold comments name, under the item's lock (a hold or a lift of it never runs
    at the same time) and on fresh reads. Safe to run again. A failed read or link raises, and the
    next sweep tries again. Returns {'state', 'why'}: linked or skip."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):
        gql, sh = gql or _gql(), sh or _sh
        return _link_comment(repo, int(n), read_item(gql, repo, n), gql, sh)


def _link_comment(repo, n, item, gql, sh):
    """link_comment() of the item as just read; the caller has its lock. Codex on PR #1043: the
    lock does not hold back a person on GitHub, so the whole decision (_link_plan) is made again
    right before each link. A link that is not in the new plan is not made, and the pass ends."""
    what = f"{repo}#{n}"
    todo, why, bad = _link_plan(repo, n, item, gql, sh)
    made, stop = [], ''

    def ok(i, b):
        nonlocal stop
        now, no, _ = _link_plan(repo, n, read_item(gql, repo, n), gql, sh)
        stop = '' if (i, b) in now else f"{ref(i)} by {ref(b)} is not needed any more ({no or 'the hold changed'})"
        return not stop
    for i, b in todo:
        made += [f"{ref(i)} by {ref(x)}" for x in link(sh, i, [b], ok)]
        if stop:
            break
    if not made:
        return _res('skip', f"{what}: {stop or why}: no link made")
    notes = bad + ([stop] if stop else [])
    why = f"native \"Blocked by\" link made from the comment: {', '.join(made)}"
    _log('link', repo, n, [why] + notes)
    return _res('linked', f"{what}: {why}" + (f" ({'; '.join(notes)})" if notes else ''))


def _link_plan(repo, n, item, gql, sh):
    """([(issue, blocker)] to link now, why there is none, notes on blockers no link can name).
    The links go on the issue, or on each issue that a PR closes (hold_issues), and name each
    comment blocker that is open (a PR counts as the issues it closes). An item with an open native
    link that the comment does not name has its hold already: nothing is added. An open link that
    the comment does name can be the first half of a pass that failed, so the rest is made. The
    item is read again after the blockers, and the native links are read last. An item or an issue
    that the swarm leaves alone (a tracking-only board, tangentswarm #1017) gets no link."""
    from . import blockers as N, board, tracking
    if not item:
        raise HoldError(f"{repo}#{n} could not be read")
    alone = _alone(gql, item, repo, n)
    if alone:
        return [], alone, []
    if item.get('state') != 'OPEN' or not is_blocked(_names(item)):
        return [], f"it is not an open item with the {LABEL} label", []
    said = _hold_now(item, repo).lines  # the plain-text form makes no link (#1047)
    if not said:
        return [], 'it has no `Blocked by: owner/repo#N` comment', []
    try:
        issues = hold_issues(item, repo, n)
    except HoldError as e:
        return [], str(e), []
    states, by, bad = blocker_states(gql, said), [], []
    for b in said:
        if states[b] in ('CLOSED', 'MERGED'):
            continue
        if states[b] is None:  # a wrong name, or a failed read: the next sweep reads it again
            bad.append(f"the blocker {ref(b)} could not be read")
            continue
        try:  # one blocker that no link can name does not stop the others
            by += [x for x in blocker_issues(gql, [b]) if x not in by]
        except HoldError as e:
            bad.append(str(e))
    by = [b for b in by if b not in issues and (b in said or blocker_states(gql, [b])[b] == 'OPEN')]
    if not by:
        return [], '; '.join(bad) or 'its comment names no other open item', bad
    now = _act_item(gql, repo, n)
    if (now.get('state') != 'OPEN' or not is_blocked(_names(now)) or _current(now, repo) != _current(item, repo)
            or (now.get('__typename') == 'PullRequest' and _closes(now, repo) != issues)):
        return [], 'it changed during the reads; its own event or the next sweep looks again', bad
    # tangentswarm #1017: an issue that a PR closes can be on another board, or not opted in itself
    left = [i for i in issues if i != (repo, n) and tracking.read_alone(gql, board.for_repo(i[0]), i[0], i[1])]
    if len(left) == len(issues):
        return [], tracking.why(board.for_repo(left[0][0]), *left[0]), bad
    have = {i: N.fetch_states(i[0], i[1], sh=sh) for i in issues}
    other = sorted({ref(b) for h in have.values() for b, st in h.items()
                    if st != 'CLOSED' and b not in by and b not in said})
    if other:
        return [], f"it has an open native link to {', '.join(other)}", bad
    return [(i, b) for i in issues if i not in left for b in by if b not in have[i]], 'its native links are there', bad


def _label(sh, repo, n):
    sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/labels', '-f', f'labels[]={LABEL}'])


def _hold(repo, n, blockers, reason, body, gql, sh, issues=None, by=()):
    me = (repo, int(n))
    issues = [me] if issues is None else issues
    for r in sorted({i[0] for i in issues} | {repo}):
        ensure_label(r, sh)
    for i in issues:
        link(sh, i, by)
    for i in issues:
        if i != me and not is_blocked(_names(read_item(gql, i[0], i[1]))):
            _label(sh, i[0], i[1])
            if not is_blocked(_names(read_item(gql, i[0], i[1]))):
                raise HoldError(f"{ref(i)}: the {LABEL} label is not on it; {repo}#{n} is not held")
    # Codex on PR #591: the closing links (or the blockers' own) may have changed while the links
    # and labels were made. Read again right before the item's comment and label: when the plan
    # is not the same, the item is not held and no success is said. Run the hold again.
    try:
        now = hold_plan(gql, repo, n, blockers)
    except HoldError as e:
        raise HoldError(f"{e}; {repo}#{n} is not held")
    if (sorted(now[0]), sorted(now[1])) != (sorted(issues), sorted(by)):
        raise HoldError(f"{repo}#{n}: its closing links or its blockers changed during the hold "
                        f"(the hold is now on {', '.join(ref(i) for i in now[0])}, not "
                        f"{', '.join(ref(i) for i in issues)}); it is not held. Run the hold again")
    sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/comments', '-f', f'body={body}'])
    _label(sh, repo, n)
    if not is_blocked(_names(read_item(gql, repo, n))):
        raise HoldError(f"{repo}#{n}: the hold comment is posted, but the label is not on it")
    _log('hold', repo, n, [f"blocked by {', '.join(ref(b) for b in blockers)}: {reason.strip()[:200]}"])
    return f"{repo}#{n} held: blocked by {', '.join(ref(b) for b in blockers)}"


def blocker_states(gql, blockers):
    """{blocker: 'OPEN' | 'CLOSED' | 'MERGED' | None (not readable)}."""
    out = {}
    for b in blockers:
        try:
            out[b] = (read_item(gql, b[0], b[1], full=False) or {}).get('state') or None
        except Exception:
            out[b] = None
    return out


PR_OPEN = 'OPEN PULL REQUEST'  # tangentswarm #1047: the states of said_states
APPROVED = 'APPROVED'
UNMERGED = 'CLOSED WITHOUT A MERGE'
MISSING = 'NOT THERE'
DROPPED = 'DROPPED'  # tangentswarm #1068: a hold of a PR on the PR stacked on it, in a wait cycle (waitcycle)
ENDED = ('CLOSED', 'MERGED', APPROVED, DROPPED)


def approved(pr):
    """tangentswarm #1047: the PR node (an ITEM_Q read) has an approving review of its current head by a
    person who can write, and no open request for changes. An approval of an older head does not count."""
    got = ((pr or {}).get('latestOpinionatedReviews') or {}).get('nodes') or []
    return not any(x and x.get('state') == 'CHANGES_REQUESTED' for x in got) and bool(_approvals(pr))


def _approvals(pr):
    """The approving reviews of the PR node's current head."""
    return [x for x in ((pr or {}).get('latestOpinionatedReviews') or {}).get('nodes') or []
            if x and x.get('state') == 'APPROVED' and pr.get('headRefOid')
            and (x.get('commit') or {}).get('oid') == pr['headRefOid']]


def _with_drops(repo, n, states):
    """The {blocker: state} of a hold that repo#n carries, with the holds that waitcycle dropped as DROPPED."""
    from . import waitcycle
    gone = waitcycle.drops()
    return {b: DROPPED if ((repo, int(n)), b) in gone and st not in ENDED else st for b, st in states.items()}


def said_states(gql, repo, n, item, offs=None):
    """tangentswarm #1047: {blocker: state} of every blocker that the hold comments of the issue
    name (read_hold), read now. None is left out: a state that is not in ENDED holds the issue.
      PR_OPEN    an open PR that no native link can name: one of the plain-text form, or one that
                 closes no other open issue. APPROVED when it is approved (approved());
      UNMERGED   a PR of the plain-text form that is closed without a merge;
      MISSING    GitHub says it is not there (or not for us to read);
      None       the read failed: unknown;
      else       the state on GitHub. A rate limit raises."""
    from . import ghretry, gqlmeter
    hold = _hold_now(item, repo, offs)
    lines, out = hold.lines, {}
    for b in hold.names:
        try:
            x = read_item(gql, b[0], b[1], full=False)
        except gqlmeter.RateLimited:
            raise
        except Exception as e:
            out[b] = MISSING if ghretry.not_found(e) or 'Could not resolve to' in str(e) else None
            continue
        st = out[b] = (x or {}).get('state') or MISSING
        if (x or {}).get('__typename') != 'PullRequest':
            continue
        if st == 'CLOSED' and b not in lines:
            out[b] = UNMERGED
        elif st == 'OPEN' and (b not in lines or not any(i != (repo, int(n)) for i in _open_closes(x, b[0]))):
            out[b] = APPROVED if approved(x) else PR_OPEN
    return _with_drops(repo, n, out)


def native_states(sh, repo, n, item):
    """tangentswarm #431: {blocker: 'OPEN' | 'CLOSED'} of the native "Blocked by" relationships
    of repo#n and, for a PR, of each issue it closes (the source of truth; the comment lines are
    the fallback). The item itself is never its own blocker. A failed read raises."""
    from . import blockers as N
    out = {}
    for r in [(repo, int(n))] + (_closes(item, repo) if (item or {}).get('__typename') == 'PullRequest' else []):
        for b, st in _with_drops(r[0], r[1], N.fetch_states(r[0], r[1], sh=sh)).items():
            if b != (repo, int(n)) and (b not in out or out[b] in ENDED):
                out[b] = st
    return out


class Blockers(NamedTuple):
    """tangentswarm #1052: all that can hold an item, read now (all_blockers)."""
    states: dict   # {blocker: state}; a state that is not in ENDED holds the item
    native: dict   # those with a native link: {blocker: 'OPEN' | 'CLOSED'}
    said: list     # those that the item's own hold comments name
    unread: list   # `Blocked by:` lines that name no item
    now: list      # those that a comment of this hold names: said, and for a PR those that a comment on an
    #                issue it closes named since the label last came off the PR

    def open(self):
        """The text of each blocker that holds the item now. Empty: nothing does."""
        notes = {None: ' (not readable)', MISSING: ' (not readable)',
                 UNMERGED: ' (a pull request closed without a merge)'}
        return ([ref(b) + notes.get(st, '') for b, st in self.states.items() if st not in ENDED]
                + [f'"{t[:120]}" (a person ends this hold)' for t in self.unread])


def all_blockers(gql, sh, repo, n, item, offs=None):
    """tangentswarm #1052: the one full set of blockers of repo#n (Blockers), for each step that takes
    the label off or moves the card of a lift:
      - the native links of the item and, for a PR, of each issue it closes (native_states);
      - every `Blocked by:` comment of the current hold of the item (read_hold), and of each issue
        that a PR closes. A lift comment ends the hold of an issue that has no label.
    An item that the PR closes itself is no blocker when only a comment names it: it closes with the merge.
    When two sources name one blocker, a state that holds wins. A read that fails raises: unknown is not
    "no blocker". offs: as in _hold_now, for the item itself."""
    native = native_states(sh, repo, n, item)
    hold = _hold_now(item, repo, offs)
    issue = item.get('__typename') == 'Issue'
    states = said_states(gql, repo, n, item, offs) if issue else \
        _with_drops(repo, n, blocker_states(gql, hold.names))
    unread, named = list(hold.unread), list(hold.names)
    off = max(label_changes(item)[1] if offs is None else offs, default='')

    def add(more):
        for b, st in more.items():
            if b not in states or (states[b] in ENDED and st not in ENDED):
                states[b] = st
    add(native)
    mine = [] if issue else _closes(item, repo)
    for i in mine:
        node = read_item(gql, i[0], i[1])
        if not node:
            raise RuntimeError(f"{ref(i)}, which it closes, could not be read")
        its = _hold_now(node, i[0])
        if its.lifted and not is_blocked(_names(node)):
            continue
        add({b: st for b, st in said_states(gql, i[0], i[1], node).items() if b not in mine + [(repo, int(n))]})
        unread += [t for t in its.unread if t not in unread]
        new = [c for c in _comments(node) if (c.get('createdAt') or '') >= off]
        named += [b for b in _hold_now(dict(node, comments={'nodes': new}), i[0]).names if b in states and b not in named]
    return Blockers(states, native, hold.names, unread, named)


def _holds(gql, sh, repo, n, item, offs=None):
    """True when a fresh read shows a blocker that holds the item, or the read fails."""
    try:
        return bool(all_blockers(gql, sh, repo, n, item, offs).open())
    except Exception:
        return True


def _ended_since(gql, blockers, at):
    """True when one of blockers ended at the time `at` or later: it closed, or the approval of its
    current head came (an approved PR is still open, so it has no closedAt: Codex on PR #1057)."""
    def ended(x):
        return max([x.get('closedAt') or ''] + ([r.get('submittedAt') or '' for r in _approvals(x)] if approved(x) else []))
    return any(ended(read_item(gql, b[0], b[1], full=False)) >= at for b in blockers)


_held_said = {}  # (repo, n) -> what this process logged last of its open blockers


def _log_held(repo, n, open_):
    """Log every blocker that is left, once for each new set (the sweep comes each SWEEP_EVERY s)."""
    if _held_said.get((repo, int(n))) != open_:
        _held_said[(repo, int(n))] = open_
        _log('held', repo, n, ['still blocked by ' + ', '.join(open_)])


def check(repo, n, gql=None, sh=None, wake=None, dry=False):
    """Lift the hold of repo#n when every blocker is closed or merged: the native "Blocked by"
    relationships of the item and of the issues a PR closes (tangentswarm #431), and the
    blockers of its hold comments (the fallback; all_blockers, tangentswarm #1052). A hold of an issue on a PR that no link can
    name ends when that PR is approved too (said_states, tangentswarm #1047). Every step reads fresh
    state first.
    Returns {'state', 'why'}: state is lifted, held, no-hold or error."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):  # the webhook, the daemon and hold(): one at a time
        return _check(repo, n, gql or _gql(), sh or _sh, wake, dry)


def _check(repo, n, gql, sh, wake, dry):
    what = f"{repo}#{n}"
    item = read_item(gql, repo, n)
    if not item:
        return _res('error', f"{what} could not be read")
    if item.get('state') != 'OPEN':
        return _res('no-hold', f"{what} is {(item.get('state') or '?').lower()}")
    alone = _alone(gql, item, repo, n)
    if alone:
        return _res('no-hold', alone)
    if not is_blocked(_names(item)):
        return _res('no-hold', f"{what} has no {LABEL} label")
    ons, offs = label_changes(item)
    at = _hold_now(item, repo).at
    try:
        found = all_blockers(gql, sh, repo, n, item)
    except Exception as e:
        return _res('error', f"{what}: its blockers could not be read ({type(e).__name__}: {str(e)[:120]}); "
                             "the next pass tries again")
    states, said, unread = found.states, found.said, found.unread
    blockers = list(states)
    if not blockers and not unread:
        return _res('held', f"{what} has the {LABEL} label but no native blocker and no "
                            "`Blocked by: owner/repo#N` comment: left as is")
    open_ = found.open()
    if open_:
        why = f"{what} stays held: {', '.join(open_)} not closed"
        if not dry:
            _log_held(repo, n, open_)
        # tangentswarm #1039: the backstop of the label and comment events. An issue whose native
        # links cover its comment (the usual hold) needs no more reads.
        if said and not dry and (item.get('__typename') == 'PullRequest' or any(b not in found.native for b in said)):
            try:
                r = _link_comment(repo, int(n), item, gql, sh)
                why += f"; {r['why']}" if r['state'] == 'linked' else ''
            except Exception as e:
                why += (f"; its native link could not be made ({type(e).__name__}: {str(e)[:120]}): "
                        "the next pass tries again")
        return _res('held', why)
    # tangentswarm #1052 (platform #1334): the label was put on after every one of these ended, and no
    # comment of this hold names a blocker. So it waits for something else, for example an order that is
    # written only in words. The old, closed links must not lift it.
    try:
        old = bool(ons) and not found.now and DROPPED not in states.values() and not _ended_since(gql, blockers, ons[-1])
    except Exception as e:
        return _res('error', f"{what}: its blockers could not be read ({type(e).__name__}: {str(e)[:120]}); "
                             "the next pass tries again")
    if old:
        why = (f"{what}: the {LABEL} label was added after {', '.join(ref(b) for b in blockers)} ended, and nothing "
               "since names a blocker: left as is. Add a native \"Blocked by\" link or a `Blocked by: owner/repo#N` "
               "comment, or remove the label by hand")
        if not dry:
            _log_held(repo, n, ['a blocker that no link or `Blocked by:` comment names'])
        return _res('held', why)
    ended = f"{', '.join(ref(b) for b in blockers)} {'closed or approved' if APPROVED in states.values() else 'closed'}" \
        + (' (or the hold was dropped: a wait cycle)' if DROPPED in states.values() else '')
    if dry:
        return _res('lifted', f"would lift the hold of {what}: {ended}")
    hold_id = _hold_id(at)
    changed = f"{what}: the hold changed during the check; the next pass checks it again"
    # Codex on PR #302: a person or bot may post a new hold (an open blocker) while the blockers
    # are read. Each step below reads the item again and goes on only for the same hold.
    # tangentswarm #431 (Codex on PR #436): the hold is the comment blockers and the native
    # blockers. Each step checks both on a fresh read: a native blocker added at any time
    # before the label removal holds it, also on a retry whose lift comment is already posted.
    # tangentswarm #1047: and the blockers of the comment of an issue: an approval can be gone.
    # tangentswarm #1052: the full set (all_blockers). The removals read at the start are the ones that
    # count, so this lift's own removal does not read as the end of the hold it checks.
    def stale(now):
        return _current(now, repo, offs) != (hold_id, said, []) or _holds(gql, sh, repo, n, now, offs)

    tag = _tag(blockers)
    now = _act_item(gql, repo, n)
    if stale(now):
        return _res('held', changed)
    if not _lifted(now, said, tag, repo, offs, ons):
        sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{int(n)}/comments', '-f',
            f'body={lift_body(blockers, states)}'])
        now = _act_item(gql, repo, n)
        if stale(now):
            return _res('held', changed)
    key = f"blocked-lift:{repo}#{int(n)}:{tag}:{hold_id}"
    # Codex on PR #302: the wake is kept on disk before the label goes, so a failure after the
    # removal cannot lose it (the label-free item is not found by the next search)
    keep_wake(repo, int(n), blockers, item.get('headRefOid'), key)
    if is_blocked(_names(now)):
        own_unlabel(repo, n)  # tangentswarm #465: its `unlabeled` event is this lift, not a person's
        try:
            sh(['gh', 'api', '-X', 'DELETE', f'repos/{repo}/issues/{int(n)}/labels/{LABEL}'])
        except Exception as e:
            if is_blocked(_names(read_item(gql, repo, n))):
                drop_own_unlabel(repo, n)  # Codex on PR #468: no removal, so no own event to hide
                return _res('error', f"{what}: the label removal failed ({type(e).__name__}: {str(e)[:120]}); "
                                     "the next pass tries again")
    now = read_item(gql, repo, n)
    if stale(now):  # a new hold came in just before the removal: put it back
        drop_wake(key)
        if not is_blocked(_names(now)):
            _label(sh, repo, n)
            _put_back(repo, n, now, item)
        # Codex on PR #468: the label is on again, so a late own event finds it on (unlabeled
        # reads it fresh) and a later removal by a person is his, not hidden by this record
        drop_own_unlabel(repo, n)
        return _res('held', changed)
    if is_blocked(_names(now)):
        drop_own_unlabel(repo, n)  # Codex on PR #468: the removal did not take
        return _res('error', f"{what}: the {LABEL} label is still on it; the next pass tries again")
    try:
        note = send_wake(key, wake, gql, sh)
    except HeldAgain as e:
        return _res('held', str(e))
    forget_put_back(repo, n)
    _held_said.pop((repo, int(n)), None)
    _log('lift', repo, n, [ended, note])
    return _res('lifted', f"{what}: hold lifted ({ended}); {note}")


def _tag_mark(tag):
    return f"<!-- swarm-blocked-lift-tag:{tag} -->"


def _lifted(item, said, tag, repo, offs, ons):
    """True when the lift comment of this hold is already posted. A hold with a comment: a lift
    comment after it that names every blocker (read_hold). A native-only hold: a lift comment marked
    with the tag of the same blocker set (Codex on PR #436: else each retry posts one), and not
    from before the label went on last (that one is of an older hold)."""
    if said:
        return _hold_now(item, repo, offs).lifted
    return any(_tag_mark(tag) in (c.get('body') or '') and (c.get('createdAt') or '') >= (ons[-1] if ons else '')
               for c in _comments(item))


def _hold_id(at):
    return (at or {}).get('id') or (at or {}).get('createdAt') or ''


def _tag(blockers):
    """A short tag of the blocker set: a later hold by other native blockers gets its own wake
    key, even with no hold comment."""
    import hashlib
    return hashlib.sha1(','.join(sorted(ref(b) for b in blockers)).encode()).hexdigest()[:10]


def _hold_now(item, repo, offs=None):
    """read_hold() of the item node: every reader of its current hold uses this one. The plain-text
    form counts for an issue only (tangentswarm #1047). offs: the label removals to count (a lift
    passes those before its own removal); default: all that the item has."""
    return read_hold(_comments(item), repo, (item or {}).get('__typename') == 'Issue',
                     label_changes(item)[1] if offs is None else offs)


def _current(item, repo, offs=None):
    """(hold comment id, blockers, other hold text) of the hold of the item as read now."""
    h = _hold_now(item, repo, offs)
    return _hold_id(h.at), h.names, h.unread


# -- the kept wakes: on disk from before the label removal until the wake is sent ---------------

def wake_dir():
    from . import alerts
    return Path(alerts.STATE).with_name('blocked-wakes')  # read at call time: tests move STATE


def _wake_path(key):
    import hashlib
    return wake_dir() / (hashlib.sha1(key.encode()).hexdigest()[:20] + '.json')


def keep_wake(repo, n, blockers, head, key):
    """Write the wake (atomic: temp file and rename) before the label is removed."""
    import json
    path = _wake_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps({'repo': repo, 'n': int(n), 'blockers': [ref(b) for b in blockers],
                               'head': head, 'key': key}))
    os.replace(tmp, path)


def drop_wake(key):
    _wake_path(key).unlink(missing_ok=True)


def wake_kept(repo, n):
    """True when a kept wake of repo#n is on disk: a lift that is not finished yet."""
    import json
    d = wake_dir()
    for path in d.glob('*.json') if d.is_dir() else []:
        try:
            x = json.loads(path.read_text())
            if (x['repo'], int(x['n'])) == (repo, int(n)):
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


class HeldAgain(Exception):
    """tangentswarm #1052: a blocker is open right before the card of a lift moves. The label is on again."""


def send_wake(key, wake=None, gql=None, sh=None):
    """Send the kept wake of key; it leaves the disk only when the wake returned (sent, or kept
    by the exception wake). An error leaves it for retry_wakes. When next_step finds the item held
    (HeldAgain), the label goes back on, the wake is dropped, and HeldAgain goes to the caller, who has
    the item's lock. A label that cannot be put back leaves the wake, so the next pass does this again."""
    import json
    path = _wake_path(key)
    x = json.loads(path.read_text())
    if wake is None:
        def wake(*a):
            return next_step(*a, gql=gql, sh=sh)
    try:
        note = wake(x['repo'], int(x['n']), [parse_ref(b) for b in x['blockers']], x.get('head'), key)
    except HeldAgain as e:
        if not is_blocked(_names(read_item(gql or _gql(), x['repo'], x['n']))):
            _label(sh or _sh, x['repo'], x['n'])
        drop_wake(key)
        _log('held', x['repo'], x['n'], [str(e)])
        raise
    drop_wake(key)
    return note


def retry_wakes(gql=None, wake=None, dry=False, sh=None):
    """Send each kept wake again (the sweep runs this first). Each one runs under the item's
    lock (the same as check() and hold()) and on a fresh read (Codex on PR #302):
      - the item is closed: the wake is dropped;
      - the latest hold is not the one the wake was kept for (a new hold, even one whose label
        is not on yet): the wake is dropped; the new hold gets its own wake when it lifts;
      - the item has the label of that same hold (the removal failed): it stays kept, and
        check() finishes it;
      - else the wake is sent.
    dry: only say what it would do; nothing is sent or dropped. Returns the notes."""
    import json
    from . import alerts
    d, out = wake_dir(), []
    for path in sorted(d.glob('*.json')) if d.is_dir() else []:
        try:
            x = json.loads(path.read_text())
            repo, n, key = x['repo'], int(x['n']), x['key']
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        try:
            with alerts.once_lock(_lock_key(repo, n)):
                out += _retry_wake(gql or _gql(), repo, n, key, wake, dry, sh)
        except Exception as e:
            out.append(f"{repo}#{n}: kept wake failed: {type(e).__name__}: {str(e)[:120]}")
    return out


def _retry_wake(gql, repo, n, key, wake, dry, sh=None):
    item = read_item(gql, repo, n)
    would = 'would be ' if dry else 'is '
    if not item or item.get('state') != 'OPEN':
        if not dry:
            drop_wake(key)
        return [f"{repo}#{n}: closed; its kept wake {would}dropped"]
    if _current(item, repo)[0] != key.rsplit(':', 1)[-1]:
        if not dry:
            drop_wake(key)
        return [f"{repo}#{n}: held again by a new hold; the old kept wake {would}dropped"]
    if is_blocked(_names(item)):
        return []
    try:
        return [f"{repo}#{n}: kept wake: " + ('would be sent' if dry else send_wake(key, wake, gql, sh))]
    except HeldAgain as e:
        return [f"{e}; its kept wake is dropped"]


UNLABEL_KEY = 'blocked-unlabel:'  # the wake keys of a label that a person removed
NO_WAKE_COLS = ('In Progress', 'Needs Input')  # a PR here is still a worker's: no merge wake


def _reviewed(gql, repo, n):
    """The head of the PR repo#n when Codex is clean on it and GitHub sees no conflict, else ''."""
    from . import advance
    d = advance.codex_details(gql, n, repo)
    return (d.get('headRefOid') or '') if d.get('mergeable') != 'CONFLICTING' and advance.codex_clean(d) else ''


def _freed_step(gql, sh, repo, n, card, move, ready):
    """tangentswarm #1068: the next step of a reviewed PR in Blocked whose hold on its own stacked child was
    dropped: Auto Review, then ready for review. The dropped hold sends it through no new round with its
    worker. The move comes first, since a PR that is marked ready in Blocked is made a draft again. The
    blockers and the card are read again after the move: a PR that is held again goes back to Blocked
    (HeldAgain), and one that someone moved is left alone. A failed mark is tried again from Auto Review."""
    from . import board
    move(repo, n, 'pr', card, board.AUTO_REVIEW, board.BLOCKED)
    try:
        return _freed_ready(gql, sh, repo, n, ready)
    except HeldAgain:
        now = _act_item(gql, repo, n)
        card, col = card_now(gql, now, repo, n) if now and now.get('state') == 'OPEN' else (None, None)
        if col == board.AUTO_REVIEW:
            move(repo, n, 'pr', card, board.BLOCKED, col)
        raise


def _freed_ready(gql, sh, repo, n, ready):
    """Mark the freed PR repo#n ready, when a read right before it shows an open PR in Auto Review that
    nothing holds (_still_free raises HeldAgain)."""
    from . import board, draftq
    item = _act_item(gql, repo, n)
    if item and item.get('state') == 'OPEN':
        item, _, col = _still_free(gql, sh, repo, n, item)
    if not item or item.get('state') != 'OPEN' or col != board.AUTO_REVIEW:
        return f"{repo}#{n} closed or left {board.AUTO_REVIEW}: not marked ready"
    (ready or draftq.mark_ready)(repo, n)
    return f"{repo}#{n} is in {board.AUTO_REVIEW}, marked ready: its hold on the PR stacked on it was dropped"


def next_step(repo, n, blockers, head, key, gql=None, move=None, owner=None, resume=None, sh=None,
              ready=None, reviewed=None):
    """tangentswarm #431: what follows a lift, from a fresh read of the card (the label is off).
      - an issue in Blocked goes to Backlog; an issue in Backlog (or any other column) stays, and
        the pull picks it like any other unblocked Backlog card (its cached blocker read is
        dropped, so the next pick reads it again);
      - tangentswarm #623: an issue in Blocked or Backlog with an open PR on its board that
        closes it (work_prs: the PR in a flow column or in Blocked) and no work2 or `blocked`
        label (may_be_active) goes to Active, as the
        workflow rule issue-not-active says. The pull must not start a second worker for it,
        and active-gate --promote-missing runs only after a Project 4 merge;
      - a PR in Blocked goes to In Progress, the normal flow, and a PR in In Progress stays: its
        worker is resumed, or started when it has none (resume_worker, tangentswarm #465);
      - a PR in Needs Input is left to its worker (it waits for an answer);
      - a PR in a merge column (or with no card) gets the final-check wake (wake_owner).
    tangentswarm #1052: the full set of blockers (all_blockers) is read right before that step, and the
    item again after it. An open one, or the label on again, raises HeldAgain: no move and no wake. Not
    for a label that a person removed: the blockers open then are that person's override.
    A failed read, move or worker start raises: the kept wake stays on disk and the next sweep tries
    again (the move is not made twice: the column is read fresh; the start is once per key).
    Returns a note line."""
    from . import blockers as N, board
    gql = gql or _gql()
    item = read_item(gql, repo, n)
    if not item or item.get('state') != 'OPEN':
        return f"{repo}#{n} is {((item or {}).get('state') or 'gone').lower()}: no next step"
    alone = _alone(gql, item, repo, n)  # tangentswarm #1017: a wake that was kept, and the card was opted out since
    if alone:
        return alone
    kind = 'pr' if item.get('__typename') == 'PullRequest' else 'issue'
    card, col = card_now(gql, item, repo, n)
    if key.startswith(UNHELD_KEY) and (col not in (board.BLOCKED, board.IN_PROGRESS) or is_blocked(_names(item))):
        # tangentswarm #847: no hold was lifted, so a PR that moved on gets no merge wake
        return f"{repo}#{n} is in {col or 'no column'} now or is held: left as it is"
    if key.startswith(UNHELD_KEY):
        return _return_unheld(repo, n, col, key, gql, sh or _sh, move or _move, resume or resume_worker)
    if not key.startswith(UNLABEL_KEY):
        item, card, col = _still_free(gql, sh or _sh, repo, n, item)
        if not item:
            return f"{repo}#{n} closed or left the swarm: no next step"
    if kind == 'issue':
        N.forget(repo, n)
        prs = work_prs(item, repo) if col in (board.BLOCKED, board.BACKLOG) and may_be_active(item) else []
        if prs:
            (move or _move)(repo, n, kind, card, board.ACTIVE, col)
            return (f"moved {repo}#{n} {col} -> Active: open PR "
                    + ', '.join(ref(p) for p in prs) + " closes it")
        if col == board.BLOCKED:
            from . import kept  # tangentswarm #981: an open PR keeps its work: no new worker
            if not kept.unless_held(repo, n, lambda: (move or _move)(repo, n, kind, card, board.BACKLOG, col))[0]:
                (move or _move)(repo, n, kind, card, board.ACTIVE, col)
                return f"moved {repo}#{n} Blocked -> Active: an open PR keeps its work"
            return f"moved {repo}#{n} Blocked -> Backlog for the pull"
        return f"{repo}#{n} stays in {col or 'no column'}; the pull may pick it"
    from . import waitcycle
    if not key.startswith(UNLABEL_KEY) and waitcycle.freed(repo, n):  # tangentswarm #1068
        if col == board.AUTO_REVIEW:
            return _freed_ready(gql, sh or _sh, repo, n, ready)
        if col == board.BLOCKED:
            head = (reviewed or _reviewed)(gql, repo, n)
            # the review read takes time: each step below, the usual one too, needs the card and the blockers now
            item, card, col = _still_free(gql, sh or _sh, repo, n, _act_item(gql, repo, n) or {})
            if not item:
                return f"{repo}#{n} closed or left the swarm: no next step"
            if col == board.BLOCKED and head and item.get('headRefOid') == head and waitcycle.freed(repo, n):
                return _freed_step(gql, sh or _sh, repo, n, card, move or _move, ready)
    if col == board.BLOCKED:
        (move or _move)(repo, n, kind, card, board.IN_PROGRESS, col)
        if not _act_item(gql, repo, n):  # opted out during the move
            return f"moved {repo}#{n} Blocked -> In Progress; its worker is not resumed: it is not opted in now"
        note = (resume or resume_worker)(repo, n, item, _why(blockers), key)
        return f"moved {repo}#{n} Blocked -> In Progress; {note}"
    if col == board.IN_PROGRESS:
        return f"{repo}#{n} stays in {col}; " + (resume or resume_worker)(repo, n, item, _why(blockers), key)
    if col in NO_WAKE_COLS:
        return f"{repo}#{n} stays in {col} with its worker"
    return (owner or wake_owner)(repo, n, blockers, head or item.get('headRefOid'), key)


def _still_free(gql, sh, repo, n, item):
    """tangentswarm #1052: (item, card, column) for the next step of a lift, read after its blockers, or
    HeldAgain when one holds it now. ({}, None, None): it closed meanwhile. An item that changed during
    the blocker reads is read again with its blockers; one that does not settle raises."""
    what = f"{repo}#{n}"
    for _ in range(3):
        if is_blocked(_names(item)):
            raise HeldAgain(f"{what} has the {LABEL} label again: it stays held")
        open_ = all_blockers(gql, sh, repo, n, item).open()
        if open_:
            raise HeldAgain(f"{what} is held again: {', '.join(open_)} not closed")
        now = _act_item(gql, repo, n)
        if not now or now.get('state') != 'OPEN':
            return {}, None, None
        same = _unheld_seen(now, repo) == _unheld_seen(item, repo)
        item = now
        if same:
            return (item, *card_now(gql, item, repo, n))
    raise RuntimeError(f"{what} changed during the read of its blockers; the next pass tries again")


def _why(blockers):
    return (f"{', '.join(ref(b) for b in blockers)} closed" if blockers
            else f"the {LABEL} label was removed by hand")


def resume_text(repo, n, why):
    return (f"Coordinator: {repo}#{n}: the {LABEL} hold is lifted ({why}). Go on with the work: rebase on "
            "the base branch if a blocker changed it, finish the work with tests, run the checks and push, "
            "then mark the PR ready and report as your brief says.")


def resume_worker(repo, n, item, why, key, p4=None, p6=None):
    """tangentswarm #465: after a lift, the worker of PR repo#n (In Progress) gets the work back
    at once, with no wait for the idle sweep: its live or parked Claude gets one line, and a PR
    with no worker gets a new one. Once per key (the lift): a retry of a kept wake after a
    start does not start a second worker. The mark is set only after the start or resume
    returned; a failure raises, and the kept wake is tried again.
      - platform (Project 4): Flow.hand_off, the relay path of the swarm (slots.revive; with no
        worktree or window, a worker start with the relay as its brief, slots.start_later);
      - a board that runs the swarm flow (Project 6): _resume_p6.
    Returns a note line."""
    from . import alerts, board, slots
    once = f"{key}:worker"
    st = alerts.state()
    with alerts.once_lock(once):
        if alerts.done_now(st, once):
            return f"the worker of {repo}#{n} was resumed or started before"
        text = unheld_text(repo, n) if key.startswith(UNHELD_KEY) else resume_text(repo, n, why)
        if repo == slots.REPO:
            note = (p4 or _resume_p4)(int(n), item.get('headRefName') or '', text)
        elif board.is_flow_repo(repo):
            # by hand (an unlabel key): the open blockers now are his override (Codex on PR #468)
            note = (p6 or _resume_p6)(repo, int(n), item, text, manual=key.startswith(UNLABEL_KEY))
        else:
            return f"{repo}#{n}: its board has no swarm worker; no worker started"
        st.mark(once)
    return note


def _resume_p4(n, branch, text):
    from . import flow
    relay = flow.RELAY_DIR / f"relay-{int(n)}-unblocked.md"
    relay.write_text(text + '\n')
    ok, said = flow.Flow(dry_run=False, out=lambda line: None, g={}).hand_off(
        {'number': int(n), 'branch': branch}, text, relay)
    return f"its worker: {said}"


def _resume_p6(repo, n, item, text, manual=False, has_worker=None, revive=None, launch=None, opened=None,
               launch_pr=None):
    """A Project 6 PR: a live or parked Claude (slots.revive_p6) gets the line; a refused send
    raises (retried: never a second worker beside one that exists). With no worker at all,
    read right before the start, tslaunch starts one on the PR's branch for the issue it
    closes, with a brief that points at the launch brief. A PR that closes no issue of its repo
    gets a launch keyed by the PR (tangentswarm #474; launch_pr(repo, n): for tests)."""
    from . import blockers, tslaunch, slots
    branch = item.get('headRefName') or slots.gh_pr_branch(repo, n)  # a failed read raises: retried
    if not branch:
        raise RuntimeError(f"{repo}#{n}: its head branch is not known: no worker started")
    if (has_worker or _p6_has_worker)(repo, n, branch):
        lines = []
        rc = (revive or slots.revive_p6)(repo, n, text, out=lines.append, branch_of=lambda r, x: branch)
        said = lines[-1] if lines else f'rc={rc}'
        if rc != 0:
            raise RuntimeError(f"{repo}#{n}: the resume of its worker was refused: {said}")
        return f"its worker: {said}"
    issues = [(i['number'], i.get('title') or '') for i in
              ((item.get('closingIssuesReferences') or {}).get('nodes') or [])
              if i.get('number') and ((i.get('repository') or {}).get('nameWithOwner') or repo) == repo]
    if not issues:
        if launch_pr is not None:
            return launch_pr(repo, n)
        if (repo, int(n)) in tslaunch.spooled():
            return f"a launch of PR {repo}#{n} is on its way already"
        from . import noissue
        path = write_brief(repo, n, branch, item.get('url') or '', issues, text, no_issue=noissue.exempt(item))
        tslaunch.queue_pr(repo, n, f"PR #{n}", str(path), by=tslaunch.UNBLOCKED)
        return f"no worker and no issue of {repo} closed: tslaunch of PR {repo}#{n} queued with brief {path}"
    i, title = issues[0]
    # Codex on PR #468: a removal by hand overrides only the blockers open now; the launch-time
    # check still holds the launch for any other (a new one). A lift overrides none (all closed).
    allow = (opened or (lambda r, x: blockers.open_blockers(r, x, max_age=0)))(repo, i) if manual else []
    if launch is None:
        if (repo, int(i)) in tslaunch.spooled():
            return f"a launch of {repo}#{i} is on its way already"
        path = write_brief(repo, n, branch, item.get('url') or '', issues, text)
        tslaunch.queue(repo, i, title, brief=str(path), by=tslaunch.UNBLOCKED, allow=allow)
        return f"no worker: tslaunch of {repo}#{i} queued with brief {path}"
    return launch(repo, i, title, allow)


def _p6_has_worker(repo, n, branch):
    """True when PR repo#n has a live Claude, a parked session or a cloud worker (read now)."""
    from . import cloudworkers, parking, slots
    if cloudworkers.can_take(repo, n=n):  # tangentswarm #1030: it runs, or its thread can be resumed
        return True
    if slots.p6_worker(repo, branch, recover=True)[0] is not None:
        return True
    if parking.find_of_pr(repo=repo, branch=branch) or slots.closed_record(repo, n, branch):
        return True
    return bool(cloudworkers.find(repo, n))  # tangentswarm #1054: also a cloud thread that a person started


def write_brief(repo, n, branch, url, issues, text, no_issue=False):
    from . import brief, noissue, sweep
    c = {'repo': repo, 'n': int(n)}
    original = sweep.original_brief(c)
    first = (f"Read the original brief first: {original}. Its rules still hold." if original
             else "No launch brief was found: the PR body and the issue it closes are the spec.")
    if not issues and no_issue:  # tangentswarm #576: a Dependabot PR needs none
        first += "\n\n" + noissue.BRIEF_RULE
    elif not issues:  # tangentswarm #474
        first += "\n\nThis PR closes no issue in its repo. " + sweep.closing_rule()
    path = Path(brief.BRIEF_DIR) / f"unblocked-{repo.split('/')[-1].lower()}-{int(n)}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""# {repo} PR #{n}: its hold is lifted (tangentswarm #465)

The swarm started you because the hold on PR #{n} ({url}) on branch {branch} is lifted, and
no worker had it. You own it now. The issue it closes: {', '.join(f'#{i}' for i, _ in issues) or 'none'}.

{first}

{text}

Do not ask questions in the pane. Ask only through the swarm MCP needs_input tool.
""")
    return path


def _move(repo, n, kind, card, to, frm):
    from . import board
    b = board.for_repo(repo)
    g = {'project_id': lambda: b.id, 'STATUS_FIELD': b.status_field}  # Project 4 without hr-gate's g
    board.move_card(g, card, to, n=int(n), b=b, repo=repo, kind=kind, frm=frm)


def wake_owner(repo, n, blockers, head, key, post=None, fallback=None):
    """Wake the bot that final-checks and merges repo#n, once per key (the hold comment).
    The board's owner bot (alerts.owner_bot); with none, or when its POST fails, swarmbot
    through the exception wake (webhook.wake_exception keeps it and sends it again)."""
    from . import alerts, webhook
    st = alerts.state()
    why = f"{repo}#{n}: hold lifted ({_why(blockers)}): final-check and merge it"
    with alerts.once_lock(key):
        if alerts.done_now(st, key):
            return 'the bot was woken before'
        bot = alerts.owner_bot(repo)
        ok = False
        if bot:
            payload = {'event': 'unblocked', 'source': 'swarm', 'repo': repo, 'pr': int(n), 'head': head,
                       'blockers': [ref(b) for b in blockers], 'at': alerts.et_stamp(time.time())}
            try:
                ok = (post or (lambda x: alerts.bot_post(x, bot)))(payload) is not False
            except Exception:
                ok = False
        if ok:
            note = f"woke {bot['name']}"
        else:
            note = (fallback or (lambda: webhook.wake_exception(n, why, key=key, source='swarm-blocked')))()
        st.mark(key)
    return note


def sweep(gql=None, sh=None, repos=None, blocker=None, wake=None, dry=False, out=None):
    """check() every open `blocked` item of the swarm repos. blocker ('owner/repo#N'): only the
    items whose comments name it. Returns [{'repo', 'n', 'state', 'why'}]. One failed item
    never stops the rest."""
    from . import board
    gql = gql or _gql()
    repos = list(repos if repos is not None else board.all_repos())
    want = parse_ref(blocker) if blocker else None
    results = []
    for line in retry_wakes(gql=gql, wake=wake, dry=dry, sh=sh):  # Codex on PR #302: a wake lost after a removal
        if out:
            out(line)
    if not repos:
        return results
    q = f"is:open label:{LABEL} " + ' '.join(f"repo:{r}" for r in repos)
    for node in search_all(gql, SEARCH_Q, q):
        repo, n = (node.get('repository') or {}).get('nameWithOwner'), node.get('number')
        if not repo or not n or repo not in repos:
            continue
        more = ((node.get('comments') or {}).get('pageInfo') or {}).get('hasPreviousPage')  # an older page can name it
        if want and not more and want not in [b for c in _comments(node) for b in named_in(c.get('body'), repo)]:
            continue
        try:
            r = check(repo, n, gql=gql, sh=sh, wake=wake, dry=dry)
        except Exception as e:
            r = _res('error', f"{repo}#{n}: {type(e).__name__}: {str(e)[:160]}")
        r.update(repo=repo, n=n)
        results.append(r)
        if out:
            out(f"{r['state']}: {r['why']}")
    if not dry:  # tangentswarm #607: the PRs of a held issue follow its hold
        results += backlog(gql=gql, sh=sh, repos=repos, wake=wake, out=out)  # tangentswarm #898
        results += follow(gql=gql, sh=sh, repos=repos, wake=wake, out=out)
        results += unheld(gql=gql, sh=sh, repos=repos, wake=wake, out=out)  # tangentswarm #847
    return results


# -- tangentswarm #607: the PR of a held issue waits with it ------------------------------------

FOLLOW_MARK = '<!-- swarm-blocked-follow -->'  # its lift: FOLLOW_LIFT_MARK
# the flow columns a held issue's PR leaves for Blocked. Not Needs Input: there the PR waits for
# an answer to its worker's question, and an answer must still reach it.
# tangentswarm #741 (Codex on PR #742): Merge Queue too, or a held issue's PR could take the Merging place.
FOLLOW_COLS = ('In Progress', 'Auto Review', 'Pre-Merge', 'Merge Queue', 'Ready', 'Pending', 'Human Review')


def follow_body(issues):
    which = ', '.join(ref(i) for i in issues)
    return (f"{FOLLOW_MARK}\nHeld with its issue: {which} has the `{LABEL}` label, so this PR waits in "
            f"Blocked with the `{LABEL}` label too (tangentswarm #607). When the label comes off the issue, "
            "the swarm takes it off this PR and the PR goes back to the normal flow.")


def follow_lift_body(follow_id, ended=None):
    """ended: {blocker: state} of the PR's own hold comments, which this lift ends too (read_hold)."""
    own = ', '.join(f"{ref(b)} is {st.lower()}" for b, st in (ended or {}).items())
    return (f"{FOLLOW_LIFT_MARK}<!-- {follow_id} -->\nHold lifted: the issue this PR closes no longer has the "
            f"`{LABEL}` label. The `{LABEL}` label is removed, and the PR goes back to the normal flow."
            + (f" Its own blockers ended: {own}." if own else ''))


def follow_state(comments):
    """(follow comment, lifted) of the current follow hold: the latest FOLLOW_MARK comment, or
    None when a later `Blocked by:` hold comment ends it (that hold has its own lift: check()).
    lifted: its follow lift comment is posted (the label removal may still be due: a failed
    removal is tried again by the next pass, under the same hold)."""
    at, lifted = None, False
    for c in comments or ():
        body = c.get('body') or ''
        if FOLLOW_MARK in body:
            at, lifted = c, False
        elif LIFT_MARK not in body and any(_said_in(body)):  # each form that read_hold counts
            at, lifted = None, False
        elif FOLLOW_LIFT_MARK in body and at is not None and f"<!-- {_hold_id(at)} -->" in body:
            lifted = True
    return at, lifted


def _held_issues(item, repo):
    """[(repo, n)] of the issues the PR item closes that carry the label (as read in item)."""
    out = []
    for i in ((item or {}).get('closingIssuesReferences') or {}).get('nodes') or []:
        if i and i.get('number') is not None and is_blocked(_names(i)):
            r = ((i.get('repository') or {}).get('nameWithOwner') or repo, int(i['number']))
            if r not in out:
                out.append(r)
    return out


def follow(gql=None, sh=None, repos=None, wake=None, out=None):
    """tangentswarm #607: one pass over the open `blocked` items of the swarm repos.
      - an issue with the label: each open PR that closes it and sits in a flow column
        (FOLLOW_COLS) gets the label and goes to Blocked (follow_pr), on a board with a
        Blocked column; on a board without one it is left as it is. A PR that already sits in
        Blocked without the label (moved there by hand, for example from Needs Input) gets the
        follow comment and the label, with no move (tangentswarm #680);
      - a PR held only this way (follow_state) whose issues no longer have the label: the label
        comes off and the PR goes back to the normal flow (unfollow_pr: Blocked -> In Progress
        and its worker resumed, through the lift's next step).
    Each item is read again under its lock right before each change. Returns
    [{'repo', 'n', 'state', 'why'}] of the items it acted on or failed on. One failed item
    never stops the rest; a failed search is one error row."""
    from . import board
    gql, sh = gql or _gql(), sh or _sh
    repos = list(repos if repos is not None else board.all_repos())
    if not repos:
        return []
    try:
        nodes = search_all(gql, LABELED_Q, f"is:open label:{LABEL} " + ' '.join(f"repo:{r}" for r in repos))
    except Exception as e:
        return [dict(_res('error', f"the follow search failed: {type(e).__name__}: {str(e)[:120]}"),
                     repo=None, n=None)]
    todo = []  # (action, repo, n), each once
    for node in nodes:
        repo, n = ((node or {}).get('repository') or {}).get('nameWithOwner'), (node or {}).get('number')
        if not repo or not n or repo not in repos:
            continue
        if node.get('__typename') == 'PullRequest':
            if not _held_issues(node, repo):
                todo.append(('unfollow', repo, int(n)))
            continue
        try:
            prs = prs_of(gql, repo, n)
        except Exception as e:
            todo.append(('error', repo, int(n), f"{repo}#{n}: its PRs could not be read ({type(e).__name__}: "
                                                  f"{str(e)[:120]})"))
            continue
        todo += [('follow', r, p) for r, p in prs if r in repos]
    results, seen = [], set()
    for t in todo:
        if t[:3] in seen:
            continue
        seen.add(t[:3])
        action, repo, n = t[:3]
        if action == 'error':
            r = _res('error', t[3])
        else:
            try:
                r = (follow_pr if action == 'follow' else unfollow_pr)(repo, n, gql=gql, sh=sh, wake=wake)
            except Exception as e:
                r = _res('error', f"{repo}#{n}: {type(e).__name__}: {str(e)[:160]}")
        if r['state'] in ('followed', 'unfollowed', 'error'):
            r.update(repo=repo, n=n)
            results.append(r)
            if out:
                out(f"{r['state']}: {r['why']}")
    return results


def follow_pr(repo, n, gql=None, sh=None, wake=None, move=None):
    """Hold the PR repo#n with its held issue (tangentswarm #607), under the item's lock and on
    a fresh read: the follow comment (when the PR has no label yet: an own hold keeps its own
    lift), then the label, then the move to Blocked. The outcome is read back. A step that fails
    leaves the rest for the next pass. Returns {'state', 'why'}: followed, skip or error."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):
        return _follow_pr(repo, int(n), gql or _gql(), sh or _sh, move)


def _follow_pr(repo, n, gql, sh, move):
    from . import board
    what = f"{repo}#{n}"
    item = read_item(gql, repo, n)
    if not item or item.get('__typename') != 'PullRequest' or item.get('state') != 'OPEN':
        return _res('skip', f"{what} is not an open PR")
    alone = _alone(gql, item, repo, n)
    if alone:
        return _res('skip', alone)
    issues = _held_issues(item, repo)
    if not issues:
        return _res('skip', f"{what}: no issue it closes has the {LABEL} label now")
    card, col = card_of(item, repo)
    if col == board.BLOCKED:  # tangentswarm #680: it came to Blocked by hand (from Needs Input)
        return _follow_in_blocked(repo, n, item, issues, gql, sh)
    if col not in FOLLOW_COLS:
        return _res('skip', f"{what} is in {col or 'no column'}, not a flow column it leaves for Blocked")
    b = board.for_repo(repo)
    if b is None or board.BLOCKED not in b.option:
        return _res('skip', f"{what}: its board has no Blocked column; it stays in {col}")
    if not is_blocked(_names(item)):
        at, lifted = follow_state(_comments(item))
        if at is None or lifted:  # a new hold: its own comment, so its lift gets its own key
            sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{n}/comments', '-f', f'body={follow_body(issues)}'])
        _label(sh, repo, n)
        item = _act_item(gql, repo, n)
        if not is_blocked(_names(item)):
            return _res('error', f"{what}: the {LABEL} label is not on it; the next pass tries again")
        card, col = card_of(item, repo)
        if col not in FOLLOW_COLS:
            return _res('skip', f"{what} has the {LABEL} label and left the flow for {col or 'no column'}")
        if not _held_issues(item, repo):  # Codex on PR #609: the issue hold ended meanwhile; unfollow lifts it
            return _res('skip', f"{what}: its issue lost the {LABEL} label during the hold; no move")
    (move or _move)(repo, n, 'pr', card, board.BLOCKED, col)
    now = read_item(gql, repo, n)
    if card_of(now, repo)[1] != board.BLOCKED or not is_blocked(_names(now)):
        return _res('error', f"{what}: not in Blocked with the {LABEL} label after the move; the next pass "
                             "tries again")
    _log('follow', repo, n, [f"held with {', '.join(ref(i) for i in issues)}: {col} -> Blocked"])
    return _res('followed', f"{what}: held with {', '.join(ref(i) for i in issues)}; moved {col} -> Blocked")


def _follow_in_blocked(repo, n, item, issues, gql, sh):
    """tangentswarm #680: a held issue's open PR that is already in Blocked without the label (a
    person moved it there, for example from Needs Input). It gets the follow comment and the
    label, with no move, so the sanity check counts it for its issue and the hold lifts with the
    issue (unfollow_pr). A PR that has the label is left alone."""
    from . import board
    what = f"{repo}#{n}"
    if is_blocked(_names(item)):
        return _res('skip', f"{what} waits in Blocked with the {LABEL} label")
    at, lifted = follow_state(_comments(item))
    if at is None or lifted:
        sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{n}/comments', '-f', f'body={follow_body(issues)}'])
        now = _act_item(gql, repo, n)  # Codex on PR #853: the card can move while the comment is posted
        if now.get('state') != 'OPEN' or card_of(now, repo)[1] != board.BLOCKED or not _held_issues(now, repo):
            return _res('skip', f"{what} left Blocked or its issue lost the {LABEL} label: no label")
    _label(sh, repo, n)
    now = read_item(gql, repo, n)
    if not is_blocked(_names(now)):
        return _res('error', f"{what}: the {LABEL} label is not on it; the next pass tries again")
    _log('follow', repo, n, [f"held with {', '.join(ref(i) for i in issues)}: in Blocked, label added"])
    return _res('followed', f"{what}: held with {', '.join(ref(i) for i in issues)}; in Blocked, label added")


def unfollow_pr(repo, n, gql=None, sh=None, wake=None):
    """Lift the follow hold of the PR repo#n when no issue it closes has the label (tangentswarm
    #607), under the item's lock (the same as check()) and on a fresh read. Only a PR whose
    current hold is the follow comment, and with no open blocker (all_blockers: its own, and those of
    the issues it closes). The wake (the
    lift's next step: Blocked -> In Progress and its worker resumed) is kept on disk before the
    label removal, like check(). Returns {'state', 'why'}: unfollowed, skip or error."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):
        return _unfollow_pr(repo, int(n), gql or _gql(), sh or _sh, wake)


def _unfollow_pr(repo, n, gql, sh, wake):
    what = f"{repo}#{n}"
    item = read_item(gql, repo, n)
    if not item or item.get('__typename') != 'PullRequest' or item.get('state') != 'OPEN':
        return _res('skip', f"{what} is not an open PR")
    alone = _alone(gql, item, repo, n)
    if alone:
        return _res('skip', alone)
    at, lifted = follow_state(_comments(item))
    if not is_blocked(_names(item)) or at is None:
        return _res('skip', f"{what} has no follow hold")
    if _held_issues(item, repo):
        return _res('skip', f"{what}: an issue it closes still has the {LABEL} label")
    try:
        found = all_blockers(gql, sh, repo, n, item)
        open_ = found.open()
    except Exception as e:
        return _res('error', f"{what}: its blockers could not be read ({type(e).__name__}); the next "
                             "pass tries again")
    if open_:  # tangentswarm #1052: the same full set as check()
        _log_held(repo, n, open_)
        return _res('skip', f"{what} stays held: {', '.join(open_)} not closed")
    fid, offs = _hold_id(at), label_changes(item)[1]
    changed = f"{what}: the follow hold changed during the lift; the next pass checks it again"

    # Codex on PR #609: the issue can get the label again (or the PR a hold of its own) while
    # the blockers are read and the lift comment is posted. Each step below reads the PR again
    # and goes on only for the same follow hold with no held issue.
    def stale(now):
        if not now or now.get('state') != 'OPEN' or _hold_id(follow_state(_comments(now))[0]) != fid:
            return True
        return bool(_held_issues(now, repo)) or _holds(gql, sh, repo, n, now, offs)

    # a lift comment from before Codex on PR #1057 does not name the PR's own blockers: say it again
    if not lifted or found.said and not _hold_now(item, repo, offs).lifted:
        body = follow_lift_body(fid, {b: found.states[b] for b in found.said})
        sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{n}/comments', '-f', f'body={body}'])
    now = _act_item(gql, repo, n)
    if stale(now):
        return _res('held', changed)
    # the key ends with the current hold comment id, as retry_wakes() compares it
    key = f"blocked-follow-lift:{what}:{fid}:{_current(now, repo)[0]}"
    keep_wake(repo, n, [], now.get('headRefOid'), key)
    own_unlabel(repo, n)  # its `unlabeled` event is this lift, not a person's (tangentswarm #465)
    try:
        sh(['gh', 'api', '-X', 'DELETE', f'repos/{repo}/issues/{n}/labels/{LABEL}'])
    except Exception as e:
        if is_blocked(_names(read_item(gql, repo, n))):
            drop_own_unlabel(repo, n)
            return _res('error', f"{what}: the label removal failed ({type(e).__name__}: {str(e)[:120]}); "
                                 "the next pass tries again")
    now = read_item(gql, repo, n)
    if stale(now):  # held again just before the removal: the label goes back on, and no wake
        drop_wake(key)
        if now and now.get('state') == 'OPEN' and not is_blocked(_names(now)):
            _label(sh, repo, n)
            _put_back(repo, n, now, item)
        drop_own_unlabel(repo, n)
        return _res('held', changed)
    if is_blocked(_names(now)):
        drop_own_unlabel(repo, n)
        return _res('error', f"{what}: the {LABEL} label is still on it; the next pass tries again")
    try:
        note = send_wake(key, wake, gql, sh)
    except HeldAgain as e:
        return _res('held', str(e))
    forget_put_back(repo, n)
    _log('unfollow', repo, n, ['no issue it closes has the label', note])
    return _res('unfollowed', f"{what}: no issue it closes has the {LABEL} label; hold lifted; {note}")


# -- tangentswarm #847: a PR in Blocked without the label ------------------------------------------

UNHELD_KEY = 'blocked-unheld:'  # the wake keys of a PR that goes back to the flow


def unheld_text(repo, n):
    return (f"Coordinator: {repo}#{n} was in Blocked with no `{LABEL}` label and no open blocker, so the swarm "
            "moved it back to In Progress. Go on with the work as your brief says. If you asked a question, read "
            "the newest comments on the PR and its issue for the answer first. Ask again with needs_input only "
            "when you still cannot go on without an answer.")


def _since(item, repo):
    """The time (GitHub's text) of the last Status change of the item's card, or ''."""
    from . import board
    b = board.for_repo(repo)
    for it in ((item or {}).get('projectItems') or {}).get('nodes') or []:
        if b is not None and (it.get('project') or {}).get('id') == b.id:
            return (it.get('fieldValueByName') or {}).get('updatedAt') or ''
    return ''


def _too_new(stamp, now):
    """True when stamp (GitHub's ISO time) is less than UNHELD_GRACE s old. No stamp: False."""
    from datetime import datetime
    try:
        at = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return False
    return now - at < UNHELD_GRACE


def unheld(gql=None, sh=None, repos=None, wake=None, out=None, now=None):
    """tangentswarm #847 (platform #1042, #1072, #1191): one pass over the open PRs in Blocked of
    the swarm boards (never a board with a manager bot: it runs its own flow). Each one without
    the label is held or goes back to the flow (unheld_pr). The list comes from the shared board
    snapshot; each PR is read again under its lock. Returns [{'repo', 'n', 'state', 'why'}] of
    the PRs it acted on or failed on. One failed board or PR never stops the rest."""
    from . import board, boards
    gql, sh = gql or _gql(), sh or _sh
    repos = list(repos if repos is not None else board.all_repos())
    results = []

    def add(r, repo, n):
        if r['state'] in ('followed', 'returned', 'error'):
            r.update(repo=repo, n=n)
            results.append(r)
            if out:
                out(f"{r['state']}: {r['why']}")
    for b in board.BOARDS:
        if b.manager or not any(x in repos for x in b.repos):
            continue
        try:
            rows = boards.snapshot(gql, b).get(board.BLOCKED) or []
        except Exception as e:
            add(_res('error', f"Project {b.number}: its Blocked column could not be read ({type(e).__name__}: "
                              f"{str(e)[:120]})"), None, None)
            continue
        for p in rows:
            repo, n = p['repo'], int(p['number'])
            if repo not in repos:
                continue
            try:
                r = unheld_pr(repo, n, gql=gql, sh=sh, wake=wake, now=now)
            except Exception as e:
                r = _res('error', f"{repo}#{n}: {type(e).__name__}: {str(e)[:160]}")
            add(r, repo, n)
    return results


def unheld_pr(repo, n, gql=None, sh=None, wake=None, now=None):
    """The PR repo#n in Blocked without the label, under the item's lock and on a fresh read:
      - an open blocker (_open_holds): each open issue it closes that the blocker holds gets the
        native link and the label, then the PR gets the follow comment and the label, so the
        hold lifts with the issue;
      - no open blocker: the card goes to In Progress and its worker is resumed (next_step);
      - a blocker that cannot be read: an error, and nothing changes.
    Returns {'state', 'why'}: followed, returned, skip or error."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):
        return _unheld_pr(repo, int(n), gql or _gql(), sh or _sh, wake, time.time() if now is None else now)


def _open_closes(item, repo):
    """[(repo, n)] of the open issues that the PR item closes. A closed issue holds nothing."""
    nodes = ((item or {}).get('closingIssuesReferences') or {}).get('nodes') or []
    return _closes({'closingIssuesReferences': {'nodes': [
        i for i in nodes if i and (i.get('state') or 'OPEN') == 'OPEN']}}, repo)


def _open_holds(gql, sh, repo, n, item):
    """(held, own): held = the open issues the PR closes that have the label or an open native
    blocker; own = the open blockers of the PR itself (native, and those its hold comment names
    when no lift came after it). An issue that the PR itself closes is no blocker: it closes
    with the merge. Raises when a blocker cannot be read: unknown is not "no blocker"."""
    from . import blockers as N
    mine = _closes(item, repo) + [(repo, n)]
    labeled = _held_issues(item, repo)

    def native(r):
        return [b for b, st in _with_drops(r[0], r[1], N.fetch_states(r[0], r[1], sh=sh)).items()
                if st not in ENDED and b not in mine]
    held = [i for i in _open_closes(item, repo) if i in labeled or native(i)]
    own = native((repo, n))
    hold = _hold_now(item, repo)
    for b, st in _with_drops(repo, n, blocker_states(gql, [] if hold.lifted else hold.names)).items():
        if st is None:
            raise RuntimeError(f"the blocker {ref(b)} could not be read")
        if st == 'OPEN' and b not in mine and b not in own:
            own.append(b)
    return held, own


def _unheld_seen(item, repo):
    """What a step of the unheld pass stands on, from one read of the PR: when it is not the same
    on a later read, the step is not made."""
    return (item.get('state'), card_of(item, repo), _since(item, repo), is_blocked(_names(item)), _current(item, repo),
            sorted(_open_closes(item, repo)), sorted(_held_issues(item, repo)))


def _sits_unheld(item, repo, col):
    """True when the item is an open PR in col without the label."""
    return (bool(item) and item.get('__typename') == 'PullRequest' and item.get('state') == 'OPEN'
            and card_of(item, repo)[1] == col and not is_blocked(_names(item)))


def _held_now(gql, sh, repo, n, col):
    """(item, held) for a step on the PR repo#n in col, or (item, None) when it is not an open PR
    in col without the label, or changed during the reads. The PR is read, then its blockers, then
    the PR again (Codex on PR #853): so the step follows a card read that is newer than the
    blocker reads, and blocker reads that belong to that card."""
    item = _act_item(gql, repo, n)
    if not _sits_unheld(item, repo, col):
        return item, None
    held = any(_open_holds(gql, sh, repo, n, item))
    now = _act_item(gql, repo, n)
    if not _sits_unheld(now, repo, col) or _unheld_seen(now, repo) != _unheld_seen(item, repo):
        return now, None
    return now, held


def _return_unheld(repo, n, col, key, gql, sh, move, resume):
    """The next step of a PR that unheld_pr returns: Blocked -> In Progress, then its worker.
    Codex on PR #853: the card and the blockers can change while the others are read, so both are
    read again (_held_now) right before the move, and again after it, before the worker gets the
    work. A blocker added before the move is seen by the second read: the card then goes back to
    Blocked, and the next pass holds it with the label. A blocker added after the move is one
    added to a PR in work. A card that someone moves is left where it is. A failed read raises:
    before the move nothing changed; after it the kept wake runs this again from In Progress."""
    from . import board
    what = f"{repo}#{n}"
    if col == board.BLOCKED:
        now, held = _held_now(gql, sh, repo, n, col)
        if held is None:
            return f"{what} changed right before the move: left as it is"
        if held:
            return f"{what} stays in {col}: a blocker is open now; the next pass holds it"
        move(repo, n, 'pr', card_of(now, repo)[0], board.IN_PROGRESS, col)
    for _ in range(3):  # a new comment or closing link during the reads: look again
        now, held = _held_now(gql, sh, repo, n, board.IN_PROGRESS)
        if held is not None or not _sits_unheld(now, repo, board.IN_PROGRESS):
            break
    if held is None:
        if _sits_unheld(now, repo, board.IN_PROGRESS):
            raise RuntimeError(f"{what} changed before its worker was resumed; the next pass tries again")
        return f"{what} is in {card_of(now, repo)[1] or 'no column'} now, closed or held: its worker is not resumed"
    if held:
        move(repo, n, 'pr', card_of(now, repo)[0], board.BLOCKED, board.IN_PROGRESS)
        return f"{what} went back to Blocked: a blocker was added during the move; the next pass holds it"
    note = resume(repo, n, now, 'it was in Blocked with no open blocker', key)
    return f"moved {what} Blocked -> In Progress; {note}"


def _unheld_pr(repo, n, gql, sh, wake, now):
    from . import board
    what = f"{repo}#{n}"

    def sits(x):
        return _sits_unheld(x, repo, board.BLOCKED)
    item = _act_item(gql, repo, n)
    if not sits(item):
        return _res('skip', f"{what} is not an open PR in Blocked without the {LABEL} label")
    if _too_new(_since(item, repo), now):
        return _res('skip', f"{what} came to Blocked less than {UNHELD_GRACE} s ago: its label may be on its way")
    if wake_kept(repo, n):  # a lift took the label off and its move failed: retry_wakes() finishes it
        return _res('skip', f"{what}: the next step of its lift is still due")
    held, own = _open_holds(gql, sh, repo, n, item)
    by = []
    if own:
        by = [b for b in blocker_issues(gql, own) if b not in _closes(item, repo)]
        if by and not _open_closes(item, repo):
            raise HoldError("an open blocker holds it, but it closes no open issue that can carry the hold: "
                            "add a closing link")
    fresh = _act_item(gql, repo, n)  # the blocker reads take time: the card may have moved on
    if not sits(fresh) or _unheld_seen(fresh, repo) != _unheld_seen(item, repo):
        return _res('skip', f"{what} changed during the check; the next pass looks again")
    if by:
        held = _open_closes(fresh, repo)
        for i in held:
            if not sits(_act_item(gql, repo, n)):
                return _res('skip', f"{what} left Blocked or got the {LABEL} label during the hold")
            link(sh, i, by)
    if held:
        return _hold_unheld(repo, n, held, gql, sh, sits)
    # the blockers are read again right before the move and after it (_return_unheld)
    key = f"{UNHELD_KEY}{what}:{_since(fresh, repo)}:{_current(fresh, repo)[0]}"  # the id last: retry_wakes()
    keep_wake(repo, n, [], fresh.get('headRefOid'), key)
    try:
        note = send_wake(key, wake, gql, sh)
    except Exception:
        # not moved: the next pass decides again from the blockers as they are then. Moved: the
        # kept wake stays, and retry_wakes() resumes the worker.
        if card_of(read_item(gql, repo, n), repo)[1] == board.BLOCKED:
            drop_wake(key)
        raise
    if not _sits_unheld(read_item(gql, repo, n), repo, board.IN_PROGRESS):  # it moved on, closed or is held
        return _res('skip', f"{what}: not returned; {note}")
    _log('unheld', repo, n, [f"in Blocked with no {LABEL} label and no open blocker", note])
    return _res('returned', f"{what}: in Blocked with no {LABEL} label and no open blocker; {note}")


def _hold_unheld(repo, n, held, gql, sh, sits):
    """Label each issue of held (each has an open native blocker, or the label already), then the
    PR as the follow does. An issue label that does not stick is an error: the PR gets none. The
    links are read again right before the label: nothing lifts a label with no link."""
    from . import blockers as N
    left = _res('skip', f"{repo}#{n} left Blocked or got the {LABEL} label during the hold")
    for i in held:
        if is_blocked(_names(read_item(gql, i[0], i[1]))):
            continue
        ensure_label(i[0], sh)
        if all(st in ENDED for st in _with_drops(i[0], i[1], N.fetch_states(i[0], i[1], sh=sh)).values()):
            return _res('error', f"{ref(i)} has no open blocker now; {repo}#{n} is not held; the next pass looks "
                                 "again")
        # Codex on PR #853: the cards are read after the links, right before the label
        if read_item(gql, i[0], i[1]).get('state') != 'OPEN':
            return _res('error', f"{ref(i)} is not open now; {repo}#{n} is not held; the next pass looks again")
        pr = _act_item(gql, repo, n)
        if not sits(pr) or i not in _open_closes(pr, repo):
            return left
        _label(sh, i[0], i[1])
        if not is_blocked(_names(read_item(gql, i[0], i[1]))):
            return _res('error', f"{ref(i)}: the {LABEL} label is not on it; {repo}#{n} is not held; the next "
                                 "pass tries again")
    item = _act_item(gql, repo, n)
    if not sits(item):
        return left
    return _follow_in_blocked(repo, n, item, held, gql, sh)


# -- tangentswarm #898: a blocked item never sits in Backlog -----------------------------------------

# every open card of a project with what can block it; issueDependenciesSummary.blockedBy counts the
# OPEN native blockers, so the sweep needs no REST read for each Backlog issue
BACKLOG_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c, query:"is:open"){pageInfo{hasNextPage endCursor} nodes{
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename
   ...on Issue{number state repository{nameWithOwner} labels(first:50){nodes{name}} issueDependenciesSummary{blockedBy}}
   ...on PullRequest{number state repository{nameWithOwner}}}}}}}}"""


def backlog_cards(gql, b):
    """[(repo, n)] of the open cards in Backlog of board b's project that may be blocked: an issue
    with the label or an open native blocker, and every PR (a PR there is rare; hold_backlog
    reads its blockers). A failed read raises."""
    from . import board, blockers as N
    out, cursor = [], None
    while True:
        items = gql(BACKLOG_Q, org=b.owner, n=b.number, c=cursor)['organization']['projectV2']['items']
        for it in items['nodes']:
            c = (it or {}).get('content') or {}
            repo = (c.get('repository') or {}).get('nameWithOwner')
            if not repo or c.get('number') is None or c.get('state') != 'OPEN' or \
                    board.column(it.get('fieldValueByName')) != board.BACKLOG:
                continue
            links = N.enabled() and (c.get('issueDependenciesSummary') or {}).get('blockedBy')
            if c.get('__typename') == 'PullRequest' or is_blocked(_names(c)) or links:
                out.append((repo, int(c['number'])))
        if not items['pageInfo']['hasNextPage']:
            return out
        cursor = items['pageInfo']['endCursor']


def backlog(gql=None, sh=None, repos=None, wake=None, out=None):
    """tangentswarm #898: one pass over the Backlog cards of the swarm boards (never a board with a
    manager bot: it runs its own flow). Each blocked one goes to Blocked (hold_backlog reads it
    again under its lock). Returns [{'repo', 'n', 'state', 'why'}] of the items it moved or
    failed on. One failed board or item never stops the rest."""
    from . import board
    gql, sh = gql or _gql(), sh or _sh
    repos = list(repos if repos is not None else board.all_repos())
    results, read = [], {}

    def add(r, repo, n):
        if r['state'] in ('blocked', 'returned', 'error'):
            r.update(repo=repo, n=n)
            results.append(r)
            if out:
                out(f"{r['state']}: {r['why']}")
    for b in board.BOARDS:
        if b.manager or not b.option.get(board.BLOCKED) or not any(x in repos for x in b.repos):
            continue
        key = (b.owner, b.number)  # the parts of one project share one read (tangentswarm #594)
        try:
            if key not in read:
                read[key] = backlog_cards(gql, b)
        except Exception as e:
            read[key] = []
            add(_res('error', f"Project {b.number}: its Backlog could not be read ({type(e).__name__}: "
                              f"{str(e)[:120]})"), None, None)
        for repo, n in read[key]:
            if repo not in b.repos or repo not in repos:
                continue
            try:
                r = hold_backlog(repo, n, gql=gql, sh=sh, wake=wake)
            except Exception as e:
                r = _res('error', f"{repo}#{n}: {type(e).__name__}: {str(e)[:160]}")
            add(r, repo, n)
    return results


def hold_backlog(repo, n, gql=None, sh=None, wake=None, move=None):
    """tangentswarm #898: move the open item repo#n from Backlog to Blocked when it is blocked, under
    the item's lock (a lift or a hold of it never runs at the same time) and on fresh reads:
      - an issue with the label, or with an open native blocker (it gets the label first: an
        issue in Blocked with no label goes to Triage, swarm-colsweep);
      - a PR with the label, or that has or whose open issue has a hold or an open blocker. A PR
        with no label then gets its hold the right way at once (_unheld_pr: the label on its
        issue first, tangentswarm #590); a failure there is finished by the next sweep.
    An item with no open blocker stays in Backlog. A blocker that cannot be read raises: nothing
    is moved, and the next sweep decides again. Returns {'state', 'why'}: blocked, returned (a
    PR whose blocker closed meanwhile), skip or error."""
    from . import alerts
    with alerts.once_lock(_lock_key(repo, n)):
        return _hold_backlog(repo, int(n), gql or _gql(), sh or _sh, wake, move or _move)


def _backlog_why(gql, sh, repo, n, item):
    """Why the item is blocked, read now, or ''. A blocker that cannot be read raises."""
    from . import blockers as N
    if is_blocked(_names(item)):
        return f"it has the {LABEL} label"
    held = _held_issues(item, repo)
    pr = item.get('__typename') == 'PullRequest'
    own = []
    if pr and N.enabled():
        held, own = _open_holds(gql, sh, repo, n, item)
    elif N.enabled():
        own = [b for b, st in _with_drops(repo, n, N.fetch_states(repo, n, sh=sh)).items()
               if st not in ENDED and b != (repo, n)]
    if own:
        return f"blocked by {', '.join(ref(b) for b in own)} (still open)"
    return f"its issue {', '.join(ref(i) for i in held)} is blocked" if held else ''


def _hold_backlog(repo, n, gql, sh, wake, move):
    from . import board
    what, b = f"{repo}#{n}", board.for_repo(repo)
    if b is None or b.manager or not b.option.get(board.BLOCKED):
        return _res('skip', f"{what}: its board has no Blocked column or runs its own flow: left as it is")

    def sits():
        """(item, card) read now, card None when it is not an open item in Backlog."""
        x = _act_item(gql, repo, n)
        card, col = card_now(gql, x, repo, n) if x and x.get('state') == 'OPEN' else (None, None)
        return x, card if col == board.BACKLOG else None
    left = _res('skip', f"{what} is not an open item in {board.BACKLOG} now: left as it is")
    item, card = sits()
    if not card:
        return left
    why = _backlog_why(gql, sh, repo, n, item)
    if not why:
        return _res('skip', f"{what} has no {LABEL} label and no open blocker: it stays in {board.BACKLOG}")
    kind = 'pr' if item.get('__typename') == 'PullRequest' else 'issue'
    labeled = is_blocked(_names(item))
    ours = kind == 'issue' and not labeled  # the label is this step's own
    gone = _res('skip', f"{what} has no open blocker any more: it stays in {board.BACKLOG}")
    moved = False
    if ours:
        ensure_label(repo, sh)
        # Codex on PR #899: the last link can go while the label is made. Nothing lifts a label with
        # no link, so the blockers are read again right before the label, then the card.
        if not _backlog_why(gql, sh, repo, n, item):
            return gone
        if not sits()[1]:
            return left
    try:
        if ours:
            _label(sh, repo, n)
        # and again right before the move: the links (not the label just made), then the card
        if not labeled and not _backlog_why(gql, sh, repo, n, item if ours else read_item(gql, repo, n)):
            return gone
        now, card = sits()
        if not card:
            return left
        if (labeled or ours) and not is_blocked(_names(now)):
            return _res('error', f"{what}: the {LABEL} label is not on it: not moved; the next sweep looks again")
        move(repo, n, kind, card, board.BLOCKED, board.BACKLOG)
        moved = True
    finally:
        if ours and not moved:
            _take_back_label(gql, sh, repo, n)
    now = read_item(gql, repo, n)
    if card_now(gql, now, repo, n)[1] != board.BLOCKED:
        return _res('error', f"{what}: not in {board.BLOCKED} after the move; the next sweep looks again")
    _log('backlog', repo, n, [f"{why}: {board.BACKLOG} -> {board.BLOCKED}"])
    if kind == 'pr' and not labeled:
        r = _unheld_pr(repo, n, gql, sh, wake, float('inf'))  # its grace is for a move by hand
        if r['state'] in ('returned', 'error'):
            return r
    return _res('blocked', f"{what}: {why}; moved {board.BACKLOG} -> {board.BLOCKED}")


def _take_back_label(gql, sh, repo, n):
    """Codex on PR #899: the label that _hold_backlog put on the issue comes off when the card did
    not go to Blocked (the link went, the card moved on, a step failed). Else the next pass reads
    the label as a hold, and a hold with no link is never lifted. A card that is in Blocked now
    keeps it (the move took although it raised, or a person moved it). The removal is recorded
    first, so its `unlabeled` event is not a lift by hand."""
    from . import board
    x = read_item(gql, repo, n)
    if not is_blocked(_names(x)) or card_now(gql, x, repo, n)[1] == board.BLOCKED:
        return
    own_unlabel(repo, n)
    try:
        sh(['gh', 'api', '-X', 'DELETE', f'repos/{repo}/issues/{int(n)}/labels/{LABEL}'])
    except Exception:
        drop_own_unlabel(repo, n)
        if is_blocked(_names(read_item(gql, repo, n))):
            raise


def poke_path():
    from . import alerts
    return Path(alerts.STATE).with_name('blocked-poke')  # read at call time: tests move STATE


ALL = '*'  # a queued poke with no item: the next pass sweeps every held item


def queue_path():
    return poke_path().with_name('blocked-pokes.json')


def _queue(change):
    """Read, change and write the poke queue under one lock (atomic write). Returns the old list."""
    import fcntl
    import json
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                old = json.loads(path.read_text())
                old = [x for x in old if isinstance(x, str)] if isinstance(old, list) else [ALL]
            except FileNotFoundError:
                old = []
            except (OSError, ValueError):
                old = [ALL]  # a broken queue: sweep all, so no poke is lost
            new = change(list(old))
            if new != old:
                tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                tmp.write_text(json.dumps(new))
                os.replace(tmp, path)
            return old
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def poke(item=None):
    """A close or merge in a swarm repo (swarm-webhook): swarm-promoted rechecks at once what
    item ('owner/repo#N') blocks (tangentswarm #431); no item: it sweeps every held item.
    Never raises."""
    try:
        r = ref(parse_ref(item)) if item else ALL
        _queue(lambda q: q if r in q else q + [r])
    except (OSError, HoldError):
        pass
    try:
        p = poke_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    except OSError:
        pass


def take_pokes():
    """The queued pokes, oldest first; the queue is left empty (one locked read and write)."""
    return _queue(lambda q: [])


def prs_of(gql, repo, n):
    """tangentswarm #590: [(repo, n)] of the open PRs that close the issue repo#n, read now. An
    item that is not an issue has none. A failed read raises."""
    owner, name = repo.split('/')
    d = gql(PRS_Q, owner=owner, name=name, n=int(n))
    nodes = ((((d or {}).get('repository') or {}).get('issue') or {})
             .get('closedByPullRequestsReferences') or {}).get('nodes') or []
    out = []
    for p in nodes:
        if not p or p.get('number') is None or (p.get('state') or 'OPEN') != 'OPEN':
            continue
        r = ((p.get('repository') or {}).get('nameWithOwner') or repo, int(p['number']))
        if r not in out:
            out.append(r)
    return out


def label_findings(gql=None, repos=None, open_of=None):
    """tangentswarm #590: the open items whose `blocked` label does not follow the rules, for
    the sanity check: [{'rule', 'repo', 'n', 'text'}], in a fixed order.
      RULE_PR     a PR with the label, but no issue it closes has the label (rule 1);
      RULE_ISSUE  an issue with the label, but no open native "Blocked by" link (rule 2). Not an
                  issue whose comment names a condition outside GitHub (read_condition, tangentswarm
                  #1048), or that waits on an open PR that no link can name (said_states, #1047).
    open_of(repo, n) -> the open blockers of an issue (default: blockers.open_blockers, through
    its cache). An issue whose blockers or comments cannot be read is left out of this pass: unknown is not
    a finding. A failed search raises."""
    from . import blockers as N, board, gqlmeter, tracking
    gql = gql or _gql()
    repos = list(repos if repos is not None else board.all_repos())
    if not repos:
        return []
    open_of = open_of or N.open_blockers
    out = []
    for node in search_all(gql, LABELED_Q, f"is:open label:{LABEL} " + ' '.join(f"repo:{r}" for r in repos)):
        repo, n = ((node or {}).get('repository') or {}).get('nameWithOwner'), (node or {}).get('number')
        if not repo or not n or repo not in repos:
            continue
        if tracking.read_alone(gql, board.for_repo(repo), repo, n):  # tangentswarm #1017
            continue
        if node.get('__typename') == 'PullRequest':
            closes = ((node.get('closingIssuesReferences') or {}).get('nodes') or [])
            closes = [i for i in closes if i and i.get('number') is not None]
            if any(is_blocked(_names(i)) for i in closes):
                continue
            which = ', '.join(ref(((i.get('repository') or {}).get('nameWithOwner') or repo, i['number']))
                              for i in closes)
            why = f"the issue it closes ({which}) does not" if closes else 'it closes no issue'
            out.append(dict(rule=RULE_PR, repo=repo, n=int(n),
                            text=f"PR {repo}#{n} has the {LABEL} label, but {why}: nothing clears this hold"))
            continue
        try:
            got = open_of(repo, n) or read_condition(gql, repo, n)
            said = {} if got else said_states(gql, repo, n, read_item(gql, repo, n))
        except gqlmeter.RateLimited:
            raise
        except Exception:
            continue
        if None in said.values():
            continue  # a blocker that its comment names was not read: unknown
        if not got and PR_OPEN not in said.values():
            out.append(dict(rule=RULE_ISSUE, repo=repo, n=int(n),
                            text=f"issue {repo}#{n} has the {LABEL} label, but no open \"Blocked by\" link, and no "
                                 "comment that names a condition outside GitHub: nothing clears this hold"))
    return sorted(out, key=lambda f: (f['rule'], f['repo'], f['n']))


def recheck(items, gql=None, sh=None, wake=None, dry=False, out=None):
    """tangentswarm #431: for each closed or merged item ('owner/repo#N'), look up what it
    blocks through the reverse native relationship (and, for a PR, what each issue it closes
    blocks), and check() only those, and (tangentswarm #590) the open PRs that close them. A reverse read that fails queues a full sweep (poke()),
    so nothing is lost. Returns [{'repo', 'n', 'state', 'why'}]."""
    from . import blockers as N
    gql, sh = gql or _gql(), sh or _sh
    targets, results = [], []
    for it in items:
        try:
            r = parse_ref(it)
            srcs = [r] + _closes(read_item(gql, r[0], r[1], full=False), r[0])
            for src in srcs:
                for t in N.fetch_blocking(src[0], src[1], sh=sh):
                    if t not in targets:
                        targets.append(t)
        except Exception as e:
            if not dry:
                poke()
            if out:
                out(f"error: what {it} blocks could not be read ({type(e).__name__}: {str(e)[:120]}); "
                    "a full sweep is queued")
    for t in list(targets):  # tangentswarm #590, rule 3: the PRs of an unblocked issue lose the label too
        try:
            for p in prs_of(gql, t[0], t[1]):
                if p not in targets:
                    targets.append(p)
        except Exception as e:
            if not dry:
                poke()
            if out:
                out(f"error: the PRs of {ref(t)} could not be read ({type(e).__name__}: {str(e)[:120]}); "
                    "a full sweep is queued")
    for repo, n in targets:
        if not dry:
            N.forget(repo, n)  # the pull reads its blockers again at the next pick
        try:
            res = check(repo, n, gql=gql, sh=sh, wake=wake, dry=dry)
        except Exception as e:
            res = _res('error', f"{repo}#{n}: {type(e).__name__}: {str(e)[:160]}")
        res.update(repo=repo, n=n)
        results.append(res)
        if out:
            out(f"{res['state']}: {res['why']}")
    return results


# -- tangentswarm #465: a person removes the label by hand ---------------------------------------

OWN_TTL = 600  # s a record of the lift's own removal counts (its event comes in seconds)


def own_path():
    return poke_path().with_name('blocked-own-unlabels.json')


def put_back_path():
    return poke_path().with_name('blocked-put-back.json')


def _put_back(repo, n, now, before):
    """tangentswarm #1052: a lift took the label off and put it back at once. Record that
    removal (it is in the read now, and not in before, the read that the lift started with), so that it never reads as the end of the hold."""
    mine = [x for x in _removals(now) if x not in _removals(before)]
    k = f"{repo}#{int(n)}"
    if mine:
        _own(lambda d: (dict(d, **{k: (d.get(k) or []) + mine}), None), put_back_path())


def forget_put_back(repo, n):
    k = f"{repo}#{int(n)}"
    if put_back_path().exists():
        _own(lambda d: ({x: v for x, v in d.items() if x != k}, None), put_back_path())


def _without_put_back(item, repo, n):
    """The item without the recorded removals of _put_back, and without the label event after each."""
    import json
    try:
        ids = json.loads(put_back_path().read_text()).get(f"{repo}#{int(n)}") or []
    except (OSError, ValueError, AttributeError):
        return item
    if not ids:
        return item
    out, skip = [], False
    for e in (item.get('timelineItems') or {}).get('nodes') or []:
        if e and is_blocked([(e.get('label') or {}).get('name')]):
            on = e.get('__typename') == 'LabeledEvent'
            if (on and skip) or (not on and (e.get('id') or e.get('createdAt')) in ids):
                skip = not on
                continue
            skip = False
        out.append(e)
    return dict(item, timelineItems={'nodes': out})


def _own(change, path=None):
    """Read, change and write the own-removal records {'owner/repo#N': time} (or those of path) under
    one lock (atomic write). Returns what change returns."""
    import fcntl
    import json
    path = path or own_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                d = json.loads(path.read_text())
                d = d if isinstance(d, dict) else {}
            except (OSError, ValueError):
                d = {}
            new, out = change(dict(d))
            if new != d:
                tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                tmp.write_text(json.dumps(new))
                os.replace(tmp, path)
            return out
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def own_unlabel(repo, n, now=None):
    """The lift removes the label next: record it first, so its `unlabeled` event is known."""
    t = time.time() if now is None else now
    _own(lambda d: (dict(d, **{f"{repo}#{int(n)}": t}), None))


def drop_own_unlabel(repo, n):
    """The lift's removal did not take (the label is on): its record goes, so a later removal
    by a person is not taken for the lift's own (Codex on PR #468)."""
    k = f"{repo}#{int(n)}"
    _own(lambda d: ({x: v for x, v in d.items() if x != k}, None))


def take_own_unlabel(repo, n, now=None):
    """True (and the record goes) when the lift removed the label of repo#n itself."""
    t, k = (time.time() if now is None else now), f"{repo}#{int(n)}"

    def change(d):
        at = d.pop(k, None)
        d = {x: v for x, v in d.items() if isinstance(v, (int, float)) and t - v < OWN_TTL}
        return d, isinstance(at, (int, float)) and t - at < OWN_TTL
    return _own(change)


def unlabeled(repo, n, stamp, gql=None, wake=None, now=None):
    """tangentswarm #465 (minbot on platform #748, 2026-12-08: the webhook log said "skip:
    pull_request unlabeled"): a person removed the `blocked` label by hand. That lifts the
    hold: the card gets the same next step as after a lift (next_step: the worker is resumed
    or started, an issue goes Blocked -> Backlog). Under the item's lock (the lift takes it
    too) and on a fresh read:
      - the lift removed the label itself (own_unlabel): nothing more, the lift did the step;
      - the item is closed, or has the label again (a late event): nothing;
      - else the wake is kept on disk before it is sent, so a failure is retried by the sweep.
    stamp: the event's time; a duplicate delivery has the same key, so the worker start or
    resume and the owner wake run once. Returns a note line."""
    from . import alerts
    what = f"{repo}#{int(n)}"
    with alerts.once_lock(_lock_key(repo, n)):
        if take_own_unlabel(repo, n, now):
            return f"{what}: the label removal was the swarm's own lift: nothing more"
        gql = gql or _gql()
        item = _act_item(gql, repo, n)
        if not item or item.get('state') != 'OPEN':
            return f"{what} is {((item or {}).get('state') or 'gone').lower()}: nothing to do"
        if is_blocked(_names(item)):
            return f"{what} has the {LABEL} label again: it stays held"
        if item.get('__typename') == 'Issue':
            poke()  # tangentswarm #607: its PRs that wait with it leave Blocked at the next sweep
        key = f"{UNLABEL_KEY}{what}:{stamp}:{_current(item, repo)[0]}"
        keep_wake(repo, int(n), [], item.get('headRefOid'), key)
        note = send_wake(key, wake, gql)
        forget_put_back(repo, n)
    _log('unlabel', repo, n, ['the label was removed by hand', note])
    return f"{what}: the {LABEL} label was removed by hand; {note}"


def poked_at():
    try:
        return poke_path().stat().st_mtime
    except OSError:
        return 0.0


def ensure_labels(repos=None, sh=None, dry=False, out=print):
    from . import board
    ok = True
    for repo in repos if repos is not None else board.all_repos():
        if dry:
            out(f"would create or update the {LABEL} label on {repo}")
            continue
        try:
            ensure_label(repo, sh)
            out(f"{repo}: {LABEL} label ready")
        except Exception as e:
            ok = False
            out(f"{repo}: {LABEL} label failed: {type(e).__name__}: {str(e)[:160]}")
    return ok


def _res(state, why):
    return {'state': state, 'why': why}


def _log(action, repo, n, notes):
    try:
        from . import eventdb
        eventdb.log_event('blocked', source='blocked', action=action, pr=int(n), repo=repo, notes=notes)
    except Exception:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-blocked', description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    h = sub.add_parser('hold', help='add the native link, the label and the "Blocked by:" comment')
    h.add_argument('repo')
    h.add_argument('n', type=int)
    h.add_argument('--by', action='append', required=True, metavar='OWNER/REPO#N')
    h.add_argument('--reason', required=True)
    c = sub.add_parser('check', help='lift the hold of one item if its blockers closed')
    c.add_argument('repo')
    c.add_argument('n', type=int)
    s = sub.add_parser('sweep', help='check every open blocked item of the swarm repos')
    s.add_argument('--blocker', metavar='OWNER/REPO#N')
    r = sub.add_parser('recheck', help='check only the items that the closed item blocks (native)')
    r.add_argument('item', metavar='OWNER/REPO#N')
    sub.add_parser('labels', help='create or update the label on every swarm repo')
    for p in (h, c, s, r, sub.choices['labels']):
        p.add_argument('--dry', action='store_true')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'hold':
            print(hold(a.repo, a.n, a.by, a.reason, dry=a.dry))
            return 0
        if a.cmd == 'check':
            r = check(a.repo, a.n, dry=a.dry)
            print(f"{r['state']}: {r['why']}")
            return 1 if r['state'] == 'error' else 0
        if a.cmd == 'sweep':
            rs = sweep(blocker=a.blocker, dry=a.dry, out=print)
            print(f"{len(rs)} blocked item(s) checked")
            return 1 if any(r['state'] == 'error' for r in rs) else 0
        if a.cmd == 'recheck':
            parse_ref(a.item)
            rs = recheck([a.item], dry=a.dry, out=print)
            print(f"{len(rs)} blocked item(s) checked")
            return 1 if any(r['state'] == 'error' for r in rs) else 0
        return 0 if ensure_labels(dry=a.dry) else 1
    except HoldError as e:
        print(f"swarm-blocked: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
