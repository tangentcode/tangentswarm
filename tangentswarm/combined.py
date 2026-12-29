"""One PR that closes several Active issues (tangentswarm #988).

A PR in a flow column belongs to exactly one Active issue (oneactive.py, #264). A PR can also do
the work of several issues: platform #1441 closed the parent #1415 and its child #1416. It may
stay whole (it is "combined") when one of these is true:

  linked    the PR's Active issues hang together by parent and child links, and the PR closes
            both ends of each link. A link is a native GitHub sub-issue, or a list item in the
            "Child issues" section of the parent's body (umbrella.children). Siblings are linked
            only through a parent that the PR closes too: two children of one plan are separate
            work until somebody says otherwise.
  approved  Michal or the owner bot of the repo's board wrote a line on the PR such as
            "Combined scope approved: #1415, #1416". The line names every Active issue of the PR,
            so an issue that is added later needs a new approval. The newest decision wins:
            "Combined scope not approved" (or revoked) ends it. The comment is the only record:
            it holds for every later head.

Every issue that the PR closes is then taken by it:

  one-active check  oneactive.judge gives ok: no question, no move to Needs Input
  sanity check      no flow-pr-active-count finding (sanity.combined_prs)
  launcher          slots.taken_issues; covered.py holds the issue at pick time and at launch time
  hourly sweep      watchdog.sweep_pass reads the open PRs again before it moves an issue
"""
import re

_YES = r'approved'
_NO = r'(?:not\s+approved|refused|rejected|denied|revoked|withdrawn)'
# The whole decision is one line that starts with these words: "Combined scope approved: #1, #2",
# "Answer: approve the combined scope of #1 and #2". An "Answer from minbot:" may stand in front.
_LINE = re.compile(
    r"^\W*(?:[^:\n]{0,60}\banswer\b[^:\n]{0,60}:\W*)?(?:yes\W+)?(?:i\s+)?"
    rf"(?:(?:the\s+)?combined\s+scope\s*:?\s*(?:(?:is|was)\s+)?(?:(?P<no>{_NO})|(?P<yes>{_YES}))"
    r"|(?P<yes2>approved?)\s+(?:the\s+)?combined\s+scope"
    r"|(?P<no2>(?:do\s+not|don't|did\s+not|didn't|cannot|can't)\s+approve|refuse|reject|revoke|withdraw)\s+(?:the\s+)?combined\s+scope)"
    r"\b(?P<rest>.*)$", re.I)
# A question or a condition: the line decides nothing, for an approval and for a refusal alike.
_IF = r"if|once|when|whenever|whether|provided|providing|assuming|as\s+long\s+as|in\s+case"
_OPEN = re.compile(rf"\?|\b(?:{_IF})\b", re.I)
# More words that make an approval unclear. After a refusal they change nothing: "not approved
# until #1416 is split" and "revoked, but keep the PR open" both refuse now.
_LIMIT = re.compile(r"\b(?:unless|until|except|not|but|only)\b", re.I)
_GOES_ON = re.compile(rf"^\W*(?:(?:but|and|only|even)\s+)*(?:{_IF}|unless|until|except)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+")


def _nodes(conn):
    return (conn or {}).get('nodes') or []


def _key(node, repo):
    return ((node.get('repository') or {}).get('nameWithOwner') or repo).lower(), node.get('number')


def linked(owners, closes, repo):
    """True when the issues owners hang together by parent and child links between the issues of
    closes (every issue the PR closes; nodes with number, body and parent)."""
    from . import umbrella
    nodes = {_key(i, repo): i for i in list(closes) + list(owners)}
    near = {k: set() for k in nodes}
    for k, i in nodes.items():
        ends = {(r.lower(), n) for r, n in umbrella.children(i.get('body'), k[0])}
        if i.get('parent'):
            ends.add(_key(i['parent'], k[0]))
        for e in ends & set(nodes) - {k}:
            near[k].add(e)
            near[e].add(k)
    want = {_key(i, repo) for i in owners}
    seen, todo = set(), sorted(want)[:1]
    while todo:
        k = todo.pop()
        if k not in seen:
            seen.add(k)
            todo += near[k] - seen
    return bool(want) and want <= seen


def decisions(text):
    """[(True for an approval or False for a refusal, the rest of its line)] of the clear decisions
    in text, in order. A question, or a condition in front of the decision, behind it or at the
    start of the next line, is no decision of either kind (Codex on PR #990). A refusal is
    judged by its own sentence only: "Revoked. Ask me if it is not clear." refuses. An approval
    needs its whole line to be clear."""
    lines, out = [re.sub(r'[*_`]+', '', x).strip() for x in (text or '').splitlines()], []
    for at, line in enumerate(lines):
        m = _LINE.match(line)
        if not m:
            continue
        after = lines[at + 1] if at + 1 < len(lines) else ''
        rest = m.group('rest') + (f' {after}' if _GOES_ON.match(after) else '')
        yes = bool(m.group('yes') or m.group('yes2'))
        front = line[:min(m.start(g) for g in ('yes', 'yes2', 'no', 'no2') if m.group(g))]
        said = rest if yes else _SENTENCE.split(rest, maxsplit=1)[0]
        if _OPEN.search(front) or _OPEN.search(said) or (yes and _LIMIT.search(rest)):
            continue
        out.append((yes, m.group('rest')))
    return out


def approved(comments, repo):
    """The issue numbers of repo whose combined scope the newest decision in the PR's comments
    (author, body, createdAt) approves; an empty set when there is none, or it was refused.
    Only Michal's words and the owner bot's count (shotswaiver.is_said): never the swarm's own
    comment, a worker's status line, quoted text, a question, or a line with a condition."""
    from . import oneactive, shotswaiver
    out = set()
    for c in sorted(comments or [], key=lambda c: c.get('createdAt') or ''):
        if 'combined' not in (c.get('body') or '').lower() or not shotswaiver.is_said(c, repo):
            continue
        for yes, rest in decisions(shotswaiver.own_words(c['body'])):
            out = set(oneactive.title_refs(rest, repo)) if yes else set()
    return out


def why(owners, closes, repo, approval=None):
    """Why one PR may close all of the Active issues owners, or None. approval() gives approved();
    it is called only when the links do not answer, so a linked PR costs no read of comments."""
    shown = ', '.join(f"#{n}" for n in sorted(i['number'] for i in owners))
    if linked(owners, closes, repo):
        return f"closes {shown}, linked as parent and child issues"
    if approval and {i['number'] for i in owners} <= approval():
        return f"closes {shown}, an approved combined scope"
    return None


def approval_line(numbers):
    """The line that approves the combined scope of these issues, for the question."""
    return 'Combined scope approved: ' + ', '.join(f'#{n}' for n in sorted(numbers))
