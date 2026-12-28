"""tangentswarm #903: the GraphQL calls of the gh login are in gql.log per caller, and each GraphQL
counter (its own resetAt) is read from the answers, so `gh api rate_limit` cannot hide a used-up
one. No network: the runner is a fake, and `gh` on PATH is a file that no test starts."""
import json
import os
import subprocess
from datetime import datetime, timezone

import pytest

from tangentswarm import alerts, gqlmeter as M, hookgate, proc, tick

T0 = 1_798_488_600.0
SOON, LATE = T0 + 300, T0 + 2700  # the resets of two counters
RL = {'cost': 3, 'remaining': 3719, 'resetAt': '2026-12-28T20:35:00Z'}


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def line(left, reset, who=M.MINBOT, prog='x.py', cost='1', at=T0):
    f = [iso(at), prog, 'q#1', cost, str(left), iso(reset), '1', '']
    return '\t'.join(f + ([who] if who else []))


def log(*lines):
    M.LOG.write_text('\n'.join(lines) + '\n')


def logged():
    return [x.split('\t') for x in M.LOG.read_text().splitlines()] if M.LOG.exists() else []


def done(argv, out='', rc=0, err=''):
    return subprocess.CompletedProcess(argv, rc, out, err)


def answer(**data):
    return json.dumps({'data': data})


def rest(left, reset):
    return lambda argv, **kw: done(argv, json.dumps({'resources': {'graphql': {'remaining': left, 'reset': reset}}}))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(M, 'TALLY', {'calls': 0, 'points': 0, 'remaining': None, 'reset': None, 'by': {}})


@pytest.fixture
def path(monkeypatch, tmp_path):
    """path('ghshim') or path('bin'): the dir whose gh is first on PATH."""
    def use(name):
        d = tmp_path / name
        d.mkdir(exist_ok=True)
        (d / 'gh').write_text('#!/bin/sh\nexit 9\n')
        (d / 'gh').chmod(0o755)
        monkeypatch.setenv('PATH', str(d))
        monkeypatch.delenv('GH_SHIM_OFF', raising=False)
    use('bin')
    return use


# -- who pays ------------------------------------------------------------------------------------

@pytest.mark.parametrize('shim, argv, env, want', [
    ('bin', ['gh', 'api', 'graphql', '-f', 'query=query{x}'], {}, M.USER),
    ('ghshim', ['gh', 'api', 'graphql', '-f', 'query=query{x}'], {}, M.MINBOT),
    ('ghshim', ['gh', 'api', 'graphql', '-f', 'query=mutation{x}'], {}, M.USER),
    ('ghshim', ['gh', 'api', '-X', 'POST', 'repos/o/r/issues'], {}, M.USER),
    ('ghshim', ['gh', 'pr', 'view', '1'], {}, M.USER),
    ('ghshim', ['gh', 'api', 'graphql', '-f', 'query=query{x}'], {'GH_SHIM_OFF': '1'}, M.USER),
    ('bin', ['minbot', 'api', 'graphql', '-f', 'query=query{x}'], {}, M.MINBOT),
])
def test_the_credential_follows_the_rule_of_the_shim(path, shim, argv, env, want):
    path(shim)
    assert M.credential(argv, dict(os.environ, **env)) == want


# -- the meter -----------------------------------------------------------------------------------

def test_prepare_asks_a_query_for_its_cost_and_leaves_the_rest_alone():
    q = ['gh', 'api', 'graphql', '-f', 'query=query($n:Int!){x(n:$n)}', '-F', 'n=1']
    assert M.prepare(q)[4] == 'query=query($n:Int!){rateLimit{cost remaining resetAt} x(n:$n)}'
    assert M.prepare(M.prepare(q)) == M.prepare(q)
    for same in (['gh', 'api', 'graphql', '-f', 'query=mutation{x}'], q + ['--jq', '.data'], q + ['--jq=.data'],
                 ['gh', 'api', 'graphql', '-f', 'query=fragment F on X{y} query{x{...F}}'],
                 ['gh', 'pr', 'view', '1'], ['git', 'status'], ['minbot', 'api', 'graphql', '-f', 'query=query{x}'], []):
        assert M.prepare(same) == same


