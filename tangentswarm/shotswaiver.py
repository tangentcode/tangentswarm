"""The screenshot waiver of a PR (tangentswarm #938).

On platform #1380 the owner bot waived the screenshots in a comment. The worker pushed a new
head, gate check 7a asked again, and the card went back to Needs Input with the same question.
7a read only file paths and the PR body.

The comment is the record: it stays on the PR (or on the issue the PR closes, where the swarm
posts the question too), it names no head, and every gate pass reads it again. So a waiver
holds for every later head of that PR, and there is no state file that can be stale or lost.

Who can waive: Michal (webhook.michal_said) and the owner bot of the repo's board
(webhook.is_owner_bot). The swarm's own comments, a worker status line, quoted text and a
question never count. The newest decision wins: "do not waive the screenshots" or "please add
screenshots" after a waiver ends it. A sentence that is not clear decides nothing: then the
gate asks, as before.

A short answer ("Option 1", "Waive them") is read with the question that it answers.
"""
import re

from . import localcfg

_PAGE = "pageInfo{hasPreviousPage startCursor} nodes{author{__typename login} body createdAt}"
SHOTS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 pullRequest(number:$n){id comments(last:100){%s}
  closingIssuesReferences(first:50){nodes{id number repository{nameWithOwner} comments(last:100){%s}}}}}}""" % (_PAGE, _PAGE)
OLDER_Q = """query($id:ID!,$before:String!){node(id:$id){
 ...on PullRequest{comments(last:100,before:$before){%s}} ...on Issue{comments(last:100,before:$before){%s}}}}""" % (_PAGE, _PAGE)

WAIVED, REQUIRED = 'waived', 'required'

_SHOTS = r"(?:screen\s?shots?|screenshot\s+(?:requirement|gate|check|rule|condition)s?)"
_FEW = r"(?:[\w'\u2019-]+\s+){0,3}"
_BE = r"(?:is|are|was|were|be|been|stays?|remains?)"
_NOT = r"(?:\bnot|\bnever|\bcannot|\w+n['\u2019]t|\bno\s+longer|\b(?:refuse|decline)d?\s+to)"
_GIVE = r"(?:grant|approve|record|give|keep|accept|confirm)"
_NO_RE = re.compile(
    rf"{_NOT}\s+(?:{_FEW})waiv(?:e|ed|ing)\b"
    rf"|{_NOT}\s+{_GIVE}(?:e?d)?\s+{_FEW}screenshot\s+waiver"
    rf"|\bno\s+(?:screenshot\s+)?waiver\b"
    rf"|\bwaiver\s+(?:{_BE}\s+|has\s+been\s+)?(?:now\s+)?(?:not\b|revoked|withdrawn|cancell?ed|denied|rejected|refused|over\b)"
    rf"|\b(?:revoke|withdraw|cancel|deny|reject|refuse)\s+{_FEW}waiver\b"
    rf"|(?<!not )(?<!n't )(?<!never )\b(?:needs?|requires?)\s+{_FEW}screen\s?shots?\b"
    rf"|\bscreen\s?shots?\s+(?:are|is)\s+(?:still\s+|now\s+)?(?:needed|required)\b", re.I)
# A request for screenshots, at the start of any clause: "..., please add screenshots", "and add a
# screenshot of the menu", "you must post screenshots", "can you add screenshots?".
_ADD_RE = re.compile(
    rf"(?:^\W*|[,:(\u2013\u2014]\s*|\s-+\s+|\b(?:and|then|so|or|please|instead|now)\s+|\b(?P<ask>(?:can|could|will|would)\s+you\s+)"
    rf"|\b(?:you|the\s+worker)\s+(?:must|should|have\s+to|has\s+to)\s+|\bi(?:['\u2019]d|\s+would)?\s+(?:want|like)\s+(?:you\s+)?to\s+)"
    rf"(?:(?:please|now|instead|then|still|also|yes|no|just)[\s,]+)*"
    rf"(?:add|attach|post|take|include|provide|upload|capture|show|see)\s+{_FEW}screen\s?shots?\b", re.I)
_YES_RE = re.compile(
    rf"\b{_SHOTS}(?:\s+(?:for|on|of)\s+{_FEW}(?:#\d+|pr|head))?\s*:?\s*(?:{_BE}\s+|has\s+been\s+|have\s+been\s+|can\s+be\s+)?"
    rf"(?:now\s+|also\s+|still\s+|all\s+)?waived\b"
    rf"|\bwaiv(?:e|ed|ing)\s*:?\s+{_FEW}{_SHOTS}"
    rf"|\b{_GIVE}(?:e?d|ing)?\s+{_FEW}screenshot\s+waiver\b"
    rf"|\bscreenshot\s+waiver\s*:?\s*(?:{_BE}\s+)?(?:still\s+)?(?:granted|approved|recorded|given|accepted|confirmed|stands|holds|yes)\b",
    re.I)
# Only in the answer to a question about the screenshots: a worker posts under Michal's login,
# and "no screenshots needed" in its own note must not waive its own gate.
_ANSWER_YES_RE = re.compile(
    rf"\bno\s+{_SHOTS}(?:\s+(?:are|is))?(?:\s+(?:needed|required|necessary))?\s*(?:[.,!:;(]|$)"
    rf"|\b{_SHOTS}\s+(?:(?:are|is)\s+not|aren['\u2019]t|isn['\u2019]t)\s+(?:needed|required|necessary)\b"
    rf"|(?:\bnot|n['\u2019]t)\s+(?:need|require)\s+{_FEW}{_SHOTS}"
    rf"|(?<!not )(?<!n't )(?<!never )\bskip\s+{_FEW}{_SHOTS}", re.I)
# A condition or a report of a request in front of the match, or a condition right after it.
_UNSURE_RE = re.compile(r"\b(?:if|unless|until|once|when|whether|before|asks?|asked|asking|requests?|requested|"
                        r"should|would|might|wants?)\b", re.I)
_ONLY_IF_RE = re.compile(r"^(?:\s+(?:for|on)\s+(?:this|the)\s+pr)?\W*(?:but\s+)?(?:only\s+)?"
                         r"(?:if|unless|until|provided|as\s+long\s+as|when|once)\b", re.I)
_ONE_HEAD_RE = re.compile(r"\b(?:this|the\s+current)\s+(?:head|push|commit)\s+only\b"
                          r"|\bonly\s+(?:for|on)\s+(?:this|the\s+current)\s+(?:head|push|commit)\b", re.I)
_STANDING_RE = re.compile(r"\b(?:any|every|all|each)\s+(?:\w+\s+)?prs?\b(?!\s+head)|\bprs\s+with", re.I)  # a rule, not this PR
_REF = (r"(?:https://github\.com/(?P<u>[\w.-]+/[\w.-]+)/(?:pull|issues)/(?P<un>\d+)"
        r"|(?<![\w/.-])(?P<q>[\w.-]+(?:/[\w.-]+)?)?#(?P<qn>\d+))\b")
_REF_RE = re.compile(_REF, re.I)
_FOR_RE = re.compile(r"\b(?:for\s+(?:pr\s+|pull\s+request\s+)?|on\s+(?:pr|pull\s+request)\s+)" + _REF, re.I)
# The first line of the swarm's question comment (questioncard.body, bot_body) names its PR.
_ASKED_ON_RE = re.compile(r"\bworker(?:\s+is\s+blocked)?\s+on\s+" + _REF + r"\*\*", re.I)
# "but" starts a clause that is judged on its own, except a limit ("but only if ...").
_SPLIT_RE = re.compile(r"(?<=[.!?;])[*_`)\"']*\s+|\n(?=\s*(?:\n|[-*+#|]|\d+[.)]|[A-Z]))"
                       r"|[\s,]+(?=(?:but|however|though|although)\b(?!\s+(?:only|not|if|unless|until|provided|when|once|as\s+long)\b))")
_FENCE_RE = re.compile(r"^\s*(```|~~~).*?(?:^\s*\1|\Z)", re.S | re.M)
# Words that the author repeats or takes back are not the author's decision (Codex on PR #940):
# blockquotes, fenced code, HTML comments, strikethrough, inline quotations and code phrases.
_QUOTED_RE = re.compile(r"<!--.*?-->|<(blockquote|q|del|s)\b[^>]*>.*?</\1>|~~.+?~~|``?[^`\n]*\s[^`\n]*``?"
                        r"|\"[^\"]*\"|\u201c[^\u201d]*\u201d|(?<!\w)'[^'\n]+'(?!\w)|(?<!\w)\u2018[^\u2018\n]+?\u2019(?!\w)", re.S | re.I)
_REPORT = (r"(?:says?|said|writes?|wrote|claim(?:s|ed)?|thinks?|thought|believe[sd]?|assume[sd]?|report(?:s|ed)?|"
           r"suggest(?:s|ed)?|propose[sd]?|recommend(?:s|ed)?|state[sd]?|told|heard|read)")
_REPORT_RE = re.compile(rf"\b{_REPORT}\b", re.I)
# "I said", "Michal (Dec 22) wrote": the author's own words, or a relay of Michal's.
_OWN_RE = re.compile(rf"(?:\b(?:i|we)|\b{localcfg.HUMAN_RE}\b\W*(?:\([^)]*\))?)\W*(?:(?:have|has|had|already|just)\s+)*$", re.I)
_REPORT_END_RE = re.compile(rf"\b{_REPORT}(?:\s+so)?\W*$", re.I)
_ACCORDING_RE = re.compile(rf"\baccording\s+to\s+(?!{localcfg.HUMAN_RE}\b)", re.I)
_DISCLAIM_RE = re.compile(
    rf"{_NOT}\s+(?:yet\s+|actually\s+)?(?:approved?|agreed?(?:\s+(?:to|with))?|accept(?:ed)?|confirm(?:ed)?|decided?|grant(?:ed)?|allow(?:ed)?|sa(?:y|id))"
    rf"\s+(?:that|this|it|so|them)\b"
    rf"|\b(?:that|this|it)\s*(?:is|was|['\u2019]s)\s+(?:wrong|false|incorrect|a\s+mistake|not\s+(?:true|right|correct|approved|my\s+decision|a\s+decision))\b"
    rf"|\b(?:that|this|it)\s+(?:isn|wasn)['\u2019]t\s+(?:true|right|correct|approved|my\s+decision|a\s+decision)\b", re.I)
_ANSWER_HEAD_RE = re.compile(r"^\W*[^:\n]{0,120}\b(?:answer|decision|said|wrote)\b[^:\n]{0,80}:", re.I)
_PICK_RE = re.compile(r"^\W*(?:(?:go\s+with|pick|choose)\s+)?(?:option\s+)?([1-9]|[a-d])(?=\s*(?:[.,:;)!(*\u2013\u2014-]|$))", re.I | re.M)
_THEM_RE = re.compile(r"\b(waiv(?:e|ing))\s+(?:them|it|this|that|these|those)\b", re.I)
_BARE_WAIVER_RE = re.compile(r"(?<!screenshot )\bwaiver\b", re.I)
_BARE_WAIVED_RE = re.compile(r"^(\W*(?:yes\W+)?)waived\b(?!\s*:)", re.I)


def _is_pr(m, repo, n):
    """True when the PR reference m (_REF) is PR n of repo. PR numbers repeat across repos
    (AGENTS.md class 4): "owner/repo#5", "repo#5" and a URL name the repo; "#5" is this repo's."""
    named = (m.group('u') or m.group('q') or '').lower()
    full = (repo or '').lower()
    return int(m.group('un') or m.group('qn')) == int(n) and named in ('', full, full.rsplit('/', 1)[-1])


