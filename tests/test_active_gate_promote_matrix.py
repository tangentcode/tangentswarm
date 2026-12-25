"""bin/active-gate --promote-missing: issues in Inbox, Triage and Discuss (tangentswarm #612).

An open issue in Inbox, Triage, Discuss or Backlog with an open linked PR in a flow column
goes to Active. The exceptions stay: work2 issues, Deferred-only PRs, and a
human-review issue in Triage (board.triage_hold, tangentswarm #220). No network: the fixture
of test_active_gate stubs every GitHub read and write.
"""
import pytest

from tangentswarm import board as tsboard
from test_active_gate import board, issue, load_gate


@pytest.fixture
def gate(tmp_path, monkeypatch):
    return load_gate(tmp_path, monkeypatch)


ASSIGNED = {'Active', 'In Progress', 'Auto Review', 'Needs Input', 'Ready', 'Pending',
            'Human Review', 'Final Review', 'Done'}


class ColLabels:
    """tangentswarm.labels with the real card rule: assigned only when the card is in Active
    or a later column. An issue in Inbox, Triage, Discuss or Backlog is not assigned."""

    def assigned_by_card(self, items):
        for it in (items or {}).get('nodes') or []:
            col = (it.get('fieldValueByName') or {}).get('name')
            return col in ASSIGNED, f'card in {col}'
        return False, 'no card'


ISSUE = 450   # platform #450 (in Discuss, PR #704 in In Progress)
PR = 704

# (issue column, PR column or None, issue labels, moved to Active)
STATE_MATRIX = [
    # the bug: each column before Active with a flow PR
    ('Inbox', 'In Progress', (), True),
    ('Triage', 'In Progress', (), True),
    ('Discuss', 'In Progress', (), True),
    ('Backlog', 'In Progress', (), True),
    # each flow column of the PR, from Discuss
    ('Discuss', 'Auto Review', (), True),
    ('Discuss', 'Needs Input', (), True),
    ('Discuss', 'Pending', (), True),
    ('Discuss', 'Human Review', (), True),
    # a PR not in a flow column does not count
    ('Discuss', 'Ready', (), False),
    ('Discuss', 'Deferred', (), False),
    ('Triage', 'Deferred', (), False),
    ('Inbox', 'Done', (), False),
    # no linked PR
    ('Inbox', None, (), False),
    ('Triage', None, (), False),
    ('Discuss', None, (), False),
    # work2 stays in Inbox, from every column before Active
    ('Inbox', 'In Progress', ('work2',), False),
    ('Triage', 'In Progress', ('work2',), False),
    ('Discuss', 'In Progress', ('work2',), False),
    ('Backlog', 'In Progress', ('work2',), False),
    # the Triage hold: a human-review issue in Triage waits for Michal
    ('Triage', 'In Progress', ('human-review',), False),
    ('Triage', 'Human Review', ('Human-Review',), False),
    # the hold is for Triage only
    ('Discuss', 'In Progress', ('human-review',), True),
    ('Inbox', 'In Progress', ('human-review',), True),
    ('Backlog', 'Auto Review', ('human-review',), True),
    # an issue already in Active stays; one in Done is not a candidate
    ('Active', 'In Progress', (), False),
    ('Done', 'In Progress', (), False),
]


@pytest.mark.parametrize('col,pr_col,labels,moved', STATE_MATRIX)
def test_promote_missing_matrix(gate, col, pr_col, labels, moved):
    gate._labels = lambda: ColLabels()
    prs = [PR] if pr_col else []
    board(gate, {ISSUE: (col, issue(ISSUE, col=col, prs=prs, labels=labels))},
          {PR: pr_col} if pr_col else {})
    assert gate.main(['--promote-missing']) == 0
    assert gate.moves == ([(f'ITEM{ISSUE}', 'Active')] if moved else [])


@pytest.mark.parametrize('num', [21, 110, 344])
@pytest.mark.parametrize('col', ['Inbox', 'Triage', 'Discuss', 'Backlog'])
def test_no_number_and_no_label_parks_an_issue_before_active(gate, col, num):
    """tangentswarm #870, #873: the old parked numbers and the label `parked` hold nothing."""
    gate._labels = lambda: ColLabels()
    board(gate, {num: (col, issue(num, col=col, prs=[PR], labels=('parked',)))}, {PR: 'In Progress'})
    gate.main(['--promote-missing'])
    assert gate.moves == [(f'ITEM{num}', 'Active')]


