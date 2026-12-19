"""tangentswarm #689: the optional per-repo deploy unit started on a merge to main.

State matrix (the cells this change reaches): the [deploy_on_merge] entry on and off; a
Project 4 repo (tangentcode/platform), a Project 6 repo (tangentcode/methodology) and a repo
on no board of the example config; a merge into the configured branch and into another one."""
import json
import threading
import time

import pytest

from tangentswarm import config
from tangentswarm import deploy as D
from tangentswarm import promoted as P
from tangentswarm import repodeploy as R
from tangentswarm import webhook as W

P4, P6, OFFBOARD = 'tangentcode/platform', 'tangentcode/methodology', 'example/offboard'
SHA_A, SHA_B, HEAD = 'a' * 40, 'b' * 40, 'c' * 40


def use_config(tmp_path, monkeypatch, table):
    """The example config with these [deploy_on_merge] lines (each test sets its own)."""
    text = config.EXAMPLE.read_text().replace('[deploy_on_merge]\n', '[deploy_on_merge]\n' + table + '\n', 1)
    cfg = tmp_path / 'config.toml'
    cfg.write_text(text)
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
    return cfg


def entry_line(repo, unit, **kw):
    extra = ''.join(f', {k} = "{v}"' for k, v in kw.items())
    return f'"{repo}" = {{ unit = "{unit}"{extra} }}'


class FakeRun:
    """A fake systemctl / git ls-remote. rc: the systemctl result; heads: repo remote -> sha."""
    def __init__(self, rc=0, out='', heads=None, delay=0.0, unit=None):
        self.rc, self.out, self.heads, self.delay, self.calls = rc, out, heads or {}, delay, []
        # systemctl show: (ActiveState, Result, ExecMainStartTimestampMonotonic in s); None: rc 1
        self.unit = unit if unit is not None else ('inactive', 'success', 10.0 ** 12)

    def __call__(self, argv, timeout=None):
        self.calls.append(list(argv))
        if argv[:2] == ['git', 'ls-remote']:
            sha = self.heads.get(argv[3])
            return (0, f"{sha}\t{argv[4]}") if sha else (2, 'fatal: could not read')
        if 'show' in argv:
            if not self.unit:
                return 1, 'Failed to connect to bus'
            active, result, began = self.unit
            return 0, f"Result={result}\nExecMainStartTimestampMonotonic={int(began * 1e6)}\nActiveState={active}"
        if self.delay:
            time.sleep(self.delay)
        return self.rc, self.out

    def starts(self):
        return [c for c in self.calls if 'start' in c]

    def shows(self):
        return [c for c in self.calls if 'show' in c]


def merged_pr(base='main', merged=True, merged_at='2026-12-18T10:00:00Z', sha=SHA_A, n=7):
    return {'number': n, 'base': {'ref': base}, 'merged': merged, 'merge_commit_sha': sha,
            'merged_at': merged_at, 'head': {'sha': 'd' * 40, 'ref': 'x', 'repo': {'full_name': None}}}


def classify(repo, pr):
    return [a for a in W.classify('pull_request', {'action': 'closed', 'repository': {'full_name': repo},
                                                   'pull_request': pr}, poke=False) if a.kind == 'repo_deploy']


def log_rows():
    return [json.loads(x) for x in R.log_path().read_text().splitlines()] if R.log_path().exists() else []


# -- config parsing ---------------------------------------------------------------------

def test_the_example_config_enables_no_repo():
    assert R.entries() == {}
    for repo in (P4, P6, OFFBOARD, 'tangentcode/tangentswarm'):
        assert R.entry(repo) is None and classify(repo, merged_pr()) == []


