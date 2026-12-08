"""tangentswarm #174: the empty-diff check and the commits-of-another-open-PR check.

Platform #611 ended with an empty diff on Dec 1: #613 had pulled in #611's branch on Nov 27,
#613 merged, then #611's worker merged main. Nothing caught it.
"""
import pytest
from minbotfake import CODEX_BOT

from tangentswarm import advance as A
from tangentswarm import board, flow, gatechecks as G, proc

H = 'a' * 40


def receipt(head):
    return {'author': CODEX_BOT,
            'body': f"Codex Review: Didn't find any major issues. :+1:\n\n**Reviewed commit:** `{head[:10]}`"}


def codex_pr(n=7, head=H, changed=3, **kw):
    d = {'number': n, 'isDraft': False, 'headRefOid': head, 'baseRefName': 'main', 'changedFiles': changed,
         'comments': {'nodes': [receipt(head)]}, 'reviews': {'nodes': []}, 'reviewThreads': {'nodes': []},
         'closingIssuesReferences': {'nodes': []}}
    d.update(kw)
    return d


def opr(n, head, *more, changed=3):
    """One open_pr_commits() record: head and more are its commits (not on main)."""
    return dict(number=n, head=head, base='main', changed=changed, commits={head, *more})


# #611: commits s1, s2 (head s2). #613 merged #611's branch at s2, then added c1 (head c1).
S1, S2, C1, S3 = '1' * 40, '2' * 40, '3' * 40, '4' * 40


# --- carried: which PR owns shared work ---------------------------------------------------

def test_a_pr_that_merged_another_open_prs_branch_carries_it():
    prs = [opr(611, S2, S1), opr(613, C1, S1, S2)]
    assert A.carried(613, prs) == [611]
    assert A.carried(611, prs) == []  # only one of the two is held, so #611 can land


def test_when_both_moved_on_the_lower_number_owns_the_shared_work():
    prs = [opr(611, S3, S1, S2), opr(613, C1, S1, S2)]  # #611 got s3 after #613 merged it
    assert A.carried(613, prs) == [611] and A.carried(611, prs) == []


def test_a_pr_inside_another_pr_is_not_held_even_with_a_higher_number():
    prs = [opr(611, C1, S1, S2), opr(613, S2, S1)]  # #611 merged #613's branch
    assert A.carried(611, prs) == [613] and A.carried(613, prs) == []


def test_two_prs_on_the_same_head_hold_the_higher_number():
    prs = [opr(611, S2, S1), opr(613, S2, S1)]
    assert A.carried(613, prs) == [611] and A.carried(611, prs) == []


def test_prs_with_no_shared_commit_carry_nothing():
    prs = [opr(611, S2, S1), opr(613, C1), opr(7, H)]
    assert [A.carried(n, prs) for n in (611, 613, 7)] == [[], [], []]
    assert A.carried(99, prs) == []  # not open: nothing to compare


def page(nodes, after=None):
    return {'repository': {'pullRequests': {'pageInfo': {'hasNextPage': after is not None, 'endCursor': after},
                                            'nodes': nodes}}}


def node(n, head, *more, changed=3, total=None):
    oids = [*more, head]
    return {'number': n, 'headRefOid': head, 'baseRefName': 'main', 'changedFiles': changed,
            'commits': {'totalCount': len(oids) if total is None else total,
                        'nodes': [{'commit': {'oid': o}} for o in oids]}}


def test_open_pr_commits_reads_the_open_prs_in_one_query():
    seen = []

    def gql(q, **v):
        seen.append((q, v))
        return page([node(611, S2, S1, changed=0)])
    prs = A.REAL_OPEN_PR_COMMITS('tangentcode/platform', gql=gql)
    assert prs == [dict(number=611, head=S2, base='main', changed=0, total=2, commits={S1, S2})]
    assert len(seen) == 1 and 'states:OPEN' in seen[0][0]
    assert seen[0][1] == {'owner': 'tangentcode', 'name': 'platform', 'after': None}


