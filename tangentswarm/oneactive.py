"""One Active issue per flow PR (tangentswarm #264). Deterministic, no LLM.

A pull request in a flow column belongs to exactly one Active issue. The sanity check
reports a PR that does not (flow-pr-active-count). This module fixes it:

  two or more  the PR closes two or more Active issues. One is kept (an Active issue before a
               Deferred one, then the issue the launch record or the branch name names, then
               the lowest number). The PR is flagged: one comment names the kept issue and
               the extra ones and asks Michal to split the PR or drop the extra closing links,
               and the PR goes to Needs Input (a draft). Not when the PR is combined
               (combined.py, tangentswarm #988): its Active issues are linked as parent and
               child, or Michal or the owner bot approved the combined scope on the PR.
  zero, refiled  every issue the PR closes is closed, and one of them was refiled (marked as
               a duplicate of an issue, or a comment says "refiled as #N", "moved to #N",
               "replaced by #N", "superseded by #N" or "duplicate of #N"). When the new issue
               is open, in this repo and on this board in an issue column, the PR is
               retargeted: a "Fixes #N" line is added to its body and the new issue's card
               moves to Active. When another open PR closes the new issue already, the PR goes
               to Needs Input (tangentswarm #884: platform #1328, its issue #456 closed as a
               duplicate of #457 by mistake). The comment names that PR and the two ways out:
               reopen the closed issue (the next pass moves it to Active), or close the PR.
  zero, closed  every issue the PR closes is closed, none was refiled or closed as a duplicate,
               and no other open PR closes it (tangentswarm #407: platform #789, its issue
               closed by hand). The issue is reopened and its card moves to Active (it is
               added to the board when it has no card). With two or more, the one the launch
               record or the branch name names is taken, else the lowest number.
  zero, no issue  the PR closes no issue (tangentswarm #263, #407). The issue is derived, in
               this order, from the launch record, a "Refs #N" (or "Ref", "References",
               "Related to", "Part of", "See") line in the body, a #N in the title, and the
               branch name (issue-264, gh-264, 264-name, name-264). The first open issue of
               this repo on the board in an issue column that no other open PR closes is taken
               (from the branch name only when it is in Active already: the number may be a
               version). When none is open, the first closed one is reopened. The PR gets a
               "Closes #N" line ("Fixes #N" from the launch record or the branch name) and
               the issue's card moves to Active. A Dependabot PR is skipped (tangentswarm
               #576, noissue.exempt): it needs no issue, and Dependabot writes its body again.
  zero, filed  no issue was named at all: one is filed from the PR title, added to the board,
               moved to Active and linked with "Closes #N". The filed number is kept in a state
               file (SWARM_ONE_ACTIVE_FILED) keyed by repo and PR, so a retry never files two.
  zero, else   the PR goes to Needs Input (a draft) with one comment that says why: for
               example the launch record or the branch name names an issue that cannot be
               taken, or the issue was refiled into another repo.

An issue is never taken when the Triage hold refuses its move (board.triage_hold, tangentswarm
#220: a human-review issue in Triage waits for Michal); the PR goes to Needs Input. The issue
is read again right before its move to Active; when it closed or moved meanwhile, it is not
moved and no comment is posted, so the next pass judges the PR again.

Left alone (another rule's job): a PR whose open issue sits in Inbox, Triage, Discuss or
Backlog (active-gate --promote-missing moves it to Active), and a PR whose issues all carry
the work2 label. A PR in Needs Input, Merging or Human Review gets the comment only: it is
not moved (Needs Input is where it goes; Merging and Human Review are the flight slots).

A closed issue's own card leaves Active in two places: swarm-webhook issue_closed (Done, or
Canceled when not planned) and active-gate --sweep --demote.

Every action reads the PR again first (its column, body, closing issues and their cards and
state), under one lock, so a stale snapshot never moves a card. The comment comes last and
records the outcome: it carries a marker with the verdict. A failed move or edit leaves no
marker, so the next pass tries again. A verdict with its marker posted is done: when Michal
moves the card back to In Progress, that decision stands. It runs in swarm-tick (step 4b, Project 4 from the board snapshot) and in
swarm-webhook when a PR opens and before a PR moves from In Progress to Auto Review.
"""
import contextlib
import fcntl
import json
import os
import re
import tempfile
from pathlib import Path

from . import board, combined, localcfg, noissue

DEFERRED = 'Deferred'  # tangentswarm #82: an issue in Deferred still owns its PR
OWNER_COLS = (board.ACTIVE, DEFERRED)
ISSUE_COLS = (board.INBOX, board.TRIAGE, board.DISCUSS, board.BACKLOG)
FLOW_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.NEEDS_INPUT, board.READY, board.STAGING,
             board.HUMAN_REVIEW)
MOVE_FROM = (board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.READY)  # to Needs Input
FLAG_ONLY = (board.STAGING, board.HUMAN_REVIEW)                    # comment, no move
WORK2 = 'work2'
MARK = '<!-- swarm-one-active'
LOCK = Path(os.environ.get('SWARM_ONE_ACTIVE_LOCK',
                           str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'one-active.lock')))
