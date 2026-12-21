"""One "@codex review" per PR head SHA (tangentswarm #63): every poster goes through
codexrounds.ask(), which is idempotent on (repo, PR, head) and retries only after a
"Something went wrong" reply or a timeout. No network: gh is a list that records calls."""
import json
import threading
import time

import pytest

from tangentswarm import ghretry
from tangentswarm import board, codexrounds as CR, eventdb, tick, webhook as W

from test_webhook import Fake, codex_pr

H = 'a' * 40
ASK = ghretry.comment_argv(CR.REPO, 7, '@codex review')
CODEX = {'login': 'chatgpt-codex-connector'}


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def full(head=H, comments=(), reviews=(), committed=None):
    pr = codex_pr(head)
    pr['comments'] = {'nodes': list(comments)}
    pr['reviews'] = {'nodes': list(reviews)}
    if committed is not None:
        pr['commits'] = {'nodes': [{'commit': {'committedDate': iso(committed)}}]}
    return pr


def ask(pr=None, now=None, **kw):
    calls = kw.pop('calls', [])
    res = CR.ask(7, H, 'test', pr or full(), sh=calls.append, now=now, **kw)
    return res, calls


def rows(event):
    return eventdb.store().rows("stage='event' AND event=?", (event,))


def test_the_first_ask_is_posted_and_logged_with_its_head_and_repo():
    res, calls = ask()
    assert res['posted'] and res['kind'] == 'ask' and res['round'] == 1 and calls == [ASK]
    (r,) = rows(CR.ROUND)
    assert json.loads(r['body'])['head'] == H and r['repo'] == CR.REPO and r['pr'] == 7
    assert tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, H))


def test_a_second_ask_for_the_same_head_is_skipped_while_pending():
    t0 = time.time()
    ask(now=t0)
    res, calls = ask(now=t0 + 60)
    assert not res['posted'] and calls == [] and 'still pending' in res['why']
    assert len(rows(CR.ROUND)) == 1 and rows(CR.RETRY) == []


def test_a_new_head_is_a_new_round():
    ask()
    res = CR.ask(7, 'b' * 40, 'test', full('b' * 40), sh=lambda a: None)
    assert res['posted'] and res['kind'] == 'ask' and res['round'] == 2


def test_skip_when_codex_reviewed_the_head():
    review = {'author': CODEX, 'commit': {'oid': H}, 'submittedAt': iso(time.time())}
    res, calls = ask(full(reviews=[review]))
    assert not res['posted'] and calls == [] and 'answered' in res['why']


def test_skip_when_a_codex_receipt_names_the_head():
    receipt = {'author': CODEX, 'body': f"Reviewed commit {H[:8]}. Didn't find any major issues.",
               'createdAt': iso(time.time())}
    res, calls = ask(full(comments=[receipt]))
    assert not res['posted'] and calls == []


def test_skip_when_a_codex_review_of_the_head_is_running():
    state = json.dumps({'code_review': {'commit_sha': H, 'status': 'running'}})
    c = {'author': CODEX, 'body': f'<!-- codex-review-state:v1 {state} -->', 'createdAt': iso(time.time())}
    res, calls = ask(full(comments=[c]))
    assert not res['posted'] and calls == [] and 'running' in res['why']


def test_a_person_ask_on_github_after_the_head_counts_as_pending():
    now = time.time()
    c = {'author': {'login': 'tangentstorm'}, 'body': '@codex review', 'createdAt': iso(now - 120)}
    res, calls = ask(full(comments=[c], committed=now - 600), now=now)
    assert not res['posted'] and calls == [] and 'still pending' in res['why']


def test_an_ask_before_the_head_commit_does_not_count():
    now = time.time()
    c = {'author': {'login': 'tangentstorm'}, 'body': '@codex review', 'createdAt': iso(now - 900)}
    res, _ = ask(full(comments=[c], committed=now - 600), now=now)
    assert res['posted'] and res['kind'] == 'ask'