def test_open_pr_commits_reads_every_page():
    """Codex on PR #175: with more than 100 open PRs the read gave the oldest 100 only, so a
    newer PR that carries an older one passed."""
    pages = {None: page([node(611, S2, S1)], after='c1'), 'c1': page([node(613, C1, S1, S2)])}
    seen = []
    prs = A.REAL_OPEN_PR_COMMITS('o/r', gql=lambda q, **v: seen.append(v['after']) or pages[v['after']])
    assert seen == [None, 'c1'] and [p['number'] for p in prs] == [611, 613]
    assert A.carried(613, prs) == [611]


def test_open_pr_commits_never_returns_a_part_of_the_list(monkeypatch):
    with pytest.raises(RuntimeError, match='no cursor'):
        A.REAL_OPEN_PR_COMMITS('o/r', gql=lambda q, **v: page([node(611, S2)], after=''))
    monkeypatch.setattr(A, 'OPEN_PRS_PAGES', 2)
    with pytest.raises(RuntimeError, match='more than 200 open PRs'):
        A.REAL_OPEN_PR_COMMITS('o/r', gql=lambda q, **v: page([node(611, S2)], after='next'))


def test_a_failed_page_is_a_failed_check_not_a_pass_on_a_part(monkeypatch):
    """A failed second page raises out of minbot_check (hr-gate's head_check makes it a fail)."""
    def gql(q, after=None, **v):
        if after:
            raise RuntimeError('page 2 failed')
        return page([node(611, S2, S1)], after='c1')
    monkeypatch.setattr(A, 'open_pr_commits', A.REAL_OPEN_PR_COMMITS)
    with pytest.raises(RuntimeError, match='page 2 failed'):
        A.minbot_check(codex_pr(n=613, head=C1), C1, gql=gql)


# --- one land order for all the PRs (Codex on PR #175) --------------------------------------

def test_three_overlapping_prs_never_hold_each_other_in_a_cycle():
    """Codex's case: #1 {x,a,b} head b, #2 {x,c} head c, #3 {x,a} head a. A rule per pair
    gave 1 -> 3 -> 2 -> 1 and held all three."""
    X, Aa, B, C = '5' * 40, '6' * 40, '7' * 40, '8' * 40
    prs = [opr(1, B, X, Aa), opr(2, C, X), opr(3, Aa, X)]
    held = {n: A.carried(n, prs) for n in (1, 2, 3)}
    assert held == {1: [2, 3], 2: [], 3: [2]}
    assert [n for n, w in held.items() if not w] == [2]  # one of them can land now


def test_the_holds_never_make_a_cycle_in_any_group():
    """Each held PR waits only on PRs before it in one order, for every mix of shared work."""
    import itertools
    import random
    rnd = random.Random(175)
    oids = [f'{i:040x}' for i in range(1, 7)]
    for _ in range(300):
        prs = [opr(n, *rnd.sample(oids, rnd.randint(1, 4))) for n in range(1, rnd.randint(2, 6))]
        held = {p['number']: A.carried(p['number'], prs) for p in prs}
        for a, b in itertools.permutations(held, 2):
            assert not (b in held[a] and a in held[b])
        order = sorted(prs, key=A.land_order)
        rank = {p['number']: i for i, p in enumerate(order)}
        assert all(rank[m] < rank[n] for n, ws in held.items() for m in ws)


def test_the_commit_count_comes_from_github_not_the_capped_list():
    """total is GitHub's totalCount: a PR with 150 commits is after one with 101, even when
    each list holds its last 100 only."""
    big = dict(opr(611, S2, S1), total=150)
    small = dict(opr(613, C1, S1), total=101)
    assert A.carried(611, [big, small]) == [613] and A.carried(613, [big, small]) == []


# --- minbot_check: the two new facts ------------------------------------------------------

def test_minbot_check_fails_an_empty_diff_first():
    assert A.minbot_check(codex_pr(changed=0), H) == ('empty', f'the diff against its base is empty at {H[:8]}')
    assert A.minbot_check(codex_pr(changed=0, isDraft=True), H)[0] == 'empty'
    assert A.minbot_check(codex_pr(changed=None), H) is None  # a read with no changedFiles is not empty


