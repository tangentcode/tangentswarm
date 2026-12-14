"""tangentswarm #568: the shared, short-lived cache of per-PR GraphQL reads (prcache).

The rules: one aliased query for the PRs of a repo; a kept answer only for a reader that asks
for one (max_age) and only while it is young; a delivery makes its PRs old; and the
AGENTS.md classes 2 (lock), 3 (only a real answer is kept), 4 (keys hold the repo) and 5 (a
read that began before an invalidate keeps nothing).
"""
import json
import re
import threading

import pytest

from tangentswarm import gqlmeter, prcache

TS, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'
FIELDS = 'number headRefOid mergeable'


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Gql:
    """A fake GitHub: {(repo, n): node}. It records each query's (repo, numbers)."""

    def __init__(self, prs, fail=None, during=None):
        self.prs, self.calls, self.fail, self.during = prs, [], fail, during

    def __call__(self, q, **v):
        owner, name = re.search(r'owner:"([^"]+)",name:"([^"]+)"', q).groups()
        repo = f'{owner}/{name}'
        pairs = re.findall(r'(p\d*): pullRequest\(number:(\d+)\)', q)
        self.calls.append((repo, [int(n) for _, n in pairs]))
        if self.fail:
            self.fail(repo, [int(n) for _, n in pairs])
        if self.during:
            self.during()
        return {'repository': {alias: self.prs.get((repo, int(n))) for alias, n in pairs}}


def node(n, head='h1', **kw):
    return dict(number=n, headRefOid=head, mergeable='MERGEABLE', **kw)


TTL = 50.0  # the TTL these tests set (never the default, never a deploy knob)


@pytest.fixture(autouse=True)
def ttl(monkeypatch):
    monkeypatch.setattr(prcache, 'TTL', TTL)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(prcache, '_time', c)
    return c


def test_the_prs_of_a_repo_are_read_with_one_aliased_query(clock):
    gql = Gql({(TS, n): node(n) for n in (1, 2, 3)})
    got, hits = prcache.read_many(gql, TS, [1, 2, 3, 2], FIELDS)
    assert got == {n: node(n) for n in (1, 2, 3)} and hits == set()
    assert gql.calls == [(TS, [1, 2, 3])]  # one query, each PR once


def test_one_pr_keeps_the_query_with_the_alias_p():
    assert prcache.query(TS, [7], 'state') == \
        'query{repository(owner:"tangentcode",name:"tangentswarm"){p: pullRequest(number:7){state}}}'
    assert 'p7: pullRequest(number:7){state} p8: pullRequest(number:8){state}' in prcache.query(TS, [7, 8], 'state')


def test_more_prs_than_one_batch_are_read_in_batches(clock, monkeypatch):
    monkeypatch.setattr(prcache, 'BATCH', 2)
    gql = Gql({(TS, n): node(n) for n in range(1, 6)})
    got, _ = prcache.read_many(gql, TS, range(1, 6), FIELDS)
    assert sorted(got) == [1, 2, 3, 4, 5] and gql.calls == [(TS, [1, 2]), (TS, [3, 4]), (TS, [5])]


def test_a_kept_answer_is_used_only_while_it_is_younger_than_max_age(clock):
    gql = Gql({(TS, 1): node(1), (TS, 2): node(2)})
    prcache.read_many(gql, TS, [1, 2], FIELDS)
    ttl = prcache.TTL
    clock.t += ttl - 1
    got, hits = prcache.read_many(gql, TS, [1, 2], FIELDS, max_age=ttl)
    assert hits == {1, 2} and got == {1: node(1), 2: node(2)} and len(gql.calls) == 1  # no read
    clock.t += 1  # as old as max_age: old
    got, hits = prcache.read_many(gql, TS, [1, 2], FIELDS, max_age=ttl)
    assert hits == set() and gql.calls[-1] == (TS, [1, 2])


def test_only_the_missing_prs_are_read(clock):
    gql = Gql({(TS, n): node(n) for n in (1, 2, 3)})
    prcache.read_many(gql, TS, [1], FIELDS)
    got, hits = prcache.read_many(gql, TS, [1, 2, 3], FIELDS, max_age=prcache.TTL)
    assert hits == {1} and sorted(got) == [1, 2, 3] and gql.calls == [(TS, [1]), (TS, [2, 3])]


def test_the_default_reads_github_now_and_keeps_the_answer(clock):
    """Class 1: a reader that does not ask for a kept answer never gets one."""
    prs = {(TS, 1): node(1, 'h1')}
    gql = Gql(prs)
    assert prcache.read(gql, TS, 1, FIELDS) == (node(1, 'h1'), False)
    prs[(TS, 1)] = node(1, 'h2')
    assert prcache.read(gql, TS, 1, FIELDS) == (node(1, 'h2'), False) and len(gql.calls) == 2
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL) == (node(1, 'h2'), True)  # the newest one is kept


