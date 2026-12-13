"""tangentswarm #532: CI on the self-hosted runner on tcode. No network: the gh calls are
fakes, and only the repo files in deploy/ and bin/ are read."""
import configparser
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from tangentswarm import cirunner as C

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / 'deploy' / 'gh-runner@.service'
SLICE = ROOT / 'deploy' / 'gh-runner.slice'
HOOK = ROOT / 'bin' / 'gh-runner-clean.sh'
REPO = 'tangentcode/platform'
WANT = list(C.LABELS)


def wf(jobs, on='workflow_dispatch'):
    """A parsed workflow, read back from YAML text as the check reads it (`on` becomes True)."""
    return yaml.safe_load(yaml.safe_dump({'on': on, 'jobs': jobs}))


def texts(doc):
    return [text for _, text in C.workflow_problems(doc)]


# -- rule 1 and 2: Linux jobs use the labels -------------------------------------------------

def test_a_linux_job_on_the_labels_passes():
    assert C.workflow_problems(wf({'test': {'runs-on': WANT}})) == []
    assert C.workflow_problems(wf({'test': {'runs-on': [x.upper() for x in WANT]}})) == []
    assert C.workflow_problems(wf({'test': {'runs-on': {'group': 'Default', 'labels': WANT}}})) == []


def test_a_hosted_linux_job_is_a_problem():
    for runner in ('ubuntu-latest', ['ubuntu-24.04'], 'ubuntu-24.04-arm'):
        [(job, text)] = C.workflow_problems(wf({'test': {'runs-on': runner}}))
        assert job == 'test' and 'GitHub-hosted' in text and ', '.join(WANT) in text


def test_a_self_hosted_job_must_name_every_label():
    for missing in [x for x in WANT if x != C.SELF_HOSTED]:
        [(_, text)] = C.workflow_problems(wf({'test': {'runs-on': [x for x in WANT if x != missing]}}))
        assert f'does not name the label {missing}' in text
    [(_, text)] = C.workflow_problems(wf({'test': {'runs-on': C.SELF_HOSTED}}))
    assert 'does not name the label' in text


def test_the_labels_are_config_not_a_constant(monkeypatch):
    monkeypatch.setattr(C, 'LABELS', ('self-hosted', 'linux', 'otherbox'))
    assert 'does not name the label otherbox' in texts(wf({'test': {'runs-on': ['self-hosted', 'linux']}}))[0]
    assert C.workflow_problems(wf({'test': {'runs-on': ['self-hosted', 'linux', 'otherbox']}})) == []


def test_a_job_that_calls_a_reusable_workflow_has_no_runner():
    assert C.workflow_problems(wf({'call': {'uses': './.github/workflows/rs.yml'}})) == []


# -- reusable workflows run with the events of the caller (Codex on PR #541) -----------------

def dump(jobs, on='workflow_dispatch'):
    return yaml.safe_dump({'on': on, 'jobs': jobs})


def call(name):
    return {'uses': f'./.github/workflows/{name}'}


ON_RUNNER = {'build': {'runs-on': WANT}}


def test_a_workflow_called_from_pull_request_target_must_not_use_the_runner():
    files = {'guard.yml': dump({'go': call('build.yml')}, on='pull_request_target'),
             'build.yml': dump(ON_RUNNER, on='workflow_call')}
    [(name, job, text)] = C.check_texts(files)
    assert (name, job) == ('build.yml', 'build') and 'must not use a self-hosted runner' in text
    # the same called file is fine when no pull_request_target workflow calls it
    assert C.check_texts({'ci.yml': dump({'go': call('build.yml')}), 'build.yml': files['build.yml']}) == []
    # a called workflow on a hosted runner stays fine below pull_request_target
    hosted = dump({'build': {'runs-on': 'ubuntu-latest'}}, on='workflow_call')
    assert C.check_texts({'guard.yml': files['guard.yml'], 'build.yml': hosted}) == []


def test_the_trigger_context_goes_down_a_chain_of_calls_and_a_loop_ends():
    files = {'guard.yml': dump({'go': call('mid.yaml')}, on=['pull_request_target']),
             'mid.yaml': dump({'go': call('build.yml'), 'back': call('guard.yml')}, on='workflow_call'),
             'build.yml': dump(ON_RUNNER, on='workflow_call')}
    assert [(n, j) for n, j, _ in C.check_texts(files)] == [('build.yml', 'build')]