def test_minbot_check_holds_a_pr_that_carries_another_open_prs_commits_and_names_it():
    prs = [opr(611, S2, S1), opr(613, C1, S1, S2)]
    kind, why = A.minbot_check(codex_pr(n=613, head=C1), C1, prs=prs)
    assert kind == 'carries' and '#611' in why and '#611 has to land first' in why
    assert A.minbot_check(codex_pr(n=611, head=S2), S2, prs=prs) is None


def test_a_normal_pr_passes_minbot_check_with_other_open_prs():
    prs = [opr(611, S2, S1), opr(7, H, C1)]
    assert A.minbot_check(codex_pr(), H, prs=prs) is None


# --- the MinBot step and swarm-advance --minbot -------------------------------------------

@pytest.fixture
def world(monkeypatch):
    return make_world(monkeypatch)


def make_world(monkeypatch):
    """The board, the PR reads, the open PRs and every write, as fakes (also for
    test_carried_matrix: a plain function, since a fixture is never imported)."""
    w = {'cols': {}, 'details': {}, 'prs': [], 'moves': [], 'posts': [], 'evidence': [], 'out': [], 'queued': []}

    class G2(dict):
        def __init__(self):
            super().__init__(gql=lambda q, **v: {'repository': {f'p{n}': d for n, d in w['details'].items()}},
                             fetch=lambda n, refresh=False: {'number': n},
                             list_hr_prs=lambda refresh=False: [],
                             evaluate=lambda pr, hr_peers=None, scratch=None: ([
                                 ('1 not draft', True, ''), ('2 mergeable onto main', True, ''),
                                 ('3 Codex clean on head', True, ''), ('5 CI green (Linux)', True, '')], {}),
                             ScratchRepo=Scratch)
    monkeypatch.setattr('tangentswarm.promoted.read_columns', lambda gql, max_age=0: w['cols'])
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: w['prs'])
    monkeypatch.setattr(A, 'queue_cascade', lambda qdir=None: w['queued'].append(1) or 'queued')
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, n=None, **k: w['moves'].append((item, col)))
    monkeypatch.setattr(proc, 'sh', lambda *argv, **k: w['posts'].append(list(argv)))
    w['g'] = G2()
    w['adv'] = lambda dry=False: A.Advance(g=w['g'], dry_run=dry, out=w['out'].append,
                                           minbot=lambda *a: w['evidence'].append(a))
    return w


class Scratch:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_an_empty_auto_review_pr_goes_to_needs_input_with_the_question(world):
    world['cols'] = {board.AUTO_REVIEW: [dict(number=611, head=S2, item='I611')]}
    world['details'] = {611: codex_pr(n=611, head=S2, changed=0)}
    assert world['adv']().minbot_one(611) == 0
    assert world['moves'] == [('I611', board.NEEDS_INPUT)]
    assert len(world['posts']) == 1
    argv = world['posts'][0]
    assert argv[:4] == ['gh', 'pr', 'comment', '611']
    body = argv[argv.index('--body') + 1]
    assert A.EMPTY_QUESTION in body and '<!-- swarm-needs-input -->' in body
    assert ("This PR has no changes left, probably because another PR already merged them. "
            "Close it as superseded?") in body
    assert any('Auto Review -> Needs Input' in line for line in world['out'])
    # a second run on the same head does not ask again
    world['adv']().minbot_one(611)
    assert len(world['posts']) == 1


def test_an_empty_ready_pr_goes_to_needs_input_too(world):
    world['cols'] = {board.READY: [dict(number=611, head=S2, item='I611')]}
    world['details'] = {611: codex_pr(n=611, head=S2, changed=0)}
    world['adv']().minbot_one(611)
    assert world['moves'] == [('I611', board.NEEDS_INPUT)] and len(world['posts']) == 1 and world['queued'] == []