@pytest.mark.parametrize('runner', ['proc', 'tick', 'hookgate', 'run'])
def test_every_shared_runner_logs_a_user_query_once_with_its_cost_and_no_more_calls(path, monkeypatch, runner):
    calls = []

    def fake(argv, **kw):
        calls.append(list(argv))
        return done(argv, answer(x=1, rateLimit=RL))
    monkeypatch.setattr(proc, 'run_group', fake)
    monkeypatch.setattr(M.subprocess, 'run', fake)
    monkeypatch.setattr(M.sys, 'argv', ['/x/bin/some-service'])
    argv = ['gh', 'api', 'graphql', '-f', 'query=query{x}']
    {'proc': lambda: proc.sh(*argv, run=fake), 'tick': lambda: tick.sh(argv),
     'hookgate': lambda: hookgate.gql('query{x}'), 'run': lambda: M.run(argv)}[runner]()
    assert len(calls) == 1 and 'rateLimit{cost' in calls[0][4]
    (f,) = logged()
    assert (f[1], f[3], f[4], f[5], f[8]) == ('some-service', '3', '3719', RL['resetAt'], M.USER)
    assert M.TALLY['calls'] == 0  # the tally of this process is for call() (the App's points)


def test_a_query_through_call_is_logged_once(path):
    def sh(*a, check=True):
        return proc.sh(*a, check=check, run=lambda argv, **kw: done(argv, answer(x=1, rateLimit=dict(RL))))
    assert M.call(sh, 'query{x}', {}) == {'x': 1}
    assert [f[8] for f in logged()] == [M.USER]
    path('ghshim')
    M.call(sh, 'query{x}', {})
    assert [f[8] for f in logged()] == [M.USER, M.MINBOT]


def test_a_mutation_through_call_is_the_gh_logins_and_of_unknown_cost(path):
    path('ghshim')  # the shim sends a mutation to the gh login, not to the App
    M.call(lambda *a, check=True: done(a, answer(add={'id': 'I'})), 'mutation{add{id}}', {})
    (f,) = logged()
    assert (f[3], f[8]) == ('', M.USER) and f[2].endswith(M.UNKNOWN_COST)


def test_the_flag_of_call_is_released_when_the_call_fails(path):
    def broken(*a, **k):
        raise OSError('no gh')
    with pytest.raises(OSError):
        M.call(broken, 'query{x}', {})
    M.meter(['gh', 'pr', 'view', '1'], done([]))
    assert len(logged()) == 1


def test_calls_with_no_cost_in_the_answer_are_counted_as_unknown(path, capsys):
    for argv in (['gh', 'pr', 'ready', '5', '-R', 'o/r'], ['gh', 'project', 'item-edit', '--id', 'I'],
                 ['gh', 'api', 'graphql', '-f', 'query=mutation{add{id}}'],
                 ['gh', 'api', 'graphql', '-f', 'query=query{x}', '--jq', '.data.x']):
        M.meter(argv, done(argv, 'I_1'))
    assert [f[2].split('#')[0].replace(M.UNKNOWN_COST, '') for f in logged()] == \
        ['gh pr ready', 'gh project item-edit', 'mutation.add.id', 'x']
    assert all(f[3] == '' and f[2].endswith(M.UNKNOWN_COST) for f in logged())
    assert M.main(['--who', 'user', '--merge']) == 0
    out = capsys.readouterr().out
    assert '4 more calls of unknown cost' in out and 'mutation.add.id (cost unknown)' in out


def test_calls_that_spend_no_user_points_are_not_logged(path):
    for argv in (['gh', 'api', 'repos/o/r'], ['gh', 'run', 'view', '1'], ['gh', 'label', 'create', 'x'], ['git', 'log'],
                 ['minbot', 'api', 'graphql', '-f', 'query=query{x}'], ['gh'], []):
        M.meter(argv, done(argv, '{}'))
    limited = ['gh', 'pr', 'view', '1']
    M.meter(limited, done(limited, rc=1, err='GraphQL: API rate limit exceeded for user ID 1'))
    path('ghshim')
    q = ['gh', 'api', 'graphql', '-f', 'query=query{x}']
    M.meter(q, done(q, answer(rateLimit=RL)))
    assert logged() == []


def test_each_page_of_a_paged_query_is_counted(path):
    argv = ['gh', 'api', 'graphql', '--paginate', '-f', 'query=query{x}']
    page = answer(rateLimit=RL)
    M.meter(argv, done(argv, page + '\n' + page))
    M.meter(argv + ['--slurp'], done(argv, f'[{page},{page},{page}]'))
    assert [f[3] for f in logged()] == ['3'] * 5