# tangentswarm #407: the issues filed for PRs that named none, {"owner/repo#pr": issue number}
FILED = Path(os.environ.get('SWARM_ONE_ACTIVE_FILED',
                            str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'one-active-filed.json')))
# tangentswarm #407 (Codex on PR #422): an OPEN issue whose card is in Done or Canceled, or has no
# Status (a reopen or a board add worked, the move to Active did not), is stranded: it moves to Active
REPAIR_COLS = (board.DONE, board.CANCELED, None)

STATUS = '{...on ProjectV2ItemFieldSingleSelectValue{name optionId}}'
CARDS = f'projectItems(first:20){{nodes{{id project{{id}} fieldValueByName(name:"Status"){STATUS}}}}}'
TIMELINE = ('timelineItems(last:40,itemTypes:[MARKED_AS_DUPLICATE_EVENT,ISSUE_COMMENT]){nodes{__typename '
            '...on MarkedAsDuplicateEvent{canonical{__typename ...on Issue{number repository{nameWithOwner}}}} '
            '...on IssueComment{body}}}')
PR_Q = f"""query($owner:String!,$name:String!,$n:Int!){{repository(owner:$owner,name:$name){{pullRequest(number:$n){{
 id number state isDraft author{{__typename login}} headRefName title body {CARDS}
 comments(last:60){{pageInfo{{hasPreviousPage startCursor}} nodes{{author{{__typename login}} body createdAt}}}}
 closingIssuesReferences(first:20){{nodes{{number state stateReason body repository{{nameWithOwner}}
  parent{{number repository{{nameWithOwner}}}}
  labels(first:20){{nodes{{name}}}} {CARDS}
  {TIMELINE}}}}}}}}}}}"""
# tangentswarm #407: closedByPullRequestsReferences lists the open PRs that close the issue. A
# Refs line or a title may name a pull request: issueOrPullRequest reads it without an error.
ISSUE_Q = f"""query($owner:String!,$name:String!,$n:Int!){{repository(owner:$owner,name:$name){{
 issueOrPullRequest(number:$n){{__typename ...on Issue{{
 number state stateReason repository{{nameWithOwner}} labels(first:20){{nodes{{name}}}} {CARDS}
 closedByPullRequestsReferences(first:10){{nodes{{number repository{{nameWithOwner}}}}}}
 {TIMELINE}}}}}}}}}"""

REFILE = re.compile(r'(?i)\b(?:re-?filed(?:\s+(?:as|in|at|to))?|moved\s+to|replaced\s+by|superseded\s+by|'
                    r'duplicate\s+of|continued\s+in)\s*:?\s*'
                    r'(?:https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)|([\w.-]+/[\w.-]+)?#(\d+))')
_ITEM = r'(?:https://github\.com/[\w.-]+/[\w.-]+/issues/\d+|(?:[\w.-]+/[\w.-]+)?#\d+)'
ITEM = re.compile(r'https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)|(?<![\w&])(?:([\w.-]+/[\w.-]+))?#(\d+)\b')
REFS = re.compile(rf'(?i)\b(?:refs?|references?|related\s+to|part\s+of|see(?:\s+also)?)\b\s*:?\s*'
                  rf'({_ITEM}(?:\s*(?:,|and|&)\s*{_ITEM})*)')
BRANCH = (re.compile(r'(?i)(?:^|[/_-])(?:issue|gh)[-_]?(\d+)(?=$|[/_-])'),
          re.compile(r'^(\d+)[-_]'), re.compile(r'[-_](\d+)$'))


# -- reading ------------------------------------------------------------------------------------

def _nodes(conn):
    return (conn or {}).get('nodes') or []


def _labels(node):
    return {l['name'] for l in _nodes((node or {}).get('labels'))}


def card(node, b):
    """(item id, column) of node's card on board b, or (None, None)."""
    for it in _nodes((node or {}).get('projectItems')):
        if (it.get('project') or {}).get('id') == b.id:
            return it.get('id'), board.column(it.get('fieldValueByName'))
    return None, None


def _repo_of(node, default):
    return ((node or {}).get('repository') or {}).get('nameWithOwner') or default


def read_pr(gql, repo, n):
    owner, name = repo.split('/')
    return ((gql(PR_Q, owner=owner, name=name, n=int(n)) or {}).get('repository') or {}).get('pullRequest')


def read_issue(gql, repo, n):
    """The issue node of repo#n, or None when n is a pull request."""
    owner, name = repo.split('/')
    node = ((gql(ISSUE_Q, owner=owner, name=name, n=int(n)) or {}).get('repository') or {}).get('issueOrPullRequest')
    return node if node and node.get('__typename', 'Issue') == 'Issue' else None


