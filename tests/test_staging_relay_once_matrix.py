"""tangentswarm #744: the Merging place sends a worker a failure report once per head and
reason. The same failure on the same head moves the card, but the worker does not get the
same report again. A new head or a new reason is a new report.

STATE_MATRIX: the column the card leaves (Staging, or Auto Review for a PR refused at
entry) x the board (Project 4: tangentcode/platform, Project 6: tangentcode/tangentswarm).
The change reads no feature flag."""
import json

import pytest

from tangentswarm import board
from tangentswarm import flow as FL
from tangentswarm import stagingplace as S

H, H2 = 'a' * 40, 'b' * 40
P4, P6 = 'tangentcode/platform', 'tangentcode/tangentswarm'
REASON = f"local tests on {H[:8]} failed: mcp exited 1"

STATE_MATRIX = [(frm, repo) for frm in (board.STAGING, board.AUTO_REVIEW) for repo in (P4, P6)]


class F:
    """The flow.Flow part send_back uses: fail, with the relays that went out."""

    def __init__(self, boom=False):
        self.did, self.sent, self.moved, self.boom = [], [], [], boom

    def fail(self, p, reason, relay=None, text=None, send=True):
        if self.boom:
            raise RuntimeError('board write failed')
        self.moved.append((p['number'], p['col']))
        if send:
            self.sent.append((p['number'], text))
        self.did.append(f"#{p['number']} -> In Progress: {reason}")
        return True


def place(f, repo, now=1000, dry=False):
    g = {'place_comment': lambda repo, n, head, body: None}
    return S.Place(g, f, dry_run=dry, out=lambda line: None, now=lambda: now, repo=repo)


def card(n=5, head=H):
    return dict(number=n, head=head, item=f'I{n}', branch=f'b{n}')


@pytest.mark.parametrize('frm,repo', STATE_MATRIX)
def test_the_same_failure_on_the_same_head_is_relayed_once(frm, repo):
    f = F()
    assert place(f, repo).send_back(card(), REASON, frm=frm) == board.IN_PROGRESS
    # the next pass is a new Place: the record is read from place.json (it re-entered on the same head)
    assert place(f, repo, now=5000).send_back(card(), REASON, frm=frm) == board.IN_PROGRESS
    assert len(f.sent) == 1 and REASON in f.sent[0][1]
    assert f.moved == [(5, frm), (5, frm)]  # the card still leaves each time


@pytest.mark.parametrize('frm,repo', STATE_MATRIX)
def test_a_new_head_or_a_new_reason_is_relayed_again(frm, repo):
    f = F()
    place(f, repo).send_back(card(), REASON, frm=frm)
    place(f, repo).send_back(card(), 'local tests on aaaaaaaa failed: web exited 1', frm=frm)
    place(f, repo).send_back(card(head=H2), 'local tests on aaaaaaaa failed: web exited 1', frm=frm)
    assert len(f.sent) == 3


@pytest.mark.parametrize('frm,repo', STATE_MATRIX)
def test_the_record_is_kept_by_repo_and_pr(frm, repo):
    """Class 4: the same PR number in the other repo is another worker."""
    f = F()
    other = P6 if repo == P4 else P4
    place(f, repo).send_back(card(), REASON, frm=frm)
    place(f, other).send_back(card(), REASON, frm=frm)
    place(f, repo).send_back(card(6), REASON, frm=frm)
    assert [n for n, _ in f.sent] == [5, 5, 6]
    assert set(S.load()['relayed']) == {f"{repo}#5", f"{other}#5", f"{repo}#6"}


def test_a_count_of_minutes_waited_is_the_same_failure():
    f = F()
    place(f, P4).send_back(card(), "the gate waited 61 min on worker jobs only (shots)")
    place(f, P4).send_back(card(), "the gate waited 75 min on worker jobs only (shots)")
    assert len(f.sent) == 1


