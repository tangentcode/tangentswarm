"""tangentswarm #647 (platform #996, methodology #398): an issue card moved into a pull-request
column goes back to Active (an open PR closes it) or Backlog at once, in the webhook delivery of
the move, not at the next hourly column sweep. MinBot answered a Needs Input question on the
closing issue and moved the issue card to In Progress; the sanity check filed an incident
before the sweep ran.

The state matrix: the board (Project 4, Project 6) x the column the card came into (every
column) x the card (open issue with an open PR, with no PR, with a cut-short PR list, a closed
issue, a PR). Then the interleaving and failure rows: a card that moved on before the read, a
delivery that comes twice, a launch in flight, a manager board, a dry run, a failed move, and
one number in two repos. No network: the board is a dict and the move is a fake."""
import pytest

from tangentswarm import board, closeanswer, colsweep
from tangentswarm import webhook as W

P4, P6 = board.DEFAULT, board.BOARDS[1]
PLAT, TS, METH = 'tangentcode/platform', 'tangentcode/tangentswarm', 'tangentcode/methodology'
ACTIVE, BACKLOG = board.ACTIVE, board.BACKLOG
NOT_MOVED = None


def _issue(b, repo, n, col, state='OPEN', prs=(), partial=False):
    return {'id': f'I-{repo}-{n}', 'fieldValueByName': {'name': col, 'optionId': b.option.get(col)},
            'content': {'__typename': 'Issue', 'number': n, 'state': state, 'stateReason': None,
                        'url': f'https://github.com/{repo}/issues/{n}', 'repository': {'nameWithOwner': repo},
                        'labels': {'nodes': []},
                        'closedByPullRequestsReferences': {'pageInfo': {'hasNextPage': partial}, 'nodes': [
                            {'number': p, 'state': s, 'merged': s == 'MERGED', 'baseRefName': 'main',
                             'repository': {'nameWithOwner': repo}} for p, s in prs]}}}


def _pr(b, repo, n, col):
    return {'id': f'P-{repo}-{n}', 'fieldValueByName': {'name': col, 'optionId': b.option.get(col)},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'merged': False,
                        'isDraft': True, 'baseRefName': 'main', 'url': f'https://github.com/{repo}/pull/{n}',
                        'repository': {'nameWithOwner': repo}}}


class World:
    """The board items by item id; the content node id of each item is 'N-' + item id."""

    def __init__(self, b, *items):
        self.b, self.items = b, {it['id']: it for it in items}
        self.moves, self.before_read, self.fail = [], None, None
        self.comments = []  # tangentswarm #987: the comments of each closed PR

    def gql(self, q, **v):
        if 'ProjectV2Item' in q:  # colsweep.ITEM_Q: the card read right before the move
            if self.before_read:
                self.before_read(self)
            return {'node': self.items.get(v['id'])}
        if 'node(id:' in q:  # Executor.pr_of
            it = self.items.get(v['id'][2:]) or {}
            c = it.get('content') or {}
            return {'node': {'__typename': c.get('__typename'), 'number': c.get('number'),
                             'repository': c.get('repository')}}
        if q == closeanswer.CLOSE_Q:  # tangentswarm #987: the answers on the closed PR
            return {'repository': {'pullRequest': {'comments': {'nodes': self.comments}}}}
        raise AssertionError(f'unexpected query {q[:60]}')

    def set_col(self, item, col):
        self.items[item]['fieldValueByName'] = {'name': col, 'optionId': self.b.option.get(col)}

    def move_card(self, g, item, col, sh=None, *, n, b=None, repo=None, kind='pr', frm=None, **kw):
        if self.fail:
            raise self.fail
        self.moves.append((repo, n, frm, col, kind))
        self.set_col(item, col)


def _payload(b, item, frm, to, content_type='Issue', sender='tangentcode-minbot[bot]'):
    return {'action': 'edited', 'sender': {'login': sender},
            'projects_v2_item': {'node_id': item, 'content_node_id': 'N-' + item,
                                 'project_node_id': b.id, 'content_type': content_type},
            'changes': {'field_value': {'field_node_id': b.status_field,
                                        'from': {'id': b.option.get(frm), 'name': frm},
                                        'to': {'id': b.option.get(to), 'name': to}}}}


def _ex(w, monkeypatch, held=lambda c: False, dry=False):
    monkeypatch.setattr(board, 'move_card', w.move_card)
    ex = W.Executor(g={'gql': w.gql}, dry=dry, sh=lambda argv: '')
    ex.held_launch = held
    return ex


def _run(w, ex, item, frm, to, content_type='Issue'):
    acts = [a for a in W.classify('projects_v2_item', _payload(w.b, item, frm, to, content_type), poke=False)
            if a.kind == 'issue_col']
    for a in acts:
        ex.run(a)
    return acts


