"""PR #677: the per-repo switch between local and GitHub Staging tests (tangentswarm/localtests.py).

Self-check classes covered here (AGENTS.md):
  1 recheck state: verdict() and start() check the record under the state lock
    (test_verdict_does_not_overwrite_a_runner_that_finishes, test_start_*)
  2 lock the read-modify-write: set_override (test_two_writers_keep_both_switches)
  3 record the outcome: a spawn failure or a dead runner leaves 'error' (#752), never
    'running' or 'pass'
  4 qualify keys by repo: run records and switches per owner/repo (test_*_by_repo)
  5 duplicate events: a second start() for the same head starts no second run
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from runtags import new_tag
from tangentswarm import config, localtests as L

PTW, MNV, TS = 'tangentcode/platform', 'tangentcode/minavo.app', 'tangentcode/tangentswarm'
H = 'deadbeef' * 5
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """Write a config.toml for one test: cfg('[staging_tests]\\n...')."""
    def write(text):
        p = tmp_path / f'config-{len(list(tmp_path.glob("config-*.toml")))}.toml'
        p.write_text(text)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
        return p
    return write


def runner_script(repo):
    """Give repo's default checkout (~/ver/<name>, under the test HOME) a scripts/affected-tests."""
    p = L.checkout(repo) / L.RUNNER_SCRIPT
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('# fake\n')
    return p


# ---------------------------------------------------------------- the switch

def test_default_is_github_for_every_repo():
    runner_script(PTW)
    for repo in (PTW, MNV, TS):
        assert L.mode_why(repo) == ('github', 'default')
        assert not L.is_local(repo)


def test_the_legacy_test_mode_file_applies_to_platform_only():
    runner_script(PTW)
    runner_script(TS)
    L.LEGACY_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    L.LEGACY_MODE_FILE.write_text('local\n')
    assert L.mode(PTW) == 'local'
    assert L.mode(TS) == 'github'


def test_config_mode_is_per_repo_and_beats_the_legacy_file(cfg):
    runner_script(PTW)
    runner_script(MNV)
    L.LEGACY_MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    L.LEGACY_MODE_FILE.write_text('local\n')
    cfg('[staging_tests]\nmode = { "tangentcode/platform" = "github", "tangentcode/minavo.app" = "local" }\n')
    assert L.mode_why(PTW) == ('github', 'config.toml [staging_tests] mode')
    assert L.mode(MNV) == 'local'
    assert L.mode(TS) == 'github'


def test_the_override_beats_config_and_config_clears_it(cfg):
    runner_script(PTW)
    cfg('[staging_tests]\nmode = { "tangentcode/platform" = "local" }\n')
    assert L.mode(PTW) == 'local'
    L.set_override(PTW, 'github')
    assert L.mode_why(PTW) == ('github', 'override (swarm-staging-tests)')
    L.set_override(PTW, None)
    assert L.mode_why(PTW) == ('local', 'config.toml [staging_tests] mode')


def test_local_without_the_runner_script_stays_github():
    L.set_override(TS, 'local')
    m, why = L.mode_why(TS)
    assert m == 'github'
    assert 'missing' in why and L.RUNNER_SCRIPT in why


def test_switches_are_kept_by_repo():
    runner_script(PTW)
    runner_script(MNV)
    L.set_override(PTW, 'local')
    L.set_override(MNV, 'github')
    assert (L.mode(PTW), L.mode(MNV)) == ('local', 'github')
    L.set_override(MNV, None)
    assert set(L.load_overrides()) == {PTW}


def test_bad_values_are_refused():
    with pytest.raises(ValueError):
        L.set_override(PTW, 'remote')
    with pytest.raises(ValueError):
        L.set_override('platform', 'local')
    with pytest.raises(ValueError):
        L.state_path(PTW, '../etc')


def test_two_writers_keep_both_switches(tmp_path):
    """Class 2: two processes switch two repos at the same time; no switch is lost."""
    path = tmp_path / 'sw.json'
    code = ('import sys; from tangentswarm import localtests as L\n'
            'for i in range(40):\n'
            '    L.set_override(sys.argv[1] + str(i), "local" if i % 2 else "github", path=sys.argv[2])\n')
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    procs = [subprocess.Popen([sys.executable, '-c', code, f'{o}/r', str(path)], env=env)
             for o in ('one', 'two')]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    d = L.load_overrides(path)
    assert len(d) == 80
    assert d['one/r1']['mode'] == 'local' and d['two/r0']['mode'] == 'github'


def test_the_cli_switches_and_shows(capsys):
    runner_script(PTW)
    assert L.main([PTW, 'local']) == 0
    assert capsys.readouterr().out.strip() == f'{PTW}: local (override (swarm-staging-tests))'
    assert L.main([PTW, 'config']) == 0
    assert capsys.readouterr().out.strip() == f'{PTW}: github (default)'
    with pytest.raises(SystemExit):  # argparse refuses a bad choice
        L.main([PTW, 'remote'])
    assert L.main(['nope', 'local']) == 2
    assert L.main([]) == 0
    assert f'{PTW}: github' in capsys.readouterr().out


# ---------------------------------------------------------------- settings

def test_suites_and_timeout_come_from_config(cfg):
    cfg('[staging_tests]\ntimeout_minutes = 7\nsuites = { "tangentcode/minavo.app" = ["vitest"] }\n')
    assert L.timeout_s() == 7 * 60
    assert L.suites(MNV) == ('vitest',)
    assert L.suites(PTW) is None  # a repo that the table does not name runs every group
    assert L.suites(TS) is None
    groups = [SimpleNamespace(name=n) for n in ('vitest', 'api-unit')]
    run, skipped = L.pick_groups(MNV, groups)
    assert [g.name for g in run] == ['vitest'] and skipped == ['api-unit']
    assert L.pick_groups(TS, groups)[1] == []


def test_platform_suites_run_mna_app(cfg):
    """tangentswarm #806: the suites entry of the example config runs mna-app (#1188) with the
    other GitHub Staging groups, and both auth groups (#838); api-ts is still skipped and
    logged. tangentswarm #874: the list is in the config, not in the code."""
    assert 'mna-app' in L.suites(PTW)
    names = ('vitest', 'mna', 'mna-app', 'mna-diagram', 'api-ts', 'auth', 'auth-postgres')
    run, skipped = L.pick_groups(PTW, [SimpleNamespace(name=n) for n in names])
    assert [g.name for g in run] == ['vitest', 'mna', 'mna-app', 'mna-diagram', 'auth', 'auth-postgres']
    assert skipped == ['api-ts']
    # Another suites entry replaces it.
    cfg('[staging_tests]\nsuites = { "tangentcode/platform" = ["mna"] }\n')
    run, skipped = L.pick_groups(PTW, [SimpleNamespace(name=n) for n in names])
    assert [g.name for g in run] == ['mna'] and 'mna-app' in skipped


def test_checkout_is_per_repo(cfg, tmp_path):
    assert L.checkout(PTW) == Path.home() / 'ver' / 'platform'
    cfg(f'[staging_tests]\ncheckout = {{ "tangentcode/platform" = "{tmp_path}/pf" }}\n')
    assert L.checkout(PTW) == tmp_path / 'pf'
    assert L.checkout(MNV) == Path.home() / 'ver' / 'minavo.app'
    assert L.worktree(PTW) != L.worktree('other/platform')


def test_vitest_failed_files_are_read_from_the_log():
    log = ('\x1b[31m \u276f web/a.test.ts (3 tests | 1 failed) 20ms\x1b[0m\n'
           ' \u276f web/b.spec.tsx (1 test) 5ms\n \u2713 web/c.test.ts (2 tests)\n')
    assert L.vitest_failed_files(log) == ['web/a.test.ts', 'web/b.spec.tsx']


