"""An answer "close without merging" is carried out (tangentswarm #987).

2026-12-29: minbot answered on platform #1413 "Close #1413 without merging. Keep #1408 open until a
#1366 report shows the column." Its worker stopped with only the Start commit. The Stop hook marked
the PR ready and moved it to Auto Review. After a close by hand, issue #1408 went back to Backlog,
and the launcher opened a second empty PR (#1447) for work that is outside the repo.

  the PR      honor(): a worker stopped with no done report, its PR has only the Start commit, and
              the newest answer after the newest question says to close it without merging. The
              swarm closes the PR. It is never marked ready. A later question that asks only who
              does that close does not cancel the answer (asks_who, tangentswarm #991).
  parked      sweep_prs(): the watchdog does the same for each PR with no live worker. No Stop comes
              for a parked worker (platform #1447).
  the issue   kept(): the answer that closes the PR also keeps the issue open ("keep #1408 open",
              "hold #1408"). When the PR is closed, the issue goes from Active to a hold column,
              never to Backlog, where the launcher would start it again. kept.settle (the close
              event) and the watchdog sweep (a lost event) ask here.
              Discuss, or Blocked when the issue has the `blocked` label. When the answer names an
              open blocker ("blocked by #N", "until #N is merged"), block() then gives the issue the
              native link and the label, and moves it from Discuss to Blocked.
  the end     a person or the owner bot moves the card to Backlog, or the blocker closes
              (blocked.py). Only the answers on the PR that closed last count, so an old answer does
              not hold the issue again after a newer PR.

Only the words of the human or of the board's owner bot count (webhook.answer_said). A question, a
quotation, a condition and a denial never close a PR. A failed read raises: the caller does nothing
and tries again.
"""
import re
import time
from datetime import datetime

from . import board, localcfg, stacked

CLOSE_MARK = '<!-- swarm-closed-by-answer -->'
CLOSE_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.NEEDS_INPUT)  # another column: held, or a person's move

