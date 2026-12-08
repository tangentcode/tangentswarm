"""State matrix of the #157 changes to promoted.py (matrix rule #243).

tangentswarm #157 (platform #591): the promote fast path (head_check) holds a head that lacks
its preview-branch resolution and reads GitHub's mergeability once before each move; a merge
to main (main_pass) rechecks Human Review too.

Axes:
  - Human Review column: empty, partly full (1), full (3: no cap since #210, so "full" is
    any count and must not change the outcome).
  - the Staging PR's label: human-review (to Human Review) or none (to Ready).
  - GitHub's answer: MERGEABLE, CONFLICTING, DIRTY, UNKNOWN.
  - the PR at the head of Ready: unlabeled or human-review, staged at its head (main_pass).
  - the pre-merge record: none, a worker resolution with the PR ahead open, or gone.
  - the feature flag SWARM_STAGING_PLACE: off and on (on: no re-gate of a Staging head).
Project 4 only: the fast path and main_pass act on P.REPO (platform). A Project 6 PR never
reaches them (its merge is p6merge, which already refuses CONFLICTING), so there is no
Project 6 row.
"""
import itertools

import pytest

from tangentswarm import board, flow, mainmerge as M, promoted as P

H5, H6, H7 = '5' * 40, '6' * 40, '7' * 40
HR, ST, RD = board.HUMAN_REVIEW, board.STAGING, board.READY
LOG = ''.join(f"2026-11-19T12:01:49-05:00\tapply\t#{n}\t{str(n) * 8}\tPASS\tfail=-\tcaller=x\n" for n in (5, 7))
MERGE = {'MERGEABLE': ('MERGEABLE', 'CLEAN'), 'CONFLICTING': ('CONFLICTING', 'DIRTY'),
         'DIRTY': ('MERGEABLE', 'DIRTY'), 'UNKNOWN': ('UNKNOWN', 'UNKNOWN')}


class G(dict):
    def __init__(self, tmp_path, merge):
        super().__init__()
        (tmp_path / 'hr.log').write_text(LOG)
        self.moves = []
        m, s = MERGE[merge]
        self.update(LOG=str(tmp_path / 'hr.log'), read_queue_file=lambda: [],
                    gql=lambda q, **v: {'repository': {'p5': dict(number=5, state='OPEN', isDraft=False, headRefOid=H5,
                                                                  mergeable=m, mergeStateStatus=s)}},
                    move=lambda i, c: self.moves.append((i, c)), log=lambda *a: None,
                    OPT={HR: 'x', ST: 'y', RD: 'z'})  # the Ready move needs the option ids (#210)


@pytest.fixture(autouse=True)
def no_git(monkeypatch):
    monkeypatch.setattr(P.Promoter, '_pair_clean', lambda self, a, b: True)
    monkeypatch.setattr(board, 'item_human_review', lambda item: 'human-review' in (item.get('labels') or []))


def board_(hr, label):
    hrs = [dict(number=10 + k, head=f'{10 + k:040d}', item=f'I{10 + k}') for k in range(hr)]
    return {HR: hrs, ST: [dict(number=5, head=H5, item='I5', labels=[label] if label else [])]}


FAST = list(itertools.product((0, 1, 3), ('human-review', None), MERGE, ('off', 'on')))


@pytest.mark.parametrize('hr, label, merge, flag', FAST)
def test_fast_path_moves_only_a_head_github_says_is_clean(tmp_path, monkeypatch, hr, label, merge, flag):
    if flag == 'on':
        monkeypatch.setenv('SWARM_STAGING_PLACE', '1')
    g = G(tmp_path, merge)
    p = P.Promoter(g=g)
    cols = board_(hr, label)
    moved = p.fast_path(cols, reread=lambda: cols)
    if merge == 'MERGEABLE':
        assert moved == [5] and g.moves == [('I5', HR if label else RD)]
        return
    assert moved == [] and g.moves == []
    (_, _, why), = p.left
    if merge == 'UNKNOWN':
        assert why.startswith(P.SOON) and (5, H5) not in p.waited  # retried on the next poll
    else:
        assert why.startswith('conflicts with main') and (5, H5) in p.waited
    assert p.regate() == []  # never an hr-gate re-run for a merge wait, flag on or off


RESOLVED = list(itertools.product(('open-hr', 'open-ready', 'open-staging', 'gone'), ('human-review', None),
                                  ('off', 'on')))


@pytest.mark.parametrize('ahead, label, flag', RESOLVED)
def test_a_head_without_its_resolution_waits_while_the_pr_ahead_is_on_the_board(tmp_path, monkeypatch,
                                                                                ahead, label, flag):
    if flag == 'on':
        monkeypatch.setenv('SWARM_STAGING_PLACE', '1')
    flow.set_premerge(5, dict(head=H5, base=f"{'m' * 12} #6@{'6' * 12}", vbranch='b5-premerge', tip='c' * 40,
                              status='ready', seed='f' * 40))
    g = G(tmp_path, 'MERGEABLE')
    p = P.Promoter(g=g)
    cols = board_(1, label)
    six = dict(number=6, head=H6, item='I6')
    if ahead != 'gone':
        cols.setdefault({'open-hr': HR, 'open-ready': RD, 'open-staging': ST}[ahead], []).append(six)
    moved = p.fast_path(cols, reread=lambda: cols)
    if ahead == 'gone':
        assert 5 in moved
        return
    assert 5 not in moved and ('I5', HR) not in g.moves and ('I5', RD) not in g.moves
    why = next(w for n, _, w in p.left if n == 5)
    assert why.startswith('needs main merge') and '#6' in why
    assert all(n != 5 for n, _, _ in p.regate())


class Scratch:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


MAIN_PASS = list(itertools.product((0, 1, 3), ('human-review', None), (True, False)))


@pytest.mark.parametrize('hr, ready_label, staged', MAIN_PASS)
def test_a_main_move_rechecks_human_review_staging_and_staged_ready(tmp_path, monkeypatch, hr, ready_label, staged):
    g = G(tmp_path, 'MERGEABLE')
    g['ScratchRepo'] = Scratch
    p = P.Promoter(g=g)
    seen = []
    monkeypatch.setattr(M, 'recheck', lambda prs, main, *a, **k: seen.append(
        sorted((q['number'], q.get('col') or ST) for q in prs)) or [])
    monkeypatch.setattr(P, 'read_details', lambda gql, ns: {})
    cols = board_(hr, 'human-review')
    cols[RD] = [dict(number=7, head=H7 if staged else '9' * 40, item='I7',
                     labels=[ready_label] if ready_label else [])]
    p.main_pass(cols, [], 'm' * 40)
    want = [(5, ST)] + [(10 + k, HR) for k in range(hr)] + ([(7, RD)] if staged else [])
    assert seen == [sorted(want)]
