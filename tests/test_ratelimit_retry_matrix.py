"""tangentswarm #452: a GitHub rate limit (the secondary burst limit, "unknown owner type") must
not drop work. The Stop-hook handoff is kept in the spool and runs again after the limit
clears; a draft conversion is kept in draftq and tried again; a rate-limited Staging place
ends the cascade pass with one rerun after the reset.

STATE_MATRIX: the draft retry for each DRAFT_COLS column and the columns it must not touch, a
draft and a closed PR, on Project 4 (platform) and Project 6 (tangentswarm)."""
import json
import subprocess
import time

import pytest

from tangentswarm import advance, board, draftq, gqlmeter, spool, stophook

from test_stophook import G, run

LIMIT = 'gh pr ready...: GraphQL: API rate limit already exceeded for user ID 2150613.'
OWNER = 'gh project item-list...: unknown owner type'
P4, P6 = 'tangentcode/platform', 'tangentcode/tangentswarm'
REAL_RESET_TIME = gqlmeter.reset_time


@pytest.fixture(autouse=True)
def no_rate_limit_read(monkeypatch):
    """No `gh api rate_limit` call in a test: the limit clears at a fixed time."""
    monkeypatch.setattr(gqlmeter, 'reset_time', lambda: None)


# -- gqlmeter: a secondary limit clears in SECONDARY_WAIT s, not at the hourly reset -------------

def test_a_secondary_limit_with_points_left_clears_soon_not_at_the_hourly_reset(monkeypatch):
    # tangentswarm #530: never monkeypatch.undo(): it undoes the conftest isolation of the live state too
    monkeypatch.setattr(gqlmeter, 'reset_time', REAL_RESET_TIME)  # the real reset_time
    monkeypatch.setattr(gqlmeter, 'TALLY', dict(gqlmeter.TALLY, remaining=None, reset=None))

    def rl(remaining):
        return lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps(
            {'resources': {'graphql': {'remaining': remaining, 'reset': 5000}}}))
    assert gqlmeter.reset_time(run=rl(4251), now=lambda: 1000.0) == 1000.0 + gqlmeter.SECONDARY_WAIT
    assert gqlmeter.reset_time(run=rl(0), now=lambda: 1000.0) == 5000.0  # the hourly quota is used up


def test_retry_at_is_the_reset_when_ahead_else_the_secondary_wait():
    e = gqlmeter.RateLimited('x', reset=2000.0)
    assert gqlmeter.retry_at(e, now=lambda: 1000.0) == 2000.0
    assert gqlmeter.retry_at(gqlmeter.RateLimited('x', reset=500.0), now=lambda: 1000.0) == \
        1000.0 + gqlmeter.SECONDARY_WAIT
    assert gqlmeter.retry_at(RuntimeError(OWNER), now=lambda: 1000.0) == 1000.0 + gqlmeter.SECONDARY_WAIT


# -- spool: a rate-limited Stop-hook request is kept, not dropped (B2) ---------------------------

def _serve(monkeypatch, fail):
    def execute(req):
        if fail:
            raise fail.pop(0)
        return {'ok': True, 'log': 'handed'}
    monkeypatch.setattr(spool, 'execute', execute)
    return spool.dispatch(spawn=lambda cmd, **k: spool.serve(cmd[-1]), command=['serve'])


@pytest.mark.parametrize('text', [LIMIT, OWNER, 'gh: You have exceeded a secondary rate limit'])
def test_a_rate_limited_stop_hook_request_is_kept_and_runs_after_the_reset(wt, monkeypatch, text):
    spool.submit('stophook', wt)
    assert len(_serve(monkeypatch, [RuntimeError(text)])) == 1
    waits = list(spool.SPOOL.glob('*.wait.json'))
    assert len(waits) == 1 and not list(spool.SPOOL.glob('*.req.json')) and not list(spool.SPOOL.glob('*.run.json'))
    due = json.loads(waits[0].read_text())['due']
    assert 'kept: runs again at' in stophook.LOG.read_text()
    assert spool.release(now=lambda: due - 1) == []  # not before the limit clears
    assert _serve(monkeypatch, []) == []
    assert len(spool.release(now=lambda: due + 1)) == 1
    assert len(_serve(monkeypatch, [])) == 1
    assert list(spool.SPOOL.iterdir()) == []  # done: nothing kept