def test_other_fields_never_share_an_answer(clock):
    gql = Gql({(TS, 1): node(1)})
    prcache.read(gql, TS, 1, FIELDS)
    assert prcache.read(gql, TS, 1, 'number state', max_age=prcache.TTL)[1] is False and len(gql.calls) == 2


def test_the_same_number_in_two_repos_does_not_collide(clock):
    """Class 4: tangentswarm#5 and methodology#5 are two PRs."""
    gql = Gql({(TS, 5): node(5, 'ts'), (METH, 5): node(5, 'meth')})
    prcache.read(gql, TS, 5, FIELDS)
    got, cached = prcache.read(gql, METH, 5, FIELDS, max_age=prcache.TTL)
    assert got['headRefOid'] == 'meth' and not cached and prcache.path(TS) != prcache.path(METH)
    prcache.invalidate(METH, [5])
    assert prcache.read(gql, TS, 5, FIELDS, max_age=prcache.TTL) == (node(5, 'ts'), True)
    assert prcache.read(gql, METH, 5, FIELDS, max_age=prcache.TTL)[1] is False
    assert prcache.path('a/b-c') != prcache.path('a-b/c')  # an owner and a name never run together


def test_invalidate_marks_one_pr_a_head_or_the_whole_repo(clock):
    gql = Gql({(TS, 1): node(1, 'a'), (TS, 2): node(2, 'b'), (TS, 3): node(3, 'c')})
    ttl = prcache.TTL

    def cached():
        return prcache.read_many(gql, TS, [1, 2, 3], FIELDS, max_age=ttl)[1]
    cached()
    assert prcache.invalidate(TS, [1]) and cached() == {2, 3}
    assert prcache.invalidate(TS, heads=['b']) and cached() == {1, 3}
    assert prcache.invalidate(TS) and cached() == set()
    assert cached() == {1, 2, 3}


def test_a_read_that_began_before_an_invalidate_keeps_nothing(clock):
    """Class 5 (interleaving): a delivery about the PR arrives while its read runs. The read's
    answer is from before the delivery, so the next reader must read again."""
    prs = {(TS, 1): node(1, 'old')}
    gql = Gql(prs, during=lambda: prcache.invalidate(TS, [1]))
    assert prcache.read(gql, TS, 1, FIELDS)[0]['headRefOid'] == 'old'
    gql.during = None
    prs[(TS, 1)] = node(1, 'new')
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL) == (node(1, 'new'), False)


@pytest.mark.parametrize('mark', [lambda: prcache.invalidate(TS), lambda: prcache.invalidate(TS, heads=['zz'])],
                         ids=['whole repo', 'a head that no kept PR has'])
def test_a_repo_or_head_delivery_during_a_read_keeps_nothing(clock, mark):
    """Class 5: a push, or a check of a head that this very read may return."""
    gql = Gql({(TS, 1): node(1)}, during=mark)
    prcache.read(gql, TS, 1, FIELDS)
    gql.during = None
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL)[1] is False


def test_a_late_writer_never_replaces_a_newer_answer(clock):
    """Class 5: reader A starts first and ends last; reader B's newer answer stays."""
    prs = {(TS, 1): node(1, 'old')}

    def b_reads():
        gql_a.during = None
        clock.t += 5
        prs[(TS, 1)] = node(1, 'new')
        prcache.read(Gql(prs), TS, 1, FIELDS)
        prs[(TS, 1)] = node(1, 'old')  # what A's query, sent earlier, still answers
    gql_a = Gql(prs, during=b_reads)
    assert prcache.read(gql_a, TS, 1, FIELDS)[0]['headRefOid'] == 'old'
    assert prcache.read(Gql(prs), TS, 1, FIELDS, max_age=prcache.TTL) == (node(1, 'new'), True)


