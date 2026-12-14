"""tangentswarm #586: a Ready PR that conflicts with main goes back to its worker on every board.

tangentstorm/b4 #80 sat in Ready all night with a conflict with main. The Ready sweep refused
it every 5 minutes ("it conflicts with main ... it stays in Ready"), and nothing sent it back
to a worker. Now readymerge.ReadyMerge.send_back_conflict does, on a board without staging:
the relay to the PR's Claude (or it is kept), then the card to In Progress, then a worker
start when the PR has no worker at all. The sweep no longer refuses that head again.

State matrix (AGENTS.md, #243): Project 4 (staging: promoted.main_pass sends the PR back, not
this tool) and Project 6 (tangentswarm, methodology); Ready with one PR and with several; an
unlabeled PR, a human-review PR that was approved and one that was not; the plain sweep and a
bot's call; a Claude that takes the relay, none now (the relay is kept), and no worker at all
(a worker start). The changed code reads no feature flag, so there is no flag axis.
"""
import pytest

from tangentswarm import alerts, board, boardflow, p6launch, parking, readymerge as R, readysweep, slots
from test_readysweep_matrix import METH, NEW, PTW, S, TS, World, merge_argv, pr, required, sweep

RD, HR, IP = board.READY, board.HUMAN_REVIEW, board.IN_PROGRESS
CONFLICT = dict(mergeable='CONFLICTING')