# ---------------------------------------------------------------- run records

def rec(repo=PTW, head=H, **kw):
    return dict({'repo': repo, 'pr': 1081, 'head': head, 'status': 'pass', 'duration_s': 42.5,
                 'groups': [{'name': 'vitest', 'status': 'pass'}]}, **kw)


def test_run_records_are_kept_by_repo():
    """Class 4: the same head in two repos has two records."""
    L.write_state(PTW, H, rec())
    assert L.verdict(PTW, H)[0] == 'pass'
    assert L.verdict(MNV, H) == ('missing', None)
    L.write_state(MNV, H, rec(MNV, status='fail', error='vitest exited 1'))
    assert L.verdict(PTW, H)[0] == 'pass'
    assert L.verdict(MNV, H)[0] == 'fail'


def test_a_prototype_record_is_read_for_its_own_repo_only():
    L.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (L.STATE_DIR / f'{H}.json').write_text(json.dumps(rec()))
    assert L.verdict(PTW, H)[0] == 'pass'
    assert L.verdict(MNV, H) == ('missing', None)


def test_gate_rows_marks_row5_pass_only_when_local_green():
    rows = [('1 Not draft', True, 'ok'), ('5 CI green (Linux)', False, 'no Linux GitHub checks on this exact head')]
    assert L.gate_rows(rows, PTW, H) == rows
    L.write_state(PTW, H, rec())
    out = L.gate_rows(rows, PTW, H)
    assert out[1][1] and f'local tests passed on {H[:8]}' in out[1][2] and 'vitest (42.5s)' in out[1][2]
    assert L.gate_rows(rows, MNV, H) == rows


@pytest.mark.parametrize('why, ok, kept', [
    # only the Linux tests are named: the local pass stands in for them
    ('no Linux GitHub checks on this exact head', True, None),
    ('CI PR merged: missing Linux mna/rs checks on this exact head', True, None),
    ('Linux GitHub Linux mna tests=skipped', True, None),
    ('Linux GitHub Linux mna tests=skipped, Linux rs tests=IN_PROGRESS', True, None),
    ('Linux GitHub Linux rs tests=failure', True, None),
    # Codex on PR #677: other GitHub failures stay a failure of the row
    ('Linux GitHub Linux mna tests=skipped; other GitHub failures: [build=failure]', False,
     '; other GitHub failures: [build=failure]'),
    ('Linux GitHub Linux rs tests=failure; other GitHub failures: [lint=failure, e2e=timed_out]', False,
     '; other GitHub failures: [lint=failure, e2e=timed_out]'),
    # a text that names no Linux test state is left as it is
    ('build=failure', False, 'build=failure'),
    ('', False, ''),
])
def test_gate_rows_replaces_only_the_linux_test_part_of_row5(why, ok, kept):
    L.write_state(PTW, H, rec())
    rows = [('5 CI green (Linux)', False, why)]
    (name, got_ok, got_why), = L.gate_rows(rows, PTW, H)
    assert got_ok is ok
    if ok:
        assert got_why.startswith(f'local tests passed on {H[:8]}')
    elif kept == why:
        assert got_why == why  # unchanged
    else:
        assert got_why.startswith(f'local tests passed on {H[:8]}') and got_why.endswith(kept)
        assert 'Linux GitHub' not in got_why


def test_gate_rows_leaves_a_failed_other_row_and_a_passed_row5_alone():
    L.write_state(PTW, H, rec())
    rows = [('4 MinBot pass', False, 'no pass'), ('5 CI green (Linux)', True, 'green')]
    assert L.gate_rows(rows, PTW, H) == rows


def test_a_dead_runner_is_a_runner_error(monkeypatch):
    """tangentswarm #752: a dead runner says nothing about the PR: 'error', not 'fail'."""
    L.write_state(PTW, H, rec(status='running', pid=99999999, started=1000))
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    kind, st = L.verdict(PTW, H, now=1010)
    assert kind == 'error' and 'exited unexpectedly' in st['error'] and st['finished'] == 1010
    assert L.read_state(PTW, H)['status'] == 'error'  # written, not only returned


@pytest.mark.parametrize('error', [
    'local test runner (pid 4242) exited unexpectedly',
    'local test runner was interrupted',
    'local test runner did not start: OSError: no python',
])
def test_a_legacy_runner_death_fail_is_read_as_error_and_run_again(error):
    """tangentswarm #752, edge case 3: a 'fail' record written before the fix for a runner that
    died is read as 'error'. It finished long ago, so start() runs the head again at once."""
    L.write_state(PTW, H, rec(status='fail', error=error, finished=int(time.time()) - L.setup_retry_s() - 1))
    kind, st = L.verdict(PTW, H)
    assert kind == 'error' and st['status'] == 'error' and st['error'] == error
    assert L.read_state(PTW, H)['status'] == 'fail'  # a read changes no file
    sp = Spawn()
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'running' and len(sp.calls) == 1


def test_a_fresh_runner_death_is_run_again_only_after_the_retry_time(cfg, monkeypatch):
    """tangentswarm #752, edge case 2: the Merging step and the Ready merge call start() on each
    pass. A runner that just died is not started again at once (no tight respawn loop); after
    setup_retry_s() it is, once."""
    cfg('[staging_tests]\nsetup_retry_minutes = 3\n')
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    L.write_state(PTW, H, rec(status='running', pid=4242, started=int(time.time()) - 60))
    sp = Spawn()
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'error' and sp.calls == []
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'error' and sp.calls == []
    st = L.read_state(PTW, H)
    L.write_state(PTW, H, dict(st, finished=int(time.time()) - L.setup_retry_s() - 1))
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'running' and len(sp.calls) == 1


@pytest.mark.parametrize('st,want', [
    ({'status': 'fail', 'error': 'local test runner (pid 4) exited unexpectedly'}, True),
    ({'status': 'fail', 'error': 'local test runner was interrupted'}, True),
    ({'status': 'fail', 'error': 'local test runner did not start: OSError: x'}, True),
    ({'status': 'fail', 'error': 'vitest exited 1'}, False),
    ({'status': 'fail', 'error': 'KeyboardInterrupt: '}, False),
    ({'status': 'fail', 'timed_out': True, 'error': 'local test runner was interrupted'}, False),
    ({'status': 'fail', 'error': 'local tests timed out after 30 min'}, False),
    ({'status': 'fail', 'error': 'mna exited 101; local test runner (pid 4) exited unexpectedly'}, False),
    (None, False),
])
def test_runner_gone(st, want):
    assert L.runner_gone(st) is want


def test_a_real_failure_stays_a_failure():
    """The scope guard: only a runner death turns into 'error'."""
    L.write_state(PTW, H, rec(status='fail', error='vitest exited 1', failed_group='vitest'))
    assert L.verdict(PTW, H)[0] == 'fail'


def test_a_run_past_the_configured_timeout_fails(cfg, monkeypatch):
    cfg('[staging_tests]\ntimeout_minutes = 3\n')
    limit = L.timeout_s()
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    monkeypatch.setattr(os, 'getpgid', lambda pid: (_ for _ in ()).throw(ProcessLookupError()))
    L.write_state(PTW, H, rec(status='running', pid=12345, started=1000))
    assert L.verdict(PTW, H, now=1000 + limit)[0] == 'running'
    kind, st = L.verdict(PTW, H, now=1000 + limit + 1)
    assert kind == 'fail' and f'{limit // 60} min' in st['error']


