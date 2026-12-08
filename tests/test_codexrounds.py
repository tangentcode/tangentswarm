"""Codex rounds (tangentswarm #40 item 7; the limit of 10 rounds is tangentswarm #183, see
test_codex_round_limit.py), and the hr-gate re-run on an edit of a Staging PR (item 5)."""
import json

from tangentswarm import ghretry
from tangentswarm import board, codexrounds as CR, tick, webhook as W

from test_webhook import Fake, codex_pr


def test_every_round_up_to_the_limit_is_posted_and_logged():
    calls, st, sent = [], tick.State(tick.STATE_DIR / 'state.json'), []
    for k in range(1, 13):
        CR.ask(7, f'{k:040d}', 'test', {}, sh=calls.append, state=st, route=lambda *a: sent.append(a) or True)
    assert len(calls) == CR.LIMIT == 10
    assert calls[0] == ghretry.comment_argv(CR.REPO, 7, '@codex review')
    assert st.done(f"codex-request:7@{10:040d}") and not st.done(f"codex-request:7@{11:040d}")
    rows = CR.rounds(7)
    assert len(rows) == 10 and json.loads(rows[-1]['body'])['round'] == 10 and rows[-1]['source'] == 'codex'
    assert len(sent) == 2  # heads 11 and 12 each went to Needs Input, never to Codex


def test_the_report_lists_the_prs_with_most_rounds_and_what_round_1_missed():
    sh = lambda argv: None  # noqa: E731
    CR.ask(5, 'a' * 40, 't', {}, sh=sh)
    CR.result(5, 'a' * 40, 'clean', 'Codex clean')
    for h in ('b', 'c', 'd'):
        CR.ask(6, h * 40, 't', {}, sh=sh)
    CR.result(6, 'b' * 40, 'findings', '2 open Codex thread(s)')
    CR.result(6, 'c' * 40, 'findings', '1 open Codex thread(s)')
    CR.result(6, 'd' * 40, 'clean', 'Codex clean')
    rep = CR.report(days=7)
    assert [r['pr'] for r in rep] == [6, 5] and rep[0]['rounds'] == 3
    assert rep[0]['results'][0] == (1, 'b' * 40, 'findings', '2 open Codex thread(s)')
    assert rep[0]['results'][2][2] == 'clean'
    assert CR.report(days=7, now=__import__('time').time() + 30 * 86400) == []


def test_the_webhook_handoff_logs_a_round_and_codex_results_are_logged():
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(), isDraft=False))
    ex.run(W.Action('handoff', 9, 'new head', dict(head='a' * 40, push=True)))
    assert ghretry.comment_argv(W.REPO, 9, '@codex review') in ex.calls
    assert len(CR.rounds(9)) == 1
    ex = Fake(col=board.AUTO_REVIEW, full=codex_pr(findings=True))
    ex.run(W.Action('codex', 9))
    from tangentswarm import eventdb
    res = eventdb.store().rows("event=? AND pr=9", (CR.RESULT,))
    assert len(res) == 1 and res[0]['action'] == 'findings'


def test_an_edit_of_a_staging_pr_runs_the_cascade_not_hr_gate():
    p = {'action': 'edited', 'repository': {'full_name': W.REPO}, 'sender': {'login': 'bob'},
         'pull_request': {'number': 7, 'draft': False, 'base': {'ref': 'main'}}}
    assert [a.kind for a in W.classify('pull_request', p)] == ['edited']
    ex = Fake(col=board.STAGING)  # tangentswarm #381: only the Staging place moves its PR out
    ex.run(W.Action('edited', 7, 'PR body edited'))
    assert ex.queued == [] and ex.cascades == [1]
    ex = Fake(col=board.READY)
    ex.run(W.Action('edited', 7, 'PR body edited'))
    assert ex.queued == [] and ex.cascades == [1]
