"""tangentswarm #273: swarm-agents report counts a Codex round for each head that got a Codex
review, also when the worker posted its own "@codex review" (no round row was logged for it),
and a codex-result row names its repo. Fixture rows only, no network."""
import json
import threading

from tangentswarm import board, codexrounds as CR, eventdb, webhook as WH, workeragent as W

from test_webhook import Fake, codex_pr

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
T0 = 1_700_000_000
H = 3600


def pr(n):
    return {'number': n, 'state': 'OPEN', 'createdAt': '2023-11-14T22:13:20Z', 'mergedAt': None}


def stats(n, repo=TS):
    s = eventdb.store()
    return W.pr_stats(pr(n), repo, W.event_rows(s))


def test_a_pr_whose_only_ask_was_worker_posted_counts_one_round_to_pass():
    s = eventdb.store()
    W.log_start(7, TS, 'claude', 'p6launch', now=T0)
    # the worker posted "@codex review" itself: ask() saw it on GitHub and logged no round
    CR.result(7, 'a' * 40, 'clean', 'Codex clean', store=s, now=T0 + H, repo=TS)
    assert stats(7)['rounds_to_pass'] == 1
    (r,) = CR.rounds(7, s)
    assert r['repo'] == TS and r['actor'] == CR.UNLOGGED and json.loads(r['body'])['head'] == 'a' * 40


def test_a_logged_ask_and_a_worker_posted_ask_both_count():
    s = eventdb.store()
    W.log_start(8, TS, 'claude', 'p6launch', now=T0)
    CR.log_round(8, 'a' * 40, 'swarm-webhook', store=s, now=T0 + H, repo=TS)       # the swarm's ask
    CR.result(8, 'a' * 40, 'findings', '1 open Codex thread(s)', store=s, now=T0 + H, repo=TS)
    CR.result(8, 'b' * 40, 'clean', 'Codex clean', store=s, now=T0 + 2 * H, repo=TS)  # the worker's ask
    assert stats(8)['rounds_to_pass'] == 2
    assert [json.loads(r['body'])['round'] for r in CR.rounds(8, s)] == [1, 2]
    assert CR.round_count(8, TS, s) == 2


def test_a_duplicate_result_logs_no_second_round():
    s = eventdb.store()
    for _ in range(2):
        CR.result(9, 'a' * 40, 'clean', 'Codex clean', store=s, now=T0, repo=TS)
    assert CR.round_count(9, TS, s) == 1
    assert len(s.rows("event=? AND pr=9", (CR.RESULT,))) == 2


