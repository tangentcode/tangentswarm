"""State matrix of tangentswarm #412 (platform #758, matrix rule #243): hr-gate row 5 in the
MinBot check. Linux mna and rs are skipped without the `run-ci` label, so row 5 failed in
Auto Review, apply_pass never ran, and note_waiting never recorded the head for the Staging
place. Now a row 5 that fails only for skipped or absent Linux runs does not hold an Auto
Review PR: it waits for the place, whose step 1 runs the Linux tests on the exact head and
whose gate runs row 5 again. A Ready PR (through the place already) still fails on it.

Axes:
  - row 5 on the head: green, every Linux job skipped, one skipped (the other n/a), no Linux
    check, missing after the CI PR merged, red, red and skipped, running, cancelled,
    skipped with other GitHub failures;
  - the column of the PR: Auto Review (minbot_pass), Ready (minbot_ready);
  - another hr-gate row (3, Codex) green or red, so a skip never hides another failure;
  - Staging: empty or held by another PR (the wait record does not depend on it).
Project 4 only: advance.REPO is the platform repo. Project 6 has no staging site and no
Merging place, so the MinBot step does not run there. No feature flag: the place is the only
Staging behavior (tangentswarm #381).
"""

import pytest

from tangentswarm import advance as A, board, stagingplace
from pairwise import each, pairs
from test_advance import GOOD_ROWS, H, codex_pr, one

ROW5 = {
    'green': (True, '2 Linux GitHub check(s) SUCCESS', True),
    'all skipped': (False, 'Linux GitHub Linux rs tests=skipped, Linux mna tests=skipped', True),
    'one skipped': (False, 'Linux GitHub Linux mna tests=SKIPPED', True),
    'no checks': (False, 'no Linux GitHub checks on this exact head', True),
    'missing after CI PR': (False, 'CI PR merged: missing Linux mna/rs checks on this exact head', True),
    'red': (False, 'Linux GitHub Linux rs tests=failure', False),
    'red and skipped': (False, 'Linux GitHub Linux rs tests=failure, Linux mna tests=skipped', False),
    'running': (False, 'Linux GitHub Linux rs tests=in_progress', False),
    'cancelled': (False, 'Linux GitHub Linux mna tests=cancelled', False),
    'skipped, other failures': (False, 'Linux GitHub Linux mna tests=skipped; other GitHub failures: [x]', False),
}
COLUMN = ('Auto Review', 'Ready')
CODEX_ROW = ('green', 'red')
STAGING = ('empty', 'held')

STATE_MATRIX = ([(row5, column, 'green', staging) for row5, column, staging in pairs(ROW5, COLUMN, STAGING)]
                + each(ROW5, COLUMN, ['red'], STAGING))  # a red Codex row fails each check


@pytest.fixture
def events(monkeypatch):
    """minbot_one writes an event row: keep it in memory."""
    from tangentswarm import eventdb
    rows = []
    monkeypatch.setattr(eventdb, 'log_event', lambda event, **k: rows.append(dict(k, event=event)))
    return rows


def rows_for(row5, codex):
    ok, why, _ = ROW5[row5]
    out = []
    for r in GOOD_ROWS:
        if r[0].startswith('5 '):
            r = ('5 CI green (Linux)', ok, why)
        elif r[0].startswith('3 ') and codex == 'red':
            r = ('3 Codex clean on head', False, 'open finding')
        out.append(r)
    return out


@pytest.mark.parametrize('row5,column,codex,staging', STATE_MATRIX)
def test_row5_in_the_minbot_check(monkeypatch, events, row5, column, codex, staging):
    col = board.AUTO_REVIEW if column == 'Auto Review' else board.READY
    cols = {col: [dict(number=7, head=H, item='I7')],
            board.STAGING: [dict(number=5, head='5' * 40, item='I5')] if staging == 'held' else []}
    g, out, calls, queued = one(cols, {7: codex_pr()}, monkeypatch, rows=rows_for(row5, codex))
    ok5, why5, left = ROW5[row5]
    passes = codex == 'green' and (ok5 or (left and column == 'Auto Review'))
    assert g.moves == [] and calls == []
    waiting = stagingplace.waiting_on(7, H) is not None
    if column == 'Auto Review':
        assert waiting == passes
        assert A.load_failed().get('7') is None if passes else A.load_failed().get('7') is not None
    else:
        assert not waiting
        assert (queued == [1]) == passes
    if not passes and not ok5 and not (left and column == 'Auto Review'):
        assert '5 Linux CI: ' in '\n'.join(out)
    if not ok5 and left and column == 'Auto Review':
        assert any(line.endswith('the Merging place runs them') for line in out)


@pytest.mark.parametrize('why', [ROW5[k][1] for k in ROW5 if not ROW5[k][0]])
def test_linux_left_to_place(why):
    left = next(v[2] for v in ROW5.values() if v[1] == why)
    assert A.linux_left_to_place(why) is left


@pytest.mark.parametrize('why', ['', None, 'Linux GitHub odd', 'Linux GitHub a=skipped, b',
                                 'CI PR merged: missing Linux rs checks on this exact head; more'])
def test_linux_left_to_place_refuses_text_it_cannot_read(why):
    assert A.linux_left_to_place(why) is False
