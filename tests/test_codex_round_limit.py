"""The Codex round limit (tangentswarm #183; Michal, Dec 1, 2026: "Enforce 10 rounds, then
Needs Input"). A plain count of the logged rounds: at 10 rounds without a clean pass, no
11th "@codex review"; the PR goes to Needs Input with a plain question that lists the open
Codex findings. No network: gh and the Needs Input route are lists that record calls."""
import time

import pytest

from tangentswarm import ghretry
from tangentswarm import agent_report, alerts, board, codexrounds as CR, cursor_workers, eventdb, stophook, tick, \
    webhook as W

from test_codex_once import full, iso
from test_tick import PR, FakeScratch, make_tick, pane
from test_webhook import Fake

H = 'a' * 40
CODEX = {'login': 'chatgpt-codex-connector'}
ASK = ghretry.comment_argv(CR.REPO, 7, '@codex review')
P1 = ('**<sub><sub>![P1 Badge](https://img.shields.io/badge/P1-orange?style=flat)</sub></sub>  '
      'Count rounds per repo**\n\nThe count mixes repos.')


def thread(body=P1, path='tangentswarm/codexrounds.py', login=CODEX, resolved=False, outdated=False):
    return {'isResolved': resolved, 'isOutdated': outdated,
            'comments': {'nodes': [{'author': login, 'path': path, 'body': body}]}}


def ten_rounds(n=7, repo=CR.REPO):
    for k in range(CR.LIMIT):
        CR.log_round(n, f'{k:040x}', 'test', repo=repo)


def ask(pr=None, **kw):
    calls, sent = [], []
    kw.setdefault('route', lambda n, repo, q, branch=None: sent.append((n, repo, q)) or True)
    res = CR.ask(7, H, 'test', pr or full(), sh=calls.append, **kw)
    return res, calls, sent


def test_round_ten_is_posted_but_the_eleventh_ask_never_happens():
    for k in range(CR.LIMIT - 1):
        CR.log_round(7, f'{k:040x}', 'test')
    res, calls, sent = ask()
    assert res['posted'] and res['round'] == 10 and calls == [ASK] and sent == []
    calls, sent = [], []
    res = CR.ask(7, 'b' * 40, 'test', full('b' * 40), sh=calls.append, route=lambda *a: sent.append(a) or True)
    assert res['kind'] == 'limit' and not res['posted'] and calls == [] and len(sent) == 1
    assert CR.round_count(7) == 10


def test_at_the_limit_the_pr_goes_to_needs_input_with_the_open_findings():
    ten_rounds()
    pr = full()
    pr['reviewThreads'] = {'nodes': [thread(), thread(resolved=True, body='fixed'),
                                     thread(login={'login': 'tangentstorm'}, body='mine'),
                                     thread(outdated=True, path='x.py', body='Old finding')]}
    res, calls, sent = ask(pr)
    assert calls == [] and res['kind'] == 'limit' and 'sent to Needs Input' in res['why']
    ((n, repo, q),) = sent
    assert (n, repo) == (7, CR.REPO)
    assert q.startswith('PR #7 has had 10 Codex review rounds without a clean pass. The limit is 10 rounds')
    assert '- P1 tangentswarm/codexrounds.py: Count rounds per repo' in q
    assert '- x.py: Old finding (on an older head)' in q
    assert 'fixed' not in q and 'mine' not in q and q.isascii()
    assert q.index('Count rounds') < q.index('Old finding')  # current findings first
    (row,) = eventdb.store().rows("stage='event' AND event='codex-limit'")
    assert row['pr'] == 7


def test_the_needs_input_is_sent_once_per_head():
    ten_rounds()
    st = tick.State(tick.STATE_DIR / 'state.json')
    _, _, sent = ask(state=st)
    res, calls, again = ask(state=st)
    assert len(sent) == 1 and again == [] and calls == [] and res['kind'] == 'limit' and 'already sent' in res['why']


def test_a_failed_route_is_tried_again_and_still_never_asks_codex():
    ten_rounds()
    st = tick.State(tick.STATE_DIR / 'state.json')
    res, calls, _ = ask(state=st, route=lambda *a: 'no window')
    assert calls == [] and 'report failed: no window' in res['why'] and not st.done(CR.limit_key(7, H))
    res, calls, sent = ask(state=st, route=lambda *a: 1 / 0)
    assert calls == [] and 'ZeroDivisionError' in res['why']
    _, calls, sent = ask(state=st)
    assert calls == [] and len(sent) == 1 and st.done(CR.limit_key(7, H))


