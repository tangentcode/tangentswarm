"""The state matrix of the column sweep (tangentswarm #265; the #243 rule: watchdog.py changed).
One row per reachable cell: the card (kind, state, closing PRs, merge base) x every board
column, then the board axis (Project 4 with staging, Project 6, a manager board) and the
"the card changed between the read and the action" axis. The expected outcome of each row is
written out from the issue text, not computed by colsweep. No network."""
import pytest

from tangentswarm import board, colsweep

from test_colsweep import B, TS, Fake, issue, pr

(INBOX, TRIAGE, DISCUSS, BACKLOG, ACTIVE, IP, AR, PM, MQ, NI, READY, STAGING, HR, DONE, CANCELED,
 BLOCKED) = board.COLUMNS  # MQ: Merge Queue (tangentswarm #741); PM: Pre-Merge (#795)
STAY = None
CLOSE = 'close'
SKIP = 'skip'

# the cards: name -> node maker (column -> project item node)
CARDS = {
    'issue open, no PR': lambda col: issue(1, col),
    'issue open, open PR': lambda col: issue(1, col, prs=[(2, 'OPEN')]),
    'issue open, PR merged into main': lambda col: issue(1, col, prs=[(2, 'MERGED')]),
    'issue open, PR merged into feature': lambda col: issue(1, col, prs=[(2, 'MERGED', 'feature')]),
    'issue open, PR list cut short': lambda col: issue(1, col, prs=[(2, 'CLOSED')], partial=True),
    'issue open, blocked label': lambda col: _labeled(issue(1, col), 'blocked'),  # tangentswarm #432
    'issue closed completed': lambda col: issue(1, col, state='CLOSED', reason='COMPLETED'),
    'issue closed not planned': lambda col: issue(1, col, state='CLOSED', reason='NOT_PLANNED'),
    'pr draft': lambda col: pr(1, col, draft=True),
    'pr ready': lambda col: pr(1, col),
    'pr merged into main': lambda col: pr(1, col, state='MERGED'),
    'pr merged into feature': lambda col: pr(1, col, state='MERGED', base='feature'),
    'pr closed': lambda col: pr(1, col, state='CLOSED'),
}


def _labeled(node, *names):
    node['content']['labels'] = {'nodes': [{'name': x} for x in names]}
    return node


def _row(issue_cols, pr_cols, needs_input, done, canceled, blocked):
    """{column: outcome} from the outcome in each column group."""
    out = {c: issue_cols for c in (INBOX, TRIAGE, DISCUSS, BACKLOG, ACTIVE)}
    out.update({c: pr_cols for c in (IP, AR, PM, MQ, READY, STAGING, HR)})
    out.update({NI: needs_input, DONE: done, CANCELED: canceled, BLOCKED: blocked})
    return out


# card -> {column: outcome}: a column to move to, CLOSE (the issue is closed, the card stays),
# SKIP (a line for a person, no action) or STAY (valid: nothing)
EXPECT = {
    # tangentswarm #753: an open issue in Canceled stays (canceled on purpose, left open)
    'issue open, no PR': _row(STAY, BACKLOG, STAY, BACKLOG, STAY, TRIAGE),
    'issue open, open PR': _row(STAY, ACTIVE, STAY, ACTIVE, STAY, TRIAGE),
    'issue open, PR merged into main': _row(STAY, BACKLOG, STAY, CLOSE, STAY, TRIAGE),
    'issue open, PR merged into feature': _row(STAY, BACKLOG, STAY, SKIP, STAY, TRIAGE),
    'issue open, PR list cut short': _row(STAY, SKIP, STAY, SKIP, STAY, TRIAGE),
    'issue open, blocked label': _row(STAY, BACKLOG, STAY, BACKLOG, STAY, STAY),  # #432: it waits in Blocked
    'issue closed completed': _row(DONE, DONE, STAY, STAY, DONE, DONE),
    'issue closed not planned': _row(CANCELED, CANCELED, STAY, STAY, STAY, CANCELED),
    'pr draft': _row(IP, STAY, STAY, STAY, STAY, STAY),
    'pr ready': _row(AR, STAY, STAY, STAY, STAY, STAY),
    'pr merged into main': _row(DONE, STAY, STAY, STAY, STAY, STAY),
    'pr merged into feature': _row(IP, STAY, STAY, STAY, STAY, STAY),
    'pr closed': _row(CANCELED, STAY, STAY, STAY, STAY, STAY),
}
STATE_MATRIX = [(card, col, EXPECT[card][col]) for card in CARDS for col in board.COLUMNS]