def test_a_failed_move_records_no_relay():
    """Class 3: the relay is recorded only after fail went through; the next pass sends it."""
    with pytest.raises(RuntimeError):
        place(F(boom=True), P4).send_back(card(), REASON)
    assert 'relayed' not in S.load()
    f = F()
    place(f, P4).send_back(card(), REASON)
    assert len(f.sent) == 1


def test_a_dry_run_records_nothing():
    f = F()
    place(f, P4, dry=True).send_back(card(), REASON)
    assert f.sent == [] and 'relayed' not in S.load()
    place(f, P4).send_back(card(), REASON)
    assert len(f.sent) == 1


def test_a_legacy_place_record_with_no_relay_record_relays():
    """Class 3 (legacy state): a place.json of an older version has no 'relayed' key."""
    S.PATH.write_text(json.dumps({'waiting': {}, 'current': None}))
    f = F()
    place(f, P4).send_back(card(), REASON)
    assert len(f.sent) == 1


def test_old_records_go_after_relay_keep(monkeypatch):
    monkeypatch.setattr(S, 'RELAY_KEEP', 100)
    f = F()
    place(f, P4, now=1000).send_back(card(), REASON)
    place(f, P4, now=1050).send_back(card(6), REASON)
    assert set(S.load()['relayed']) == {f"{P4}#5", f"{P4}#6"}
    place(f, P4, now=1120).send_back(card(7), REASON)
    assert set(S.load()['relayed']) == {f"{P4}#6", f"{P4}#7"}


def test_flow_fail_with_send_false_moves_the_card_and_relays_nothing(monkeypatch, tmp_path):
    from tangentswarm import moves
    f = FL.Flow(dry_run=False, out=lambda line: None, g={})
    moved, relayed = [], []
    monkeypatch.setattr(FL.board, 'move_card', lambda g, item, col, **kw: moved.append((item, col)))
    monkeypatch.setattr(moves, 'log_move', lambda *a, **kw: None)
    monkeypatch.setattr(FL, 'drop_pull', lambda n: None)
    monkeypatch.setattr(FL.Flow, 'to_worker', lambda self, p, text, path: relayed.append(text) or (False, 'ok'))
    p = dict(card(), col=board.STAGING)
    assert f.fail(p, REASON, relay='staging', text='T', send=False) is True
    assert moved == [('I5', board.IN_PROGRESS)] and relayed == []
    assert not (tmp_path / 'relay-5-staging.md').exists()
    assert f.fail(p, REASON, relay='staging', text='T') is True
    assert relayed == ['T'] and (tmp_path / 'relay-5-staging.md').read_text() == 'T\n'


@pytest.mark.parametrize('frm,repo', STATE_MATRIX)
def test_a_reason_seen_before_on_the_head_is_not_relayed_again(frm, repo):
    """Codex on PR #748: failures A, B, then A again on one head relay A once and B once."""
    f = F()
    a, b = REASON, 'the gate failed: 2 mergeable onto main'
    for why in (a, b, a, b):
        place(f, repo).send_back(card(), why, frm=frm)
    assert [t for _, t in f.sent if a in t] and len(f.sent) == 2
    place(f, repo).send_back(card(head=H2), a, frm=frm)  # a new head starts a new list
    assert len(f.sent) == 3 and S.load()['relayed'][f"{repo}#5"]['sigs'] == [S.relay_sig(a)]


def test_a_record_with_one_sig_is_still_read():
    """Legacy state: a record of the first version of #744 has 'sig', not 'sigs'."""
    S.PATH.write_text(json.dumps({'waiting': {}, 'current': None, 'relayed': {
        f"{P4}#5": {'head': H, 'sig': S.relay_sig(REASON), 'at': 1000}}}))
    f = F()
    place(f, P4).send_back(card(), REASON)
    place(f, P4).send_back(card(), 'the gate failed: x')
    place(f, P4).send_back(card(), REASON)
    assert len(f.sent) == 1
    assert S.load()['relayed'][f"{P4}#5"]['sigs'] == [S.relay_sig(REASON), S.relay_sig('the gate failed: x')]