def test_config_parses_each_entry_and_ignores_bad_ones():
    ok, errors = R.parse({
        P4: 'p4-deploy.service',
        P6: {'unit': 'p6-deploy.service', 'scope': 'system', 'branch': 'release', 'deploy_sha': '~/x/.deploy-sha'},
        'example/badunit': {'unit': '--now'},
        'example/badscope': {'unit': 'x.service', 'scope': 'root'},
        'not-a-repo': {'unit': 'x.service'},
        'example/notable': 3,
    })
    assert ok[P4] == dict(repo=P4, unit='p4-deploy.service', scope='user', branch='main',
                          remote=f'https://github.com/{P4}.git', deploy_sha=None)
    assert ok[P6]['scope'] == 'system' and ok[P6]['branch'] == 'release' and ok[P6]['deploy_sha'] == '~/x/.deploy-sha'
    assert set(ok) == {P4, P6} and len(errors) == 4
    assert R.argv(ok[P4]) == ['systemctl', '--user', 'start', '--no-block', 'p4-deploy.service']
    assert R.argv(ok[P6]) == ['sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', 'p6-deploy.service']


def test_the_config_command_names_entries_and_ignored_ones(tmp_path, monkeypatch, capsys):
    use_config(tmp_path, monkeypatch, entry_line(P4, 'p4.service') + '\n"bad" = { unit = "x" }')
    assert R.main(['config']) == 0
    out = capsys.readouterr().out
    assert f"{P4}: user unit p4.service on main" in out and 'ignored: bad: not owner/repo' in out


# -- the webhook: which merges start the unit ---------------------------------------------

@pytest.mark.parametrize('repo', [P4, P6, OFFBOARD])
@pytest.mark.parametrize('enabled', [True, False])
def test_a_merge_into_main_starts_the_unit_only_when_the_repo_opted_in(tmp_path, monkeypatch, repo, enabled):
    use_config(tmp_path, monkeypatch, entry_line(repo, 'r.service') if enabled else '')
    acts = classify(repo, merged_pr())
    if not enabled:
        assert acts == []
        return
    assert len(acts) == 1 and acts[0].args == dict(sha=SHA_A, merged_at='2026-12-18T10:00:00Z', repo=repo)
    # the other repos of the matrix have no entry: nothing for them
    for other in {P4, P6, OFFBOARD} - {repo}:
        assert classify(other, merged_pr()) == []


@pytest.mark.parametrize('repo', [P4, P6, OFFBOARD])
def test_merges_into_other_branches_and_closes_without_a_merge_start_nothing(tmp_path, monkeypatch, repo):
    use_config(tmp_path, monkeypatch, entry_line(repo, 'r.service'))
    assert classify(repo, merged_pr(base='work')) == []
    assert classify(repo, merged_pr(base='feature-x')) == []
    assert classify(repo, merged_pr(merged=False)) == []
    assert classify(repo, merged_pr(sha=None) | {'head': {}}) == []  # no full sha: nothing


def test_a_configured_branch_replaces_main(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(OFFBOARD, 'r.service', branch='release'))
    assert classify(OFFBOARD, merged_pr(base='main')) == []
    assert [a.args['sha'] for a in classify(OFFBOARD, merged_pr(base='release'))] == [SHA_A]


