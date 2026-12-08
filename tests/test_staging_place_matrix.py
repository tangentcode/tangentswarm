"""State matrix of tangentswarm #381 (matrix rule #243): the Staging place is the only Staging
behavior. There is no flag and no old fill, so in every cell of the board:

  - swarm-promoted (Promoter.once) moves no card: no fast path from Staging to Human Review
    or Ready, no re-gate of a Staging head, no pull from Ready;
  - the cascade (Cascade._run) runs the place, then the rest; never a promote or a fill;
  - a MinBot pass in Auto Review (Advance.apply_pass) moves no card: the PR waits for the
    place on that head;
  - swarm-flow step reads no board and moves nothing.

Axes:
  - Auto Review: empty, or one PR that passes its MinBot check;
  - Staging: empty, one unlabeled PR, one human-review PR (each with a gate pass at its head
    in hr-gate's log, which the old fast path moved on);
  - the PRs at the head of Ready: none, unlabeled, human-review, and both mixed orders;
  - Human Review: empty, partly full (1), full (3: no cap since #210);
  - the old environment variable: unset, '0', '1' (a leftover drop-in must change nothing).
Project 4 only: Promoter, the cascade and Advance.apply_pass act on the platform board.
Project 6 has no staging site; its route is in tests/test_status_api_matrix.py.
"""
import itertools

import pytest

from tangentswarm import advance as A, board, flow, promoted as P, stagingplace

HR, ST, RD, AR = board.HUMAN_REVIEW, board.STAGING, board.READY, board.AUTO_REVIEW
OLD_VAR = 'SWARM_' + 'STAGING_PLACE'  # the removed flag (tangentswarm #381)


def card(n, labels=()):
    return dict(number=n, head=f'{n:040d}', item=f'I{n}', labels=list(labels), state='OPEN', draft=False)


STAGING = {'empty': [], 'unlabeled': [card(5)], 'human-review': [card(5, ['human-review'])]}
READY = {'none': [], 'unlabeled': [card(7)], 'human-review': [card(7, ['human-review'])],
         'unlabeled, human-review': [card(7), card(8, ['human-review'])],
         'human-review, unlabeled': [card(7, ['human-review']), card(8)]}
HUMAN = {'empty': 0, 'partly': 1, 'full': 3}
AUTO = {'empty': [], 'passed': [card(9)]}
ENV = (None, '0', '1')

STATE_MATRIX = list(itertools.product(AUTO, STAGING, READY, HUMAN, ENV))


def columns(auto, staging, ready, human):
    return {AR: list(AUTO[auto]), ST: list(STAGING[staging]), RD: list(READY[ready]),
            HR: [card(100 + k) for k in range(HUMAN[human])]}


class _Lock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def moves(monkeypatch):
    """Every card move any tool makes in this test."""
    got = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, **k: got.append((item, col)))
    return got