def test_an_old_once_key_counts_as_an_ask():
    st = tick.State(tick.STATE_DIR / 'state.json')
    st.mark(CR.once_key(7, H))
    res, calls = ask(state=st)
    assert not res['posted'] and calls == []


def test_retry_after_something_went_wrong_is_logged_and_not_a_new_round():
    t0 = time.time() - 120
    ask(now=t0)
    err = {'author': CODEX, 'body': 'Something went wrong. Try again later.', 'createdAt': iso(t0 + 30)}
    res, calls = ask(full(comments=[err]), now=t0 + 60)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK] and res['round'] == 1
    (r,) = rows(CR.RETRY)
    assert json.loads(r['body'])['head'] == H and 'Something went wrong' in json.loads(r['body'])['why']
    assert len(CR.rounds(7)) == 1
    # the retry is the latest ask: the same error reply does not trigger another one
    res, calls = ask(full(comments=[err]), now=t0 + 90)
    assert not res['posted'] and calls == []


def test_retry_after_the_timeout_only():
    t0 = time.time()
    ask(now=t0)
    assert not ask(now=t0 + CR.ASK_WAIT - 1)[0]['posted']
    res, calls = ask(now=t0 + CR.ASK_WAIT)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK]
    assert not ask(now=t0 + CR.ASK_WAIT + 60)[0]['posted']


def test_no_silent_retry_keeps_one_ask_for_a_head_that_codex_never_answers():
    """tangentswarm #534: the periodic Auto Review check asks a head once."""
    t0 = time.time()
    ask(now=t0, no_silent_retry=True)
    res, calls = ask(now=t0 + CR.ASK_WAIT, no_silent_retry=True)
    assert not res['posted'] and res['kind'] == 'skip' and calls == [] and 'asked once' in res['why']
    assert rows(CR.RETRY) == [] and len(CR.rounds(7)) == 1


def test_no_silent_retry_still_retries_after_something_went_wrong():
    t0 = time.time() - 120
    ask(now=t0, no_silent_retry=True)
    err = {'author': CODEX, 'body': 'Something went wrong. Try again later.', 'createdAt': iso(t0 + 30)}
    res, calls = ask(full(comments=[err]), now=t0 + 60, no_silent_retry=True)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK]


def test_the_callers_guard_is_checked_before_the_first_post():
    """Codex on PR #543 (class 1): a card that left its column gets no ask and no round."""
    seen = []
    res, calls = ask(still=lambda: seen.append(1) or False, guard_first=True)
    assert seen == [1] and not res['posted'] and res['kind'] == 'skip' and calls == []
    assert 'card changed' in res['why'] and rows(CR.ROUND) == []
    assert not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, H))
    res, calls = ask(still=lambda: True, guard_first=True)  # nothing was recorded, so the next try asks
    assert res['posted'] and res['kind'] == 'ask' and calls == [ASK]


def test_the_callers_guard_is_checked_before_a_retry_post():
    t0 = time.time()
    ask(now=t0)
    res, calls = ask(now=t0 + CR.ASK_WAIT, still=lambda: False, guard_first=True)
    assert not res['posted'] and calls == [] and rows(CR.RETRY) == []


def test_without_guard_first_the_guard_is_for_a_retry_only():
    """The handoff callers: the card can be on its way to Auto Review at the first post."""
    seen = []
    res, calls = ask(still=lambda: seen.append(1) or False)
    assert res['posted'] and seen == [] and calls == [ASK]


def test_a_skip_does_not_read_the_callers_guard():
    """A pending ask costs no card read on each pass."""
    t0 = time.time()
    ask(now=t0)
    seen = []
    res, calls = ask(now=t0 + 60, still=lambda: seen.append(1) or True, guard_first=True)
    assert not res['posted'] and seen == [] and calls == []


def test_a_dry_run_decides_but_posts_and_records_nothing():
    res, calls = ask(dry=True)
    assert res['kind'] == 'ask' and not res['posted'] and calls == [] and rows(CR.ROUND) == []