@pytest.mark.parametrize('uses', ['tangentcode/other/.github/workflows/build.yml@main',
                                  './.github/workflows/gone.yml', '${{ inputs.wf }}', None,
                                  './.github/workflows/../../evil.yml'])
def test_a_call_from_pull_request_target_that_cannot_be_followed_is_a_problem(uses):
    files = {'guard.yml': dump({'go': {'uses': uses}}, on='pull_request_target')}
    [(name, job, text)] = C.check_texts(files)
    assert (name, job) == ('guard.yml', 'go') and 'cannot be checked' in text
    # a workflow that is checked alone can follow no call
    assert 'cannot be checked' in texts(wf({'go': call('build.yml')}, on='pull_request_target'))[0]
    # the same call from a workflow with no pull_request_target is not a safety problem
    assert C.check_texts({'ci.yml': dump({'go': {'uses': uses}})}) == []


def test_a_called_workflow_must_move_when_its_caller_moves(monkeypatch):
    monkeypatch.setattr(C, 'MOVED', {REPO: frozenset({'rs.yml'})})
    hosted = dump({'build': {'runs-on': 'ubuntu-latest'}}, on='workflow_call')
    files = {'rs.yml': dump({'go': call('build.yml')}), 'build.yml': hosted}
    assert [(n, j) for n, j, _ in C.check_texts(files, repo=REPO)] == [('build.yml', 'build')]
    assert C.check_texts({'other.yml': files['rs.yml'], 'build.yml': hosted}, repo=REPO) == []


# -- rule 3: pull_request_target stays off the runner ----------------------------------------

@pytest.mark.parametrize('on', ['pull_request_target', ['push', 'pull_request_target'],
                                {'pull_request_target': {'types': ['opened']}}])
def test_a_pull_request_target_workflow_must_not_use_the_runner(on):
    [(job, text)] = C.workflow_problems(wf({'guard': {'runs-on': WANT}}, on=on))
    assert job == 'guard' and 'pull_request_target' in text and 'must not use a self-hosted runner' in text


def test_a_pull_request_target_workflow_stays_on_a_hosted_linux_runner():
    assert C.workflow_problems(wf({'guard': {'runs-on': 'ubuntu-latest'}}, on='pull_request_target')) == []


def test_the_on_key_is_read_in_both_yaml_forms():
    assert C.triggers(yaml.safe_load('on: [push, pull_request_target]\njobs: {}')) == {'push', 'pull_request_target'}
    assert C.triggers({'on': {'schedule': [{'cron': '0 6 * * *'}]}}) == {'schedule'}
    assert C.triggers({'on': 'push'}) == {'push'}
    assert C.triggers({}) == set() and C.triggers(None) == set()


# -- rule 4: Windows stays hosted, nightly only ----------------------------------------------

def test_a_windows_job_is_hosted_and_nightly_only():
    nightly = {'runs-on': 'windows-latest', 'if': "github.event_name == 'schedule'"}
    assert C.workflow_problems(wf({'win': nightly}, on=['workflow_dispatch', 'schedule'])) == []
    assert C.workflow_problems(wf({'win': {'runs-on': 'windows-latest'}}, on='schedule')) == []
    [(job, text)] = C.workflow_problems(wf({'win': {'runs-on': 'windows-latest'}},
                                           on=['workflow_dispatch', 'schedule']))
    assert job == 'win' and 'not nightly only' in text
    [(_, text)] = C.workflow_problems(wf({'win': {'runs-on': 'windows-latest', 'if': "github.ref == 'x'"}}))
    assert 'not nightly only' in text


def test_a_windows_job_on_the_runner_is_a_problem():
    [(_, text)] = C.workflow_problems(wf({'win': {'runs-on': ['self-hosted', 'windows']}}))
    assert 'does not name the label' in text


# -- rule 5 and the matrix -------------------------------------------------------------------