_COMMENTS = 'nodes{author{__typename login} body createdAt url}'
CLOSE_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 number state closedAt headRefOid comments(last:50){%s} %s
 closingIssuesReferences(first:10){nodes{number repository{nameWithOwner} comments(last:50){%s}}}}}}""" % (
    _COMMENTS, stacked.FIELDS, _COMMENTS)


# -- the words (pure) -----------------------------------------------------------------------------

_REF = r'(?:https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues)/|(?<![\w/.-])(?:[\w.-]+(?:/[\w.-]+)?)?#)\d+\b'
_REF_RE = re.compile(r'https://github\.com/(?P<u>[\w.-]+/[\w.-]+)/(?:pull|issues)/(?P<un>\d+)\b'
                     r'|(?<![\w/.-])(?P<q>[\w.-]+(?:/[\w.-]+)?)?#(?P<qn>\d+)\b', re.I)
_CLAUSE_RE = re.compile(r'(?<=[.!?;:])\s+|\n')
_NO_MERGE = r'(?:without\s+(?:a\s+|any\s+)?merg(?:e|ing)\b|with\s+no\s+merge\b|unmerged\b|(?:do\s+not|don[\'\u2019]t|not)\s+merge\b)'
_CLOSE_RE = re.compile(r'\bclos(?:e|ed|es|ing)\b(?P<what>[^?]{0,80}?)' + _NO_MERGE, re.I)
_THIS_PR_RE = re.compile(r'\b(?:this|the|its)\s+(?:\w+\s+)?(?:PR|pull\s+request)\b|^\s*(?:it|this)\b', re.I)
_NOT_RE = re.compile(r"\b(?:not|never|no|without|nothing|neither|cannot)\b|n['\u2019]t\b", re.I)
_IF_RE = re.compile(r'\b(?:if|unless|until|once|when|whether|would|could|might)\b', re.I)  # in front of the match
_ONLY_RE = re.compile(r'(?:only\s+)?(?:if|unless|until|once|when|after|as\s+soon\s+as|provided)\b', re.I)  # right after it
_PART_RE = re.compile(r',|\b(?:and|but|so)\b', re.I)

_ISSUE = r'(?P<issue>(?:(?:the|this|its)\s+)?(?:(?:issue|ticket)\s+)?\(?' + _REF + r'\)?|(?:the|this|its)\s+(?:issue|ticket)\b)'
_KEEP_RES = [re.compile(p.replace('ISSUE', _ISSUE), re.I) for p in (
    r'\b(?:keep|keeps|keeping|leave|leaves|leaving)\s+ISSUE\s+(?:\w+\s+){0,2}?(?:open|blocked|on\s+hold)\b',
    r'(?<!\w)ISSUE\s+(?:(?:must|should|can|will)\s+)?(?:stays?|remains?|is\s+(?:kept|left)|be\s+(?:kept|left))\s+'
    r'(?:\w+\s+){0,2}?(?:open|blocked|on\s+hold)\b',
    r'\b(?:hold|holds|holding|park|block)\s+ISSUE',
    r'\bput\s+ISSUE\s+on\s+hold\b')]
# The words that send the issue to a new worker. They win: a hold needs a person to end it.
_AGAIN_RE = re.compile(r'\b(?:re-?queue|relaunch|re-?start|start\s+(?:over|again|fresh)|redo|try\s+again)\b'
                       r'|\b(?:new|another|fresh|next|second)\s+(?:worker|PR|pull\s+request|attempt)\b'
                       r'|\b(?:to|in|into)\s+(?:the\s+)?backlog\b', re.I)
_BLOCKER_RES = [re.compile(p.replace('REF', f'(?P<ref>{_REF})'), re.I) for p in (
    r'\bblocked\s+(?:by|on)\s*:?\s+(?:(?:issue|PR|ticket)\s+)?REF',
    r'\buntil\s+(?:(?:issue|PR|ticket)\s+)?REF\s+(?:(?:is|has|gets)\s+)?(?:closed|closes|merged|merges|landed|lands|done|fixed|ships|shipped)\b')]

# tangentswarm #991: a worker question that asks only who does the close (asks_who).
_ASKED_RE = re.compile(r'\*\*The (?:question|blocker):\*\*(.*)', re.S)  # questioncard.body
_ACT_RE = re.compile(r'\bclos(?:e|es|ed|ing|ure)\b(?P<what>.*)|\bdo(?:es)?\s+(?:it|this|that|so|these|them|steps?)\b', re.I)
_BOTS = rf'(?:minbot|swarmbot|methbot|{localcfg.HUMAN_RE}|(?:the\s+)?(?:swarm|coordinator|owner\s+bot))'
_WHO_RE = re.compile(rf"\bwho\b|\b(?:account|log-?in|credentials?|by\s+hand)\b|\b{_BOTS}(?:\b|['\u2019]s\b)"
                     r"|\b(?:can|could|will|would|must|should)\s+(?:you|somebody|someone)\b", re.I)
_CANNOT_RE = re.compile(r"(?:\b(?:can\s?not|could\s+not|did\s+not|may\s+not|must\s+not|(?:not\s+able|unable|not\s+allowed|no\s+permission)\s+to)"
                        r"|\b(?:can|could|did)n['\u2019]t)\s+(?:\w+\s+){0,3}?clos(?:e|ing)\b(?P<what>.*)", re.I)
# Another choice than who does it, in a question or an option.
_OTHER_RE = re.compile(r'\b(?:build|keep|leave|re-?open|instead|still|anyway|rather|really|implement|fix|write|change|port|split|'
                       r'move|rework|new|another|wait|hold\s+off|hand\s*-?\s*off|ready|start|continue|go\s+on|not)\b|n[\'\u2019]t\b', re.I)
# The worker doubts the answer, or has news that the answer did not know.
_DOUBT_RE = re.compile(
    r"\bdisagree|\b(?:wrong|mistaken?|reconsider|turns?\s+out|no\s+longer|new\s+(?:finding|fact|information))\b"
    r"|\b(?:should|must|need)\s*(?:not|n['\u2019]t)\s+be\s+closed\b|(?<!\bI )\bdo(?:\s+not|n['\u2019]t)\s+close\b"
    r"|\b(?:should|must)\s+(?:stay|remain|be\s+kept)\s+open\b|\b(?:keep|build|finish|merge)\s+(?:this|the)\s+(?:PR|pull\s+request)\b"
    r"|\b(?:needs?|requires?)\s+(?:a\s+|some\s+)?(?:code|fix|change|work)\b|\b(?:I|my)\s+(?:pick|recommend|prefer|suggest)\b.{0,40}\b(?:build|keep|merge)\b", re.I)
# A wish or a proposal with no "?" (questioncard.ASK_RE has the other asks): "we should build it".
_WISH_RE = re.compile(r"\b(?:please|tell\s+(?:me|us)|instead|alternatively|better|you\s+(?:want|prefer|decide|choose|say)|your\s+\w+)\b"
                      r"|\b(?:propose|suggest|recommend|prefer|would\s+like|wants?\s+to|decision|decide|confirm|approval|unclear|not\s+sure)\b"
                      r"|\b(?:I|we|it|this|(?:this|the)\s+PR)\s+(?:should|could|would|might|need|needs|want)\b(?!\s+not\b)", re.I)
_NEXT_ASK_RE = re.compile(r"(?:,|;|\band\b)\s*(?=(?:also\s+)?(?:which|what|how|why|where|when|whether|if|is|are|do|does|should|can|could|may|must|will)\b)", re.I)
_PICKED_RE = re.compile(r'\W*(?:options?|(?:my\s+(?:pick|choice|recommendation)(?:\s+is)?|I\s+(?:pick|recommend|prefer|suggest))'
                        r'(?:\W+(?:option\s+)?[a-h1-9])?)\W*', re.I)
_OPTION_RE = re.compile(r'^\s*(?:[-*+]\s+)?[*_(]*(?:option\s+)?[a-h][.):]', re.I)
_NUMBERED_RE = re.compile(r'^\s*(?:[-*+]\s+)?[*_(]*(?:option\s+)?\d[.):]', re.I)
_CHOICES_RE = re.compile(r'\boptions?\b', re.I)


def _target(m, repo):
    """(repo, number) of the reference match m, in a comment on repo (AGENTS.md class 4). A short
    name ("bex#4") is of the owner of repo."""
    named = m.group('u') or m.group('q') or repo
    if '/' not in named:
        named = f"{repo.split('/')[0]}/{named}"
    return named.lower(), int(m.group('un') or m.group('qn'))


def _clauses(text):
    """The clauses of the author's own words in text, with no markdown emphasis."""
    from .shotswaiver import own_words
    words = re.sub(r'[*`]', '', own_words(text))
    return [' '.join(c.split()) for c in _CLAUSE_RE.split(words) if c.strip()]


