"""bin/active-gate: the Active sweep and --promote-missing, with no network (tangentswarm #140).

Every GitHub read and write is a stub: project_items, fetch_issue, move and add_to_project
are replaced, and gql / sh raise if anything reaches them.
"""
import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

from tangentswarm import board as tsboard

SCRIPT = Path(__file__).resolve().parent.parent / 'bin' / 'active-gate'


class Labels:
    """A stand-in for tangentswarm.labels: every issue is assigned, label sync does nothing."""

    def assigned_by_card(self, items):
        return True, 'card in Active'

    class Sync:
        def __init__(self, **kw):
            pass

        def main(self, linked):
            return 0


def pr_item(num, col):
    return {'id': f'PRITEM{num}', 'type': 'PULL_REQUEST', 'fieldValueByName': {'name': col},
            'content': {'__typename': 'PullRequest', 'number': num, 'title': f'pr {num}',
                        'state': 'OPEN', 'id': f'PR{num}'}}


def issue_item(num, col):
    return {'id': f'ITEM{num}', 'type': 'ISSUE', 'fieldValueByName': {'name': col},
            'content': {'__typename': 'Issue', 'number': num, 'title': f'issue {num}',
                        'state': 'OPEN', 'id': f'I{num}'}}


def issue(num, col='Active', prs=(), subs=(), labels=(), state='OPEN'):
    return {
        'number': num, 'title': f'issue {num}', 'state': state, 'id': f'I{num}',
        'labels': {'nodes': [{'name': l} for l in labels]},
        'projectItems': {'nodes': [{'id': f'ITEM{num}', 'project': {'number': 4},
                                    'fieldValueByName': {'name': col}}]},
        'subIssues': {'nodes': [{'number': n, 'state': st} for n, st in subs],
                      'pageInfo': {'hasNextPage': False}},
        'closedByPullRequestsReferences': {'nodes': [{'number': n, 'state': 'OPEN'} for n in prs]},
        'timelineItems': {'nodes': []},
    }


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """bin/active-gate loaded as a module, with a fake board and a record of card moves."""
    return load_gate(tmp_path, monkeypatch)