# -- the matrix: the action exists only for an issue card that came into a PR column ----------

MOVES = [(b, to, kind) for b in (P4, P6) for to in board.COLUMNS for kind in ('Issue', 'PullRequest')]


@pytest.mark.parametrize('b, to, kind', MOVES,
                         ids=[f"project {b.number}-{to}-{k}" for b, to, k in MOVES])
def test_the_issue_col_action_is_made_for_an_issue_moved_into_a_pr_column(b, to, kind):
    frm = ACTIVE if to != ACTIVE else BACKLOG
    acts = [a for a in W.classify('projects_v2_item', _payload(b, 'I-x', frm, to, kind), poke=False)
            if a.kind == 'issue_col']
    want = kind == 'Issue' and to in colsweep.PR_FLOW_COLS
    assert bool(acts) == want
    if want:
        assert acts[0].args == dict(node='N-I-x', item='I-x', board=b.number, to=to)


def _cards(b, repo):
    return {
        'open issue, open PR': (lambda col: _issue(b, repo, 5, col, prs=[(6, 'OPEN')]), ACTIVE),
        'open issue, no PR': (lambda col: _issue(b, repo, 5, col), BACKLOG),
        'open issue, closed PR': (lambda col: _issue(b, repo, 5, col, prs=[(6, 'CLOSED')]), BACKLOG),
        'open issue, PR list cut short': (lambda col: _issue(b, repo, 5, col, prs=[(6, 'OPEN')], partial=True),
                                          NOT_MOVED),
        'closed issue': (lambda col: _issue(b, repo, 5, col, state='CLOSED'), NOT_MOVED),
    }


STATE_MATRIX = [(b, repo, col, card) for b, repo in ((P4, PLAT), (P6, TS), (P6, METH))
                for col in colsweep.PR_FLOW_COLS for card in _cards(b, repo)]


@pytest.mark.parametrize('b, repo, col, card', STATE_MATRIX,
                         ids=[f"project {b.number}-{r}-{c}-{k}" for b, r, c, k in STATE_MATRIX])
def test_an_issue_moved_into_a_pr_column_goes_back_in_the_same_delivery(monkeypatch, b, repo, col, card):
    make, want = _cards(b, repo)[card]
    node = make(col)
    w = World(b, node)
    ex = _ex(w, monkeypatch)
    assert _run(w, ex, node['id'], ACTIVE, col)
    assert ex.errors == []
    if want is NOT_MOVED:
        assert w.moves == []
    else:
        assert w.moves == [(repo, 5, col, want, 'issue')]
        assert w.items[node['id']]['fieldValueByName']['name'] == want


def test_a_pr_card_moved_into_in_progress_gets_no_issue_col_move(monkeypatch):
    node = _pr(P4, PLAT, 997, board.IN_PROGRESS)
    w = World(P4, node)
    ex = _ex(w, monkeypatch)
    assert _run(w, ex, node['id'], board.NEEDS_INPUT, board.IN_PROGRESS, 'PullRequest') == []
    # a (wrong) action on a PR card changes nothing either
    ex.run(W.Action('issue_col', 0, 'x', dict(node='N-' + node['id'], item=node['id'], board=P4.number)))
    assert w.moves == [] and 'not an issue of this board' in ' '.join(ex.done)


# -- the platform #996 incident, end to end through handle() ----------------------------------

def test_minbots_move_of_the_closing_issue_to_in_progress_is_undone_in_its_own_delivery(monkeypatch):
    """The answer on platform #996 (closed by PR #997) moved the issue card Active -> In
    Progress. The webhook of that move puts it back in Active at once: no hourly sweep wait,
    so the sanity check never sees it past its grace."""
    node = _issue(P4, PLAT, 996, board.IN_PROGRESS, prs=[(997, 'OPEN')])
    w = World(P4, node)
    ex = _ex(w, monkeypatch)
    acts = W.handle('projects_v2_item', _payload(P4, node['id'], ACTIVE, board.IN_PROGRESS), 'd-996', ex=ex)
    assert 'issue_col' in [a.kind for a in acts]
    assert w.moves == [(PLAT, 996, board.IN_PROGRESS, ACTIVE, 'issue')]
    assert any('moved tangentcode/platform#996 In Progress -> Active' in d for d in ex.done)


# -- interleaving rows (AGENTS.md classes 1 and 5) --------------------------------------------

