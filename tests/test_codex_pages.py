"""tangentswarm #621: the Codex read follows the older pages of its reviews and review threads,
so stale_summary (#413) can decide on a PR with more reviews than one read holds (platform
#125: 46 reviews, reviews(last:30), the gate failed closed for ever). A read that cannot be
completed stays fail closed."""
import json
import re

import pytest

from tangentswarm import advance as A
from tangentswarm import gqlmeter, prcache

REPO = 'tangentcode/platform'
H = 'e674fade' + 'a' * 32
OLD = 'b' * 40
CODEX = {'login': 'chatgpt-codex-connector[bot]'}
# the windows of the first read, as CODEX_FIELDS asks for them
WINDOW = tuple(int(re.search(k + r'\(last:(\d+)\)', A.CODEX_FIELDS).group(1)) for k in ('reviews', 'reviewThreads'))


def receipt(head):
    return {'author': CODEX, 'createdAt': '2026-12-15T10:00:00Z',
            'body': f"Codex Review: Didn't find any major issues. :+1:\n\n**Reviewed commit:** `{head[:10]}`"}


def stale_flags(head=H):
    return {'author': CODEX, 'createdAt': '2026-12-15T10:00:01Z',
            'body': '<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 '
                    '{"code_review":{"commit_sha":"%s","has_any_findings":true,"has_unresolved_findings":null,'
                    '"status":"completed"}} -->' % head}


def review(commit=OLD, *bodies):
    return {'author': CODEX, 'submittedAt': '2026-12-01T00:00:00Z', 'commit': {'oid': commit},
            'comments': {'totalCount': len(bodies), 'nodes': [{'body': b} for b in bodies]}}


def thread(tid, commit=OLD, resolved=True):
    return {'id': tid, 'isResolved': resolved, 'isOutdated': True,
            'comments': {'nodes': [{'author': CODEX, 'originalCommit': {'oid': commit}, 'path': 'x.py',
                                    'body': 'P1: an old finding'}]}}


class GitHub:
    """A fake GitHub of one PR: its full lists of reviews and threads. The first read gives the
    last `window` nodes of each list; a page read gives the PAGE nodes before a cursor. A cursor
    is 'c<index>' of the first node of a page. Records every query."""

    def __init__(self, reviews, threads, head=H, window=WINDOW, comments=None):
        self.lists = {'reviews': reviews, 'reviewThreads': threads}
        self.window = dict(zip(('reviews', 'reviewThreads'), window))
        self.head = head
        self.comments = comments if comments is not None else [stale_flags(), receipt(H)]
        self.queries = []
        self.page_head = None   # the head a page read shows (default: head)
        self.fail = None        # an exception that a page read raises
        self.cursor = None      # a cursor that every page gives (None: the real one)

    def conn(self, key, end, size):
        start = max(0, end - size)
        return {'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': self.cursor or f'c{start}'},
                'nodes': self.lists[key][start:end]}

    def __call__(self, q, **v):
        self.queries.append(q)
        m = re.search(r'(reviews|reviewThreads)\(last:(\d+),before:("[^"]*")\)', q)
        if m:
            if self.fail:
                raise self.fail
            key, size, before = m.group(1), int(m.group(2)), json.loads(m.group(3))
            return {'repository': {'p': {'headRefOid': self.page_head or self.head,
                                         key: self.conn(key, int(before[1:]), size)}}}
        node = {'number': 125, 'state': 'OPEN', 'isDraft': False, 'headRefOid': self.head,
                'mergeable': 'MERGEABLE', 'comments': {'nodes': list(self.comments)},
                'reviews': self.conn('reviews', len(self.lists['reviews']), self.window['reviews']),
                'reviewThreads': self.conn('reviewThreads', len(self.lists['reviewThreads']),
                                           self.window['reviewThreads'])}
        return {'repository': {'p': node}}


