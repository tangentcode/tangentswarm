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
it), and keeps the settled questions in the PR read under KEY. why() is pure. A failed read settles
nothing, so the question still holds the PR (AGENTS.md class 3), and the next read tries again.

tangentswarm #1053: the first read has only the last comments and card moves of the PR. Platform
#1334 stayed held on a question whose answer was older than both. So add() reads the older pages
back to the question. A settled question is recorded in store_path(), and the record holds for
that question only:

  issue_asked  the time of the question on the issue
  asked        the time of the newest question, on the issue or on the PR
  comments     the PR comments were read up to this time
  moves        kind "moved" only: the card moves were read up to this time

A later pass reads back only to those times. A newer question ends the record, and so does a move
back to Needs Input when the record is of a move.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import board, localcfg

KEY = 'settledFacts'
KEEP = 90 * 86400  # s: an older record is dropped; a PR that still needs it reads the pages again
TICKETS_MAX = 8  # linked tickets that one read follows, the newest numbers first
NO_ANSWER_COLS = board.HOLD_COLS + (board.DONE, board.CANCELED)
XREFS = """xrefs: timelineItems(last:50,itemTypes:[CROSS_REFERENCED_EVENT]){nodes{...on CrossReferencedEvent{source{
  ...on Issue{number repository{nameWithOwner}} ...on PullRequest{number repository{nameWithOwner}}}}}}"""
MOVE_NODES = """pageInfo{hasPreviousPage startCursor} nodes{
  ...on ProjectV2ItemStatusChangedEvent{createdAt actor{__typename login} previousStatus status project{id}}}"""
FACTS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 cardMoves: timelineItems(last:50,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){""" + MOVE_NODES + """}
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


def reaches(nodes, since):
    """True when nodes (oldest first) go back to before the time since. A node of the same second
    is not enough: the page before can have more of that second."""
    return bool(nodes) and '' < (nodes[0].get('createdAt') or '') < since


# -- the records of settled questions ---------------------------------------------------------

def store_path():
    from . import paths
    return Path(os.environ.get('SWARM_SETTLED_QUESTIONS') or paths.state_dir() / 'settled-questions.json')


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{path}.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def _load():
    """{'owner/repo#PR': {'owner/repo#issue': record}}. A record that cannot be read is none."""
    try:
        d = json.loads(store_path().read_text())
    except (OSError, ValueError):
        return {}
    return {k: {i: r for i, r in v.items() if isinstance(r, dict) and r.get('kind') in ('comment', 'moved', 'ticket')
                and all(isinstance(r.get(x), str) for x in ('issue_asked', 'asked', 'comments', 'moves', 'why'))}
            for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _save(repo, n, recs):
    """Keep recs of PR repo#n. A record of a newer read, by another process, stays. A record that
    cannot be written is no error: the next pass reads the pages again."""
    def age(r):
        return r['issue_asked'], r['asked'], r['comments']
    path, now = store_path(), time.time()
    try:
        with _locked(path):
            d = _load()
            mine = d.setdefault(f'{repo}#{int(n)}', {})
            for k, r in recs.items():
                if k not in mine or age(mine[k]) <= age(r):
                    mine[k] = dict(r, at=now)
            d = {k: {i: r for i, r in v.items() if now - (r.get('at') or 0) < KEEP} for k, v in d.items()}
            tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps({k: v for k, v in d.items() if v}, indent=1, sort_keys=True))
            os.replace(tmp, path)
    except OSError:
        pass


# -- the reads --------------------------------------------------------------------------------

def _issue_key(issue, repo):
    return f"{(issue.get('repository') or {}).get('nameWithOwner') or repo}#{issue.get('number')}"


def _asked(issue):
    """The time of the Needs Input question that ends the thread of issue ('' when it has no
    time), or None when its last comment is no question."""
    from .stophook import QUESTION_MARK
    last = (_nodes(issue, 'comments') or [{}])[-1]
    return (last.get('createdAt') or '') if QUESTION_MARK in (last.get('body') or '') else None


def _newest_question(pr):
    from .stophook import QUESTION_MARK
    return max((c.get('createdAt') or '' for c in _nodes(pr, 'comments') if QUESTION_MARK in (c.get('body') or '')),
               default='')


def add(gql, repo, n, pr):
    """PR read pr of repo#n with its settled questions under KEY. Each read is made only when the
    ones before it do not settle every question: the older comments, the card moves, the linked
    tickets. A GraphQL rate limit is raised (the caller queues the run), and so is a moved head
    (the caller reads the PR again); no other error."""
    from . import advance, gqlmeter
    if pr.get('state', 'OPEN') != 'OPEN' or pr.get('isDraft') or not advance.open_question(pr, repo) \
            or advance.OPEN_QUESTION_RE.search(pr.get('body') or ''):
        return pr  # no question of an issue holds it, or it waits for another reason first
    try:
        settled = _settle(gql, repo, n, pr)
    except Exception as e:
        if isinstance(e, advance.HeadMoved) or gqlmeter.limited(e):
            raise
        return pr
    return dict(pr, **{KEY: settled}) if settled else pr