def test_an_empty_pr_in_a_dry_run_is_not_moved(world):
    world['cols'] = {board.AUTO_REVIEW: [dict(number=611, head=S2, item='I611')]}
    world['details'] = {611: codex_pr(n=611, head=S2, changed=0)}
    world['adv'](dry=True).minbot_one(611)
    assert world['moves'] == [] and world['posts'] == []
    assert any('would go Auto Review -> Needs Input' in line for line in world['out'])


def test_an_auto_review_pr_that_carries_another_open_pr_is_held_and_the_hold_names_it(world):
    world['cols'] = {board.AUTO_REVIEW: [dict(number=613, head=C1, item='I613')]}
    world['details'] = {613: codex_pr(n=613, head=C1)}
    world['prs'] = [opr(611, S2, S1), opr(613, C1, S1, S2)]
    world['adv']().minbot_one(613)
    assert world['moves'] == [] and world['queued'] == []
    assert '#611 has to land first' in world['out'][-1]
    (call,) = world['evidence']
    body = call[call.index('--body') + 1]
    assert call[call.index('--title') + 1] == 'MinBot check' and '#611 has to land first' in body
    assert 'held back from Ready, Staging and Human Review' in body
    world['adv']().minbot_one(613)  # once per head
    assert len(world['evidence']) == 1


def test_a_ready_pr_that_carries_another_open_pr_stays_held_in_ready(world):
    world['cols'] = {board.READY: [dict(number=613, head=C1, item='I613')]}
    world['details'] = {613: codex_pr(n=613, head=C1)}
    world['prs'] = [opr(611, S2, S1), opr(613, C1, S1, S2)]
    world['adv']().minbot_one(613)
    assert world['moves'] == [] and world['queued'] == []
    assert world['out'] == [f'#613 in Ready: no MinBot pass on {C1[:8]}: ' + A.carried_why([611])]


def test_a_normal_auto_review_pr_still_reaches_ready(world):
    world['cols'] = {board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    world['details'] = {7: codex_pr()}
    world['prs'] = [opr(611, S2, S1), opr(613, C1, S1, S2), opr(7, H)]
    world['adv']().minbot_one(7)
    assert world['moves'] == [('I7', board.READY)] and world['posts'] == [] and world['evidence'] == []


# --- hr-gate condition 4 (the Staging and Human Review gate) ------------------------------

def test_condition_4_fails_an_empty_pr_and_a_pr_that_carries_another(monkeypatch):
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=A.REPO: state['d'])
    state = {'d': codex_pr(n=613, head=C1)}
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: [opr(611, S2, S1), opr(613, C1, S1, S2)])
    pr = {'number': 613, 'headRefOid': C1, 'comments': {'nodes': []}}
    ok, why = G.minbot_pass(pr['comments']['nodes'], [('head', C1)], pr=pr)
    assert not ok and '#611 has to land first' in why
    state['d'] = codex_pr(n=613, head=C1, changed=0)
    ok, why = G.minbot_pass(pr['comments']['nodes'], [('head', C1)], pr=pr)
    assert not ok and A.EMPTY_WHY in why
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: [opr(613, C1)])
    state['d'] = codex_pr(n=613, head=C1)
    assert G.minbot_pass(pr['comments']['nodes'], [('head', C1)], pr=pr)[0]


# --- the Staging pull (Ready -> Staging, also the pre-merged shortcut of #136) -------------

def test_the_pull_skips_held_ready_prs_and_moves_an_empty_one_to_needs_input(world):
    world['prs'] = [opr(611, S2, S1), opr(613, C1, S1, S2), opr(612, S3, changed=0), opr(7, H)]
    f = flow.Flow(dry_run=False, out=lambda line: None, g=world['g'])
    ready = [dict(number=n, head=h, item=f'I{n}', draft=False) for n, h in ((613, C1), (612, S3), (611, S2), (7, H))]
    keep = f.held_back(ready)
    assert [p['number'] for p in keep] == [611, 7]
    assert world['moves'] == [('I612', board.NEEDS_INPUT)] and len(world['posts']) == 1
    assert any('#613 is held in Ready' in n and '#611 has to land first' in n for n in f.notes)


