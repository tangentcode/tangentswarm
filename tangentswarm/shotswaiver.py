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

SHOTS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 pullRequest(number:$n){comments(last:100){nodes{author{__typename login} body createdAt}}
  closingIssuesReferences(first:10){nodes{number comments(last:100){nodes{author{__typename login} body createdAt}}}}}}}"""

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
    rf"|^\W*(?:(?:please|now|instead|yes|no)[\s,]+)*(?:add|attach|post|take|include|provide)\s+{_FEW}screen\s?shots?\b"
    rf"|(?<!not )(?<!n't )(?<!never )\b(?:needs?|requires?)\s+{_FEW}screen\s?shots?\b"
    rf"|\bscreen\s?shots?\s+(?:are|is)\s+(?:still\s+|now\s+)?(?:needed|required)\b", re.I)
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
_FOR_RE = re.compile(r"\b(?:for\s+(?:pr\s+|pull\s+request\s+)?|on\s+(?:pr|pull\s+request)\s+)(?:[\w.-]+/[\w.-]+)?#(\d+)", re.I)
_SPLIT_RE = re.compile(r"(?<=[.!?;])[*_`)\"']*\s+|\n(?=\s*(?:\n|[-*+#|]|\d+[.)]|[A-Z]))")
_FENCE_RE = re.compile(r"^\s*(```|~~~).*?(?:^\s*\1|\Z)", re.S | re.M)
_ANSWER_HEAD_RE = re.compile(r"^\W*[^:\n]{0,120}\b(?:answer|decision|said|wrote)\b[^:\n]{0,80}:", re.I)
_PICK_RE = re.compile(r"^\W*(?:(?:go\s+with|pick|choose)\s+)?(?:option\s+)?([1-9]|[a-d])(?=\s*(?:[.,:;)!(*\u2013\u2014-]|$))", re.I | re.M)
_THEM_RE = re.compile(r"\b(waiv(?:e|ing))\s+(?:them|it|this|that|these|those)\b", re.I)
_BARE_WAIVER_RE = re.compile(r"(?<!screenshot )\bwaiver\b", re.I)
_BARE_WAIVED_RE = re.compile(r"^(\W*(?:yes\W+)?)waived\b(?!\s*:)", re.I)


def decision(text, n, answering=False):
    """WAIVED, REQUIRED or None: what text says about the screenshots of PR n. answering: text
    answers a question about the screenshots, so "waive them" and "no screenshots needed" count
    too. When it says both, REQUIRED wins: a missed UI change costs more than one more question."""
    text = '\n'.join(l for l in _FENCE_RE.sub('', text or '').splitlines() if not l.lstrip().startswith('>'))
    found = None
    for s in _SPLIT_RE.split(text):
        s = ' '.join(re.sub(r'[*_`]+', '', s).split())
        if answering:
            s = _THEM_RE.sub(r'\1 the screenshots', s)
            if not re.search(r'screen\s?shot', s, re.I):
                s = _BARE_WAIVED_RE.sub(r'\1screenshots waived', _BARE_WAIVER_RE.sub('screenshot waiver', s))
        if s.endswith('?') or _ONE_HEAD_RE.search(s):
            continue
        no = _NO_RE.search(s)
        yes = _YES_RE.search(s) or (_ANSWER_YES_RE.search(s) if answering else None)
        m = no or yes
        if not m or _UNSURE_RE.search(s[:m.start()]) or _ONLY_IF_RE.match(s[m.end():]):
            continue
        named = {int(x) for x in _FOR_RE.findall(s)}
        if named and int(n) not in named:
            continue
        if no:
            return REQUIRED
        if not _STANDING_RE.search(s):
            found = WAIVED
    return found


def _option(question, pick):
    """The text of option pick ("1", "b") in a needs-input question (its lines are quoted), or ''."""
    lines = [re.sub(r'^\s*(?:>\s?)+', '', l) for l in (question or '').splitlines()]
    rx = re.compile(rf"^\s*(?:[-*+]\s+)?[*_(]*(?:option\s+)?{re.escape(pick)}\s*[.):][*_]*\s*(.*)$", re.I)
    found = [m.group(1) for m in map(rx.match, lines) if m]
    return found[-1] if len(found) == 1 else ''  # two lists of options: not clear which one


def _said(c, repo):
    """True when comment c is the words of Michal or of the owner bot of repo's board."""
    from .stophook import QUESTION_MARK
    from .webhook import is_owner_bot, michal_said, ours, worker_status
    body = c.get('body') or ''
    if ours(body) or QUESTION_MARK in body or worker_status(body):
        return False
    return michal_said(c) or is_owner_bot(c.get('author') or c.get('user'), repo)


def _thread(comments, repo, n, issue=False):
    """[(time, decision, login)] of one comment thread. issue: the thread of an issue that the
    PR closes. More than one PR can close it, so there only the answer to a question of PR n
    counts, or a sentence that names PR n."""
    from .stophook import QUESTION_MARK
    out, question = [], ''
    for c in sorted(comments or [], key=lambda c: c.get('createdAt') or ''):
        body = c.get('body') or ''
        if QUESTION_MARK in body:
            question = body
            continue
        if not _said(c, repo):
            continue
        mine = re.search(rf'#{int(n)}\b', question)
        if issue and not mine and not re.search(rf'#{int(n)}\b', body):
            continue
        about = bool(re.search(r'screen\s?shot', question, re.I)) and (mine or not issue)
        d = decision(body, n, answering=about)
        if d is None and about:
            pick = _PICK_RE.match(_ANSWER_HEAD_RE.sub('', body, count=1).lstrip())
            d = decision(_option(question, pick.group(1)), n, answering=True) if pick else None
        if d:
            out.append((c.get('createdAt') or '', d, ((c.get('author') or c.get('user') or {}).get('login') or '?')))
    return out


def _nodes(x):
    return (x or {}).get('nodes') or []


def read(repo, n, gql):
    """A fresh read of the comments of PR n and of the issues it closes. A failed read raises."""
    owner, name = repo.split('/')
    d = gql(SHOTS_Q, owner=owner, name=name, n=int(n))
    pr = ((d or {}).get('repository') or {}).get('pullRequest')
    if pr is None:
        raise RuntimeError(f'no pull request {repo}#{n} in the screenshot waiver read')
    return pr


def waiver(repo, n, pr=None, gql=None):
    """Who waived the screenshots of PR n of repo and when, as text, or None. pr: a gate read
    that has the PR's comments. The issues are read (one query) only when the PR closes one. A
    failed read raises: the pass stops and the next one tries again, so a read error never sends
    the screenshot job again."""
    from . import gatechecks
    comments, issues = _nodes((pr or {}).get('comments')), []
    if pr is None or _nodes(pr.get('closingIssuesReferences')):
        fresh = read(repo, n, gql or gatechecks._gql)
        issues = _nodes(fresh.get('closingIssuesReferences'))
        if pr is None:
            comments = _nodes(fresh.get('comments'))
    said = _thread(comments, repo, n)
    for i in issues:
        said += _thread(_nodes(i.get('comments')), repo, n, issue=True)
    if not said:
        return None
    at, d, who = max(said, key=lambda x: (x[0], x[1] == REQUIRED))
    return f'{who} at {at}' if d == WAIVED else None
