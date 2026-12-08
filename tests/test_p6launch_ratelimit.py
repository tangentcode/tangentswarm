"""A GitHub rate limit stops a Project 6 launch: it is kept, not lost (tangentswarm #409).
Every GitHub, git, tmux and Claude call is a fake: no network in these tests."""
import time

import pytest

from tangentswarm import gqlmeter, p6launch as L

from test_p6launch import METH, SLUG, TITLE, TS, World

KEY = f'{TS}#98'


@pytest.fixture(autouse=True)
def no_tally(monkeypatch):
    """No quota seen by an earlier test: the reset comes from the error or RATE_WAIT."""
    monkeypatch.setattr(gqlmeter, 'TALLY', {'calls': 0, 'points': 0, 'remaining': None, 'reset': None, 'by': {}})


def creates(w):
    return [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]


def limit_on(w, prefix, err):
    """w.sh raises err for the first call that starts with prefix."""
    real, hit = w.sh, []

    def sh(argv, check=True):
        if argv[:len(prefix)] == prefix and not hit:
            hit.append(argv)
            w.gh.append(argv)
            raise err
        return real(argv, check=check)
    w.sh = sh
    return hit


def gql_limited(w, err):
    real = w.gql

    def gql(q, **v):
        if v.get('n') == 98:
            raise err
        return real(q, **v)
    w.gql = gql


def fresh(w):
    """The same world, with its fake GitHub calls back to normal (a run after the reset)."""
    w.sh = World.sh.__get__(w)
    w.gql = World.gql.__get__(w)
    return w


# -- the record is kept, with the reset as its not_before -------------------------------------

def test_a_rate_limit_after_the_draft_pr_keeps_the_held_record_until_the_reset(tmp_path):
    w = World(tmp_path)
    reset = time.time() + 1234
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('GraphQL rate limit', reset))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    assert len(creates(w)) == 1 and w.starts == []
    rec = L.held()[KEY]
    assert rec['not_before'] == reset and 'rate limited after PR #108' in rec['why']
    assert 'fails' not in rec  # a rate limit is not a fail
    assert (TS, 98) in L.in_flight()  # the pull does not start a second launch meanwhile


def test_the_retry_after_the_reset_opens_no_second_pr_and_starts_the_worker(tmp_path):
    w = World(tmp_path)
    reset = time.time() + 600
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('GraphQL rate limit', reset))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    sent = []
    kw = dict(live=lambda: 0, flying=set, out=lambda s: None, submit=lambda op, cwd, **k: sent.append(k) or {})
    assert L.retry_held(now=reset - 1, **kw) == ([], 1) and sent == []  # not before the reset
    assert L.retry_held(now=reset, **kw) == ([KEY], 0) and sent[0]['issue'] == 98
    # the run again: the PR is open now (#373), so the launch reuses it
    fresh(w).linked = [(108, SLUG, 'OPEN', TS)]
    w.tips[SLUG] = 'Start work on tangentswarm #98'
    notes = w.launcher(held_at=sent[0].get('held_at')).run()
    assert len(creates(w)) == 1  # no second PR
    assert len(w.starts) == 1 and any(x.startswith('started Claude') for x in notes)
    assert L.held() == {} and L.held(L.held_prs_file()) == {}


def test_a_rate_limit_before_anything_is_made_re_adds_the_record_retry_held_took(tmp_path):
    """retry_held takes the record off when it queues the launch. A run again that the limit
    stops at its first read must put it back, or nothing launches the issue again."""
    L.hold(TS, 98, TITLE, now=1.0, why='at cap')
    L.retry_held(live=lambda: 0, flying=set, out=lambda s: None, now=2.0, submit=lambda op, cwd, **k: {})
    assert L.held() == {}
    w = World(tmp_path)
    reset = time.time() + 300
    gql_limited(w, gqlmeter.RateLimited('GraphQL rate limit', reset))
    with pytest.raises(L.RateHeld):
        w.launcher(held_at=1.0).run()
    rec = L.held()[KEY]
    assert rec['not_before'] == reset and rec['at'] == 1.0  # its first place in the queue is kept
    assert w.writes() == []


def test_a_rate_limit_error_text_with_no_reset_waits_rate_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'RATE_WAIT', 77)
    w = World(tmp_path)
    limit_on(w, ['gh', 'project', 'item-add'], RuntimeError('gh: API rate limit exceeded for installation'))
    t0 = time.time()
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    nb = L.held()[KEY]['not_before']
    assert t0 + 77 <= nb <= time.time() + 77


