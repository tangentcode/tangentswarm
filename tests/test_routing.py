"""tangentswarm #210: after Staging (or after the MinBot pass on a board without staging),
finished work goes by the human-review label only: the label to Human Review, with no cap;
no label to Ready. Only Michal moves Human Review -> Ready. No network."""
import ast
from pathlib import Path

import pytest

from tangentswarm import board

PKG = Path(board.__file__).parent


@pytest.mark.parametrize('item,want', [
    (dict(labels=['human-review']), board.HUMAN_REVIEW),
    (dict(labels=['Human-Review ']), board.HUMAN_REVIEW),
    (dict(labels=[{'name': 'human-review'}]), board.HUMAN_REVIEW),
    (dict(labels=[], closes=[dict(number=9, labels=['human-review'])]), board.HUMAN_REVIEW),
    (dict(labels=['fast-track'], closes=[dict(number=9, labels=['bug'])]), board.READY),
    (dict(labels=[], closes=[9, 10]), board.READY),
    (dict(), board.READY),
    (dict(labels=['human-review-later']), board.READY),
])
def test_the_label_alone_routes_the_card(item, want):
    assert board.after_staging(item) == want


def test_a_tool_move_from_human_review_to_ready_is_refused():
    with pytest.raises(board.HumanApprovalOnly):
        board.move_card({}, 'I5', board.READY, n=5, frm=board.HUMAN_REVIEW)


def _ready_moves():
    """(file, line, frm keyword source or None) of each board.move_card(..., READY, ...) call."""
    out = []
    for path in sorted(PKG.rglob('*.py')):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, 'attr', None) == 'move_card'):
                continue
            col = node.args[2] if len(node.args) > 2 else None
            src = ast.unparse(col) if col is not None else ''
            if src in ('board.READY', 'READY'):
                frm = next((ast.unparse(k.value) for k in node.keywords if k.arg == 'frm'), None)
                out.append((path.name, node.lineno, frm))
    return out


def test_every_tool_move_into_ready_names_where_it_comes_from_and_none_is_human_review():
    """No code path moves a PR from Human Review to Ready: each literal move into Ready names
    its source column (the guard in move_card checks it), and none is Human Review."""
    moves = _ready_moves()  # tangentswarm #381: no literal move into Ready is left (the place routes)
    assert any(getattr(n.func, 'attr', None) == 'move_card' for path in PKG.rglob('*.py')
               for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.Call)), 'the scan is broken'
    assert all(frm is not None for _, _, frm in moves), moves
    assert not any('HUMAN_REVIEW' in frm for _, _, frm in moves), moves


def test_a_routed_move_names_its_source_column_too():
    """The movers that pick the column by label (after_staging) pass frm as well."""
    calls = []
    for path in sorted(PKG.rglob('*.py')):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, 'attr', None) == 'move_card' and len(node.args) > 2:
                if ast.unparse(node.args[2]) == 'to':
                    calls.append((path.name, node.lineno,
                                  any(k.arg == 'frm' for k in node.keywords)))
    routed = [c for c in calls if c[0] in ('boardflow.py', 'promoted.py')]
    assert routed and all(ok for _, _, ok in routed), routed
