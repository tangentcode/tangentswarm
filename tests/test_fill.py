"""tangentswarm #144: what is left of the one fill routine. tangentswarm #381: the old fill
(fill.plan, the pull and the promote) is gone; the Staging place moves the cards. No network:
the board and the gate are fakes."""
import pytest

from tangentswarm import board, fill, promoted as P, webhook as W

from test_advance import pr

pytestmark = pytest.mark.usefixtures('codex_reads')  # tangentswarm #154: conftest.py

HR, ST, RD, IP = board.HUMAN_REVIEW, board.STAGING, board.READY, board.IN_PROGRESS


def cols(hr=0, st=0, rd=0):
    return {HR: [pr(100 + i, HR) for i in range(hr)], ST: [pr(200 + i, ST) for i in range(st)],
            RD: [pr(300 + i, RD) for i in range(rd)]}


def item_move(frm, to):
    return {'action': 'edited', 'sender': {'login': W.MICHAL},
            'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': board.PROJECT_ID},
            'changes': {'field_value': {'field_node_id': board.STATUS_FIELD, 'from': {'id': board.OPTION[frm]},
                                        'to': {'id': board.OPTION[to]}}}}


def test_staged_names_the_ready_prs_with_a_gate_pass_at_their_head():
    c = cols(0, 0, 2)
    head = c[RD][0]['head']
    assert fill.staged(c, {('#300', head[:8])}) == {300}
    assert fill.staged(c, {('#300', 'x' * 8)}) == set()  # a pass for another head
    assert fill.staged(c, None) == set()


def test_a_staged_ready_pr_queues_no_cascade(tmp_path):
    log = tmp_path / 'gate.log'
    head = pr(300, RD)['head']
    log.write_text(f"2026-12-06T10:00:00Z\tapply\t#300\t{head[:8]}\tPASS\tfail=-\n")
    p = P.Promoter.__new__(P.Promoter)
    p.g, p.last_hr, p.cascade_at, p.last_main = {'LOG': str(log)}, 0, 0.0, None
    assert p.cascade_due(cols(0, 0, 1), False, now=10 ** 6) is None


def test_a_reject_runs_the_cascade_and_relays():
    assert [a.kind for a in W.classify('projects_v2_item', item_move(HR, IP))] == ['cascade', 'reject']