def test_the_meter_never_breaks_the_call(path, monkeypatch, tmp_path):
    argv = ['gh', 'api', 'graphql', '-f', 'query=query{x}']
    monkeypatch.setattr(M, 'LOG', tmp_path)  # a directory: no write is possible
    M.meter(argv, done(argv, answer(rateLimit=RL)))
    M.meter(argv, done(argv, 'not json'))
    M.meter(argv, None)


def test_the_report_and_the_budget_keep_the_two_credentials_apart(monkeypatch, capsys):
    now = M.time.time()
    log(line(4000, now + 60, None, 'old.py', '7', now), line(4000, now + 60, M.MINBOT, 'new.py', '5', now),
        line(90, now + 60, M.USER, 'page.py', '900', now))
    lines = M.LOG.read_text().splitlines()
    assert M.rate(lines, now - 3600, now + 1)[0] == 12  # a line from before #903 is minbot
    assert M.rate(lines, now - 3600, now + 1, M.USER)[0] == 900
    assert M.main(['--budget', '100']) == 0 and M.main(['--budget', '100', '--who', 'user']) == 1
    capsys.readouterr()
    M.main(['--who', 'user'])
    out = capsys.readouterr().out
    assert 'page.py: 900 points' in out and 'new.py' not in out and 'counter: 90 points left' in out


# -- the counters --------------------------------------------------------------------------------

def test_each_reset_time_is_its_own_counter():
    log(line(10, SOON), line(0, SOON), line(4, SOON),  # out of order: the lowest is the newest
        line(4491, LATE), line(0, T0 - 5), line(0, LATE, M.USER), 'bad line', line('x', LATE))
    assert M.counters(M.MINBOT, T0) == {SOON: 0, LATE: 4491}
    assert M.counters(M.USER, T0) == {LATE: 0}
    assert M.used_up(M.MINBOT, T0) == SOON and M.used_up(M.MINBOT, SOON) is None


def test_a_used_up_counter_is_not_hidden_by_a_healthy_one(path):
    path('ghshim')
    log(line(0, SOON), line(3942, LATE))
    healthy, now = rest(3942, LATE), (lambda: T0)
    assert M.graphql_left(run=healthy, now=now) == (0, SOON)
    assert M.reset_time(run=healthy, now=now) == SOON
    after = lambda: SOON + 1  # noqa: E731
    assert M.graphql_left(run=healthy, now=after) == (3942, LATE)
    assert M.reset_time(run=healthy, now=after) == SOON + 1 + M.SECONDARY_WAIT


def test_two_used_up_counters_wait_for_the_later_reset_and_a_failed_read_keeps_the_log(path):
    path('ghshim')
    log(line(0, SOON))
    now = lambda: T0  # noqa: E731
    assert M.graphql_left(run=rest(0, LATE), now=now) == (0, LATE)
    assert M.reset_time(run=rest(0, LATE), now=now) == LATE

    def broken(argv, **kw):
        raise OSError('no gh')
    assert M.graphql_left(run=broken, now=now) == (0, SOON) and M.reset_time(run=broken, now=now) == SOON


def test_the_counters_of_the_other_credential_do_not_count(path):
    path('ghshim')
    log(line(0, SOON, M.USER))
    assert M.graphql_left(run=rest(4000, LATE), now=lambda: T0) == (4000, LATE)


def test_an_error_that_names_a_user_reads_the_quota_of_the_gh_login(path, monkeypatch):
    path('ghshim')
    asked = []
    monkeypatch.setattr(M, 'reset_time', lambda **kw: asked.append(kw) or SOON)
    e = RuntimeError('GraphQL: API rate limit exceeded for user ID 1')
    assert M.limited(e) and e.reset == SOON
    assert M.limited(RuntimeError('API rate limit exceeded for installation ID 1'))
    assert asked == [{'who': M.USER}, {}]


def test_the_quota_of_the_gh_login_is_read_past_the_shim(path):
    path('ghshim')
    M.TALLY.update(remaining=0, reset=LATE)  # the App's tally says nothing about the gh login
    envs = []

    def run(argv, **kw):
        envs.append(kw['env']['GH_SHIM_OFF'])
        return rest(0, SOON)(argv)
    assert M.reset_time(run=run, now=lambda: T0, who=M.USER) == SOON and envs == ['1']


def test_the_incident_backoff_uses_the_used_up_counter_of_the_gh_login():
    sh = lambda argv: rest(4000, LATE)(argv).stdout  # noqa: E731
    assert alerts._reset(sh, T0) == LATE
    log(line(0, SOON, M.USER))
    assert alerts._reset(sh, T0) == SOON