def refile_target(issue, repo):
    """(repo, number) of the issue that closed issue was refiled as, or None. The latest
    duplicate mark or refile comment wins."""
    for ev in reversed(_nodes(issue.get('timelineItems'))):
        if ev.get('__typename') == 'MarkedAsDuplicateEvent':
            c = ev.get('canonical') or {}
            if c.get('number'):
                return _repo_of(c, repo), c['number']
        elif ev.get('__typename') == 'IssueComment':
            m = None
            for m in REFILE.finditer(ev.get('body') or ''):
                pass
            if m:
                if m.group(2):
                    return m.group(1), int(m.group(2))
                return m.group(3) or repo, int(m.group(4))
    return None


def named_refs(text, repo):
    """The issue numbers of this repo that a "Refs #N" line (or Ref, References, Related to,
    Part of, See) in text names, in order (tangentswarm #407: platform #783 says "Refs #693, #743")."""
    out = []
    for m in REFS.finditer(text or ''):
        out += [k for k in _items(m.group(1), repo) if k not in out]
    return out


def title_refs(title, repo):
    """The issue numbers of this repo that a PR title names (#N, owner/repo#N or an issue URL)."""
    return _items(title, repo)


def _items(text, repo):
    """Issue numbers of repo in text. Class 4: "platform #782" in a tangentswarm PR is another
    repo's issue: a bare #N right after the name of another board repo is skipped."""
    others = {r.split('/')[-1].lower() for r in board.all_repos()} - {repo.split('/')[-1].lower()}
    out, skipped = [], None  # skipped: the end of the last skipped #N ("platform #782, #783")
    text = text or ''
    for m in ITEM.finditer(text):
        r, k = (m.group(1), m.group(2)) if m.group(2) else (m.group(3) or repo, m.group(4))
        if not (m.group(2) or m.group(3)):
            before = re.search(r'([\w.-]+)\s+$', text[:m.start()])
            listed = skipped is not None and re.fullmatch(r'\s*(?:,|and|&)\s*', text[skipped:m.start()])
            if listed or (before and before.group(1).lower() in others):
                skipped = m.end()
                continue
        skipped = None
        if r.lower() == repo.lower() and int(k) not in out:
            out.append(int(k))
    return out


def taken_by(issue, repo, n):
    """The other open PRs of repo that close issue (not PR n): an issue has one flow PR."""
    return sorted(p['number'] for p in _nodes((issue or {}).get('closedByPullRequestsReferences'))
                  if _repo_of(p, repo) == repo and p.get('number') != n)


def reopenable(issue, repo, n):
    """Why closed issue cannot be reopened for PR n, or None (tangentswarm #407)."""
    if WORK2 in _labels(issue):
        return 'has the work2 label'
    if issue.get('stateReason') == 'DUPLICATE' or refile_target(issue, repo):
        return 'was closed as a duplicate or refiled'
    other = taken_by(issue, repo, n)
    if other:
        return f"is closed by another open PR ({', '.join(f'#{k}' for k in other)})"
    return None


def branch_issue(branch):
    """The issue number a branch name names (issue-264, gh-264, 264-name, name-264), or None."""
    for rx in BRANCH:
        m = rx.search(branch or '')
        if m:
            return int(m.group(1))
    return None


def approval_of(gql, pr, repo):
    """The approval reader of judge for PR node pr: combined.approved over every comment of the
    PR (the older pages are read too, so an approval on a long PR is not lost)."""
    from . import shotswaiver
    return lambda: combined.approved(shotswaiver.all_comments(pr, gql), repo)


# -- the verdict --------------------------------------------------------------------------------