def test_the_matrix_covers_every_card_and_every_column():
    assert len(STATE_MATRIX) == len(CARDS) * len(board.COLUMNS)
    assert set(EXPECT) == set(CARDS) and all(set(v) == set(board.COLUMNS) for v in EXPECT.values())


def _outcome(f):
    if f.closed:
        return CLOSE
    if f.moves:
        (_, _, _, to), = f.moves
        return to
    return None


@pytest.mark.parametrize('card, col, want', STATE_MATRIX, ids=[f"{c}|{col}" for c, col, _ in STATE_MATRIX])
def test_each_cell_of_the_state_matrix(card, col, want, tmp_path):
    f = Fake([CARDS[card](col)])
    lines = f.run(tmp=tmp_path / 'lock')
    if want == SKIP:
        assert _outcome(f) is None and 'a person looks' in lines[0]
        return
    assert _outcome(f) == want
    if want is not STAY:  # a later sweep leaves the card where it now is
        f.moves.clear()
        f.closed.clear()
        f.run(tmp=tmp_path / 'lock')
        assert _outcome(f) is None


# -- the board axis ------------------------------------------------------------------------

B4 = board.Board(4, 'P4', 'SF', B.option, [TS], True)  # with staging, as Project 4
BM = board.Board(8, 'P8', 'SF', B.option, [TS], False, flow='manager')


@pytest.mark.parametrize('b, want', [(B, TRIAGE), (B4, TRIAGE), (BM, None)], ids=['project 6', 'project 4', 'manager'])
def test_the_board_axis(b, want, tmp_path):
    f = Fake([issue(161, BLOCKED)], b=b)
    f.run(tmp=tmp_path / 'lock')
    assert _outcome(f) == want


# -- the changed-between-read-and-action axis ----------------------------------------------

@pytest.mark.parametrize('node, change', [
    (lambda: issue(161, BLOCKED), lambda fk: fk.set_col(f'I-{TS}-161', BACKLOG)),            # Michal moved it
    (lambda: issue(161, BLOCKED), lambda fk: fk.nodes.pop(f'I-{TS}-161')),                   # off the board
    (lambda: issue(450, BLOCKED), lambda fk: fk.set_col(f'I-{TS}-450', CANCELED)),           # canceled, left open (#753)
    (lambda: issue(353, DONE, prs=[(4, 'MERGED')]),                                         # closed by someone
     lambda fk: fk.nodes[f'I-{TS}-353']['content'].update(state='CLOSED', stateReason='COMPLETED')),
    (lambda: pr(704, DISCUSS, draft=True),                                                  # marked ready
     lambda fk: fk.nodes[f'P-{TS}-704']['content'].update(isDraft=False)),
    (lambda: issue(5, IP), lambda fk: fk.nodes[f'I-{TS}-5']['content'][                      # a PR opened
        'closedByPullRequestsReferences']['nodes'].append(
        {'number': 9, 'state': 'OPEN', 'merged': False, 'baseRefName': 'main', 'repository': {'nameWithOwner': TS}})),
], ids=['moved', 'gone', 'canceled', 'closed', 'marked ready', 'pr opened'])
def test_a_card_that_changed_after_the_read_is_left_for_the_next_pass(node, change, tmp_path):
    f = Fake([node()])
    f.before_reread = change
    lines = f.run(tmp=tmp_path / 'lock')
    assert _outcome(f) is None and f.records == [] and 'changed since the read' in lines[0]