def test_a_kept_request_limited_again_is_kept_again_with_one_more_try(wt, monkeypatch):
    spool.submit('stophook', wt)
    _serve(monkeypatch, [RuntimeError(LIMIT)])
    w = next(spool.SPOOL.glob('*.wait.json'))
    spool.release(now=lambda: json.loads(w.read_text())['due'] + 1)
    _serve(monkeypatch, [RuntimeError(LIMIT)])
    d = json.loads(next(spool.SPOOL.glob('*.wait.json')).read_text())
    assert d['tries'] == 2 and d['op'] == 'stophook'


def test_another_error_is_not_kept(wt, monkeypatch):
    spool.submit('stophook', wt)
    _serve(monkeypatch, [RuntimeError('gh api repos/x/pulls/1: gh: HTTP 404: Not Found')])
    assert list(spool.SPOOL.iterdir()) == []


# -- spool: a Stop-hook request that failed on a GitHub 5xx is kept too (tangentswarm #751) -------

FIVE = 'gh api repos/tangentcode/platform/pulls/1188 --jq ...: gh: HTTP 503'


@pytest.mark.parametrize('text', [FIVE, 'could not mint installation token: HTTP 502',
                                  'gh: HTTP 500: Internal Server Error', 'gh: 504 Gateway Timeout'])
def test_a_5xx_stop_hook_request_is_kept_and_runs_after_the_transient_wait(wt, monkeypatch, text):
    t0 = time.time()
    spool.submit('stophook', wt)
    assert len(_serve(monkeypatch, [RuntimeError(text)])) == 1
    [w] = spool.SPOOL.glob('*.wait.json')
    d = json.loads(w.read_text())
    assert d['op'] == 'stophook' and d['tries'] == 1
    assert t0 + spool.TRANSIENT_WAIT <= d['due'] <= time.time() + spool.TRANSIENT_WAIT
    assert 'kept: runs again at' in stophook.LOG.read_text()
    assert spool.release(now=lambda: d['due'] - 1) == []
    assert len(spool.release(now=lambda: d['due'] + 1)) == 1
    assert len(_serve(monkeypatch, [])) == 1
    assert list(spool.SPOOL.iterdir()) == []  # done: nothing kept


def test_the_transient_wait_is_the_configured_knob(wt, monkeypatch):
    monkeypatch.setattr(spool, 'TRANSIENT_WAIT', 7)
    spool.submit('stophook', wt)
    t0 = time.time()
    _serve(monkeypatch, [RuntimeError(FIVE)])
    due = json.loads(next(spool.SPOOL.glob('*.wait.json')).read_text())['due']
    assert t0 + 7 <= due <= time.time() + 7


def test_a_5xx_then_a_rate_limit_keeps_one_request_with_two_tries(wt, monkeypatch):
    spool.submit('stophook', wt)
    _serve(monkeypatch, [RuntimeError(FIVE)])
    w = next(spool.SPOOL.glob('*.wait.json'))
    spool.release(now=lambda: json.loads(w.read_text())['due'] + 1)
    _serve(monkeypatch, [RuntimeError(LIMIT)])
    [w] = spool.SPOOL.glob('*.wait.json')
    assert json.loads(w.read_text())['tries'] == 2 and not list(spool.SPOOL.glob('*.req.json'))


def test_a_5xx_request_kept_past_hold_max_is_given_up(wt, monkeypatch):
    spool.submit('stophook', wt)
    req = next(spool.SPOOL.glob('*.req.json'))
    req.write_text(json.dumps(dict(json.loads(req.read_text()), at=time.time() - spool.HOLD_MAX - 10)))
    _serve(monkeypatch, [RuntimeError(FIVE)])
    assert list(spool.SPOOL.iterdir()) == []
    assert f'not kept: older than {spool.HOLD_MAX}s' in stophook.LOG.read_text()


def test_a_5xx_on_an_answer_op_is_not_kept(wt, monkeypatch):
    """Only RETRY_OPS are kept: a worker MCP tool gets its error back at once."""
    monkeypatch.setattr(spool, 'execute', lambda req: (_ for _ in ()).throw(RuntimeError(FIVE)))
    rid = spool.submit('handoff', wt)
    spool.dispatch(spawn=lambda cmd, **k: spool.serve(cmd[-1]), command=['serve'])
    assert not list(spool.SPOOL.glob('*.wait.json'))
    assert 'HTTP 503' in json.loads(next(spool.SPOOL.glob('*.res.json')).read_text())['error']


