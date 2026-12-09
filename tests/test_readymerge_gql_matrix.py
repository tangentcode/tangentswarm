"""PR #419 state matrix: ReadyMerge.gql with the executor's real hookgate.gql (tangentswarm #243).

ReadyMerge.gql(q, **v) named its first parameter q, so a GraphQL variable $q (as blocked.SEARCH_Q
uses) raised "gql() got multiple values for argument 'q'". The first parameter is now
positional-only. The rows run the real ReadyMerge and the real hookgate.gql; only gh is fake.
No network."""
import json

import pytest

from tangentswarm import board, hookgate, readymerge as R

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'  # Project 4, Project 6
S = 's' * 40


class Ex:
    """The executor: its gql is the real hookgate.gql (the path ReadyMerge takes with gql=None)."""
    g = {'gql': hookgate.gql}

    def card_direct(self, n, repo=None):
        return 'I7', board.READY

    def move(self, n, item, col, repo=None):
        raise AssertionError('no move in these rows')


def _pr(repo, labels):
    return {'number': 7, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': S,
            'headRefName': 'f', 'headRepository': {'nameWithOwner': repo}, 'mergeable': 'MERGEABLE',
            'labels': {'nodes': [{'name': x} for x in labels]},
            'files': {'totalCount': 1, 'nodes': [{'path': 'tests/test_readymerge_gql_matrix.py'}]}}


def _fake_gh(monkeypatch, pr, seen):
    def gh(*args, **k):
        seen.append(args)
        return json.dumps({'data': {'repository': {'p': dict(pr)}, 'search': {'nodes': []}}})
    monkeypatch.setattr(hookgate, 'gh', gh)


# (board repo, route into Ready, labels at the head of Ready, expected ready-merge state)
STATE_MATRIX = [
    (PTW, 'ready', (), 'merged'),
    (PTW, 'human-review', ('human-review',), 'merged'),
    (PTW, 'ready', ('blocked',), 'refused'),
    (TS, 'ready', (), 'merged'),
    (TS, 'human-review', ('human-review',), 'merged'),
    (TS, 'ready', ('blocked',), 'refused'),
]


@pytest.mark.parametrize('repo,route,labels,want', STATE_MATRIX)
def test_ready_merge_through_the_real_hookgate_gql(monkeypatch, repo, route, labels, want):
    R.note_staged(repo, 7, S, board.READY if route == 'ready' else board.HUMAN_REVIEW)
    if route == 'human-review':
        R.note_approved(repo, 7, S)
    pr, seen, calls = _pr(repo, labels), [], []
    _fake_gh(monkeypatch, pr, seen)

    def sh(argv):
        calls.append(argv)
        if argv[:3] == ['gh', 'pr', 'merge']:
            pr['state'] = 'MERGED'
        return ''
    rm = R.ReadyMerge(repo, 7, head=S, sh=sh, ex=Ex(), sleep=lambda s: None,
                      p6cleanup=lambda *a, **k: {'notes': []})
    res = rm.run()
    assert res['state'] == want, res
    assert any(c[:3] == ['gh', 'pr', 'merge'] for c in calls) == (want == 'merged')
    assert seen, 'run read the PR through hookgate.gql'
    # the wrapper takes a GraphQL variable named q (the clash of PR #419) on each board
    assert rm.gql('query($q:String!){search(query:$q){nodes{id}}}', q='is:open') is not None
    assert ('-F', 'q=is:open') == tuple(seen[-1][-2:])