def _denied(clause, start):
    """True when the words just before start, in the same part of the clause, deny it."""
    return bool(_NOT_RE.search(_PART_RE.split(clause[:start])[-1]))


def closes(text, repo, n):
    """True when text says to close PR repo#n without merging, False when it denies that, None when
    it does not speak about it. A question and a condition do not count."""
    said = denied = False
    for clause in _clauses(text):
        if clause.endswith('?'):
            continue
        for m in _CLOSE_RE.finditer(clause):
            what = m.group('what')
            refs = [_target(r, repo) for r in _REF_RE.finditer(what)]
            if refs and (repo.lower(), int(n)) not in refs and not _THIS_PR_RE.search(what):
                continue  # another PR
            if _denied(clause, m.start()):
                denied = True
            elif not (_IF_RE.search(clause[:m.start()]) or _ONLY_RE.match(clause[m.end():].lstrip(' ,('))):
                said = True
    return False if denied else True if said else None


def asks_who(body, repo, n):
    """True when the Needs Input comment body asks only who carries out the close of PR repo#n, or
    says only that its worker cannot do it (tangentswarm #991, platform #1447). A question with
    another choice, a doubt or an unclear part is a real question: False. So is an ask with no "?"."""
    from . import questioncard
    m = _ASKED_RE.search(body or '')
    asked = [re.sub(r'^\s*(?:>\s?)+', '', l) for l in (m.group(1) if m else body or '').splitlines() if l.lstrip().startswith('>')]
    text = re.sub(r'[*`]', '', '\n'.join(asked))
    # every word counts here, a quoted one too: an ask that is not read must not be lost
    clauses = [' '.join(c.split()) for c in _CLAUSE_RE.split(text) if c.strip()]

    def this_pr(m):
        what = m.groupdict().get('what') or ''
        refs = [_target(r, repo) for r in _REF_RE.finditer(what)]
        return not refs or (repo.lower(), int(n)) in refs or bool(_THIS_PR_RE.search(what))

    def who_only(part):
        return bool(_WHO_RE.search(part)) and not _OTHER_RE.search(re.sub(_NO_MERGE, ' ', part, flags=re.I))

    def asks(c):
        return '?' in c or bool(questioncard.ASK_RE.search(c) or _WISH_RE.search(c))
    if questioncard.CUT in asked or any(_DOUBT_RE.search(c) for c in clauses):  # CUT: a part was not posted
        return False
    cannot = any(this_pr(m) for c in _clauses('\n'.join(asked)) for m in _CANNOT_RE.finditer(c))
    choices = bool(_CHOICES_RE.search(text))  # else a numbered list is a list of steps
    options = [l for l in asked if _OPTION_RE.match(l) or (choices and _NUMBERED_RE.match(l))]
    if choices and not options or not all(who_only(o) for o in options):
        return False
    # Codex on PR #992: each clause that asks must be about who does the close, with or without a "?"
    asking = [c for c in clauses if asks(c) and not (options and _PICKED_RE.fullmatch(c))]
    for q in asking:
        first, *others = re.split(r'\bor\b', re.sub(_NO_MERGE, ' ', q, flags=re.I))
        if _OTHER_RE.search(first) or not all(who_only(o) for o in others):
            return False
        if not (cannot or _WHO_RE.search(q)):
            return False
        for part in _NEXT_ASK_RE.split(q):  # "who closes it, and which color is right?"
            act = _ACT_RE.search(part)
            if (asks(part) or _NEXT_ASK_RE.match(f', {part}')) and not (act and this_pr(act)):
                return False
    return bool(asking) or cannot


