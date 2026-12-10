"""A failed Codex review leads to a new ask (tangentswarm #490).

Codex tells a review it could not complete by editing its review-state summary comment to
"status":"failed". codexrounds.ask() then asks again, with a retry limit (FAIL_RETRIES) and a
backoff (FAIL_BACKOFF * 2**k), and sends the PR to Needs Input once per head when the retries
are used up. The webhook reacts to the edited comment; the Auto Review check is in
test_codex_failed_matrix.py. No network: gh is a list that records calls."""
import json
import time

import pytest

from tangentswarm import board, codexrounds as CR, codexsummary as S, eventdb, ghretry, tick, webhook as W

from test_webhook import Fake, codex_pr

H = 'a' * 40
CODEX = {'login': 'chatgpt-codex-connector'}
ASK = ghretry.comment_argv(CR.REPO, 7, '@codex review')
OTHER = 'tangentcode/methodology'


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def summary(status, at, head=H, created=None):
    """Codex's summary comment, first posted at created and last edited at at."""
    st = {'code_review': {'commit_sha': head, 'status': status,
                          'has_any_findings': False if status == 'completed' else None,
                          'has_unresolved_findings': False if status == 'completed' else None}}
    return {'author': CODEX, 'body': f'<!-- codex-review-state:v1 {json.dumps(st)} -->',
            'createdAt': iso(created if created is not None else at - 7200), 'updatedAt': iso(at)}


def full(*comments, head=H):
    pr = codex_pr(head)
    pr['comments'] = {'nodes': list(comments)}
    return pr


def gh(calls, live=('open', H)):
    """A fake gh: the REST head read answers live; every other call is recorded."""
    def sh(argv):
        if argv[:2] == ['gh', 'api'] and '-X' not in argv:
            return ' '.join(live)
        calls.append(argv)
    return sh


def ask(pr, now, repo=CR.REPO, live=('open', H), **kw):
    calls = kw.pop('calls', [])
    res = CR.ask(7, H, 'test', pr, repo=repo, sh=gh(calls, live), now=now, **kw)
    return res, calls


def retries():
    return eventdb.store().rows("stage='event' AND event=?", (CR.RETRY,))


# -- the summary parser ---------------------------------------------------------------------

def test_a_failed_summary_is_pending_and_its_time_is_the_edit():
    t = time.time()
    c = summary('failed', t, created=t - 9000)
    assert S.result(c['body'], H) == S.PENDING
    is_codex = lambda c: c['author']['login'].startswith('chatgpt-codex')  # noqa: E731
    assert S.failed_at([c], H, is_codex) == pytest.approx(int(t), abs=1)
    assert S.failed_at([c], 'b' * 40, is_codex) is None  # another head
    assert S.failed_at([dict(c, author={'login': 'bob'})], H, is_codex) is None  # not Codex
    assert S.failed_at([summary('running', t), summary('completed', t)], H, is_codex) is None


# -- the ask ----------------------------------------------------------------------------------

def test_a_failed_summary_after_the_last_ask_leads_to_a_new_ask_after_the_backoff():
    t0 = time.time() - 3600
    ask(full(), t0)  # the first ask
    f = t0 + 60
    pr = full(summary('failed', f))
    res, calls = ask(pr, f + CR.FAIL_BACKOFF - 1)
    assert not res['posted'] and calls == [] and 'backoff' in res['why']
    res, calls = ask(pr, f + CR.FAIL_BACKOFF)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK]
    (r,) = retries()
    assert json.loads(r['body'])['why'].startswith(CR.FAILED_WHY) and len(CR.rounds(7)) == 1


@pytest.mark.parametrize('status', ['running', 'completed'])
def test_a_running_or_completed_summary_leads_to_no_new_ask(status):
    t0 = time.time() - 3600
    ask(full(), t0)
    res, calls = ask(full(summary(status, t0 + 60)), t0 + 60 + CR.FAIL_BACKOFF * 2 ** CR.FAIL_RETRIES)
    assert not res['posted'] and calls == [] and retries() == []


