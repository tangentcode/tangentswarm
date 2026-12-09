"""Needs Input on the PR card (tangentswarm #156): the question goes on the PR (the card Michal
opens) as well as on the issue, it stands on its own, and a brief-only PR body gets a summary.

Michal 2026-11-19 12:23 PM ET, on platform #589: "it's in needs input, but I don't see any
questions on it ... it should not be a needs input without a lot of clarification."

  body()          the question comment: what the PR is for, the worker's question (the choice,
                  the options with what each changes, the worker's pick), a main-conflict
                  note that names who fixes it, and how to answer.
  targets()       where it goes: the first linked issue and the PR (only the PR when there is
                  no issue). Each target has its own once-key, so a retry posts only the
                  missing one.
  summarize()     a PR body that is only "Fixes #N" and the swarm brief gets a short plain
                  summary at the top.
  pointer_only()  a question that only says "see the issue" (refused by agent_report.check).
  asks_nothing()  a status report or handoff note with no question in it (tangentswarm #442:
                  refused by agent_report.check and the needs_input tool; the owner bot gets
                  an exception instead of a silent park in Needs Input).
  open_part()     the text without its follow-up parts: a "Possible follow-up" or "Out of
                  scope" section, and a sentence that says the worker did not block on it
                  (tangentswarm #449, platform #826). asks_nothing() and the Stop hook read
                  only this part for ask words.
"""
import re

from . import brief, prbody

SUMMARY_MARK = '<!-- swarm-summary -->'
INFO_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n)'
          '{title body mergeable closingIssuesReferences(first:5){nodes{number title}}}}}')
POINTER_RE = re.compile(
    r'^\W*(?:please\s+)?(?:see|read|check|look\s+at|refer\s+to)\s+(?:the\s+)?'
    r'(?:issue|ticket|pr|brief|comment|spec|#\d+|https?://\S+)', re.I)
SENTENCE_RE = re.compile(r'(?<=[.!?;:])\s+')
CLOSES_RE = re.compile(r'(?im)^\s*(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s+(?:[\w.-]+/[\w.-]+)?#\d+\s*\.?\s*$')
HOW = ('Ask a question that stands on its own: what this PR is for, the choice in plain English, '
       'the options with what each one changes, and your pick. Never only "see the issue".')


# The words of a question that has no "?": an ask in the imperative, a named decision, or the
# worker's pick between options (HOW: "the options ... and your pick").
ASK_RE = re.compile(
    r"\b(?:should\s+(?:i|we|it|this)|which\s+(?:one|option|way|of)|whether|do\s+you\s+want|would\s+you|"
    r"(?:can|could|may)\s+(?:i|we|you)|please\s+(?:decide|confirm|choose|pick|approve|advise|tell\s+me|answer)|"
    r"let\s+me\s+know|(?:need|needs|want|waiting\s+(?:for|on))\s+(?:a\s+|your\s+|michal.s\s+)?"
    r"(?:decision|answer|choice|approval|go-ahead|ok)|your\s+call|(?:decide|choose)\s+(?:between|which|whether)|"
    r"options?\s*(?:\(?[a-c1-3]\)|:)|i\s+(?:pick|recommend|prefer|suggest|lean)|my\s+(?:pick|choice|recommendation))",
    re.I)
NO_QUESTION = ('needs_input is for a question only Michal can answer, and this text asks nothing (it reads '
               'as a status report or a handoff note). When your work is done, report it with handoff '
               '(done) instead. When you do need a decision, ask it: the choice, the options and your pick.')


# tangentswarm #449: a follow-up that is not part of this PR is not a question for Michal.
# A heading or a label of such a part: "**Possible follow-up**", "## Out of scope", "Follow-up:".
FOLLOW_UP = (r"(?:possible\s+|optional\s+|suggested\s+|later\s+)?follow[- ]?ups?(?:\s+\w+){0,2}|"
             r"out\s+of\s+scope|not\s+in\s+(?:this\s+pr|scope)|non-blocking|future\s+work")
HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+(?P<h>.+?)\s*#*|(?:\*\*|__)(?P<b>[^*_]+?):?(?:\*\*|__):?|"
                        r"(?P<l>[A-Za-z][\w ()/-]{0,40}):)\s*$")
LABEL_RE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*|__)?(?:" + FOLLOW_UP + r")(?:\*\*|__)?\s*:?(?:\*\*|__)?\s*:?\s+\S",
                      re.I)