def test_a_matrix_runs_on_is_checked_for_each_value():
    job = {'runs-on': '${{ matrix.os }}', 'strategy': {'matrix': {'os': ['ubuntu-latest', 'windows-latest']}},
           'if': "github.event_name == 'schedule'"}
    [(_, text)] = C.workflow_problems(wf({'test': job}))
    assert 'Linux job runs on a GitHub-hosted runner (ubuntu-latest)' in text
    ok = {'runs-on': '${{ matrix.runner }}',
          'strategy': {'matrix': {'include': [{'runner': WANT}, {'runner': 'windows-latest'}]}},
          'if': "github.event_name == 'schedule'"}
    assert C.workflow_problems(wf({'test': ok})) == []
    mixed = {'runs-on': ['self-hosted', '${{ matrix.box }}'], 'strategy': {'matrix': {'box': ['linux']}}}
    [(_, text)] = C.workflow_problems(wf({'test': mixed}))
    assert 'does not name the label' in text


@pytest.mark.parametrize('job', [
    {'runs-on': '${{ inputs.runner }}'},
    {'runs-on': '${{ matrix.os }}'},
    {'runs-on': '${{ matrix.os }}', 'strategy': {'matrix': '${{ fromJSON(inputs.m) }}'}},
    {'runs-on': '${{ matrix.os }}', 'strategy': {'matrix': {'os': '${{ fromJSON(inputs.os) }}'}}},
    {'runs-on': {'group': 'big'}},
    {'runs-on': []},
    {'runs-on': None},
])
def test_a_runs_on_that_cannot_be_read_is_a_problem_not_a_pass(job):
    [(_, text)] = C.workflow_problems(wf({'test': job}))
    assert 'cannot be read' in text


def test_an_unknown_label_and_a_broken_file_are_problems():
    [(_, text)] = C.workflow_problems(wf({'test': {'runs-on': 'my-box'}}))
    assert 'names no known runner' in text
    assert C.workflow_problems([]) and C.workflow_problems({'on': 'push'})
    assert C.workflow_problems(wf({'test': 'x'}))[0][0] == 'test'
    [(name, job, text)] = C.check_texts({'bad.yml': 'jobs: [\n'})
    assert name == 'bad.yml' and 'not valid YAML' in text


# -- the workflows that move -----------------------------------------------------------------

def test_only_the_named_workflows_of_a_repo_must_move(monkeypatch):
    monkeypatch.setattr(C, 'MOVED', {REPO: frozenset({'rs.yml'})})
    assert C.moves(REPO, 'rs.yml') and not C.moves(REPO, 'redeploy.yml')
    assert C.moves('tangentcode/methodology', 'pages.yml') and C.moves(None, 'x.yml')
    win = yaml.safe_dump({'on': 'push', 'jobs': {'build': {'runs-on': 'windows-latest'}}})
    files = {'rs.yml': BAD, 'redeploy.yml': BAD, 'build.yml': win}
    assert [(n, j) for n, j, _ in C.check_texts(files, repo=REPO)] == [('rs.yml', 'test')]
    assert len(C.check_texts(files, repo='tangentcode/methodology')) == 3
    assert len(C.check_texts(files)) == 3


def test_the_safety_rules_hold_for_a_workflow_that_does_not_move(monkeypatch):
    monkeypatch.setattr(C, 'MOVED', {REPO: frozenset({'rs.yml'})})
    guard = yaml.safe_dump({'on': 'pull_request_target', 'jobs': {'guard': {'runs-on': WANT}}})
    bare = yaml.safe_dump({'on': 'push', 'jobs': {'j': {'runs-on': 'self-hosted'}}})
    expr = yaml.safe_dump({'on': 'push', 'jobs': {'j': {'runs-on': '${{ inputs.r }}'}}})
    got = C.check_texts({'no-work-prs.yml': guard, 'a.yml': bare, 'b.yml': expr}, repo=REPO)
    assert sorted(n for n, _, _ in got) == ['a.yml', 'b.yml', 'no-work-prs.yml']


# -- check: the reads ------------------------------------------------------------------------

def res(out='', code=0, err=''):
    return types.SimpleNamespace(stdout=out, returncode=code, stderr=err)


GOOD = yaml.safe_dump({'on': 'workflow_dispatch', 'jobs': {'test': {'runs-on': WANT}}})
BAD = yaml.safe_dump({'on': 'workflow_dispatch', 'jobs': {'test': {'runs-on': 'ubuntu-latest'}}})