def test_the_merge_head_is_used_when_the_merge_commit_is_missing(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service'))
    assert [a.args['sha'] for a in classify(P6, merged_pr(sha=''))] == ['d' * 40]


def test_the_executor_starts_the_unit_and_a_dry_run_does_not(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service'))
    act = classify(P6, merged_pr())[0]
    calls = []
    ex = W.Executor(repo_deploy=lambda repo, sha, pr=None, merged_at=None: calls.append((repo, sha, pr, merged_at)) or 'ok')
    ex.run(act)
    assert calls == [(P6, SHA_A, 7, '2026-12-18T10:00:00Z')] and ex.errors == []
    fake = FakeRun()
    monkeypatch.setattr(R, '_run', fake)
    ex = W.Executor(dry=True)
    ex.run(act)
    assert fake.calls == [] and any('would start the deploy unit' in n for n in ex.done)
    ex = W.Executor()
    ex.run(act)  # the real trigger, with the fake systemctl
    assert fake.starts() == [['systemctl', '--user', 'start', '--no-block', 'r.service']]


# -- the trigger: once per sha, ordered, outcome recorded ---------------------------------

def test_a_start_is_recorded_after_success_and_a_duplicate_does_not_start_again(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service', scope='system'))
    run = FakeRun()
    note = R.trigger(P6, SHA_A, pr=7, merged_at='2026-12-18T10:00:00Z', run=run)
    assert 'started deploy unit r.service' in note and len(run.starts()) == 1
    assert run.starts()[0][:3] == ['sudo', '-n', '/usr/bin/systemctl']
    assert R.read_state()[P6]['started'] == [SHA_A]
    note = R.trigger(P6, SHA_A, pr=7, merged_at='2026-12-18T10:00:00Z', run=run)
    assert 'already started' in note and len(run.starts()) == 1
    rows = log_rows()
    assert [(r['repo'], r['sha'], r['result'], r['source']) for r in rows] == [(P6, SHA_A, 'started', 'merge')]


def test_an_older_merge_event_after_a_newer_one_is_ignored(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service'))
    run = FakeRun()
    R.trigger(P6, SHA_B, merged_at='2026-12-18T11:00:00Z', run=run)
    note = R.trigger(P6, SHA_A, merged_at='2026-12-18T10:00:00Z', run=run)
    assert 'older than the last started merge' in note and len(run.starts()) == 1
    assert R.read_state()[P6]['started'] == [SHA_B]
    assert log_rows()[-1]['result'] == 'skipped'
    # a newer merge still starts
    R.trigger(P6, HEAD, merged_at='2026-12-18T12:00:00Z', run=run)
    assert len(run.starts()) == 2 and R.read_state()[P6]['merged_at'] == '2026-12-18T12:00:00Z'


def test_a_failed_start_records_no_success_and_the_next_event_tries_again(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service', scope='system'))
    bad = FakeRun(rc=1, out='sudo: a password is required')
    note = R.trigger(P6, SHA_A, merged_at='2026-12-18T10:00:00Z', run=bad)
    assert 'did not start' in note and 'password' in note
    assert P6 not in R.read_state()  # no started sha, no merged_at
    assert log_rows()[-1]['result'] == 'failed'
    good = FakeRun()
    assert 'started deploy unit' in R.trigger(P6, SHA_A, merged_at='2026-12-18T10:00:00Z', run=good)
    assert len(good.starts()) == 1 and R.read_state()[P6]['started'] == [SHA_A]


def test_the_same_sha_in_two_repos_does_not_collide(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P4, 'p4.service') + '\n' + entry_line(P6, 'p6.service'))
    run = FakeRun()
    R.trigger(P4, SHA_A, merged_at='2026-12-18T11:00:00Z', run=run)
    R.trigger(P6, SHA_A, merged_at='2026-12-18T10:00:00Z', run=run)  # older, but in another repo
    assert [c[-1] for c in run.starts()] == ['p4.service', 'p6.service']
    st = R.read_state()
    assert st[P4]['started'] == [SHA_A] and st[P6]['started'] == [SHA_A]
    assert {(r['repo'], r['unit']) for r in log_rows()} == {(P4, 'p4.service'), (P6, 'p6.service')}


def test_two_callers_at_once_start_the_unit_once(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service'))
    run = FakeRun(delay=0.2)
    notes = []
    threads = [threading.Thread(target=lambda: notes.append(R.trigger(P6, SHA_A, run=run))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(run.starts()) == 1 and sum('already started' in n for n in notes) == 1


def test_a_repo_with_no_entry_or_a_short_sha_starts_nothing(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'r.service'))
    run = FakeRun()
    assert 'no deploy_on_merge entry' in R.trigger(P4, SHA_A, run=run)
    assert 'full sha' in R.trigger(P6, 'abc', run=run)
    assert run.calls == [] and log_rows() == []


# -- the reconcile pass ----------------------------------------------------------------

def test_the_pass_starts_a_head_that_no_event_started(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P4, 'p4.service') + '\n' + entry_line(P6, 'p6.service'))
    run = FakeRun(heads={f'https://github.com/{P4}.git': HEAD, f'https://github.com/{P6}.git': SHA_A})
    R.trigger(P6, SHA_A, run=run)  # the webhook already started P6's head
    notes = R.pass_all(run=run)
    assert len(notes) == 1 and P4 in notes[0] and [c[-1] for c in run.starts()] == ['p6.service', 'p4.service']
    assert log_rows()[-1]['source'] == 'pass'
    assert R.pass_all(run=run) == [] and len(run.starts()) == 2  # nothing new: no start


def test_the_pass_skips_a_repo_whose_head_it_cannot_read_and_goes_on(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P4, 'p4.service') + '\n' + entry_line(P6, 'p6.service'))
    run = FakeRun(heads={f'https://github.com/{P6}.git': SHA_A})  # P4's ls-remote fails
    notes = R.pass_all(run=run)
    assert len(notes) == 1 and P6 in notes[0] and [c[-1] for c in run.starts()] == ['p6.service']


def test_the_pass_with_a_deploy_sha_file_starts_until_the_host_serves_the_head(tmp_path, monkeypatch):
    served = tmp_path / '.deploy-sha'
    served.write_text(SHA_A + '\n')
    use_config(tmp_path, monkeypatch, entry_line(P6, 'p6.service', deploy_sha=str(served)))
    run = FakeRun(heads={f'https://github.com/{P6}.git': HEAD})
    R.trigger(P6, HEAD, run=run)  # started once, but the host did not deploy it (a start it absorbed)
    assert len(R.pass_all(run=run)) == 1 and len(run.starts()) == 2
    assert R.read_state()[P6]['started'] == [HEAD]  # not listed twice
    served.write_text(HEAD + '\n')
    assert R.pass_all(run=run) == [] and len(run.starts()) == 2


def test_the_pass_after_a_failed_start_tries_again(tmp_path, monkeypatch):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'p6.service'))
    heads = {f'https://github.com/{P6}.git': HEAD}
    R.pass_all(run=FakeRun(rc=5, out='Failed to start', heads=heads))
    assert P6 not in R.read_state()
    run = FakeRun(heads=heads)
    assert len(R.pass_all(run=run)) == 1 and R.read_state()[P6]['started'] == [HEAD]


def test_swarm_promoted_runs_the_pass_at_most_once_per_pass_interval():
    p = P.Promoter(g={})
    calls = []
    assert p.repo_deploy_pass(now=1000, check=lambda: calls.append(1) or ['x']) == ['x']
    assert p.repo_deploy_pass(now=1000 + D.PASS_EVERY - 1, check=lambda: calls.append(1) or ['y']) == []
    assert calls == [1]
    assert p.repo_deploy_pass(now=1000 + D.PASS_EVERY, check=lambda: calls.append(1) or []) == [] and calls == [1, 1]

    def boom():
        raise OSError('disk')
    assert 'repo deploy pass failed' in p.repo_deploy_pass(now=1000 + 3 * D.PASS_EVERY, check=boom)[0]


# -- the outcome of a queued start (Codex on PR #692: --no-block rc 0 is not a deploy) --------

def pending_repo(tmp_path, monkeypatch, unit, **kw):
    use_config(tmp_path, monkeypatch, entry_line(P6, 'p6.service', **kw))
    run = FakeRun(heads={f'https://github.com/{P6}.git': HEAD}, unit=unit)
    R.trigger(P6, HEAD, run=run, mono=100.0)
    assert R.read_state()[P6]['pending'] == dict(sha=HEAD, at=R.read_state()[P6]['pending']['at'], mono=100.0, tries=1)
    return run


def test_a_unit_that_failed_after_the_start_is_started_again_then_given_up(tmp_path, monkeypatch):
    run = pending_repo(tmp_path, monkeypatch, ('failed', 'exit-code', 200.0))
    for n in range(2, R.TRIES + 1):
        notes = R.pass_all(run=run)
        assert len(notes) == 1 and 'started deploy unit' in notes[0] and len(run.starts()) == n
        assert R.read_state()[P6]['pending']['tries'] == n
    assert [r['result'] for r in log_rows()].count('failed') == R.TRIES - 1
    notes = R.pass_all(run=run)
    assert 'gave up' in notes[0] and len(run.starts()) == R.TRIES and log_rows()[-1]['result'] == 'gave-up'
    assert R.pass_all(run=run) == [] and len(run.starts()) == R.TRIES  # waits for a new head
    run.heads[f'https://github.com/{P6}.git'] = SHA_B
    assert 'started deploy unit' in R.pass_all(run=run)[0] and run.starts()[-1][-1] == 'p6.service'
    assert R.read_state()[P6]['pending'] == dict(R.read_state()[P6]['pending'], sha=SHA_B, tries=1)


def test_a_unit_that_succeeded_after_the_start_confirms_the_deploy(tmp_path, monkeypatch):
    run = pending_repo(tmp_path, monkeypatch, ('inactive', 'success', 200.0))
    assert R.pass_all(run=run) == [] and len(run.starts()) == 1
    st = R.read_state()[P6]
    assert 'pending' not in st and st['deployed'] == HEAD and log_rows()[-1]['result'] == 'deployed'
    assert R.pass_all(run=run) == [] and len(run.starts()) == 1 and len(run.shows()) == 1  # done: no more reads


def test_a_success_from_a_run_that_began_before_the_start_is_not_a_deploy(tmp_path, monkeypatch):
    run = pending_repo(tmp_path, monkeypatch, ('inactive', 'success', 50.0))  # a run the start was absorbed by
    notes = R.pass_all(run=run)
    assert 'started deploy unit' in notes[0] and len(run.starts()) == 2
    assert 'did not run after the start' in log_rows()[-2]['detail']


def test_a_running_unit_and_an_unreadable_state_start_nothing(tmp_path, monkeypatch):
    run = pending_repo(tmp_path, monkeypatch, ('activating', '', 200.0))
    assert R.pass_all(run=run) == [] and len(run.starts()) == 1
    run.unit = ()
    notes = R.pass_all(run=run)
    assert 'cannot read the state' in notes[0] and len(run.starts()) == 1
    assert R.read_state()[P6]['pending']['sha'] == HEAD


def test_a_duplicate_webhook_while_a_start_is_pending_does_not_start_again(tmp_path, monkeypatch):
    run = pending_repo(tmp_path, monkeypatch, ('activating', '', 200.0))
    assert 'already started' in R.trigger(P6, HEAD, run=run)
    assert len(run.starts()) == 1


def test_the_unit_state_read_needs_no_sudo_for_a_system_unit(tmp_path, monkeypatch):
    run = pending_repo(tmp_path, monkeypatch, ('failed', 'exit-code', 200.0), scope='system')
    R.pass_all(run=run)
    assert run.shows()[0][:2] == ['systemctl', 'show'] and run.shows()[0][-1] == 'p6.service'
    assert run.starts()[-1][:2] == ['sudo', '-n']


def test_with_deploy_sha_a_successful_run_that_left_an_old_sha_is_started_again(tmp_path, monkeypatch):
    served = tmp_path / '.deploy-sha'
    served.write_text(SHA_A)
    run = pending_repo(tmp_path, monkeypatch, ('inactive', 'success', 200.0), deploy_sha=str(served))
    assert 'started deploy unit' in R.pass_all(run=run)[0] and len(run.starts()) == 2
    served.write_text(HEAD)
    assert R.pass_all(run=run) == [] and R.read_state()[P6]['deployed'] == HEAD


def test_a_run_that_began_while_the_start_command_ran_confirms_the_deploy(tmp_path, monkeypatch):
    """Codex on PR #692: the unit can start before systemctl returns; that run is ours."""
    use_config(tmp_path, monkeypatch, entry_line(P6, 'p6.service'))
    run = FakeRun(heads={f'https://github.com/{P6}.git': HEAD}, unit=())
    real = run.__call__

    def starting(argv, timeout=None):
        if 'start' in argv:  # the service begins inside the start call, before it returns
            run.unit = ('inactive', 'success', time.monotonic())
            time.sleep(0.01)
        return real(argv, timeout=timeout)
    assert 'started deploy unit' in R.trigger(P6, HEAD, run=starting)
    assert R.pass_all(run=starting) == [] and len(run.starts()) == 1
    assert R.read_state()[P6]['deployed'] == HEAD and log_rows()[-1]['result'] == 'deployed'