FOLLOW_UP_RE = re.compile(r"^(?:" + FOLLOW_UP + r")$", re.I)
# A sentence that says the worker did not block on its point: "..., so I did not change it in
# this merge.", "not part of this PR", "a separate decision".
NOT_BLOCKING_RE = re.compile(
    r"\b(?:did\s+not|didn.t|do\s+not|don.t|will\s+not|won.t)\s+(?:block|wait)\b|"
    # a deferred change is not blocking only when it is limited to this merge or PR (Codex on
    # #456: "I did not change the API because it needs your decision." still waits)
    r"\b(?:did\s+not|didn.t|will\s+not|won.t)\s+(?:change|touch)\b[^.!?;]*?\bin\s+this\s+"
    r"(?:merge|pr|pull\s+request|change|branch|round)\b|"
    r"\bnot\s+block(?:ing|ed)?\b|\bnon-blocking\b|\bnot\s+(?:part\s+of|needed\s+(?:for|in))\s+this\b|"
    r"\bout\s+of\s+(?:the\s+|this\s+(?:pr.s\s+)?)?scope\b|"
    r"\b(?:as|for|in)\s+a\s+(?:possible\s+|separate\s+|later\s+)?follow[- ]?up\b|"
    r"\bseparate\s+(?:decision|ticket|issue|pr)\b", re.I)
# ... unless it waits for the answer all the same: "I did not change it until you decide".
STILL_WAITS_RE = re.compile(r"\b(?:until|unless|before|once)\b", re.I)
# An ask put to Michal himself is kept wherever it stands, in a follow-up part too (Codex on
# #456): "your decision", "you decide", "please confirm", "Michal".
ADDRESSED_RE = re.compile(
    r"\byour\s+(?:decision|answer|call|choice|approval|go-ahead|ok|pick)\b|"
    r"\byou\s+(?:decide|choose|pick|confirm|approve)\b|\bmichal\b|"
    r"\bplease\s+(?:decide|confirm|choose|pick|approve|advise|answer)\b", re.I)


def open_part(q):
    """q without its follow-up parts (tangentswarm #449): a section under a follow-up or
    out-of-scope heading (to the next heading), a paragraph that starts with such a label, and
    a sentence that says the worker did not block on it. A sentence that asks Michal himself
    (ADDRESSED_RE) stays, and so does one that still waits (STILL_WAITS_RE). Platform #826: "**Possible
    follow-up**: Making the two share one kernel needs a decision, so I did not change it in
    this merge." is a merge report, not a question."""
    kept, dropped, section, label = [], [], False, False
    for line in (q or '').splitlines():
        if not line.strip():
            label = False
            kept.append(line)
            continue
        m = HEADING_RE.match(line)
        if m:
            section, label = bool(FOLLOW_UP_RE.match((m.group('h') or m.group('b') or m.group('l')).strip(' *_:'))), False
            if not section:
                kept.append(line)
            continue
        if LABEL_RE.match(line):
            label = True
        (dropped if section or label else kept).append(line)

    def sentences(lines):
        return SENTENCE_RE.split(' '.join(' '.join(lines).split()))
    return ' '.join([s for s in sentences(kept) if ADDRESSED_RE.search(s) or STILL_WAITS_RE.search(s)
                     or not NOT_BLOCKING_RE.search(s)]
                    + [s for s in sentences(dropped) if ADDRESSED_RE.search(s)]).strip()


def asks_nothing(q):
    """True when q is text with no question in it: no "?" and no ask words (ASK_RE) outside its
    follow-up parts (open_part), such as "Merged main as 12bc8fb6, staged it onto work as
    348b0f19; 114 tests pass." (platform #811, tangentswarm #442). Empty text is not this case
    (it has its own refusal)."""
    text = ' '.join((q or '').split())
    return bool(text) and '?' not in text and not ASK_RE.search(open_part(q))


def pointer_only(q):
    """True when q only points elsewhere ("see the issue", "see #588") and asks nothing itself:
    every sentence of q is a pointer. "See the issue for context. Port 80 or 8080?" asks."""
    parts = [s for s in SENTENCE_RE.split(' '.join((q or '').split())) if s.strip(' .!?;:')]
    return bool(parts) and all(POINTER_RE.match(s) for s in parts)