def fake_gh(repos, refs=('my-branch',)):
    """repos: {owner/repo: {file: text} | None (no workflow directory)}. A repo that is not
    in the map does not exist (404 on every path). refs: the refs that exist in each repo."""
    calls = []

    def gh(*args):
        calls.append(args)
        full = [a for a in args if a.startswith('repos/')][0]
        path, _, query = full.partition('?')
        parts = path.split('/')
        repo = '/'.join(parts[1:3])
        if repo not in repos:
            return res(code=1, err='gh: Not Found (HTTP 404)')
        if len(parts) == 3:
            return res(repo)
        if parts[3] == 'commits':
            ref = '/'.join(parts[4:])
            return res('a' * 40) if ref in refs else res(code=1, err=f'gh: No commit found for SHA: {ref} (HTTP 422)')
        if query.startswith('ref=') and query[4:] not in refs:
            return res(code=1, err=f'gh: No commit found for the ref {query[4:]} (HTTP 404)')
        files = repos[repo]
        if files is None:
            return res(code=1, err='gh: Not Found (HTTP 404)')
        if path.endswith('/workflows'):
            return res(json.dumps([{'name': n, 'type': 'file'} for n in files] + [{'name': 'd', 'type': 'dir'},
                                                                                 {'name': 'README.md', 'type': 'file'}]))
        return res(files[parts[-1]])
    gh.calls = calls
    return gh


def run_main(argv, gh=None):
    lines = []
    return C.main(argv, gh=gh, out=lines.append), lines


def test_check_passes_fails_and_names_the_repo_and_the_job():
    gh = fake_gh({REPO: {'rs.yml': GOOD}, 'tangentcode/methodology': {'rules.yml': BAD}})
    assert run_main(['check', REPO], gh)[0] == 0
    code, lines = run_main(['check', REPO, 'tangentcode/methodology'], gh)
    assert code == 1
    assert any(x.startswith('FAIL  tangentcode/methodology rules.yml job test:') for x in lines)
    assert any(x.startswith(f'ok    {REPO}') for x in lines)


def test_class_4_the_same_file_name_in_two_repos_does_not_collide():
    gh = fake_gh({REPO: {'ci.yml': GOOD}, 'tangentcode/methodology': {'ci.yml': BAD}})
    code, lines = run_main(['check', REPO, 'tangentcode/methodology'], gh)
    fails = [x for x in lines if x.startswith('FAIL')]
    assert code == 1 and len(fails) == 1 and 'tangentcode/methodology ci.yml' in fails[0]


def test_a_repo_with_no_workflows_passes_and_a_repo_that_is_not_read_does_not():
    """Class 3: a read that fails is no pass. A missing repo is not 'no workflows'."""
    gh = fake_gh({'tangentcode/minbot': None})
    code, lines = run_main(['check', 'tangentcode/minbot'], gh)
    assert code == 0 and lines == ['ok    tangentcode/minbot: no workflows']
    code, lines = run_main(['check', 'tangentcode/nope'], gh)
    assert code == 2 and lines[0].startswith('not read  tangentcode/nope')

    def down(*args):
        return res(code=1, err='HTTP 502')
    assert run_main(['check', REPO], down)[0] == 2
    with pytest.raises(RuntimeError):
        C.repo_workflows(REPO, gh=lambda *a: res('not json'))


def test_check_reads_the_ref_and_the_default_repos(monkeypatch):
    gh = fake_gh({REPO: {'rs.yml': GOOD}})
    assert run_main(['check', REPO, '--ref', 'my-branch'], gh)[0] == 0
    assert all(a[-1].endswith('?ref=my-branch') for a in gh.calls)
    monkeypatch.setattr(C, 'REPOS', (REPO,))
    code, lines = run_main(['check'], gh)
    assert code == 0 and lines[0].startswith(f'ok    {REPO}')


