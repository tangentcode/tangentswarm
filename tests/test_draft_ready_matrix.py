"""tangentswarm #486: a reworked Project 6 PR stays a draft after Codex is clean.

After a rework round (Codex findings, or a conflict send-back and a rebase) the PR is a draft
in In Progress. A worker that pushed, posted "@codex review" itself and ended its turn made no
done report, so nothing marked it ready (#480, #482, #484, #485). Now a Codex-clean result on
the head of such a draft runs the done report's hold steps (p6merge.ready_draft), and the
draft's clean result is not final until Codex reviews the head again (draftclean). A draft
conversion that the rate-limit retry made while a push handoff moved the card out of In
Progress is undone (draftq.undo_if_moved).

STATE_MATRIX: the ready step for each card column, PR state, Codex state, CI state and repo it
can meet. Project 4 (platform) never gets it: it is not a swarm-flow board. No feature flag is
read. No network: GitHub is the World fake of test_p6merge."""
import threading

import pytest

from tangentswarm import advance as A, board, draftclean, draftq, eventdb, p6merge as M, webhook as W

from test_p6merge import HEAD, METH, OLD, RUNNING, TS, World, check, full, summary

P4 = 'tangentcode/platform'
RECEIPT = {'author': {'login': 'chatgpt-codex-connector'},
           'body': f"Codex Review: Didn't find any major issues.\n\n**Reviewed commit:** `{HEAD[:10]}`"}


def tools():
    asked, parked = [], []

    def ask(n, head, by, full_, repo=None, sh=None, **k):
        asked.append((repo, n, head, by, k.get('again')))
        return {'posted': True, 'kind': 'retry', 'why': 'ask again', 'round': 2}
    return asked, parked, dict(ask=ask, park=lambda pr: parked.append(pr.get('headRefName')) or 'queued the park')


class ReadyWorld(World):
    """World where `gh pr ready` makes the PR ready, as GitHub does."""

    def sh(self, argv):
        out = super().sh(argv)
        if argv[:3] == ['gh', 'pr', 'ready'] and '--undo' not in argv:
            self.prs = [dict(p, isDraft=False) for p in self.prs]
        return out


def ready(w, repo=TS, n=90, head=HEAD, **extra):
    return M.ready_draft(repo, n, head, **w.kw(**extra))


def readies(w):
    return [a for a in w.gh if a[:3] == ['gh', 'pr', 'ready']]


# (name, repo, col, pr, made ready, moved to Auto Review)
STATE_MATRIX = [
    ('in-progress-draft-clean-ts', TS, board.IN_PROGRESS, full(draft=True), True, True),
    ('in-progress-draft-clean-meth', METH, board.IN_PROGRESS, full(draft=True), True, True),
    ('in-progress-draft-receipt', TS, board.IN_PROGRESS, full(draft=True, comments=[RECEIPT]), True, True),
    ('in-progress-draft-ci-running', TS, board.IN_PROGRESS, full(draft=True, checks=[RUNNING]), True, True),
    ('auto-review-draft-clean', TS, board.AUTO_REVIEW, full(draft=True), True, False),
    ('needs-input-draft-clean', TS, board.NEEDS_INPUT, full(draft=True), False, False),
    ('blocked-draft-clean', TS, board.BLOCKED, full(draft=True), False, False),
    ('ready-col-draft-clean', TS, board.READY, full(draft=True), False, False),
    ('human-review-draft-clean', TS, board.HUMAN_REVIEW, full(draft=True), False, False),
    ('in-progress-not-draft', TS, board.IN_PROGRESS, full(), False, False),
    ('in-progress-draft-findings', TS, board.IN_PROGRESS, full(draft=True, comments=[summary(anyf=True, unres=True)]),
     False, False),
    ('in-progress-draft-no-codex', TS, board.IN_PROGRESS, full(draft=True, comments=[]), False, False),
    ('in-progress-draft-conflict', TS, board.IN_PROGRESS, full(draft=True, mergeable='CONFLICTING'), False, False),
    ('in-progress-draft-red-ci', TS, board.IN_PROGRESS, full(draft=True, checks=[check(conclusion='FAILURE')]),
     False, False),
    ('in-progress-draft-closed', TS, board.IN_PROGRESS, full(draft=True, state='CLOSED'), False, False),
    ('project-4-draft-clean', P4, board.IN_PROGRESS, full(draft=True), False, False),
]