def test_two_result_writers_at_once_log_one_round():
    s = eventdb.store()
    go = threading.Barrier(4)

    def one():
        go.wait()
        CR.result(10, 'a' * 40, 'clean', 'Codex clean', store=s, now=T0, repo=TS)
    ts = [threading.Thread(target=one) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert CR.round_count(10, TS, s) == 1


def test_a_result_of_a_methodology_pr_does_not_count_for_the_tangentswarm_pr_with_the_same_number():
    s = eventdb.store()
    W.log_start(11, TS, 'claude', 'p6launch', now=T0)
    CR.log_round(11, 'a' * 40, 'swarm-webhook', store=s, now=T0 + H, repo=TS)
    CR.result(11, 'a' * 40, 'findings', '1 open Codex thread(s)', store=s, now=T0 + H, repo=TS)
    # methodology #11 with the same head: a clean pass there is not a pass of tangentswarm #11
    CR.result(11, 'a' * 40, 'clean', 'Codex clean', store=s, now=T0 + 2 * H, repo=METH)
    assert stats(11)['rounds_to_pass'] is None
    assert CR.round_count(11, TS, s) == 1 and CR.round_count(11, METH, s) == 1
    res = s.rows("event=? AND pr=11", (CR.RESULT,))
    assert [r['repo'] for r in res] == [TS, METH]
    rep = {(x['repo'], x['pr']): x for x in CR.report(days=7, store=s, now=T0 + 3 * H)}
    assert rep[(TS, 11)]['results'] == [(1, 'a' * 40, 'findings', '1 open Codex thread(s)')]
    assert rep[(METH, 11)]['results'] == [(1, 'a' * 40, 'clean', 'Codex clean')]


def test_an_old_result_row_with_no_repo_still_counts_by_its_head():
    s = eventdb.store()
    W.log_start(12, TS, 'claude', 'p6launch', now=T0)
    CR.log_round(12, 'a' * 40, 'swarm-webhook', store=s, now=T0 + H, repo=TS)
    s.add_event('codex', CR.RESULT, action='clean', pr=12, notes=['Codex clean'],
                detail={'head': 'a' * 40, 'status': 'clean', 'detail': ''}, now=T0 + H)
    assert stats(12)['rounds_to_pass'] == 1


def test_the_webhook_writes_the_repo_on_the_result_and_the_worker_posted_round():
    ex = Fake(col=board.AUTO_REVIEW, full=codex_pr(clean=True))
    ex.run(WH.Action('codex', 47, args={'repo': TS}))
    s = eventdb.store()
    (res,) = s.rows("event=? AND pr=47", (CR.RESULT,))
    assert res['repo'] == TS
    assert CR.round_count(47, TS, s) == 1 and CR.round_count(47, CR.REPO, s) == 0


def test_a_result_after_the_swarms_own_ask_logs_no_extra_round():
    s = eventdb.store()
    CR.ask(13, 'a' * 40, 't', {}, repo=TS, sh=lambda argv: None, store=s)
    CR.result(13, 'a' * 40, 'clean', 'Codex clean', store=s, repo=TS)
    assert CR.round_count(13, TS, s) == 1


# -- Codex on PR #380: a carried clean result is not a Codex review of the head ---------------

from test_codexcarry import A, B, C, marker, patches, receipt  # noqa: E402
from test_codexcarry import pr as cpr  # noqa: E402


class Fake6(Fake):
    def card(self, n):
        return ('ITEM6', self.col)


def test_a_carried_clean_result_logs_no_round_even_when_replayed():
    s = eventdb.store()
    CR.log_round(14, A, 'swarm-webhook', store=s, repo=TS)
    CR.log_carry(14, B, A, 'P1', 'swarm-webhook', store=s, repo=TS)
    for _ in range(3):  # a replay or a duplicate event of the carried head
        Fake6(col=board.AUTO_REVIEW, full=cpr(head=B, comments=[receipt(A), marker(B, A)])).run(
            WH.Action('codex', 14, args={'repo': TS}))
    assert CR.round_count(14, TS, s) == 1
    res = s.rows("event=? AND pr=14", (CR.RESULT,))
    assert len(res) == 3 and all(json.loads(r['body'])['reviewed'] is False for r in res)


def test_the_next_same_patch_head_still_carries_from_the_codex_reviewed_head():
    s = eventdb.store()
    CR.log_round(15, A, 'swarm-webhook', store=s, repo=TS)
    CR.log_carry(15, B, A, 'P1', 'swarm-webhook', store=s, repo=TS)
    Fake6(col=board.AUTO_REVIEW, full=cpr(head=B, comments=[receipt(A), marker(B, A)])).run(
        WH.Action('codex', 15, args={'repo': TS}))
    from tangentswarm import codexcarry
    assert codexcarry.last_head(15, TS, s) == A
    full = cpr(head=C, comments=[receipt(A), marker(B, A)])
    calls = []
    res = CR.ask(15, C, 'test', full, repo=TS, sh=calls.append, store=s, patch_of=patches({A: 'P1', C: 'P1'}))
    assert res['kind'] == 'carry' and CR.round_count(15, TS, s) == 1


def test_a_carried_head_that_codex_then_reviews_itself_is_a_round():
    s = eventdb.store()
    CR.log_round(16, A, 'swarm-webhook', store=s, repo=TS)
    CR.log_carry(16, B, A, 'P1', 'swarm-webhook', store=s, repo=TS)
    Fake6(col=board.AUTO_REVIEW, full=cpr(head=B, comments=[receipt(A), marker(B, A), receipt(B)])).run(
        WH.Action('codex', 16, args={'repo': TS}))
    assert CR.round_count(16, TS, s) == 2
