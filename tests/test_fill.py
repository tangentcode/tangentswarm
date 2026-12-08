"""tangentswarm #144: one fill routine for Human Review, Staging and Ready, top down, the same
for every trigger. No network: the board and the gate are fakes."""
import pytest

from tangentswarm import board, fill, flow, promoted as P, webhook as W

from test_advance import CascadeGate, cascade, pr
from test_refill import TEMPLATE_BODY, G, Scratch, make, pull, ready_card

pytestmark = pytest.mark.usefixtures('codex_reads', 'staging_floor')  # tangentswarm #154, #321: conftest.py

HR, ST, RD, IP = board.HUMAN_REVIEW, board.STAGING, board.READY, board.IN_PROGRESS


def cols(hr=0, st=0, rd=0):
    return {HR: [pr(100 + i, HR) for i in range(hr)], ST: [pr(200 + i, ST) for i in range(st)],
            RD: [pr(300 + i, RD) for i in range(rd)]}


def item_move(frm, to):
    return {'action': 'edited', 'sender': {'login': W.MICHAL},
            'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': board.PROJECT_ID},
            'changes': {'field_value': {'field_node_id': board.STATUS_FIELD, 'from': {'id': board.OPTION[frm]},
                                        'to': {'id': board.OPTION[to]}}}}


@pytest.mark.parametrize('hr,st,flying,want', [
    (0, 0, 0, (0, 0, 2)),   # both empty: pull two for Staging; nothing goes straight to Human Review
    (0, 2, 0, (2, 0, 0)),   # Staging full: both may leave (by label); no pull until they do
    (5, 0, 0, (0, 0, 2)),   # tangentswarm #210: Human Review's count changes nothing (no cap)
    (2, 1, 0, (1, 0, 1)),   # Staging short by one
    (0, 0, 3, (0, 0, 0)),   # pulls in flight count
    (3, 6, 0, (6, 0, 0)),   # over the target: never negative
])
def test_the_plan_has_no_human_review_target(hr, st, flying, want):
    pl = fill.plan(cols(hr, st), flying, staging_target=2)
    assert (pl.promote, pl.direct, pl.pull) == want
    assert not hasattr(fill, 'HR_TARGET')


def test_a_pulled_pr_always_lands_in_staging():
    for c in (cols(0, 0), cols(1, 0), cols(0, 1), cols(9, 2)):
        assert fill.landing(c) == ST


def test_a_staged_ready_pr_is_never_the_top_or_pulled_again(monkeypatch):
    """tangentswarm #210: an unlabeled PR leaves Staging for Ready, where the owner bot merges
    it. Its head has a gate pass, so the pull does not take it back into Staging."""
    c = {RD: [pr(3, RD), pr(4, RD)], ST: []}
    gated = {('#3', pr(3, RD)['head'][:8]): 1.0}
    assert fill.staged(c, gated) == {3}
    assert fill.top(c, staged={3})['number'] == 4
    monkeypatch.setattr(P, 'PULL', True)
    assert P.needs_pull(c, None, {3}) and not P.needs_pull({RD: [pr(3, RD)]}, None, {3})
    assert fill.staged({RD: [dict(pr(3, RD), head='9' * 40)]}, gated) == set()  # a new head is not staged


# -- Human Review and Staging both empty -----------------------------------------------------------

def test_both_empty_the_pulled_ready_prs_all_land_in_staging(monkeypatch):
    """tangentswarm #210: no pulled PR goes straight to Human Review any more."""
    g = G(files=('docs/x.md',), body=TEMPLATE_BODY)
    f = make(g)
    prs = {n: ready_card(n) for n in (7, 8, 9)}
    for n in (7, 8, 9):
        f.advance(pull(n), prs, scratch=Scratch())
    assert g.moves == [('I7', ST), ('I8', ST), ('I9', ST)] and flow.load_pulls() == []
    assert [a[1] for a in g.logged] == [7, 8, 9]  # each one gets its gate pass line
    assert f.did[0] == 'did: #7 Ready -> Staging (pre-merged tip in work; no gate re-run)'


def test_both_empty_the_cascade_pulls_only_for_staging(monkeypatch, tmp_path):
    out, pulled = cascade(monkeypatch, tmp_path, {HR: [], RD: [pr(n, RD) for n in (4, 5, 6, 7, 8)]}, CascadeGate())
    assert pulled == [4, 5]  # the pick order: the two Staging slots
    assert not any('straight to Human Review' in l for l in out)
    assert 'would run hr-gate --apply 4 (Ready -> Staging when it passes)' in out