def test_a_request_kept_past_hold_max_is_given_up(wt, monkeypatch):
    spool.submit('stophook', wt)
    req = next(spool.SPOOL.glob('*.req.json'))
    req.write_text(json.dumps(dict(json.loads(req.read_text()), at=time.time() - spool.HOLD_MAX - 10)))
    _serve(monkeypatch, [RuntimeError(LIMIT)])
    assert list(spool.SPOOL.iterdir()) == []
    assert f'not kept: older than {spool.HOLD_MAX}s' in stophook.LOG.read_text()


def test_the_head_is_not_seen_until_the_kept_handoff_is_done(wt, monkeypatch):
    """B2 end to end: gh pr ready fails on the limit after the whole backoff; the head is not
    marked seen, the request is kept, and the run after the reset hands the PR off."""
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head)
    limited = [True]

    def sh(argv):
        if argv[:3] == ['gh', 'pr', 'ready'] and limited[0]:
            raise RuntimeError(LIMIT)
        return 'true' if argv[-1] == '.draft' else ''
    gql = g['gql']
    g['gql'] = lambda q, **v: ({'node': {'fieldValueByName': {'name': 'In Progress',
                                                              'optionId': board.OPTION[board.IN_PROGRESS]}}}
                               if q == board.ITEM_COL_Q else gql(q, **v))
    monkeypatch.setattr(spool, 'execute', lambda req: {
        'ok': True, 'log': stophook.run(wt, g=g, sh=sh, merges=lambda c, h: True, sleep=lambda s: None)})
    spool.submit('stophook', wt)
    spool.dispatch(spawn=lambda cmd, **k: spool.serve(cmd[-1]), command=['serve'])
    key = f"feat@{head}"
    assert not stophook.seen(key) and g.moves == []
    w = next(spool.SPOOL.glob('*.wait.json'))
    limited[0] = False
    spool.release(now=lambda: json.loads(w.read_text())['due'] + 1)
    spool.dispatch(spawn=lambda cmd, **k: spool.serve(cmd[-1]), command=['serve'])
    assert stophook.seen(key) and g.moves == [('ITEM7', board.AUTO_REVIEW)]
    assert list(spool.SPOOL.iterdir()) == []


# -- draftq: a rate-limited draft conversion is kept and tried again (B3) -----------------------

def _sh(fail):
    calls = []

    def sh(argv):
        calls.append(argv)
        if fail:
            raise RuntimeError(fail.pop(0))
        return subprocess.CompletedProcess(argv, 0, '', '')
    return sh, calls


def test_a_rate_limited_draft_conversion_is_kept(monkeypatch):
    monkeypatch.setattr(board, '_drop_premerge_labels', lambda n, repo: True)
    sh, _ = _sh([LIMIT])
    assert board.REAL_MAKE_DRAFT(657, P4, sh) is False
    e = draftq.load()[f'{P4}#657']
    assert e['repo'] == P4 and e['n'] == 657 and e['tries'] == 1 and e['due'] > time.time()


def test_another_draft_error_is_not_kept(monkeypatch):
    monkeypatch.setattr(board, '_drop_premerge_labels', lambda n, repo: True)
    sh, _ = _sh(['gh: HTTP 502'])
    assert board.REAL_MAKE_DRAFT(657, P4, sh) is False and draftq.load() == {}


def test_a_later_draft_success_drops_the_kept_conversion(monkeypatch):
    monkeypatch.setattr(board, '_drop_premerge_labels', lambda n, repo: True)
    draftq.hold(P4, 657, 0)
    sh, _ = _sh([])
    assert board.REAL_MAKE_DRAFT(657, P4, sh) and draftq.load() == {}


def test_a_draft_success_keeps_a_hold_made_during_the_conversion(monkeypatch):
    """Codex on PR #457: another process holds a newer conversion of the same PR while this
    gh call runs (ready again, then a rate-limited move back to In Progress). The success of
    the older conversion must not drop the newer hold."""
    monkeypatch.setattr(board, '_drop_premerge_labels', lambda n, repo: True)
    draftq.hold(P4, 657, 0)

    def sh(argv):
        draftq.hold(P4, 657, 999.0)  # the newer hold, made during the gh call
        return subprocess.CompletedProcess(argv, 0, '', '')
    assert board.REAL_MAKE_DRAFT(657, P4, sh)
    assert draftq.load()[f'{P4}#657']['due'] == 999.0


def test_a_draft_success_with_no_hold_before_keeps_a_hold_made_during_it(monkeypatch):
    """The neighbor: no entry before the call (a webhook draft), a new hold during it."""
    monkeypatch.setattr(board, '_drop_premerge_labels', lambda n, repo: True)

    def sh(argv):
        draftq.hold(P6, 3, 999.0)
        return subprocess.CompletedProcess(argv, 0, '', '')
    assert board.REAL_MAKE_DRAFT(3, P6, sh) and f'{P6}#3' in draftq.load()