def test_a_retry_of_round_ten_after_a_codex_error_is_not_a_new_round():
    t0 = time.time()
    for k in range(CR.LIMIT - 1):
        CR.log_round(7, f'{k:040x}', 'test')
    ask(now=t0)
    err = {'author': CODEX, 'body': 'Something went wrong. Try again later.', 'createdAt': iso(t0 + 60)}
    res, calls, sent = ask(full(comments=[err]), now=t0 + 120)
    assert res['kind'] == 'retry' and calls == [ASK] and sent == [] and CR.round_count(7) == 10


def test_again_on_an_answered_head_at_the_limit_is_not_posted():
    ten_rounds()
    review = {'author': CODEX, 'submittedAt': iso(time.time()), 'commit': {'oid': H}, 'body': ''}
    pr = full(reviews=[review])
    assert CR.answered(pr)
    res, calls, sent = ask(pr, again=True)
    assert res['kind'] == 'limit' and calls == [] and len(sent) == 1


def test_a_dry_run_at_the_limit_sends_nothing():
    ten_rounds()
    res, calls, sent = ask(dry=True)
    assert res['kind'] == 'limit' and calls == [] and sent == []
    assert eventdb.store().rows("stage='event' AND event='codex-limit'") == []


def test_the_count_is_per_repo():
    ten_rounds(repo='tangentcode/tangentswarm')
    res, calls, sent = ask()
    assert res['posted'] and calls == [ASK] and sent == []


def test_a_project6_pr_wakes_methbot_with_the_question(monkeypatch):
    told = []
    monkeypatch.setattr(alerts, 'tell_owner_bot', lambda kind, repo, n, question=None: told.append(
        (kind, repo, n, question)) or True)
    assert CR.route_limit(7, 'tangentcode/tangentswarm', 'Q?') is True
    assert told == [('needs-input', 'tangentcode/tangentswarm', 7, 'Q?')]


def test_a_platform_pr_queues_the_needs_input_report_that_stops_the_worker(monkeypatch):
    got = []
    monkeypatch.setattr(cursor_workers, 'record', lambda n, path=None: None)
    monkeypatch.setattr(agent_report.Reporter, 'resolve', lambda self, n: ('code-7-feat', '/wt', 'feat'))
    monkeypatch.setattr(agent_report, 'accept', lambda state, n, window, question=None, agent=None: got.append(
        (state, n, window, question, agent)) or {'ok': True})
    assert CR.route_limit(7, CR.REPO, 'Q?') is True
    assert got == [('needs-input', 7, 'code-7-feat', 'Q?', 'codex round limit')]
    monkeypatch.setattr(agent_report, 'accept', lambda *a, **k: {'ok': False, 'error': 'refused'})
    assert CR.route_limit(7, CR.REPO, 'Q?') == 'refused'


def test_the_tick_at_the_limit_does_not_mark_ready_or_ask():
    ten_rounds()
    t = make_tick({7: dict(PR)}, [pane('finished')], full())
    t.panes_pass(FakeScratch())
    assert len(t.did) == 1 and 'not marked ready and no "@codex review"' in t.did[0] and '10 Codex rounds' in t.did[0]


def test_the_webhook_at_the_limit_does_not_ask(monkeypatch):
    sent = []
    monkeypatch.setattr(CR, 'route_limit', lambda n, repo, q, branch=None: sent.append(n) or True)
    ten_rounds(n=9)
    ex = Fake(col=board.AUTO_REVIEW, full=dict(full(), isDraft=False))
    ex.run(W.Action('handoff', 9, 'new head', dict(head=H, push=True)))
    assert not any('@codex review' in c for c in ex.calls) and sent == [9]


def test_the_module_text_names_the_limit():
    assert 'no cap' not in CR.__doc__ and 'round limit' in CR.__doc__ and CR.LIMIT == 10


# --- Codex on PR #193: a PR with no local window, and a failed Needs Input -------------------