def own_words(text):
    """text without the words that its author only repeats (_QUOTED_RE, blockquotes, code)."""
    text = '\n'.join(l for l in _FENCE_RE.sub('', text or '').splitlines() if not l.lstrip().startswith('>'))
    return _QUOTED_RE.sub(' [quoted] ', text)


def _reported(s, end):
    """True when somebody else says the words of clause s that end at end: "the worker wrote that
    ...", "..., the worker says", "according to the worker, ..."."""
    said = list(_REPORT_RE.finditer(s[:end])) + list(_REPORT_END_RE.finditer(s, end))
    return bool(_ACCORDING_RE.search(s) or any(not _OWN_RE.search(s[:m.start()]) for m in said))


def _sure(s, m):
    return not (_UNSURE_RE.search(s[:m.start()]) or _ONLY_IF_RE.match(s[m.end():]))


def _asks_for_shots(s):
    """True when clause s asks for screenshots or refuses the waiver."""
    if not s.endswith('?') and any(_sure(s, m) for m in _NO_RE.finditer(s)):
        return True
    for m in _ADD_RE.finditer(s):
        if s.endswith('?') and not m.group('ask'):
            continue
        # "do not build the app and take screenshots": the negation governs the whole list
        if _sure(s, m) and not re.search(_NOT + r'[^,;:]*$', s[:m.start()], re.I):
            return True
    return False


