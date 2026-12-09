"""State matrix of the worker start for a PR sent back to rework (tangentswarm #474, rule #243).

methodology #350 closed no issue in its repo (it named tangentswarm#472 with no closing
keyword). The MinBot check sent it back to In Progress, the relay was kept because no Claude
had the PR, and the idle sweep refused to start one ("start it by hand"). Now the send-back
(boardflow.back_to_rework) reads, after the move, whether the PR has a worker; with none it
queues a worker start keyed by the PR (p6launch.queue_pr) with a brief that holds the relay.

Each row is one reachable cell: the board (Project 4 with staging: no MinBot pass here;
Project 6), the Auto Review column (empty, partly full, full over two pages), the PRs at the
head of Ready (unlabeled, human-review), the label of the sent-back PR, the reason (no
closing link, a conflict, none), the repo (tangentswarm, methodology) and whether the PR has a
worker. The changed code reads no feature flag, so there is no flag axis. Human Review, Final
Review and Staging are not reachable: the send-back acts only on an Auto Review card.
"""
import pytest

from tangentswarm import board, boardflow, p6launch, spool
from test_boardflow_matrix import node
from test_boardflow_rework_matrix import CONFLICT, FULL, READY_HEAD, TS, World, det, B6

AR, HR, RD, IP = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS
METH = 'tangentcode/methodology'
LINK = {'closingIssuesReferences': {'nodes': [{'number': 900}]}}
NONE = {'closingIssuesReferences': {'nodes': []}}
REAL_QUEUE_PR = p6launch.queue_pr


def no_worker(w):
    w.take = False  # no Claude takes the relay, and has_worker reads False


# (cell, board, nodes, reads, worker, moves (item, to), launched (repo, n))
ROWS = [
    ('p4 staging board: no pass, no start', board.DEFAULT, [node(40, AR)], {(TS, 40): det(40, **NONE)},
     False, [], []),
    ('p6 auto review empty, ready head unlabeled and human-review', B6, READY_HEAD, {}, False, [], []),
    ('p6 partly full, unlabeled, no link, no worker: started on the pr', B6, [node(40, AR)] + READY_HEAD,
     {(TS, 40): det(40, **NONE)}, False, [('I40', IP)], [(TS, 40)]),
    ('p6 unlabeled, no link, a worker: the relay, no start', B6, [node(40, AR)], {(TS, 40): det(40, **NONE)},
     True, [('I40', IP)], []),
    ('p6 human-review, no link, no worker: started on the pr', B6, [node(40, AR, ['human-review'])],
     {(TS, 40): det(40, **NONE)}, False, [('I40', IP)], [(TS, 40)]),
    ('p6 methodology, no link, no worker (methodology #350)', B6, [node(350, AR, repo=METH)],
     {(METH, 350): det(350, **NONE)}, False, [('I350', IP)], [(METH, 350)]),
    ('p6 a conflict, a link, no worker: started on the pr', B6, [node(40, AR)],
     {(TS, 40): det(40, **CONFLICT, **LINK)}, False, [('I40', IP)], [(TS, 40)]),
    ('p6 a link, no reason: ready, no start', B6, [node(40, AR)] + READY_HEAD, {(TS, 40): det(40, **LINK)},
     False, [('I40', RD)], []),
    ('p6 full over two pages, mixed labels, no workers', B6,
     [node(n, AR, ['human-review'] if n % 2 else []) for n in FULL] + READY_HEAD,
     {(TS, 40): det(40, **NONE), (TS, 41): det(41, **CONFLICT, **LINK), **{(TS, n): det(n, **LINK) for n in FULL[2:]}},
     False, [('I40', IP), ('I41', IP), ('I42', RD), ('I43', HR), ('I44', RD), ('I45', HR)], [(TS, 40), (TS, 41)]),
]