def test_an_empty_human_review_queues_nothing_by_itself():
    """tangentswarm #210: Human Review has no target. A cascade is queued for a Staging gap with
    a Ready PR to pull, or for a main move; never for the Human Review count."""
    p = P.Promoter.__new__(P.Promoter)
    p.g, p.last_hr, p.cascade_at, p.last_main = {}, 1, 0.0, None
    assert not P.needs_promotion(cols(0, 0))
    assert p.cascade_due(cols(0, 2, 0), False, now=10 ** 6) is None
    assert p.cascade_due(cols(0, 0, 1), False, now=10 ** 6) == \
        f'Staging 0/{fill.STAGING_TARGET} and Ready has a PR to pull'  # #321: the configured target
    p.cascade_at = 10 ** 6
    assert p.cascade_due(cols(0, 0, 1), False, now=10 ** 6 + 1) is None  # not again before CASCADE_EMPTY_HR
    p.last_main = 'm'
    assert p.cascade_due(cols(0, 2, 0), True, now=10 ** 6 + 1) == 'main moved'


def test_a_staged_ready_pr_queues_no_cascade(tmp_path):
    log = tmp_path / 'gate.log'
    head = pr(300, RD)['head']
    log.write_text(f"2026-12-06T10:00:00Z\tapply\t#300\t{head[:8]}\tPASS\tfail=-\n")
    p = P.Promoter.__new__(P.Promoter)
    p.g, p.last_hr, p.cascade_at, p.last_main = {'LOG': str(log)}, 0, 0.0, None
    assert p.cascade_due(cols(0, 0, 1), False, now=10 ** 6) is None


# -- Staging full -----------------------------------------------------------------------------------

def test_a_full_staging_moves_on_and_pulls_nothing_yet():
    c = cols(0, 2, 3)
    assert P.needs_promotion(c) and fill.plan(c, staging_target=2).promote == 2
    assert fill.plan(c, staging_target=2).pull == 0


# -- a reject ---------------------------------------------------------------------------------------

def test_a_reject_runs_the_fill_and_relays():
    assert [a.kind for a in W.classify('projects_v2_item', item_move(HR, IP))] == ['cascade', 'reject']


# -- a merge ----------------------------------------------------------------------------------------

def test_a_merge_pulls_for_the_staging_gap_only(monkeypatch):
    monkeypatch.setattr(P, 'PULL', True)
    c = cols(1, 1, 3)
    pl = fill.plan(c, staging_target=2)
    assert P.needs_promotion(c) and (pl.promote, pl.direct, pl.pull) == (1, 0, 1)
    assert P.needs_pull(c, None)


# -- a direct move from Staging to Human Review ----------------------------------------------------

def test_a_hand_move_from_staging_to_human_review_refills_staging():
    assert [a.kind for a in W.classify('projects_v2_item', item_move(ST, HR))] == ['cascade']
    c = cols(2, 1, 2)
    pl = fill.plan(c, staging_target=2)
    assert (pl.promote, pl.direct, pl.pull) == (1, 0, 1)
    assert fill.landing(c) == ST


def test_the_cascade_pulls_one_after_a_hand_move_from_staging(monkeypatch, tmp_path):
    c = {HR: [pr(1, HR), pr(2, HR)], ST: [pr(3, ST)], RD: [pr(n, RD) for n in (8, 9)]}
    out, pulled = cascade(monkeypatch, tmp_path, c, CascadeGate())
    assert pulled == [8] and 'would run hr-gate --apply 8 (Ready -> Staging when it passes)' in out


# -- only the top Ready PR (Michal 2026-11-18 2:09 PM ET) ------------------------------------------

def test_the_top_is_the_first_ready_pr_in_the_pick_order_not_in_a_pull():
    c = {RD: [pr(5, RD), pr(4, RD, draft=True), pr(3, RD), pr(9, RD, rank=board.FAST_TRACK)]}
    assert fill.top(c)['number'] == 9
    assert fill.top(c, {9})['number'] == 3
    assert fill.top({RD: []}) is None


def test_a_top_conflict_fixes_only_the_top_in_place_and_the_fill_waits(monkeypatch, tmp_path):
    c = {HR: [], RD: [pr(n, RD) for n in (4, 5, 6)]}
    out, pulled = cascade(monkeypatch, tmp_path, c, CascadeGate(), main_dirty={4, 5})
    assert pulled == []
    assert 'NEEDS_FIX #4 f4.ts' in out and not any(('#5' in l or '#6' in l) and 'STALL' not in l for l in out)
    assert any(l.startswith('fill: #4 (the top Ready PR) is fixed in place (pre-merging): the fill waits')
               for l in out)