def test_a_failure_from_before_the_last_ask_is_no_reason_to_ask_again():
    """Class 5: a late or repeated event of an old failure: the ask after it is still pending."""
    t0 = time.time() - 3600
    pr = full(summary('failed', t0 - 60))
    ask(full(), t0)
    res, calls = ask(pr, t0 + CR.FAIL_BACKOFF * 2 ** CR.FAIL_RETRIES)
    assert not res['posted'] and calls == [] and 'still pending' in res['why']


def test_the_same_failure_seen_twice_asks_once():
    """Class 5: the edit event and the periodic check both see one failure."""
    t0 = time.time() - 3600
    ask(full(), t0)
    f = t0 + 60
    pr = full(summary('failed', f))
    first, _ = ask(pr, f + CR.FAIL_BACKOFF)
    second, calls = ask(pr, f + CR.FAIL_BACKOFF + 5)
    assert first['posted'] and not second['posted'] and calls == [] and len(retries()) == 1


def test_a_failure_of_codexs_own_trigger_is_retried_with_retry_only():
    """#489: the review trigger was "Draft marked ready", so no ask of ours was known."""
    f = time.time() - 3600
    res, calls = ask(full(summary('failed', f)), f + CR.FAIL_BACKOFF, retry_only=True)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK]


def test_the_backoff_doubles_and_the_retries_end_in_one_needs_input(monkeypatch):
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 2)
    sent = []
    route = lambda n, repo, q, branch: sent.append((n, repo, q)) or True  # noqa: E731
    t = time.time() - 86400
    ask(full(), t)
    for k in range(CR.FAIL_RETRIES):
        f = t + 60
        pr = full(summary('failed', f))
        res, _ = ask(pr, f + CR.FAIL_BACKOFF * 2 ** k - 1, route=route)
        assert not res['posted'] and 'backoff' in res['why']
        res, calls = ask(pr, f + CR.FAIL_BACKOFF * 2 ** k, route=route)
        assert res['posted'] and calls == [ASK]
        t = f + CR.FAIL_BACKOFF * 2 ** k
    pr = full(summary('failed', t + 60))
    res, calls = ask(pr, t + 60 + CR.FAIL_BACKOFF * 2 ** CR.FAIL_RETRIES, route=route)
    assert not res['posted'] and calls == [] and res.get('gave_up') and res['kind'] == 'skip'
    assert len(sent) == 1 and sent[0][:2] == (7, CR.REPO) and "couldn't complete" in sent[0][2]
    res, calls = ask(pr, t + 99999, route=route)
    assert calls == [] and len(sent) == 1  # once per head
    assert len(retries()) == CR.FAIL_RETRIES


def test_a_failed_needs_input_is_tried_again_on_the_next_pass(monkeypatch):
    """Class 3: the once-key is marked only after the Needs Input report went through."""
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 0)
    t0 = time.time() - 3600
    ask(full(), t0)
    pr = full(summary('failed', t0 + 60))
    tries = []

    def broken(*a):
        tries.append(a)
        raise OSError('down')
    res, _ = ask(pr, t0 + 600, route=broken)
    assert not res['sent'] and 'down' in res['why']
    st = tick.State(tick.STATE_DIR / 'state.json')
    assert not st.done(CR.fail_key(7, H))
    res, _ = ask(pr, t0 + 700, route=lambda *a: True)
    assert res['sent'] and tick.State(tick.STATE_DIR / 'state.json').done(CR.fail_key(7, H))


def test_a_dry_run_sends_no_needs_input(monkeypatch):
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 0)
    t0 = time.time() - 3600
    ask(full(), t0)
    sent = []
    res, calls = ask(full(summary('failed', t0 + 60)), t0 + 600, dry=True, route=lambda *a: sent.append(a))
    assert calls == [] and sent == [] and 'would send' in res['why']


