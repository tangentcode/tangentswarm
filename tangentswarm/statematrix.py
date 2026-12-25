"""The state matrix for board-flow changes (tangentswarm #243).

The weekly swarm review (2026-11-30 to 2026-12-07) found that board-flow PRs (#197, #229,
#233, #235, #236) had the most Codex rounds. Most findings were column and label
combinations that nobody listed up front, so Codex found them one or two per round.

Three parts use this module:
  launch   p6launch adds matrix_section() to the brief when the issue text names a
           board-flow file or a board-flow column move (touches_board_flow).
  tests    a board-flow PR has one table-driven test row per reachable matrix cell, in a
           test file whose name contains "matrix" (tests/test_<topic>_matrix.py).
  verify   every swarm merge path (p6merge, and readymerge for Ready) refuses a PR that
           changes a board-flow file (BOARD_FLOW_FILES) but no matrix test file
           (pr_problem: FILES_FIELD goes in the same GraphQL read as the head it merges).
"""
import re

from . import localcfg

# the files of the fill, promotion, staging and review columns (#243)
BOARD_FLOW_FILES = ('fill.py', 'promoted.py', 'boardflow.py', 'stagingplace.py', 'prestaging.py',
                    'watchdog.py', 'readymerge.py')
REPO = localcfg.SWARM_REPO  # the only repo with these files
PACKAGE = 'tangentswarm/'
MATRIX_TEST_RE = re.compile(r'(^|/)tests/test_[^/]*matrix[^/]*\.py$')
_FILE_RE = re.compile(r'\b(' + '|'.join(re.escape(f[:-3]) for f in BOARD_FLOW_FILES) + r')\.py\b')
# the column names as the board writes them (capitals), so "ready" in "mark it ready" does not count
# (Staging: the name of Merging before #795, in older issue texts)
_COLUMN_RE = re.compile(r'\b(Auto Review|Ready|Human Review|Final Review|Merging|Staging)\b')
_FLOW_RE = re.compile(r'\b(fill|fills|filled|promot\w*|pull(?:s|ed)?(?!\s+requests?\b)|cascade\w*|backfill\w*)\b',
                      re.I)


def is_board_flow(path):
    """True for a board-flow module of the package (tangentswarm/fill.py, ...)."""
    path = (path or '').lstrip('./')
    return path.startswith(PACKAGE) and path[len(PACKAGE):] in BOARD_FLOW_FILES


def is_matrix_test(path):
    return bool(MATRIX_TEST_RE.search(path or ''))


def missing_matrix_test(paths, complete=True):
    """Why the changed paths fail the matrix rule, or None. complete: False when the list of
    changed files may be cut off; then a PR with no matrix test in the list fails closed."""
    paths = list(paths or ())
    if any(is_matrix_test(p) for p in paths):
        return None
    flow = sorted(p for p in paths if is_board_flow(p))
    if flow:
        return (f"board-flow file(s) changed ({', '.join(flow)}) but no state-matrix test "
                "(tests/test_*matrix*.py) changed (tangentswarm #243)")
    if not complete:
        return ("the changed files cannot all be read, and none read is a state-matrix test: "
                "the board-flow check fails closed (tangentswarm #243)")
    return None


FILES_FIELD = 'files(first:100){totalCount nodes{path}}'  # the PR fields pr_problem reads


def pr_problem(pr, repo):
    """Why PR pr of repo (a GraphQL read with FILES_FIELD) may not merge under the matrix
    rule, or None. Only tangentswarm has the board-flow files. A files list that is cut off
    fails closed unless a matrix test is in it."""
    if repo != REPO:
        return None
    files = (pr or {}).get('files') or {}
    paths = [(f or {}).get('path') or '' for f in files.get('nodes') or []]
    total = files.get('totalCount')
    return missing_matrix_test(paths, complete=total is None or total <= len(paths))


def touches_board_flow(text):
    """True when an issue text names a board-flow file, or a board column with a fill,
    promotion, pull or cascade word."""
    text = text or ''
    return bool(_FILE_RE.search(text) or (_COLUMN_RE.search(text) and _FLOW_RE.search(text)))


SECTION = """
## State matrix (board-flow change)

This ticket touches the fill, promotion, staging or review columns. Board-flow PRs had the
most Codex rounds, because each round found one more column or label combination. List the
combinations first, and test each one before you mark the PR ready.

The matrix:
- each column: Auto Review, Ready, Human Review, Final Review and Merging: empty, partly
  full, and full (at its cap or target);
- the PRs at the head of Ready: unlabeled, `human-review`, and mixed orders of the two;
- the board: Project 4 (platform, with a staging site) and Project 6 (tangentswarm and
  methodology, with no staging);
- each feature flag that the changed code reads (for example `SWARM_PRESTAGING`,
  `SWARM_WATCH`): on and off.

Rules:
1. Find each cell that your change can reach. Add one table-driven test row for each
   reachable cell, in a test file whose name contains `matrix` (for example
   `tests/test_fill_matrix.py`, with a `STATE_MATRIX` list given to `pytest.mark.parametrize`).
2. In the PR body, add a `## State matrix` section. List the cells that the tests cover, and
   the cells that the change cannot reach, each with a short reason.
3. The swarm does not merge a PR that changes a board-flow file
   (""" + ', '.join(f'`{f}`' for f in BOARD_FLOW_FILES) + """) when no
   `tests/test_*matrix*.py` file changed.
"""


def matrix_section():
    return SECTION
