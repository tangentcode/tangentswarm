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
  waiver   Michal or the owner bot of the board posted a comment whose first line is only the
           decision: "No-code waiver", also with "granted", "for this PR" or "for #N". The reason
           goes on the lines below. The newest decision counts. Any other first line that starts
           with "No-code waiver" ("... revoked", "... if the board is right") ends an older waiver.

Quoted text, code, a condition, a question and "yet" never count. The rule is strict on purpose
(Codex on PR #951): free text is not searched for exceptions, and what is not clear holds the PR. Only the "unbuilt" fact changes:
a finished no-code PR still has to pass every other fact of the check (draft, open question,
conflict, Codex, CI). With none of the three, the PR is held as before.
"""
import json
import re

HOW = ('if the work was done outside the repo, its worker writes "There is no code change in this PR." '
       'in the PR body, or the owner bot posts a comment with only "No-code waiver" on its first line')
# the line of a Project 6 worker brief
BRIEF_RULE = ("If the work is done outside the repo (for example a board setting) and the PR needs no commit, "
              'write the sentence "There is no code change in this PR." in the PR body, with the evidence. '
              "Without it the swarm holds the PR as never built.")

_CODE = r"no\s+code\s+(?:changes?|diff)"
_PR = r"(?:pr|pull\s+request)"
_SAYS_RE = re.compile(rf"^[\s*_#+-]*(?:there\s+(?:is|are)\s+{_CODE}\s+in\s+this\s+{_PR}\b"
                      rf"|this\s+{_PR}\s+(?:has|makes|contains|needs)\s+{_CODE}\b"
                      rf"|no-code\s+{_PR}\s*:\s*\w)", re.I)
# A condition or a doubt. It counts wherever it stands, never only at one place of the sentence.
_UNSURE_RE = re.compile(r"\b(?:yet|if|unless|until|when|whenever|once|whether|before|after|provided|providing|assuming|"
                        r"as\s+long\s+as|so\s+long\s+as|in\s+case|on\s+condition|conditional(?:ly)?|subject\s+to|pending|"
                        r"depend(?:s|ing)?|except|should|would|might|so\s+far|still|for\s+now|at\s+the\s+moment|currently)\b|\?", re.I)
# Only markup may stand in front: an open quotation mark is not the author's own decision.
_WAIVER_RE = re.compile(r"^[\s#+-]*(?:answer[^:\n]{0,40}:\s*)?(?:the\s+)?no-code\s+waiver\b(.*)$", re.I)
# The whole rest of the first line of a waiver (a PR reference is taken out first).
_GIVEN_RE = re.compile(r"^\s*:?\s*(?:(?:is|was|has\s+been)\s+)?(?:now\s+)?(?:granted|given|approved|confirmed)?"
                       rf"\s*(?:(?:for|on)\s+this\s+{_PR})?\s*[.!]?\s*$", re.I)
_REVOKE_RE = re.compile(r"\b(?:revoke|withdraw|cancel|deny|reject|refuse)\s+(?:[\w'-]+\s+){0,3}no-code\s+waiver\b"
                        r"|\bno-code\s+waiver\s+(?:(?:is|was|has\s+been|now)\s+)*(?:no\s+longer|not|revoked|withdrawn|cancell?ed|"
                        r"denied|rejected|refused|ended)\b", re.I)
DONE_TRIGGERS = ('done', 'comment')  # p6merge.RESOLVE_TRIGGERS: the worker's own done reports


def says_no_code(body):
    """True when the author's own words in PR body say that the PR has no code change. A condition
    or a doubt in that sentence, or after it in the same paragraph, makes it no statement."""
    from .shotswaiver import _reported, own_words
    for par in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+#|]|\d+[.)]))", own_words(body)):
        said = re.split(r"(?<=[.!?;])\s+", ' '.join(re.sub(r"[*_`]+", '', par).split()))
        for i, s in enumerate(said):
            m = _SAYS_RE.match(s)
            if m and not _UNSURE_RE.search(' '.join(said[i:])) and not _reported(s, m.end()):
                return True
    return False


def waiver_decision(text, repo, n):
    """True (a waiver), False (it ends an older one) or None (no decision): what the author's own
    words in comment text say about PR n of repo. Words that the author quotes or strikes out are
    not there (shotswaiver.own_words). A waiver has only the decision on its first line, and no
    condition, doubt, revocation or disclaimer anywhere."""
    from . import shotswaiver as S
    words = re.sub(r"[*_]+", '', S.own_words(text))
    first = next((x for x in words.splitlines() if x.strip()), '')
    refs = list(S._FOR_RE.finditer(first))
    if any(not S._is_pr(m, repo, n) for m in refs) or first.rstrip().endswith('?'):
        return None  # about another PR, or a question
    revoked = bool(_REVOKE_RE.search(words))
    m = _WAIVER_RE.match(first)
    if not m:
        return False if revoked else None
    rest = S._FOR_RE.sub(' ', m.group(1))
    return bool(_GIVEN_RE.match(rest)) and not (revoked or _UNSURE_RE.search(words) or S._DISCLAIM_RE.search(words))


def waived(d, repo):
    """The login that gave the no-code waiver of PR read d of repo, or None. The newest decision of
    Michal or of the board's owner bot counts. advance.fill_pages gives a Start-only PR all of its
    comments; when an older page could not be read, a waiver on it is not seen, and the PR is held."""
    from .shotswaiver import is_said
    by = None
    for c in sorted((d.get('comments') or {}).get('nodes') or [], key=lambda c: c.get('createdAt') or ''):
        given = waiver_decision(c.get('body') or '', repo, d.get('number') or 0)
        if given is not None and is_said(c, repo):
            by = ((c.get('author') or {}).get('login') or '?') if given else None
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
