"""State matrix of the worker start for a PR sent back to rework (tangentswarm #474, rule #243).

methodology #350 closed no issue in its repo (it named tangentswarm#472 with no closing
keyword). The MinBot check sent it back to In Progress, the relay was kept because no Claude
had the PR, and the idle sweep refused to start one ("start it by hand"). Now the send-back
(boardflow.back_to_rework) reads, after the move, whether the PR has a worker; with none it
queues a worker start keyed by the PR (tslaunch.queue_pr) with a brief that holds the relay.

Each row is one reachable cell: the board (Project 4 with staging: no MinBot pass here;
Project 6), the Auto Review column (empty, partly full, full over two pages), the PRs at the
head of Ready (unlabeled, human-review), the label of the sent-back PR, the reason (no
closing link, a conflict, none), the repo (tangentswarm, methodology) and whether the PR has a
worker. The changed code reads no feature flag, so there is no flag axis. Human Review, Final
Review and Staging are not reachable: the send-back acts only on an Auto Review card.
"""
import pytest

from tangentswarm import board, boardflow, parking, slots, sweep, tslaunch, spool
from test_boardflow_matrix import node
from test_boardflow_rework_matrix import CONFLICT, FULL, READY_HEAD, TS, World, det, B6
from test_tslaunch_pr import BR, PRWorld

AR, HR, RD, IP = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS
METH = 'tangentcode/methodology'
LINK = {'closingIssuesReferences': {'nodes': [{'number': 900}]}}
NONE = {'closingIssuesReferences': {'nodes': []}}
REAL_QUEUE_PR = tslaunch.queue_pr
REAL_HOLD_WAKE = parking.hold_wake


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
    monkeypatch.setattr(tslaunch, 'queue_pr', REAL_QUEUE_PR)
    tslaunch.queue_pr(TS, 40, 'PR #40', '/b.md')
    boardflow.board_pass(w.adv, B6)
    assert len(spool.in_flight(ops=('tslaunch',))) == 1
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
    monkeypatch.setattr(tslaunch, 'queue_pr', boom)
    boardflow.board_pass(w.adv, B6)
    assert w.launched == [] and any('start for the rework failed' in x for x in w.adv.lines)
    boardflow.start_rework_worker(w.adv, TS, 40, 'b40', 'h' * 40, 'closing', 'fix it', 'why')
    assert [(x[0], x[1]) for x in w.launched] == [(TS, 40)]


def test_the_same_number_in_two_repos_gets_two_workers(monkeypatch):
    """Class 4: tangentswarm#40 and methodology#40 are two PRs, keyed by repo."""
    nodes = [node(40, AR), dict(node(40, AR, repo=METH), id='J40')]
    w = World(monkeypatch, nodes, {(TS, 40): det(40, **NONE), (METH, 40): det(40, **NONE)}, take=False)
    monkeypatch.setattr(tslaunch, 'queue_pr', REAL_QUEUE_PR)
    boardflow.board_pass(w.adv, B6)
    assert tslaunch.in_flight() == {(TS, 40), (METH, 40)}
    reqs = spool.in_flight(ops=('tslaunch',))
    assert {r['kind'] for r in reqs} == {tslaunch.PR} and all(r['brief'] for r in reqs)


def test_a_manager_board_starts_no_worker(monkeypatch):
    w = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, take=False)
    monkeypatch.setattr(board, 'is_flow_repo', lambda repo: False)
    assert boardflow.start_rework_worker(w.adv, TS, 40, 'b40', 'h' * 40, 'closing', 'fix', 'why') is None
    assert w.launched == []


# -- tangentswarm #942: the start is deferred by admission, and the relay is kept ----------------

NOW = 1_800_000_000.0


def sweep_card(repo=TS, n=40, branch=BR, col=IP):
    old = NOW - 4 * sweep.IDLE_HOURS * 3600
    return dict(board=B6.number, repo=repo, n=n, col=col, draft=True, branch=branch, head='h' * 40, url='u',
                created=old, updated=old, reviews=1, mergeable='CONFLICTING', labels=set(), issues=[],
                issue_labels=set())


def sweep_picks(c):
    return [r for _, r, _ in sweep.pick([c], set(), sweep.parked_test(st={}, windows={}),
                                        sweep.waiting_test(st={}), NOW)]


def run_spooled(w):
    """The daemon runs the one tslaunch request in the spool, with the real held queue."""
    req, = spool.in_flight(ops=('tslaunch',))
    for p in spool.SPOOL.rglob('*.json'):
        p.unlink()

    def launcher(repo, n, title, **kw):
        lz = w.pr_launcher(**kw)
        lz._hold = None
        return lz
    return tslaunch.execute(req, launcher=launcher)


