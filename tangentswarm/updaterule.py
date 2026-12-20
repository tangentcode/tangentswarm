"""How a worker brings its branch up to date with main, and a guard for free-text revive feedback
(tangentswarm #774): a platform worker merges main, a Project 6 worker rebases."""
import re

# The brief rules. A later prompt that says the other thing must not stop the worker on a menu.
MERGE_RULE = ("To update the branch with main, merge origin/main (git fetch origin; git merge origin/main: "
              "a merge commit) and plain push. If a later prompt says rebase, merge origin/main instead; "
              "do not stop to ask which one.")
REBASE_RULE = ("If a later prompt says to merge main into the branch, rebase instead; do not stop to ask "
               "which one.")

MERGE_NOTE = ("(Swarm note: this PR updates its branch by merge, not rebase: git fetch origin; "
              "git merge origin/main; resolve the conflicts; plain push. No force-push. "
              "Do not stop to ask which one.)")
REBASE_NOTE = ("(Swarm note: this PR updates its branch by rebase, not by a merge of main: git fetch origin; "
               "git rebase origin/main; resolve the conflicts; git push --force-with-lease. "
               "Do not stop to ask which one.)")

# A word in the few words before the ask that turns it into "do not ...".
_NEG = re.compile(r"\b(not|no|never|don't|dont|do\s+not|without|instead\s+of|nor|rather\s+than)\b", re.I)
_OBJ = r"(?:\s+(?:it|your\s+branch|the\s+branch|this\s+branch|the\s+pr|your\s+pr|#?\d+))?"
# main and nothing more: not main-v2, main.bak, main~1 or main@{1} (Codex on #775).
_MAIN = r"(?:origin/)?main(?![\w/~^@-])(?!\.\w)"
_TARGET = r"(?:\s+(?:(?:onto|on\s+top\s+of|on|against|over)\s+)?(?:the\s+)?(?:latest\s+)?" + _MAIN + ")"
# Codex on #775: a bare "rebase" is an ask to update from main only when nothing names another
# target after it: the end of the text, a punctuation mark, or a joining word. A flag
# (git rebase --abort, -i), a branch (feature-x, origin/feature-x) or a revision (HEAD~3) is
# another operation, and the text is left as it is.
_BARE = r"(?=\s*(?:$|[.,;:!?)]|(?:and|then|before|after|so|now|again|first|once|to|please)\b))"
_REBASE = re.compile(r"(?<![\w/-])rebas(?:e|ing)\b(?![/-])" + _OBJ + f"(?:{_TARGET}|{_BARE})", re.I)
_MERGE = re.compile(r"(?<![\w/-])merg(?:e|ing)(?![/-])" + _TARGET +
                    r"(?:\s+into\s+(?:it|your\s+branch|the\s+branch|this\s+branch|the\s+pr|your\s+pr))?", re.I)


def _asked(text, m):
    """True when the match is an ask, not a 'do not' (a negation in the four words before it,
    in the same sentence or clause)."""
    clause = re.split(r"[.;:!?()]", text[:m.start()])[-1]
    before = ' '.join(clause.split()[-4:])
    return not _NEG.search(before)


def _git(text, m):
    """True when the match is a git command line: 'git merge origin/main' becomes
    'git rebase origin/main', not 'git rebase on origin/main' (Codex on #775)."""
    return text[:m.start()].rstrip().lower().endswith('git')


def _rewrite(text, pattern, repl):
    out, last, hit = [], 0, False
    for m in pattern.finditer(text):
        if not _asked(text, m):
            continue
        out.append(text[last:m.start()])
        out.append(repl(m))
        last, hit = m.end(), True
    out.append(text[last:])
    return ''.join(out), hit


def guard(text, merge=True):
    """The revive feedback with the board's update rule. merge=True (a platform PR): a positive ask
    to rebase becomes 'merge origin/main', and MERGE_NOTE is added. merge=False (a Project 6 PR): a
    positive ask to merge main becomes 'rebase on origin/main', and REBASE_NOTE is added. Text
    without such an ask, or with only 'do not ...', is returned as it is."""
    if merge:
        new, hit = _rewrite(text, _REBASE, lambda m: 'merge origin/main')
        return f"{new} {MERGE_NOTE}" if hit else text
    new, hit = _rewrite(text, _MERGE, lambda m: 'rebase origin/main' if _git(text, m) else 'rebase on origin/main')
    return f"{new} {REBASE_NOTE}" if hit else text