def keeps_open(text, repo, issue):
    """True when text keeps issue repo#issue open or holds it, False when it sends it to a new
    worker, None when it says neither."""
    keep = again = None
    for clause in _clauses(text):
        if clause.endswith('?'):
            continue
        for m in _AGAIN_RE.finditer(clause):
            if not _denied(clause, m.start()):
                again = True
        for rx in _KEEP_RES:
            for m in rx.finditer(clause):
                refs = [_target(r, repo) for r in _REF_RE.finditer(m.group('issue'))]
                if (not refs or (repo.lower(), int(issue)) in refs) and not _denied(clause, m.start()):
                    keep = True
    return False if again else keep


def blockers(text, repo, issue):
    """[(repo, number)] that text names as what the issue waits for, in order."""
    out = []
    for clause in _clauses(re.sub(r'(\bblocked\s+(?:by|on)\b[*_]*)\s*:', r'\1 ', text, flags=re.I)):
        for rx in _BLOCKER_RES:
            for m in rx.finditer(clause):
                if _denied(clause, m.start()):
                    continue
                r = _target(_REF_RE.search(m.group('ref')), repo)
                r = (repo if r[0] == repo.lower() else r[0], r[1])
                if r != (repo, int(issue)) and r not in out:
                    out.append(r)
    return out


# -- the answers ----------------------------------------------------------------------------------

def _nodes(x):
    return [i for i in (x or {}).get('nodes') or [] if i]


def read(gql, repo, n):
    """A fresh CLOSE_Q read of PR repo#n. A failed read raises."""
    owner, name = repo.split('/')
    d = gql(CLOSE_Q, owner=owner, name=name, n=int(n))
    return ((d or {}).get('repository') or {}).get('pullRequest') or {}