def test_failure_retries_are_counted_per_repo(monkeypatch):
    """Class 4: PR 7 of another repo with the same head does not use up this repo's retries."""
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 1)
    t0 = time.time() - 3600
    pr = full(summary('failed', t0 + 60))
    ask(full(), t0, repo=OTHER)
    res, _ = ask(pr, t0 + 60 + CR.FAIL_BACKOFF, repo=OTHER)
    assert res['posted'] and CR.fail_retries(7, H, OTHER) == 1 and CR.fail_retries(7, H) == 0
    ask(full(), t0)
    res, calls = ask(pr, t0 + 60 + CR.FAIL_BACKOFF)
    assert res['posted'] and res['kind'] == 'retry' and calls == [ASK]


# -- the webhook ------------------------------------------------------------------------------

def edited(body, user='chatgpt-codex-connector[bot]', action='edited', repo=W.REPO):
    return {'action': action, 'repository': {'full_name': repo}, 'sender': {'login': user},
            'issue': {'number': 9, 'pull_request': {}},
            'comment': {'body': body, 'user': {'login': user}}}


def test_an_edited_failed_summary_is_a_codex_event():
    body = summary('failed', time.time())['body']
    (a,) = W.classify('issue_comment', edited(body))
    assert a.kind == 'codex' and a.pr == 9 and 'failed' in a.why
    for other in (summary('running', time.time())['body'], summary('completed', time.time())['body']):
        assert [x.kind for x in W.classify('issue_comment', edited(other))] == ['skip']
    assert [x.kind for x in W.classify('issue_comment', edited(body, user='bob'))] == ['skip']


def test_the_webhook_asks_again_after_a_failed_review():
    t0 = time.time() - 3600
    person = {'author': {'login': 'tangentstorm'}, 'body': '@codex review', 'createdAt': iso(t0)}
    ex = Fake(col=board.AUTO_REVIEW, full=dict(full(person, summary('failed', t0 + 60)), number=9, state='OPEN'))
    ex.run(W.Action('codex', 9, 'Codex summary edited: the review failed'))
    assert ghretry.comment_argv(W.REPO, 9, '@codex review') in ex.calls
    ex.calls.clear()
    ex.run(W.Action('codex', 9, 'Codex summary edited: the review failed'))  # the same event again
    assert ghretry.comment_argv(W.REPO, 9, '@codex review') not in ex.calls


# -- Codex on PR #491: a stale read never routes; the daemon retries after the backoff --------

@pytest.mark.parametrize('live,still', [(('open', 'b' * 40), None), (('closed', H), None), (('open', H), False)])
def test_no_needs_input_when_the_pr_or_card_changed_since_the_read(monkeypatch, live, still):
    """Class 1: a new head, a closed PR or a card moved away (still() False) after the read."""
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 0)
    t0 = time.time() - 3600
    ask(full(), t0)
    sent = []
    res, calls = ask(full(summary('failed', t0 + 60)), t0 + 600, live=live, route=lambda *a: sent.append(a) or True,
                     still=None if still is None else (lambda: still))
    assert sent == [] and calls == [] and 'changed since the read' in res['why']
    assert not tick.State(tick.STATE_DIR / 'state.json').done(CR.fail_key(7, H))


def card(col=board.AUTO_REVIEW, head=H):
    return {'state': 'OPEN', 'draft': False, 'head': head, 'item': 'I7', 'col': col}


def run_retry(pr, c, asks, now):
    from tangentswarm import codexfail
    return codexfail.retry(lambda repo, n: pr, lambda repo, n: c,
                           lambda repo, n, head, f, cc: asks.append((repo, n, head)) or
                           CR.ask(n, head, 'test', f, repo=repo, sh=gh([]), now=now, retry_only=True),
                           out=lambda line: None, now=now)


def test_a_failure_inside_the_backoff_is_retried_later_by_the_daemon_pass():
    """The webhook sees the failure once, inside the backoff: the note makes the later retry."""
    from tangentswarm import codexfail
    t0 = time.time() - 3600
    ask(full(), t0)
    f = t0 + 60
    pr = full(summary('failed', f))
    res, calls = ask(pr, f + 1)
    assert not res['posted'] and 'backoff' in res['why']
    assert codexfail.load()[codexfail.key(CR.REPO, 7)]['head'] == H
    asks = []
    assert run_retry(pr, card(), asks, f + 2) == [(codexfail.key(CR.REPO, 7), 'skip')]  # still in the backoff
    assert run_retry(pr, card(), asks, f + CR.FAIL_BACKOFF) == [(codexfail.key(CR.REPO, 7), 'retry')]
    assert len(retries()) == 1 and len(asks) == 2