@pytest.mark.parametrize('name,repo,col,pr,made,moved', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_ready_step_matrix(name, repo, col, pr, made, moved):
    w = World([pr])
    w.cols = [col]
    asked, parked, kw = tools()
    r = ready(w, repo=repo, **kw)
    assert bool(r.get('ready')) is made, r
    assert bool(readies(w)) is made and bool(w.moves()) is moved
    assert w.merges() == [] and w.posts == []  # never a merge, never a MethBot exception
    if made:
        assert ['gh', 'pr', 'ready', '90', '-R', repo] in w.gh
        assert asked == [(repo, 90, HEAD, 'p6merge', True)] and parked == ['p6-done-automerge']
        assert draftclean.get(repo, 90)['head'] == HEAD
    else:
        assert asked == [] and parked == [] and draftclean.get(repo, 90) is None


def test_the_issue_case_a_parked_draft_with_a_clean_receipt_becomes_ready_in_auto_review():
    """The issue's test: a draft PR in In Progress with a parked worker and a clean Codex
    receipt on its head becomes ready and moves to Auto Review, from the Codex event."""
    w = ReadyWorld([full(draft=True, comments=[RECEIPT])])
    asked, parked, kw = tools()
    ex = W.Executor(g={'gql': w.gql}, sh=w.sh, enqueue=lambda argv, by='': None, cascade=lambda: 'queued')
    ex.p6ready = lambda repo, n, head, **k: M.ready_draft(repo, n, head, **w.kw(**kw))
    ex.run(W.Action('codex', 90, args={'repo': TS}))
    assert readies(w) == [['gh', 'pr', 'ready', '90', '-R', TS]]
    edits = [a for a in w.gh if a[:3] == ['gh', 'project', 'item-edit']]
    assert len(edits) == 1 and board.for_repo(TS).option[board.AUTO_REVIEW] in edits[0]
    assert parked == ['p6-done-automerge'] and ex.errors == []
    assert any('made ready' in x for x in ex.done)
    assert [x['action'] for x in eventdb.store().rows("source='p6merge'")] == ['ready']


def test_a_conflict_send_back_then_a_rebase_with_a_clean_head_is_made_ready():
    """The conflict rework path: the PR went back for a conflict and became a draft; the worker
    rebased and force-pushed a new head (no conflict now), asked Codex itself and stopped."""
    w = World([full(draft=True, mergeable='CONFLICTING', head=OLD, comments=[summary(OLD)])])
    asked, parked, kw = tools()
    assert ready(w, head=OLD, **kw)['ready'] is False and readies(w) == []  # the conflict is the worker's
    w = World([full(draft=True, head=HEAD, comments=[summary(OLD), summary(HEAD)])])  # rebased: new head
    r = ready(w, **kw)
    assert r['ready'] is True and readies(w) and w.moves() and parked == ['p6-done-automerge']


def test_a_clean_result_of_an_older_head_does_nothing():
    w = World([full(draft=True)])
    asked, parked, kw = tools()
    r = ready(w, head=OLD, **kw)
    assert r['ready'] is False and w.gh == [] and asked == []


def test_the_webhook_runs_the_step_only_for_a_swarm_flow_draft():
    got = []

    def ex(repo, pr):
        e = W.Executor(g={'gql': lambda q, **v: {'repository': {'p': pr, 'pullRequest': pr}}}, sh=lambda a: '',
                       enqueue=lambda argv, by='': None, cascade=lambda: 'queued')
        e.p6ready = lambda *a, **k: got.append(a) or {'ready': True, 'notes': []}
        e.card = lambda n: ('ITEM', board.AUTO_REVIEW)
        e.run(W.Action('codex', 90, args={'repo': repo}))
        return e
    ex(TS, full(draft=True, comments=[RECEIPT]))
    assert got == [(TS, 90, HEAD)]
    ex(TS, full(comments=[RECEIPT]))                      # ready already: the MinBot check's job
    ex(P4, full(draft=True, comments=[RECEIPT]))          # Project 4: no ready step
    ex(TS, full(draft=True, comments=[summary(anyf=True, unres=True)]))  # findings: back to work
    assert got == [(TS, 90, HEAD)]


def test_a_dry_run_only_says_it():
    e = W.Executor(g={'gql': lambda q, **v: {'repository': {'p': full(draft=True)}}}, dry=True)
    e.p6ready = lambda *a, **k: pytest.fail('dry')
    e.repo = TS
    e.ready_draft(90, full(draft=True))
    assert e.done == [f'would run the ready step of draft {TS}#90 at {HEAD[:8]}']


# -- the draft's clean result is not final (draftclean) ----------------------------------------

def test_a_marked_head_waits_for_a_codex_review_after_the_mark():
    draftclean.mark(TS, 7, HEAD, now=lambda: 1_800_000_000.0)
    pr = {'number': 7, 'isDraft': False, 'headRefOid': HEAD, 'comments': {'nodes': [RECEIPT]},
          'reviews': {'nodes': []}, 'reviewThreads': {'nodes': []}}
    fail = A.minbot_check(pr, HEAD, TS, runs=lambda h, r: [], prs=[], wf_runs=lambda h, r: [])
    assert fail and fail[0] == 'codex' and 'since it was marked ready' in fail[1]
    assert A.minbot_check(pr, HEAD, METH, runs=lambda h, r: [], prs=[], wf_runs=lambda h, r: []) is None  # class 4
    late = dict(RECEIPT, createdAt='2027-01-15T09:00:00Z')  # after the mark
    pr2 = dict(pr, comments={'nodes': [RECEIPT, late]})
    assert A.minbot_check(pr2, HEAD, TS, runs=lambda h, r: [], prs=[], wf_runs=lambda h, r: []) is None
    review = {'author': {'login': 'chatgpt-codex-connector'}, 'submittedAt': '2027-01-15T09:00:00Z',
              'commit': {'oid': HEAD}, 'comments': {'totalCount': 0, 'nodes': []}}
    pr3 = dict(pr, reviews={'nodes': [review]})
    assert A.minbot_check(pr3, HEAD, TS, runs=lambda h, r: [], prs=[], wf_runs=lambda h, r: []) is None
    old = dict(RECEIPT, createdAt='2020-01-01T00:00:00Z')  # the draft-time result, before the mark
    assert A.minbot_check(dict(pr, comments={'nodes': [old]}), HEAD, TS, runs=lambda h, r: [], prs=[],
                          wf_runs=lambda h, r: [])[0] == 'codex'


def test_a_mark_of_another_head_does_not_hold():
    draftclean.mark(TS, 90, OLD)
    pr = full()
    assert M.problems(pr, HEAD, repo=TS) == []


def test_the_merge_check_counts_the_mark_as_a_wait():
    draftclean.mark(TS, 90, HEAD)
    pr = full()
    why = M.problems(pr, HEAD, repo=TS)
    assert len(why) == 1 and 'since it was marked ready' in why[0]
    assert M.only_waits(pr, HEAD, why, TS) and not M.only_waits(pr, HEAD, why)
    assert M.problems(pr, HEAD, repo=METH) == []  # class 4: the same number in the other repo


def test_a_done_report_on_a_marked_head_holds_and_never_merges():
    draftclean.mark(TS, 90, HEAD)
    w = World([full()])
    w.cols = [board.AUTO_REVIEW]
    asked, parked, kw = tools()
    r = w.run(**kw)
    assert r['merged'] is False and r.get('ready') is True and w.merges() == [] and w.posts == []


def test_a_failed_ready_takes_its_own_mark_off_and_parks_nothing():
    """Class 3: the mark is the gate, so a failed `gh pr ready` must not leave one behind."""
    w = World([full(draft=True)])
    asked, parked, kw = tools()

    def sh(argv):
        w.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'ready']:
            raise RuntimeError('rate limit')
        return ''
    r = M.ready_draft(TS, 90, HEAD, **dict(w.kw(**kw), sh=sh))
    assert r['ready'] is False and 'gh pr ready failed' in r['why']
    assert draftclean.get(TS, 90) is None and parked == [] and w.moves() == [] and w.posts == []


