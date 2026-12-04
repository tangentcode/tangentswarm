"""The one PR body template for worker PRs and its check (tangentswarm #167).

Michal 2026-12-01 1:28 PM ET: "Let's just make it forced to be this template." The draft PR
opener writes TEMPLATE, the worker brief and the docs name SECTIONS, and gate check 7b runs
problem(). There are no alternate spellings and no phrase lists: each heading must be present
by its exact name. Michal 1:30 PM ET: the steps section is a short list of how to reproduce
the problem and then see the fix, not a where-to-see line; it needs at least one step.
"""
import re

BEFORE, AFTER, STEPS = 'Before', 'After', 'Steps to reproduce'
SECTIONS = (BEFORE, AFTER, STEPS)
HEADINGS = tuple(f'## {s}' for s in SECTIONS)

# The hints are HTML comments: GitHub does not show them, and the check ignores them.
HINTS = {
    BEFORE: 'What was wrong before this change, in one or two short sentences.',
    AFTER: 'What is right after this change, in one or two short sentences.',
    STEPS: 'A short list: the steps to reproduce the problem, then the steps to see the fix. '
           'One step per line, as "1. ..." or "- ...".',
}
TEMPLATE = 'Fixes #{n}\n' + ''.join(f'\n## {s}\n\n<!-- {HINTS[s]} -->\n' for s in SECTIONS)

STEP_RE = re.compile(r'^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+\S')
_COMMENT = re.compile(r'<!--.*?-->', re.S)
_FENCE = re.compile(r'^\s{0,3}(`{3,}|~{3,})')
_HEADING = re.compile(r'^\s{0,3}#{1,6}(?:\s|$)')

# For worker instructions (one line, ASCII).
RULE = ("The PR body is the fixed template " + ", ".join(f"'{h}'" for h in HEADINGS)
        + ": keep every heading as it is, with the same name, and write text under each one. "
        f"Do not rename or drop a heading. Put screenshots under '## {AFTER}'. Under '## {STEPS}' write a short numbered list: "
        "the steps to reproduce the problem, then the steps to see the fix. The gate fails a body "
        "that has a missing heading or no step.")


def template(n):
    """The draft PR body for issue n."""
    return TEMPLATE.format(n=int(n))


def _lines(body):
    """The body lines outside fenced code blocks, with HTML comments and the swarm brief
    removed. A fence that is not closed hides the rest of the body."""
    from .brief import strip_brief
    text = _COMMENT.sub('', strip_brief(body or ''))
    out, fence = [], None
    for line in text.splitlines():
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line.strip(' `~'):
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        out.append(line.rstrip())
    return out


def sections(body):
    """{section name: [its lines]} for each template heading found by its exact name. A
    heading that is in the body twice gets the lines of both. Any other heading ends a
    section."""
    found, cur = {}, None
    for line in _lines(body):
        if _HEADING.match(line):
            name = line.strip()
            cur = name[3:] if name in HEADINGS else None
            if cur is not None:
                found.setdefault(cur, [])
            continue
        if cur is not None:
            found[cur].append(line)
    return found


def missing(body):
    """The template headings that are not in body by their exact name, in template order."""
    found = sections(body)
    return [f'## {s}' for s in SECTIONS if s not in found]


def steps(body):
    """The step lines under '## Steps to reproduce'."""
    return [line.strip() for line in sections(body).get(STEPS, ()) if STEP_RE.match(line)]


def problem(body):
    """Why body does not meet the template, naming each missing heading, or None."""
    gone = missing(body)
    if gone:
        return (f"the PR body is missing the template heading{'s' if len(gone) > 1 else ''} "
                + ", ".join(f"'{h}'" for h in gone) + " (exact name, as in tangentswarm.prbody.TEMPLATE)")
    if not steps(body):
        return f"'## {STEPS}' has no step: add at least one line such as '1. ...' or '- ...'"
    return None


def without_template(text):
    """text without the template headings and hints: what the worker wrote (the closing line
    stays; questioncard.brief_only removes it)."""
    text = _COMMENT.sub('', text or '')
    return '\n'.join(line for line in text.splitlines() if line.strip() not in HEADINGS)