def answers(pr, repo, n):
    """(answers, asked) of the read pr of PR repo#n: its answers, oldest first, and the time of its
    newest Needs Input question that can cancel an answer ('' for none; asks_who). An answer is {at, text, first, who, url}. first: it
    starts with "Answer". text also has the words of the option that a short answer picks. On an
    issue of the PR only an answer to a question of this PR, or one that names this PR, counts."""
    from .shotswaiver import _ASKED_ON_RE, _names_pr, _option, _pick
    from .stophook import QUESTION_MARK
    from .webhook import OWNER_BOT_ANSWER_RE, answer_said, login, worker_status
    out, asked = [], ''
    threads = [(None, pr)] + [((i.get('repository') or {}).get('nameWithOwner') or repo, i)
                              for i in _nodes(pr.get('closingIssuesReferences'))]
    for where, item in threads:
        question, mine = '', where is None
        for c in sorted(_nodes(item.get('comments')), key=lambda c: c.get('createdAt') or ''):
            body, at = c.get('body') or '', c.get('createdAt') or ''
            if QUESTION_MARK in body:
                question = body
                head = _ASKED_ON_RE.search(body)  # its first line names its PR; its text can name others
                mine = where is None or _names_pr(head.group(0) if head else body, repo, n, where)
                asked = max(asked, at) if mine and not asks_who(body, repo, n) else asked
                continue
            if not answer_said(c, repo) or worker_status(body) or not (mine or _names_pr(body, repo, n, where)):
                continue
            pick = _pick(body) if mine else None
            text = body + (f'\n\n{_option(question, pick)}' if pick else '')
            first = next((x for x in body.splitlines() if x.strip()), '')
            out.append(dict(at=at, text=text, first=bool(OWNER_BOT_ANSWER_RE.match(first)),
                            who=login(c.get('author')), url=c.get('url') or ''))
    return sorted(out, key=lambda a: a['at']), asked


def close_answer(pr, repo, n):
    """The answer that says to close PR repo#n without merging, or None. Only the newest answer
    after the newest question decides."""
    said, asked = answers(pr, repo, n)
    last = said[-1] if said else None
    return last if last and last['at'] >= asked and closes(last['text'], repo, n) else None


def kept(gql, repo, issue, prs):
    """The answer that closes a PR without merging and keeps issue repo#issue open, with its 'pr',
    or None. prs: every closed PR of the issue. Only the one that closed last counts, whichever close
    event is handled (Codex on PR #989: a late event of an older PR brought back its old hold). On
    it, the newest answer that speaks about the issue decides. A closing note with no word about the
    issue is passed over; a newer formal answer is not."""
    reads = {n: read(gql, repo, n) for n in {int(p) for p in prs if p}}
    if not reads:
        return None
    last = max(reads, key=lambda n: (reads[n].get('closedAt') or '', n))
    said = [dict(a, pr=last) for a in answers(reads[last], repo, last)[0]]
    for a in reversed(said):
        keep = keeps_open(a['text'], repo, issue)
        if keep is False:
            return None
        if keep and closes(a['text'], repo, a['pr']):
            return a
        if a['first']:
            return None
    return None


# -- the issue ------------------------------------------------------------------------------------

def hold_col(c):
    """The hold column of issue card c: Blocked with the `blocked` label, else Discuss."""
    from . import blocked
    return board.BLOCKED if blocked.is_blocked(c.get('labels')) else board.DISCUSS


def why(a):
    return f"the answer on #{a['pr']} closes it without merging and keeps the issue open"