def test_a_card_that_moved_on_before_the_read_is_not_moved(monkeypatch):
    node = _issue(P6, TS, 5, board.IN_PROGRESS, prs=[(6, 'OPEN')])
    w = World(P6, node)
    w.before_read = lambda w: w.set_col(node['id'], ACTIVE)  # Michal (or the sweep) fixed it first
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [] and any('the card is in Active' in d for d in ex.done)


def test_a_duplicate_or_late_delivery_moves_the_card_once(monkeypatch):
    node = _issue(P6, TS, 5, board.AUTO_REVIEW)
    w = World(P6, node)
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], ACTIVE, board.AUTO_REVIEW)
    _run(w, ex, node['id'], ACTIVE, board.AUTO_REVIEW)  # the same delivery again
    _run(w, ex, node['id'], BACKLOG, board.IN_PROGRESS)  # an older move, delivered late
    assert w.moves == [(TS, 5, board.AUTO_REVIEW, BACKLOG, 'issue')]


# -- failure and guard rows (AGENTS.md classes 3 and 4) ---------------------------------------

def test_a_failed_move_records_no_success_and_a_replay_moves_it(monkeypatch):
    node = _issue(P6, TS, 5, board.IN_PROGRESS, prs=[(6, 'OPEN')])
    w = World(P6, node)
    w.fail = RuntimeError('gh: 502')
    ex = _ex(w, monkeypatch)
    ex.wake = lambda *a, **k: None
    _run(w, ex, node['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [] and ex.errors and not any(d.startswith('moved') for d in ex.done)
    w.fail = None
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [(TS, 5, board.IN_PROGRESS, ACTIVE, 'issue')]


def test_the_same_number_in_two_repos_moves_only_the_card_that_moved(monkeypatch):
    ts = _issue(P6, TS, 5, board.IN_PROGRESS, prs=[(6, 'OPEN')])
    meth = _issue(P6, METH, 5, board.IN_PROGRESS)  # a valid stay is not this delivery's business
    w = World(P6, ts, meth)
    ex = _ex(w, monkeypatch)
    _run(w, ex, ts['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [(TS, 5, board.IN_PROGRESS, ACTIVE, 'issue')]
    assert w.items[meth['id']]['fieldValueByName']['name'] == board.IN_PROGRESS


def test_an_issue_with_a_launch_in_flight_is_left_alone(monkeypatch):
    node = _issue(P4, PLAT, 5, board.IN_PROGRESS)
    w = World(P4, node)
    ex = _ex(w, monkeypatch, held=lambda c: (c['repo'], c['n']) == (PLAT, 5))
    _run(w, ex, node['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [] and any('a launch is in flight' in d for d in ex.done)


def test_a_dry_run_moves_nothing(monkeypatch):
    node = _issue(P4, PLAT, 5, board.IN_PROGRESS)
    w = World(P4, node)
    ex = _ex(w, monkeypatch, dry=True)
    _run(w, ex, node['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [] and any('would move tangentcode/platform#5 In Progress -> Backlog' in d for d in ex.done)


def test_a_manager_board_is_left_to_its_manager_bot(monkeypatch):
    bm = board.Board(8, 'P8', 'SF8', P6.option, ['tangentcode/managed'], False, flow='manager')
    monkeypatch.setattr(board, 'BOARDS', board.BOARDS + [bm])
    node = _issue(bm, 'tangentcode/managed', 5, board.IN_PROGRESS)
    w = World(bm, node)
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [] and any('manager bot' in d for d in ex.done)


@pytest.mark.parametrize('kind', [None, 'DraftIssue'])
def test_a_move_with_no_issue_content_type_is_left_to_the_hourly_sweep(kind):
    p = _payload(P4, 'I-x', ACTIVE, board.IN_PROGRESS, kind)
    if kind is None:
        del p['projects_v2_item']['content_type']
    assert 'issue_col' not in [a.kind for a in W.classify('projects_v2_item', p, poke=False)]


@pytest.mark.parametrize('b, repo', [(P4, PLAT), (P6, TS)])
def test_an_issue_that_the_close_answer_keeps_open_goes_to_discuss(b, repo, monkeypatch):
    """tangentswarm #987: its last PR was closed "without merging, keep #5 open": never Backlog."""
    it = _issue(b, repo, 5, board.IN_PROGRESS, prs=[(7, 'CLOSED')])
    w = World(b, it)
    w.comments = [{'author': {'__typename': 'User', 'login': W.MICHAL}, 'createdAt': '2026-12-29T05:54:58Z',
                   'body': 'Answer: close #7 without merging. Keep #5 open.'}]
    _run(w, _ex(w, monkeypatch), it['id'], ACTIVE, board.IN_PROGRESS)
    assert w.moves == [(repo, 5, board.IN_PROGRESS, board.DISCUSS, 'issue')]
