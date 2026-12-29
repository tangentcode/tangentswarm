"""The answers to a Needs Input question that are not a comment on the PR (tangentswarm #976).

advance.open_question holds a PR while the last comment of an issue it closes is a Needs Input
question. Platform #1380 stayed in Auto Review for hours on such a question, though the answer was
on another ticket and the owner bot had moved the card on. Two more facts answer a question:

  moved     the card left Needs Input after the question, by Michal, by the board owner bot or by
            the swarm (it uses Michal's login or the bot's), and it did not go back since. A move
            to a hold column (Blocked, Deferred, Triage, Discuss) or to Done or Canceled is no
            answer. A swarm move to Auto Review with no answer (sweep.requeue_gone) looks the same
            as Michal's; it counts too, since sweep.settle_gone settles that question anyway.
  ticket    an answer on a tangentswarm ticket that is linked with the PR or its issue: their text
            names the ticket, or the ticket names them (GitHub's cross reference). The comment is
            later than the question and starts with "Answer". It counts only when it is about this
            question: the answer, or else the question it answers there, names the PR or the
            issue that is held (not only another issue of the PR). With no question on the
            ticket, its title or body may name them. So an answer to the other work of a ticket
            that the PR only mentions releases nothing.

add() makes the reads, only for an open, ready PR that a question holds (advance.fill_pages calls
it), and keeps the facts in the PR read under KEY. why() is pure. A failed read adds no fact, so the
question still holds the PR (AGENTS.md class 3), and the next read tries again.
"""
import json
import re

from . import board, localcfg

KEY = 'settledFacts'
TICKETS_MAX = 8  # linked tickets that one read follows, the newest numbers first
NO_ANSWER_COLS = board.HOLD_COLS + (board.DONE, board.CANCELED)
XREFS = """xrefs: timelineItems(last:50,itemTypes:[CROSS_REFERENCED_EVENT]){nodes{...on CrossReferencedEvent{source{
  ...on Issue{number repository{nameWithOwner}} ...on PullRequest{number repository{nameWithOwner}}}}}}"""