@pytest.mark.parametrize('pr_of,c', [
    (lambda: full(summary('failed', time.time() - 3000), head='b' * 40), card()),  # new head
    (lambda: dict(full(summary('failed', time.time() - 3000)), state='MERGED'), card()),
    (lambda: full(summary('completed', time.time() - 3000)), card()),  # Codex reviewed it after all
    (lambda: full(summary('failed', time.time() - 3000)), card(col=board.BLOCKED)),
    (lambda: full(summary('failed', time.time() - 3000)), card(col=board.NEEDS_INPUT)),
    (lambda: full(summary('failed', time.time() - 3000)), None),
])
def test_the_daemon_drops_a_note_whose_pr_or_card_moved_on(pr_of, c):
    from tangentswarm import codexfail
    codexfail.note(CR.REPO, 7, H)
    asks = []
    assert run_retry(pr_of(), c, asks, time.time()) == [(codexfail.key(CR.REPO, 7), 'dropped')]
    assert asks == [] and codexfail.load() == {}


def test_notes_are_kept_per_repo_and_a_sent_needs_input_drops_only_its_own(monkeypatch):
    """Class 4: PR 7 of two repos."""
    from tangentswarm import codexfail
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 0)
    codexfail.note(OTHER, 7, H)
    t0 = time.time() - 3600
    ask(full(), t0)
    res, _ = ask(full(summary('failed', t0 + 60)), t0 + 600, route=lambda *a: True)
    assert res['sent'] and list(codexfail.load()) == [codexfail.key(OTHER, 7)]


def test_the_daemon_pass_runs_once_a_minute_and_never_raises():
    from tangentswarm import codexfail, promoted
    codexfail.note(CR.REPO, 7, H)
    d = promoted.Promoter.__new__(promoted.Promoter)
    seen = []

    def boom(repo, n):
        seen.append(n)
        raise OSError('gh down')
    t = time.time()
    assert d.retry_failed_asks(now=t, read=boom, card=boom, ask=None) == [(codexfail.key(CR.REPO, 7), 'kept')]
    assert d.retry_failed_asks(now=t + codexfail.EVERY - 1, read=boom, card=boom) is None and seen == [7]


@pytest.mark.parametrize('how', ['route fails', 'route raises', 'head read raises'])
def test_an_unsent_needs_input_leaves_a_note_for_the_daemon(monkeypatch, how):
    """Class 3 (Codex on PR #491): the daemon dropped its note while the last retry ran; the
    failure then reaches the webhook, whose Needs Input does not go out. A note must stay, and
    the next daemon pass sends the Needs Input."""
    from tangentswarm import codexfail
    monkeypatch.setattr(CR, 'FAIL_RETRIES', 0)
    t0 = time.time() - 3600
    ask(full(), t0)
    assert codexfail.load() == {}
    pr = full(summary('failed', t0 + 60))

    def raises(*a):
        raise OSError('down')
    route = raises if how == 'route raises' else (lambda *a: 'GitHub said no')
    if how == 'head read raises':
        with pytest.raises(OSError):
            CR.ask(7, H, 'test', pr, sh=raises, now=t0 + 600, route=lambda *a: True)
    else:
        res, _ = ask(pr, t0 + 600, route=route)
        assert not res['sent']
    assert list(codexfail.load()) == [codexfail.key(CR.REPO, 7)]
    sent = []
    out = codexfail.retry(lambda repo, n: pr, lambda repo, n: card(),
                          lambda repo, n, head, f, c: CR.ask(n, head, 'test', f, repo=repo, sh=gh([]), now=t0 + 700,
                                                             retry_only=True, route=lambda *a: sent.append(a) or True),
                          out=lambda line: None, now=t0 + 700)
    assert len(sent) == 1 and out == [(codexfail.key(CR.REPO, 7), 'skip')] and codexfail.load() == {}