def test_class_3_a_ref_that_does_not_exist_is_not_a_repo_with_no_workflows():
    """Codex on PR #541: `check repo --ref typo` got a 404 and said 'no workflows', exit 0."""
    gh = fake_gh({REPO: {'rs.yml': BAD}, 'tangentcode/minbot': None})
    code, lines = run_main(['check', REPO, '--ref', 'typo'], gh)
    assert code == 2 and lines[0].startswith(f'not read  {REPO}')
    code, lines = run_main(['check', 'tangentcode/minbot', '--ref', 'typo'], gh)
    assert code == 2 and lines[0].startswith('not read  tangentcode/minbot')
    # the ref is there and the directory is not: no workflows
    assert run_main(['check', 'tangentcode/minbot', '--ref', 'my-branch'], gh) == (
        0, ['ok    tangentcode/minbot: no workflows'])
    # a repo that is read with an empty answer is not there
    with pytest.raises(RuntimeError):
        C.repo_workflows(REPO, gh=lambda *a: res(code=1, err='HTTP 404') if 'contents' in a[-1] else res(''))


def test_check_dir_reads_a_checkout(tmp_path, monkeypatch):
    d = tmp_path / '.github' / 'workflows'
    d.mkdir(parents=True)
    (d / 'rs.yml').write_text(GOOD)
    assert run_main(['check', '--dir', str(tmp_path)])[0] == 0
    (d / 'web.yaml').write_text(BAD)
    code, lines = run_main(['check', '--dir', str(tmp_path)])
    assert code == 1 and 'web.yaml job test' in lines[0]
    assert run_main(['check', '--dir', str(tmp_path / 'none')])[0] == 0
    monkeypatch.setattr(C, 'MOVED', {REPO: frozenset({'rs.yml'})})
    assert run_main(['check', '--dir', str(tmp_path), REPO])[0] == 0  # web.yaml does not move
    assert run_main(['check', '--dir', str(tmp_path), 'tangentcode/methodology'])[0] == 1


# -- verify-run ------------------------------------------------------------------------------

def job(name='test', runner=None, group='Default', labels=None, status='completed', conclusion='success'):
    return {'name': name, 'status': status, 'conclusion': conclusion, 'labels': WANT if labels is None else labels,
            'runner_name': f'{C.NAME}-1' if runner is None else runner, 'runner_group_name': group}


HOSTED_LINUX = dict(runner='GitHub Actions 7', group=C.HOSTED_GROUP, labels=['ubuntu-latest'])
HOSTED_WIN = dict(runner='GitHub Actions 9', group=C.HOSTED_GROUP, labels=['windows-latest'])


def run_gh(jobs, billable=None, timing_fails=False, jobs_fail=False):
    def gh(*args):
        path = args[-1]
        if '/jobs' in path:
            if jobs_fail:
                return res(code=1, err='HTTP 500')
            page = int(path.split('page=')[-1])
            return res(json.dumps({'jobs': jobs[(page - 1) * 100:page * 100]}))
        if path.endswith('/timing'):
            return res(code=1, err='HTTP 404') if timing_fails else res(json.dumps({'billable': billable or {}}))
        raise AssertionError(path)
    return gh


def test_a_run_on_tcode_with_no_billed_minutes_passes():
    code, lines = C.verify_run(REPO, 7, run_gh([job('rs'), job('web', runner=f'{C.NAME}-2')]))
    assert code == 0 and lines[-1] == 'billed: 0 ms'
    assert run_main(['verify-run', REPO, '7'], run_gh([job()]))[1][-1].startswith('PASS')


def test_a_linux_job_on_a_hosted_runner_fails():
    code, lines = C.verify_run(REPO, 7, run_gh([job('rs'), job('web', **HOSTED_LINUX)],
                                               billable={'UBUNTU': {'total_ms': 60000}}))
    assert code == 1 and any(x.startswith('FAIL  web') for x in lines)
    assert any('60000 billed ms' in x for x in lines)


def test_a_job_on_another_self_hosted_runner_fails():
    assert C.verify_run(REPO, 7, run_gh([job(runner='otherbox-1')]))[0] == 1
    assert C.verify_run(REPO, 7, run_gh([job(labels=['self-hosted'])]))[0] == 1
    # a hosted runner can not pass by its name
    assert C.verify_run(REPO, 7, run_gh([job(group=C.HOSTED_GROUP)]))[0] == 1


def test_billed_minutes_fail_a_run_that_ran_on_tcode():
    code, lines = C.verify_run(REPO, 7, run_gh([job()], billable={'UBUNTU': {'total_ms': 1}}))
    assert code == 1 and lines[-1].startswith('FAIL  GitHub shows 1 billed ms')


