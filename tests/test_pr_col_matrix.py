"""tangentswarm #700 (platform PR #1144, methodology #411): a pull request card moved into an
issue column (Inbox, Triage, Discuss, Backlog, Active) goes back to its PR column at once, in the
webhook delivery of the move, not at the next hourly column sweep. Draft PR #1144 was moved In
Progress -> Active; the webhook left the move alone as a decision, and the sanity check reported
it before the sweep moved it back.

The state matrix: the board (Project 4, Project 6) x the column the card came into (every
column) x the card (open draft PR, open ready PR, PR merged into the base branch, PR merged into
another branch, closed PR, an issue). Then the interleaving and failure rows: a card that moved on
before the read, a delivery that comes twice or late, a manager board, a dry run, a failed move,
and one number in two repos. No network: the board is a dict and the move is a fake."""
import pytest

from tangentswarm import board, colsweep
from tangentswarm import webhook as W

P4, P6 = board.DEFAULT, board.BOARDS[1]
PLAT, TS, METH = 'tangentcode/platform', 'tangentcode/tangentswarm', 'tangentcode/methodology'
ACTIVE, IN_PROGRESS, AUTO_REVIEW = board.ACTIVE, board.IN_PROGRESS, board.AUTO_REVIEW
NOT_MOVED = None


def _pr(b, repo, n, col, state='OPEN', draft=True, merged=False, base=None):
    base = base or b.base_for(repo)
    return {'id': f'P-{repo}-{n}', 'fieldValueByName': {'name': col, 'optionId': b.option.get(col)},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': state, 'merged': merged,
                        'isDraft': draft, 'baseRefName': base, 'url': f'https://github.com/{repo}/pull/{n}',
                        'repository': {'nameWithOwner': repo}}}


def _issue(b, repo, n, col):
    return {'id': f'I-{repo}-{n}', 'fieldValueByName': {'name': col, 'optionId': b.option.get(col)},
            'content': {'__typename': 'Issue', 'number': n, 'state': 'OPEN', 'stateReason': None,
                        'url': f'https://github.com/{repo}/issues/{n}', 'repository': {'nameWithOwner': repo},
                        'labels': {'nodes': []},
                        'closedByPullRequestsReferences': {'pageInfo': {'hasNextPage': False}, 'nodes': []}}}


class World:
    """The board items by item id; the content node id of each item is 'N-' + item id."""

    def __init__(self, b, *items):
        self.b, self.items = b, {it['id']: it for it in items}
        self.moves, self.before_read, self.fail = [], None, None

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
        raise AssertionError(f'unexpected query {q[:60]}')

    def set_col(self, item, col):
        self.items[item]['fieldValueByName'] = {'name': col, 'optionId': self.b.option.get(col)}

    def move_card(self, g, item, col, sh=None, *, n, b=None, repo=None, kind='pr', frm=None, **kw):
        if self.fail:
            raise self.fail
        self.moves.append((repo, n, frm, col, kind))
        self.set_col(item, col)


def _payload(b, item, frm, to, content_type='PullRequest', sender='tangentstorm'):
    return {'action': 'edited', 'sender': {'login': sender},
            'projects_v2_item': {'node_id': item, 'content_node_id': 'N-' + item,
                                 'project_node_id': b.id, 'content_type': content_type},
            'changes': {'field_value': {'field_node_id': b.status_field,
                                        'from': {'id': b.option.get(frm), 'name': frm},
                                        'to': {'id': b.option.get(to), 'name': to}}}}


def _ex(w, monkeypatch, dry=False):
    monkeypatch.setattr(board, 'move_card', w.move_card)
    return W.Executor(g={'gql': w.gql}, dry=dry, sh=lambda argv: '')


def _run(w, ex, item, frm, to, content_type='PullRequest'):
    acts = [a for a in W.classify('projects_v2_item', _payload(w.b, item, frm, to, content_type), poke=False)
            if a.kind == 'pr_col']
    for a in acts:
        ex.run(a)
    return acts


# -- the matrix: the action exists only for a PR card that came into an issue column ----------

