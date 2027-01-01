"""tangentswarm #1068: a PR that ends the same review round LIMIT times with no change of its own gets one
incident and no new round. The matrix: the reason, on Project 4 and Project 6. No network."""
import pytest

from tangentswarm import advance as A, board, boardflow, samerounds as S

from test_carried import codex_pr, make_world, opr

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
LIMIT = 3


@pytest.fixture(autouse=True)
def told(monkeypatch):
    calls = []
    monkeypatch.setattr(S, 'LIMIT', LIMIT)
    monkeypatch.setattr('tangentswarm.alerts.incident',
                        lambda key, title, what, **kw: calls.append((key, title, what)) or 'https://x/issues/1')
    return calls


def head(i):
    return f'{i:040x}'


def read(i, own=('own1',), n=613, **kw):
    """PR n at its head number i: its own commits, then i merges of main."""
    def c(oid, parents, title='work'):
        return {'commit': {'oid': oid, 'messageHeadline': title,
                           'parents': {'totalCount': parents, 'nodes': [{'oid': 'x'}]}}}
    nodes = [c(o, 1) for o in own] + [c(head(k), 2, 'Merge origin/main') for k in range(1, i + 1)]
    return codex_pr(n=n, head=head(i), stackCommits={'totalCount': len(nodes), 'nodes': nodes}, **kw)


THREAD = {'nodes': [{'id': 'T', 'isResolved': False, 'isOutdated': False, 'comments': {'nodes': [
    {'author': {'login': A.CODEX}, 'originalCommit': {'oid': None}, 'path': 'a.py', 'body': 'P1 The same bug'}]}}]}


def auto_review(w, monkeypatch, i, **kw):
    """One Auto Review pass over #613 at head i, as the cascade runs it. Returns its rework moves so far."""
    monkeypatch.setattr('tangentswarm.flow.Flow.to_worker', lambda self, p, text, path: (False, 'told'))
    w['cols'] = {board.AUTO_REVIEW: [dict(number=613, head=head(i), item='I613')]}
    w['details'] = {613: read(i, **kw)}
    w['adv']().minbot_pass(w['cols'])
    return [m for m in w['moves'] if m == ('I613', board.IN_PROGRESS)]


def test_a_conflict_that_comes_back_stops_at_the_limit_with_one_incident(monkeypatch, told):
    w = make_world(monkeypatch)
    for i in range(1, LIMIT):
        assert len(auto_review(w, monkeypatch, i, mergeable='CONFLICTING')) == i and told == []
    for i in (LIMIT, LIMIT, LIMIT + 1, LIMIT + 2):  # the same head again, then new merges of main
        assert len(auto_review(w, monkeypatch, i, mergeable='CONFLICTING')) == LIMIT - 1
    ((key, title, what),) = told
    assert f'{PTW}#613' in title and f'ended {LIMIT} review rounds' in what and 'conflicts with main' in what


def test_a_real_change_starts_the_count_again(monkeypatch, told):
    w = make_world(monkeypatch)
    for i in range(1, LIMIT + 1):
        auto_review(w, monkeypatch, i, mergeable='CONFLICTING')
    assert len(told) == 1
    n = len(auto_review(w, monkeypatch, LIMIT + 1, own=('own1', 'own2'), mergeable='CONFLICTING'))
    assert n == LIMIT and len(told) == 1  # it goes back to its worker again


def test_a_carries_hold_stops_its_comments_and_passes_when_the_other_pr_lands(monkeypatch, told):
    w = make_world(monkeypatch)

    def prs(i):
        return [opr(611, 'a' * 40, 'b' * 40), opr(613, head(i), 'a' * 40, 'b' * 40)]
    for i in range(1, LIMIT + 3):
        w['prs'] = prs(i)
        auto_review(w, monkeypatch, i)
    assert len(w['evidence']) == LIMIT - 1 and len(told) == 1 and '#611' in told[0][2]
    w['prs'] = [opr(613, head(LIMIT + 2))]
    auto_review(w, monkeypatch, LIMIT + 2)
    assert A.load_failed() == {} and S.load() == {}  # it passed, and its count is gone


def test_two_reasons_in_turn_are_counted_each_on_its_own(monkeypatch, told):
    """platform #1334: a hold and a conflict by turns."""
    w = make_world(monkeypatch)
    for i in range(1, 2 * LIMIT + 1):
        w['prs'] = [opr(611, 'a' * 40), opr(613, head(i), 'a' * 40)]
        auto_review(w, monkeypatch, i, mergeable='CONFLICTING' if i % 2 else 'MERGEABLE')
    assert len(told) == 2


