"""The state matrix of the column sweep (tangentswarm #265; the #243 rule: watchdog.py changed).
One row per reachable cell: the card (kind, state, closing PRs, merge base) x every board
column, then the board axis (Project 4 with staging, Project 6, a manager board) and the
"the card changed between the read and the action" axis. The expected outcome of each row is
written out from the issue text, not computed by colsweep. No network."""
import boardfake
import pytest

from tangentswarm import board, boardcache, colsweep, promoted as P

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


# -- the empty Status axis (tangentswarm #1018) --------------------------------------------

@pytest.mark.parametrize('b, triage', [(B, TRIAGE), (B4, TRIAGE), (BM, None)],
                         ids=['project 6', 'project 4', 'manager'])
@pytest.mark.parametrize('card', CARDS)
@pytest.mark.parametrize('path', ['sweep', 'sync'])
def test_a_card_with_an_empty_status(path, card, b, triage, tmp_path):
    """Only an open issue goes to Triage, from the sweep and from a board sync."""
    f = Fake([CARDS[card](None)], b=b)

    def once():
        if path == 'sweep':
            return f.run(tmp=tmp_path / 'lock')
        return colsweep.repair_empty(f.gql, list(f.nodes), b, held=lambda c: False, move=f.move,
                                     record=lambda text, c: f.records.append(text), lock=tmp_path / 'lock')
    once()
    assert _outcome(f) == (triage if card.startswith('issue open') else None)
    f.moves.clear()
    once()  # the same sync or sweep again moves nothing
    assert f.moves == []


@pytest.mark.parametrize('col', board.COLUMNS)
def test_a_sync_repair_never_moves_a_card_that_has_a_status_by_now(col, tmp_path):
    """The board read showed an empty Status; the card has one when it is read again."""
    f = Fake([issue(1, col)])
    assert colsweep.repair_empty(f.gql, list(f.nodes), B, held=lambda c: False, move=f.move,
                                 lock=tmp_path / 'lock') == [] and f.moves == []


def _platform(n, col, kind='Issue'):
    node = (issue if kind == 'Issue' else pr)(n, None, repo=boardcache.REPO)
    if col:
        node['fieldValueByName'] = {'name': col, 'optionId': board.OPTION[col]}
    return node


@pytest.fixture
def daemon(monkeypatch):
    """(promoter, nodes, moves): swarm-promoted on a fake Project 4."""
    nodes, moves = {}, []

    def gql(q, **v):
        return {'node': nodes.get(v['id'])} if 'node(id:' in q else boardfake.answer(list(nodes.values()))

    def move(g, item, col, sh=None, **kw):
        moves.append((kw['n'], kw['frm'], col, kw['no_status']))
        nodes[item]['fieldValueByName'] = {'name': col, 'optionId': board.OPTION[col]}
        boardcache.moved(item, col)
    monkeypatch.setattr(board, 'move_card', move)
    monkeypatch.setattr(colsweep, 'hold_test', lambda now=None: lambda c: False)
    return P.Promoter(g={'gql': gql}), nodes, moves


@pytest.mark.parametrize('col', [None, *board.COLUMNS])
def test_the_daemons_board_sync_gives_only_an_empty_status_a_column(col, daemon):
    p, nodes, moves = daemon
    for node in (_platform(1505, col), _platform(1600, None, 'PullRequest')):
        nodes[node['id']] = node
    p.resync()
    p.resync()
    assert moves == ([(1505, None, TRIAGE, True)] if col is None else [])


def test_a_dry_daemon_moves_nothing(daemon):
    p, nodes, moves = daemon
    node = _platform(1505, None)
    nodes[node['id']], p.dry = node, True
    p.resync()
    assert moves == []


def test_a_failed_move_is_tried_again_after_the_next_board_read_only(daemon, monkeypatch):
    p, nodes, moves = daemon
    node = _platform(1505, None)
    nodes[node['id']] = node
    good, tries = board.move_card, []

    def bad(*a, **kw):
        tries.append(1)
        raise RuntimeError('boom')
    monkeypatch.setattr(board, 'move_card', bad)
    p.resync()
    p.resync()
    assert len(tries) == 1 and moves == []
    monkeypatch.setattr(board, 'move_card', good)
    boardcache.invalidate()
    p.resync()
    assert moves == [(1505, None, TRIAGE, True)]


def test_a_sync_during_a_sweep_waits_for_the_next_check(daemon):
    """The daemon loop never blocks on the sweep, and it does not count the read as done."""
    p, nodes, moves = daemon
    node = _platform(1505, None)
    nodes[node['id']] = node
    with colsweep._locked():
        p.resync()
    assert moves == []
    p.resync()
    assert moves == [(1505, None, TRIAGE, True)]