def test_the_hosted_windows_job_is_allowed_and_its_minutes_are_named():
    code, lines = C.verify_run(REPO, 7, run_gh([job('rs'), job('win', **HOSTED_WIN)],
                                               billable={'WINDOWS': {'total_ms': 120000}}))
    assert code == 0 and lines[-1] == 'billed: 120000 ms (the GitHub-hosted jobs above)'


def test_class_3_no_verdict_before_the_outcome_is_read():
    """A run that is not finished, or a read that fails, is never a pass."""
    assert C.verify_run(REPO, 7, run_gh([job(), job('web', status='in_progress', conclusion=None, runner='')]))[0] == 2
    assert C.verify_run(REPO, 7, run_gh([job(status='queued', conclusion=None, runner='')]))[0] == 2
    assert C.verify_run(REPO, 7, run_gh([], jobs_fail=True))[0] == 2
    assert C.verify_run(REPO, 7, run_gh([]))[0] == 2
    code, lines = C.verify_run(REPO, 7, run_gh([job()], timing_fails=True))
    assert code == 2 and lines[-1].startswith('billed minutes not read')
    assert run_main(['verify-run', REPO, '7'], run_gh([job()], timing_fails=True))[1][-1].startswith('NO VERDICT')
    # a fail stays a fail when the timing is not read
    assert C.verify_run(REPO, 7, run_gh([job(**HOSTED_LINUX)], timing_fails=True))[0] == 2


def test_a_skipped_job_used_no_runner_and_all_pages_are_read():
    skipped = job('win', runner='', group='', labels=[], conclusion='skipped')
    assert C.verify_run(REPO, 7, run_gh([job(), skipped]))[0] == 0
    many = [job(f'j{i}') for i in range(100)] + [job('last', **HOSTED_LINUX)]
    assert C.verify_run(REPO, 7, run_gh(many))[0] == 1


# -- clean: each job gets a clean workdir ----------------------------------------------------

def workspace(tmp_path):
    root = tmp_path / '_work'
    ws = root / 'platform' / 'platform'
    (ws / 'target' / 'debug').mkdir(parents=True)
    (ws / 'target' / 'debug' / 'bin').write_text('x')
    (ws / '.git').mkdir()
    (ws / 'README.md').write_text('x')
    return root, ws


def test_clean_empties_the_workspace_and_keeps_the_directory(tmp_path):
    root, ws = workspace(tmp_path)
    assert C.clean(str(ws), str(root)) == 3
    assert ws.is_dir() and list(ws.iterdir()) == []
    assert C.clean(str(ws), str(root)) == 0
    assert C.clean(str(root / 'new' / 'new'), str(root)) == 0  # not there yet: clean


def test_clean_does_not_follow_a_symlink_out_of_the_workspace(tmp_path):
    root, ws = workspace(tmp_path)
    keep = tmp_path / 'outside'
    keep.mkdir()
    (keep / 'token').write_text('secret')
    (ws / 'link').symlink_to(keep)
    C.clean(str(ws), str(root))
    assert (keep / 'token').read_text() == 'secret' and list(ws.iterdir()) == []


def test_clean_refuses_a_path_that_is_not_a_job_workspace(tmp_path):
    root, ws = workspace(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'f').write_text('x')
    link = root / 'platform' / 'evil'
    link.symlink_to(outside)
    for bad in (str(outside), str(root), str(root / 'platform'), str(tmp_path), '/', '', None, 'platform/platform',
                str(link), str(ws / '..' / '..' / '..' / 'outside')):
        with pytest.raises(ValueError):
            C.clean(bad, str(root))
    for bad_root in ('', None, '_work'):
        with pytest.raises(ValueError):
            C.clean(str(ws), bad_root)
    assert (outside / 'f').exists() and (ws / 'README.md').exists()