def decision(text, n, answering=False, repo=''):
    """WAIVED, REQUIRED or None: what text says about the screenshots of PR n of repo. answering: text
    answers a question about the screenshots, so "waive them" and "no screenshots needed" count
    too. Words that the author repeats, reports or takes back never waive. When it says both, REQUIRED wins: a missed UI change costs more than one more question."""
    text, found = own_words(text), None
    for s in _SPLIT_RE.split(text):
        s = ' '.join(re.sub(r'[*_`]+', '', s).split())
        if answering:
            s = _THEM_RE.sub(r'\1 the screenshots', s)
            if not re.search(r'screen\s?shot', s, re.I):
                s = _BARE_WAIVED_RE.sub(r'\1screenshots waived', _BARE_WAIVER_RE.sub('screenshot waiver', s))
        named = list(_FOR_RE.finditer(s))
        if _ONE_HEAD_RE.search(s) or (named and not any(_is_pr(m, repo, n) for m in named)):
            continue
        if _asks_for_shots(s):
            return REQUIRED
        yes = _YES_RE.search(s) or (_ANSWER_YES_RE.search(s) if answering else None)
        if yes and not s.endswith('?') and _sure(s, yes) and not _STANDING_RE.search(s) \
                and not _reported(s, yes.end()) and not re.search('["\u201c\u201d]', s):  # a quote with no end
            found = WAIVED
    return None if _DISCLAIM_RE.search(text) else found