def test_retry_only_never_makes_a_first_ask():
    res, calls = ask(retry_only=True)
    assert not res['posted'] and calls == []


def test_a_stale_read_of_another_head_is_skipped():
    res, calls = ask(full('c' * 40))
    assert not res['posted'] and calls == []


def test_the_same_pr_number_in_two_repos_does_not_collide():
    ask()
    calls = []
    res = CR.ask(7, H, 'test', full(), repo='tangentcode/tangentswarm', sh=calls.append)
    assert res['posted'] and res['round'] == 1 and calls[0] == ghretry.comment_argv('tangentcode/tangentswarm', 7, '@codex review')
    assert CR.once_key(7, H, 'tangentcode/tangentswarm') == f"codex-request:tangentcode/tangentswarm#7@{H}"


def test_concurrent_posters_post_once():
    """Two asks in the same second (platform#441): the lock makes the second see the first."""
    calls, go = [], threading.Barrier(4)

    def slow(argv):
        time.sleep(0.2)
        calls.append(argv)

    def one():
        go.wait()
        CR.ask(7, H, 'test', full(), sh=slow)
    ts = [threading.Thread(target=one) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert calls == [ASK] and len(rows(CR.ROUND)) == 1


def test_the_webhook_handoff_skips_a_head_the_stop_hook_already_asked_for():
    CR.ask(9, H, 'stop-hook', full(), sh=lambda a: None)
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(), isDraft=False))
    ex.run(W.Action('handoff', 9, 'new head', dict(head=H, push=True)))
    assert not any(ghretry.comment_body(c) == '@codex review' for c in ex.calls)
    assert any('no Codex ask' in d and 'still pending' in d for d in ex.done)


def test_the_webhook_retries_on_a_something_went_wrong_reply():
    t0 = time.time() - 300
    CR.ask(9, H, 'stop-hook', full(), sh=lambda a: None, now=t0)
    err = {'author': CODEX, 'body': 'Something went wrong.', 'createdAt': iso(t0 + 60)}
    ex = Fake(col=board.AUTO_REVIEW, full=full(comments=[err]))
    ex.run(W.Action('codex', 9, 'Codex comment (summary or receipt)'))
    assert ghretry.comment_argv(W.REPO, 9, '@codex review') in ex.calls
    assert len(rows(CR.RETRY)) == 1


def test_a_pending_codex_comment_with_no_earlier_ask_posts_nothing():
    ex = Fake(col=board.AUTO_REVIEW, full=full())
    ex.run(W.Action('codex', 9, 'Codex comment (summary or receipt)'))
    assert not any(ghretry.comment_body(c) == '@codex review' for c in ex.calls)


def test_the_once_key_refresh_keeps_the_callers_unsaved_state():
    """Codex on PR #92: the refresh replaced the tick's whole state and lost its unsaved
    screen hashes. Only the once-keys on disk are merged in."""
    st = tick.State(tick.STATE_DIR / 'state.json')
    other = tick.State(tick.STATE_DIR / 'state.json')
    other.mark(CR.once_key(7, H))  # another process asked for this head
    st.data['screens']['pane-1'] = 'unsaved-hash'
    res, calls = ask(state=st)
    assert not res['posted'] and calls == []
    assert st.data['screens'] == {'pane-1': 'unsaved-hash'} and st.done(CR.once_key(7, H))


def test_no_ask_or_retry_on_a_closed_or_merged_pr():
    """Codex on PR #92: a late Codex error reply restarted asks on stopped work."""
    for state in ('CLOSED', 'MERGED'):
        res, calls = ask(dict(full(), state=state))
        assert not res['posted'] and calls == [] and state.lower() in res['why']
    t0 = time.time() - 300
    ask(now=t0)
    err = {'author': CODEX, 'body': 'Something went wrong.', 'createdAt': iso(t0 + 60)}
    res, calls = ask(dict(full(comments=[err]), state='CLOSED'))
    assert not res['posted'] and calls == [] and rows(CR.RETRY) == []