def judge(pr, b, repo, launched=None, issue_reader=None, approval=None):
    """The verdict for PR pr (read_pr's node) on board b: a dict with 'kind' in ok, skip, two,
    retarget, fixes, reopen, file, needs_input, and 'why'. two: keep, extra (issue numbers); retarget:
    old, new, item, col; fixes: new, item, col; needs_input: 'ask' when the comment needs its own
    question. launched: the issue the launch record names.
    issue_reader(repo, n) -> issue node (read_issue). approval() -> the issue numbers of an approved
    combined scope (approval_of)."""
    item, col = card(pr, b)
    if (pr or {}).get('state') != 'OPEN':
        return dict(kind='skip', why='not open')
    if col not in FLOW_COLS:
        return dict(kind='skip', why=f"in {col or 'no column'}, not a flow column")
    closes = [i for i in _nodes(pr.get('closingIssuesReferences')) if _repo_of(i, repo) == repo]
    mine = [i for i in closes if WORK2 not in _labels(i)]
    if closes and not mine:
        return dict(kind='skip', why='closes only work2 issues')
    if not closes and noissue.exempt(pr):
        # tangentswarm #576: no issue is filed for it and its body is not edited (Dependabot
        # writes the body again on a rebase)
        return dict(kind='skip', why='a Dependabot PR needs no issue')
    owners = [(i, card(i, b)[1]) for i in mine if i.get('state') == 'OPEN' and card(i, b)[1] in OWNER_COLS]
    if len(owners) == 1:
        return dict(kind='ok', why=f"one Active issue #{owners[0][0]['number']}")
    if len(owners) > 1:
        whole = combined.why([i for i, _ in owners], closes, repo, approval)  # tangentswarm #988
        if whole:
            return dict(kind='ok', why=whole)
        named = launched or branch_issue(pr.get('headRefName'))
        keep = min(owners, key=lambda t: (t[1] != board.ACTIVE, t[0]['number'] != named, t[0]['number']))[0]['number']
        extra = sorted(i['number'] for i, _ in owners if i['number'] != keep)
        return dict(kind='two', keep=keep, extra=extra,
                    why=f"closes {len(owners)} Active issues ({', '.join(f'#{i}' for i in [keep] + extra)})")
    reader = issue_reader or (lambda r, n: None)
    for i in mine:
        if i.get('state') == 'OPEN' and card(i, b)[0] and card(i, b)[1] not in REPAIR_COLS:
            # its card is in the wrong column: active-gate or the sanity check says so
            return dict(kind='skip', why=f"its issue #{i['number']} is in {card(i, b)[1]}")
    stranded = [i for i in mine if i.get('state') == 'OPEN']
    if stranded:
        # tangentswarm #407: an open issue with no card (a filed issue whose add did not show
        # yet, or one never put on the board), or a card in Done, Canceled or no Status (Codex on
        # PR #422: a reopen or an add worked, the move did not): it goes to Active now
        named = launched or branch_issue(pr.get('headRefName'))
        k = min(stranded, key=lambda i: (i['number'] != named, i['number']))['number']
        item, col = card(next(i for i in stranded if i['number'] == k), b)
        where = f"is in {col}" if item and col else (f"has no Status on Project {b.number}" if item
                                                      else f"has no card on Project {b.number}")
        other = taken_by(reader(repo, k), repo, pr.get('number'))
        if other:
            return dict(kind='needs_input', why=f"its issue #{k} {where} and is "
                                                f"closed by another open PR ({', '.join(f'#{o}' for o in other)})")
        return dict(kind='fixes', new=k, item=item, col=col, line=f"Fixes #{k}",
                    why=f"its issue #{k} {where}; it moves to Active")
    if mine:
        olds = sorted(i['number'] for i in mine)
        targets = {t for t in (refile_target(i, repo) for i in mine) if t}
        shown = ', '.join(f'#{n}' for n in olds)
        if len(targets) == 1:
            trepo, tn = next(iter(targets))
            if trepo != repo:
                return dict(kind='needs_input', why=f"its issue {shown} is closed and was refiled as {trepo}#{tn}, "
                                                    f"in another repo")
            target = reader(trepo, tn)
            got = _usable(target, b, tn)
            other = taken_by(target, repo, pr.get('number')) if got.get('ok') else []
            if other:
                # tangentswarm #884: claim() refuses this target on every pass. Only a person can
                # say if the duplicate mark is right, so the closed issue is not reopened here.
                dups = ', '.join(f'#{k}' for k in sorted(i['number'] for i in mine if refile_target(i, repo)))
                return dict(kind='needs_input',
                            why=f"its issue {shown} is closed and was refiled as #{tn}, but #{tn} is closed by "
                                f"another open PR ({', '.join(f'#{o}' for o in other)})",
                            ask=f"If {dups} is not a duplicate of #{tn}, reopen it: the swarm then moves it to "
                                f"Active, and you move this PR's card back to In Progress. If it is a duplicate, "
                                f"close this PR.")
            if got.get('ok'):
                return dict(kind='retarget', old=olds, new=tn, item=got['item'], col=got['col'],
                            why=f"its issue {shown} is closed and was refiled as #{tn}")
            return dict(kind='needs_input', why=f"its issue {shown} is closed and was refiled as #{tn}, "
                                                f"but #{tn} {got['why']}")
        if len(targets) > 1:
            return dict(kind='needs_input', why=f"its issues {shown} are closed and were refiled as "
                                                + ', '.join(f'{r}#{n}' for r, n in sorted(targets)))
        # tangentswarm #407 (platform #789): its issue was closed by hand while the PR was open
        named = launched or branch_issue(pr.get('headRefName'))
        pick = min(mine, key=lambda i: (i['number'] != named, i['number']))
        full = reader(repo, pick['number']) or pick
        no = reopenable(full, repo, pr.get('number'))
        if no:
            return dict(kind='needs_input', why=f"its issue {shown} is closed, no refiled issue was found, "
                                                f"and #{pick['number']} {no}")
        return dict(kind='reopen', new=pick['number'], link=False,
                    why=f"its issue #{pick['number']} is closed (no refiled issue); it is reopened")
    return _derive(pr, b, repo, launched, reader)


