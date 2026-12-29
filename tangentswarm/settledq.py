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
            PR: the answer, or the question it answers there, names the PR or its issue. With no
            question on the ticket, its title or body may name them. So an answer to the other
            work of a ticket that the PR only mentions releases nothing.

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
REF_RE = re.compile(r'github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+)|(?:([\w./-]*[\w-])( ?))?#(\d+)\b')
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
    "owner/name#N", "name#N" or "name #N" of a board repo, and a bare "#N", which is of where."""
    known = {}
    for r in {*board.all_repos(), localcfg.SWARM_REPO, where} - {''}:
        known[r.lower()] = known[r.split('/')[-1].lower()] = r
    out = set()
    for m in REF_RE.finditer(text or ''):
        url, k, word, space, n = m.groups()
        if url:
            out.add((known.get(url.lower(), url), int(k)))
        elif not word:
            out.add((where, int(n)))
        elif word.lower() in known:
            out.add((known[word.lower()], int(n)))
        elif space:  # "see #12"; "other#12" with no space is a repo that no board has
            out.add((where, int(n)))
    return out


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


def why(pr, asked, repo):
    """Why the Needs Input question of ISO time asked is answered, from the facts of add() in PR
    read pr of repo, or None. A newer question on the PR itself is the one to answer."""
    from .stophook import QUESTION_MARK
    facts = pr.get(KEY)
    if not asked or not facts:
        return None
    asked = max([asked] + [c.get('createdAt') or '' for c in _nodes(pr, 'comments')
                           if QUESTION_MARK in (c.get('body') or '')])
    return _moved(facts['moves'], asked, repo) or _answered(facts, asked, repo)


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


def _answered(facts, asked, repo):
    from .stophook import QUESTION_MARK
    from .webhook import MICHAL, OWNER_BOT_ANSWER_RE, login, michal_said, owner_bot_said
    swarm = localcfg.SWARM_REPO
    names = {(r, k) for r, k in facts['names']}

    def about(text):
        return bool(refs(text, swarm) & names)

    def answer(c):
        first = next((x for x in (c.get('body') or '').splitlines() if x.strip()), '')
        return (login(c.get('author')) == MICHAL and michal_said(c) and OWNER_BOT_ANSWER_RE.match(first)
                or owner_bot_said(c, swarm) or owner_bot_said(c, repo))
    for t in facts['tickets']:
        q = f"{t.get('title') or ''}\n{t.get('body') or ''}"
        for c in sorted(_nodes(t, 'comments'), key=lambda c: c.get('createdAt') or ''):
            if QUESTION_MARK in (c.get('body') or ''):
                q = c['body']
            elif (c.get('createdAt') or '') > asked and answer(c) and (about(c['body']) or about(q)):
                return f"answered on {swarm}#{t.get('number')} at {c['createdAt']}"
    return None