def test_two_writers_at_once_lose_no_answer(clock):
    """Class 2: each read-change-write holds the lock, so both PRs are in the file."""
    gql = Gql({(TS, n): node(n) for n in range(1, 41)})
    errors = []

    def work(ns):
        try:
            for n in ns:
                prcache.read(gql, TS, n, FIELDS)
        except Exception as e:  # pragma: no cover
            errors.append(e)
    threads = [threading.Thread(target=work, args=(range(1 + k, 41, 4),)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    kept = json.loads(prcache.path(TS).read_text())['prs']
    assert sorted(int(k) for k in kept) == list(range(1, 41))
    assert not list(prcache.DIR.glob('*.tmp'))  # each write was a temp file and a rename


def test_a_failed_read_raises_and_keeps_nothing(clock):
    """Class 3: only an answer that GitHub gave is kept."""
    def boom(repo, numbers):
        raise RuntimeError('gh api graphql: HTTP 502')
    gql = Gql({(TS, 1): node(1)}, fail=boom)
    with pytest.raises(RuntimeError):
        prcache.read(gql, TS, 1, FIELDS)
    gql.fail = None
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL) == (node(1), False)


def test_a_failed_batch_reads_each_pr_alone(clock):
    """One bad PR never hides the others: the batch is tried once, then each PR alone."""
    def boom(repo, numbers):
        if len(numbers) > 1:
            raise RuntimeError('Could not resolve to a PullRequest with the number of 2')
    gql = Gql({(TS, 1): node(1), (TS, 3): node(3)}, fail=boom)
    got, _ = prcache.read_many(gql, TS, [1, 2, 3], FIELDS)
    assert got == {1: node(1), 2: {}, 3: node(3)}
    assert gql.calls == [(TS, [1, 2, 3]), (TS, [1]), (TS, [2]), (TS, [3])]
    assert prcache.read_many(gql, TS, [1, 2, 3], FIELDS, max_age=prcache.TTL)[1] == {1, 3}  # no PR: not kept


def test_a_rate_limit_in_a_batch_is_raised_at_once(clock):
    def boom(repo, numbers):
        raise gqlmeter.RateLimited('GraphQL rate limit', 2000.0)
    gql = Gql({(TS, 1): node(1), (TS, 2): node(2)}, fail=boom)
    with pytest.raises(gqlmeter.RateLimited):
        prcache.read_many(gql, TS, [1, 2], FIELDS)
    assert gql.calls == [(TS, [1, 2])]  # no read of each PR alone during the limit


def test_an_unknown_mergeable_is_not_kept(clock):
    """GitHub computes mergeable after the read, and no delivery tells when: read again."""
    prs = {(TS, 1): dict(node(1), mergeable='UNKNOWN')}
    gql = Gql(prs)
    prcache.read(gql, TS, 1, FIELDS)
    prs[(TS, 1)] = node(1)
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL) == (node(1), False)


def test_ttl_zero_turns_the_cache_off(clock, monkeypatch):
    monkeypatch.setattr(prcache, 'TTL', 0)
    gql = Gql({(TS, 1): node(1)})
    prcache.read(gql, TS, 1, FIELDS)
    assert prcache.read(gql, TS, 1, FIELDS, max_age=60)[1] is False and len(gql.calls) == 2
    assert not prcache.path(TS).exists() and prcache.invalidate(TS, [1]) is False


def test_a_broken_cache_file_is_never_an_error(clock):
    prcache.path(TS).parent.mkdir(parents=True, exist_ok=True)
    prcache.path(TS).write_text('{not json')
    gql = Gql({(TS, 1): node(1)})
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL) == (node(1), False)
    assert prcache.read(gql, TS, 1, FIELDS, max_age=prcache.TTL) == (node(1), True)
    prcache.path(TS).write_text(json.dumps({'gen': 'x', 'prs': {'1': 7, '2': {'gen': None, 'reads': []}}}))
    assert prcache.read_many(gql, TS, [1, 2], FIELDS, max_age=prcache.TTL)[1] == set()


def test_old_answers_are_dropped_at_a_write(clock):
    gql = Gql({(TS, 1): node(1), (TS, 2): node(2)})
    prcache.read(gql, TS, 1, FIELDS)
    prcache.invalidate(TS, [9])
    clock.t += prcache.KEEP
    prcache.read(gql, TS, 2, FIELDS)
    assert sorted(json.loads(prcache.path(TS).read_text())['prs']) == ['2']


