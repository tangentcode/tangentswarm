"""tangentswarm #946: a finished no-code PR is not an unbuilt PR.

tangentswarm #931 changed only a board setting on GitHub. Its PR has the empty Start commit and no
changed file, by design. The MinBot check (advance.minbot_check, #432) called it "never built" at
each pass, so the card stayed in Auto Review.

A PR with only its Start commit and no changed file is finished when one of these holds (finished):

  body     its worker says in the PR body, as a full sentence, that the PR has no code change:
           "There is no code change in this PR.", "This PR has no code changes.", or a line
           "No-code PR: <what was done>". The body that a launch writes says no such thing.
  report   a Project 6 worker reported done (handoff, or its MERGE-READY comment) on this exact
           head. p6merge writes one append-only events row for each such report.
  waiver   Michal or the owner bot of the board posted a comment whose first line starts with
           "No-code waiver". The newest one counts: "No-code waiver revoked" ends it.

Quoted text, code, a condition, a question and "yet" never count. Only the "unbuilt" fact changes:
a finished no-code PR still has to pass every other fact of the check (draft, open question,
conflict, Codex, CI). With none of the three, the PR is held as before.
"""
import json
import re

HOW = ('if the work was done outside the repo, its worker writes "There is no code change in this PR." '
       'in the PR body, or the owner bot comments "No-code waiver"')
# the line of a Project 6 worker brief
BRIEF_RULE = ("If the work is done outside the repo (for example a board setting) and the PR needs no commit, "
              'write the sentence "There is no code change in this PR." in the PR body, with the evidence. '
              "Without it the swarm holds the PR as never built.")

_CODE = r"no\s+code\s+(?:changes?|diff)"
_PR = r"(?:pr|pull\s+request)"
_SAYS_RE = re.compile(rf"^\W*(?:there\s+(?:is|are)\s+{_CODE}\s+in\s+this\s+{_PR}\b"
                      rf"|this\s+{_PR}\s+(?:has|makes|contains|needs)\s+{_CODE}\b"
                      rf"|no-code\s+{_PR}\s*:\s*\w)", re.I)
_UNSURE_RE = re.compile(r"\b(?:yet|if|unless|until|when|once|so\s+far|still|for\s+now|at\s+the\s+moment|currently)\b|\?", re.I)
_WAIVER_RE = re.compile(r"^\W*(?:answer[^:\n]{0,40}:\W*)?no-code\s+waiver\b(.*)$", re.I)
# right after "No-code waiver": the words that end one, and the words that give none
_BE = r"^\W*(?:(?:is|was|has\s+been|now)\s+)*"
_ENDED_RE = re.compile(_BE + r"(?:not\b|no\s+longer|revoked|withdrawn|cancell?ed|denied|rejected|refused|ended)", re.I)
_NONE_RE = re.compile(_BE + r"(?:if|unless|until|when|once|needed|required|requested|pending)\b|\?\s*$", re.I)
DONE_TRIGGERS = ('done', 'comment')  # p6merge.RESOLVE_TRIGGERS: the worker's own done reports


def says_no_code(body):
    """True when the author's own words in PR body say that the PR has no code change."""
    from .shotswaiver import own_words
    for line in own_words(body).splitlines():
        for s in re.split(r"(?<=[.!?;])\s+", re.sub(r"[*_`]+", '', line)):
            if _SAYS_RE.match(s) and not _UNSURE_RE.search(s):
                return True
    return False


def waived(d, repo):
    """The login that gave the no-code waiver of PR read d of repo, or None. The newest decision of
    Michal or of the board's owner bot counts."""
    from .shotswaiver import _said
    by = None
    for c in sorted((d.get('comments') or {}).get('nodes') or [], key=lambda c: c.get('createdAt') or ''):
        first = next((x for x in (c.get('body') or '').splitlines() if x.strip()), '')
        m = None if first.lstrip().startswith('>') else _WAIVER_RE.match(first)
        if m and not _NONE_RE.search(m.group(1)) and _said(c, repo):
            by = None if _ENDED_RE.search(m.group(1)) else ((c.get('author') or {}).get('login') or '?')
    return by


def reported(repo, n, head, store=None):
    """True when a Project 6 worker reported PR repo#n done at head (the p6-merge events rows). A
    read that fails is no report: the PR is held, and the next pass reads again."""
    from . import eventdb
    try:
        rows = (store or eventdb.store()).rows("pr=? AND event='p6-merge' AND repo=?", (int(n), repo))
        details = [json.loads(r['body'] or '{}') for r in rows]
    except Exception:
        return False
    return any(x.get('head') == head and x.get('trigger') in DONE_TRIGGERS for x in details)


def finished(d, repo=None):
    """Why the Start-only PR read d (advance.CODEX_FIELDS) is finished with no code, or None. The
    caller has checked that it is Start-only with no changed file."""
    from . import localcfg
    repo = repo or (d.get('repository') or {}).get('nameWithOwner') or localcfg.MAIN_REPO
    if says_no_code(d.get('body')):
        return 'its body says that it has no code change'
    who = waived(d, repo)
    if who:
        return f"{who} gave a no-code waiver"
    head, n = d.get('headRefOid') or '', d.get('number')
    if head and n is not None and reported(repo, n, head):
        return f"its worker reported done at {head[:8]}"
    return None