MOVES = [(b, to, kind, who) for b in (P4, P6) for to in board.COLUMNS for kind in ('Issue', 'PullRequest')
         for who in ('tangentstorm', 'tangentcode-minbot[bot]')]


@pytest.mark.parametrize('b, to, kind, who', MOVES,
                         ids=[f"project {b.number}-{to}-{k}-{w}" for b, to, k, w in MOVES])
def test_the_pr_col_action_is_made_for_a_pr_moved_into_an_issue_column(b, to, kind, who):
    frm = IN_PROGRESS if to != IN_PROGRESS else AUTO_REVIEW
    acts = [a for a in W.classify('projects_v2_item', _payload(b, 'P-x', frm, to, kind, who), poke=False)
            if a.kind == 'pr_col']
    want = kind == 'PullRequest' and to in colsweep.ISSUE_COLS
    assert bool(acts) == want
    if want:
        assert acts[0].args == dict(node='N-P-x', item='P-x', board=b.number, to=to)


def _cards(b, repo):
    return {
        'open draft PR': (lambda col: _pr(b, repo, 5, col), IN_PROGRESS),
        'open ready PR': (lambda col: _pr(b, repo, 5, col, draft=False), AUTO_REVIEW),
        'PR merged into the base branch': (lambda col: _pr(b, repo, 5, col, state='MERGED', draft=False,
                                                           merged=True), board.DONE),
        'PR merged into another branch': (lambda col: _pr(b, repo, 5, col, state='MERGED', draft=False,
                                                          merged=True, base='side'), IN_PROGRESS),
        'closed PR': (lambda col: _pr(b, repo, 5, col, state='CLOSED', draft=False), board.CANCELED),
    }


STATE_MATRIX = [(b, repo, col, card) for b, repo in ((P4, PLAT), (P6, TS), (P6, METH))
                for col in colsweep.ISSUE_COLS for card in _cards(b, repo)]


@pytest.mark.parametrize('b, repo, col, card', STATE_MATRIX,
                         ids=[f"project {b.number}-{r}-{c}-{k}" for b, r, c, k in STATE_MATRIX])
def test_a_pr_moved_into_an_issue_column_goes_back_in_the_same_delivery(monkeypatch, b, repo, col, card):
    make, want = _cards(b, repo)[card]
    node = make(col)
    w = World(b, node)
    ex = _ex(w, monkeypatch)
    frm = IN_PROGRESS if want != IN_PROGRESS else AUTO_REVIEW
    assert _run(w, ex, node['id'], frm, col)
    assert ex.errors == []
    assert w.moves == [(repo, 5, col, want, 'pr')]
    assert w.items[node['id']]['fieldValueByName']['name'] == want


def test_an_issue_card_moved_into_active_gets_no_pr_col_move(monkeypatch):
    node = _issue(P4, PLAT, 1139, ACTIVE)
    w = World(P4, node)
    ex = _ex(w, monkeypatch)
    assert _run(w, ex, node['id'], board.BACKLOG, ACTIVE, 'Issue') == []
    # a (wrong) action on an issue card changes nothing either
    ex.run(W.Action('pr_col', 0, 'x', dict(node='N-' + node['id'], item=node['id'], board=P4.number)))
    assert w.moves == [] and 'not a PR of this board' in ' '.join(ex.done)


# -- the platform PR #1144 incident, end to end through handle() ------------------------------

@pytest.mark.parametrize('b, repo', [(P4, PLAT), (P6, TS)])
def test_a_draft_pr_moved_in_progress_to_active_goes_back_in_its_own_delivery(monkeypatch, b, repo):
    """Draft PR #1144 was moved In Progress -> Active (a move the webhook took as his decision).
    The webhook of that move puts it back in In Progress at once: no hourly sweep wait, so the
    sanity check never sees it in an issue column."""
    node = _pr(b, repo, 1144, ACTIVE)
    w = World(b, node)
    ex = _ex(w, monkeypatch)
    ex.park_queue = lambda *a, **k: None  # Project 6: the park of the move out of In Progress
    acts = W.handle('projects_v2_item', _payload(b, node['id'], IN_PROGRESS, ACTIVE), 'd-1144', ex=ex)
    assert 'pr_col' in [a.kind for a in acts]
    assert w.moves == [(repo, 1144, ACTIVE, IN_PROGRESS, 'pr')]
    assert any(f'moved {repo}#1144 Active -> In Progress' in d for d in ex.done)


