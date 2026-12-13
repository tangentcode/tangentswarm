"""tangentswarm #445: an outdated Codex thread does not block the Ready check (readymerge,
plain=True) when Codex's latest receipt on the current head reports no major issues. The sweep
resolves it with a short note that points to the receipt. A thread that is not outdated still
blocks.

State matrix (AGENTS.md, #243): Ready empty, one PR, several PRs; Project 4 (staging) and
Project 6 (no staging); an unlabeled PR and a PR routed to Human Review (approved) at the head
of Ready; the receipt clean, with findings, on an older head, or missing; the thread outdated or
not, Codex's or not. No feature flag reads this code.
"""
import copy

import pytest

from tangentswarm import board, readymerge as R
from test_readysweep_matrix import NEW, PTW, S, TS, World, merge_argv, pr, required, sweep

CODEX = 'chatgpt-codex-connector[bot]'
CLEAN = "Codex Review: Didn't find any major issues. Nice.\n\nReviewed commit: `{}`"
FINDINGS = "Codex Review: Here are some automated review suggestions.\n\nReviewed commit: `{}`"


def receipt(body, head=S, n=1):
    return {'author': {'login': CODEX}, 'body': body.format(head[:8]), 'url': f'https://gh/c/{n}'}


def thread(tid, outdated=True, by=CODEX, resolved=False):
    return {'id': tid, 'isResolved': resolved, 'isOutdated': outdated,
            'comments': {'nodes': [{'author': {'login': by}, 'originalCommit': {'oid': 'o' * 40}}]}}


def opr(n=7, repo=PTW, threads=(), comments=(), reviews=(), **kw):
    p = pr(n=n, repo=repo, **kw)
    p['reviewThreads'] = {'pageInfo': {}, 'nodes': copy.deepcopy(list(threads))}
    p['comments'] = {'nodes': copy.deepcopy(list(comments))}
    p['reviews'] = {'nodes': copy.deepcopy(list(reviews))}
    return p


class GWorld(World):
    """World with the two thread mutations: resolve marks the thread resolved."""

    def __init__(self, *a, fail_q=(), **k):
        super().__init__(*a, **k)
        self.muts, self.fail_q = [], fail_q

    def gql(self, q, **v):
        if q.startswith('mutation'):
            kind = 'resolve' if 'resolveReviewThread' in q else 'reply'
            self.muts.append((kind, v))
            if kind in self.fail_q:
                raise RuntimeError('boom')
            if kind == 'resolve':
                for p in self.prs.values():
                    for t in p['reviewThreads']['nodes']:
                        if t['id'] == v['id']:
                            t['isResolved'] = True
            return {}
        return super().gql(q, **v)

    def kinds(self):
        return [(k, v['id']) for k, v in self.muts]


# -- the rule: one Ready PR, Project 4 and Project 6 ----------------------------------------------

STATE_MATRIX = [
    # (cell, threads, comments, reviews, merged, resolved)
    ('outdated Codex thread, latest receipt on head clean', [thread('T1')], [receipt(CLEAN)], [], True, ['T1']),
    ('two outdated Codex threads, clean receipt', [thread('T1'), thread('T2')], [receipt(CLEAN)], [], True,
     ['T1', 'T2']),
    ('outdated Codex thread, no receipt', [thread('T1')], [], [], False, []),
    ('outdated Codex thread, receipt with findings', [thread('T1')], [receipt(FINDINGS)], [], False, []),
    ('outdated Codex thread, clean receipt then a later findings receipt on head', [thread('T1')],
     [receipt(CLEAN, n=1), receipt(FINDINGS, n=2)], [], False, []),
    ('outdated Codex thread, clean receipt only on an older head', [thread('T1')], [receipt(CLEAN, head=NEW)], [],
     False, []),
    ('outdated Codex thread, clean receipt by a non-Codex author', [thread('T1')],
     [dict(receipt(CLEAN), author={'login': 'someone'})], [], False, []),
    ('outdated Codex thread, clean receipt, but a Codex review of head with comments', [thread('T1')],
     [receipt(CLEAN)], [{'author': {'login': CODEX}, 'commit': {'oid': S},
                         'comments': {'totalCount': 1, 'nodes': [{'body': 'bug'}]}}], False, []),
    ('not outdated Codex thread, clean receipt', [thread('T1', outdated=False)], [receipt(CLEAN)], [], False, []),
    ('outdated non-Codex thread, clean receipt', [thread('T1', by='someone')], [receipt(CLEAN)], [], False, []),
    ('outdated Codex thread plus a live one, clean receipt', [thread('T1'), thread('T2', outdated=False)],
     [receipt(CLEAN)], [], False, []),
    ('no threads, clean receipt', [], [receipt(CLEAN)], [], True, []),
]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('cell, threads, comments, reviews, merged, resolved', STATE_MATRIX,
                         ids=[c[0] for c in STATE_MATRIX])
