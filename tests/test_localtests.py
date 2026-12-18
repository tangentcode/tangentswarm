"""PR #677: the per-repo switch between local and GitHub Staging tests (tangentswarm/localtests.py).

Self-check classes covered here (AGENTS.md):
  1 recheck state: verdict() and start() check the record under the state lock
    (test_verdict_does_not_overwrite_a_runner_that_finishes, test_start_*)
  2 lock the read-modify-write: set_override (test_two_writers_keep_both_switches)
  3 record the outcome: a spawn or runner failure leaves 'fail', never 'running' or 'pass'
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
    assert L.suites(PTW) == L.DEFAULT_SUITES[PTW]
    assert L.suites(TS) is None
    groups = [SimpleNamespace(name=n) for n in ('vitest', 'api-unit')]
    run, skipped = L.pick_groups(MNV, groups)
    assert [g.name for g in run] == ['vitest'] and skipped == ['api-unit']
    assert L.pick_groups(TS, groups)[1] == []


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


def test_a_dead_runner_is_a_failure(monkeypatch):
    L.write_state(PTW, H, rec(status='running', pid=99999999, started=1000))
    monkeypatch.setattr(L, '_pid_alive', lambda pid: False)
    kind, st = L.verdict(PTW, H, now=1010)
    assert kind == 'fail' and 'exited unexpectedly' in st['error']
    assert L.read_state(PTW, H)['status'] == 'fail'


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
    """Classes 1 and 5: a second start (the Ready merge after the Staging step, or a duplicate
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


def test_a_spawn_failure_records_fail_not_running():
    """Class 3: no runner started, so no 'running' record that waits for the timeout."""
    st = L.start(PTW, 7, H, spawn=Spawn(fail=True))
    assert st['status'] == 'fail' and 'did not start' in st['error']
    assert L.verdict(PTW, H)[0] == 'fail'


# ---------------------------------------------------------------- the runner

class Group:
    def __init__(self, name, argv, cwd='.'):
        self.name, self.argv, self.cwd, self.env = name, argv, cwd, {}

    def shell(self):
        return ' '.join(self.argv)


def fake_runner(monkeypatch, tmp_path, groups, prepare=None):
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