@pytest.mark.parametrize('col', ['Inbox', 'Triage', 'Discuss'])
def test_closed_issue_in_a_pre_active_column_is_not_promoted(gate, col):
    gate._labels = lambda: ColLabels()
    board(gate, {ISSUE: (col, issue(ISSUE, col=col, prs=[PR], state='CLOSED'))}, {PR: 'In Progress'})
    gate.items[0]['content']['state'] = 'CLOSED'
    gate.main(['--promote-missing'])
    assert gate.moves == []


def test_hold_uses_the_fresh_card_column(gate, capsys):
    """Class 1: the board read says Discuss, but the card moved to Triage before the issue
    read. The fresh column decides: a human-review issue now in Triage is held."""
    gate._labels = lambda: ColLabels()
    board(gate, {ISSUE: ('Discuss', issue(ISSUE, col='Triage', prs=[PR], labels=('human-review',)))},
          {PR: 'In Progress'})
    gate.main(['--promote-missing'])
    assert gate.moves == []
    assert 'held  card=Triage' in capsys.readouterr().out


def test_promote_twice_moves_once(gate):
    """Class 5: a second pass after the move sees the issue in Active and does not move it again."""
    gate._labels = lambda: ColLabels()
    board(gate, {ISSUE: ('Discuss', issue(ISSUE, col='Discuss', prs=[PR]))}, {PR: 'In Progress'})
    gate.main(['--promote-missing'])
    assert gate.moves == [(f'ITEM{ISSUE}', 'Active')]
    board(gate, {ISSUE: ('Active', issue(ISSUE, col='Active', prs=[PR]))}, {PR: 'In Progress'})
    gate.moves.clear()
    gate.main(['--promote-missing'])
    assert gate.moves == []


@pytest.mark.parametrize('col', ['Inbox', 'Triage', 'Discuss', 'Backlog', 'Active'])
@pytest.mark.parametrize('labels', [(), ('human-review',), ('Human-Review', 'bug')])
def test_triage_held_agrees_with_board_triage_hold(gate, col, labels):
    """The gate's hold is the rule of board.triage_hold for a move by the swarm (actor None)."""
    lower = {l.lower() for l in labels}
    want = tsboard.triage_hold(dict(kind='issue', col=col, labels=list(labels), number=ISSUE),
                               tsboard.ACTIVE) is not None
    assert (gate.triage_held(ISSUE, col, lower) is not None) == want


@pytest.mark.parametrize('col,moved', [('Triage', False), ('Discuss', True), ('Inbox', True)])
def test_no_board_module_keeps_a_triage_issue(gate, capsys, col, moved):
    """When tangentswarm.board cannot load, the hold may apply: a Triage issue stays. Other
    columns are not held, so they still move."""
    gate._labels = lambda: ColLabels()
    gate._board = lambda: None
    board(gate, {ISSUE: (col, issue(ISSUE, col=col, prs=[PR]))}, {PR: 'In Progress'})
    gate.main(['--promote-missing'])
    assert gate.moves == ([(f'ITEM{ISSUE}', 'Active')] if moved else [])
    if not moved:
        assert 'board not loaded' in capsys.readouterr().out


@pytest.mark.parametrize('col', ['Inbox', 'Triage', 'Discuss', 'Backlog'])
@pytest.mark.parametrize('pr_col,moved', [(None, False), ('Ready', False), ('Deferred', False),
                                          ('In Progress', True)])
def test_open_sub_issue_alone_does_not_promote(gate, col, pr_col, moved):
    """Codex on PR #615: an open sub-issue is not a flow PR. An issue before Active with an open
    sub-issue moves only when it also has an open linked PR in a flow column."""
    gate._labels = lambda: ColLabels()
    prs = [PR] if pr_col else []
    board(gate, {ISSUE: (col, issue(ISSUE, col=col, prs=prs, subs=[(500, 'OPEN')]))},
          {PR: pr_col} if pr_col else {})
    gate.main(['--promote-missing'])
    assert gate.moves == ([(f'ITEM{ISSUE}', 'Active')] if moved else [])


def test_open_sub_issue_still_counts_for_an_assigned_issue(gate):
    """An issue the swarm already has (card in In Progress) with only an open sub-issue still
    goes to Active, as before."""
    gate._labels = lambda: ColLabels()
    board(gate, {ISSUE: ('In Progress', issue(ISSUE, col='In Progress', subs=[(500, 'OPEN')]))}, {})
    gate.main(['--promote-missing'])
    assert gate.moves == [(f'ITEM{ISSUE}', 'Active')]