def github_route(monkeypatch, line='#7 the worker stopped with a question: ... Moved the card to Needs Input'):
    """stophook.needs_input recorded; Reporter.resolve and accept must not run."""
    got = []
    monkeypatch.setattr(stophook, 'needs_input', lambda cwd, branch, transcript, question=None: got.append(
        (cwd, branch, transcript, question)) or line)
    monkeypatch.setattr(agent_report, 'accept', lambda *a, **k: (_ for _ in ()).throw(AssertionError('accept')))
    return got


def test_a_cloud_worker_pr_gets_the_github_only_needs_input(monkeypatch):
    got = github_route(monkeypatch)
    monkeypatch.setattr(cursor_workers, 'record', lambda n, path=None: {'branch': 'cloud-7', 'agent': 'bc-1'})
    monkeypatch.setattr(agent_report.Reporter, 'resolve', lambda self, n: (_ for _ in ()).throw(AssertionError('resolve')))
    assert CR.route_limit(7, CR.REPO, 'Q?') is True
    assert got == [(None, 'cloud-7', None, 'Q?')]
    assert CR.route_limit(7, CR.REPO, 'Q?', 'from-pr') is True and got[-1][1] == 'from-pr'  # the PR read wins


@pytest.mark.parametrize('resolve', ['raises', 'no window'])
def test_a_platform_pr_with_no_local_window_gets_the_github_only_needs_input(monkeypatch, resolve):
    got = github_route(monkeypatch)
    monkeypatch.setattr(cursor_workers, 'record', lambda n, path=None: None)

    def res(self, n):
        if resolve == 'raises':
            raise RuntimeError('no slot for #7')
        return ('', '', '')
    monkeypatch.setattr(agent_report.Reporter, 'resolve', res)
    assert CR.route_limit(7, CR.REPO, 'Q?', 'feat') is True and got == [(None, 'feat', None, 'Q?')]


@pytest.mark.parametrize('line,ok', [('#7 the worker stopped ... Moved the card to Needs Input and posted', True),
                                     ('feat: the question was already handed to Michal: no handoff', True),
                                     ('#7: the Claude asks a question, but the card is in Ready: not moved', False),
                                     (None, False)])
def test_the_github_only_route_is_true_only_when_the_question_went_through(monkeypatch, line, ok):
    github_route(monkeypatch, line)
    got = CR.github_needs_input(7, 'feat', 'Q?')
    assert (got is True) == ok and (ok or isinstance(got, str))
    assert 'no branch' in CR.github_needs_input(7, None, 'Q?')


def test_the_pr_branch_is_given_to_the_route():
    ten_rounds()
    seen = []
    CR.ask(7, H, 'test', dict(full(), headRefName='feat'), sh=[].append,
           route=lambda n, repo, q, branch=None: seen.append(branch) or True)
    assert seen == ['feat']


def test_sent_says_whether_the_needs_input_went_through():
    ten_rounds()
    st = tick.State(tick.STATE_DIR / 'state.json')
    assert ask(state=st, route=lambda *a: 'refused')[0]['sent'] is False
    assert ask(state=st)[0]['sent'] is True
    assert ask(state=st)[0]['sent'] is True  # already sent
    assert 'sent' not in ask(state=st, dry=True)[0]


def test_guard_first_at_the_limit_sends_no_needs_input_for_a_card_that_changed():
    """Codex on PR #543 (class 1): the round-limit route reads the caller's guard first. A
    refused route records nothing, so the next pass with the card in place sends it."""
    ten_rounds()
    seen = []
    res, calls, sent = ask(guard_first=True, still=lambda: seen.append(1) or False)
    assert seen == [1] and res['kind'] == 'skip' and not res['posted'] and calls == [] and sent == []
    assert 'card changed' in res['why'] and CR.round_count(7) == CR.LIMIT
    res, calls, sent = ask(guard_first=True, still=lambda: True)
    assert res['kind'] == 'limit' and res['sent'] and len(sent) == 1 and calls == []


def test_without_guard_first_the_limit_route_is_as_before():
    ten_rounds()
    res, calls, sent = ask(still=lambda: False)
    assert res['kind'] == 'limit' and len(sent) == 1


def test_a_dry_run_at_the_limit_reads_no_guard():
    ten_rounds()
    seen = []
    res, calls, sent = ask(dry=True, guard_first=True, still=lambda: seen.append(1) or False)
    assert res['kind'] == 'limit' and seen == [] and sent == []