def test_drop_needs_the_token_it_read():
    draftq.hold(P4, 7, 0)
    assert draftq.drop(P4, 7, None) is False and draftq.drop(P4, 7, 12345) is False
    assert f'{P4}#7' in draftq.load()


def test_the_same_number_in_two_repos_does_not_collide():
    draftq.hold(P4, 7, 0)
    draftq.hold(P6, 7, 0)
    draftq.drop(P4, 7, draftq.token(P4, 7))
    assert list(draftq.load()) == [f'{P6}#7']


STATE_MATRIX = [
    # (board repo, card column now, PR draft now, PR state, outcome)
    (P4, board.IN_PROGRESS, False, 'OPEN', 'draft'),
    (P4, board.NEEDS_INPUT, False, 'OPEN', 'draft'),
    (P4, board.BLOCKED, False, 'OPEN', 'draft'),
    (P4, board.AUTO_REVIEW, False, 'OPEN', 'dropped'),
    (P4, board.READY, False, 'OPEN', 'dropped'),
    (P4, board.HUMAN_REVIEW, False, 'OPEN', 'dropped'),
    (P4, board.STAGING, False, 'OPEN', 'dropped'),
    (P4, board.IN_PROGRESS, True, 'OPEN', 'dropped'),
    (P4, board.IN_PROGRESS, False, 'CLOSED', 'dropped'),
    (P6, board.IN_PROGRESS, False, 'OPEN', 'draft'),
    (P6, board.NEEDS_INPUT, False, 'OPEN', 'draft'),
    (P6, board.BLOCKED, False, 'OPEN', 'draft'),
    (P6, board.AUTO_REVIEW, False, 'OPEN', 'dropped'),
    (P6, board.READY, False, 'OPEN', 'dropped'),
    (P6, board.HUMAN_REVIEW, False, 'OPEN', 'dropped'),
    (P6, board.IN_PROGRESS, True, 'MERGED', 'dropped'),
]


@pytest.mark.parametrize('repo,col,draft,state,outcome', STATE_MATRIX)
def test_draft_retry_matrix(repo, col, draft, state, outcome):
    """The retry reads the PR and card again first (class 1): only a ready, open PR that is
    still in a DRAFT_COLS column is converted; every other one is dropped."""
    draftq.hold(repo, 9, 100.0, now=lambda: 50.0)
    drafted = []
    got = draftq.retry_due(lambda r, n: dict(state=state, draft=draft, col=col, head='h', item='I'),
                           lambda r, n: drafted.append((r, n)) or draftq.drop(r, n, draftq.token(r, n)) or True,
                           now=lambda: 101.0, out=lambda line: None)
    assert got == [(f'{repo}#9', outcome)]
    assert drafted == ([(repo, 9)] if outcome == 'draft' else [])
    assert draftq.load() == {}


def test_a_conversion_is_not_retried_before_it_is_due():
    draftq.hold(P4, 9, 200.0, now=lambda: 50.0)
    assert draftq.retry_due(lambda r, n: 1 / 0, lambda r, n: 1 / 0, now=lambda: 199.0, out=lambda l: None) == []


def test_a_rate_limited_read_keeps_the_conversion(monkeypatch):
    draftq.hold(P4, 9, 100.0, now=lambda: 50.0)

    def card(r, n):
        raise RuntimeError(OWNER)
    assert draftq.retry_due(card, lambda r, n: 1 / 0, now=lambda: 101.0, out=lambda l: None) == [(f'{P4}#9', 'kept')]
    e = draftq.load()[f'{P4}#9']
    assert e['tries'] == 2 and e['at'] == 50.0


def test_a_conversion_limited_again_is_held_again_through_board(monkeypatch):
    monkeypatch.setattr(board, '_drop_premerge_labels', lambda n, repo: True)
    draftq.hold(P4, 9, 100.0, now=lambda: 50.0)
    sh, calls = _sh([LIMIT])
    got = draftq.retry_due(lambda r, n: dict(state='OPEN', draft=False, col=board.IN_PROGRESS),
                           lambda r, n: board.REAL_MAKE_DRAFT(n, r, sh), now=lambda: 101.0, out=lambda l: None)
    assert got == [(f'{P4}#9', 'kept')] and draftq.load()[f'{P4}#9']['tries'] == 2 and len(calls) == 1


