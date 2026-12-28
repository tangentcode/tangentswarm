"""tangentswarm #889: Codex reviews a PR by itself when a draft is marked ready (readyreview).

A clean result that is older than the last ready event (a carried one, or one of the same head)
is not final until Codex answered after the event or a short wait passed. Then the round and
result rows say what started a review.

State matrix (the cells this change can reach):
  board        Project 4 (Cascade, Advance.minbot_pass) and Project 6 with both repos
               (boardflow.minbot_repo)
  column       Auto Review (alone and partly full); the label human-review or none routes the
               Project 6 PR after the wait
  Codex        clean on the head before the ready event, carried from another head, clean after
               the event, findings after it, a review running, a review running for too long
  ready event  none (a PR opened ready), inside the wait, past it, two events
  time         no event ends the wait: the daemon queues one cascade (promoted.ready_due)
Unreachable: Human Review, Final Review and Merging (the check reads none of them), a column at
its cap (the check has no cap), and feature flags (none is read; the waits are values, set here
with monkeypatch). Ready: only hr-gate condition 4 reads the same check, and it waits (ci_wait).
No network."""
import json
import time

import pytest

from tangentswarm import (advance as A, board, boardflow, codexcarry, codexrounds as CR, eventdb, gatechecks,
                          minbotnet, p6merge as M, promoted, readyreview as R, webhook as W)

from test_advance import CODEX, Gate, H, cascade_ar, codex_pr, head_thread, receipt
from test_boards import TS, gate_cols, pr as card
from test_webhook import Fake

METH = 'tangentcode/methodology'
OLD = 'd' * 40
WAIT, RUN_WAIT = 200, 900  # set here, never the configured values (AGENTS.md #321)
T0 = 1_800_000_000.0  # the ready event


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def events(*ts):
    return {'nodes': [{'createdAt': iso(t)} for t in ts]}


def clean_at(t, head=H):
    return dict(receipt(head), createdAt=iso(t))


def review_at(t, head=H, found=1):
    return {'author': CODEX, 'submittedAt': iso(t), 'commit': {'oid': head},
            'comments': {'totalCount': found, 'nodes': [{'body': 'P2: x'}] * found}}


def running(head=H):
    st = {'code_review': {'commit_sha': head, 'status': 'running', 'has_any_findings': None,
                          'has_unresolved_findings': None}}
    return {'author': CODEX, 'body': f'<!-- codex-review-state:v1 {json.dumps(st)} -->',
            'createdAt': iso(T0 - 5000), 'updatedAt': iso(T0 + 10)}


def carry(head=H, frm=OLD):
    return {'author': {'login': codexcarry.AUTHORS[0]}, 'body': codexcarry.body(head, frm, 'p'),
            'createdAt': iso(T0 + 3)}


def ask_at(t):
    return {'author': {'login': 'tangentstorm'}, 'body': CR.ASK, 'createdAt': iso(t)}


def read(comments, ready=(T0,), n=7, reviews=(), threads=(), **kw):
    d = dict(codex_pr(comments=comments, reviews=reviews, threads=threads, n=n), mergeable='MERGEABLE', state='OPEN',
             body='Closes #1', baseRefName='main', headRefName='b',
             commits={'nodes': [{'commit': {'committedDate': iso(T0 - 4000)}}]}, **kw)
    if ready is not None:
        d['readyEvents'] = events(*ready)
    return d


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(R, 'WAIT', WAIT)
    monkeypatch.setattr(R, 'RUN_WAIT', RUN_WAIT)
    now = [T0 + 5]
    monkeypatch.setattr(R.time, 'time', lambda: now[0])
    return now


BEFORE = clean_at(T0 - 600)
CARRIED = [clean_at(T0 - 600, OLD), carry()]
# (name, read, seconds after the ready event, waits)
STATE_MATRIX = [
    ('clean before the event', read([BEFORE]), 5, True),                       # platform #1336
    ('carried', read(CARRIED), 5, True),                                       # platform #1307, #1337
    ('just before the end', read([BEFORE]), WAIT - 1, True),
    ('clean before, wait over', read([BEFORE]), WAIT, False),
    ('carried, wait over', read(CARRIED), WAIT, False),
    ('clean after the event', read([BEFORE, clean_at(T0 + 90)]), 91, False),
    ('a late result of the older head', read(CARRIED + [clean_at(T0 + 90, OLD)]), 91, True),
    ('a review runs past the wait', read([BEFORE, running()]), WAIT + 1, True),
    ('a review of another head runs', read([BEFORE, running(OLD)]), WAIT + 1, False),
    ('a review runs for ever', read([BEFORE, running()]), RUN_WAIT, False),
    ('opened ready: no event', read([BEFORE], ready=None), 5, False),
    ('two events, the last counts', read([BEFORE, clean_at(T0 - 100)], ready=(T0 - 900, T0)), 5, True),
]
IDS = [r[0] for r in STATE_MATRIX]