def test_the_outdated_thread_rule(repo, cell, threads, comments, reviews, merged, resolved):
    R.note_staged(repo, 7, S, board.READY)
    w = GWorld([opr(repo=repo, threads=threads, comments=comments, reviews=reviews)], repo=repo)
    res = w.m(7).run()
    assert (res['state'] == 'merged') is merged, res
    if not merged:
        assert 'unresolved review thread' in res['why'] and w.merges() == []
    assert [t for k, t in w.kinds() if k == 'resolve'] == resolved
    assert [t for k, t in w.kinds() if k == 'reply'] == resolved
    for k, v in w.muts:
        if k == 'reply':
            assert 'https://gh/c/1' in v['body'] and S[:8] in v['body']


@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_threads_are_resolved_before_the_merge(repo):
    R.note_staged(repo, 7, S, board.READY)
    w = GWorld([opr(repo=repo, threads=[thread('T1')], comments=[receipt(CLEAN)])], repo=repo)
    order = []
    sh, gql = w.sh, w.gql
    w.sh = lambda argv: order.append(argv[:3]) or sh(argv)
    w.gql = lambda q, **v: (order.append('mut') if q.startswith('mutation') else None) or gql(q, **v)
    assert w.m(7).run()['state'] == 'merged'
    assert order.index('mut') < order.index(['gh', 'pr', 'merge'])


@pytest.mark.parametrize('repo', [PTW, TS])
def test_a_human_review_pr_at_the_head_of_ready_with_an_outdated_thread(repo):
    R.note_staged(repo, 7, S, board.HUMAN_REVIEW)
    w = GWorld([opr(repo=repo, threads=[thread('T1')], comments=[receipt(CLEAN)])], repo=repo)
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait and w.muts == []  # Michal's move first
    R.note_approved(repo, 7, S)
    assert w.m(7).run()['state'] == 'merged' and w.kinds() == [('resolve', 'T1'), ('reply', 'T1')]


# -- the sweep: Ready empty, several PRs ----------------------------------------------------------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_an_empty_ready_column_resolves_nothing(repo):
    w = GWorld([], repo=repo)
    res, told = sweep(w)
    assert res == [] and w.muts == [] and told == []


@pytest.mark.parametrize('repo', [PTW, TS])
def test_several_ready_prs_each_by_its_own_receipt(repo):
    for n in (7, 8, 9):
        R.note_staged(repo, n, S, board.READY)
    w = GWorld([opr(7, repo=repo, threads=[thread('A')], comments=[receipt(CLEAN)]),
                opr(8, repo=repo, threads=[thread('B')], comments=[receipt(FINDINGS)]),
                opr(9, repo=repo)], repo=repo)
    res, told = sweep(w)
    assert [r['state'] for r in res] == ['merged', 'refused', 'merged']
    assert w.merges() == [merge_argv(7, repo), merge_argv(9, repo)]
    assert w.kinds() == [('resolve', 'A'), ('reply', 'A')]
    assert [(k, r, n) for k, r, n, _ in told] == [('exception', repo, 8)]


# -- the self-check classes -----------------------------------------------------------------------

def test_a_dry_run_resolves_nothing():
    R.note_staged(PTW, 7, S, board.READY)
    w = GWorld([opr(threads=[thread('T1')], comments=[receipt(CLEAN)])])
    assert w.m(7, dry=True).run()['state'] == 'dry' and w.muts == [] and w.calls == []


def test_a_failed_resolve_posts_no_note_and_never_stops_the_merge():
    """Class 3: the note goes only after the resolve went through."""
    R.note_staged(PTW, 7, S, board.READY)
    w = GWorld([opr(threads=[thread('T1')], comments=[receipt(CLEAN)])], fail_q=('resolve',))
    res = w.m(7).run()
    assert res['state'] == 'merged' and w.kinds() == [('resolve', 'T1')]
    assert any('not resolved' in x for x in res['notes'])


def test_a_failed_note_is_a_note_and_the_merge_stands():
    R.note_staged(PTW, 7, S, board.READY)
    w = GWorld([opr(threads=[thread('T1')], comments=[receipt(CLEAN)])], fail_q=('reply',))
    res = w.m(7).run()
    assert res['state'] == 'merged' and any('note failed' in x for x in res['notes'])


def test_a_second_pass_after_a_failed_merge_posts_no_second_note():
    """Class 5: the same sweep runs twice; the resolved thread is not replied to again."""
    R.note_staged(PTW, 7, S, board.READY)
    w = GWorld([opr(threads=[thread('T1')], comments=[receipt(CLEAN)])], fail={('gh', 'pr', 'merge')})
    assert w.m(7).run()['state'] == 'refused'
    w.fail = ()
    assert w.m(7).run()['state'] == 'merged'
    assert w.kinds() == [('resolve', 'T1'), ('reply', 'T1')]