def block(gql, sh, repo, n, item, b, a, move):
    """The issue repo#n is in Discuss for the answer a. When a names an open blocker, give the issue
    the native link and the label (blocked.hold), then move(card, b, Blocked). Returns the line to
    log, or None when a names no open blocker. Any failure leaves the issue in Discuss, a hold too.

    Never under the lock of kept.py: blocked.py takes its own lock first, and that one inside it."""
    from . import blocked, colsweep
    name = f'{repo}#{n}'
    try:
        named = blockers(a['text'], repo, n)
        states = blocked.blocker_states(gql, named)
        named = [r for r in named if states.get(r) == 'OPEN']  # a closed one would lift the hold at once
        if not named or not b.option.get(board.BLOCKED):
            return None
        c = colsweep.read_card(gql, item, b)
        if not c or c['state'] != 'OPEN' or c['col'] != board.DISCUSS:
            return f'{name} left {board.DISCUSS}: not blocked'
        blocked.hold(repo, n, named, f"{why(a)[0].upper()}{why(a)[1:]}. {a['url']}".strip(), gql=gql, sh=sh)
        c = colsweep.read_card(gql, item, b)  # AGENTS.md class 1: the hold took time
        if not c or c['state'] != 'OPEN' or c['col'] != board.DISCUSS:
            return f'{name} has the link and the label, but it left {board.DISCUSS}: not moved'
        move(c, b, board.BLOCKED)
        return f"moved {name} {board.DISCUSS} -> {board.BLOCKED}: blocked by {', '.join(map(blocked.ref, named))}"
    except Exception as e:
        return f'{name} is held in {board.DISCUSS}; the block failed: {type(e).__name__}: {str(e)[:160]}'


def basis(c):
    """What a decision about issue card c rests on: its state, its column and the state of its PRs."""
    return c and (c['state'], c['col'], sorted((p, s) for p, s, _, _ in c['prs']))


def sweep_hold(gql, sh, repo, n, item, b, move, dry=False):
    """The watchdog sweep would move issue repo#n to Backlog: no open PR closes it. Its close event
    may be lost or still wait, so ask the answer on its last closed PR first. Returns the line to
    log when the issue is held, else None. move(card, b, column)."""
    from . import colsweep
    c = colsweep.read_card(gql, item, b)
    gone = [p for p, s, _, _ in (c or {}).get('prs') or [] if s == 'CLOSED']
    if not gone or c['state'] != 'OPEN' or any(s == 'OPEN' for _, s, _, _ in c['prs']):
        return None
    a = kept(gql, repo, n, gone)
    if not a:
        return None
    before, c = basis(c), colsweep.read_card(gql, item, b)  # AGENTS.md class 1: the reads took time
    if basis(c) != before:
        return f'{repo}#{n} changed since the read: not moved; the next pass looks again'
    to = hold_col(c)
    if not b.option.get(to):
        return f"{repo}#{n} stays in {c['col']}: {why(a)}; Project {b.number} has no {to} column"
    if dry:
        return f"would move {repo}#{n} {c['col']} -> {to}: {why(a)}"
    move(c, b, to)
    line = f"moved {repo}#{n} {c['col']} -> {to}: {why(a)}"
    more = block(gql, sh, repo, n, item, b, a, move) if to == board.DISCUSS else None
    return f'{line}; {more}' if more else line


# -- the PR ---------------------------------------------------------------------------------------

def start_head(subject):
    """True when subject is the first line of the launcher's Start commit."""
    return bool(stacked.START_RE.match(subject or ''))


def _epoch(iso):
    return datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp() if iso else 0.0


def reported_done(n, since, tree=None):
    """True when the worker of platform PR n reported done after the time since: a report_status
    done, or the handoff tool in the worktree folder tree. A failed read raises."""
    from . import agent_report, eventdb
    if any(agent_report._act(r) == 'done' for r in agent_report.reports(n, since)):
        return True
    return bool(tree) and bool(eventdb.store().rows(
        "event='mcp' AND action='handoff' AND actor=? AND received>=?", (tree, since)))


def honor(g, repo, n, item, head, sh, say, dry=False, sleep=time.sleep, tree=None, busy=None):
    """The worker of PR repo#n stopped at head with no done report. When the newest answer says to
    close the PR without merging and the PR has only its Start commit, close it. Returns the line to
    log (then there is no handoff), or None. A failed read or close raises, so the next Stop or the
    pane watcher tries again; the PR is not marked ready.

    Codex on PR #989: every reason for the close is read again before each retry after a rate limit
    (ghretry.Stale when one is gone), not only the column: a push or a newer answer stops it.
    busy (the sweep): called last; true when a worker is there or on its way, so its Stop decides.
    One lock per PR: a Stop and the sweep do not both close it and comment."""
    from . import alerts
    with alerts.once_lock(f'close-answer:{repo}#{n}'):
        return _honor(g, repo, n, item, head, sh, say, dry, sleep, tree, busy)