def _pick(body):
    """The option that a short answer picks ("Option 1."), or None. A quoted, reported or
    disclaimed option is no pick."""
    text = own_words(body).strip()
    head = _ANSWER_HEAD_RE.match(text)
    if _DISCLAIM_RE.search(text) or (head and _reported(head.group(0), head.end())):
        return None
    m = _PICK_RE.match(text[head.end():].lstrip() if head else text)
    return m.group(1) if m else None


def _option(question, pick):
    """The text of option pick ("1", "b") in a needs-input question (its lines are quoted), or ''."""
    lines = [re.sub(r'^\s*(?:>\s?)+', '', l) for l in (question or '').splitlines()]
    rx = re.compile(rf"^\s*(?:[-*+]\s+)?[*_(]*(?:option\s+)?{re.escape(pick)}\s*[.):][*_]*\s*(.*)$", re.I)
    found = [m.group(1) for m in map(rx.match, lines) if m]
    return found[-1] if len(found) == 1 else ''  # two lists of options: not clear which one


def is_said(c, repo):
    """True when comment c is the words of Michal or of the owner bot of repo's board."""
    from .stophook import QUESTION_MARK
    from .webhook import is_owner_bot, michal_said, ours, worker_status
    body = c.get('body') or ''
    if ours(body) or QUESTION_MARK in body or worker_status(body):
        return False
    return michal_said(c) or is_owner_bot(c.get('author') or c.get('user'), repo)


