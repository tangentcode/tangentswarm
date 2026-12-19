"""State matrix of the worker start for a PR sent back from Human Review or Ready with no worker
(tangentswarm #691, methodology #409; rule #243).

Michal moved tangentcode/implish#15 from Human Review to In Progress. Its worker and worktree
were long gone, so the relay found no Claude, and the webhook only woke swarmbot ("no worker
could take it"). Now the reject (and the Ready send-back) relay of a Project 6 PR starts a
worker on the PR (boardflow.rework_start, as for an Auto Review rework bounce) when it has no
live Claude and no parked session, with the relay text as its brief.

Each row is one reachable cell: the move (reject from Human Review, sendback from Ready), the
board (Project 4: the platform's relay, no start; Project 6), the repo (tangentswarm,
methodology), a live worker or none, where the card is now (In Progress, or it moved on), the
PR state, and a launch of the PR in flight. The changed code reads no feature flag and no
column count: the fill columns (Auto Review, Ready, Final Review, Staging, empty, partly full or
full) and the labels at the head of Ready are not read here, so those cells are not reachable.
"""
import pytest

from tangentswarm import board, boardflow, p6launch, tick
from tangentswarm import webhook as W
from test_webhook import P6, _move, _node_fake, p6_move_fake

TS, METH = P6
IP = board.IN_PROGRESS


def world(monkeypatch, tmp_path, repo, live=False, col=IP, state='OPEN', worker=None, in_flight=()):
    """p6_move_fake, plus: the card reads (card_direct, STATUS_AT_Q) find the card in col,
    with its last Status change at ex.status_at (None: no time), the PR is in state,
    has_worker reads worker (default: live), and the launches are recorded."""
    monkeypatch.setattr(tick, 'STATE_DIR', tmp_path / 'tick-state')
    ex, host = p6_move_fake(monkeypatch, tmp_path, repo, live=live)
    ex.full['state'] = state
    ex.card_cols = {repo: col}
    ex.status_at = None
    inner = ex._g['gql']

    def gql(q, **v):
        if q in (W.CARD_QUERY, W.STATUS_AT_Q):
            c = ex.card_cols.get(f"{v['owner']}/{v['name']}")
            items = [{'id': 'ITEM', 'project': {'id': ex.board_.id},
                      'fieldValueByName': {'name': c, 'optionId': board.OPTION.get(c),
                                           'updatedAt': ex.status_at}}] if c else []
            node = {'state': state, 'projectItems': {'nodes': items}}
            return {'repository': {'issueOrPullRequest': node, 'pullRequest': node}}
        return inner(q, **v)
    ex._g['gql'] = gql
    ex.launched = []
    monkeypatch.setattr(boardflow, 'has_worker', lambda r, n, branch: live if worker is None else worker)
    monkeypatch.setattr(p6launch, 'in_flight', lambda *a, **k: set(in_flight))
    monkeypatch.setattr(p6launch, 'queue_pr', lambda r, n, title, brief, **kw: ex.launched.append((r, n, brief)))
    return ex, host


def at(kind, repo, when='2026-12-19T03:02:00Z'):
    a = _move(kind, repo)
    a.args['at'] = when
    return a


# (cell, kind, repo, live, col, state, in_flight, launched, wakes)
ROWS = [
    ('p6 reject, no worker: started on the pr', 'reject', TS, False, IP, 'OPEN', (), 1, 0),
    ('p6 reject, methodology, no worker: started on the pr', 'reject', METH, False, IP, 'OPEN', (), 1, 0),
    ('p6 reject, a live worker: the relay, no start', 'reject', TS, True, IP, 'OPEN', (), 0, 0),
    ('p6 reject, card moved on to Canceled: no start, wake', 'reject', TS, False, board.CANCELED, 'OPEN', (), 0, 1),
    ('p6 reject, card back in Human Review: no start, wake', 'reject', TS, False, board.HUMAN_REVIEW, 'OPEN', (), 0, 1),
    ('p6 reject, pr closed: no start, wake', 'reject', TS, False, IP, 'CLOSED', (), 0, 1),
    ('p6 reject, a launch in flight: no second, no wake', 'reject', TS, False, IP, 'OPEN', ((TS, 73),), 0, 0),
    ('p6 sendback from ready, no worker: started on the pr', 'sendback', TS, False, IP, 'OPEN', (), 1, 0),
    ('p6 sendback, methodology, no worker: started on the pr', 'sendback', METH, False, IP, 'OPEN', (), 1, 0),
    ('p6 sendback, a live worker: the relay, no start', 'sendback', TS, True, IP, 'OPEN', (), 0, 0),
    ('p6 sendback, card moved on to Done: no start, wake', 'sendback', TS, False, board.DONE, 'OPEN', (), 0, 1),
]


@pytest.mark.parametrize('cell,kind,repo,live,col,state,flying,launched,wakes', ROWS, ids=[r[0] for r in ROWS])
@pytest.mark.usefixtures('swarm_made_trees')
def test_reject_start_matrix(monkeypatch, tmp_path, cell, kind, repo, live, col, state, flying, launched, wakes):
    ex, host = world(monkeypatch, tmp_path, repo, live=live, col=col, state=state, in_flight=flying)
    ex.run(at(kind, repo))
    assert ex.errors == []
    assert len(ex.launched) == launched and len(ex.wakes) == wakes
    assert bool(host.told) == live
    for r, n, path in ex.launched:
        assert (r, n) == (repo, 73)
        text = open(path).read()
        assert f'{repo} PR #73' in text and 'Use the ET clock.' in text  # the relay: what to fix
        assert ('Michal sent PR #73' if kind == 'reject' else 'The board owner bot sent PR #73') in text