def set_env(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(OLD_VAR, raising=False)
    else:
        monkeypatch.setenv(OLD_VAR, value)


@pytest.mark.parametrize('auto,staging,ready,human,env', STATE_MATRIX)
def test_the_daemon_moves_no_card(monkeypatch, tmp_path, moves, auto, staging, ready, human, env):
    set_env(monkeypatch, env)
    cols = columns(auto, staging, ready, human)
    log = tmp_path / 'hr.log'
    log.write_text(''.join(f"2026-12-07T12:00:00-05:00\tapply\t#{p['number']}\t{p['head'][:8]}\tPASS\tfail=-\n"
                           for p in cols[ST] + cols[RD]))
    monkeypatch.setattr(P, 'read_columns', lambda gql, **k: cols)
    monkeypatch.setattr(P.gatelock, 'gate_lock', lambda name: _Lock())
    monkeypatch.setattr(P.gatelock, 'queued', lambda **k: [])
    p = P.Promoter(g={'gql': None, 'LOG': str(log), 'move': lambda item, col: moves.append((item, col))})
    rechecked = []
    monkeypatch.setattr(p, 'side_work', lambda c: ('m' * 40, True, []))  # main moved: the lock is taken
    monkeypatch.setattr(p, 'drain', lambda: [])
    monkeypatch.setattr(p, 'main_pass', lambda c, moved, main: rechecked.append(sorted(c)))
    monkeypatch.setattr(p, 'prestaging_kick', lambda main: None)
    monkeypatch.setattr(p, 'resync', lambda: None)
    monkeypatch.setattr(p, 'clock_line', lambda: None)
    assert p.once() == 'promoted'
    assert moves == []  # no fast path, no re-gate, no pull
    assert rechecked == [sorted(cols)]  # the main recheck still runs on the whole board
    for name in ('fill', 'fast_path', 'slow_path', 'pull_path', 'regate', 'promotion_due'):
        assert not hasattr(p, name)


@pytest.mark.parametrize('auto,staging,ready,human,env', STATE_MATRIX)
def test_the_cascade_runs_the_place_and_no_fill(monkeypatch, moves, auto, staging, ready, human, env):
    set_env(monkeypatch, env)
    cols = columns(auto, staging, ready, human)
    from tangentswarm import slots
    order = []
    monkeypatch.setattr(slots, 'run_queued', lambda out=print, prs=None, dry=False: order.append('queue'))
    c = A.Cascade.__new__(A.Cascade)
    c.out, c.dry, c.prs, c.why, c.g = (lambda line: None), False, {}, [], {'gql': None}
    c.clock = lambda: 0
    monkeypatch.setattr(A.Cascade, 'place', lambda self: order.append('place') or cols)
    monkeypatch.setattr(A.Cascade, 'columns', lambda self: ({}, cols))
    for name in ('copy_fast_track', 'auto_review', 'park', 'sweep', 'flush', 'signal'):
        monkeypatch.setattr(A.Cascade, name, lambda self, *a, _n=name: order.append(_n))
    assert c._run(0) == 0
    assert order[0] == 'place' and order.count('place') == 1
    assert moves == []


@pytest.mark.parametrize('auto,staging,ready,human,env', STATE_MATRIX)
def test_a_minbot_pass_waits_for_the_place(monkeypatch, moves, auto, staging, ready, human, env):
    set_env(monkeypatch, env)
    out = []
    adv = A.Advance(g={'gql': None}, dry_run=False, out=out.append, minbot=lambda *a: None)
    p = dict(card(9), item='I9')
    adv.apply_pass(p)
    assert moves == []  # never Auto Review -> Ready
    assert stagingplace.waiting_on(9, p['head']) is not None
    assert out == [f"MinBot-pass #9 at {p['head'][:8]}: waits in Auto Review for the Staging place"]


@pytest.mark.parametrize('env', ENV)
def test_swarm_flow_step_reads_no_board_and_moves_nothing(monkeypatch, moves, env):
    set_env(monkeypatch, env)
    out = []
    f = flow.Flow(dry_run=False, out=out.append, g={})
    monkeypatch.setattr(flow.Flow, 'columns', lambda self: pytest.fail('read the board'))
    assert f.step() == 0 and moves == [] and len(out) == 1 and 'no pull' in out[0]


@pytest.mark.parametrize('col,env', list(itertools.product((AR, ST, RD, HR), ENV)))
def test_a_body_edit_runs_the_cascade_never_hr_gate(monkeypatch, col, env):
    set_env(monkeypatch, env)
    from tangentswarm import webhook as W
    queued, cascades = [], []
    ex = W.Executor(g={}, dry=False, enqueue=lambda argv, by='': queued.append(argv))
    monkeypatch.setattr(ex, 'card', lambda n: ('I5', col))
    monkeypatch.setattr(ex, 'cascade', lambda why: cascades.append(why))
    ex.do_edited(W.Action('edited', 5, 'PR body edited'))
    assert queued == [] and cascades == ['PR body edited']


# -- the staged-head receipt (Codex on PR #389) ------------------------------------------------
# swarm-ready-merge merges only a PR whose staged head the swarm recorded when the card left
# Staging (readymerge.note_staged). The removed fast path wrote it; now the place must, on a
# pass only, after the move went through, keyed by repo.

# (the PR's label, how it leaves Staging, the receipt route or None)
RECEIPT_MATRIX = [
    (None, 'pass', board.READY),
    ('human-review', 'pass', board.HUMAN_REVIEW),
    (None, 'head moved', None),
    ('human-review', 'head moved', None),
    (None, 'red tests', None),
    ('human-review', 'red tests', None),
    (None, 'dry run', None),
    ('human-review', 'dry run', None),
    (None, 'move fails', None),
    ('human-review', 'move fails', None),
]


@pytest.mark.parametrize('label,outcome,route', RECEIPT_MATRIX)
def test_the_place_records_the_staged_head_only_after_a_pass(label, outcome, route):
    from tangentswarm import readymerge
    from test_stagingplace import F, G, H, H2, card as pcard, ok
    p = pcard(5, labels=[label] if label else [])
    runs = {H: {'rs.yml': ok(), 'mna.yml': ok('failure' if outcome == 'red tests' else 'success')}}
    g, f, out = G(runs=runs), F(), []
    g.setdefault('place_prestage', f.prestage)
    if outcome == 'move fails':
        def boom(item, col):
            raise RuntimeError('GitHub said no')
        g['move'] = boom
    stagingplace.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': 1}})
    if outcome == 'head moved':
        p = dict(p, head=H2)
    pl = stagingplace.Place(g, f, dry_run=outcome == 'dry run', out=out.append, now=lambda: 2000)
    if outcome == 'move fails':
        with pytest.raises(RuntimeError):
            pl.run({ST: [p]})
    else:
        pl.run({ST: [p]})
    rec = readymerge.staged(pl.repo, 5)
    if route is None:
        assert rec == {}
    else:
        assert (rec.get('head'), rec.get('to')) == (H, route)
        assert readymerge.staged_head(pl.repo, 5) == H


def test_the_receipt_is_keyed_by_repo():
    """Class 4: the same PR number in another repo has no receipt."""
    from tangentswarm import readymerge
    from test_stagingplace import F, G, H, card as pcard, ok
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(), []
    g.setdefault('place_prestage', f.prestage)
    stagingplace.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': 1}})
    pl = stagingplace.Place(g, f, out=out.append, now=lambda: 2000)
    pl.run({ST: [pcard(5)]})
    assert readymerge.staged_head(pl.repo, 5) == H
    assert readymerge.staged_head('tangentcode/tangentswarm', 5) is None