FACTS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 cardMoves: timelineItems(last:50,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){nodes{
  ...on ProjectV2ItemStatusChangedEvent{createdAt actor{__typename login} previousStatus status project{id}}}}
 """ + XREFS + """
 closingIssuesReferences(first:3){nodes{number body repository{nameWithOwner}
  comments(last:20){nodes{body}} """ + XREFS + """}}}}}"""
REF_RE = re.compile(r'(?<![\w-])github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+)\b|(?<!&)#(\d+)\b', re.I)
LIST_RE = re.compile(r'\s*(?:,\s*(?:and|or)|,|;|&|/|\+|and|or)\s*', re.I)  # between the refs of one list
QUALIFIER_RE = re.compile(r'([\w./-]*[\w-])([\s`*_"\'()\[\]{}:]*)$')  # the word before a "#N"
NOUN_RE = re.compile(r'(?:issues?|prs?|pull|pull requests?|requests?|tickets?|cards?|number|no)$', re.I)
# The words that can stand before a "#N" of the same repo. Any other word can be the name of a repo
# that no board has ("bex #43"), so that "#N" names nothing.
PLAIN = frozenset('a an the this that its our your my and or but not of on in to for from by with as at is are was see '
                  'also refs ref references closes close closed fixes fix fixed resolves resolve resolved answer '
                  'question about re via after before both unblock unblocks resume resuming release'.split())
TICKET_FIELDS = ('{__typename ...on Issue{number title body comments(last:50){nodes{author{__typename login} body createdAt}}}'
                 ' ...on PullRequest{number title body comments(last:50){nodes{author{__typename login} body createdAt}}}}')


def _nodes(d, key):
    return [x for x in ((d or {}).get(key) or {}).get('nodes') or [] if x]


def add(gql, repo, n, pr):
    """PR read pr of repo#n with the facts of its card moves and its linked tickets under KEY. The
    tickets are read only when the moves do not answer the question. A GraphQL rate limit is
    raised (the caller queues the run), no other error."""
    from . import advance, gqlmeter
    if pr.get('state', 'OPEN') != 'OPEN' or pr.get('isDraft') or not advance.open_question(pr, repo) \
            or advance.OPEN_QUESTION_RE.search(pr.get('body') or ''):
        return pr  # no question of an issue holds it, or it waits for another reason first
    try:
        owner, name = repo.split('/', 1)
        d = gql(FACTS_Q, owner=owner, name=name, n=int(n))
        got = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        issues = _nodes(got, 'closingIssuesReferences')
        facts = {'moves': _nodes(got, 'cardMoves'), 'tickets': [],
                 'names': [[repo, int(n)]] + [[(i.get('repository') or {}).get('nameWithOwner') or repo, i['number']]
                                              for i in issues if i.get('number')]}
        pr = dict(pr, **{KEY: facts})
        if advance.open_question(pr, repo):
            facts['tickets'] = _tickets(gql, linked(repo, pr, got, issues, facts['names']))
    except Exception as e:
        if gqlmeter.limited(e):
            raise
    return pr


def linked(repo, pr, got, issues, names):
    """The numbers of the tangentswarm tickets linked with the PR or its issues, newest first."""
    swarm = localcfg.SWARM_REPO
    if not swarm:
        return []
    texts = [(repo, pr.get('body'))] + [(repo, c.get('body')) for c in _nodes(pr, 'comments')]
    out = set()
    for i in issues:
        r = (i.get('repository') or {}).get('nameWithOwner') or repo
        texts += [(r, i.get('body'))] + [(r, c.get('body')) for c in _nodes(i, 'comments')]
    for where, text in texts:
        out |= {k for r, k in refs(text, where) if r == swarm}
    for x in [got] + issues:
        for e in _nodes(x, 'xrefs'):
            src = e.get('source') or {}
            if src.get('number') and (src.get('repository') or {}).get('nameWithOwner') == swarm:
                out.add(int(src['number']))
    return sorted(out - {k for r, k in names if r == swarm}, reverse=True)[:TICKETS_MAX]


def refs(text, where):
    """{(repo, number)} of the issues and PRs that text, written in repo where, names: a URL,
    "owner/name#N", "name#N" or "name #N" of a board repo, "name PR #N", and a bare "#N", which is
    of where. The next numbers of a list ("name #1, #2") are of the repo of the first. A number is
    never moved to another repo (AGENTS.md class 4): when its repo is not known, it is left out."""
    text, out, last, end = text or '', set(), None, None
    known = _known(where)
    for m in REF_RE.finditer(text):
        url, k, n = m.groups()
        if url:
            repo = known.get(url.lower(), url)
        elif end is None or not LIST_RE.fullmatch(text[end:m.start()]):
            repo = _repo_before(text[:m.start()], where, known)
        else:
            repo = last  # also None: the list of a repo that is not known
        if repo:
            out.add((repo, int(k or n)))
        last, end = repo, m.end()
    return out


def _known(where):
    """{lower-case full or short name: repo} of the board repos. A short name that two repos have
    names none of them."""
    repos = {*board.all_repos(), localcfg.SWARM_REPO, where} - {''}
    short = [r.split('/')[-1].lower() for r in repos]
    return {r.lower(): r for r in repos} | {r.split('/')[-1].lower(): r for r in repos
                                            if short.count(r.split('/')[-1].lower()) == 1}


def _repo_before(before, where, known):
    """The repo of a "#N" that comes after the text before, or None when it is not known."""
    m = QUALIFIER_RE.search(before)
    while m and m.group(2) and NOUN_RE.fullmatch(m.group(1)):  # "owner/name issue #N"
        before = before[:m.start()]
        m = QUALIFIER_RE.search(before)
    if not m:
        return where
    word = m.group(1).lower()
    if word in known:
        return known[word]
    if '/' in word:
        return m.group(1)  # an explicit repo that no board has
    return where if m.group(2) and word in PLAIN else None


def _tickets(gql, numbers):
    """The TICKET_FIELDS of each ticket. All in one query; when that fails (a text can name a
    number that does not exist), one query for each, and a ticket that fails is left out."""
    from . import gqlmeter
    if not numbers:
        return []
    owner, name = (json.dumps(x) for x in localcfg.SWARM_REPO.split('/', 1))

    def read(ks):
        parts = ' '.join(f't{k}: issueOrPullRequest(number:{k}){TICKET_FIELDS}' for k in ks)
        got = (gql(f'query{{repository(owner:{owner},name:{name}){{{parts}}}}}') or {}).get('repository') or {}
        return [got[f't{k}'] for k in ks if got.get(f't{k}')]
    try:
        return read(numbers)
    except Exception as e:
        if gqlmeter.limited(e):
            raise
    out = []
    for k in numbers:
        try:
            out += read([k])
        except Exception as e:
            if gqlmeter.limited(e):
                raise
    return out


def why(pr, issue, repo):
    """Why the Needs Input question that ends the thread of issue (a closing issue in PR read pr of
    repo) is answered, from the facts of add(), or None. A newer question on the PR itself is the
    one to answer."""
    from .stophook import QUESTION_MARK
    facts = pr.get(KEY)
    asked = (_nodes(issue, 'comments') or [{}])[-1].get('createdAt')
    if not asked or not facts:
        return None
    asked = max([asked] + [c.get('createdAt') or '' for c in _nodes(pr, 'comments')
                           if QUESTION_MARK in (c.get('body') or '')])
    return _moved(facts['moves'], asked, repo) or _answered(
        facts, asked, repo, ((issue.get('repository') or {}).get('nameWithOwner') or repo, issue.get('number')))


def _moved(moves, asked, repo):
    from .webhook import MICHAL, is_owner_bot, login
    b = board.for_repo(repo)
    mine = [m for m in moves if b and (m.get('project') or {}).get('id') == b.id]
    for m in sorted(mine, key=lambda m: m.get('createdAt') or '', reverse=True):  # the newest first
        at, to = m.get('createdAt') or '', board.column({'name': m.get('status')})
        if at <= asked or to == board.NEEDS_INPUT:
            return None  # no move out since the question, or the card went back
        if board.column({'name': m.get('previousStatus')}) == board.NEEDS_INPUT:
            who = m.get('actor')
            if to and to not in NO_ANSWER_COLS and (login(who) == MICHAL or is_owner_bot(who, repo)):
                return f"{login(who)} moved the card from {board.NEEDS_INPUT} to {to} at {at}"
            return None
    return None


def _answered(facts, asked, repo, issue):
    """issue: (repo, number) of the question. A PR can close more issues, each with its question."""
    from .stophook import QUESTION_MARK
    from .webhook import MICHAL, OWNER_BOT_ANSWER_RE, login, michal_said, owner_bot_said
    swarm = localcfg.SWARM_REPO
    pr, *issues = [(r, k) for r, k in facts['names']]

    def about(*texts):
        """The first text that names the PR or an issue it closes decides. When it names issues,
        the one of the question must be there; the PR alone stands for all of them."""
        for text in texts:
            got = refs(text, swarm)
            if got & {pr, *issues}:
                return issue in got or not got & set(issues)
        return False

    def answer(c):
        first = next((x for x in (c.get('body') or '').splitlines() if x.strip()), '')
        return (login(c.get('author')) == MICHAL and michal_said(c) and OWNER_BOT_ANSWER_RE.match(first)
                or owner_bot_said(c, swarm) or owner_bot_said(c, repo))
    for t in facts['tickets']:
        q = f"{t.get('title') or ''}\n{t.get('body') or ''}"
        for c in sorted(_nodes(t, 'comments'), key=lambda c: c.get('createdAt') or ''):
            if QUESTION_MARK in (c.get('body') or ''):
                q = c['body']
            elif (c.get('createdAt') or '') > asked and answer(c) and about(c['body'], q):
                return f"answered on {swarm}#{t.get('number')} at {c['createdAt']}"
    return None