def test_verdict_does_not_overwrite_a_runner_that_finishes():
    """Class 1/2: the runner's last write waits for the state lock. While verdict holds it, the
    runner is alive, so verdict says 'running'; after it, the runner's 'pass' stands."""
    sd = L.STATE_DIR
    L.write_state(PTW, H, rec(status='running', pid=None, started=int(time.time())))
    code = ('import sys, json; from pathlib import Path; from tangentswarm import localtests as L\n'
            'st = L.read_state(sys.argv[1], sys.argv[2], Path(sys.argv[3]))\n'
            'st["status"] = "pass"\n'
            'L._save(sys.argv[1], sys.argv[2], st, Path(sys.argv[3]))\n')
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    with L._state_lock(PTW):
        st = L.read_state(PTW, H)
        proc = subprocess.Popen([sys.executable, '-c', code, PTW, H, str(sd)], env=env)
        st['pid'] = proc.pid
        L.write_state(PTW, H, st)
        time.sleep(0.5)  # the runner is blocked on the lock, alive
        assert proc.poll() is None
        assert L._verdict(PTW, H, None, None)[0] == 'running'
    assert proc.wait(timeout=60) == 0
    assert L.verdict(PTW, H)[0] == 'pass'


class Spawn:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if self.fail:
            raise OSError('no python')
        return SimpleNamespace(pid=os.getpid())


def test_start_runs_once_per_repo_and_head():
    """Classes 1 and 5: a second start (the Ready merge after the Merging step, or a duplicate
    pass) finds the running record and starts nothing."""
    sp = Spawn()
    st = L.start(PTW, 7, H, 'feat', spawn=sp)
    assert st['status'] == 'running' and st['pid'] == os.getpid()
    assert L.start(PTW, 7, H, 'feat', spawn=sp)['pid'] == os.getpid()
    assert len(sp.calls) == 1
    assert sp.calls[0][sp.calls[0].index('--repo') + 1] == PTW
    L.start(MNV, 7, H, 'feat', spawn=sp)  # class 4: another repo, the same head and PR number
    assert len(sp.calls) == 2


def test_start_after_a_pass_starts_nothing():
    L.write_state(PTW, H, rec())
    sp = Spawn()
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'pass' and sp.calls == []


def test_a_spawn_failure_records_a_runner_error_not_running():
    """Class 3: no runner started, so no 'running' record that waits for the timeout. The
    host failed, not the PR (#752): 'error', held and tried again after setup_retry_s()."""
    st = L.start(PTW, 7, H, spawn=Spawn(fail=True))
    assert st['status'] == 'error' and 'did not start' in st['error']
    assert L.verdict(PTW, H)[0] == 'error'


# ---------------------------------------------------------------- the runner

class Group:
    def __init__(self, name, argv, cwd='.'):
        self.name, self.argv, self.cwd, self.env = name, argv, cwd, {}

    def shell(self):
        return ' '.join(self.argv)


def fake_runner(monkeypatch, tmp_path, groups, prepare=None, parallel=1):
    """parallel: the groups at once (#803). These tests describe the one-by-one rules, so 1;
    the parallel rules are in tests/test_localtests_parallel.py."""
    monkeypatch.setattr(L, 'parallel_groups', lambda: parallel)
    wt = tmp_path / 'wt'
    wt.mkdir(exist_ok=True)
    mod = SimpleNamespace(changed=lambda base, w: ['web/x.ts'], plan=lambda paths, w: (groups, ['n1']))
    monkeypatch.setattr(L, '_prepare_worktree', prepare or (lambda repo, head, branch, log: wt))
    monkeypatch.setattr(L, '_load_affected_tests', lambda w: mod)
    woke = []
    monkeypatch.setattr(L, '_wake_cascade', lambda repo, pr, status: woke.append((repo, pr, status)))
    return woke


def test_the_runner_records_pass_and_wakes_the_cascade(monkeypatch, tmp_path):
    woke = fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true']), Group('api-unit', ['false'])])
    assert L.run_once(PTW, 7, H, 'feat') == 0
    st = L.read_state(PTW, H)
    assert st['status'] == 'pass' and [g['name'] for g in st['groups']] == ['vitest']  # api-unit not in suites
    assert woke == [(PTW, 7, 'pass')]
    assert (L.repo_dir(PTW) / 'results.tsv').read_text().split('\t')[1] == PTW