REPO = {'repository': {'full_name': TS}}
# (cell, event, payload, target)
EVENT_ROWS = [
    ('a push to a PR', 'pull_request', dict(REPO, pull_request={'number': 12}), (TS, [12], [])),
    ('a review', 'pull_request_review', dict(REPO, pull_request={'number': 12}), (TS, [12], [])),
    ('a review comment', 'pull_request_review_comment', dict(REPO, pull_request={'number': 12}), (TS, [12], [])),
    ('a resolved thread', 'pull_request_review_thread', dict(REPO, pull_request={'number': 12}), (TS, [12], [])),
    ('a comment on a PR', 'issue_comment', dict(REPO, issue={'number': 12, 'pull_request': {}}), (TS, [12], [])),
    ('a comment on an issue: the PRs that close it', 'issue_comment', dict(REPO, issue={'number': 3}), (TS, [], [])),
    ('an issue label', 'issues', dict(REPO, issue={'number': 3}), (TS, [], [])),
    ('a push: the base of every PR', 'push', dict(REPO, after='s' * 40), (TS, [], [])),
    ('a check suite with its PRs', 'check_suite',
     dict(REPO, check_suite={'head_sha': 'abc', 'pull_requests': [{'number': 12}, {'number': 13}]}), (TS, [12, 13], ['abc'])),
    ('a check run of a head', 'check_run',
     dict(REPO, check_run={'head_sha': 'abc', 'pull_requests': [], 'check_suite': {'head_sha': 'abc', 'pull_requests': [{'number': 9}]}}),
     (TS, [9], ['abc', 'abc'])),
    ('a workflow run', 'workflow_run', dict(REPO, workflow_run={'head_sha': 'abc', 'pull_requests': []}), (TS, [], ['abc'])),
    ('a commit status', 'status', dict(REPO, sha='abc'), (TS, [], ['abc'])),
    ('a card move (no repo): the PR read holds no column', 'projects_v2_item', {'projects_v2_item': {'id': 1}}, None),
    ('a star', 'star', dict(REPO), None),
]


@pytest.mark.parametrize('cell,event,payload,target', EVENT_ROWS, ids=[r[0] for r in EVENT_ROWS])
def test_event_target(cell, event, payload, target):
    assert prcache.event_target(event, payload) == target


def test_note_event_makes_the_prs_of_a_delivery_old_and_twice_is_the_same(clock):
    """Class 5: the same delivery twice, or a late one, only marks again."""
    gql = Gql({(TS, 12): node(12, 'abc'), (TS, 13): node(13, 'def')})
    ttl = prcache.TTL
    prcache.read_many(gql, TS, [12, 13], FIELDS)
    review = dict(REPO, pull_request={'number': 12})
    assert prcache.note_event('pull_request_review', review) == (TS, [12], [])
    assert prcache.note_event('pull_request_review', review) == (TS, [12], [])
    assert prcache.read_many(gql, TS, [12, 13], FIELDS, max_age=ttl)[1] == {13}
    assert prcache.read_many(gql, TS, [12, 13], FIELDS, max_age=ttl)[1] == {12, 13}
    assert prcache.note_event('push', dict(REPO, after='x')) == (TS, [], [])
    assert prcache.read_many(gql, TS, [12, 13], FIELDS, max_age=ttl)[1] == set()
    assert prcache.note_event('star', REPO) is None and prcache.note_event('push', None) is None  # never raises


def test_a_check_delivery_marks_only_the_reads_with_check_state(clock):
    """A burst of check runs does not make the Codex read old (it holds no check state); a
    read that holds check state (ci=True) is old after each of them."""
    gql = Gql({(TS, 12): node(12, 'abc'), (TS, 13): node(13, 'def')})
    ttl, ci_fields = prcache.TTL, FIELDS + ' statusCheckRollup{state}'
    prcache.read_many(gql, TS, [12, 13], FIELDS)
    prcache.read_many(gql, TS, [12, 13], ci_fields, ci=True)
    assert prcache.note_event('status', dict(REPO, sha='def')) == (TS, [], ['def'])
    assert prcache.read_many(gql, TS, [12, 13], FIELDS, max_age=ttl)[1] == {12, 13}
    assert prcache.read_many(gql, TS, [12, 13], ci_fields, max_age=ttl, ci=True)[1] == {12}
    run = dict(REPO, check_run={'head_sha': 'zzz', 'pull_requests': [{'number': 12}]})
    assert prcache.note_event('check_run', run) == (TS, [12], ['zzz'])
    assert prcache.read_many(gql, TS, [12, 13], FIELDS, max_age=ttl)[1] == {12, 13}
    assert prcache.read_many(gql, TS, [12, 13], ci_fields, max_age=ttl, ci=True)[1] == {13}


def test_the_webhook_marks_the_pr_at_the_arrival_of_a_delivery(clock, monkeypatch):
    from tangentswarm import webhook
    gql = Gql({(TS, 12): node(12)})
    prcache.read(gql, TS, 12, FIELDS)
    monkeypatch.setattr(webhook, 'classify', lambda event, payload: [])
    webhook._arrived('pull_request_review', dict(REPO, pull_request={'number': 12}))
    assert prcache.read(gql, TS, 12, FIELDS, max_age=prcache.TTL)[1] is False