def test_a_duplicate_codex_event_readies_once():
    """Class 5: the same Codex-clean event twice; the second finds the PR ready."""
    w = ReadyWorld([full(draft=True)])
    asked, parked, kw = tools()
    assert ready(w, **kw)['ready'] is True
    tok = draftclean.get(TS, 90)['token']
    r = ready(w, **kw)
    assert r['ready'] is False and 'not a draft' in r['why']
    assert len(readies(w)) == 1 and len(w.moves()) == 1 and len(parked) == 1
    assert draftclean.get(TS, 90)['token'] == tok  # the second event did not move the mark's time


def test_a_card_moved_after_the_read_is_not_readied():
    """Class 1: the card is read again right before the first step."""
    w = World([full(draft=True)])
    w.cols = [board.NEEDS_INPUT]
    asked, parked, kw = tools()
    r = ready(w, **kw)
    assert r['ready'] is False and readies(w) == [] and draftclean.get(TS, 90) is None


def test_two_mark_writers_at_once_lose_no_mark():
    """Class 2: every write holds the lock across the read, the change and the write."""
    go = threading.Barrier(8)

    def one(i):
        go.wait()
        draftclean.mark(TS if i % 2 else METH, i, HEAD)
    ts = [threading.Thread(target=one, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(draftclean.load()) == sorted(draftclean.key(TS if i % 2 else METH, i) for i in range(8))


def test_unmark_needs_the_token_it_read():
    tok = draftclean.mark(TS, 90, HEAD)
    newer = draftclean.mark(TS, 90, HEAD)
    assert not draftclean.unmark(TS, 90, tok) and draftclean.get(TS, 90)['token'] == newer
    assert draftclean.unmark(TS, 90, newer) and draftclean.get(TS, 90) is None


# -- a late draft conversion does not leave a draft in Auto Review (draftq) ---------------------

# (col after the conversion, readied)
UNDO_MATRIX = [
    (board.AUTO_REVIEW, True),
    (board.READY, True),
    (board.IN_PROGRESS, False),
    (board.NEEDS_INPUT, False),
    (board.BLOCKED, False),
]


@pytest.mark.parametrize('after,readied', UNDO_MATRIX)
def test_a_card_that_left_the_draft_columns_during_the_retry_is_made_ready_again(after, readied):
    """#480: the retry read the card in In Progress, converted the PR, and the push handoff
    moved the card to Auto Review one second later."""
    draftq.hold(TS, 480, 100.0, now=lambda: 90.0)
    reads = [dict(state='OPEN', draft=False, col=board.IN_PROGRESS, head='h', item='I'),
             dict(state='OPEN', draft=True, col=after, head='h', item='I')]
    made = []
    got = draftq.retry_due(lambda r, n: reads.pop(0), lambda r, n: True, now=lambda: 101.0, out=lambda l: None,
                           ready=lambda r, n: made.append((r, n)))
    assert got == [(f'{TS}#480', 'readied' if readied else 'draft')]
    assert made == ([(TS, 480)] if readied else [])
    assert draftq.load() == {}


def test_a_failed_ready_after_the_conversion_is_reported_and_kept_a_draft():
    draftq.hold(TS, 480, 100.0, now=lambda: 90.0)
    reads = [dict(state='OPEN', draft=False, col=board.IN_PROGRESS, head='h', item='I'),
             dict(state='OPEN', draft=True, col=board.AUTO_REVIEW, head='h', item='I')]
    said = []

    def fail(r, n):
        raise RuntimeError('rate limit')
    got = draftq.retry_due(lambda r, n: reads.pop(0), lambda r, n: True, now=lambda: 101.0, out=said.append,
                           ready=fail)
    assert got == [(f'{TS}#480', 'draft')] and any('gh pr ready failed' in x for x in said)


# -- Codex on PR #489 (61cdb4bf): only a result for the marked head ends the wait --------------

def _marked_pr(*comments, reviews=()):
    return {'number': 7, 'isDraft': False, 'headRefOid': HEAD, 'state': 'OPEN',
            'comments': {'nodes': [RECEIPT, *comments]}, 'reviews': {'nodes': list(reviews)},
            'reviewThreads': {'nodes': []}}


LATE = '2027-01-15T09:00:00Z'  # after the mark at 1_800_000_000
CODEX_LOGIN = {'login': 'chatgpt-codex-connector'}

# (name, comments after the mark, reviews after the mark, wait ends)
RESULT_MATRIX = [
    ('error-reply', [{'author': CODEX_LOGIN, 'createdAt': LATE, 'body': 'Something went wrong. Try again.'}], [], False),
    ('older-head-review', [], [{'author': CODEX_LOGIN, 'submittedAt': LATE, 'commit': {'oid': OLD},
                                'comments': {'totalCount': 0, 'nodes': []}}], False),
    ('older-head-receipt', [dict(RECEIPT, createdAt=LATE, body=RECEIPT['body'].replace(HEAD[:10], OLD[:10]))], [],
     False),
    ('running-summary', [dict(summary(status='running', anyf=None, unres=None), createdAt=LATE)], [], False),
    ('head-receipt', [dict(RECEIPT, createdAt=LATE)], [], True),
    ('head-review', [], [{'author': CODEX_LOGIN, 'submittedAt': LATE, 'commit': {'oid': HEAD},
                          'comments': {'totalCount': 0, 'nodes': []}}], True),
    ('head-completed-summary', [dict(summary(), createdAt=LATE)], [], True),
]


@pytest.mark.parametrize('name,comments,reviews,ends', RESULT_MATRIX, ids=[r[0] for r in RESULT_MATRIX])
def test_only_a_result_for_the_marked_head_ends_the_wait(name, comments, reviews, ends):
    draftclean.mark(TS, 7, HEAD, now=lambda: 1_800_000_000.0)
    pr = _marked_pr(*comments, reviews=reviews)
    assert (draftclean.problem(pr, TS) is None) is ends
    fail = A.minbot_check(pr, HEAD, TS, runs=lambda h, r: [], prs=[], wf_runs=lambda h, r: [])
    assert (fail is None) is ends


# -- Codex on PR #489: a failed post-ready ask is retried until Codex answers -------------------

def test_every_ask_of_a_marked_head_asks_again_although_codex_answered_it():
    from tangentswarm import codexrounds as CR
    s = eventdb.store()
    full_ = dict(_marked_pr(), comments={'nodes': [dict(RECEIPT, createdAt='2020-01-01T00:00:00Z')]})
    posted = []
    assert CR.ask(7, HEAD, 't', full_, repo=TS, sh=posted.append, store=s, dry=True)['kind'] == 'skip'
    draftclean.mark(TS, 7, HEAD)
    res = CR.ask(7, HEAD, 't', full_, repo=TS, sh=posted.append, store=s, dry=True)
    assert res['kind'] == 'retry'
    assert CR.ask(7, HEAD, 't', full_, repo=METH, sh=posted.append, store=s, dry=True)['kind'] == 'skip'  # class 4


def test_the_daemon_pass_asks_until_a_result_and_drops_a_settled_mark():
    draftclean.mark(TS, 7, HEAD, now=lambda: 1_800_000_000.0)
    draftclean.mark(METH, 7, HEAD, now=lambda: 1_800_000_000.0)
    draftclean.mark(TS, 8, HEAD, now=lambda: 1_800_000_000.0)
    draftclean.mark(TS, 9, HEAD, now=lambda: 1_800_000_000.0)
    reads = {(TS, 7): _marked_pr(),                                         # still waits: ask
             (METH, 7): _marked_pr(dict(RECEIPT, createdAt=LATE)),          # answered: drop
             (TS, 8): dict(_marked_pr(), headRefOid=OLD),                   # a new head: drop
             (TS, 9): dict(_marked_pr(), state='CLOSED')}                   # closed: drop
    asked = []
    got = draftclean.retry_asks(lambda r, n: reads[(r, n)],
                                lambda r, n, h, f: asked.append((r, n, h)) or {'posted': True, 'kind': 'retry'},
                                out=lambda l: None)
    assert dict(got) == {f'{METH}#7': 'dropped', f'{TS}#7': 'retry', f'{TS}#8': 'dropped', f'{TS}#9': 'dropped'}
    assert asked == [(TS, 7, HEAD)] and sorted(draftclean.load()) == [f'{TS}#7']


@pytest.mark.parametrize('fail', ['read', 'ask'])
def test_a_failed_read_or_ask_keeps_the_mark_for_the_next_pass(fail):
    draftclean.mark(TS, 7, HEAD, now=lambda: 1_800_000_000.0)

    def boom(*a):
        raise RuntimeError('rate limit')
    read = boom if fail == 'read' else (lambda r, n: _marked_pr())
    got = draftclean.retry_asks(read, boom, out=lambda l: None)
    assert got == [(f'{TS}#7', 'kept')] and draftclean.get(TS, 7)


def test_the_daemon_runs_the_ask_retry_at_most_every_every_seconds():
    from tangentswarm import promoted
    p = promoted.Promoter.__new__(promoted.Promoter)
    draftclean.mark(TS, 7, HEAD, now=lambda: 1_800_000_000.0)
    asked = []
    kw = dict(read=lambda r, n: _marked_pr(), ask=lambda r, n, h, f: asked.append(n) or {'kind': 'skip'})
    assert p.retry_ready_asks(now=1000.0, **kw) == [(f'{TS}#7', 'skip')]
    assert p.retry_ready_asks(now=1000.0 + draftclean.EVERY - 1, **kw) is None
    assert asked == [7]


# -- Codex on PR #489: a failed ready restore after a draft conversion is kept -----------------

def test_a_failed_ready_restore_is_kept_and_retried_until_it_works():
    draftq.hold(TS, 480, 100.0, now=lambda: 90.0)
    reads = [dict(state='OPEN', draft=False, col=board.IN_PROGRESS, head='h', item='I'),
             dict(state='OPEN', draft=True, col=board.AUTO_REVIEW, head='h', item='I')]

    def fail(r, n):
        raise RuntimeError('boom')
    draftq.retry_due(lambda r, n: reads.pop(0), lambda r, n: True, now=lambda: 101.0, out=lambda l: None, ready=fail)
    e = draftq.load()[f'{TS}#480']
    assert e['action'] == 'ready'
    moved = dict(state='OPEN', draft=True, col=board.AUTO_REVIEW, head='h', item='I')
    got = draftq.retry_due(lambda r, n: moved, lambda r, n: pytest.fail('no second draft'),
                           now=lambda: e['due'] + 1, out=lambda l: None, ready=fail)
    assert got == [(f'{TS}#480', 'kept')] and draftq.load()[f'{TS}#480']['action'] == 'ready'
    made = []
    got = draftq.retry_due(lambda r, n: moved, lambda r, n: pytest.fail('no second draft'),
                           now=lambda: draftq.load()[f'{TS}#480']['due'] + 1, out=lambda l: None,
                           ready=lambda r, n: made.append(n))
    assert got == [(f'{TS}#480', 'readied')] and made == [480] and draftq.load() == {}


@pytest.mark.parametrize('card', [
    dict(state='OPEN', draft=True, col=board.IN_PROGRESS, head='h', item='I'),   # back in a draft column
    dict(state='OPEN', draft=False, col=board.AUTO_REVIEW, head='h', item='I'),  # ready already
    dict(state='CLOSED', draft=True, col=board.AUTO_REVIEW, head='h', item='I'),  # closed
])
def test_a_ready_restore_that_is_not_needed_any_more_is_dropped(card):
    draftq.hold(TS, 480, 100.0, now=lambda: 90.0, action='ready')
    got = draftq.retry_due(lambda r, n: card, lambda r, n: pytest.fail('no draft'), now=lambda: 101.0,
                           out=lambda l: None, ready=lambda r, n: pytest.fail('no ready'))
    assert got == [(f'{TS}#480', 'dropped')] and draftq.load() == {}


def test_a_failed_read_keeps_a_ready_restore_a_ready_restore():
    draftq.hold(TS, 480, 100.0, now=lambda: 90.0, action='ready')

    def boom(r, n):
        raise RuntimeError('net')
    draftq.retry_due(boom, lambda r, n: pytest.fail('no draft'), now=lambda: 101.0, out=lambda l: None)
    assert draftq.load()[f'{TS}#480']['action'] == 'ready'


# -- tangentswarm #492: the ready step resolves the Codex threads the worker addressed ---------

from test_p6merge import addressed, on_branch  # noqa: E402

# (name, repo, threads, branch oids, resolved ids, made ready)
THREAD_MATRIX = [
    ('addressed-ts', TS, [addressed()], (OLD, 'c' * 40, HEAD), ['TA'], True),
    ('addressed-meth', METH, [addressed()], (OLD, 'c' * 40, HEAD), ['TA'], True),
    ('three-addressed', TS, [addressed('T1'), addressed('T2'), addressed('T3')], (OLD, 'c' * 40, HEAD),
     ['T1', 'T2', 'T3'], True),
    ('not-addressed', TS, [addressed(reply='Will look.')], (OLD, 'c' * 40, HEAD), [], False),
    ('fix-not-on-branch', TS, [addressed()], (OLD, HEAD), [], False),
    ('one-addressed-one-not', TS, [addressed('T1'), addressed('T2', reply='Will look.')], (OLD, 'c' * 40, HEAD),
     ['T1'], False),
]


@pytest.mark.parametrize('name,repo,threads,oids,resolved,made', THREAD_MATRIX, ids=[r[0] for r in THREAD_MATRIX])
def test_ready_step_thread_matrix(name, repo, threads, oids, resolved, made):
    """The issue's tests: a Codex-clean draft whose open Codex threads the worker addressed is
    resolved and made ready; a thread the worker did not address keeps it a draft."""
    w = World([on_branch(full(draft=True, threads=threads), oids=oids)])
    asked, parked, kw = tools()
    r = ready(w, repo=repo, **kw)
    assert w.resolves == resolved
    assert bool(r.get('ready')) is made, r
    assert bool(readies(w)) is made and w.merges() == [] and w.posts == []
    if not made:
        assert 'unresolved review thread(s)' in r['why'] and asked == [] and parked == []


def test_a_resolve_that_fails_keeps_the_draft():
    """Class 3: a resolve GitHub refused or did not confirm is no resolve: no ready."""
    for fails, ok in ((True, True), (False, False)):
        w = World([on_branch(full(draft=True, threads=[addressed()]))])
        w.resolve_fails, w.resolve_ok = fails, ok
        asked, parked, kw = tools()
        r = ready(w, **kw)
        assert w.resolves == ['TA'] and r['ready'] is False and readies(w) == [] and parked == []
        assert '1 unresolved review thread(s)' in r['why']


def test_the_draft_is_read_again_after_the_resolve():
    """Class 1: a push that came while the threads were resolved stops the ready step."""
    first = on_branch(full(draft=True, threads=[addressed()]))
    moved = on_branch(full(draft=True, head='c' * 40, threads=[addressed()]), oids=(OLD, 'c' * 40))
    w = World([first, moved])
    asked, parked, kw = tools()
    r = ready(w, **kw)
    assert w.resolves == ['TA'] and r['ready'] is False and 'not a draft at' in r['why']
    assert readies(w) == [] and asked == [] and parked == []


def test_a_duplicate_codex_event_resolves_once():
    """Class 5: the second event reads the threads resolved and the PR ready: nothing to do."""
    w = ReadyWorld([on_branch(full(draft=True, threads=[addressed()]))])
    asked, parked, kw = tools()
    assert ready(w, **kw)['ready'] is True
    r = ready(w, **kw)
    assert w.resolves == ['TA'] and r['ready'] is False and len(readies(w)) == 1


def test_a_hold_merge_repo_resolves_nothing(monkeypatch):
    w = World([on_branch(full(draft=True, threads=[addressed()]))])
    monkeypatch.setattr(M.P6Merge, 'held', lambda self: True)
    asked, parked, kw = tools()
    r = ready(w, **kw)
    assert r['ready'] is False and 'hold_merge' in r['why'] and w.resolves == []