def test_the_runner_records_a_red_group_as_fail(monkeypatch, tmp_path):
    woke = fake_runner(monkeypatch, tmp_path, [Group('rs', ['false']), Group('mna', ['true'])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and st['failed_group'] == 'rs' and len(st['groups']) == 1
    assert woke == [(PTW, 7, 'fail')]


def test_a_runner_error_records_fail_not_running(monkeypatch, tmp_path):
    """Class 3: a worktree that cannot be prepared ends as 'fail' with the reason."""
    def boom(repo, head, branch, log):
        raise subprocess.CalledProcessError(128, ['git', 'fetch'])
    fake_runner(monkeypatch, tmp_path, [], prepare=boom)
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and 'CalledProcessError' in st['error'] and st['current_group'] is None


def test_an_interrupted_runner_records_a_runner_error(monkeypatch, tmp_path):
    """tangentswarm #752: a runner stopped by an interrupt says nothing about the PR: 'error'."""
    def stop(repo, head, branch, log):
        raise KeyboardInterrupt
    fake_runner(monkeypatch, tmp_path, [], prepare=stop)
    with pytest.raises(KeyboardInterrupt):
        L.run_once(PTW, 7, H)
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and st['error'] == 'local test runner was interrupted'
    assert L.verdict(PTW, H)[0] == 'error'


# ---------------------------------------------------------------- tangentswarm #712: the runner venv
#
# Edge cases: 1 failure and rollback (a failed build leaves no marker, and the next try starts
# clean; a setup error records 'error', never 'pass' or a PR 'fail'); 2 stale or duplicate
# events (start() does not rerun an 'error' record before the retry time); 3 legacy state (a
# worktree .venv link that an older runner made to a worker venv is replaced); 4 concurrent
# callers (two builds of one venv digest run pip once).

import threading


def test_platform_requirements_name_what_github_installs(cfg):
    reqs = L.py_requirements(PTW)
    for pkg in ('numpy', 'pillow', 'lxml', 'requests', 'chess', 'pyyaml'):
        assert pkg in reqs
    assert any(r.startswith('playwright') for r in reqs) and '-r api/requirements.txt' in reqs
    assert L.py_requirements(MNV) == ()
    cfg('[staging_tests]\npython_requirements = { "tangentcode/minavo.app" = ["numpy", "-r req.txt"] }\n')
    assert L.py_requirements(MNV) == ('numpy', '-r req.txt')
    cfg('[staging_tests]\nsetup_retry_minutes = 7\n')
    assert L.setup_retry_s() == 7 * 60


class FakePip:
    """subprocess.run of the venv build: makes the venv dir, records each argv."""
    def __init__(self, fail_at=None, playwright=True, gate=None):
        self.calls, self.fail_at, self.playwright, self.gate = [], fail_at, playwright, gate

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if self.gate:
            self.gate.wait(10)
        if argv[1:3] == ['-m', 'venv']:
            (Path(argv[3]) / 'bin').mkdir(parents=True)
        elif 'pip' in argv and self.playwright:
            (Path(argv[argv.index('pip') - 2]).parent / 'playwright').write_text('')
        if self.fail_at and any(self.fail_at == a for a in argv):
            raise subprocess.CalledProcessError(1, argv)
        return SimpleNamespace(returncode=0)


@pytest.fixture
def wt_reqs(tmp_path, monkeypatch):
    wt = tmp_path / 'wt'
    (wt / 'api').mkdir(parents=True)
    (wt / 'api/requirements.txt').write_text('quart\n')
    monkeypatch.setattr(L, '_base_python', lambda: '/usr/bin/python3')
    monkeypatch.setattr(L, 'TEST_SLOT', tmp_path / 'no-test-slot')
    return wt


def test_the_runner_venv_is_built_once_with_the_packages(monkeypatch, wt_reqs, tmp_path):
    pip = FakePip()
    monkeypatch.setattr(L.subprocess, 'run', pip)
    reqs = ('-r api/requirements.txt', 'numpy')
    with open(tmp_path / 'log', 'w') as log:
        v = L._runner_venv(PTW, wt_reqs, reqs, log)
        assert v.parent == L.DEPS_DIR and (v / '.installed').exists()
        install = pip.calls[1]
        assert install[-3:] == ['-r', str(wt_reqs / 'api/requirements.txt'), 'numpy']
        assert pip.calls[2][-3:] == ['playwright', 'install', 'chromium']
        assert L._runner_venv(PTW, wt_reqs, reqs, log) == v and len(pip.calls) == 3  # cached
        (wt_reqs / 'api/requirements.txt').write_text('quart\nnumpy\n')  # a new list at the head
        assert L._runner_venv(PTW, wt_reqs, reqs, log) != v and len(pip.calls) == 6


def test_a_failed_venv_build_is_a_setup_error_and_the_next_try_starts_clean(monkeypatch, wt_reqs, tmp_path):
    """Edge case 1: no marker after a failed pip, and the half-built venv is removed."""
    monkeypatch.setattr(L.subprocess, 'run', FakePip(fail_at='install'))
    with open(tmp_path / 'log', 'w') as log:
        with pytest.raises(L.SetupError, match='could not be built'):
            L._runner_venv(PTW, wt_reqs, ('numpy',), log)
        built = list(L.DEPS_DIR.glob('venv-*'))
        assert built and not (built[0] / '.installed').exists()
        (built[0] / 'bin/stale').write_text('')
        pip = FakePip()
        monkeypatch.setattr(L.subprocess, 'run', pip)
        v = L._runner_venv(PTW, wt_reqs, ('numpy',), log)
        assert v == built[0] and (v / '.installed').exists() and not (v / 'bin/stale').exists()


def test_a_missing_requirements_file_is_a_setup_error(wt_reqs, tmp_path):
    with open(tmp_path / 'log', 'w') as log, pytest.raises(L.SetupError, match='not in the head'):
        L._runner_venv(PTW, wt_reqs, ('-r svc/rs/requirements.txt',), log)


def test_two_builds_of_one_venv_run_pip_once(monkeypatch, wt_reqs, tmp_path):
    """Edge case 4: the second caller waits on the lock and then finds the marker."""
    gate = threading.Event()
    pip = FakePip(gate=gate)
    monkeypatch.setattr(L.subprocess, 'run', pip)
    out = []

    def build():
        with open(tmp_path / f'log-{threading.get_ident()}', 'w') as log:
            out.append(L._runner_venv(PTW, wt_reqs, ('numpy',), log))
    ts = [threading.Thread(target=build) for _ in range(2)]
    for t in ts:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in ts:
        t.join(15)
    assert not any(t.is_alive() for t in ts)
    assert len(out) == 2 and out[0] == out[1]
    assert sum(1 for c in pip.calls if c[1:3] == ['-m', 'venv']) == 1


def test_the_venv_is_never_borrowed_from_a_worker_tree(monkeypatch, tmp_path):
    src = L.checkout(MNV)
    worker = src.parent / f'{src.name}.some-slug/.venv'
    worker.mkdir(parents=True)
    src.mkdir(parents=True, exist_ok=True)
    assert L._venv(MNV, src, tmp_path, None) is None  # no requirements, no checkout .venv
    (src / '.venv').mkdir()
    assert L._venv(MNV, src, tmp_path, None) == src / '.venv'
    got = []
    monkeypatch.setattr(L, '_runner_venv', lambda repo, wt, reqs, log: got.append(reqs) or tmp_path / 'own')
    assert L._venv(PTW, L.checkout(PTW), tmp_path, None) == tmp_path / 'own'
    assert got == [L.py_requirements(PTW)]


def test_a_configured_venv_that_is_gone_is_a_setup_error(cfg, tmp_path):
    cfg(f'[staging_tests]\nvenv = "{tmp_path / "gone"}"\n')
    with pytest.raises(L.SetupError, match='does not exist'):
        L._venv(PTW, L.checkout(PTW), tmp_path, None)


def test_a_legacy_link_to_a_worker_venv_is_replaced(tmp_path):
    """Edge case 3: an older runner linked the worktree .venv to a worker's venv."""
    link, worker, own = tmp_path / '.venv', tmp_path / 'worker-venv', tmp_path / 'own'
    worker.mkdir()
    own.mkdir()
    link.symlink_to(worker)
    L._link_venv(link, own)
    assert os.readlink(link) == str(own)
    L._link_venv(link, own)  # the same target: kept
    assert os.readlink(link) == str(own)
    L._link_venv(link, None)  # no venv now: no stale link either
    assert not link.is_symlink() and not link.exists()
    link.mkdir()
    with pytest.raises(L.SetupError, match='real directory'):
        L._link_venv(link, own)


def test_missing_modules_are_read_from_the_log():
    log = ("ModuleNotFoundError: No module named 'numpy'\n"
           "ModuleNotFoundError: No module named 'PIL.Image'\nImportError: other\n")
    assert L.missing_modules(log) == ['PIL.Image', 'numpy']  # full names (Codex on PR #725)


NUMPY_LOG = "import numpy as np\nModuleNotFoundError: No module named 'numpy'\nFAILED (errors=3)\n"


def test_a_missing_test_package_is_a_setup_error_not_a_red_pr(monkeypatch, tmp_path):
    """The issue's case: rs fails on 'No module named numpy'. The record is 'error', not 'fail'."""
    g = Group('rs', [sys.executable, '-c', f'import sys; sys.stdout.write({NUMPY_LOG!r}); sys.exit(1)'])
    woke = fake_runner(monkeypatch, tmp_path, [g, Group('mna', ['true'])])
    monkeypatch.setattr(L, '_repo_modules', lambda wt: {'svc', 'rs', 'test_frame_compare'})
    monkeypatch.setattr(L, '_importable', lambda py, names, cwd: set())
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and 'no module numpy' in st['error'] and 'rs' in st['error']
    assert L.verdict(PTW, H)[0] == 'error' and woke == [(PTW, 7, 'error')]


def test_a_missing_module_of_the_repo_is_still_a_red_pr(monkeypatch, tmp_path):
    log = "ModuleNotFoundError: No module named 'frame_tools'\n"
    g = Group('rs', [sys.executable, '-c', f'import sys; sys.stdout.write({log!r}); sys.exit(1)'])
    fake_runner(monkeypatch, tmp_path, [g])
    monkeypatch.setattr(L, '_repo_modules', lambda wt: {'svc', 'frame_tools'})
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and st['failed_group'] == 'rs'


def test_repo_modules_include_main_and_the_head(tmp_path):
    wt = tmp_path / 'repo'
    wt.mkdir()
    git = ['git', '-C', str(wt), '-c', 'user.name=t', '-c', 'user.email=t@t']
    subprocess.run(git + ['init', '-q', '-b', 'main'], check=True)
    (wt / 'gone.py').write_text('')
    (wt / 'pkg').mkdir()
    (wt / 'pkg/mod.py').write_text('')
    subprocess.run(git + ['add', '.'], check=True)
    subprocess.run(git + ['commit', '-qm', 'main'], check=True)
    subprocess.run(git + ['update-ref', 'refs/remotes/origin/main', 'HEAD'], check=True)
    subprocess.run(git + ['rm', '-q', 'gone.py'], check=True)
    subprocess.run(git + ['commit', '-qm', 'head'], check=True)
    names = L._repo_modules(wt)
    assert {'gone', 'pkg', 'mod'} <= names and 'numpy' not in names


def test_a_setup_error_while_preparing_records_error(monkeypatch, tmp_path):
    def boom(repo, head, branch, log):
        raise L.SetupError('no Python on this host')
    woke = fake_runner(monkeypatch, tmp_path, [], prepare=boom)
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and st['error'].startswith('runner setup error: ')
    assert st['current_group'] is None and woke == [(PTW, 7, 'error')]


def test_start_retries_a_setup_error_only_after_the_configured_time(cfg):
    """Edge case 2: a pass that comes again soon starts no new run; after the retry time it does."""
    cfg('[staging_tests]\nsetup_retry_minutes = 3\n')
    L.write_state(PTW, H, rec(status='error', finished=int(time.time()) - L.setup_retry_s() + 30))
    sp = Spawn()
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'error' and sp.calls == []
    L.write_state(PTW, H, rec(status='error', finished=int(time.time()) - L.setup_retry_s() - 1))
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'running' and len(sp.calls) == 1


# -- Codex on PR #725: a missing submodule is the PR's bad import; nested requirements files

def classify(monkeypatch, tmp_path, log, importable=()):
    g = Group('rs', [sys.executable, '-c', f'import sys; sys.stdout.write({log!r}); sys.exit(1)'])
    fake_runner(monkeypatch, tmp_path, [g])
    monkeypatch.setattr(L, '_repo_modules', lambda wt: {'svc'})
    probed = []
    monkeypatch.setattr(L, '_importable', lambda py, names, cwd: probed.append(list(names)) or set(importable))
    L.run_once(PTW, 7, H)
    return L.read_state(PTW, H)['status'], probed


def test_a_missing_submodule_of_an_installed_package_is_a_red_pr(monkeypatch, tmp_path):
    """P1: 'unittest.nonexistent' means unittest was found; the import of the PR is wrong."""
    status, probed = classify(monkeypatch, tmp_path, "ModuleNotFoundError: No module named 'unittest.nonexistent'\n")
    assert status == 'fail' and probed == []


def test_a_missing_name_the_test_python_can_import_is_a_red_pr(monkeypatch, tmp_path):
    status, probed = classify(monkeypatch, tmp_path, "ModuleNotFoundError: No module named 'numpy'\n",
                              importable={'numpy'})
    assert status == 'fail' and probed == [['numpy']]


def test_only_a_name_the_test_python_cannot_find_is_a_setup_error(monkeypatch, tmp_path):
    log = ("ModuleNotFoundError: No module named 'numpy'\n"
           "ModuleNotFoundError: No module named 'numpy.nothere'\n")
    status, probed = classify(monkeypatch, tmp_path, log)
    assert status == 'error' and probed == [['numpy']]


def test_importable_asks_the_given_interpreter(tmp_path):
    assert L._importable(sys.executable, ['json', 'no_such_module_712'], tmp_path) == {'json'}
    # a probe that cannot run is no setup error: every name counts as found
    assert L._importable(str(tmp_path / 'no-python'), ['numpy'], tmp_path) == {'numpy'}


def test_a_change_in_a_nested_requirements_file_builds_a_new_venv(monkeypatch, wt_reqs, tmp_path):
    """P2: -r and -c files that a requirements file includes are in the digest too."""
    api = wt_reqs / 'api'
    (api / 'requirements.txt').write_text('quart\n-r nested.txt\n--constraint=pins.txt  # pins\n-r nested.txt\n')
    (api / 'nested.txt').write_text('lxml\n-r requirements.txt\n')  # a cycle is read once
    (api / 'pins.txt').write_text('lxml==5.0\n')
    pip = FakePip()
    monkeypatch.setattr(L.subprocess, 'run', pip)
    reqs = ('-r api/requirements.txt',)
    with open(tmp_path / 'log', 'w') as log:
        v1 = L._runner_venv(PTW, wt_reqs, reqs, log)
        (api / 'nested.txt').write_text('lxml\nnumpy\n')
        v2 = L._runner_venv(PTW, wt_reqs, reqs, log)
        (api / 'pins.txt').write_text('lxml==5.1\n')
        v3 = L._runner_venv(PTW, wt_reqs, reqs, log)
        assert len({v1, v2, v3}) == 3
        assert L._runner_venv(PTW, wt_reqs, reqs, log) == v3
        (api / 'pins.txt').unlink()
        with pytest.raises(L.SetupError, match='cannot be read'):
            L._runner_venv(PTW, wt_reqs, reqs, log)


def test_requirements_lines_are_read_as_pip_reads_them():
    """Codex on PR #725: a backslash goes on with the next line; comments are removed."""
    text = '-r \\\n  nested.txt\n# -r gone.txt \\\nlxml\t# a comment\n--constraint \\\n=pins.txt\n'
    lines = L._req_lines(text)
    assert [L.REQ_INCLUDE.match(x).group(1) for x in lines if L.REQ_INCLUDE.match(x)] == ['nested.txt', 'pins.txt']
    assert 'lxml' in lines and not any('gone' in x for x in lines)


def test_a_continued_include_line_is_hashed_and_builds(monkeypatch, wt_reqs, tmp_path):
    api = wt_reqs / 'api'
    (api / 'requirements.txt').write_text('quart\n-r \\\n  nested.txt\n')
    (api / 'nested.txt').write_text('lxml\n')
    monkeypatch.setattr(L.subprocess, 'run', FakePip())
    reqs = ('-r api/requirements.txt',)
    with open(tmp_path / 'log', 'w') as log:
        v1 = L._runner_venv(PTW, wt_reqs, reqs, log)
        (api / 'nested.txt').write_text('lxml\nnumpy\n')
        assert L._runner_venv(PTW, wt_reqs, reqs, log) != v1


# ---------------------------------------------------------------- Merging priority (#738)

def fake_test_slot(tmp_path):
    """A test-slot that runs its command: the hold logic is in run_once and the env it passes."""
    L.TEST_SLOT.parent.mkdir(parents=True, exist_ok=True)
    L.TEST_SLOT.write_text('#!/bin/sh\nexec "$@"\n')
    L.TEST_SLOT.chmod(0o755)
    out = tmp_path / 'seen'
    probe = (f'echo "$TEST_SLOT_PRIORITY $TEST_SLOT_HOLD '
             f'$(test -e "$HOME/.cache/test-slot/priority-$TEST_SLOT_HOLD.want" && echo live)" >> {out}')
    return out, ['sh', '-c', probe]


def test_the_runner_keeps_one_priority_hold_across_its_groups(monkeypatch, tmp_path):
    """Every group runs with Merging priority under the same live hold; it is gone after."""
    from tangentswarm import testslot
    out, probe = fake_test_slot(tmp_path)
    fake_runner(monkeypatch, tmp_path, [Group('vitest', probe), Group('mna', probe)])
    assert L.run_once(PTW, 7, H) == 0
    rows = [line.split() for line in out.read_text().splitlines()]
    assert len(rows) == 2 and rows[0] == rows[1]
    assert rows[0][0] == 'high' and rows[0][2] == 'live'
    assert testslot.live_holds(testslot.slot_dir()) == []
    assert not list(testslot.slot_dir().glob('*priority-*'))


def test_a_failed_group_releases_the_priority_hold(monkeypatch, tmp_path):
    """Edge case 1: a group that cannot start ends the pass; the hold does not outlive it, so
    workers are not kept off the slot."""
    from tangentswarm import testslot
    fake_test_slot(tmp_path)
    fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true'], cwd='no-such-dir')])
    assert L.run_once(PTW, 7, H) == 1
    assert L.read_state(PTW, H)['status'] == 'fail'
    assert testslot.live_holds(testslot.slot_dir()) == []


def test_no_test_slot_means_no_hold(monkeypatch, tmp_path):
    from tangentswarm import testslot
    fake_runner(monkeypatch, tmp_path, [Group('vitest', ['true'])])
    assert not L.TEST_SLOT.exists()
    assert L.run_once(PTW, 7, H) == 0
    assert not testslot.slot_dir().exists() or not list(testslot.slot_dir().glob('*priority-*'))


def test_setup_runs_ask_for_staging_priority(monkeypatch, wt_reqs, tmp_path):
    """The venv build and npm ci of the runner also go through test-slot with priority."""
    from tangentswarm import testslot
    envs = []

    def run(argv, **kw):
        envs.append(kw.get('env') or {})
        return FakePip()(argv, **kw)
    monkeypatch.setattr(L.subprocess, 'run', run)
    with open(tmp_path / 'log', 'w') as log:
        L._runner_venv(PTW, wt_reqs, ('numpy',), log)
    assert envs and all(e.get(testslot.PRIORITY_ENV) == 'high' for e in envs)


# ---------------------------------------------------------------- tangentswarm #755

RPC_LOG = ('\x1b[31m\u23af\u23af\u23af Unhandled Errors \u23af\u23af\u23af\x1b[39m\n'
           'Error: [vitest-worker]: Timeout calling "onTaskUpdate"\n'
           ' \u276f Object.onTimeoutError node_modules/vitest/dist/chunks/rpc.js:53:10\n\n'
           ' Test Files  506 passed (506)\n'
           '      Tests  9905 passed | 6 skipped (9911)\n'
           '     Errors  1 error\n'
           '   Duration  862.80s\n')


@pytest.mark.parametrize('text,want', [
    (RPC_LOG, True),  # platform #1103 at cdae05cc
    (RPC_LOG.replace('\x1b[31m', ''), True),
    (RPC_LOG.replace('Errors  1 error', 'Errors  2 errors'), False),  # another error too
    (RPC_LOG + 'Error: [vitest-worker]: Timeout calling "onTaskUpdate"\n', False),
    (RPC_LOG.replace('506 passed (506)', '505 passed | 1 failed (506)'), False),
    (RPC_LOG.replace('9905 passed | 6 skipped', '9904 passed | 1 failed | 6 skipped'), False),
    (RPC_LOG.replace('"onTaskUpdate"', '"onCollected"'), False),
    (RPC_LOG.replace('     Errors  1 error\n', ''), False),  # no error count: a plain red exit
    ('', False),
])
def test_vitest_rpc_timeout_only(text, want):
    assert L.vitest_rpc_timeout_only(text) is want


def test_an_all_passed_vitest_run_with_only_the_rpc_timeout_is_a_host_error(monkeypatch, tmp_path):
    """tangentswarm #755: every test passed; the only error is the vitest worker RPC timeout.
    That is the host, not the PR: 'error' (run again after setup_retry_s()), not 'fail'."""
    g = Group('vitest', [sys.executable, '-c', f'import sys; sys.stdout.write({RPC_LOG!r}); sys.exit(1)'])
    woke = fake_runner(monkeypatch, tmp_path, [g, Group('mna', ['true'])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and st['error'].startswith('runner host error:')
    assert 'onTaskUpdate' in st['error'] and [x['name'] for x in st['groups']] == ['vitest']
    assert L.verdict(PTW, H)[0] == 'error' and woke == [(PTW, 7, 'error')]


def test_a_vitest_run_with_a_failed_test_and_the_rpc_timeout_is_still_a_fail(monkeypatch, tmp_path):
    log = RPC_LOG.replace('9905 passed | 6 skipped', '9904 passed | 1 failed | 6 skipped')
    g = Group('vitest', [sys.executable, '-c', f'import sys; sys.stdout.write({log!r}); sys.exit(1)'])
    fake_runner(monkeypatch, tmp_path, [g])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and st['error'] == 'vitest exited 1'


def test_the_rpc_timeout_rule_is_for_vitest_only(monkeypatch, tmp_path):
    g = Group('rs', [sys.executable, '-c', f'import sys; sys.stdout.write({RPC_LOG!r}); sys.exit(1)'])
    fake_runner(monkeypatch, tmp_path, [g])
    assert L.run_once(PTW, 7, H) == 1
    assert L.read_state(PTW, H)['status'] == 'fail'


def failed(finished, **kw):
    return rec(**dict({'status': 'fail', 'finished': finished, 'error': 'vitest exited 1',
                       'failed_group': 'vitest'}, **kw))


def test_start_keeps_a_failed_run_without_rerun_before():
    """start() reuses a finished failure unless the caller names a newer Staging entry."""
    L.write_state(PTW, H, failed(1000))
    sp = Spawn()
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'fail' and sp.calls == []
    assert L.start(PTW, 7, H, spawn=sp, rerun_before=1000)['status'] == 'fail'  # not older than it
    assert sp.calls == []


def test_start_reruns_a_failed_run_from_before_the_entry_once():
    """tangentswarm #755, edge cases 2 and 4: two callers with the same entry time start one
    new run; the second finds it running."""
    L.write_state(PTW, H, failed(1000))
    sp = Spawn()
    st = L.start(PTW, 7, H, spawn=sp, rerun_before=2000)
    assert st['status'] == 'running' and len(sp.calls) == 1
    assert L.start(PTW, 7, H, spawn=sp, rerun_before=2000)['status'] == 'running'
    assert len(sp.calls) == 1


def test_start_reruns_a_stale_timeout_and_not_another_repo():
    """A timeout from before the entry runs again here, as any failure (#837). Class 4: a failed
    record of another repo with the same head is not this repo's."""
    L.write_state(PTW, H, failed(1000, timed_out=True, error=f'{L.TIMEOUT_ERROR} after 30 min'))
    L.write_state(MNV, H, failed(1000, repo=MNV))
    sp = Spawn()
    assert L.start(PTW, 7, H, spawn=sp, rerun_before=500)['status'] == 'fail' and sp.calls == []
    assert L.start(PTW, 7, H, spawn=sp, rerun_before=2000)['status'] == 'running' and len(sp.calls) == 1
    assert L.read_state(MNV, H)['status'] == 'fail'


def test_a_rerun_whose_spawn_fails_records_a_runner_error():
    """Edge case 1: the new run did not start. 'error' (held, tried again), not the old 'fail'."""
    L.write_state(PTW, H, failed(1000))
    st = L.start(PTW, 7, H, spawn=Spawn(fail=True), rerun_before=2000)
    assert st['status'] == 'error' and 'did not start' in st['error']
    assert L.verdict(PTW, H)[0] == 'error'


@pytest.mark.parametrize('st,before,want', [
    (None, 2000, False),
    ({'status': 'fail', 'finished': 1000}, None, False),
    ({'status': 'fail', 'finished': 1000}, 2000, True),
    ({'status': 'fail', 'finished': 3000}, 2000, False),
    ({'status': 'fail'}, 2000, False),  # no finish time: not known to be older
    ({'status': 'fail', 'finished': 1000, 'timed_out': True}, 2000, True),  # #837
    ({'status': 'pass', 'finished': 1000}, 2000, False),
    ({'status': 'error', 'finished': 1000}, 2000, False),
])
def test_stale_fail(st, before, want):
    assert L.stale_fail(st, before) is want


# ---------------------------------------------------------------- leftover processes (#763)
#
# Edge cases: 1 failure and rollback (a group that fails or raises still has what it started
# killed; a leftover that will not die is a host error, never a pass); 2 stale events (a stale
# session from an earlier run is a host error, a session that the group started twice is the
# PR's failure); 3 legacy state (a record with no run tag kills nothing; a session left by a
# run before #763 is cleared by its TMPDIR); 4 concurrent callers (one runner at a time holds
# runner.lock; a session of another checkout's target is not touched).

DETACH = """
import os, sys, time
if os.fork():
    sys.exit(0)
os.setsid()
if os.fork():
    os._exit(0)
for fd in (0, 1, 2):
    os.close(fd)
with open(sys.argv[1] + '.tmp', 'w') as f:
    f.write(str(os.getpid()))
os.rename(sys.argv[1] + '.tmp', sys.argv[1])
time.sleep(60)
"""


def wait_dead(pid, limit=5.0):
    from tangentswarm import testslot
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not testslot.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def detach(tmp_path, name, env=None):
    """Start a detached process (double fork, setsid) and return its pid."""
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    pidfile = tmp_path / f'{name}.pid'
    subprocess.run([sys.executable, str(script), str(pidfile)], env=env, check=True)
    end = time.monotonic() + 5
    while not pidfile.exists() and time.monotonic() < end:
        time.sleep(0.02)
    return int(pidfile.read_text())


def reap(*pids):
    for pid in pids:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


@pytest.mark.parametrize('slot, exit_code, want', [(False, 0, 'pass'), (False, 3, 'fail'),
                                                  (True, 0, 'pass'), (True, 3, 'fail')])
def test_a_group_that_leaves_a_detached_child_has_it_killed(monkeypatch, tmp_path, slot,
                                                             exit_code, want):
    """A group starts a detached child and exits (pass or fail), also under a test-slot that
    kills nothing (the pre-#405 copy in ~/bin): the runner kills the child at the group's end."""
    if slot:
        fake_test_slot(tmp_path)
    script = tmp_path / 'detach.py'
    script.write_text(DETACH)
    pidfile = tmp_path / 'child.pid'
    code = (f"import subprocess, sys, time, pathlib\n"
            f"subprocess.run([sys.executable, {str(script)!r}, {str(pidfile)!r}])\n"
            f"p = pathlib.Path({str(pidfile)!r})\n"
            f"end = time.time() + 5\n"
            f"while not p.exists() and time.time() < end: time.sleep(0.02)\n"
            f"sys.exit({exit_code})\n")
    fake_runner(monkeypatch, tmp_path, [Group('mna', [sys.executable, '-c', code])])
    rc = L.run_once(PTW, 7, H)
    pid = int(pidfile.read_text())
    try:
        assert wait_dead(pid, 0.5), f'detached child {pid} outlived its group'
    finally:
        reap(pid)
    st = L.read_state(PTW, H)
    assert st['status'] == want and rc == (0 if want == 'pass' else 1)
    assert st['run_tag'] and f'ended processes left by the group: [{pid}]' in Path(st['log']).read_text()


def test_a_group_that_raises_still_has_its_children_killed(monkeypatch, tmp_path):
    """Edge case 1: the group's subprocess call raises after the child started."""
    tagged = []
    real = subprocess.run

    def run(argv, **kw):
        if argv and argv[0] == 'boom':
            tagged.append(detach(tmp_path, 'boom', env=kw['env']))
            raise OSError('lost the slot')
        return real(argv, **kw)
    monkeypatch.setattr(L.subprocess, 'run', run)
    fake_runner(monkeypatch, tmp_path, [Group('mna', ['boom'])])
    try:
        assert L.run_once(PTW, 7, H) == 1
        assert wait_dead(tagged[0], 0.5)
    finally:
        reap(*tagged)


def test_a_child_that_does_not_die_is_a_host_error(monkeypatch, tmp_path):
    """Edge case 1: the check after the kill finds a survivor: 'error', never 'pass'."""
    monkeypatch.setattr(L, 'end_run', lambda tag, **kw: ([4242], [4242]))
    woke = fake_runner(monkeypatch, tmp_path, [Group('mna', ['true']), Group('rs', ['true'])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and '[4242]' in st['error'] and len(st['groups']) == 0
    assert woke == [(PTW, 7, 'error')]


def mna_target(monkeypatch, tmp_path, name='co'):
    co = tmp_path / name
    monkeypatch.setattr(L, 'checkout', lambda repo: co)
    return co / 'tools/mna/target'


def stale_session(tmp_path, target, name='serve-avo'):
    """A driver left by an earlier run: TMPDIR in its session dir, no run tag of ours."""
    tmp = target / 'tmp/serve-home/sessions' / name / 'tmp'
    tmp.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k != L.RUN_TAG}
    env['TMPDIR'] = str(tmp)
    return detach(tmp_path, f'stale-{name}', env=env)


SERVE = ('import os, sys\n'
         'pid = int(sys.argv[1])\n'
         'try:\n'
         '    os.kill(pid, 0)\n'
         'except OSError:\n'
         '    sys.exit(0)\n'
         'print(f\'avo: mna: session "serve-avo" is already running (pid {pid}, '
         'http://localhost:5370); mna stop -s serve-avo first\')\n'
         'sys.exit(101)\n')


def test_a_stale_serve_avo_session_does_not_fail_the_next_run(monkeypatch, tmp_path):
    """The issue's test: a driver left by an earlier run holds serve-avo. The runner ends it
    before the mna group, so the group passes."""
    target = mna_target(monkeypatch, tmp_path)
    pid = stale_session(tmp_path, target)
    fake_runner(monkeypatch, tmp_path, [Group('mna', [sys.executable, '-c', SERVE, str(pid)])])
    try:
        assert L.run_once(PTW, 7, H) == 0
        assert wait_dead(pid, 0.5)
    finally:
        reap(pid)
    st = L.read_state(PTW, H)
    assert st['status'] == 'pass'
    assert f'ended leftover mna session processes [{pid}]' in Path(st['log']).read_text()


def test_a_session_of_another_checkout_is_not_touched(monkeypatch, tmp_path):
    """Edge case 4: only the test homes under this repo's CARGO_TARGET_DIR are cleared."""
    other = stale_session(tmp_path, tmp_path / 'other/tools/mna/target')
    mna_target(monkeypatch, tmp_path)
    fake_runner(monkeypatch, tmp_path, [Group('mna', ['true'])])
    try:
        assert L.run_once(PTW, 7, H) == 0
        assert not wait_dead(other, 0.2)
    finally:
        reap(other)


def test_a_stale_session_that_does_not_end_is_a_host_error(monkeypatch, tmp_path):
    """The group does not run on a host with a leftover session it cannot end."""
    mna_target(monkeypatch, tmp_path)
    monkeypatch.setattr(L, 'clear_sessions', lambda target, **kw: ([77], [77]))
    ran = tmp_path / 'ran'
    fake_runner(monkeypatch, tmp_path, [Group('mna', ['touch', str(ran)])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and '[77]' in st['error'] and not ran.exists()


def already_running(pid):
    return (f'avo: mna: session "serve-avo" is already running (pid {pid}, http://localhost:5370); '
            'mna stop -s serve-avo first')


def test_a_failure_on_a_session_older_than_the_group_is_a_host_error(monkeypatch, tmp_path):
    """Edge case 2: the group failed on a session process that started before it (here the
    test process itself): a host error, run again later, not a PR failure."""
    fake_runner(monkeypatch, tmp_path, [Group('mna', ['sh', '-c', f"echo '{already_running(os.getpid())}'; exit 101"])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'error' and 'left running by an earlier run' in st['error']


def test_a_session_the_group_started_twice_is_the_prs_failure(monkeypatch, tmp_path):
    """Edge case 2: the pid that the message names started inside the group: a red PR."""
    fake_runner(monkeypatch, tmp_path, [Group('mna', ['sh', '-c', f"echo '{already_running('$$')}' | sed \"s/[$][$]/$$/\"; exit 101"])])
    assert L.run_once(PTW, 7, H) == 1
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and st['failed_group'] == 'mna'


def test_leftover_session_reads_the_pid():
    me = os.getpid()
    text = already_running(me)
    assert L.leftover_session(text, time.time() + 60) == me  # started before the group
    assert L.leftover_session(text, 0.0) is None  # started after it
    assert L.leftover_session(text, 0.0, cleared={me}) == me  # clear_sessions found it
    assert L.leftover_session(already_running(2 ** 30), time.time() + 60) is None  # gone
    assert L.leftover_session('vitest exited 1', time.time() + 60) is None


def tagged_child(tmp_path, tag):
    env = dict(os.environ)
    env[L.RUN_TAG] = tag
    return detach(tmp_path, f'tag-{tag}', env=env)


def test_a_timed_out_run_has_its_tagged_processes_killed(cfg, monkeypatch, tmp_path):
    """On timeout the runner's process group gets TERM; a detached driver is not in it."""
    cfg('[staging_tests]\ntimeout_minutes = 3\n')
    limit = L.timeout_s()
    monkeypatch.setattr(L, '_pid_alive', lambda pid: True)
    monkeypatch.setattr(os, 'getpgid', lambda pid: (_ for _ in ()).throw(ProcessLookupError()))
    tag = new_tag('tagT')
    pid = tagged_child(tmp_path, tag)
    try:
        L.write_state(PTW, H, rec(status='running', pid=12345, started=1000, run_tag=tag))
        kind, st = L.verdict(PTW, H, now=1000 + limit + 1)
        assert kind == 'fail' and st['timed_out']
        assert wait_dead(pid, 0.5)
    finally:
        reap(pid)


def test_a_dead_runner_has_its_tagged_processes_killed(monkeypatch, tmp_path):
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    tag = new_tag('tagD')
    pid = tagged_child(tmp_path, tag)
    other = tagged_child(tmp_path, new_tag('tagOther'))  # another run's process
    try:
        L.write_state(PTW, H, rec(status='running', pid=12345, started=int(time.time()), run_tag=tag))
        assert L.verdict(PTW, H)[0] == 'error'
        assert wait_dead(pid, 0.5) and not wait_dead(other, 0.2)
    finally:
        reap(pid, other)


def test_a_legacy_record_without_a_run_tag_kills_nothing(monkeypatch):
    """Edge case 3: a record written before #763 has no run_tag."""
    called = []
    assert L.end_run(None, kill=lambda *a, **kw: called.append(a) or []) == ([], [])
    assert L.clear_sessions(None, kill=lambda *a, **kw: called.append(a) or []) == ([], [])
    assert called == []


# -- tangentswarm #795: the final tests run on the head merged onto main ----------------------

def _git(cwd, *args):
    import subprocess
    return subprocess.run(['git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def merge_repo(tmp_path):
    """A repo with main and a PR branch off its first commit; main moved on since."""
    r = tmp_path / 'r'
    r.mkdir()
    _git(r, 'init', '-q', '-b', 'main')
    (r / 'a.txt').write_text('one\n')
    _git(r, 'add', '.')
    _git(r, 'commit', '-qm', 'base')
    _git(r, 'switch', '-qc', 'pr')
    (r / 'b.txt').write_text('pr\n')
    _git(r, 'add', '.')
    _git(r, 'commit', '-qm', 'pr')
    head = _git(r, 'rev-parse', 'HEAD')
    _git(r, 'switch', '-q', 'main')
    (r / 'c.txt').write_text('main\n')
    _git(r, 'add', '.')
    _git(r, 'commit', '-qm', 'main moved')
    _git(r, 'update-ref', 'refs/remotes/origin/main', 'main')
    _git(r, 'checkout', '-q', '--detach', head)
    return r, head


def test_merge_main_tests_the_head_merged_onto_main(merge_repo, tmp_path):
    r, head = merge_repo
    with open(tmp_path / 'log', 'w') as log:
        sha = L.merge_main(r, log)
    assert sha == _git(r, 'rev-parse', 'main')
    assert (r / 'b.txt').exists() and (r / 'c.txt').exists()  # the PR's file and main's new file
    assert _git(r, 'rev-parse', 'HEAD^1') == head and _git(r, 'rev-parse', 'HEAD^2') == sha


def test_merge_main_fails_the_run_on_a_conflict_and_leaves_a_clean_tree(merge_repo, tmp_path):
    r, head = merge_repo
    _git(r, 'switch', '-q', 'main')
    (r / 'b.txt').write_text('main too\n')
    _git(r, 'add', '.')
    _git(r, 'commit', '-qm', 'main adds b')
    _git(r, 'update-ref', 'refs/remotes/origin/main', 'main')
    _git(r, 'checkout', '-q', '--detach', head)
    with open(tmp_path / 'log', 'w') as log, pytest.raises(RuntimeError, match=L.MERGE_CONFLICT):
        L.merge_main(r, log)
    assert _git(r, 'rev-parse', 'HEAD') == head and _git(r, 'status', '--porcelain') == ''


def test_a_conflict_with_main_is_the_prs_failure_not_a_host_error(monkeypatch, tmp_path):
    def conflict(repo, head, branch, log):
        raise RuntimeError(f"{L.MERGE_CONFLICT} origin/main (abcdef12): update the branch onto main")
    fake_runner(monkeypatch, tmp_path, [], prepare=conflict)
    L.run_once(PTW, 7, H)
    st = L.read_state(PTW, H)
    assert st['status'] == 'fail' and L.MERGE_CONFLICT in st['error']


def test_the_run_records_the_main_it_merged(monkeypatch, tmp_path):
    def prepare(repo, head, branch, log):
        L.MERGED_MAIN[str(tmp_path / 'wt')] = 'f' * 40
        return tmp_path / 'wt'
    fake_runner(monkeypatch, tmp_path, [], prepare=prepare)
    L.run_once(PTW, 7, H)
    assert L.read_state(PTW, H)['main'] == 'f' * 40 and not L.MERGED_MAIN


def test_the_dependencies_come_from_the_merged_tree(monkeypatch, tmp_path, merge_repo):
    """Codex on PR #797: main may change the lockfile or the requirements, so the merge comes
    before the dependencies are picked."""
    src, head = merge_repo
    _git(src, 'switch', '-q', 'main')  # the checkout itself is on main; the worktree gets the head
    wt = tmp_path / 'ci' / 'wt'
    monkeypatch.setattr(L, 'checkout', lambda repo: src)
    monkeypatch.setattr(L, 'worktree', lambda repo: wt)
    seen = {}
    monkeypatch.setattr(L, '_use_lockfile_node_modules',
                        lambda w, log: seen.setdefault('npm', (w / 'c.txt').exists()))
    monkeypatch.setattr(L, '_venv', lambda repo, s, w, log: seen.setdefault('venv', (w / 'c.txt').exists()))
    monkeypatch.setattr(L, '_link_venv', lambda link, target: None)
    with open(tmp_path / 'log', 'w') as log:
        assert L._prepare_worktree(PTW, head, 'pr', log) == wt
    assert seen == {'npm': True, 'venv': True}  # main's new file is there before the packages
    assert L.MERGED_MAIN.pop(str(wt)) == _git(src, 'rev-parse', 'main')