@pytest.mark.parametrize('cell,b,nodes,reads,worker,moves,launched', ROWS, ids=[r[0] for r in ROWS])
def test_rework_start_matrix(monkeypatch, cell, b, nodes, reads, worker, moves, launched):
    w = World(monkeypatch, nodes, reads, take=worker)
    boardflow.board_pass(w.adv, b)
    assert [(m[0], m[2]) for m in w.moved] == moves
    assert [(x[0], x[1]) for x in w.launched] == launched
    for repo, n, path in w.launched:
        text = open(path).read()
        assert f'{repo} PR #{n}' in text and 'Closes OWNER/REPO#N' in text
        if reads[(repo, n)].get('mergeable') == 'CONFLICTING':
            assert 'conflicts with main' in text
        elif launched:
            assert 'no closing link' in text  # the relay text: exactly what to fix
    assert not any('by hand' in x for x in w.adv.lines)


def test_the_send_back_twice_starts_one_worker(monkeypatch):
    """Class 5: the same MinBot event twice (or a pass after the event) starts one worker."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, take=False)
    boardflow.board_pass(w.adv, B6)
    boardflow.board_pass(w.adv, B6)  # the fake card is still in Auto Review: the same send-back again
    assert len(w.moved) == 2 and [(x[0], x[1]) for x in w.launched] == [(TS, 40)]


def test_a_spooled_pr_launch_is_not_queued_again(monkeypatch):
    """Class 5: a launch of the PR in the spool (the idle sweep queued it) means no second one."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, take=False)
    monkeypatch.setattr(p6launch, 'queue_pr', REAL_QUEUE_PR)
    p6launch.queue_pr(TS, 40, 'PR #40', '/b.md')
    boardflow.board_pass(w.adv, B6)
    assert len(spool.in_flight(ops=('p6launch',))) == 1
    assert any('on its way already' in x for x in w.adv.lines)


def test_a_worker_that_came_back_during_the_relay_gets_no_second(monkeypatch):
    """Class 1: the relay found no Claude, but a worker is there when the start reads again."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, take=False)
    monkeypatch.setattr(boardflow, 'has_worker', lambda repo, n, branch: True)
    boardflow.board_pass(w.adv, B6)
    assert w.moved and w.launched == []


def test_a_failed_start_records_nothing_and_a_later_call_starts_it(monkeypatch):
    """Class 3: the state key is set only after the launch was queued."""
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, take=False)
    calls = []

    def boom(repo, n, title, brief, **kw):
        calls.append(n)
        if len(calls) == 1:
            raise OSError('spool full')
        w.launched.append((repo, n, brief))
    monkeypatch.setattr(p6launch, 'queue_pr', boom)
    boardflow.board_pass(w.adv, B6)
    assert w.launched == [] and any('start for the rework failed' in x for x in w.adv.lines)
    boardflow.start_rework_worker(w.adv, TS, 40, 'b40', 'h' * 40, 'closing', 'fix it', 'why')
    assert [(x[0], x[1]) for x in w.launched] == [(TS, 40)]


def test_the_same_number_in_two_repos_gets_two_workers(monkeypatch):
    """Class 4: tangentswarm#40 and methodology#40 are two PRs, keyed by repo."""
    nodes = [node(40, AR), dict(node(40, AR, repo=METH), id='J40')]
    w = World(monkeypatch, nodes, {(TS, 40): det(40, **NONE), (METH, 40): det(40, **NONE)}, take=False)
    monkeypatch.setattr(p6launch, 'queue_pr', REAL_QUEUE_PR)
    boardflow.board_pass(w.adv, B6)
    assert p6launch.in_flight() == {(TS, 40), (METH, 40)}
    reqs = spool.in_flight(ops=('p6launch',))
    assert {r['kind'] for r in reqs} == {p6launch.PR} and all(r['brief'] for r in reqs)


def test_a_manager_board_starts_no_worker(monkeypatch):
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, take=False)
    monkeypatch.setattr(board, 'is_flow_repo', lambda repo: False)
    assert boardflow.start_rework_worker(w.adv, TS, 40, 'b40', 'h' * 40, 'closing', 'fix', 'why') is None
    assert w.launched == []