def test_a_reset_already_past_waits_rate_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'RATE_WAIT', 55)
    w = World(tmp_path)
    t0 = time.time()
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', t0 - 10))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    assert L.held()[KEY]['not_before'] >= t0 + 55


def test_rate_limits_do_not_use_up_the_incomplete_tries(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'INCOMPLETE_TRIES', 3)
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, linked=[(108, SLUG, 'OPEN', TS)],
              tips={SLUG: 'Start work on tangentswarm #98'})
    for _ in range(4):
        limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', time.time() + 60))
        with pytest.raises(L.RateHeld):
            w.launcher(fails=2).run()
        assert L.held()[KEY]['fails'] == 2  # kept every time, the count does not grow
    assert creates(w) == []


def test_a_rate_limit_from_the_blocker_read_is_kept(tmp_path, monkeypatch):
    from tangentswarm import blockers

    def check(repo, n):
        raise gqlmeter.RateLimited('GraphQL rate limit', time.time() + 99)
    monkeypatch.setattr(blockers, 'check', check)
    with pytest.raises(L.RateHeld):
        World(tmp_path).launcher().run()
    assert KEY in L.held()


def test_a_plain_failure_is_still_a_launch_incomplete(tmp_path):
    w = World(tmp_path)
    limit_on(w, ['gh', 'project', 'item-add'], RuntimeError('HTTP 502'))
    with pytest.raises(RuntimeError, match='502'):
        w.launcher().run()
    assert L.held()[KEY]['fails'] == 1


# -- no unpark wake before a session exists ----------------------------------------------------

def test_the_pr_made_before_the_rate_limit_is_marked_held_so_no_wake_fires(tmp_path):
    w = World(tmp_path)
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', time.time() + 60))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    rec = L.held_pr(TS, 108)
    assert rec and rec['issue'] == 98 and rec['branch'] == SLUG and rec['window'] == f'swarm-108-{SLUG}'
    assert (TS, 108) in L.held_prs()
    from tangentswarm import parking
    out = parking.execute({'op': 'park', 'mode': 'wake', 'repo': TS, 'pr': 108, 'branch': SLUG},
                          find_worker=lambda repo, branch: (None, 'none'), path=tmp_path / 'parked.json',
                          wake_fn=lambda pane: pytest.fail('a wake for a session that never existed'))
    assert out['ok'] and 'no session to wake' in out['note']


def test_an_open_pr_of_an_earlier_run_is_not_marked_by_a_rate_limit(tmp_path):
    """Only a PR this run opened surely has no session; an existing PR keeps its own state."""
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (77, 'Fixes #98')}, linked=[(77, SLUG, 'OPEN', TS)],
              tips={SLUG: 'Start work on tangentswarm #98'})
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', time.time() + 60))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    assert KEY in L.held() and L.held(L.held_prs_file()) == {}


# -- duplicates, repos and the spool op -------------------------------------------------------

def test_a_second_rate_limit_keeps_the_first_place_and_moves_the_reset(tmp_path):
    w = World(tmp_path)
    r1, r2 = time.time() + 100, time.time() + 200
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', r1))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    at = L.held()[KEY]['at']
    limit_on(fresh(w), ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', r2))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    assert L.held()[KEY]['at'] == at and L.held()[KEY]['not_before'] == r2
    assert len(creates(w)) == 1


def test_the_same_issue_number_in_another_repo_is_not_touched(tmp_path):
    L.hold(METH, 98, 'meth work', now=5.0, why='at cap')
    w = World(tmp_path)
    limit_on(w, ['gh', 'project', 'item-add'], gqlmeter.RateLimited('limit', time.time() + 60))
    with pytest.raises(L.RateHeld):
        w.launcher().run()
    held = L.held()
    assert held[f'{METH}#98']['why'] == 'at cap' and 'not_before' not in held[f'{METH}#98']
    assert 'rate limited' in held[KEY]['why']


def test_execute_reports_a_rate_hold_as_held_with_no_methbot_exception():
    class Fake:
        def __init__(self, repo, n, title, **kw):
            pass

        def run(self):
            raise L.RateHeld('a GitHub rate limit stopped the launch')
    out = L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'after': {'repo': TS, 'pr': 5, 'head': 'a' * 40}},
                    launcher=Fake, tell=lambda *a, **k: pytest.fail('no MethBot exception for a rate hold'))
    assert out['ok'] and 'rate limit' in out['held']