def info(g, n, repo):
    """{title, body, mergeable, issues: {number: title}} of PR n, or {} when the read fails."""
    owner, name = repo.split('/')
    try:
        d = g['gql'](INFO_Q, owner=owner, name=name, n=int(n))
    except Exception:
        return {}
    pr = ((d or {}).get('repository') or {}).get('pullRequest') or {}
    if not pr:
        return {}
    return dict(title=pr.get('title') or '', body=pr.get('body') or '', mergeable=pr.get('mergeable') or '',
                issues={i['number']: i.get('title') or '' for i in
                        ((pr.get('closingIssuesReferences') or {}).get('nodes') or []) if i.get('number')})


def conflicts(pr, wt=None, head=None, merges=None):
    """True when the PR conflicts with main: GitHub says CONFLICTING, or (GitHub not sure yet)
    the pushed head does not merge onto origin/main. False when unknown."""
    m = (pr or {}).get('mergeable') or ''
    if m == 'CONFLICTING':
        return True
    if m == 'MERGEABLE' or not merges or not wt or len(head or '') != 40:
        return False
    try:
        return not merges(wt, head)
    except Exception:
        return False


def purpose(n, pr, issues=()):
    """One plain line: what PR n is for (its title and the issues it fixes)."""
    titles = (pr or {}).get('issues') or {}
    title = ((pr or {}).get('title') or '').strip().rstrip('.')
    line = f"PR #{n}" + (f": {title}." if title else '.')
    fixed = [f"#{i}" + (f" ({titles[i].strip().rstrip('.')})" if titles.get(i) else '') for i in issues]
    if fixed:
        line += f" It fixes issue {', '.join(fixed)}."
    return line


def quote(text):
    return '\n'.join('> ' + line for line in (text or '').strip()[-3000:].splitlines())


def body(mark, n, text, pr=None, issues=(), conflict=False, kind='question', how=''):
    """The stand-alone comment for a question (kind 'question') or a blocker (kind 'blocker')."""
    head = 'Question from the worker' if kind == 'question' else 'The worker is blocked'
    where = f"issue #{issues[0]} and PR #{n}" if issues else f"PR #{n}"
    parts = [mark, f"**{head} on #{n}** (the card is in Needs Input{'; ' + how if how else ''}).",
             f"**What this PR is for:** {purpose(n, pr, issues)}",
             f"**The {kind}:**\n\n{quote(text)}"]
    if conflict:
        parts.append(f"**Merge conflict:** PR #{n} also conflicts with main. The worker will fix the conflict "
                     "after your answer: it rebases on main and pushes again. You do not need to fix it.")
    parts.append(f"To answer: reply in a comment here (this question is on {where}), then move the card "
                 "back to In Progress. The worker gets your answer and goes on.")
    return '\n\n'.join(parts)


def targets(n, issues):
    """[(gh noun, number, once-key suffix)]: the first linked issue and the PR, or the PR only.
    The first target keeps the plain key (the one used before #156), so an old post is not repeated."""
    if issues:
        return [('issue', issues[0], ''), ('pr', n, f':pr{n}')]
    return [('pr', n, '')]


def comment_argv(noun, number, repo, text):
    return ['gh', noun, 'comment', str(number), '-R', repo, '--body', text]


def brief_only(pr_body):
    """True when the PR body says nothing beyond "Fixes #N" lines, the empty PR body template
    (tangentswarm.prbody: its headings and hints) and the swarm brief."""
    rest = CLOSES_RE.sub('', prbody.without_template(brief.strip_brief(pr_body or '')))
    return not rest.strip() and SUMMARY_MARK not in (pr_body or '')


def summary(n, pr, issues, kind='question'):
    return (f"{SUMMARY_MARK}\n## Summary\n\n{purpose(n, pr, issues)} The worker has a {kind} for Michal "
            "before it can finish: see the Needs Input comment on this PR. The worker's brief is below.\n")


def with_summary(pr_body, text):
    return text + '\n' + (pr_body or '').lstrip('\n')


def summarize(n, pr, issues, repo, sh, kind='question'):
    """Put a summary at the top of PR n's body when the body is only the brief. Returns what it
    did ('wrote', or None for no change). sh(argv) runs gh."""
    if not pr or not brief_only(pr.get('body')):
        return None
    new = with_summary(pr.get('body'), summary(n, pr, issues, kind))
    sh(['gh', 'api', '-X', 'PATCH', f"repos/{repo}/pulls/{int(n)}", '-f', f"body={new}"])
    return 'wrote'