def _honor(g, repo, n, item, head, sh, say, dry, sleep, tree, busy):
    from . import advance, agent_report, ghretry

    def due():
        """(the state of the PR, the answer) when the close is right now, else None."""
        if agent_report.pending_input(n):  # a newer question, not posted yet
            return None
        pr = read(g['gql'], repo, n)
        if pr.get('headRefOid') != head or not advance.empty_diff(pr) or not advance.start_only(pr):
            return None
        a = close_answer(pr, repo, n)
        if not a or reported_done(n, _epoch(a['at']), tree):
            return None
        if pr.get('state') == 'OPEN' and board.item_column(g, item) not in CLOSE_COLS:
            return None  # the handoff handles a held card and a card that a person moved
        if busy and busy():
            return None
        return pr.get('state'), a

    now = ghretry.retry(due, sleep)
    if not now:
        return None
    state, a = now
    if state != 'OPEN':
        return say(f"#{n} is {str(state).lower()} already, as {a['who']} answered: no handoff")
    if dry:
        return say(f"#{n}: {a['who']} answered to close it without merging: would close it (dry run)")
    ghretry.retry(lambda: sh(['gh', 'pr', 'close', str(n), '-R', repo]), sleep,
                  still=lambda: (due() or ('',))[0] == 'OPEN')
    note = ''
    try:  # the close is done: a lost comment does not undo it
        ghretry.comment(sh, repo, n, f"{CLOSE_MARK}\nClosed without merging, as {a['who']} answered"
                                     f"{': ' + a['url'] if a['url'] else ''}. This PR has only its Start commit.", sleep)
    except Exception as e:
        note = f' The comment failed: {type(e).__name__}: {str(e)[:120]}.'
    return say(f"#{n} head {head[:7]} has only its Start commit, and {a['who']} answered to close it without "
               f"merging. Closed the pull request; not marked ready.{note}")


def _worker(c):
    """(busy, tree) of PR card c: busy(), true when a worker or a request of it is there or on its
    way; tree, the name of its worktree folder (reported_done)."""
    from . import selfparked, stophook, sweep
    ops = selfparked.Ops(None)
    row = ops.row(c)
    tree = row and row.get('cwd') or f"{board._name(c['repo'])}.{stophook.branch_slug(c['branch'])}"
    return lambda: bool(sweep.busy_now(c) or ops.in_flight(c, row)), tree.rstrip('/').rsplit('/', 1)[-1]


def sweep_prs(g, snap, dry=False, sh=None, worker=_worker, sleep=time.sleep):
    """tangentswarm #991: close each open platform PR that an answer closes and that no Stop will
    see again: its worker is parked or gone. A live worker is left to its Stop. The snapshot only
    names the PRs; honor() reads each one again. Returns the lines to log."""
    from . import alerts, boardcache, ghretry, tick
    sh = sh or (lambda argv: tick.sh(argv, check=True))
    out = []
    for it, c in boardcache.open_prs(snap):
        if boardcache.col(it) not in CLOSE_COLS:
            continue
        n, repo = c['number'], boardcache.REPO
        try:
            busy, tree = worker(dict(repo=repo, n=n, branch=c.get('headRefName') or '', issues=[]))
            line = honor(g, repo, n, it['id'], c.get('headRefOid') or '', sh, lambda t: t, dry, sleep, tree, busy)
        except ghretry.Stale:
            continue  # it changed during a backoff: the next pass looks again
        except Exception as e:
            out.append(f'#{n}: the close-without-merging check failed: {type(e).__name__}: {str(e)[:160]}')
            if ghretry._limited(e):
                break  # the other reads fail too
            continue
        if line:
            out.append(line)
            if not dry:
                alerts.record('sweep', line, pr=n)
    return out
