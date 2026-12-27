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
  question_part() the part of a long finish summary that asks (tangentswarm #463, platform
                  #706): its follow-up parts dropped, and for a long text only the paragraphs
                  and bullets that ask, with the options they list.
  quote()         the text as a quote, cut at a line boundary (never mid-word) when it is too
                  long, and kept around its question.
"""
import re

from . import brief, localcfg, negation, prbody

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
# worker's pick between options (HOW: "the options ... and your pick"). "I do not need a decision"
# asks nothing (tangentswarm #886: the group verb can be negated).
ASK_RE = negation.Asks(
    r"\b(?:should\s+(?:i|we|it|this)|which\s+(?:one|option|way|of)|whether|do\s+you\s+want|would\s+you|"
    r"(?:can|could|may)\s+(?:i|we|you)|please\s+(?:decide|confirm|choose|pick|approve|advise|tell\s+me|answer)|"
    r"let\s+me\s+know|(?P<verb>(?:need|needs|want|waiting\s+(?:for|on))\s+(?:a\s+|your\s+|" + localcfg.HUMAN_RE + r".s\s+)?"
    r"(?:decision|answer|choice|approval|go-ahead|ok))|your\s+call|(?:decide|choose)\s+(?:between|which|whether)|"
    r"options?\s*(?:\(?[a-c1-3]\)|:)|i\s+(?:pick|recommend|prefer|suggest|lean)|my\s+(?:pick|choice|recommendation))")
NO_QUESTION = (f'needs_input is for a question only {localcfg.HUMAN} can answer, and this text asks nothing (it reads '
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
    r"\byou\s+(?:decide|choose|pick|confirm|approve)\b|\b" + localcfg.HUMAN_RE + r"\b|"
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


# tangentswarm #762 (platform #1110, #1191): a closing question about the worker's own next
# operational step ("Should I start that one test run in the foreground ...?", "Should I take
# the local screenshots ... before the handoff?") is not a question for Michal (Michal, Dec 19:
# Needs Input is only for a real question for Michal).
# SELF_ASK_RE: the worker asks leave to do something itself.
SELF_ASK_RE = re.compile(r"\b(?:should|shall|can|may)\s+i\b|\b(?:do\s+you\s+)?want\s+me\s+to\b|"
                         r"\bis\s+it\s+ok(?:ay)?\s+(?:if\s+i|for\s+me\s+to)\b", re.I)
# STEP_RE: the step is one of the worker's own routine steps: tests, checks, screenshots, a
# foreground or background run, a push, a commit, a rebase, the PR body, the handoff, Codex.
STEP_RE = re.compile(
    r"\b(?:tests?|test\s+runs?|(?:the\s+)?(?:full\s+)?suite|pytest|checks?|ci|lint|screenshots?|"
    r"recordings?|foreground|background|push|commit|rebase|pr\s+body|hand\s*-?\s*off|handoff|"
    r"codex(?:\s+review)?|(?:mark\s+(?:it|the\s+pr)\s+)?ready)\b", re.I)
# NOT_SELF_RE: words that make it a decision for Michal, whatever else it says: a choice
# between options, a change of scope or design, a risky or forbidden action, a weaker test.
NOT_SELF_RE = re.compile(
    r"\b(?:which|whether|instead|scope|design|api|spec|config(?:uration)?|deploy\w*|restart\w*|"
    r"merg\w*|delet\w*|remov\w*|drop\w*|kill\w*|force[- ]?push\w*|close\w*|skip\w*|weaken\w*|"
    r"disabl\w*|xfail|ignor\w*|chang\w*|new\s+(?:issue|ticket)|file\s+(?:an?\s+)?(?:issue|ticket))\b", re.I)


# CHOICE_RE: an asking sentence that names alternatives or a target is a decision (Codex on #764:
# "Should I run the tests against production or staging?"): "or", "vs", "either", "a/b", and a
# target (an environment, a shared branch, a server or database, "against ..."). Only "foreground
# or background" is the worker's own choice (#762: run a test in the foreground or background).
OWN_CHOICE_RE = re.compile(r"\b(?:fore|back)ground\s+or\s+(?:in\s+the\s+|the\s+)?(?:fore|back)ground\b", re.I)
CHOICE_RE = re.compile(
    r"\b(?:or|vs|versus|either|against)\b|[a-z]/[a-z]|"
    r"\b(?:prod(?:uction)?|staging|stage|live|main|master|work\s+branch|server|host|database|db|remote|cloud|"
    r"real|shared|human|user)\b", re.I)


# PICK_RE: the worker lays out options or its pick: a decision, even when its "?" reads routine.
PICK_RE = re.compile(r"\boptions?\s*(?:\(?[a-c1-3]\)|:)|\bi\s+(?:pick|recommend|prefer|lean)\b|"
                     r"\bmy\s+(?:pick|choice|recommendation)\b|\byour\s+call\b", re.I)


def self_step(q, waiting=None):
    """True when q (the question part of the worker's last text) asks only about the worker's
    own next routine step (tangentswarm #762): every sentence that asks ("?") asks leave for
    the worker itself (SELF_ASK_RE) to do a routine step (STEP_RE), and none of them names a
    decision (NOT_SELF_RE), alternatives or a target (CHOICE_RE, Codex on #764) or Michal
    (ADDRESSED_RE); no other sentence names Michal or lays out
    options or a pick (PICK_RE). Waiting words (stophook.WAITING_RE)
    anywhere in q, or an ask with no "?", make it a real question."""
    text = ' '.join((q or '').split())
    if not text or (waiting and waiting.search(text)):
        return False
    asking = [s for s in SENTENCE_RE.split(text) if QMARK_RE.search(s)]
    rest = [s for s in SENTENCE_RE.split(text) if not QMARK_RE.search(s)]
    if not asking or any(ADDRESSED_RE.search(s) or PICK_RE.search(s) for s in rest):
        return False
    return all(SELF_ASK_RE.search(s) and STEP_RE.search(s) and not NOT_SELF_RE.search(s)
               and not CHOICE_RE.search(OWN_CHOICE_RE.sub(' ', s)) and not ADDRESSED_RE.search(s)
               for s in asking)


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


QUOTE_MAX = 3000      # the most characters of the worker's text a question comment quotes
QUESTION_MAX = 1500   # a longer text is reduced to the paragraphs and bullets that ask
CUT = '[...]'         # where quote() or question_part() left text out
# A "?" that ends a sentence (not the "?" of a URL query, "?q=1").
QMARK_RE = re.compile(r"\?(?=[\s*_`)\"']|$)")
LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
HEAD_RE = re.compile(r"^\s*(?:#{1,6}\s+(?P<h>.+?)\s*#*|(?:\*\*|__)(?P<b>[^*_]{1,100}?)(?:\*\*|__)\s*:?|"
                     r"(?P<l>[A-Za-z][\w ()/,'-]{0,60}):)\s*$")
# A heading or a label of a part that is not this PR's work: "**Not in this PR (the follow-ups we
# agreed)**", "## Out of scope", "- **Follow-up:** ..." (tangentswarm #463, platform #706).
OFF_PR_RE = re.compile(
    r"^\W*(?:(?:possible|optional|suggested|later|open|other|agreed)\s+)?(?:follow[- ]?ups?|out\s+of\s+scope|"
    r"not\s+in\s+(?:this\s+pr|scope)|not\s+part\s+of\s+this\s+pr|non-blocking|future\s+work|later)\b", re.I)


def heading(line):
    """The text of line when it is a heading ("## X", a line that is only "**X**", or "X:"),
    else None. A bold line that ends a sentence ("**It needs a decision.**") is not one."""
    m = HEAD_RE.match(line)
    if not m:
        return None
    text = (m.group('h') or m.group('b') or m.group('l') or '').strip(' *_:')
    return None if m.group('b') and text.endswith(('.', '?', '!')) else text


def blocks(text, waiting=None):
    """The paragraphs and list items of text: [(heading line or None, [lines])]. A list item
    keeps its indented lines; a line that is not indented after it starts a new block. A
    heading that asks ("## Port 80 or 8080?", Codex on #464) is a block of its own, not a
    heading: it ends the section above it and is kept even with nothing under it. A follow-up
    heading stays a heading even when it asks ("## Future work needs a decision", Codex on #464)."""
    out, head, cur, item = [], None, None, False
    for line in (text or '').splitlines():
        if not line.strip():
            cur = None
            continue
        title = heading(line)
        if title is not None:
            if asks(line, waiting) and not OFF_PR_RE.match(title):  # a follow-up heading stays one
                head, cur, item = None, [line], False
                out.append((head, cur))
            else:
                head, cur = line, None
            continue
        new_item = bool(LIST_RE.match(line))
        if cur is None or new_item or (item and not line[:1].isspace()):
            cur, item = [], new_item
            out.append((head, cur))
        cur.append(line)
    return out


def follow_up(head, lines):
    """True when a block is a follow-up part: under a follow-up heading, or with a follow-up label."""
    label = LIST_RE.sub('', lines[0]).lstrip('*_ ')
    return bool((head and OFF_PR_RE.match(heading(head) or '')) or
                re.match(OFF_PR_RE.pattern + r"[^:\n]{0,40}:", label, re.I))


def join(bs):
    """Blocks back to text: each heading once, a blank line between paragraphs."""
    out, last, item = [], None, False
    for head, lines in bs:
        new_item = bool(LIST_RE.match(lines[0]))
        if head and head != last:
            out += ['', head]
        elif not (item and new_item):  # a list stays one list
            out.append('')
        last, item = head, new_item
        out += lines
    return '\n'.join(out).strip('\n')


def asks(text, waiting=None):
    """True when text asks: a sentence that ends in "?", or waiting words (stophook.WAITING_RE)."""
    return bool(QMARK_RE.search(text) or (waiting and waiting.search(text)))


def intro(lines):
    """True when a block ends in ":" (the options follow it)."""
    return lines[-1].rstrip(' *_').endswith(':')


def context(lines):
    """True when a block belongs to the decision next to its ask: an option (a list item) or a
    paragraph with decision words (ASK_RE: "I recommend B", "my pick", "Options:")."""
    return bool(LIST_RE.match(lines[0]) or ASK_RE.search('\n'.join(lines)))


def question_part(text, waiting=None, limit=QUESTION_MAX):
    """The part of the worker's last text that is the question, or None when it asks nothing
    (tangentswarm #463, platform #706: a finish summary was posted whole as "the question",
    because its follow-up list said "needs a decision from Michal").
      - Follow-up parts are dropped: a block under a follow-up heading ("Not in this PR",
        "Out of scope", "Follow-ups") or with a follow-up label. They do not ask.
      - The rest asks when its last line ends in "?" or its last 600 characters hold waiting
        words; else None.
      - Text up to limit characters is kept whole (the question with its context).
      - A longer text is reduced to the blocks that ask, each with its decision context
        (Codex on #464): before it, the options (list items) and paragraphs with decision words
        ("I recommend B") back to the "...:" that starts them; after it, the options of an
        asking "...:" and paragraphs with decision words ("I pick new."). CUT marks left-out
        text."""
    bs = blocks(text, waiting)
    kept = [b for b in bs if not follow_up(*b)]
    rest = join(kept) if len(kept) < len(bs) else (text or '').strip()
    lines = [l for l in rest.splitlines() if l.strip()]
    if not lines or not (lines[-1].strip().rstrip('*_` ').endswith('?') or
                         (waiting and waiting.search(rest, max(0, len(rest) - 600)))):
        return None
    if len(rest) <= limit:
        return rest
    take = set()
    for i, (head, ls) in enumerate(kept):
        if not asks('\n'.join(ls), waiting):
            continue
        take.add(i)
        j = i - 1  # back over the options and the worker's pick, to the "...:" that starts them
        while j >= 0 and kept[j][0] == head and context(kept[j][1]):
            take.add(j)
            if intro(kept[j][1]):
                break
            j -= 1
        else:
            if j >= 0 and kept[j][0] == head and intro(kept[j][1]):
                take.add(j)
        k = i + 1  # on over the options of an asking "...:" and the pick after the ask
        while k < len(kept) and kept[k][0] == head and (
                ASK_RE.search('\n'.join(kept[k][1])) or (intro(ls) and LIST_RE.match(kept[k][1][0]))):
            take.add(k)
            k += 1
    picked = [kept[i] for i in sorted(take)]
    part = join(picked)
    return part if len(picked) == len(kept) else CUT + '\n\n' + part


def tail_words(text, n):
    """The last n characters at most of text on one line, cut at a word boundary (a log line)."""
    flat = ' '.join((text or '').split())
    if len(flat) <= n:
        return flat
    cut = flat[-n:]
    return cut.split(' ', 1)[1] if ' ' in cut else cut


def fit(lines, end, limit):
    """(start, end): the most whole lines that fit in limit characters and end at lines[end - 1];
    with room left, the lines after it too."""
    start, size = end, 0
    while start > 0 and size + len(lines[start - 1]) + 1 <= limit:
        start -= 1
        size += len(lines[start]) + 1
    while start < end < len(lines) and size + len(lines[end]) + 1 <= limit:  # none fit: the caller cuts
        size += len(lines[end]) + 1
        end += 1
    return start, end


def quote(text, limit=QUOTE_MAX):
    """text as a Markdown quote. Over limit characters, whole lines only, never cut mid-word
    (tangentswarm #463: platform #706's quote began "s own code."): its last lines, or the lines
    up to its last question line (a "?") when the end does not hold it. CUT marks each cut. A
    line too long for limit keeps its end, cut at a word boundary."""
    lines = (text or '').strip().splitlines()
    if len('\n'.join(lines)) > limit:
        start, end = fit(lines, len(lines), limit)
        q = [i for i, l in enumerate(lines) if QMARK_RE.search(l)]
        if q and q[-1] < start:  # the tail misses the question: keep the lines up to it
            start, end = fit(lines, q[-1] + 1, limit)
        if start == end:  # one line longer than limit
            start, lines[end - 1] = end - 1, CUT + ' ' + tail_words(lines[end - 1], limit - len(CUT) - 1)
        lines = ([CUT] if start else []) + lines[start:end] + ([CUT] if end < len(lines) else [])
    return '\n'.join('> ' + line for line in lines)


def bot_body(mark, repo, n, text, bot):
    """The PR comment for a question of a worker on a board with no worker relay (Project 6,
    tangentswarm #832). The board's bot has the question too, and the card is not moved."""
    return '\n\n'.join([
        mark, f"**Question from the worker on {repo}#{n}** ({bot} has this question too; the card was not moved).",
        f"**The question:**\n\n{quote(text)}",
        f"To answer: reply in a comment here. {bot} reads the comments of this PR. When the card is in Needs "
        "Input, the reply box of the status page sends your answer to the worker."])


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
    return (f"{SUMMARY_MARK}\n## Summary\n\n{purpose(n, pr, issues)} The worker has a {kind} for {localcfg.HUMAN} "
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