# -- interleaving rows (AGENTS.md classes 1 and 5) --------------------------------------------

def test_a_card_that_moved_on_before_the_read_is_not_moved(monkeypatch):
    node = _pr(P6, TS, 5, ACTIVE)
    w = World(P6, node)
    w.before_read = lambda w: w.set_col(node['id'], IN_PROGRESS)  # Michal (or the sweep) fixed it first
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [] and any('the card is in In Progress' in d for d in ex.done)


def test_a_duplicate_or_late_delivery_moves_the_card_once(monkeypatch):
    node = _pr(P6, TS, 5, ACTIVE)
    w = World(P6, node)
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)  # the same delivery again
    _run(w, ex, node['id'], IN_PROGRESS, board.BACKLOG)  # an older move, delivered late
    assert w.moves == [(TS, 5, ACTIVE, IN_PROGRESS, 'pr')]


def test_a_pr_that_became_ready_before_the_read_goes_to_auto_review(monkeypatch):
    node = _pr(P6, TS, 5, ACTIVE)
    w = World(P6, node)
    w.before_read = lambda w: w.items[node['id']]['content'].update(isDraft=False)
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [(TS, 5, ACTIVE, AUTO_REVIEW, 'pr')]


# -- failure and guard rows (AGENTS.md classes 3 and 4) ---------------------------------------

def test_a_failed_move_records_no_success_and_a_replay_moves_it(monkeypatch):
    node = _pr(P6, TS, 5, ACTIVE)
    w = World(P6, node)
    w.fail = RuntimeError('gh: 502')
    ex = _ex(w, monkeypatch)
    ex.wake = lambda *a, **k: None
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [] and ex.errors and not any(d.startswith('moved') for d in ex.done)
    w.fail = None
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [(TS, 5, ACTIVE, IN_PROGRESS, 'pr')]


def test_the_same_number_in_two_repos_moves_only_the_card_that_moved(monkeypatch):
    ts = _pr(P6, TS, 5, ACTIVE)
    meth = _pr(P6, METH, 5, ACTIVE)  # also misplaced, but not this delivery's business
    w = World(P6, ts, meth)
    ex = _ex(w, monkeypatch)
    _run(w, ex, ts['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [(TS, 5, ACTIVE, IN_PROGRESS, 'pr')]
    assert w.items[meth['id']]['fieldValueByName']['name'] == ACTIVE


def test_a_dry_run_moves_nothing(monkeypatch):
    node = _pr(P4, PLAT, 5, ACTIVE)
    w = World(P4, node)
    ex = _ex(w, monkeypatch, dry=True)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [] and any('would move tangentcode/platform#5 Active -> In Progress' in d for d in ex.done)


def test_a_manager_board_is_left_to_its_manager_bot(monkeypatch):
    bm = board.Board(8, 'P8', 'SF8', P6.option, ['tangentcode/managed'], False, flow='manager')
    monkeypatch.setattr(board, 'BOARDS', board.BOARDS + [bm])
    node = _pr(bm, 'tangentcode/managed', 5, ACTIVE)
    w = World(bm, node)
    ex = _ex(w, monkeypatch)
    _run(w, ex, node['id'], IN_PROGRESS, ACTIVE)
    assert w.moves == [] and any('manager bot' in d for d in ex.done)


@pytest.mark.parametrize('kind', [None, 'DraftIssue'])
def test_a_move_with_no_pr_content_type_is_left_to_the_hourly_sweep(kind):
    p = _payload(P4, 'P-x', IN_PROGRESS, ACTIVE, kind)
    if kind is None:
        del p['projects_v2_item']['content_type']
    assert 'pr_col' not in [a.kind for a in W.classify('projects_v2_item', p, poke=False)]