def test_a_findings_receipt_in_the_second_read_wins():
    """Class 1: an UNKNOWN mergeable is read again; the rule runs on the newest read, so a
    findings receipt that came in between blocks the merge and nothing is resolved."""
    R.note_staged(PTW, 7, S, board.READY)
    first = opr(threads=[thread('T1')], comments=[receipt(CLEAN)], mergeable='UNKNOWN')
    w = GWorld([first])
    reads = iter([first, opr(threads=[thread('T1')], comments=[receipt(CLEAN), receipt(FINDINGS, n=2)])])
    gql = w.gql
    w.gql = lambda q, **v: gql(q, **v) if q.startswith('mutation') else {'repository': {'p': next(reads)}}
    res = w.m(7).run()
    assert res['state'] == 'refused' and 'unresolved review thread' in res['why'] and w.muts == []


def test_a_receipt_of_the_reviewed_head_does_not_pass_a_new_head():
    """Class 1: a head pushed after Staging is not the reviewed head; nothing is resolved."""
    R.note_staged(PTW, 7, S, board.READY)
    w = GWorld([opr(head=NEW, checks=required(head=NEW), threads=[thread('T1')], comments=[receipt(CLEAN)])])
    assert w.m(7).run()['state'] == 'refused' and w.muts == []


def test_the_plain_read_asks_for_the_codex_comments_and_reviews():
    R.note_staged(PTW, 7, S, board.READY)
    seen = []
    w = GWorld([opr()])
    gql = w.gql
    w.gql = lambda q, **v: seen.append(q) or gql(q, **v)
    w.m(7).run()
    assert 'comments(last:60){nodes{author{login} body url' in seen[0] and 'reviews(last:30)' in seen[0]


def test_a_findings_receipt_during_the_project_4_ci_read_stops_the_resolve_and_the_merge():
    """Codex on PR #448 (class 1): Codex posts a findings receipt on the same head while the
    Linux runs are read. The PR is read again right before the resolve; nothing is resolved
    and nothing merges."""
    from test_readysweep_matrix import GREEN
    R.note_staged(PTW, 7, S, board.READY)
    w = GWorld([opr(threads=[thread('T1')], comments=[receipt(CLEAN)])])
    m = w.m(7)

    def runs(h, repo, wfs):
        w.prs[7]['comments']['nodes'].append(receipt(FINDINGS, n=2))
        return GREEN
    m._runs = runs
    res = m.run()
    assert res['state'] == 'refused' and 'unresolved review thread' in res['why']
    assert w.muts == [] and w.merges() == []


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('change, why', [
    (lambda p: p['comments']['nodes'].append(receipt(FINDINGS, n=2)), 'unresolved review thread'),
    (lambda p: p['reviewThreads']['nodes'].append(thread('T9', outdated=False)), 'unresolved review thread'),
    (lambda p: p['reviewThreads']['nodes'][0].update(isOutdated=False), 'unresolved review thread'),
    (lambda p: p.update(headRefOid=NEW), 'the PR changed'),
    (lambda p: p.update(state='CLOSED'), 'the PR changed'),
    (lambda p: p['reviewThreads'].update(pageInfo={'hasPreviousPage': True}), 'the review threads cannot all be read'),
])
def test_a_change_after_the_first_read_stops_the_resolve_and_the_merge(repo, change, why):
    """Class 1 neighbors: each change between the check and the resolve, on both boards."""
    R.note_staged(repo, 7, S, board.READY)
    w = GWorld([opr(repo=repo, threads=[thread('T1')], comments=[receipt(CLEAN)])], repo=repo)
    gql, seen = w.gql, []

    def g(q, **v):
        if not q.startswith('mutation'):
            seen.append(q)
            if len(seen) == 2:  # the read right before the resolve
                change(w.prs[7])
        return gql(q, **v)
    w.gql = g
    res = w.m(7).run()
    assert res['state'] == 'refused' and why in res['why'] and w.muts == [] and w.merges() == []


@pytest.mark.parametrize('repo', [PTW, TS])
def test_no_outdated_thread_to_resolve_needs_no_second_read(repo):
    R.note_staged(repo, 7, S, board.READY)
    plain = GWorld([opr(repo=repo)], repo=repo)
    assert plain.m(7).run()['state'] == 'merged'
    R.note_staged(repo, 7, S, board.READY)
    w = GWorld([opr(repo=repo, threads=[thread('T1')], comments=[receipt(CLEAN)])], repo=repo)
    assert w.m(7).run()['state'] == 'merged'
    assert len(w.reads) == len(plain.reads) + 1  # the one read again right before the resolve