def _names_pr(text, repo, n, issue_repo):
    """True when text on an issue of issue_repo names PR n of repo. A plain "#5" there is a PR of
    the issue's repo, or of the main repo (questioncard.body writes its PRs with no repo)."""
    plain = repo.lower() in ((issue_repo or repo).lower(), localcfg.MAIN_REPO.lower())
    return any(_is_pr(m, repo, n) and (plain or m.group('u') or m.group('q')) for m in _REF_RE.finditer(text or ''))


def _thread(comments, repo, n, issue=None):
    """[(time, decision, login)] of one comment thread. issue: the repo of the issue that the
    PR closes, when this is its thread. More than one PR can close it, so there only the answer
    to a question of PR n counts, or a comment that names PR n."""
    from .stophook import QUESTION_MARK
    out, question = [], ''
    for c in sorted(comments or [], key=lambda c: c.get('createdAt') or ''):
        body = c.get('body') or ''
        if QUESTION_MARK in body:
            question = body
            continue
        if not is_said(c, repo):
            continue
        head = _ASKED_ON_RE.search(question)  # its first line; other PRs can stand in its text
        mine = not issue or _names_pr(head.group(0) if head else question, repo, n, issue)
        if not mine and not _names_pr(body, repo, n, issue):
            continue
        about = bool(re.search(r'screen\s?shot', question, re.I)) and mine
        d = decision(body, n, about, repo)
        if d is None and about:
            pick = _pick(body)
            d = decision(_option(question, pick), n, True, repo) if pick else None
        if d:
            out.append((c.get('createdAt') or '', d, ((c.get('author') or c.get('user') or {}).get('login') or '?')))
    return out


def _nodes(x):
    return (x or {}).get('nodes') or []


def all_comments(item, gql):
    """item (the PR or an issue of a SHOTS_Q read) with every comment: the older pages are
    followed back to the first one. The comment is the only record of a waiver, so a cut read
    would lose it. A page that fails, or has no new cursor, raises."""
    seen, c = set(), item.get('comments') or {}
    nodes, page = list(_nodes(c)), c.get('pageInfo') or {}
    while page.get('hasPreviousPage'):
        cur = page.get('startCursor')
        if not cur or cur in seen:
            raise RuntimeError('the older comments of the screenshot waiver read have no new cursor')
        seen.add(cur)
        c = ((gql(OLDER_Q, id=item['id'], before=cur) or {}).get('node') or {}).get('comments')
        if c is None:
            raise RuntimeError('no older comments in the screenshot waiver read')
        nodes, page = list(_nodes(c)) + nodes, c.get('pageInfo') or {}
    return nodes


def read(repo, n, gql):
    """A fresh read of PR n and of the issues it closes. A failed read raises."""
    owner, name = repo.split('/')
    d = gql(SHOTS_Q, owner=owner, name=name, n=int(n))
    pr = ((d or {}).get('repository') or {}).get('pullRequest')
    if pr is None:
        raise RuntimeError(f'no pull request {repo}#{n} in the screenshot waiver read')
    return pr


def waiver(repo, n, pr=None, gql=None):
    """Who waived the screenshots of PR n of repo and when, as text, or None. pr: a gate read
    that has all of the PR's comments. The issues are read (one query) only when the PR closes one. A
    failed read raises: the pass stops and the next one tries again, so a read error never sends
    the screenshot job again."""
    from . import gatechecks
    comments, issues = _nodes((pr or {}).get('comments')), []
    if pr is None or _nodes(pr.get('closingIssuesReferences')):
        gql = gql or gatechecks._gql
        fresh = read(repo, n, gql)
        issues = _nodes(fresh.get('closingIssuesReferences'))
        if pr is None:
            comments = all_comments(fresh, gql)
    said = _thread(comments, repo, n)
    for i in issues:
        said += _thread(all_comments(i, gql), repo, n, issue=(i.get('repository') or {}).get('nameWithOwner') or repo)
    if not said:
        return None
    at, d, who = max(said, key=lambda x: (x[0], x[1] == REQUIRED))
    return f'{who} at {at}' if d == WAIVED else None