def test_the_pull_holds_nothing_when_the_open_pr_read_fails(world, monkeypatch):
    def boom(repo=None, gql=None):
        raise RuntimeError('rate limit')
    monkeypatch.setattr(A, 'open_pr_commits', boom)
    f = flow.Flow(dry_run=False, out=lambda line: None, g=world['g'])
    ready = [dict(number=7, head=H, item='I7', draft=False)]
    assert f.held_back(ready) == ready and 'hr-gate condition 4 runs them' in f.notes[-1]


def test_a_pulled_pr_whose_gate_says_empty_goes_to_needs_input(world, monkeypatch):
    """The full gate path of a pull (and the #136 shortcut that falls back to it)."""
    monkeypatch.setattr(flow, 'drop_pull', lambda n: world.setdefault('dropped', []).append(n))
    f = flow.Flow(dry_run=False, out=lambda line: None, g=world['g'])
    world['g']['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': S2, 'baseRefName': 'main'}
    world['g']['evaluate'] = lambda pr, hr_peers=None, scratch=None: (
        [('4 MinBot pass on head', False, f'MinBot check on head {S2[:8]}: {A.EMPTY_WHY} at {S2[:8]}')], {})
    prs = {611: dict(number=611, head=S2, item='I611', col=board.READY, state='OPEN', draft=False)}
    f.advance(dict(pr=611, head=S2, started=f.now()), prs, Scratch())
    assert world['dropped'] == [611] and world['moves'] == [('I611', board.NEEDS_INPUT)]
    assert len(world['posts']) == 1


# --- the retry of a held Auto Review PR (Codex on PR #175) ----------------------------------

def cascade(world):
    """A Cascade with the world's fakes, for its auto_review step (as test_advance.cascade_ar)."""
    c = A.Cascade.__new__(A.Cascade)
    c.g, c.dry, c.out, c.why, c.moved = world['g'], False, world['out'].append, [], []
    c.minbot = lambda *a: world['evidence'].append(a)
    return c


def held_613(world):
    world['cols'] = {board.AUTO_REVIEW: [dict(number=613, head=C1, item='I613')]}
    world['details'] = {613: codex_pr(n=613, head=C1)}
    world['prs'] = [opr(611, S2, S1), opr(613, C1, S1, S2)]
    world['adv']().minbot_one(613)
    assert world['moves'] == [] and A.load_failed()['613']['waits'] == [611]


def test_a_held_auto_review_pr_is_retried_when_the_pr_it_waits_on_lands(world):
    """The record named only the PR's own facts, so the retry saw nothing new after #611
    merged, and #613 sat in Auto Review."""
    held_613(world)
    cascade(world).auto_review(world['cols'])  # nothing new: no retry
    assert world['moves'] == [] and not any('retry' in line for line in world['out'])
    world['prs'] = [opr(613, C1)]  # #611 merged; its commits are on main now
    cascade(world).auto_review(world['cols'])
    assert world['moves'] == [('I613', board.READY)]
    assert '613' not in A.load_failed()


def test_a_held_pr_is_retried_when_the_pr_it_waits_on_closes_without_a_merge(world):
    held_613(world)
    world['prs'] = [opr(613, C1, S1, S2)]  # #611 closed; #613 owns the work now
    cascade(world).auto_review(world['cols'])
    assert world['moves'] == [('I613', board.READY)]


def test_the_retry_reads_the_open_prs_once_and_only_for_a_pr_that_waits(world, monkeypatch):
    held_613(world)
    reads = []
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: reads.append(1) or world['prs'])
    world['cols'][board.AUTO_REVIEW].append(dict(number=7, head=H, item='I7'))
    world['details'][7] = codex_pr()
    A.save_failed(7, A.minbot_state(world['details'][7]))  # failed for its own facts: no waits
    cascade(world).auto_review(world['cols'])
    assert reads == [1] and world['moves'] == []