def test_the_webhook_does_not_retry_on_a_stopped_card():
    t0 = time.time() - 300
    CR.ask(9, H, 'stop-hook', full(), sh=lambda a: None, now=t0)
    err = {'author': CODEX, 'body': 'Something went wrong.', 'createdAt': iso(t0 + 60)}
    for col in (board.DONE, board.CANCELED, board.BLOCKED, board.NEEDS_INPUT):
        ex = Fake(col=col, full=full(comments=[err]))
        ex.run(W.Action('codex', 9, 'Codex comment (summary or receipt)'))
        assert not any(ghretry.comment_body(c) == '@codex review' for c in ex.calls) and any(col in d for d in ex.done)
    ex = Fake(col=board.AUTO_REVIEW, full=dict(full(comments=[err]), state='CLOSED'))
    ex.run(W.Action('codex', 9, 'Codex comment (summary or receipt)'))
    assert not any(ghretry.comment_body(c) == '@codex review' for c in ex.calls) and rows(CR.RETRY) == []


def test_again_asks_once_more_on_a_head_codex_already_answered():
    """tangentswarm #120: the worker says the head is done (a finding it found already fixed):
    one more ask, a retry of the head; a second one waits for the answer."""
    t0 = time.time()
    answer = {'author': CODEX, 'body': f'Codex Review: Reviewed commit `{H[:10]}`', 'createdAt': iso(t0 - 600)}
    pr = full(comments=[answer], committed=t0 - 900)
    assert ask(pr, now=t0)[0]['why'] == 'Codex already answered this head'  # not forced: skipped
    res, calls = ask(pr, now=t0, again=True)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK]
    res, calls = ask(pr, now=t0 + 60, again=True)
    assert not res['posted'] and 'still pending' in res['why'] and calls == []
    later = full(comments=[answer, dict(answer, createdAt=iso(t0 + 120))], committed=t0 - 900)
    assert ask(later, now=t0 + 180, again=True)[0]['posted']  # Codex answered the re-ask


# -- tangentswarm #284: a GraphQL burst limit on the handoff -----------------------------------

LIMIT = 'gh: API rate limit already exceeded for user ID 2150613. (HTTP 403)'


def limited_sh(calls, fail, head=None):
    """A fake sh: the first fail[k] calls whose argv starts with key k raise a rate limit.
    The REST head read answers head[0] (a list: a test changes it during the backoff)."""
    left = dict(fail)
    head = head if head is not None else [H]

    def sh(argv):
        calls.append(argv)
        for k in left:
            if tuple(argv[:len(k)]) == k and left[k] > 0:
                left[k] -= 1
                raise RuntimeError(f"{' '.join(argv[:3])}...: {LIMIT}")
        if argv[-1] == '.state + " " + .head.sha':  # the REST recheck before a retry
            return f"open {head[0]}"
        if argv[-1] == '.draft':
            return 'true'
        return '{"id": "NEW"}'
    return sh


POST = ('gh', 'api', '-X', 'POST')


def test_a_rate_limited_ask_is_retried_and_recorded_once():
    calls, slept = [], []
    res = CR.ask(7, H, 'test', full(), sh=limited_sh(calls, {POST: 2}), sleep=slept.append)
    assert res['posted'] and res['round'] == 1 and calls.count(ASK) == 3 and calls[-1] == ASK
    assert slept == list(ghretry.BACKOFF[:2]) and len(rows(CR.ROUND)) == 1


# class 3: record the outcome, not the attempt
def test_an_ask_whose_rate_limit_holds_records_nothing_and_the_next_handoff_asks():
    from tangentswarm import gqlmeter
    calls = []
    try:
        CR.ask(7, H, 'test', full(), sh=limited_sh(calls, {POST: 99}), sleep=lambda s: None)
        raise AssertionError('no RateLimited')
    except gqlmeter.RateLimited:
        pass
    assert rows(CR.ROUND) == [] and not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, H))
    res, calls = ask()
    assert res['posted'] and res['kind'] == 'ask' and calls == [ASK]