def test_the_hook_fails_the_job_when_the_workspace_is_not_clean(tmp_path):
    root, ws = workspace(tmp_path)
    said = []
    assert C.clean_main({'GITHUB_WORKSPACE': str(ws), 'SWARM_CI_RUNNER_WORK': str(root)}, said.append) == 0
    assert list(ws.iterdir()) == []
    assert C.clean_main({'GITHUB_WORKSPACE': str(tmp_path), 'SWARM_CI_RUNNER_WORK': str(root)}, said.append) == 1
    assert C.clean_main({}, said.append) == 1
    assert 'NOT clean' in said[-1]


def test_the_hook_script_cleans_the_workspace(tmp_path):
    root, ws = workspace(tmp_path)
    env = dict(os.environ, GITHUB_WORKSPACE=str(ws), SWARM_CI_RUNNER_WORK=str(root), TANGENTSWARM_PYTHON=sys.executable)
    r = subprocess.run([str(HOOK)], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert list(ws.iterdir()) == []
    r = subprocess.run([str(HOOK)], env=dict(env, GITHUB_WORKSPACE=str(tmp_path)), capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 1 and 'NOT clean' in r.stderr


# -- the unit files and the cap --------------------------------------------------------------

def section(path, name):
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string(path.read_text())
    return cp[name]


def unit_env():
    env = {}
    for line in UNIT.read_text().splitlines():
        if line.startswith('Environment='):
            k, v = line[len('Environment='):].split('=', 1)
            env[k] = v
    return env


def test_the_unit_is_a_user_unit_for_one_runner_directory_in_the_slice():
    svc = section(UNIT, 'Service')
    assert svc['ExecStart'] == '%h/actions-runner/%i/run.sh'
    assert svc['WorkingDirectory'] == '%h/actions-runner/%i'
    assert svc['Slice'] == SLICE.name
    assert 'User' not in svc and 'sudo' not in UNIT.read_text()  # no root: a systemd --user unit
    assert section(UNIT, 'Install')['WantedBy'] == 'default.target'


def test_the_unit_runs_the_clean_hook_before_and_after_each_job():
    env = unit_env()
    hook = env['ACTIONS_RUNNER_HOOK_JOB_STARTED']
    assert hook == env['ACTIONS_RUNNER_HOOK_JOB_COMPLETED']
    assert hook.startswith('%h/ver/tangentswarm.flow-live/') and hook.endswith('.sh')  # the runner needs .sh
    assert (ROOT / hook.split('tangentswarm.flow-live/')[1]) == HOOK
    assert os.access(HOOK, os.X_OK)
    # the hook cleans below the work directory of the same instance
    assert env['SWARM_CI_RUNNER_WORK'] == section(UNIT, 'Service')['WorkingDirectory'] + '/_work'


def test_the_slice_caps_cpu_and_memory_of_all_runners_together():
    s = section(SLICE, 'Slice')
    assert s['CPUQuota'].endswith('%') and int(s['CPUQuota'][:-1]) > 0
    assert s['MemoryMax'] and s['MemoryHigh'] and s['CPUWeight']
    assert int(s['CPUWeight']) < 100  # below the default weight: the Claudes win the CPU


def test_the_cap_is_the_number_of_runner_instances(monkeypatch):
    assert len(C.instances()) == C.RUNNERS
    monkeypatch.setattr(C, 'RUNNERS', 3)
    assert C.instances() == ['1', '2', '3']
    text = C.plan()
    assert text.count('./config.sh') == 3
    assert 'gh-runner@1.service gh-runner@2.service gh-runner@3.service' in text
    assert 'gh-runner@4' not in text


def test_the_plan_registers_org_runners_with_the_labels(monkeypatch):
    monkeypatch.setattr(C, 'LABELS', ('self-hosted', 'linux', 'boxy'))
    monkeypatch.setattr(C, 'NAME', 'boxy')
    monkeypatch.setattr(C, 'ORG', 'someorg')
    text = C.plan(1)
    assert '--url https://github.com/someorg ' in text  # the org, not one repo
    assert '--name boxy-1 --labels boxy ' in text
    assert f'{UNIT.name} deploy/{SLICE.name}' in text
    assert run_main(['plan'])[0] == 0


def test_the_wrapper_runs_the_module():
    r = subprocess.run([str(ROOT / 'bin' / 'swarm-ci-runner'), 'plan'], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, TANGENTSWARM_PYTHON=sys.executable))
    assert r.returncode == 0 and 'gh-runner@1.service' in r.stdout