@pytest.mark.parametrize('name,d,after,waits', STATE_MATRIX, ids=IDS)
@pytest.mark.parametrize('repo,labels,others', [(TS, (), 0), (METH, ('human-review',), 2)])
def test_project_6_auto_review_matrix(monkeypatch, clock, name, d, after, waits, repo, labels, others):
    clock[0] = T0 + after
    c = dict(card(7, labels=list(labels)), repo=repo, head=H)
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [c] + [card(100 + k) for k in range(others)]}, det={7: d})
    asks = []
    monkeypatch.setattr(CR, 'ask', lambda *a, **k: asks.append(a) or {'posted': False, 'kind': 'skip', 'why': 'x'})
    assert boardflow.minbot_repo(adv, 7, repo) is (not waits), adv.lines
    to = board.HUMAN_REVIEW if labels else board.READY
    assert moved == ([] if waits else [('I7', board.AUTO_REVIEW, to)]) and asks == []
    assert any(R.WHY in line for line in adv.lines) is waits


@pytest.mark.parametrize('name,d,after,waits', STATE_MATRIX, ids=IDS)
def test_project_4_auto_review_matrix(monkeypatch, clock, name, d, after, waits):
    """The MinBot step records the wait, and passes the PR when there is none."""
    clock[0] = T0 + after
    c, passed = p4(monkeypatch, d)
    c.minbot_pass({board.AUTO_REVIEW: [p7()]}, details={7: d}, prs=lambda: [])
    assert passed == ([] if waits else [7]), c.why
    assert ('ready_wait' in A.load_failed().get('7', {})) is waits


def p7():
    return dict(number=7, head=H, item='I7', col=board.AUTO_REVIEW)


def p4(monkeypatch, d):
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [{'name': 't', 'status': 'completed',
                                                               'conclusion': 'success'}])
    monkeypatch.setattr(A, 'open_pr_commits', lambda *a, **k: [])
    from tangentswarm import startupfail
    monkeypatch.setattr(startupfail, 'head_runs', lambda *a, **k: [])
    cols = {board.AUTO_REVIEW: [p7()]}
    c, _ = cascade_ar(cols, Gate(cols, details={7: d}))
    passed = []
    monkeypatch.setattr(c, 'full_check', lambda n, place=False: None)
    monkeypatch.setattr(c, 'apply_pass', lambda p, d: passed.append(p['number']))
    return c, passed


def test_findings_after_the_event_are_findings_not_a_wait(clock):
    d = read([BEFORE], reviews=[review_at(T0 + 120)], threads=[head_thread()])
    assert A.minbot_check(d, H, runs=lambda h, r: [], prs=[], wf_runs=lambda h, r: [])[0] == 'threads'


def test_a_wait_of_0_is_no_wait(monkeypatch, clock):
    monkeypatch.setattr(R, 'WAIT', 0)
    assert R.problem(read([BEFORE])) is None


# -- when only time ends the wait ----------------------------------------------------------------

def test_the_cascade_checks_the_pr_again_after_the_wait_with_no_new_fact(monkeypatch, clock):
    d = read([BEFORE])
    c, passed = p4(monkeypatch, d)
    c.minbot_pass({board.AUTO_REVIEW: [p7()]}, details={7: d}, prs=lambda: [])
    was = json.loads(json.dumps(A.load_failed()['7']))
    assert c.retry_minbot(p7(), d, was, prs=lambda: []) is False and passed == []  # still in the wait
    clock[0] = T0 + WAIT
    assert c.retry_minbot(p7(), d, was, prs=lambda: []) is True and passed == [7]
    assert '7' not in A.load_failed()


def test_the_daemon_queues_one_cascade_when_the_wait_ends(monkeypatch, clock):
    A.save_failed(7, A.minbot_state(read([BEFORE])))
    A.save_failed(8, {'head': H})  # a record made before this change
    p = promoted.Promoter.__new__(promoted.Promoter)
    p.last_main, p.dry, p.cascade_at = 'm', False, T0 + WAIT - 2
    monkeypatch.setattr(promoted, 'waiters_due', lambda now: None)
    assert p.cascade_due({}, False, now=T0 + WAIT - 1) is None
    why = p.cascade_due({}, False, now=T0 + WAIT)
    assert why and '#7' in why and '#8' not in why
    monkeypatch.setattr(A, 'queue_cascade', lambda: 'NOT queued: disk full')
    p.queue_cascade(why, now=T0 + WAIT)
    assert p.cascade_due({}, False, now=T0 + WAIT + 1)  # class 3: a failed write is not recorded
    monkeypatch.setattr(A, 'queue_cascade', lambda: 'queued')
    p.queue_cascade(why, now=T0 + WAIT + 1)
    assert p.cascade_due({}, False, now=T0 + WAIT + 2) is None  # once, not at each poll
    assert p.ready_due(T0 + WAIT + 1 + minbotnet.LOST_AFTER) == p.ready_pending != []
    assert p.ready_due(T0 + WAIT + R.DUE_FOR + 1) == []  # an old record is left alone