def test_a_conflict_bounce_whose_start_is_deferred_starts_when_admission_clears(monkeypatch, tmp_path):
    """jacobian-variety#250, rakesieve#4: bounced for a conflict, no worker, the start deferred."""
    b = World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, headRefName=BR, **CONFLICT, **LINK)}, take=False)
    monkeypatch.setattr(tslaunch, 'queue_pr', REAL_QUEUE_PR)
    monkeypatch.setattr(parking, 'hold_wake', REAL_HOLD_WAKE)
    boardflow.board_pass(b.adv, B6)
    assert [(m[0], m[2]) for m in b.moved] == [('I40', IP)] and parking.pending()[f'{TS}#40']['texts']

    w = PRWorld(tmp_path, admit=(False, 'MemAvailable low'))
    monkeypatch.setattr(tslaunch.p6cap, 'headroom', lambda **k: (1, 'room'))
    first = None
    for _ in range(2):  # class 5: deferred twice keeps one record, in its first place
        assert 'MemAvailable low' in run_spooled(w)['deferred'] and w.starts == []
        rec = tslaunch.held()[f'{TS}#40']
        first = first or rec['at']
        assert rec['kind'] == tslaunch.PR and rec['at'] == first and 'fails' not in rec
        assert tslaunch.pr_launches() == {(TS, 40)}  # the sanity check: a queue, not a fault
        assert sweep_picks(sweep_card()) == []       # its start waits: the sweep adds no second one
        assert tslaunch.retry_held(live=0, out=lambda s: None) == ([f'{TS}#40'], 0)
    w._admit = (True, 'room')
    assert run_spooled(w)['ok'] and len(w.starts) == 1
    assert 'conflicts with main' in open(w.starts[0][2]).read()
    assert tslaunch.held() == {} and spool.in_flight(ops=('tslaunch',)) == []


NO_CLAUDE = f'no live Claude in a {TS} worktree on branch {BR}'

# (cell, column, relay kept, parked session, p6_worker's answer, start in the held queue) -> the sweep's rules
KEPT_ROWS = [
    ('kept relay, no worker: started', IP, True, False, (None, NO_CLAUDE), False, ['in-progress']),
    ('no relay, no worker: started', IP, False, False, (None, NO_CLAUDE), False, ['in-progress']),
    ('kept relay, no worker, the start is held', IP, True, False, (None, NO_CLAUDE), True, []),
    ('kept relay, a parked session', IP, True, True, (None, NO_CLAUDE), False, []),
    ('kept relay, a live Claude', IP, True, False, ({'pane': '%1'}, None), False, []),
    ('kept relay, two Claudes', IP, True, False, (None, f'2 live Claudes on branch {BR}: a, b'), False, []),
    ('kept relay, a Claude with no pane', IP, True, False,
     (None, f'the Claude of branch {BR} (/v) has no agents pane'), False, []),
    ('kept relay, the process read fails', IP, True, False, OSError('no /proc'), False, []),
] + [(f'kept relay, no worker, in {col}: not picked', col, True, False, (None, NO_CLAUDE), False, [])
     for col in board.COLUMNS if col != IP]


@pytest.mark.parametrize('cell,col,kept,parked,worker,held,want', KEPT_ROWS, ids=[r[0] for r in KEPT_ROWS])
def test_a_kept_relay_counts_only_while_a_worker_can_take_it(monkeypatch, cell, col, kept, parked, worker, held, want):
    def p6_worker(repo, branch, *a, **kw):
        if isinstance(worker, Exception):
            raise worker
        return worker
    monkeypatch.setattr(slots, 'p6_worker', p6_worker)
    if kept:
        parking.hold_wake(TS, 40, BR, text='rebase it', why=NO_CLAUDE)
    if parked:
        parking.append('park', session='s1', pane='%1', window='w', cwd=f'/v/tangentswarm.{BR}', branch=BR,
                       repo=TS, pr='40')
    if held:
        tslaunch.hold(TS, 40, 'PR #40', brief='/b.md', kind=tslaunch.PR)
    assert sweep_picks(sweep_card(col=col)) == want


def test_a_worker_of_the_same_branch_in_another_repo_does_not_hold_the_sweep(monkeypatch):
    """Class 4: the worker is read by repo and branch."""
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, *a, **kw:
                        ({'pane': '%1'}, None) if repo == METH else (None, NO_CLAUDE))
    for repo in (TS, METH):
        parking.hold_wake(repo, 40, BR, text='rebase it', why='kept')
    assert sweep_picks(sweep_card()) == ['in-progress'] and sweep_picks(sweep_card(repo=METH)) == []
