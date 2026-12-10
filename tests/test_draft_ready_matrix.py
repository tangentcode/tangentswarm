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