def pr125(**k):
    """The platform #125 shape at e674fade: 16 more Codex reviews than the read window (46 with
    last:30; all of older heads but the last one, a clean review of the head with no comment),
    only older resolved threads, a clean receipt and the PR-lifetime summary flags."""
    reviews = [review(OLD, 'P1: an old finding') for _ in range(WINDOW[0] + 15)] + [review(H)]
    threads = [thread(f'T{i}') for i in range(WINDOW[1] // 2)]
    return GitHub(reviews, threads, **k)


@pytest.fixture(autouse=True)
def cache_on(monkeypatch):
    monkeypatch.setattr(prcache, 'TTL', 60.0)


def test_a_pr_with_more_reviews_than_one_read_is_codex_clean():
    """The issue's test: more than 30 reviews, a clean Codex receipt on the head, only older
    resolved threads. The read follows the earlier review page and the gate sees Codex clean."""
    gh = pr125()
    d = A.codex_details(gh, 125, REPO)
    assert len(d['reviews']['nodes']) == WINDOW[0] + 16 and d['reviews']['pageInfo']['hasPreviousPage'] is False
    assert A._read_whole(d, 'reviews') and A._read_whole(d, 'reviewThreads')
    assert A.stale_summary(d)
    assert A.codex_decision(d)[0] == 'clean'
    assert sum('before:' in q for q in gh.queries) == 1  # one older page; the threads fit


def test_the_kept_answer_is_the_completed_read():
    """codex_cached takes the answer that codex_details kept: the full read, with no page read."""
    gh = pr125()
    A.codex_details(gh, 125, REPO)
    n = len(gh.queries)
    got, hits = A.codex_cached(gh, REPO, [125])
    assert hits == {125} and len(gh.queries) == n
    assert A.codex_decision(got[125])[0] == 'clean'


def test_codex_cached_completes_a_batch_read():
    """A batch of PRs (one aliased query) is completed too."""
    gh = pr125()
    real = gh.__call__

    def gql(q, **v):
        if 'before:' in q:
            return real(q, **v)
        one = real(q, **v)['repository']['p']
        return {'repository': {'p125': one, 'p126': dict(one, number=126)}}
    got, hits = A.codex_cached(gql, REPO, [125, 126], max_age=0)
    assert not hits
    for n in (125, 126):
        assert A.codex_decision(got[n])[0] == 'clean', n


def test_the_threads_are_followed_back_too():
    """More threads than the read window: the older thread pages are read as well."""
    gh = pr125()
    gh.lists['reviewThreads'] = [thread(f'T{i}') for i in range(WINDOW[1] + 2 * A.PAGE + 10)]
    d = A.codex_details(gh, 125, REPO)
    assert len(d['reviewThreads']['nodes']) == WINDOW[1] + 2 * A.PAGE + 10 and A._read_whole(d, 'reviewThreads')
    assert [t['id'] for t in d['reviewThreads']['nodes']] == [f'T{i}' for i in range(WINDOW[1] + 2 * A.PAGE + 10)]
    assert A.codex_decision(d)[0] == 'clean'


def test_an_older_page_with_a_findings_review_of_the_head_keeps_findings():
    """The older page holds a Codex review of the head with a comment: findings, not clean."""
    gh = pr125()
    gh.lists['reviews'][0] = review(H, 'P1: a real bug on the head')
    d = A.codex_details(gh, 125, REPO)
    assert A._read_whole(d, 'reviews') and not A.stale_summary(d)
    assert A.codex_decision(d)[0] == 'findings'


def test_an_older_page_with_an_open_thread_on_the_head_keeps_findings():
    gh = pr125()
    gh.lists['reviewThreads'] = [thread('HEAD', commit=H, resolved=False)] + [thread(f'T{i}') for i in range(WINDOW[1] + 10)]
    d = A.codex_details(gh, 125, REPO)
    assert A._read_whole(d, 'reviewThreads') and A.codex_decision(d)[0] == 'findings'


@pytest.mark.parametrize('why, setup', [
    ('a page read fails', lambda gh: setattr(gh, 'fail', RuntimeError('HTTP 502'))),
    ('a page repeats the cursor', lambda gh: setattr(gh, 'cursor', f'c{A.PAGE + 1}')),
])
def test_a_read_that_cannot_be_completed_stays_fail_closed(why, setup):
    gh = pr125()
    setup(gh)
    if why == 'a page repeats the cursor':
        gh.lists['reviews'] = [review(OLD) for _ in range(WINDOW[0] + 2 * A.PAGE)] + [review(H)]
    d = A.codex_details(gh, 125, REPO)
    assert d['reviews']['pageInfo']['hasPreviousPage'] is True and d['reviews'].get('cut'), why
    assert not A.stale_summary(d), why
    assert A.codex_decision(d)[0] == 'findings', why


def test_more_pages_than_the_cap_stay_fail_closed(monkeypatch):
    monkeypatch.setattr(A, 'PAGES_MAX', 2)
    gh = pr125()
    gh.lists['reviews'] = [review(OLD) for _ in range(WINDOW[0] + A.PAGE * A.PAGES_MAX + 1)] + [review(H)]
    d = A.codex_details(gh, 125, REPO)
    assert sum('before:' in q for q in gh.queries) == A.PAGES_MAX
    assert d['reviews']['pageInfo']['hasPreviousPage'] is True and 'more than' in d['reviews']['cut']
    assert A.codex_decision(d)[0] == 'findings'


def test_a_read_with_no_cursor_stays_fail_closed():
    pr = {'headRefOid': H, 'reviews': {'pageInfo': {'hasPreviousPage': True}, 'nodes': []},
          'reviewThreads': {'pageInfo': {'hasPreviousPage': False}, 'nodes': []}}
    calls = []
    out = A.fill_pages(lambda q, **v: calls.append(q), REPO, 125, pr)
    assert not calls and out['reviews']['pageInfo']['hasPreviousPage'] is True and out['reviews']['cut']


def test_a_rate_limit_is_raised_and_nothing_is_kept():
    """A GraphQL rate limit on a page read raises (the caller queues the run); no answer is kept."""
    gh = pr125()
    gh.fail = gqlmeter.RateLimited('GraphQL rate limit', None)
    with pytest.raises(gqlmeter.RateLimited):
        A.codex_details(gh, 125, REPO)
    gh.fail = None
    got, hits = A.codex_cached(gh, REPO, [125])
    assert not hits and A.codex_decision(got[125])[0] == 'clean'


def test_a_whole_read_makes_no_page_read():
    gh = pr125()
    gh.lists['reviews'] = gh.lists['reviews'][-WINDOW[0]:]
    d = A.codex_details(gh, 125, REPO)
    assert not any('before:' in q for q in gh.queries) and A.codex_decision(d)[0] == 'clean'


def test_the_cascade_details_read_is_completed():
    """Advance.details (the cascade's own aliased read) follows the pages too."""
    gh = pr125()
    real = gh.__call__

    def gql(q, **v):
        if 'before:' in q:
            return real(q, **v)
        return {'repository': {'p125': real(q, **v)['repository']['p']}}
    adv = A.Advance.__new__(A.Advance)
    adv.g = {'gql': gql}
    d = adv.details([{'number': 125}])[125]
    assert A._read_whole(d, 'reviews') and A.codex_decision(d)[0] == 'clean'


def test_the_page_query_reads_the_same_node_fields_and_the_head():
    for key, nodes in (('reviews', A.REVIEW_NODES), ('reviewThreads', A.THREAD_NODES)):
        q = A.page_query(REPO, 125, key, 'Y3Vyc29yOjE=')
        assert nodes in q and 'headRefOid' in q and 'before:"Y3Vyc29yOjE="' in q
        assert f'{key}(last:{A.PAGE},' in q and nodes in A.CODEX_FIELDS


# --- Codex on PR #622: a page that shows another head throws the whole snapshot away ---

NEW = 'c' * 40


def moving(gh, moves):
    """Make the next `moves` page reads show NEW, and each first read after a move show NEW too
    (a push between the reads), so a fresh read is of NEW."""
    real = gh.__call__
    left = [moves]

    def gql(q, **v):
        if 'before:' in q and left[0] > 0:
            left[0] -= 1
            gh.head = NEW  # the push: every read from now on shows NEW
            gh.comments = [stale_flags(NEW)]  # no Codex result on NEW yet
            return {'repository': {'p': {'headRefOid': NEW, 'reviews': {'pageInfo': {'hasPreviousPage': False}, 'nodes': []}}}}
        return real(q, **v)
    return gql


def test_a_head_move_during_the_pages_rereads_the_whole_pr():
    """The first read is of H with a clean receipt; a page shows NEW. The snapshot of H is not
    used: the read is done again, of NEW, which has no clean result."""
    gh = pr125()
    d = A.codex_details(moving(gh, 1), 125, REPO)
    assert d['headRefOid'] == NEW
    assert A.codex_decision(d)[0] != 'clean'


def test_the_snapshot_of_an_old_head_is_never_kept():
    gh = pr125()
    gql = moving(gh, 1)
    A.codex_details(gql, 125, REPO)
    got, hits = A.codex_cached(gql, REPO, [125])
    assert hits == {125} and got[125]['headRefOid'] == NEW


def test_a_head_that_keeps_moving_gives_no_read():
    """READ_TRIES whole reads all see a move: no read ({}), so nothing is clean."""
    gh = pr125()
    real = gh.__call__

    def gql(q, **v):
        if 'before:' in q:
            return {'repository': {'p': {'headRefOid': NEW}}}
        return real(q, **v)
    assert A.codex_details(gql, 125, REPO) == {}
    assert A.codex_decision({})[0] == 'pending'
    assert sum('before:' not in q for q in gh.queries) == A.READ_TRIES


def test_a_head_move_in_a_batch_read_rereads_that_pr():
    """codex_cached's batch read: the PR whose page shows another head is read again alone."""
    gh = pr125()
    inner = moving(gh, 1)

    def gql(q, **v):
        if 'before:' in q:
            return inner(q, **v)
        one = inner(q, **v)['repository']['p']
        if 'p125:' not in q:
            return {'repository': {'p': one}}
        return {'repository': {'p125': one, 'p126': dict(one, number=126)}}
    got, _ = A.codex_cached(gql, REPO, [125, 126], max_age=0)
    assert got[125]['headRefOid'] == NEW and A.codex_decision(got[125])[0] != 'clean'


def test_a_head_move_in_the_cascade_read_rereads_that_pr():
    gh = pr125()
    inner = moving(gh, 1)

    def gql(q, **v):
        if 'before:' in q:
            return inner(q, **v)
        one = inner(q, **v)['repository']['p']
        return {'repository': {'p125': one}} if 'p125:' in q else {'repository': {'p': one}}
    adv = A.Advance.__new__(A.Advance)
    adv.g = {'gql': gql}
    d = adv.details([{'number': 125}])[125]
    assert d['headRefOid'] == NEW and A.codex_decision(d)[0] != 'clean'