def _derive(pr, b, repo, launched, reader):
    """The verdict for a PR that closes no issue (tangentswarm #263, #407): take the issue the
    launch record, a Refs line, the title or the branch name names; reopen a closed one; file
    one when none is named. Needs Input only when the launch record or the branch name names an
    issue that cannot be taken (filing a second issue for it would split the work)."""
    n = pr.get('number')
    sources = [(launched, 'launch record')] if launched else []
    sources += [(k, 'Refs line') for k in named_refs(pr.get('body'), repo)]
    sources += [(k, 'title') for k in title_refs(pr.get('title'), repo)]
    br = branch_issue(pr.get('headRefName'))
    if br:
        sources.append((br, 'branch name'))
    seen, closed, blocked = set(), None, None
    for k, src in sources:
        if k in seen:
            continue
        seen.add(k)
        issue = reader(repo, k)
        if issue and issue.get('state') == 'CLOSED':
            no = reopenable(issue, repo, n)
            if src == 'launch record':  # the launch record names the ticket: it decides
                if no:
                    return dict(kind='needs_input', why=f"it closes no issue, and #{k} (named by the {src}) "
                                                        f"is closed and {no}")
                return dict(kind='reopen', new=k, link=True, src=src,
                            why=f"it closes no issue; the {src} names #{k}, which is closed; it is reopened")
            if not no and closed is None and src != 'branch name':
                closed = (k, src)
            continue
        got = _usable(issue, b, k, cardless=src in ('Refs line', 'title'))
        if got.get('ok') and src == 'branch name' and got['col'] != board.ACTIVE:
            # a number in a branch name may be a version, not a ticket: only an issue already in
            # Active (launched, waiting for its PR) is taken from it
            got = dict(why=f"is in {got['col']}, not Active")
        other = taken_by(issue, repo, n) if got.get('ok') else []
        if other:
            got = dict(why=f"is closed by another open PR ({', '.join(f'#{o}' for o in other)})")
        if got.get('ok'):
            word = 'Fixes' if src in ('launch record', 'branch name') else 'Closes'
            return dict(kind='fixes', new=k, item=got['item'], col=got['col'], line=f"{word} #{k}",
                        why=f"it closes no issue; the {src} names #{k}")
        if src == 'launch record':
            return dict(kind='needs_input', why=f"it closes no issue, and #{k} (named by the {src}) {got['why']}")
        if blocked is None and got['why'] != 'was not found' and (
                src == 'branch name' or got['why'].startswith('refused') or got['why'] == 'has the work2 label'):
            # Codex on PR #422: a Triage hold (or work2) on a named issue is never bypassed by
            # filing a second issue: the PR waits in Needs Input
            blocked = f"#{k} (named by the {src}) {got['why']}"
    if closed:
        k, src = closed
        return dict(kind='reopen', new=k, link=True, src=src,
                    why=f"it closes no issue; the {src} names #{k}, which is closed; it is reopened")
    if blocked:
        return dict(kind='needs_input', why=f"it closes no issue, and {blocked}")
    if not (pr.get('title') or '').strip():
        return dict(kind='needs_input', why='it closes no issue, names none, and has no title to file one from')
    return dict(kind='file', why='it closes no issue and names none; an issue is filed from its title')


def _usable(issue, b, n, also=(), cardless=False):
    """{'ok', 'item', 'col'} when issue can be a flow PR's Active issue, else {'why'}. also: more
    columns it may come from (Done, Canceled for a reopened issue). cardless: an issue with no
    card is usable (item None): it is added to the board (tangentswarm #407)."""
    if not issue:
        return dict(why='was not found')
    if issue.get('state') != 'OPEN':
        return dict(why='is closed')
    if WORK2 in _labels(issue):
        return dict(why='has the work2 label')
    item, col = card(issue, b)
    if not item:
        if cardless:
            return dict(ok=True, item=None, col=None)
        return dict(why=f'has no card on Project {b.number}')
    if col not in ISSUE_COLS + OWNER_COLS + REPAIR_COLS + tuple(also):
        return dict(why=f'is in {col}, not an issue column')
    # Codex on PR #306: a human-review issue in Triage waits for Michal (tangentswarm #220)
    held = col != board.ACTIVE and board.triage_hold(
        dict(kind='issue', col=col, labels=sorted(_labels(issue)), number=n), board.ACTIVE)
    if held:
        return dict(why=held)
    return dict(ok=True, item=item, col=col)


def sig(v):
    """The marker text of a verdict: the same verdict is never posted twice."""
    if v['kind'] == 'two':
        return f"two {v['keep']} {' '.join(map(str, v['extra']))}"
    if v['kind'] in ('retarget', 'fixes', 'reopen'):
        return f"{v['kind']} {v['new']}"
    if v['kind'] == 'file':
        return 'file'
    return f"needs_input {v['why']}"


def posted(pr, v):
    tag = f"{MARK} {sig(v)} -->"
    return any(tag in (c.get('body') or '') for c in _nodes(pr.get('comments')))


# -- acting ---------------------------------------------------------------------------------------

