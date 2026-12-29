"""Tell a plan issue (an umbrella) apart from real work (tangentswarm #982).

A plan issue only groups child issues: the children ask for the changes. It never gets a worker
or a PR (methodology workflow.md, "Umbrella and tracking issues"). On 2026-12-29 the launcher
started the plan platform #1415, and the hourly sweep later put it back into Backlog, the launch
queue (methodology #440).

An issue is a plan (is_plan) when:

  - its body has a section "Child issues" (or child tickets, sub-issues, sub-tickets) with a
    list item that starts with an issue reference; platform #1415 has this form; or
  - it has native GitHub sub-issues, and its body has no text of its own (only headings and
    list items that start with an issue reference).

A mention of a child in the text, a section with no reference, and a quoted or fenced example
do not count: an issue wrongly taken for a plan would never launch.

Who asks:

  pick time    slots.backlog_issues and p6merge._backlog_rows leave a plan out. They use the
               body in the kept board read, which follows the body edits.
  launch time  launcher.Launcher.launch and tslaunch.TSLauncher.launch look at a fresh read, and
               raise Plan before anything is made.
  card moves   watchdog.Watchdog.sweep_pass and webhook.Executor.do_approved_active read the
               issue right before they move it from a PR column to Backlog. A plan stays.
"""
import json
import re

from . import blockers

_REF = r'(?:[\w.-]+/[\w.-]+)?#\d+\b|https?://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+'
# "- #12 text", "1. [ ] owner/repo#12", "* [#12](url)", "- **#12** text"
_ITEM = re.compile(rf'^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(?:\*\*|__)?\[?(?:{_REF})')
_HEADING = re.compile(r'^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$')
_CHILDREN = re.compile(r'^(?:open\s+)?(?:child|sub)[- ]?(?:issues?|tickets?)\s*(?:\(.*\))?\s*:?$', re.I)
_REF_PARTS = re.compile(r'(?:([\w.-]+/[\w.-]+)?#|github\.com/([\w.-]+/[\w.-]+)/issues/)(\d+)\b')
_COMMENT = re.compile(r'<!--.*?-->', re.S)
_FENCE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')


class Plan(blockers.Blocked):
    """The issue is a plan: nothing was made. A kind of Blocked, so each launch path handles it the
    same way: no worker, no PR, no failure to retry, and a held launch of it is dropped."""


def _lines(body):
    """The lines of body with no HTML comments and no fenced code."""
    out, fence = [], None
    for line in _COMMENT.sub('', body or '').splitlines():
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1).startswith(fence) and not m.group(2).strip():
                fence = None
        elif m:
            fence = m.group(1)
        else:
            out.append(line)
    return out


def _child_items(lines):
    """The list items of the "Child issues" sections that start with an issue reference."""
    level = 0  # of the open "Child issues" section; 0: outside
    for line in lines:
        m = _HEADING.match(line)
        if m:
            if _CHILDREN.match(m.group(2).strip('*_ ')):
                level = len(m.group(1))
            elif len(m.group(1)) <= level:
                level = 0
        elif level and _ITEM.match(line):
            yield line


def _lists_children(lines):
    return any(True for _ in _child_items(lines))


def children(body, repo):
    """{(repo, number)} of the child issues that body lists in a "Child issues" section: the
    first reference of each item (tangentswarm #988). A bare #N is an issue of repo."""
    out = set()
    for line in _child_items(_lines(body)):
        m = _REF_PARTS.search(_ITEM.match(line).group(0))
        if m:  # a pull request URL is no child issue
            out.add((m.group(1) or m.group(2) or repo, int(m.group(3))))
    return out


def _native(issue):
    """The number of native sub-issues (GraphQL subIssuesSummary, REST sub_issues_summary)."""
    got = issue.get('subIssuesSummary') or issue.get('sub_issues_summary') or {}
    return int(got.get('total') or 0)


def is_plan(issue):
    """True when issue (a GraphQL or REST issue with its body) only groups child issues."""
    issue = issue or {}
    lines = _lines(issue.get('body'))
    if _lists_children(lines):
        return True
    return _native(issue) > 0 and all(not x.strip() or _HEADING.match(x) or _ITEM.match(x) for x in lines)


def _gh(argv):
    from . import tick
    return (tick.sh(argv, check=True).stdout or '').strip()


def read(repo, n):
    """The REST issue repo#n, read now. A failed read, or an answer that is no issue, raises."""
    from . import ghretry
    d = json.loads(ghretry.retry(lambda: _gh(['gh', 'api', f'repos/{repo}/issues/{int(n)}'])) or 'null')
    if not isinstance(d, dict) or 'body' not in d:
        raise RuntimeError(f"{repo}#{n}: the read gave no issue")
    return d


def check(repo, n, issue=None):
    """Raise Plan when repo#n is a plan issue. issue: a read made just now; else it is read."""
    if is_plan(read(repo, n) if issue is None else issue):
        raise Plan(f"{repo}#{n} is a plan that only groups child issues: no worker and no PR")