def test_a_hold_made_during_a_retry_is_kept():
    """Class 5: a newer move fails on the limit while the retry runs; the retry must not drop
    the newer hold when it ends."""
    draftq.hold(P4, 9, 100.0, now=lambda: 50.0)

    def card(r, n):
        draftq.hold(P4, 9, 500.0)  # the newer hold, by another process
        return dict(state='OPEN', draft=False, col=board.AUTO_REVIEW)
    draftq.retry_due(card, lambda r, n: 1 / 0, now=lambda: 101.0, out=lambda l: None)
    assert draftq.load()[f'{P4}#9']['due'] == 500.0


def test_a_conversion_older_than_max_age_is_given_up():
    draftq.hold(P4, 9, 100.0, now=lambda: 0.0)
    got = draftq.retry_due(lambda r, n: 1 / 0, lambda r, n: 1 / 0, now=lambda: draftq.MAX_AGE + 1.0,
                           out=lambda l: None)
    assert got == [(f'{P4}#9', 'given up')] and draftq.load() == {}


def test_one_retry_pass_at_a_time():
    draftq.hold(P4, 9, 0.0)
    with draftq.lock(name='.pass'):
        assert draftq.retry_due(lambda r, n: 1 / 0, lambda r, n: 1 / 0, out=lambda l: None) == []
    assert f'{P4}#9' in draftq.load()


def test_the_daemon_runs_the_draft_retry_at_most_every_every_seconds():
    from tangentswarm import promoted
    p = promoted.Promoter.__new__(promoted.Promoter)
    draftq.hold(P6, 3, 0.0)
    seen = []
    card = lambda r, n: seen.append((r, n)) or dict(state='OPEN', draft=True, col=board.IN_PROGRESS)  # noqa: E731
    assert p.retry_drafts(now=1000.0, card=card, draft=lambda r, n: 1 / 0) == [(f'{P6}#3', 'dropped')]
    draftq.hold(P6, 3, 0.0)
    assert p.retry_drafts(now=1000.0 + draftq.EVERY - 1, card=card, draft=lambda r, n: 1 / 0) is None
    assert seen == [(P6, 3)]


# -- the Staging place: a rate limit ends the pass with one rerun (B4, #443 on main) ------------

def test_a_rate_limited_place_ends_the_pass_for_run_locked(monkeypatch):
    a = advance.Cascade.__new__(advance.Cascade)
    lines, ran = [], []
    a.out, a.dry, a.g, a.f = lines.append, False, {'gql': lambda q, **v: {}}, None
    a.clock = lambda: 0.0
    monkeypatch.setattr('tangentswarm.promoted.read_columns', lambda gql: {})

    class Place:
        def __init__(self, *x, **k):
            pass

        def run(self, *x):
            raise RuntimeError('gh pr list...: GraphQL: API rate limit already exceeded for user ID 2150613.')
    monkeypatch.setattr('tangentswarm.stagingplace.Place', Place)
    monkeypatch.setattr(board, 'active_fast_track', lambda: [])
    for step in ('copy_fast_track', 'auto_review', 'park', 'revive_queue', 'sweep', 'flush', 'signal'):
        monkeypatch.setattr(a, step, lambda *x, step=step: ran.append(step), raising=False)
    monkeypatch.setattr(a, 'columns', lambda: (None, {}), raising=False)
    with pytest.raises(RuntimeError) as e:
        a._run(0.0)
    assert advance.rate_limited(e.value)  # run_locked keeps the rerun flag and requeues it (#443)
    assert any(l.startswith('place: stopped') for l in lines) and ran == []


def test_a_place_error_that_is_not_a_limit_does_not_end_the_pass(monkeypatch):
    a = advance.Cascade.__new__(advance.Cascade)
    a.out, a.dry, a.g, a.f = (lambda l: None), False, {'gql': lambda q, **v: {}}, None
    a.clock = lambda: 0.0
    monkeypatch.setattr('tangentswarm.promoted.read_columns', lambda gql: {})

    class Place:
        def __init__(self, *x, **k):
            pass

        def run(self, *x):
            raise RuntimeError('boom')
    monkeypatch.setattr('tangentswarm.stagingplace.Place', Place)
    monkeypatch.setattr(board, 'active_fast_track', lambda: [])
    for step in ('copy_fast_track', 'auto_review', 'park', 'revive_queue', 'sweep', 'flush', 'signal'):
        monkeypatch.setattr(a, step, lambda *x: None, raising=False)
    monkeypatch.setattr(a, 'columns', lambda: (None, {}), raising=False)
    assert a._run(0.0) == 0