def test_the_webhook_handoff_rides_out_a_graphql_burst_limit():
    """#175 on 2026-12-07: gh pr ready, the comment and the card move each hit the limit
    once. Each is tried again after a backoff; the handoff completes with one ask."""
    ex = Fake(col=board.IN_PROGRESS, full=dict(codex_pr(), isDraft=True))
    slept = []
    ex.gh_sleep = slept.append
    ex.sh = limited_sh(ex.calls, {('gh', 'pr', 'ready'): 1, ('gh', 'project', 'item-edit'): 1, POST: 1})
    ex.run(W.Action('handoff', 7, args={'head': H}))
    assert ex.errors == []
    ready = ['gh', 'pr', 'ready', '7', '-R', W.REPO]
    assert ex.calls.count(ready) == 2 and ex.calls.count(ASK) == 2
    assert [c[-1] for c in ex.calls if c[:3] == ['gh', 'project', 'item-edit']] == [board.OPTION[board.AUTO_REVIEW]] * 2
    assert len(rows(CR.ROUND)) == 1 and len(slept) == 3


def test_a_webhook_handoff_whose_limit_holds_fails_and_a_redelivery_asks_once():
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(), isDraft=False))
    ex.gh_sleep = lambda s: None
    ex.sh = limited_sh(ex.calls, {POST: 99})
    ex.run(W.Action('handoff', 7, args={'push': True}))
    # tangentswarm #308: a limit that holds is held for a replay after the reset, not an error
    assert ex.limited is not None and ex.errors == [] and rows(CR.ROUND) == []
    ex2 = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(), isDraft=False))
    ex2.run(W.Action('handoff', 7, args={'push': True}))
    ex2.run(W.Action('handoff', 7, args={'push': True}))  # a duplicate delivery (class 5)
    assert ex2.calls.count(ASK) == 1 and len(rows(CR.ROUND)) == 1


# class 1 (Codex on PR #329): the state a retry depends on is read again after the backoff

def test_an_ask_is_not_retried_after_the_head_changed_during_the_backoff():
    calls, head = [], [H]
    with pytest.raises(ghretry.Stale):
        CR.ask(7, H, 'test', full(), sh=limited_sh(calls, {POST: 1}, head), sleep=lambda s: head.__setitem__(0, 'b' * 40))
    assert calls.count(ASK) == 1 and rows(CR.ROUND) == []
    assert not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, H))


def test_a_handoff_move_is_not_retried_after_a_person_moved_the_card():
    """The first move is rate-limited; during the backoff Michal moves the card to Needs
    Input. The retry reads the item again and does not overwrite his move."""
    ex = Fake(col=board.IN_PROGRESS, full=dict(codex_pr(), isDraft=False))
    ex.gh_sleep = lambda s: setattr(ex, 'col', board.NEEDS_INPUT)
    ex.sh = limited_sh(ex.calls, {('gh', 'project', 'item-edit'): 1})
    ex.run(W.Action('handoff', 7, args={'head': H}))
    assert len([c for c in ex.calls if c[:3] == ['gh', 'project', 'item-edit']]) == 1
    assert ex.errors and 'Stale' in ex.errors[0] and ASK not in ex.calls


def test_mark_ready_is_not_retried_after_the_card_went_back_to_in_progress():
    """A card moved back to In Progress (a reject) is a draft on purpose: no second ready."""
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(), isDraft=True))
    ex.gh_sleep = lambda s: setattr(ex, 'col', board.IN_PROGRESS)
    ex.sh = limited_sh(ex.calls, {('gh', 'pr', 'ready'): 1})
    ex.run(W.Action('handoff', 7, args={'push': True}))
    assert ex.calls.count(['gh', 'pr', 'ready', '7', '-R', W.REPO]) == 1
    assert ex.errors and 'Stale' in ex.errors[0] and ASK not in ex.calls