def load_gate(tmp_path, monkeypatch):
    """The body of the gate fixture, a plain function so other test modules can use it."""
    loader = importlib.machinery.SourceFileLoader('active_gate_under_test', str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    g = importlib.util.module_from_spec(spec)
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    loader.exec_module(g)
    g.LOCK = str(tmp_path / 'active-gate.lock')
    g.LOG = str(tmp_path / 'active-gate.log')
    g.items, g.issues, g.moves = [], {}, []

    def no_network(*a, **k):
        raise AssertionError(f'network call in a test: {a}')

    g.gql = no_network
    g.sh = no_network
    g._labels = lambda: Labels()
    g._board = lambda: tsboard   # this checkout's board.py, not SWARM_HOOK_SRC
    g.project_items = lambda: list(g.items)
    g.fetch_issue = lambda n: g.issues[n]
    g.real_fetch_issues = g.fetch_issues
    g.fetch_issues = lambda nums: {n: g.issues[n] for n in nums}
    g.move = lambda item, status: g.moves.append((item, status))
    g.add_to_project = no_network
    return g


def board(g, issues, prs):
    """issues: {num: (col, issue dict)}; prs: {num: col}."""
    g.items = [issue_item(n, col) for n, (col, _) in issues.items()]
    g.items += [pr_item(n, col) for n, col in prs.items()]
    g.issues = {n: iss for n, (_, iss) in issues.items()}


def test_deferred_option_id(gate):
    assert gate.OPT['Deferred'] == '0837891f'
    assert gate.col_of({'optionId': '0837891f', 'name': 'Later'}) == 'Deferred'


@pytest.mark.parametrize('name', ['Staging', 'Merging'])
def test_the_merging_column_by_its_old_and_new_name(gate, name):
    """tangentswarm #835: both names are the internal column "Pending", also in old events."""
    assert gate.col_of({'optionId': 'unknown', 'name': name}) == 'Pending'
    assert name in gate.STATUS_ALIASES['Pending']


def test_all_linked_prs_deferred_moves_issue_to_deferred(gate, capsys):
    board(gate, {471: ('Active', issue(471, prs=[486]))}, {486: 'Deferred'})
    assert gate.main(['--sweep', '--demote']) == 1
    assert gate.moves == [('ITEM471', 'Deferred')]
    out = capsys.readouterr().out
    assert 'all linked open PRs are in Deferred: #486' in out
    assert '-> moved to Deferred (deferred)' in out
    assert 'needs-launch' not in out


def test_two_deferred_prs_move_issue_to_deferred(gate):
    board(gate, {471: ('Active', issue(471, prs=[486, 487]))}, {486: 'Deferred', 487: 'Deferred'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == [('ITEM471', 'Deferred')]


def test_development_link_to_deferred_pr_counts(gate):
    iss = issue(471)
    pr = {'__typename': 'PullRequest', 'number': 486, 'state': 'OPEN'}
    iss['timelineItems']['nodes'] = [{'__typename': 'ConnectedEvent', 'createdAt': '2026-11-17T10:00:00Z',
                                      'source': pr, 'subject': {'__typename': 'Issue', 'number': 471}}]
    board(gate, {471: ('Active', iss)}, {486: 'Deferred'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == [('ITEM471', 'Deferred')]


def test_one_deferred_and_one_in_progress_pr_stays_active(gate, capsys):
    board(gate, {471: ('Active', issue(471, prs=[486, 490]))}, {486: 'Deferred', 490: 'In Progress'})
    assert gate.main(['--sweep', '--demote']) == 0
    assert gate.moves == []
    rows, ok, kind = gate.eval_issue(gate.issues[471], gate.pr_board_from_items(gate.items))
    assert ok and kind == 'ok'
    assert 'ALL PASS' in capsys.readouterr().out


def test_no_linked_pr_stays_needs_launch(gate, capsys):
    board(gate, {471: ('Active', issue(471))}, {})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == []
    out = capsys.readouterr().out
    assert 'needs-launch (no linked PR; leaving in Active)' in out
    _, _, kind = gate.eval_issue(gate.issues[471], {})
    assert kind == 'unlinked'


def test_deferred_and_unboarded_pr_is_not_deferred(gate):
    """A linked PR with no Project 4 card is not in Deferred: the issue keeps needs-launch."""
    board(gate, {471: ('Active', issue(471, prs=[486, 488]))}, {486: 'Deferred'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == []
    _, _, kind = gate.eval_issue(gate.issues[471], gate.pr_board_from_items(gate.items))
    assert kind == 'unlinked'


def test_deferred_pr_with_open_sub_issue_stays_active(gate):
    board(gate, {471: ('Active', issue(471, prs=[486], subs=[(500, 'OPEN')]))}, {486: 'Deferred'})
    assert gate.main(['--sweep', '--demote']) == 0
    assert gate.moves == []


@pytest.mark.parametrize('num', [21, 38, 110, 344])
def test_no_number_and_no_label_parks_an_active_issue(gate, num):
    """tangentswarm #870, #873: the old parked numbers and the label `parked` hold nothing."""
    board(gate, {num: ('Active', issue(num, prs=[486], labels=('parked',)))}, {486: 'Deferred'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == [(f'ITEM{num}', 'Deferred')]


def test_an_old_parked_pr_card_in_active_goes_to_in_progress(gate):
    board(gate, {}, {120: 'Active'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == [('PRITEM120', 'In Progress')]


def test_sweep_without_demote_moves_nothing(gate):
    board(gate, {471: ('Active', issue(471, prs=[486]))}, {486: 'Deferred'})
    assert gate.main(['--sweep']) == 1
    assert gate.moves == []


def test_no_board_read_never_counts_deferred(gate):
    """In-process callers that pass no pr_board (swarm-tick --dry-run) keep the old kinds."""
    _, _, kind = gate.eval_issue(issue(471, prs=[486]), None)
    assert kind == 'ok'
    assert gate.deferred_pr_nums([486], None) == []
    assert gate.deferred_pr_nums([], {}) == []


def test_demote_status_routes(gate):
    assert gate.demote_status('deferred') == 'Deferred'
    assert gate.demote_status('unlinked') is None
    assert gate.demote_status('pending') is None
    assert gate.demote_status('closed') == 'Done'


@pytest.mark.parametrize('col', ['Active', 'Backlog', 'In Progress'])
def test_promote_missing_never_promotes_a_deferred_issue(gate, capsys, col):
    board(gate, {471: (col, issue(471, col=col, prs=[486]))}, {486: 'Deferred'})
    assert gate.main(['--promote-missing']) == 0
    assert gate.moves == []
    assert '#471  skip' in capsys.readouterr().out


def test_promote_missing_still_promotes_a_flow_pr_issue(gate):
    board(gate, {471: ('Backlog', issue(471, col='Backlog', prs=[490]))}, {490: 'In Progress'})
    gate.main(['--promote-missing'])
    assert gate.moves == [('ITEM471', 'Active')]


@pytest.mark.parametrize('conn,key', [
    ('subIssues', 'hasNextPage'),                       # Codex on PR #142: a 51st sub-issue may be open
    ('closedByPullRequestsReferences', 'hasNextPage'),  # a 31st closing PR may be in a flow column
    ('timelineItems', 'hasPreviousPage'),               # an older development link may be a flow PR
])
def test_a_cut_list_is_never_deferred(gate, capsys, conn, key):
    """Any issue list read only in part keeps the issue out of Deferred (needs-launch, no move)."""
    iss = issue(471, prs=[486], subs=[(500, 'CLOSED')])
    iss[conn]['pageInfo'] = {key: True}
    board(gate, {471: ('Active', iss)}, {486: 'Deferred'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == []
    assert gate.truncated_lists(iss)
    _, _, kind = gate.eval_issue(iss, gate.pr_board_from_items(gate.items))
    assert kind == 'unlinked'
    assert 'not deferred: only part of the' in capsys.readouterr().out


def test_whole_lists_with_page_info_still_defer(gate):
    iss = issue(471, prs=[486])
    iss['closedByPullRequestsReferences']['pageInfo'] = {'hasNextPage': False}
    iss['timelineItems']['pageInfo'] = {'hasPreviousPage': False}
    board(gate, {471: ('Active', iss)}, {486: 'Deferred'})
    gate.main(['--sweep', '--demote'])
    assert gate.moves == [('ITEM471', 'Deferred')]


def test_blocked_option_has_its_new_name(gate):
    """tangentswarm #690: option e3fa7392 is the Blocked column (it was Parked, #432). The gate
    names a status by its option id in the data it hands to the board snapshot, and the status
    page shows that name: it must never be "Parked"."""
    data = gate.canon_status({'item': {'fieldValueByName': {'name': 'Blocked', 'optionId': 'e3fa7392'}}})
    assert data['item']['fieldValueByName']['name'] == 'Blocked'
    assert 'Parked' not in gate.OPT and 'Parked' not in gate.STATUS_BY_ID.values()
    assert gate.OPT['Blocked'] == 'e3fa7392'


def test_a_pr_in_merge_queue_counts_as_a_flow_pr(gate):
    """tangentswarm #741 (Codex on PR #742, the same class): a PR that waits for the Staging
    place in Merge Queue is still in the flow (it waited in Auto Review before)."""
    board = {7: ('I7', 'Merge Queue', 'OPEN', 't'), 8: ('I8', 'Auto Review', 'OPEN', 't'),
             9: ('I9', 'Done', 'OPEN', 't')}
    assert gate.flow_pr_nums([7, 8, 9], board) == [7, 8]
