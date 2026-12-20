"""Carry a clean Codex result to a new head with the same patch (tangentswarm #162). No
network: the patch reads are fakes, gh is a list that records calls."""
import json
import time

import pytest

from tangentswarm import ghretry
from tangentswarm import advance, board, codexcarry as CC, codexrounds as CR, p6merge, tick, watchdog
from tangentswarm import webhook as W

from test_webhook import Fake

A, B, C = 'a' * 40, 'b' * 40, 'c' * 40
CODEX = {'login': 'chatgpt-codex-connector'}
SWARM = {'login': 'tangentstorm'}
OTHER = 'tangentcode/tangentswarm'


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def receipt(head):
    return {'author': CODEX, 'body': f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{head[:10]}`",
            'createdAt': iso(time.time() - 3600)}


def summary(head, findings=False):
    st = {'code_review': {'commit_sha': head, 'status': 'completed',
                          'has_any_findings': findings, 'has_unresolved_findings': findings}}
    return {'author': CODEX, 'body': f'<!-- codex-review-state:v1 {json.dumps(st)} -->', 'createdAt': iso(time.time() - 3600)}


def marker(head, frm, author=SWARM):
    return {'author': author, 'body': CC.body(head, frm, 'p'), 'createdAt': iso(time.time())}


def pr(head=B, comments=(), threads=(), reviews=()):
    return {'headRefOid': head, 'state': 'OPEN', 'baseRefName': 'main',
            'reviewThreads': {'nodes': list(threads)}, 'reviews': {'nodes': list(reviews)},
            'comments': {'nodes': list(comments)},
            'commits': {'nodes': [{'commit': {'committedDate': iso(time.time() - 60)}}]}}


def thread(head, resolved=False):
    return {'id': 'T', 'isResolved': resolved, 'isOutdated': False,
            'comments': {'nodes': [{'author': CODEX, 'originalCommit': {'oid': head}}]}}


def patches(table):
    """A patch_of fake: the patch id of each head from table, with the reads it got."""
    reads = []

    def of(repo, base, head):
        reads.append((repo, base, head))
        return table.get(head)
    of.reads = reads
    return of


def ask(full, head=B, repo=CR.REPO, table=None, calls=None, **kw):
    calls = [] if calls is None else calls
    of = patches(table if table is not None else {A: 'P1', B: 'P1', C: 'P1'})
    res = CR.ask(7, head, 'test', full, repo=repo, sh=calls.append, patch_of=of, **kw)
    return res, calls, of


def rows(event):
    from tangentswarm import eventdb
    return eventdb.store().rows("stage='event' AND event=?", (event,))


# -- the ask: carry or a review ---------------------------------------------------------

def test_same_patch_as_a_clean_head_carries_instead_of_asking():
    CR.log_round(7, A, 'test')
    res, calls, of = ask(pr(comments=[receipt(A)]))
    assert res['kind'] == 'carry' and not res['posted'] and 'skipped: same patch' in res['why']
    (call,) = calls
    assert call[:5] == ghretry.comment_argv(CR.REPO, 7, '')[:5] and ghretry.comment_body(call) != CR.ASK
    assert json.loads(CC.MARK_RE.search(ghretry.comment_body(call)).group(1)) == {'head': B, 'from': A, 'patch': 'P1'}
    (r,) = rows(CR.CARRY)
    assert r['action'] == 'skipped: same patch' and json.loads(r['body'])['from'] == A and r['repo'] == CR.REPO
    assert len(CR.rounds(7)) == 1  # a carry is not a round
    assert tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, B))
    assert of.reads == [(CR.REPO, 'main', A), (CR.REPO, 'main', B)]


def test_another_patch_gets_a_codex_review():
    CR.log_round(7, A, 'test')
    res, calls, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1', B: 'P2'})
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and rows(CR.CARRY) == []


def test_a_carry_at_the_round_limit_is_still_a_carry_and_not_a_needs_input():
    # tangentswarm #183: a carry is not a round, so the limit does not stop it
    for k in range(CR.LIMIT - 1):
        CR.log_round(7, f'{k:040x}', 'test')
    CR.log_round(7, A, 'test')
    sent = []
    res, calls, _ = ask(pr(comments=[receipt(A)]), route=lambda *a, **k: sent.append(a) or True)
    assert res['kind'] == 'carry' and len(calls) == 1 and calls[0][-1] != CR.ASK and sent == []
    assert CR.round_count(7) == CR.LIMIT


def test_another_patch_at_the_round_limit_goes_to_needs_input_and_never_asks():
    # tangentswarm #790: the limit counts the rounds after the last clean pass (A, round 1)
    CR.log_round(7, A, 'test')
    for k in range(CR.LIMIT):
        CR.log_round(7, f'{k:040x}', 'test')
    sent = []
    res, calls, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1', B: 'P2'},
                        route=lambda *a, **k: sent.append(a) or True)
    assert res['kind'] == 'limit' and calls == [] and len(sent) == 1 and rows(CR.CARRY) == []


def test_another_patch_after_a_clean_last_round_gets_a_review_not_the_limit():
    # tangentswarm #790 (platform#1081): the last of LIMIT rounds was clean, so no round since
    # the clean pass counts and the new patch gets a Codex review
    for k in range(CR.LIMIT - 1):
        CR.log_round(7, f'{k:040x}', 'test')
    CR.log_round(7, A, 'test')
    sent = []
    res, calls, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1', B: 'P2'},
                        route=lambda *a, **k: sent.append(a) or True)
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and sent == []


def test_findings_on_the_last_head_get_a_review_and_no_patch_read():
    CR.log_round(7, A, 'test')
    res, calls, of = ask(pr(comments=[summary(A, findings=True)]))
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and of.reads == []


def test_no_codex_result_on_the_last_head_gets_a_review():
    CR.log_round(7, A, 'test')
    res, calls, of = ask(pr())
    assert res['kind'] == 'ask' and of.reads == []


def test_an_unknown_patch_gets_a_review():
    CR.log_round(7, A, 'test')
    res, _, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1', B: None})
    assert res['kind'] == 'ask'


def test_an_open_codex_thread_on_an_older_head_gets_a_review():
    CR.log_round(7, A, 'test')
    old = 'd' * 40
    res, _, _ = ask(pr(comments=[receipt(A)], threads=[thread(old)]))
    assert res['kind'] == 'ask'


def test_the_last_head_is_the_latest_round_not_an_older_clean_one():
    CR.log_round(7, A, 'test', now=time.time() - 600)
    CR.log_round(7, C, 'test', now=time.time() - 300)  # C: Codex has not answered it
    res, _, of = ask(pr(comments=[receipt(A)]))
    assert res['kind'] == 'ask' and of.reads == []


def test_a_chain_of_carries_compares_with_the_codex_reviewed_head():
    CR.log_round(7, A, 'test', now=time.time() - 600)
    res, _, _ = ask(pr(comments=[receipt(A)]), now=time.time() - 300)
    assert res['kind'] == 'carry'
    res, calls, of = ask(pr(head=C, comments=[receipt(A), marker(B, A)]), head=C)
    assert res['kind'] == 'carry' and of.reads[0][2] == A
    assert json.loads(CC.MARK_RE.search(ghretry.comment_body(calls[-1])).group(1))['from'] == A


def test_a_dry_run_does_not_post_or_log_a_carry():
    CR.log_round(7, A, 'test')
    res, calls, _ = ask(pr(comments=[receipt(A)]), dry=True)
    assert res['kind'] == 'carry' and calls == [] and rows(CR.CARRY) == []


# class 3: record the outcome, not the attempt
def test_a_failed_marker_post_records_no_carry_and_the_next_pass_tries_again():
    CR.log_round(7, A, 'test')

    def fail(argv):
        raise RuntimeError('gh pr comment...: HTTP 502')
    with pytest.raises(RuntimeError):
        CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=fail, patch_of=patches({A: 'P', B: 'P'}))
    assert rows(CR.CARRY) == [] and not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, B))
    res, calls, _ = ask(pr(comments=[receipt(A)]))
    assert res['kind'] == 'carry' and len(calls) == 1


# class 5: a duplicate event with a stale read
def test_a_second_poster_with_a_stale_read_does_not_carry_or_ask_again():
    CR.log_round(7, A, 'test')
    stale = pr(comments=[receipt(A)])  # read before the marker was posted
    t0 = time.time()
    first, c1, _ = ask(stale, now=t0)
    second, c2, _ = ask(stale, now=t0 + 5)
    assert first['kind'] == 'carry' and len(c1) == 1
    assert second['kind'] == 'skip' and c2 == [] and len(rows(CR.CARRY)) == 1


def test_an_unseen_carry_turns_into_a_codex_retry_after_the_wait():
    CR.log_round(7, A, 'test')
    t0 = time.time()
    ask(pr(comments=[receipt(A)]), now=t0)
    res, calls, _ = ask(pr(), now=t0 + CR.ASK_WAIT + 1)  # the marker fell out of the read
    assert res['kind'] == 'retry' and ghretry.comment_body(calls[-1]) == CR.ASK


# class 4: keys by repo
def test_the_same_pr_number_in_another_repo_does_not_carry():
    CR.log_round(7, A, 'test', repo=CR.REPO)
    res, calls, of = ask(pr(comments=[receipt(A)]), repo=OTHER)
    assert res['kind'] == 'ask' and of.reads == [] and calls[-1][4] == f'repos/{OTHER}/issues/7/comments'


def test_a_carry_in_one_repo_is_not_a_carry_in_another():
    CR.log_round(7, A, 'test', repo=OTHER)
    ask(pr(comments=[receipt(A)]), repo=OTHER)
    assert len(rows(CR.CARRY)) == 1 and rows(CR.CARRY)[0]['repo'] == OTHER
    assert CR.asks_logged(7, B, repo=CR.REPO) == []


# -- the patch id -----------------------------------------------------------------------

def f(name, patch, status='modified', **kw):
    return dict(filename=name, status=status, patch=patch, changes=1, **kw)


def test_the_patch_id_ignores_line_numbers_only():
    one = [f('a.py', '@@ -10,3 +10,4 @@ def g():\n x\n+y\n z')]
    moved = [f('a.py', '@@ -40,3 +40,4 @@ def h():\n x\n+y\n z')]
    ctx = [f('a.py', '@@ -40,3 +40,4 @@\n x\n+y\n w')]
    edit = [f('a.py', '@@ -10,3 +10,4 @@\n x\n+Y\n z')]
    assert CC.normalize(one) == CC.normalize(moved)
    assert CC.normalize(one) not in (CC.normalize(ctx), CC.normalize(edit), None)
    assert CC.normalize(one + [f('b.py', '+q')]) == CC.normalize([f('b.py', '+q')] + one)


def test_a_patch_github_does_not_give_in_full_is_unknown():
    assert CC.normalize([dict(filename='x.png', status='modified', changes=0)]) is None
    assert CC.normalize([dict(filename='big.json', status='modified', changes=9000)]) is None
    assert CC.normalize([f(f'f{i}', '+x') for i in range(CC.MAX_FILES)]) is None
    assert CC.normalize(None) is None
    assert CC.normalize([dict(filename='n.py', previous_filename='o.py', status='renamed', changes=0)])


class R:
    def __init__(self, code, out):
        self.returncode, self.stdout = code, out


def test_patch_reads_the_compare_of_the_head_against_the_base():
    seen = []
    files = [f('a.py', '+x')]
    pid = CC.patch(CR.REPO, 'main', B, sh=lambda argv: seen.append(argv) or R(0, json.dumps({'files': files})))
    assert pid == CC.normalize(files) and seen == [['gh', 'api', f'repos/{CR.REPO}/compare/main...{B}']]
    assert CC.patch(CR.REPO, 'main', B, sh=lambda argv: R(1, '')) is None
    assert CC.patch(CR.REPO, 'main', B, sh=lambda argv: R(0, 'not json')) is None


# -- the readers ------------------------------------------------------------------------

def test_a_carried_head_is_clean_for_every_reader():
    full = pr(comments=[receipt(A), marker(B, A)])
    assert advance.codex_decision(full)[0] == 'clean' and 'carried' in advance.codex_decision(full)[1]
    assert advance.codex_decision(full, carry=False)[0] == 'pending'
    assert tick.codex_status(full)[0] == 'clean' and tick.codex_reviewed_head(full)
    assert CR.answered(full) and CR.ask(7, B, 'test', full, sh=lambda a: None)['kind'] == 'skip'


def test_a_marker_from_another_author_or_head_is_not_clean():
    assert advance.codex_decision(pr(comments=[receipt(A), marker(B, A, author={'login': 'mallory'})]))[0] == 'pending'
    assert advance.codex_decision(pr(comments=[receipt(A), marker(C, A)]))[0] == 'pending'


def test_a_marker_from_a_head_that_is_not_codex_clean_is_not_clean():
    assert advance.codex_decision(pr(comments=[summary(A, findings=True), marker(B, A)]))[0] == 'pending'
    assert advance.codex_decision(pr(comments=[marker(B, A)]))[0] == 'pending'
    assert tick.codex_status(pr(comments=[marker(B, A)]))[0] == 'pending'


def test_codex_findings_on_the_head_win_over_a_carry():
    full = pr(comments=[receipt(A), marker(B, A), summary(B, findings=True)])
    assert advance.codex_decision(full)[0] == 'findings' and tick.codex_status(full)[0] == 'findings'


def test_the_watchdog_takes_a_carry_as_the_answer():
    t = time.time()
    ask_c = {'author': SWARM, 'body': '@codex review', 'createdAt': iso(t - 7200)}
    facts = watchdog.codex_facts(pr(comments=[ask_c, receipt(A), marker(B, A)]))
    assert facts['reply'] and watchdog.codex_wait(facts, t) is None
    facts = watchdog.codex_facts(pr(comments=[ask_c, receipt(A)]))
    assert watchdog.codex_wait(facts, t)[0] == 'silent'


def test_p6merge_reads_the_summary_of_the_carried_from_head():
    assert p6merge.codex_problem(pr(comments=[summary(A), marker(B, A)]), B) is None
    assert p6merge.codex_problem(pr(comments=[receipt(A), marker(B, A)]), B) is not None


def test_the_marker_is_ours_and_never_relayed():
    assert W.ours(CC.body(B, A, 'p'))


# -- the callers ------------------------------------------------------------------------

def test_webhook_handoff_with_the_same_patch_queues_the_minbot_check_and_no_ask(monkeypatch):
    monkeypatch.setattr(CC, 'patch', patches({A: 'P', B: 'P'}))
    CR.log_round(541, A, 'test')
    ex = Fake(col=board.AUTO_REVIEW, full=pr(comments=[receipt(A)]))
    ex.run(W.Action('handoff', 541, args={'push': True}))
    assert not any(ghretry.comment_body(c) == CR.ASK for c in ex.calls)
    assert any(CC.MARK in (ghretry.comment_body(c) or '') for c in ex.calls)
    assert ex.queued == [['--minbot', '541']] and ex.cascades


def test_webhook_handoff_with_another_patch_asks_codex(monkeypatch):
    monkeypatch.setattr(CC, 'patch', patches({A: 'P', B: 'Q'}))
    CR.log_round(541, A, 'test')
    ex = Fake(col=board.AUTO_REVIEW, full=pr(comments=[receipt(A)]))
    ex.run(W.Action('handoff', 541, args={'push': True}))
    assert any(ghretry.comment_body(c) == CR.ASK for c in ex.calls) and ex.queued == []


def test_the_stop_hook_carries_moves_the_card_and_runs_the_minbot_check(monkeypatch):
    from tangentswarm import stophook
    monkeypatch.setattr(CC, 'patch', patches({A: 'P', B: 'P'}))
    moves, calls, ran, out = [], [], [], []
    monkeypatch.setattr(stophook, 'move_card', lambda g, item, col, sh, n, sleep=None, expect=None: moves.append((col, list(ran))))
    CR.log_round(7, A, 'test')
    stophook._hand(7, 'ITEM', board.IN_PROGRESS, B, pr(comments=[receipt(A)]), f'x@{B}', {}, calls.append,
                   False, out.append, lambda n: ran.append(n) or 'pass', True, {}, lambda k: None, lambda: True)
    assert not any(ghretry.comment_body(c) == CR.ASK for c in calls) and any(CC.MARK in (ghretry.comment_body(c) or '') for c in calls)
    assert moves == [(board.AUTO_REVIEW, [])] and ran == [7]  # the move first, then the MinBot check
    assert 'carried the clean codex result forward (skipped: same patch as aaaaaaaa' in out[-1].lower()