class W(World):
    """A World whose card leaves Ready when it moves, as on the board."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        move = self.ex.move

        def moved(n, item, col, repo=None):
            move(n, item, col, repo)
            self.ex.cols[n] = col
        self.ex.move = moved


def staged(repo, n=7, to=RD, approved=True):
    R.note_staged(repo, n, S, to)
    if to == HR and approved:
        R.note_approved(repo, n, S)


# -- the acceptance test of the issue -------------------------------------------------------------

@pytest.mark.parametrize('repo', [TS, METH])
def test_a_ready_pr_on_a_board_without_staging_that_conflicts_goes_to_in_progress_with_a_worker_message(
        monkeypatch, repo):
    """The whole default path: the real relay code with a fake Claude (slots.tell_p6)."""
    told = []
    monkeypatch.setattr(slots, 'tell_p6', lambda rp, n, branch, text, keep=False:
                        told.append((rp, n, branch, text, keep)) or (True, 'sent'))
    staged(repo)
    w = W([pr(repo=repo, **CONFLICT)], repo=repo)
    res = w.m(7, relay=None).run()
    assert res['state'] == 'sent-back' and 'conflicts with main' in res['why']
    assert w.ex.cols[7] == IP and w.ex.moves == [(7, 'I7', IP)] and w.merges() == []
    (rp, n, branch, text, keep), = told
    assert (rp, n, branch, keep) == (repo, 7, 'b7', True)
    assert text == R.conflict_text(repo, 7, S, 'main') and f"{repo}#7" in text and S[:8] in text
    assert 'git rebase origin/main' in text and slots.one_line(text) == text
    assert not [c for c in w.calls if 'comment' in c]  # no PR comment is needed (b4 #80: HTTP 403)


# -- the matrix -----------------------------------------------------------------------------------

# (cell, repo, prs, routes {n: (to, approved)}, plain, merged, sent back, relays)
ROWS = [
    ('p4 one unlabeled PR with a conflict: stays, main_pass sends it back', PTW, [pr(**CONFLICT)], {7: (RD, True)},
     True, [], [], []),
    ('p4 a conflict at the head, a good PR behind it: the next merges', PTW, [pr(**CONFLICT), pr(8)],
     {7: (RD, True), 8: (RD, True)}, True, [8], [], []),
    ('p6 ready empty: nothing', TS, [], {}, True, [], [], []),
    ('p6 one unlabeled PR with a conflict: back', TS, [pr(repo=TS, **CONFLICT)], {7: (RD, True)}, True, [], [7], [7]),
    ('p6 methodology, one unlabeled PR with a conflict: back', METH, [pr(repo=METH, **CONFLICT)], {7: (RD, True)},
     True, [], [7], [7]),
    ('p6 an approved human-review PR with a conflict: back', TS, [pr(repo=TS, **CONFLICT)], {7: (HR, True)},
     True, [], [7], [7]),
    ('p6 a human-review PR not approved, with a conflict: waits for the approval', TS, [pr(repo=TS, **CONFLICT)],
     {7: (HR, False)}, True, [], [], []),
    ('p6 a conflict at the head, a good PR behind it: back, then the next merges', TS,
     [pr(repo=TS, **CONFLICT), pr(8, repo=TS)], {7: (RD, True), 8: (RD, True)}, True, [8], [7], [7]),
    ('p6 ready full, two with a conflict: both back, the rest merge', TS,
     [pr(7, repo=TS, **CONFLICT), pr(8, repo=TS), pr(9, repo=TS, **CONFLICT), pr(10, repo=TS)],
     {n: (RD, True) for n in (7, 8, 9, 10)}, True, [8, 10], [7, 9], [7, 9]),
    ('p6 a conflict that the merge of the PR ahead makes: back on the same sweep', TS,
     [pr(7, repo=TS), pr(8, repo=TS, after_merge='CONFLICTING')], {7: (RD, True), 8: (RD, True)}, True, [7], [8], [8]),
    ('p6 a bot call (not the plain sweep), a conflict: back', TS, [pr(repo=TS, **CONFLICT)], {7: (RD, True)},
     False, [], [7], [7]),
    ('p6 a clean PR: merged, no relay', TS, [pr(repo=TS)], {7: (RD, True)}, True, [7], [], []),
]


@pytest.mark.parametrize('cell,repo,prs,routes,plain,merged,back,relays', ROWS, ids=[r[0] for r in ROWS])
def test_ready_conflict_matrix(cell, repo, prs, routes, plain, merged, back, relays):
    for n, (to, approved) in routes.items():
        staged(repo, n, to, approved)
    w = W(prs, repo=repo)
    if not plain:
        w.merge = lambda p: _bot_call(w, p)
    told, woke = [], []
    res, told = sweep(w, told=told, woke=woke)
    assert [int(c[3]) for c in w.merges()] == merged
    assert w.ex.moves == [(n, f'I{n}', IP) for n in back]
    assert [(r[0], r[1]) for r in w.relays] == [(repo, n) for n in relays]
    assert not [c for c in w.calls if 'comment' in c and 'Sent back' in c[-1]]  # the relay is the message
    for n in back:
        r = next(x for x in res if x['pr'] == n)
        assert r['state'] == 'sent-back'
        assert readysweep.released(repo, n, S) == ''  # no refusal record is left for it
        assert not [k for k in told if k[2] == n] and not [k for k in woke if k[0] == n]  # no judgment: rework
        assert not [c for c in w.notes() if c[3] == str(n)]  # and no "Ready check" note


def _bot_call(w, p):
    m = w.m(p['number'])
    m.plain = False
    res = m.run()
    res['wait'], res['gone'] = m.wait, m.gone
    return res


# -- a head that conflicts is read before the plain checks ----------------------------------------

RUNNING = required(status='IN_PROGRESS', conclusion=None)


@pytest.mark.parametrize('kw', [
    dict(threads=('T1',)),  # an open review thread would hold it in Ready as a judgment
    dict(closes=False),  # no closing link is a send-back with a comment: the conflict relay goes instead
    dict(checks=RUNNING),  # CI that still runs is a wait: GitHub runs no PR workflow on a conflicting head
    dict(reviewThreads={'pageInfo': {'hasPreviousPage': True}, 'nodes': []}),  # a check that cannot finish
])
def test_a_conflict_goes_back_whatever_the_plain_checks_say(kw):
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT, **kw)], repo=TS)
    res = w.m(7).run()
    assert res['state'] == 'sent-back' and 'conflicts with main' in res['why']
    assert w.ex.moves == [(7, 'I7', IP)] and len(w.relays) == 1 and not [c for c in w.calls if 'comment' in c]


@pytest.mark.parametrize('kw, why', [
    (dict(labels=('blocked',)), 'blocked'),  # a bot holds it on purpose: the hold decides first
    (dict(isDraft=True), 'draft'),
    (dict(baseRefName='other'), 'targets other'),  # mergeable is against another base: no judgment of main
])
def test_a_hold_a_draft_and_another_base_are_read_before_the_conflict(kw, why):
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT, **kw)], repo=TS)
    res = w.m(7).run()
    assert res['state'] == 'refused' and why in res['why'] and w.ex.moves == [] and w.relays == []


def test_a_mergeable_that_github_still_computes_is_read_again_and_then_goes_back():
    staged(TS)
    w = W([pr(repo=TS, mergeable='UNKNOWN')], repo=TS)
    naps = []

    def nap(s):
        naps.append(s)
        w.prs[7] = pr(repo=TS, **CONFLICT)
    m = w.m(7)
    m.sleep = nap
    res = m.run()
    assert len(naps) == 1 and res['state'] == 'sent-back' and w.ex.moves == [(7, 'I7', IP)]


def test_unknown_alone_is_a_wait_and_no_send_back():
    staged(TS)
    w = W([pr(repo=TS, mergeable='UNKNOWN')], repo=TS)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and m.wait and w.ex.moves == [] and w.relays == []


def test_a_dry_run_sends_no_relay_and_moves_no_card():
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    res = w.m(7, dry=True).run()
    assert res['state'] == 'dry' and 'would send' in res['why'] and w.relays == [] and w.ex.moves == []


# -- the state is read again right before each action (AGENTS.md class 1) -------------------------

def _left_ready(w):
    w.ex.cols[7] = IP


def _new_head(w):
    w.prs[7] = pr(repo=TS, head=NEW, checks=required(head=NEW))


def _closed(w):
    w.prs[7] = dict(w.prs[7], state='CLOSED')


def _clean(w):
    w.prs[7] = pr(repo=TS)


def _unknown(w):
    w.prs[7] = pr(repo=TS, mergeable='UNKNOWN')


CHANGES = [(_left_ready, 'not in Ready'), (_new_head, 'changed'), (_closed, 'changed'),
           (_clean, 'the conflict is not confirmed'), (_unknown, 'the conflict is not confirmed')]


@pytest.mark.parametrize('after, why', CHANGES)
def test_a_change_between_the_check_and_the_relay_sends_no_relay_and_moves_no_card(after, why):
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    asked, direct = [], w.ex.card_direct

    def card_direct(n, repo=None):
        asked.append(n)
        if len(asked) == 2:  # the read of run() is 1; the read right before the relay is 2
            after(w)
        return direct(n, repo)
    w.ex.card_direct = card_direct
    res = w.m(7).run()
    assert res['state'] == 'refused' and why in res['why'] and 'before the send-back' in res['why']
    assert w.relays == [] and w.ex.moves == [] and w.merges() == []


@pytest.mark.parametrize('after, why', CHANGES)
def test_a_change_during_the_relay_moves_no_card(after, why):
    """The relay can wait for a parked session to resume. The worker (or a person) can push or
    move the card meanwhile: the old read must not move it."""
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    sent = []

    def relay(repo, n, branch, text):
        sent.append(n)
        after(w)
        return True, 'sent'
    res = w.m(7, relay=relay).run()
    assert res['state'] == 'refused' and why in res['why'] and 'during the relay' in res['why']
    assert sent == [7] and w.ex.moves == [] and w.merges() == []


# -- the outcome, not the attempt (AGENTS.md class 3) ---------------------------------------------

def test_a_relay_that_cannot_go_in_or_be_kept_moves_no_card_and_is_sent_again_on_the_next_sweep():
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    tries = []

    def relay(repo, n, branch, text):
        tries.append(n)
        return (False, 'refused: no branch') if len(tries) == 1 else (True, 'sent')
    res = w.m(7, relay=relay).run()
    assert res['state'] == 'refused' and 'stays in Ready' in res['why'] and 'refused: no branch' in res['why']
    assert w.ex.moves == [] and w.ex.cols.get(7, RD) == RD
    res = w.m(7, relay=relay).run()  # no success was recorded: the relay goes again
    assert res['state'] == 'sent-back' and tries == [7, 7] and w.ex.moves == [(7, 'I7', IP)]


def test_a_move_that_fails_is_tried_again_and_the_relay_is_not_sent_twice():
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    move, fails = w.ex.move, [1]

    def flaky(n, item, col, repo=None):
        if fails:
            fails.pop()
            raise RuntimeError('rate limited')
        move(n, item, col, repo)
    w.ex.move = flaky
    with pytest.raises(RuntimeError):
        w.m(7).run()
    assert w.ex.cols.get(7, RD) == RD and len(w.relays) == 1 and w.started_workers == []
    res = w.m(7).run()
    assert res['state'] == 'sent-back' and w.ex.cols[7] == IP
    assert len(w.relays) == 1  # once per repo, PR and head
    assert w.started_workers == [(TS, 7, 'b7', S)]  # only after the card moved


def test_the_sweep_goes_on_after_a_move_that_fails_and_the_next_sweep_moves_the_card():
    for n in (7, 8):
        staged(TS, n)
    w = W([pr(7, repo=TS, **CONFLICT), pr(8, repo=TS)], repo=TS)
    move, fails = w.ex.move, [1]

    def flaky(n, item, col, repo=None):
        if fails:
            fails.pop()
            raise RuntimeError('rate limited')
        move(n, item, col, repo)
    w.ex.move = flaky
    res, _ = sweep(w)
    assert [(r['pr'], r['state']) for r in res] == [(7, 'refused'), (8, 'merged')]
    res, _ = sweep(w)
    assert [(r['pr'], r['state']) for r in res] == [(7, 'sent-back')] and len(w.relays) == 1


# -- keys by repo (AGENTS.md class 4) -------------------------------------------------------------

def test_the_same_pr_number_in_two_repos_does_not_collide():
    for repo in (TS, METH):
        staged(repo)
    a, b = W([pr(repo=TS, **CONFLICT)], repo=TS), W([pr(repo=METH)], repo=METH)
    assert a.m(7).run()['state'] == 'sent-back'
    assert b.m(7).run()['state'] == 'merged' and b.relays == [] and b.ex.moves == []
    assert b.merges() == [merge_argv(7, METH)]


def test_the_relay_once_key_has_the_repo_and_the_head():
    for repo in (TS, METH):
        staged(repo)
    a, b = W([pr(repo=TS, **CONFLICT)], repo=TS), W([pr(repo=METH, **CONFLICT)], repo=METH)
    assert a.m(7).run()['state'] == 'sent-back' and b.m(7).run()['state'] == 'sent-back'
    assert [r[:2] for r in a.relays] == [(TS, 7)] and [r[:2] for r in b.relays] == [(METH, 7)]
    st = alerts.state()
    assert st.done(f"ready-conflict:{TS}#7@{S}") and st.done(f"ready-conflict:{METH}#7@{S}")
    # a new head that conflicts again is a new relay
    a.ex.cols[7] = RD
    a.prs[7] = pr(repo=TS, head=NEW, checks=required(head=NEW), **CONFLICT)
    R.note_staged(TS, 7, NEW, RD)
    assert a.m(7).run()['state'] == 'sent-back' and len(a.relays) == 2 and NEW[:8] in a.relays[1][3]


# -- a second sweep and a duplicate (AGENTS.md class 5) -------------------------------------------

def test_a_second_sweep_of_the_same_head_does_nothing_more():
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    first, _ = sweep(w)
    again, _ = sweep(w)
    assert [r['state'] for r in first] == ['sent-back'] and again == []  # it left Ready: not refused forever
    res = w.m(7).run()  # a late, direct call for the old read
    assert res['state'] == 'refused' and 'not in Ready' in res['why']
    assert len(w.relays) == 1 and w.ex.moves == [(7, 'I7', IP)]


def test_a_card_put_back_in_ready_at_the_same_conflicting_head_moves_again_with_no_second_relay():
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    assert w.m(7).run()['state'] == 'sent-back'
    w.ex.cols[7] = RD
    assert w.m(7).run()['state'] == 'sent-back'
    assert w.ex.moves == [(7, 'I7', IP)] * 2 and len(w.relays) == 1


# -- the worker: a Claude, a kept relay, or a start -----------------------------------------------

@pytest.mark.parametrize('take, has_worker, kept, launched', [
    (True, True, [], []),  # its Claude took the relay
    (False, True, [(TS, 7, 'b7')], []),  # a parked session that cannot resume now: the relay is kept
    (False, False, [(TS, 7, 'b7')], [(TS, 7)]),  # no worker at all: a worker start with the relay as its brief
])
def test_the_default_relay_is_kept_when_no_claude_takes_it_and_a_pr_with_no_worker_gets_one(
        monkeypatch, take, has_worker, kept, launched):
    held, started = [], []
    monkeypatch.setattr(slots, 'tell_p6', lambda repo, n, branch, text, keep=False:
                        (True, 'sent') if take else (False, 'no live Claude on the branch'))
    monkeypatch.setattr(parking, 'hold_wake', lambda repo, n, branch, text=None, why='':
                        held.append((repo, n, branch)) or True)
    monkeypatch.setattr(boardflow, 'has_worker', lambda repo, n, branch: has_worker)
    monkeypatch.setattr(p6launch, 'in_flight', lambda *a, **k: set())
    monkeypatch.setattr(p6launch, 'queue_pr', lambda repo, n, title, brief, **kw: started.append((repo, n, brief)))
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    res = w.m(7, relay=None, start=None).run()
    assert res['state'] == 'sent-back' and w.ex.moves == [(7, 'I7', IP)]
    assert held == kept and [s[:2] for s in started] == launched
    if launched:
        brief = open(started[0][2]).read()
        assert 'The Ready merge sent PR #7' in brief and 'git rebase origin/main' in brief
        assert 'The MinBot check' not in brief


def test_a_worker_start_that_fails_never_undoes_the_send_back(monkeypatch):
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)

    def start(*a):
        raise RuntimeError('no queue')
    m = w.m(7, start=start)
    res = m.run()
    assert res['state'] == 'sent-back' and w.ex.cols[7] == IP
    assert any('the worker start for the conflict failed' in line for line in res['notes'])


def test_the_auto_review_brief_still_names_the_minbot_check():
    """boardflow.rework_brief: the default sender is the MinBot check, as before."""
    text = boardflow.rework_brief(TS, 82, 'b82', '', 'fix the conflict', 'a conflict').read_text()
    assert 'The MinBot check sent PR #82' in text


# -- Codex on PR #588: a hold that appears after the first check, and a move that is skipped ----------

def _blocked(w):
    w.prs[7] = pr(repo=TS, labels=('blocked',), **CONFLICT)


def _draft(w):
    w.prs[7] = pr(repo=TS, isDraft=True, **CONFLICT)


def _other_base(w):
    w.prs[7] = pr(repo=TS, baseRefName='other', **CONFLICT)


def _flow_file(w):  # a board-flow file with no state-matrix test: its own send-back decides (tangentswarm #467)
    w.prs[7] = pr(repo=TS, files={'nodes': [{'path': 'tangentswarm/fill.py'}], 'totalCount': 1}, **CONFLICT)


LATE = [(_blocked, 'blocked'), (_draft, 'it is a draft'), (_other_base, 'it targets other'), (_flow_file, 'matrix')]


@pytest.mark.parametrize('after, why', LATE)
def test_a_first_problem_that_appears_before_the_relay_sends_no_relay_and_moves_no_card(after, why):
    """Every check that run() reads before the conflict is read again on the fresh read."""
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    asked, direct = [], w.ex.card_direct

    def card_direct(n, repo=None):
        asked.append(n)
        if len(asked) == 2:
            after(w)
        return direct(n, repo)
    w.ex.card_direct = card_direct
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and why in res['why'] and 'before the send-back' in res['why']
    assert w.relays == [] and w.ex.moves == [] and w.started_workers == []
    assert m.wait is (after is _blocked)  # a hold is a wait: its lift wakes it


@pytest.mark.parametrize('after, why', LATE)
def test_a_first_problem_that_appears_during_the_relay_moves_no_card(after, why):
    """A bot adds `blocked` while a parked worker resumes: the hold stops the move."""
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)

    def relay(repo, n, branch, text):
        after(w)
        return True, 'sent'
    res = w.m(7, relay=relay).run()
    assert res['state'] == 'refused' and why in res['why'] and 'during the relay' in res['why']
    assert w.ex.moves == [] and w.ex.cols.get(7, RD) == RD and w.started_workers == []


def _skips(w):
    """The card is archived: webhook.Executor.move notes the skip and returns False (tangentswarm #177)."""
    w.ex.done = []

    def move(n, item, col, repo=None):
        w.ex.done.append(f"#{n} not moved to {col}: skipped (card archived)")
        return False
    w.ex.move = move


def test_a_skipped_move_of_a_conflict_is_no_send_back_and_starts_no_worker():
    staged(TS)
    w = W([pr(repo=TS, **CONFLICT)], repo=TS)
    _skips(w)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and 'was not moved' in res['why'] and w.started_workers == []
    assert m.gone and any('card archived' in x for x in res['notes'])
    assert w.ex.cols.get(7, RD) == RD


def test_the_real_executor_move_returns_false_for_an_archived_card(monkeypatch):
    """The contract the check relies on: a skip is False, a move is True."""
    from tangentswarm import harmless, webhook

    def archived(*a, **k):
        raise harmless.Skip(harmless.CARD_ARCHIVED, 'The item is archived and cannot be updated')
    ex = webhook.Executor(g={})
    ex.repo, ex.board_ = TS, board.for_repo(TS)
    monkeypatch.setattr(board, 'move_card', archived)
    assert ex.move(7, 'I7', IP) is False
    monkeypatch.setattr(board, 'move_card', lambda *a, **k: None)
    assert ex.move(7, 'I7', IP) is True


@pytest.mark.parametrize('repo, kw, bot_call', [
    (TS, dict(closes=False), False),  # the no-closing-link send-back (tangentswarm #467)
    (PTW, dict(closes=False), False),
    (TS, {}, True),  # a bot's --send-back
])
def test_a_skipped_move_of_any_other_send_back_is_no_send_back_either(repo, kw, bot_call):
    """The same class in send_back: the comment went out, the card did not move."""
    staged(repo)
    w = W([pr(repo=repo, **kw)], repo=repo)
    _skips(w)
    m = w.m(7, send_back='please fix') if bot_call else w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and 'was not moved' in res['why'] and m.gone
    assert [c for c in w.calls if 'comment' in c]  # the reason is on the PR