def test_a_stale_retry_is_an_error_not_a_held_rate_limit():
    """A Stale is not held for a replay (tangentswarm #308): its text has no rate-limit words."""
    from tangentswarm import gqlmeter
    assert not gqlmeter.limited(ghretry.Stale('x')) and not gqlmeter.is_rate_limit(
        str(pytest.raises(ghretry.Stale, ghretry.retry, lambda: (_ for _ in ()).throw(RuntimeError(LIMIT)),
                          lambda s: None, still=lambda: False).value))


def test_an_ask_is_not_retried_after_the_card_moved_to_needs_input():
    ex = Fake(col=board.AUTO_REVIEW, full=dict(codex_pr(), isDraft=False))
    ex.gh_sleep = lambda s: setattr(ex, 'col', board.NEEDS_INPUT)
    ex.sh = limited_sh(ex.calls, {POST: 1})
    ex.run(W.Action('handoff', 7, args={'push': True}))
    assert ex.calls.count(ASK) == 1 and ex.errors and 'Stale' in ex.errors[0] and rows(CR.ROUND) == []


def tick_for(col, item='ITEM'):
    """A Tick with no hr-gate load: fake g with the card's live column in col[0]."""
    t = tick.Tick.__new__(tick.Tick)
    t.dry, t.did, t.notes, t.state = False, [], [], tick.State(tick.STATE_DIR / 'state.json')
    t.g = {'fetch': lambda n, refresh=False: dict(codex_pr(), isDraft=False, state='OPEN'),
           'card': lambda live: (item, col[0]), 'project_id': lambda: 'P', 'STATUS_FIELD': 'F',
           'gql': lambda q, **v: {'node': {'fieldValueByName': {'name': col[0], 'optionId': board.OPTION[col[0]]}}}}
    return t


def test_a_tick_ask_is_not_retried_after_the_card_moved_to_needs_input(monkeypatch):
    """Codex on PR #329: the tick handoff's ask is rate-limited; during the backoff a person
    moves the card to Needs Input. The retry reads the card again and posts nothing."""
    col, calls = [board.IN_PROGRESS], []
    fake = limited_sh(calls, {POST: 1})
    monkeypatch.setattr(tick, 'sh', lambda argv, check=False, timeout=300: fake(argv))
    t = tick_for(col)
    t.gh_sleep = lambda s: col.__setitem__(0, board.NEEDS_INPUT)
    pr = {'head': H, 'draft': False, 'item': 'ITEM', 'number': 7}
    with pytest.raises(ghretry.Stale):
        t.ready_for_review(7, pr, codex_pr())
    assert calls.count(ASK) == 1 and rows(CR.ROUND) == []
    assert not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, H))


def test_a_tick_ask_rides_out_a_rate_limit_while_the_card_stays(monkeypatch):
    col, calls, slept = [board.IN_PROGRESS], [], []
    fake = limited_sh(calls, {POST: 1})
    monkeypatch.setattr(tick, 'sh', lambda argv, check=False, timeout=300: fake(argv))
    t = tick_for(col)
    t.gh_sleep = slept.append
    t.ready_for_review(7, {'head': H, 'draft': False, 'item': 'ITEM', 'number': 7}, codex_pr())
    assert calls.count(ASK) == 2 and len(rows(CR.ROUND)) == 1 and slept == [ghretry.BACKOFF[0]]


# -- tangentswarm #823: the re-ask after a draft is marked ready goes out at once ---------------

WORKER = {'login': 'tangentstorm'}


def _drafted(t0, worker_ask=True, answer=True):
    """A head that a worker asked Codex about itself (on GitHub, not through ask()), and Codex
    answered; result() logged the round at the answer (actor UNLOGGED, #273)."""
    comments = []
    if worker_ask:
        comments.append({'author': WORKER, 'body': '@codex review', 'createdAt': iso(t0 - 700)})
    if answer:
        comments.append({'author': CODEX, 'body': f'Codex Review: Reviewed commit `{H[:10]}`',
                         'createdAt': iso(t0 - 600)})
        CR.result(7, H, 'clean', now=t0 - 5)  # logged a few seconds before the ready step
    else:
        CR.log_round(7, H, CR.UNLOGGED, now=t0 - 5)  # a legacy row with no answer in the read
    return full(comments=comments, committed=t0 - 900)


