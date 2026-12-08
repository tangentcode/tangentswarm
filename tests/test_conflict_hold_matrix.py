"""State matrix of the #157 changes to promoted.py (matrix rule #243).

tangentswarm #157 (platform #591): a merge to main (main_pass) rechecks Human Review, the
Staging PR and the Ready PRs already on staging. tangentswarm #381: the promote fast path
(head_check, merge_hold) is gone with the old fill; the Staging place moves the cards.

Axes:
  - Human Review column: empty, partly full (1), full (3: no cap since #210, so "full" is
    any count and must not change the outcome).
  - the PR at the head of Ready: unlabeled or human-review, staged at its head (main_pass).
Project 4 only: main_pass acts on P.REPO (platform). A Project 6 PR never reaches it (its
merge is p6merge, which already refuses CONFLICTING), so there is no Project 6 row.
"""
import itertools

import pytest

from tangentswarm import board, mainmerge as M, promoted as P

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
    monkeypatch.setattr(board, 'item_human_review', lambda item: 'human-review' in (item.get('labels') or []))


def board_(hr, label):
    hrs = [dict(number=10 + k, head=f'{10 + k:040d}', item=f'I{10 + k}') for k in range(hr)]
    return {HR: hrs, ST: [dict(number=5, head=H5, item='I5', labels=[label] if label else [])]}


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