def _settle(gql, repo, n, pr):
    """{issue key: record} of the questions that hold PR read pr and have an answer."""
    from . import advance
    held = {_issue_key(i, repo): i for i in _nodes(pr, 'closingIssuesReferences')
            if _asked(i) is not None and not advance.answered_on_pr(pr, _asked(i), repo)}
    if not all(_asked(i) for i in held.values()):
        return {}  # a question with no time: no answer is known to be later
    known = {k: r for k, r in _load().get(f'{repo}#{int(n)}', {}).items()
             if k in held and r['issue_asked'] == _asked(held[k])}
    since = min(known[k]['comments'] if k in known else _asked(i) for k, i in held.items())
    full = advance.fill_comments(gql, repo, n, pr, lambda cs: reaches(cs, since))
    asked = {k: max(_asked(i), _newest_question(full), known[k]['asked'] if k in known else '') for k, i in held.items()}
    known = {k: r for k, r in known.items() if r['asked'] == asked[k]}  # a newer question ends the record
    read_to = max([c.get('createdAt') or '' for c in _nodes(full, 'comments')] + list(asked.values()))
    out, save = {}, {}

    def settle(k, kind, why, moves=''):
        out[k] = save[k] = dict(kind=kind, why=why, issue_asked=_asked(held[k]), asked=asked[k],
                                comments=read_to, moves=moves)

    for k in held:
        if k in known and known[k]['kind'] != 'moved':
            out[k] = known[k]
            if full is not pr:  # older pages were read: the next pass need not read them again
                save[k] = dict(known[k], comments=read_to)
        elif advance.answered_on_pr(full, asked[k], repo):
            settle(k, 'comment', f'answered on {repo}#{n}')
    if len(out) < len(held):
        owner, name = repo.split('/', 1)
        d = gql(FACTS_Q, owner=owner, name=name, n=int(n))
        got = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        if not got.get('cardMoves'):
            raise RuntimeError(f'{repo}#{n}: the card moves were not read')  # a recorded move is not proved
        rest = [k for k in held if k not in out]
        moves, paged = _moves(gql, repo, n, got, min(known[k]['moves'] if k in known else asked[k] for k in rest))
        moved_to = max([m.get('createdAt') or '' for m in moves] + [asked[k] for k in rest])
        for k in rest:
            if k in known and not _touch(moves, repo):  # no move in or out of Needs Input since
                out[k] = known[k]
                if paged or full is not pr:
                    save[k] = dict(known[k], comments=read_to, moves=moved_to)
                continue
            why = _moved(moves, asked[k], repo)
            if why and k in known and not paged and full is pr:
                out[k] = known[k]
            elif why:
                settle(k, 'moved', why, moved_to)
        rest = [k for k in rest if k not in out]
        if rest:
            issues = _nodes(got, 'closingIssuesReferences')
            names = [[repo, int(n)]] + [[(i.get('repository') or {}).get('nameWithOwner') or repo, i['number']]
                                        for i in issues if i.get('number')]
            facts = {'names': names, 'tickets': _tickets(gql, linked(repo, full, got, issues, names))}
            for k in rest:
                why = _answered(facts, asked[k], repo, (k.rsplit('#', 1)[0], held[k].get('number')))
                if why:
                    settle(k, 'ticket', why)
    if save:
        _save(repo, n, save)
    return out


def _moves(gql, repo, n, got, since):
    """(the card moves of the FACTS_Q read got with the older ones, True when older pages were
    read), back to the newest move in or out of Needs Input (it decides) or to the time since.
    Raises when a page cannot be read."""
    from . import advance
    conn, moves, seen = got.get('cardMoves') or {}, _nodes(got, 'cardMoves'), set()
    owner, name = (json.dumps(x) for x in repo.split('/', 1))
    while (conn.get('pageInfo') or {}).get('hasPreviousPage') is True \
            and not _touch(moves, repo) and not reaches(moves, since):
        cursor = conn['pageInfo'].get('startCursor')
        if not cursor or cursor in seen or len(seen) >= advance.PAGES_MAX:
            raise RuntimeError(f'{repo}#{n}: the older card moves cannot be read')
        seen.add(cursor)
        d = gql(f'query{{repository(owner:{owner},name:{name}){{pullRequest(number:{int(n)}){{'
                f'cardMoves: timelineItems(last:{advance.PAGE},before:{json.dumps(str(cursor))},'
                f'itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){{{MOVE_NODES}}}}}}}}}')
        page = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        conn = page.get('cardMoves') or {}
        if not isinstance((conn.get('pageInfo') or {}).get('hasPreviousPage'), bool):
            raise RuntimeError(f'{repo}#{n}: a page of older card moves came with no page info')
        moves = _nodes(page, 'cardMoves') + moves
    return moves, bool(seen)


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
    repo) is answered, from the records of add(), or None. A newer question on the PR itself is
    the one to answer."""
    rec = (pr.get(KEY) or {}).get(_issue_key(issue, repo)) or {}
    if not rec or rec.get('issue_asked') != _asked(issue) or _newest_question(pr) > rec['asked']:
        return None
    return rec['why']


def _touch(moves, repo):
    """The newest move of the card of repo's board in or out of Needs Input, or None."""
    b = board.for_repo(repo)
    return max((m for m in moves if b and (m.get('project') or {}).get('id') == b.id and board.NEEDS_INPUT in (
        board.column({'name': m.get('status')}), board.column({'name': m.get('previousStatus')}))),
        key=lambda m: m.get('createdAt') or '', default=None)


def _moved(moves, asked, repo):
    from .webhook import MICHAL, is_owner_bot, login
    m = _touch(moves, repo) or {}
    at, to, who = m.get('createdAt') or '', board.column({'name': m.get('status')}), m.get('actor')
    if at <= asked or to == board.NEEDS_INPUT:
        return None  # no move out since the question, or the card went back
    if to and to not in NO_ANSWER_COLS and (login(who) == MICHAL or is_owner_bot(who, repo)):
        return f"{login(who)} moved the card from {board.NEEDS_INPUT} to {to} at {at}"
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