# (name, worker's own ask on GitHub, Codex answered, again, posted, kind or why)
REASK_MATRIX = [
    ('worker-ask-answered-again', True, True, True, True, 'retry'),
    ('codex-auto-answered-again', False, True, True, True, 'retry'),
    ('worker-ask-answered-not-again', True, True, False, False, 'Codex already answered this head'),
    ('worker-ask-unanswered-again', True, False, True, False, 'still pending'),
    ('worker-ask-unanswered-not-again', True, False, False, False, 'still pending'),
]


@pytest.mark.parametrize('name,worker_ask,answer,again,posted,want', REASK_MATRIX,
                         ids=[r[0] for r in REASK_MATRIX])
def test_the_round_logged_at_the_answer_is_not_a_pending_ask(name, worker_ask, answer, again, posted, want):
    """Class 3 (legacy state: the UNLOGGED round row of #273). Before the fix, the ready step's
    re-ask saw that row as an ask 0 min old and waited ASK_WAIT s."""
    t0 = time.time()
    pr = _drafted(t0, worker_ask, answer)
    res, calls = ask(pr, now=t0, again=again)
    assert res['posted'] is posted
    assert (res['kind'] == want) if posted else (want in res['why'])
    assert calls == ([ASK] if posted else [])
    assert len(rows(CR.RETRY)) == (1 if posted else 0)


def test_the_ready_reask_is_sent_once_then_pending_until_codex_answers():
    """Classes 2 and 5: a second ready step (a duplicate run) waits for the answer of the
    re-ask; the re-ask's own retry row is a pending ask."""
    t0 = time.time()
    pr = _drafted(t0)
    assert ask(pr, now=t0, again=True)[0]['posted']
    res, calls = ask(pr, now=t0 + CR.ASK_WAIT // 2, again=True)  # #321: read the wait
    assert not res['posted'] and 'still pending' in res['why'] and calls == []
    assert len(rows(CR.RETRY)) == 1


def test_two_ready_steps_at_once_post_one_reask():
    """Class 2 (concurrent callers): the ask lock serializes the decide-post-record."""
    t0 = time.time()
    pr = _drafted(t0)
    calls, out = [], []
    ts = [threading.Thread(target=lambda: out.append(CR.ask(7, H, 'test', pr, sh=calls.append, now=t0, again=True)))
          for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert calls == [ASK] and sorted(r['posted'] for r in out) == [False, True]


def test_a_logged_ask_by_the_swarm_still_counts_when_answered():
    """Only the UNLOGGED rows are left out: a round that ask() logged keeps its ask time."""
    t0 = time.time()
    CR.log_round(7, H, 'worker-mcp', now=t0 - 30)
    assert CR.asks_logged(7, H, answered=True) == [t0 - 30]
    CR.result(7, H, 'clean', now=t0 - 5)  # a round is logged already: no UNLOGGED row
    assert CR.asks_logged(7, H, answered=True) == [t0 - 30]


def test_an_unlogged_row_of_another_repo_or_head_is_not_read():
    """Class 4: the same PR number in another repo, and another head."""
    t0 = time.time()
    CR.log_round(7, H, CR.UNLOGGED, now=t0, repo='tangentcode/tangentswarm')
    CR.log_round(7, 'b' * 40, CR.UNLOGGED, now=t0)
    assert CR.asks_logged(7, H) == [] and CR.asks_logged(7, H, answered=True) == []
    CR.log_round(7, H, CR.UNLOGGED, now=t0)
    assert CR.asks_logged(7, H) == [t0] and CR.asks_logged(7, H, answered=True) == []