@contextlib.contextmanager
def locked(path=None):
    """One fixer at a time (swarm-tick, swarm-webhook): each acts on a fresh read inside it."""
    path = Path(path or LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Fixer:
    """Reads, judges and fixes one PR at a time. g: the hr-gate globals (gql, board moves);
    sh(argv) runs gh. Every tool is injectable for tests."""

    def __init__(self, g, sh, b=None, repo=None, dry=False, out=None, move=None, make_draft=None, add=None,
                 filed=None):
        self.g, self.sh, self.dry = g, sh, dry
        self.b = b or board.DEFAULT
        self.repo = repo or self.b.repos[0]
        self.out = out or (lambda line: None)
        self._move = move or (lambda item, col, n, kind: board.move_card(self.g, item, col, self.sh, n=n, b=self.b,
                                                                         repo=self.repo, kind=kind))
        self._draft = make_draft or (lambda n: board.make_draft(n, self.repo, self.sh))
        self._add = add or self._project_add
        self.filed = Path(filed or FILED)

    def _project_add(self, k):
        from . import alerts
        alerts.project_add(f"https://github.com/{self.repo}/issues/{k}", self.sh, project=self.b)

    def say(self, line):
        self.out(f"{self.repo}#{line}")
        return line

    def check(self, n, launched=None):
        """Read PR n now, judge it and act. Returns the verdict (with 'did': the actions)."""
        with locked():
            pr = read_pr(self.g['gql'], self.repo, n)
            if not pr:
                return dict(kind='skip', why='not found', did=[])
            v = judge(pr, self.b, self.repo, launched,
                      lambda r, k: read_issue(self.g['gql'], r, k), approval_of(self.g['gql'], pr, self.repo))
            v['did'] = []
            if v['kind'] in ('ok', 'skip'):
                return v
            if posted(pr, v):  # done before; a later move by Michal (back to In Progress) stands
                v['done_before'] = True
                return v
            # tangentswarm #407: an action that did not finish (False) posts no comment; the
            # webhook does not move such a PR to Auto Review, and the next pass tries again
            v['incomplete'] = getattr(self, 'do_' + v['kind'])(n, pr, v) is False
            return v

    def comment(self, n, pr, v, text, question=False):
        """The comment is the record of the outcome: it is posted last, after the moves and
        edits worked, so a failed step leaves no marker and the next pass tries again."""
        from .stophook import QUESTION_MARK
        body = f"{MARK} {sig(v)} -->\n" + (f"{QUESTION_MARK}\n" if question else '') + text
        if self.dry:
            v['did'].append(self.say(f"{n}: would comment: {text.splitlines()[0]}"))
            return
        self.sh(['gh', 'pr', 'comment', str(n), '-R', self.repo, '--body', body])
        v['did'].append(self.say(f"{n}: commented: {text.splitlines()[0]}"))

    def to_needs_input(self, n, pr, v):
        item, col = card(pr, self.b)
        if col not in MOVE_FROM or not item:
            return
        if self.dry:
            v['did'].append(self.say(f"{n}: would move {col} -> {board.NEEDS_INPUT}"))
            return
        self._move(item, board.NEEDS_INPUT, n, 'pr')
        if not pr.get('isDraft'):
            self._draft(n)  # Needs Input holds drafts (the sanity rule not-draft)
        v['did'].append(self.say(f"{n}: {col} -> {board.NEEDS_INPUT}"))

    def do_two(self, n, pr, v):
        extra = ', '.join(f'#{i}' for i in v['extra'])
        self.to_needs_input(n, pr, v)
        self.comment(n, pr, v, f"This PR closes {len(v['extra']) + 1} Active issues: #{v['keep']} and {extra}. "
                               f"A PR in a flow column belongs to exactly one Active issue (tangentswarm #264). "
                               f"Keep #{v['keep']}. Split the PR, or drop the closing link of {extra} "
                               f"(write \"Part of\" for it), then move the card back to In Progress. "
                               f"To keep them in one PR (tangentswarm #988), link them as parent and sub-issue, "
                               f"or {localcfg.HUMAN} or the board owner bot writes this line here: "
                               f"\"{combined.approval_line([v['keep']] + v['extra'])}\".",
                     question=True)

    def do_needs_input(self, n, pr, v):
        ask = v.get('ask') or ('Add a "Fixes #N" line for the issue it does, then move the card back to '
                               'In Progress.')
        self.to_needs_input(n, pr, v)
        self.comment(n, pr, v, f"This PR has no Active issue: {v['why']}. A PR in a flow column belongs to "
                               f"exactly one Active issue (tangentswarm #264). {ask}", question=True)

    def do_retarget(self, n, pr, v):
        old = ', '.join(f'#{i}' for i in v['old'])
        if not self.claim(n, pr, v, v['new'], f"Fixes #{v['new']} (refiled from {old})"):
            return False
        self.comment(n, pr, v, f"Retargeted: {v['why']}. Added \"Fixes #{v['new']}\" to the body and moved "
                               f"#{v['new']} to Active (tangentswarm #264).")

    def do_fixes(self, n, pr, v):
        line = v.get('line') or f"Fixes #{v['new']}"
        if not self.claim(n, pr, v, v['new'], line):
            return False
        self.comment(n, pr, v, f"This PR had no Active issue: {v['why']}. Its closing link is \"{line}\", and "
                               f"#{v['new']} moved to Active (tangentswarm #264, #407).")

    def do_reopen(self, n, pr, v):
        """tangentswarm #407: the PR's issue (its closing link, or the one a Refs line or the title
        names) is closed: reopen it and move it to Active."""
        k = v['new']
        line = f"Closes #{k}"
        if not self.claim(n, pr, v, k, line if v.get('link') else None, reopen=True):
            return False
        added = f" Added \"{line}\" to the body." if v.get('link') else ''
        self.comment(n, pr, v, f"This PR had no Active issue: {v['why']}.{added} Reopened #{k} and moved it "
                               f"to Active (tangentswarm #264, #407).")

    def do_file(self, n, pr, v):
        """tangentswarm #407: the PR names no issue at all: file one from its title, link it and
        move it to Active. The number is recorded as soon as the issue exists, so a retry after a
        failed edit or move reuses it and never files a second issue."""
        k = filed_issue(self.repo, n, self.filed)
        if k is None:
            title = (pr.get('title') or '').strip()
            if self.dry:
                v['did'].append(self.say(f"{n}: would file an issue \"{title}\", link it and move it to Active"))
                return True
            out = self.sh(['gh', 'issue', 'create', '-R', self.repo, '--title', title, '--body',
                           f"Filed by the swarm for https://github.com/{self.repo}/pull/{n}, which closed no "
                           f"issue and named none. A PR in a flow column belongs to exactly one Active issue "
                           f"(tangentswarm #264, #407)."])
            m = re.search(r'/issues/(\d+)', out or '')
            if not m:
                raise RuntimeError(f"gh issue create gave no issue URL: {(out or '').strip()[:120]}")
            k = int(m.group(1))
            record_filed(self.repo, n, k, self.filed)
            v['did'].append(self.say(f"{n}: filed #{k} \"{title}\""))
        v['new'] = k
        if not self.claim(n, pr, v, k, f"Closes #{k}"):
            return False
        self.comment(n, pr, v, f"This PR closed no issue and named none. Filed #{k} from its title, added "
                               f"\"Closes #{k}\" to the body and moved #{k} to Active (tangentswarm #264, #407).")

    def claim(self, n, pr, v, k, line=None, reopen=False):
        """Link #k to PR n (when line) and bring it to Active. Codex on PR #422: no other open PR
        may close #k: that is checked on a fresh read before the link, and again before the move;
        a link this pass added is taken out again when #k does not reach Active, so a half-done
        try never leaves the PR closing an issue another PR owns. A failed edit raises before the
        move: the next pass tries again. True when #k is in Active at the end; False leaves no
        comment, so the next pass judges again."""
        other = taken_by(read_issue(self.g['gql'], self.repo, k), self.repo, n)
        if other:
            return self._not_moved(v, k, f"is closed by another open PR ({', '.join(f'#{o}' for o in other)})")
        added = bool(line) and self.link(n, pr, k, line, v)
        if self.to_active(n, v, k, reopen=reopen):
            return True
        if added:
            self.unlink(n, k, line, v)
        return False

    def body_now(self, n, pr):
        """The PR body read now (Codex on PR #422: a person or another handler may have edited it
        since the check read the PR; a body edit is a whole-body write, so it starts from this)."""
        got = read_pr(self.g['gql'], self.repo, n)
        return ((got or pr).get('body') or '')

    def link(self, n, pr, k, line, v):
        """Append line (a closing link to #k) to the PR body read now, unless it has one.
        True when the body was edited."""
        body = self.body_now(n, pr) if not self.dry else (pr.get('body') or '')
        if re.search(rf'(?im)^\s*(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s*:?\s+#{k}\b', body):
            return False
        if self.dry:
            v['did'].append(self.say(f"{n}: would add \"{line}\""))
            return False
        self.sh(['gh', 'pr', 'edit', str(n), '-R', self.repo, '--body', body.rstrip() + f"\n\n{line}\n"])
        v['did'].append(self.say(f"{n}: added \"{line}\""))
        return True

    def unlink(self, n, k, line, v):
        """Take out only the line this pass added, from the body read now: every other edit made
        since stays (Codex on PR #422). Nothing is written when the line is gone already."""
        body = self.body_now(n, {})
        hits = list(re.finditer(rf'(?m)\n*^{re.escape(line)}[ \t]*$\n?', body))
        if not hits:
            v['did'].append(self.say(f"{n}: \"{line}\" is gone already"))
            return
        m = hits[-1]
        rest = body[:m.start()] + ('\n' if m.start() and m.end() < len(body) else '') + body[m.end():]
        self.sh(['gh', 'pr', 'edit', str(n), '-R', self.repo, '--body', rest])
        v['did'].append(self.say(f"{n}: took \"{line}\" out again (#{k} did not reach Active)"))

    def to_active(self, n, v, k, reopen=False):
        """Move issue k of PR n to Active, on a read made now (Codex on PR #306: it may have closed
        or moved since the verdict). reopen: a closed issue is reopened first (tangentswarm #407).
        An issue with no card is added to the board first; one in Done, Canceled or with no
        Status moves too (REPAIR_COLS). True when the issue is in Active at the end."""
        issue = read_issue(self.g['gql'], self.repo, k)
        if reopen and issue and issue.get('state') == 'CLOSED':
            no = reopenable(issue, self.repo, n)
            if no:
                return self._not_moved(v, k, f"is closed and {no}")
            if self.dry:
                v['did'].append(self.say(f"{k}: would reopen it and move it to Active (the issue of #{n})"))
                return True
            self.sh(['gh', 'issue', 'reopen', str(k), '-R', self.repo])
            v['did'].append(self.say(f"{k}: reopened (the issue of #{n})"))
            issue = read_issue(self.g['gql'], self.repo, k)
        other = taken_by(issue, self.repo, n)
        if other:  # class 1: another PR took the issue since the verdict
            return self._not_moved(v, k, f"is closed by another open PR ({', '.join(f'#{o}' for o in other)})")
        got = _usable(issue, self.b, k, cardless=True)
        if got.get('ok') and not got['item']:
            if self.dry:
                v['did'].append(self.say(f"{k}: would add it to Project {self.b.number} and move it to Active"))
                return True
            self._add(k)
            v['did'].append(self.say(f"{k}: added to Project {self.b.number}"))
            got = _usable(read_issue(self.g['gql'], self.repo, k), self.b, k)
        if not got.get('ok'):
            return self._not_moved(v, k, got['why'])
        if got['col'] != board.ACTIVE:
            if self.dry:
                v['did'].append(self.say(f"{k}: would move {got['col']} -> Active (the issue of #{n})"))
                return True
            self._move(got['item'], board.ACTIVE, k, 'issue')
            v['did'].append(self.say(f"{k}: {got['col']} -> Active (the issue of #{n})"))
        return True

    def _not_moved(self, v, k, why):
        v['did'].append(self.say(f"{k}: not moved to Active: it {why} now"))
        return False


# -- the filed issues (tangentswarm #407) ---------------------------------------------------------

def _filed_key(repo, n):
    return f"{repo.lower()}#{int(n)}"


def _read_filed(path):
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def filed_issue(repo, n, path=None):
    """The issue number filed before for PR repo#n, or None."""
    k = _read_filed(path or FILED).get(_filed_key(repo, n))
    return k if isinstance(k, int) else None


def record_filed(repo, n, k, path=None):
    """Keep issue k as the one filed for PR repo#n: a locked read-modify-write, written
    atomically (a temp file and a rename)."""
    path = Path(path or FILED)
    with locked(path.with_name(path.name + '.lock')):
        d = _read_filed(path)
        d[_filed_key(repo, n)] = int(k)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
        with os.fdopen(fd, 'w') as f:
            json.dump(d, f, indent=1, sort_keys=True)
        os.replace(tmp, path)


# -- the board pass -------------------------------------------------------------------------------

def suspects(snap):
    """The open platform PRs in a flow column whose snapshot data does not
    show exactly one Active (or Deferred) issue. Only these are read again."""
    from . import boardcache
    owners = {c['number'] for it, c in boardcache.open_issues(snap) if boardcache.col(it) in OWNER_COLS}
    out = []
    for it, c in boardcache.open_prs(snap):
        if boardcache.col(it) not in FLOW_COLS:
            continue
        mine = [i for i in boardcache.closes(c) if WORK2 not in _labels(i)]
        if not boardcache.closes(c) and noissue.exempt(c):
            continue  # tangentswarm #576: a Dependabot PR needs no issue
        if sum(i['number'] in owners for i in mine) != 1:
            out.append(c['number'])
    return sorted(out)


def launched_issues(st=None):
    """{PR number: issue number} from the launch records (slots unstarted)."""
    if st is None:
        from . import slots
        try:
            st = slots.load()
        except Exception:
            return {}
    out = {}
    for k, rec in ((st or {}).get('unstarted') or {}).items():
        if str(k).isdigit() and isinstance(rec, dict) and isinstance(rec.get('issue'), int):
            out[int(k)] = rec['issue']
    return out


def run(g, sh, snap, dry=False, out=None, fixer=None, launched=None):
    """Check each suspect PR of the Project 4 snapshot. Returns [(n, verdict)]. An error on one
    PR is reported and the next PR is checked."""
    f = fixer or Fixer(g, sh, dry=dry, out=out)
    launched = launched_issues() if launched is None else launched
    done = []
    for n in suspects(snap):
        try:
            done.append((n, f.check(n, launched.get(n))))
        except Exception as e:
            f.say(f"{n}: one-active check failed: {type(e).__name__}: {str(e)[:160]}")
            done.append((n, dict(kind='error', why=str(e)[:160], did=[])))
    return done
