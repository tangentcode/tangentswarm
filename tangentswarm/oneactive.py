"""One Active issue per flow PR (tangentswarm #264). Deterministic, no LLM.

A pull request in a flow column belongs to exactly one Active issue. The sanity check
reports a PR that does not (flow-pr-active-count). This module fixes it:

  two or more  the PR closes two or more Active issues. One is kept (an Active issue before a
               Deferred one, then the issue the launch record or the branch name names, then
               the lowest number). The PR is flagged: one comment names the kept issue and
               the extra ones and asks Michal to split the PR or drop the extra closing links,
               and the PR goes to Needs Input (a draft).
  zero, refiled  every issue the PR closes is closed, and one of them was refiled (marked as
               a duplicate of an issue, or a comment says "refiled as #N", "moved to #N",
               "replaced by #N", "superseded by #N" or "duplicate of #N"). When the new issue
               is open, in this repo and on this board in an issue column, the PR is
               retargeted: a "Fixes #N" line is added to its body and the new issue's card
               moves to Active.
  zero, no issue  the PR closes no issue (tangentswarm #263, merged into #264). When the
               launch record names an open issue of this repo on the board, or the branch name
               (issue-264, gh-264, 264-name, name-264) names one that is in Active already, a
               "Fixes #N" line is added and that issue's card moves to Active.
  zero, else   the PR goes to Needs Input (a draft) with one comment that says why.

An issue is never taken when the Triage hold refuses its move (board.triage_hold, tangentswarm
#220: a human-review issue in Triage waits for Michal); the PR goes to Needs Input. The issue
is read again right before its move to Active; when it closed or moved meanwhile, it is not
moved and no comment is posted, so the next pass judges the PR again.

Left alone (another rule's job): a PR whose open issue sits in Inbox, Triage, Discuss or
Backlog (active-gate --promote-missing moves it to Active), and a PR whose issues all carry
the work2 label. A PR in Needs Input, Staging or Human Review gets the comment only: it is
not moved (Needs Input is where it goes; Staging and Human Review are the flight slots).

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
import os
import re
from pathlib import Path

from . import board

DEFERRED = 'Deferred'  # tangentswarm #82: an issue in Deferred still owns its PR
OWNER_COLS = (board.ACTIVE, DEFERRED)
ISSUE_COLS = (board.INBOX, board.TRIAGE, board.DISCUSS, board.BACKLOG)
FLOW_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.NEEDS_INPUT, board.READY, board.STAGING,
             board.HUMAN_REVIEW)
MOVE_FROM = (board.IN_PROGRESS, board.AUTO_REVIEW, board.READY)  # to Needs Input
FLAG_ONLY = (board.STAGING, board.HUMAN_REVIEW)                    # comment, no move
WORK2 = 'work2'
MARK = '<!-- swarm-one-active'
LOCK = Path(os.environ.get('SWARM_ONE_ACTIVE_LOCK',
                           str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'one-active.lock')))

STATUS = '{...on ProjectV2ItemFieldSingleSelectValue{name optionId}}'
CARDS = f'projectItems(first:20){{nodes{{id project{{id}} fieldValueByName(name:"Status"){STATUS}}}}}'
PR_Q = f"""query($owner:String!,$name:String!,$n:Int!){{repository(owner:$owner,name:$name){{pullRequest(number:$n){{
 number state isDraft headRefName body {CARDS}
 comments(last:60){{nodes{{body}}}}
 closingIssuesReferences(first:20){{nodes{{number state stateReason repository{{nameWithOwner}}
  labels(first:20){{nodes{{name}}}} {CARDS}
  timelineItems(last:40,itemTypes:[MARKED_AS_DUPLICATE_EVENT,ISSUE_COMMENT]){{nodes{{__typename
   ...on MarkedAsDuplicateEvent{{canonical{{__typename ...on Issue{{number repository{{nameWithOwner}}}}}}}}
   ...on IssueComment{{body}}}}}}}}}}}}}}}}"""
ISSUE_Q = f"""query($owner:String!,$name:String!,$n:Int!){{repository(owner:$owner,name:$name){{issue(number:$n){{
 number state repository{{nameWithOwner}} labels(first:20){{nodes{{name}}}} {CARDS}}}}}}}"""

REFILE = re.compile(r'(?i)\b(?:re-?filed(?:\s+(?:as|in|at|to))?|moved\s+to|replaced\s+by|superseded\s+by|'
                    r'duplicate\s+of|continued\s+in)\s*:?\s*'
                    r'(?:https://github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)|([\w.-]+/[\w.-]+)?#(\d+))')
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
    owner, name = repo.split('/')
    return ((gql(ISSUE_Q, owner=owner, name=name, n=int(n)) or {}).get('repository') or {}).get('issue')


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


def branch_issue(branch):
    """The issue number a branch name names (issue-264, gh-264, 264-name, name-264), or None."""
    for rx in BRANCH:
        m = rx.search(branch or '')
        if m:
            return int(m.group(1))
    return None


# -- the verdict --------------------------------------------------------------------------------

def judge(pr, b, repo, launched=None, issue_reader=None):
    """The verdict for PR pr (read_pr's node) on board b: a dict with 'kind' in ok, skip, two,
    retarget, fixes, needs_input, and 'why'. two: keep, extra (issue numbers); retarget:
    old, new, item, col; fixes: new, item, col. launched: the issue the launch record names.
    issue_reader(repo, n) -> issue node (read_issue)."""
    item, col = card(pr, b)
    if (pr or {}).get('state') != 'OPEN':
        return dict(kind='skip', why='not open')
    if col not in FLOW_COLS:
        return dict(kind='skip', why=f"in {col or 'no column'}, not a flow column")
    closes = [i for i in _nodes(pr.get('closingIssuesReferences')) if _repo_of(i, repo) == repo]
    mine = [i for i in closes if WORK2 not in _labels(i)]
    if closes and not mine:
        return dict(kind='skip', why='closes only work2 issues')
    owners = [(i, card(i, b)[1]) for i in mine if i.get('state') == 'OPEN' and card(i, b)[1] in OWNER_COLS]
    if len(owners) == 1:
        return dict(kind='ok', why=f"one Active issue #{owners[0][0]['number']}")
    if len(owners) > 1:
        named = launched or branch_issue(pr.get('headRefName'))
        keep = min(owners, key=lambda t: (t[1] != board.ACTIVE, t[0]['number'] != named, t[0]['number']))[0]['number']
        extra = sorted(i['number'] for i, _ in owners if i['number'] != keep)
        return dict(kind='two', keep=keep, extra=extra,
                    why=f"closes {len(owners)} Active issues ({', '.join(f'#{i}' for i in [keep] + extra)})")
    for i in mine:
        if i.get('state') == 'OPEN':
            if card(i, b)[0]:  # its card is in the wrong column: active-gate or the sanity check says so
                return dict(kind='skip', why=f"its issue #{i['number']} is in {card(i, b)[1]}")
            return dict(kind='needs_input', why=f"its issue #{i['number']} has no card on Project {b.number}")
    reader = issue_reader or (lambda r, n: None)
    if mine:
        olds = sorted(i['number'] for i in mine)
        targets = {t for t in (refile_target(i, repo) for i in mine) if t}
        shown = ', '.join(f'#{n}' for n in olds)
        if len(targets) == 1:
            trepo, tn = next(iter(targets))
            if trepo != repo:
                return dict(kind='needs_input', why=f"its issue {shown} is closed and was refiled as {trepo}#{tn}, "
                                                    f"in another repo")
            got = _usable(reader(trepo, tn), b, tn)
            if got.get('item'):
                return dict(kind='retarget', old=olds, new=tn, item=got['item'], col=got['col'],
                            why=f"its issue {shown} is closed and was refiled as #{tn}")
            return dict(kind='needs_input', why=f"its issue {shown} is closed and was refiled as #{tn}, "
                                                f"but #{tn} {got['why']}")
        if len(targets) > 1:
            return dict(kind='needs_input', why=f"its issues {shown} are closed and were refiled as "
                                                + ', '.join(f'{r}#{n}' for r, n in sorted(targets)))
        return dict(kind='needs_input', why=f"its issue {shown} is closed and no refiled issue was found")
    cand = launched or branch_issue(pr.get('headRefName'))
    if cand:
        got = _usable(reader(repo, cand), b, cand)
        if got.get('item') and not launched and got['col'] != board.ACTIVE:
            # a number in a branch name may be a version, not a ticket: only an issue already in
            # Active (launched, waiting for its PR) is taken from it
            got = dict(why=f"is in {got['col']}, not Active")
        if got.get('item'):
            return dict(kind='fixes', new=cand, item=got['item'], col=got['col'],
                        why=f"it closes no issue; the {'launch record' if launched else 'branch name'} names #{cand}")
        return dict(kind='needs_input', why=f"it closes no issue, and #{cand} (named by the "
                                            f"{'launch record' if launched else 'branch name'}) {got['why']}")
    return dict(kind='needs_input', why='it closes no issue (no Fixes line), and the branch name names none')


def _usable(issue, b, n):
    """{'item', 'col'} when issue can be a flow PR's Active issue, else {'why'}."""
    if not issue:
        return dict(why='was not found')
    if issue.get('state') != 'OPEN':
        return dict(why='is closed')
    if WORK2 in _labels(issue):
        return dict(why='has the work2 label')
    item, col = card(issue, b)
    if not item:
        return dict(why=f'has no card on Project {b.number}')
    if col not in ISSUE_COLS + OWNER_COLS:
        return dict(why=f'is in {col}, not an issue column')
    # Codex on PR #306: a human-review issue in Triage waits for Michal (tangentswarm #220)
    held = col != board.ACTIVE and board.triage_hold(
        dict(kind='issue', col=col, labels=sorted(_labels(issue)), number=n), board.ACTIVE)
    if held:
        return dict(why=held)
    return dict(item=item, col=col)


def sig(v):
    """The marker text of a verdict: the same verdict is never posted twice."""
    if v['kind'] == 'two':
        return f"two {v['keep']} {' '.join(map(str, v['extra']))}"
    if v['kind'] in ('retarget', 'fixes'):
        return f"{v['kind']} {v['new']}"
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

    def __init__(self, g, sh, b=None, repo=None, dry=False, out=None, move=None, make_draft=None):
        self.g, self.sh, self.dry = g, sh, dry
        self.b = b or board.DEFAULT
        self.repo = repo or self.b.repos[0]
        self.out = out or (lambda line: None)
        self._move = move or (lambda item, col, n, kind: board.move_card(self.g, item, col, self.sh, n=n, b=self.b,
                                                                         repo=self.repo, kind=kind))
        self._draft = make_draft or (lambda n: board.make_draft(n, self.repo, self.sh))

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
                      lambda r, k: read_issue(self.g['gql'], r, k))
            v['did'] = []
            if v['kind'] in ('ok', 'skip'):
                return v
            if posted(pr, v):  # done before; a later move by Michal (back to In Progress) stands
                v['done_before'] = True
                return v
            getattr(self, 'do_' + v['kind'])(n, pr, v)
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
                               f"(write \"Part of\" for it), then move the card back to In Progress.",
                     question=True)

    def do_needs_input(self, n, pr, v):
        self.to_needs_input(n, pr, v)
        self.comment(n, pr, v, f"This PR has no Active issue: {v['why']}. A PR in a flow column belongs to "
                               f"exactly one Active issue (tangentswarm #264). Add a \"Fixes #N\" line for the "
                               f"issue it does, then move the card back to In Progress.", question=True)

    def do_retarget(self, n, pr, v):
        old = ', '.join(f'#{i}' for i in v['old'])
        if not self.add_fixes(n, pr, v, f"Fixes #{v['new']} (refiled from {old})"):
            return
        self.comment(n, pr, v, f"Retargeted: {v['why']}. Added \"Fixes #{v['new']}\" to the body and moved "
                               f"#{v['new']} to Active (tangentswarm #264).")

    def do_fixes(self, n, pr, v):
        if not self.add_fixes(n, pr, v, f"Fixes #{v['new']}"):
            return
        self.comment(n, pr, v, f"This PR closed no issue; {v['why'].split('; ', 1)[-1]}. Added \"Fixes "
                               f"#{v['new']}\" to the body and moved #{v['new']} to Active (tangentswarm #264).")

    def add_fixes(self, n, pr, v, line):
        """Append the Fixes line to the body read just now, then move the issue's card to Active.
        A failed edit raises before the move: the next pass tries again. Returns True when the
        issue is in Active at the end; False leaves no comment, so the next pass judges again."""
        body = pr.get('body') or ''
        if self.dry:
            v['did'].append(self.say(f"{n}: would add \"{line}\" and move #{v['new']} {v['col']} -> Active"))
            return True
        if not re.search(rf'(?im)^\s*(?:fixes|closes|resolves)\s+#{v["new"]}\b', body):
            self.sh(['gh', 'pr', 'edit', str(n), '-R', self.repo, '--body', body.rstrip() + f"\n\n{line}\n"])
            v['did'].append(self.say(f"{n}: added \"{line}\""))
        # Codex on PR #306: the issue may have closed or moved while the edit ran: read it again
        got = _usable(read_issue(self.g['gql'], self.repo, v['new']), self.b, v['new'])
        if not got.get('item'):
            v['did'].append(self.say(f"{v['new']}: not moved to Active: it {got['why']} now"))
            return False
        if got['col'] != board.ACTIVE:
            self._move(got['item'], board.ACTIVE, v['new'], 'issue')
            v['did'].append(self.say(f"{v['new']}: {got['col']} -> Active (the issue of #{n})"))
        return True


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