# -- the other readers of the gate ---------------------------------------------------------------

def test_the_project_6_merge_check_counts_it_as_a_wait(clock):
    from test_p6merge import HEAD, full, summary
    d = dict(full(comments=[dict(summary(), createdAt=iso(T0 - 600))]), readyEvents=events(T0))
    why = M.problems(d, HEAD, repo=TS)
    assert len(why) == 1 and R.WHY in why[0] and M.only_waits(d, HEAD, why, TS)
    clock[0] = T0 + WAIT
    assert M.problems(d, HEAD, repo=TS) == []


def test_hr_gate_row_4_waits_and_does_not_fail(clock):
    why = f"MinBot check on head {H[:8]}: {R.problem(read([BEFORE]))}"
    assert gatechecks.ci_wait('4 MinBot pass on head', why)
    assert not gatechecks.ci_wait('3 Codex clean on head', why)


def test_both_pr_reads_ask_github_for_the_ready_events():
    assert R.FIELDS in A.CODEX_FIELDS and R.FIELDS in M.FIELDS


# -- the trigger of a review ---------------------------------------------------------------------

TRIGGERS = [
    ('1307: carried, then reviewed', read(CARRIED, reviews=[review_at(T0 + 124)]), R.READY),
    ('1336: the head was clean before', read([ask_at(T0 - 800), BEFORE], reviews=[review_at(T0 + 161)]), R.READY),
    ('the normal handoff: ready and an ask', read([ask_at(T0 + 1)], reviews=[review_at(T0 + 90)]), R.ASKED),
    ("a worker's ask with no ready event", read([ask_at(T0), clean_at(T0 + 90)], ready=None), R.ASKED),
    ('no ask and no event', read([clean_at(T0 + 90)], ready=None), R.UNKNOWN),
    ('an event long before', read([clean_at(T0 + RUN_WAIT + 1)]), R.UNKNOWN),
    ('an event after the review', read([BEFORE]), R.UNKNOWN),
]


@pytest.mark.parametrize('name,d,want', TRIGGERS, ids=[r[0] for r in TRIGGERS])
def test_trigger(name, d, want):
    got = R.trigger(d, H)
    assert got['trigger'] == want and ('ready_at' in got) is (want == R.READY)


def bodies(event):
    return [json.loads(r['body']) for r in eventdb.store().rows('event=?', (event,))]


def test_the_webhook_logs_the_trigger_of_an_unlogged_round_and_of_its_result():
    d = read(CARRIED, reviews=[review_at(T0 + 124)], threads=[head_thread()])
    ex = Fake(col=board.AUTO_REVIEW, full=d)
    ex.run(W.Action('codex', 7))
    ex.run(W.Action('codex', 7))  # class 5: Codex posts, then edits its summary
    (rnd,) = bodies(CR.ROUND)
    assert rnd['by'] == CR.UNLOGGED and rnd['trigger'] == R.READY and rnd['ready_at'] == int(T0)
    assert [r['trigger'] for r in bodies(CR.RESULT)] == [R.READY] * 2
    last = eventdb.store().rows('event=?', (CR.RESULT,))[-1]['received']
    assert CR.triggers(now=last + 1) == {R.READY: {'reviews': 1, 'findings': 1}}


def test_a_second_review_of_a_logged_head_is_counted_and_repos_do_not_mix():
    """platform #1336: the head had its round row, so only the result row can say it."""
    at = {'trigger': R.READY, 'answer_at': 5}
    CR.log_round(7, H, 'stop-hook', now=100)
    CR.result(7, H, 'clean', now=101, trigger={'trigger': R.ASKED, 'answer_at': 4})
    CR.result(7, H, 'findings', now=102, trigger=at)
    CR.result(7, H, 'clean', now=103, repo=TS, trigger=at)  # class 4: the same number in another repo
    CR.result(9, H, 'clean', now=104)  # a row with no trigger (an older row, a carry)
    assert CR.triggers(now=110) == {R.ASKED: {'reviews': 1, 'findings': 0}, R.READY: {'reviews': 2, 'findings': 1}}
    assert len([b for b in bodies(CR.ROUND) if b['by'] == 'stop-hook']) == 1


def test_a_carried_clean_result_has_no_trigger():
    ex = Fake(col=board.AUTO_REVIEW, full=read(CARRIED))
    ex.run(W.Action('codex', 7))
    (row,) = bodies(CR.RESULT)
    assert row['reviewed'] is False and 'trigger' not in row and bodies(CR.ROUND) == []