def test_a_failed_open_pr_read_in_the_retry_tries_again_later(world, monkeypatch):
    held_613(world)

    def boom(repo=None, gql=None):
        raise RuntimeError('rate limit')
    monkeypatch.setattr(A, 'open_pr_commits', boom)
    cascade(world).auto_review(world['cols'])  # the retry runs; the check fails on the read
    assert world['moves'] == []
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: [opr(613, C1)])
    cascade(world).auto_review(world['cols'])
    assert world['moves'] == [('I613', board.READY)]


def test_a_record_without_waits_compares_as_before(world):
    d = codex_pr()
    assert 'waits' not in A.minbot_state(d) and A.minbot_state(d, waits=[611])['waits'] == [611]


def test_closing_a_pr_that_an_auto_review_pr_waits_on_wakes_the_cascade():
    """Neighbor: a close without a merge queued a cascade only from Human Review or Staging."""
    from tangentswarm import webhook as W
    from test_webhook import Fake
    A.save_failed(613, dict(A.minbot_state(codex_pr(n=613, head=C1)), waits=[611]))
    ex = Fake(col=board.IN_PROGRESS)
    ex.run(W.Action('closed', 611))
    assert ex.cascades == [1]
    ex = Fake(col=board.IN_PROGRESS)
    ex.run(W.Action('closed', 612))  # nothing waits on #612
    assert ex.cascades == []


def test_a_close_of_the_same_number_in_another_repo_wakes_nothing():
    """AGENTS.md class 4: the failed-check store holds platform PRs; #611 of another repo is
    another PR."""
    from tangentswarm import webhook as W
    from test_webhook import Fake
    A.save_failed(613, dict(A.minbot_state(codex_pr(n=613, head=C1)), waits=[611]))
    ex = Fake(col=board.IN_PROGRESS)
    ex.repo = 'tangentcode/other'
    assert not ex.waited_on(611)
    ex.repo = W.REPO
    assert ex.waited_on(611)


def test_the_record_names_the_prs_from_the_read_that_failed_the_check(world, monkeypatch):
    """Codex on PR #175 (b23fa5ab): #611 landed between the check's read and a second read
    for the record, so the record said waits [] and no retry ever came. One read now serves
    both."""
    world['cols'] = {board.AUTO_REVIEW: [dict(number=613, head=C1, item='I613')]}
    world['details'] = {613: codex_pr(n=613, head=C1)}
    reads = iter([[opr(611, S2, S1), opr(613, C1, S1, S2)], [opr(613, C1)]])  # #611 lands after read 1
    calls = []
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: calls.append(1) or next(reads))
    world['adv']().minbot_one(613)
    assert world['moves'] == [] and calls == [1]
    assert A.load_failed()['613']['waits'] == [611]
    cascade(world).auto_review(world['cols'])  # the next read has no #611: retry, pass
    assert world['moves'] == [('I613', board.READY)] and calls == [1, 1]


def test_one_minbot_pass_reads_the_open_prs_once_for_all_its_prs(world, monkeypatch):
    world['cols'] = {board.AUTO_REVIEW: [dict(number=613, head=C1, item='I613'), dict(number=612, head=S3, item='I612')]}
    world['details'] = {613: codex_pr(n=613, head=C1), 612: codex_pr(n=612, head=S3, isDraft=True)}
    calls = []
    monkeypatch.setattr(A, 'open_pr_commits',
                        lambda repo=None, gql=None: calls.append(1) or [opr(611, S2, S1), opr(613, C1, S1, S2), opr(612, S3)])
    world['adv']().minbot_pass(world['cols'])
    assert calls == [1] and A.load_failed()['613']['waits'] == [611]


def test_a_failed_read_in_the_pass_is_not_kept_for_the_next_call(world, monkeypatch):
    seen = []

    def flaky(repo=None, gql=None):
        seen.append(1)
        if len(seen) == 1:
            raise RuntimeError('rate limit')
        return [opr(7, H)]
    monkeypatch.setattr(A, 'open_pr_commits', flaky)
    read = world['adv']().open_prs_once()
    with pytest.raises(RuntimeError):
        read()
    assert read() == [opr(7, H)] and read() == [opr(7, H)] and len(seen) == 2