def test_p4_reject_with_no_worker_wakes_and_starts_nothing(monkeypatch):
    """Project 4: the platform's relay (Flow.hand_off) starts its own worker; no p6launch."""
    launched = []
    monkeypatch.setattr(p6launch, 'queue_pr', lambda *a, **k: launched.append(a))
    ex = _node_fake('PullRequest')
    ex.give = lambda n, text: (ex.relays.append((n, text)) or (False, 'no worker'))
    ex.run(W.Action('reject', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number)))
    assert launched == [] and len(ex.wakes) == 1


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_parked_session_that_does_not_take_the_relay_gets_no_second_worker(monkeypatch, tmp_path):
    """A parked session (has_worker True) keeps the relay path as now: no start, the wake."""
    ex, host = world(monkeypatch, tmp_path, TS, live=False, worker=True)
    ex.run(at('reject', TS))
    assert ex.launched == [] and len(ex.wakes) == 1 and host.told == []


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_duplicate_reject_delivery_starts_one_worker(monkeypatch, tmp_path):
    """Class 5: the same move delivered twice starts one worker and wakes no one."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    ex.run(at('reject', TS))
    ex.run(at('reject', TS))
    assert len(ex.launched) == 1 and ex.wakes == []


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_later_reject_of_the_same_head_starts_a_worker_again(monkeypatch, tmp_path):
    """A second rejection (a new move) of the same head, after the first worker left with no
    push, gets its own worker: the key holds the move's time."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    ex.status_at = '2026-12-19T03:02:00Z'
    ex.run(at('reject', TS, '2026-12-19T03:02:00Z'))
    ex.status_at = '2026-12-19T05:00:00Z'
    ex.run(at('reject', TS, '2026-12-19T05:00:00Z'))
    assert len(ex.launched) == 2 and ex.wakes == []


@pytest.mark.parametrize('kind', ['reject', 'sendback'])
@pytest.mark.usefixtures('swarm_made_trees')
def test_a_late_delivery_of_an_older_send_back_starts_no_worker(monkeypatch, tmp_path, kind):
    """Classes 1 and 5 (Codex on PR #694): the card moved again (In Progress -> Human Review
    -> In Progress) after this move. The late delivery of the first move starts no worker on
    its old feedback; the newer move's own delivery starts it."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    ex.status_at = '2026-12-19T05:00:00Z'
    ex.run(at(kind, TS, '2026-12-19T03:02:00Z'))
    assert ex.launched == [] and len(ex.wakes) == 1
    assert any('moved again' in d for d in ex.done)
    ex.run(at(kind, TS, '2026-12-19T05:00:00Z'))
    assert len(ex.launched) == 1


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_status_change_within_the_slack_is_the_same_move(monkeypatch, tmp_path):
    """The item's move time and its Status updatedAt may differ by a few seconds."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    ex.status_at = '2026-12-19T03:02:0%dZ' % W.STATUS_SLACK
    ex.run(at('reject', TS, '2026-12-19T03:02:00Z'))
    assert len(ex.launched) == 1 and ex.wakes == []


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_card_not_on_the_board_starts_no_worker(monkeypatch, tmp_path):
    ex, _ = world(monkeypatch, tmp_path, TS, col=None)
    ex.run(at('reject', TS))
    assert ex.launched == [] and len(ex.wakes) == 1


@pytest.mark.usefixtures('swarm_made_trees')
def test_the_card_is_read_again_right_before_the_start(monkeypatch, tmp_path):
    """Class 1: the card left In Progress after the event (his next move): no worker."""
    ex, _ = world(monkeypatch, tmp_path, TS, col=board.CANCELED)
    ex.run(at('reject', TS))
    assert ex.launched == [] and len(ex.wakes) == 1


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_failed_launch_records_nothing_wakes_and_a_replay_starts_it(monkeypatch, tmp_path):
    """Classes 3 and 6: a failed queue_pr sets no state key; the wake goes out; a replay of
    the same move starts the worker."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    calls = []

    def boom(r, n, title, brief, **kw):
        calls.append(n)
        if len(calls) == 1:
            raise OSError('spool full')
        ex.launched.append((r, n, brief))
    monkeypatch.setattr(p6launch, 'queue_pr', boom)
    ex.run(at('reject', TS))
    assert ex.launched == [] and len(ex.wakes) == 1
    assert any('start for the rework failed' in d for d in ex.done)
    ex.run(at('reject', TS))
    assert [(r, n) for r, n, _ in ex.launched] == [(TS, 73)]


@pytest.mark.usefixtures('swarm_made_trees')
def test_the_same_number_in_two_repos_starts_two_workers(monkeypatch, tmp_path):
    """Class 4: tangentswarm#73 and methodology#73 are two PRs, keyed by repo."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    ex.run(at('reject', TS))
    ex2, _ = world(monkeypatch, tmp_path, METH)
    ex2.run(at('reject', METH))
    assert [(r, n) for r, n, _ in ex.launched + ex2.launched] == [(TS, 73), (METH, 73)]


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_manager_board_starts_no_worker_and_wakes(monkeypatch, tmp_path):
    ex, _ = world(monkeypatch, tmp_path, TS)
    monkeypatch.setattr(board, 'is_flow_repo', lambda repo: False)
    ex.run(at('reject', TS))
    assert ex.launched == [] and len(ex.wakes) == 1


@pytest.mark.usefixtures('swarm_made_trees')
def test_an_answer_with_no_worker_still_wakes(monkeypatch, tmp_path):
    """Out of scope (#691): a Needs Input answer keeps its claim logic (#176) and the wake."""
    ex, _ = world(monkeypatch, tmp_path, TS)
    ex.run(_move('answered', TS))
    assert ex.launched == [] and len(ex.wakes) == 1