def test_a_dry_run_counts_nothing(monkeypatch, told):
    w = make_world(monkeypatch)
    w['cols'] = {board.AUTO_REVIEW: [dict(number=613, head=head(1), item='I613')]}
    w['details'] = {613: read(1, mergeable='CONFLICTING')}
    w['adv'](dry=True).minbot_pass(w['cols'])
    assert S.load() == {} and told == []


REASONS = [
    ('conflict', 'conflicts with main', {}, True),
    ('stacked', 'stacked on unmerged work: {i} commits', {}, True),
    ('codex', 'has 1 open Codex thread(s) on {h}', {'reviewThreads': THREAD}, True),
    ('carries', A.carried_why([611]), {}, True),
    ('ci', 'CI is not green: "Linux mna tests" failure on this head', {}, True),
    ('ci', A.CI_RUNNING + ': "Linux mna tests"', {}, False),
    ('closing-abc', 'it closes no issue', {}, True),
    ('gate', '2 mergeable onto main: conflict at {h}', {}, True),
    ('gate', '2 mergeable onto main: UNKNOWN', {}, False),
]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('kind,why,kw,counts', REASONS)
def test_same_round_matrix(told, repo, kind, why, kw, counts):
    got = [S.hold(repo, 613, read(i, **kw), kind, why.format(i=i, h=head(i))) for i in range(1, LIMIT + 1)]
    assert got[:-1] == [None] * (LIMIT - 1)
    assert bool(got[-1]) == counts and len(told) == (1 if counts else 0)
    assert S.stopped(repo, 613, read(LIMIT, **kw), kind, why.format(i=LIMIT, h=head(LIMIT))) == counts


def test_the_same_number_in_two_repos_is_counted_apart(told):
    for i in range(1, LIMIT):
        assert S.hold(PTW, 7, read(i), 'conflict', 'w') is None
        assert S.hold(TS, 7, read(i), 'conflict', 'w') is None
    assert told == []


def test_a_read_with_no_commits_is_never_stopped(told):
    for i in range(1, LIMIT + 3):
        assert S.hold(PTW, 7, codex_pr(head=head(i)), 'conflict', 'w') is None


def test_a_long_pr_keeps_its_id_while_its_commit_window_moves():
    own = tuple(f'o{k}' for k in range(60))

    def window(i):
        d = read(i, own=own)
        s = d['stackCommits']
        return dict(d, stackCommits={'totalCount': 200 + i, 'nodes': s['nodes'][i:]})
    assert S.change_id(window(1)) == S.change_id(window(5)) is not None


def test_a_failed_incident_is_opened_by_the_retry_and_then_never_again(monkeypatch):
    answers, calls = ['capped', 'https://x/issues/2'], []
    monkeypatch.setattr('tangentswarm.alerts.incident', lambda *a, **k: calls.append(a) or answers.pop(0))
    for i in range(1, LIMIT + 1):
        S.hold(PTW, 7, read(i), 'conflict', 'w')
    assert not S.stopped(PTW, 7, read(LIMIT), 'conflict', 'w')
    assert len(S.retry()) == 1 and S.retry() == [] and len(calls) == 2 and calls[0] == calls[1]
    assert S.stopped(PTW, 7, read(LIMIT), 'conflict', 'w')


def test_a_project_6_pr_is_not_sent_back_after_the_limit(monkeypatch, told):
    """boardflow.back_to_rework: no relay, no move, no draft."""
    relays, moves, out = [], [], []
    b = board.for_repo(TS)
    monkeypatch.setattr('tangentswarm.slots.tell_p6', lambda *a, **k: relays.append(a) or (True, 'told'))
    monkeypatch.setattr(board, 'move_card', lambda *a, **k: moves.append(a[2]))
    monkeypatch.setattr(boardflow, 'start_rework_worker', lambda *a, **k: None)

    adv = A.Advance(g={'gql': None}, out=out.append)
    for i in range(1, LIMIT + 2):
        d = read(i, mergeable='CONFLICTING')
        card = dict(number=613, repo=TS, head=head(i), item='I613')
        monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None, d=d: d)
        monkeypatch.setattr(boardflow.boards, 'item_card', lambda gql, b, item, c=card: (board.AUTO_REVIEW, c))
        assert boardflow.back_to_rework(adv, 613, TS, b, card, d)
    assert len(relays) == len(moves) == LIMIT - 1 and len(told) == 1
    assert boardflow.quiet(613, TS, b, card, d)  # a stopped PR needs no fresh read on each pass


def test_two_writers_lose_no_round(monkeypatch, told):
    """AGENTS.md class 2: the cascade and the board pass count at the same time."""
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(S, 'LIMIT', 99)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: S.hold(PTW, 7 + i % 2, read(i), 'conflict', 'w'), range(1, 41)))
    assert sorted(len(r['reasons']['conflict']['heads']) for r in S.load().values()) == [20, 20]
