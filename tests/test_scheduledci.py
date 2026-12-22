"""tangentswarm #839: the nightly and the weekly dictation run of platform main on tcode.

Self-check classes covered here (AGENTS.md):
  1 recheck state: settle() ends only a run that still runs, and ignores the record of an older run
  2 lock: one run of a job at a time; the runner takes the Merging runs' lock
  3 record the outcome: an alert that is not delivered is kept; a cut-off run is reported later
  4 keys: the two jobs keep their records of the same head apart, and apart from the PR heads
  5 duplicates: a run is reported once
  6 release: an interrupt ends the runner, and the next run can start
"""
import configparser
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tangentswarm import config, dictationci as D, localtests as L, runalerts, scheduledci as S

ROOT = Path(__file__).resolve().parent.parent
A, B = 'a' * 40, 'b' * 40


class Group:
    def __init__(self, name, argv, cwd='.', env=None):
        self.name, self.argv, self.cwd, self.env = name, argv, cwd, env or {}

    def shell(self):
        return ' '.join(self.argv)


def fake_mod(names):
    """scripts/affected-tests of platform: suites(), python(), Group and full_group."""
    return SimpleNamespace(
        python=lambda wt: 'py', Group=Group, full_group=lambda whys: Group('vitest', ['npm', 'run', 'test:run']),
        suites=lambda py: {n: ([py, n], 'auth' if n == 'auth' else '.', {'K': n}, [], []) for n in names})


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    def write(text):
        p = tmp_path / 'config-839.toml'
        p.write_text(text)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
    return write


class World:
    """A fake runner: on spawn it writes the result to the record, or keeps 'running'."""
    def __init__(self, job='nightly', result='pass', head=A, groups=(), delivered=True, **rec):
        self.job, self.result, self.sha, self.groups, self.rec = job, result, head, groups, rec
        self.delivered, self.sent, self.spawned, self.on_sleep = delivered, [], [], None

    def spawn(self, cmd, **kw):
        self.spawned.append(cmd)
        d, head = Path(cmd[cmd.index('--state-dir') + 1]), cmd[cmd.index('--head') + 1]
        # start() writes the pid after the spawn: the result comes at the first sleep, as for a real runner
        self.finish = lambda: L.write_state(S.REPO, head, dict(
            L.read_state(S.REPO, head, d), status=self.result, groups=list(self.groups), **self.rec), d)
        return SimpleNamespace(pid=os.getpid(), poll=lambda: None)

    def sleep(self, s):
        self.on_sleep() if self.on_sleep else self.finish()

    def send(self, text, key):
        self.sent.append((key, text))
        return self.delivered, 'note'

    def go(self, head=None):
        return S.Run(self.job, head=head or (lambda: (self.sha, None)), spawn=self.spawn, send=self.send,
                     sleep=self.sleep, say=lambda *a: None).run()


@pytest.fixture(autouse=True)
def no_kill(monkeypatch):
    """The fake runner's pid is the pid of this test process: never signal it."""
    monkeypatch.setattr(L.os, 'killpg', lambda *a: None)


def red(name, rc=1):
    return {'name': name, 'status': 'fail', 'exit_code': rc}


# ---------------------------------------------------------------- the run and its alerts

def test_a_pass_sends_no_alert_and_runs_again_on_the_same_head():
    w = World()
    assert w.go() == 0 and w.go() == 0  # main did not move: the next night still tests
    assert len(w.spawned) == 2 and w.sent == []
    cmd = w.spawned[0]
    assert cmd[cmd.index('--job') + 1] == 'nightly' and cmd[cmd.index('--branch') + 1] == 'main'


def test_a_failure_sends_one_alert_with_every_red_suite_the_commit_and_the_log():
    w = World(result='fail', groups=[red('vitest'), {'name': 'mna', 'status': 'pass', 'exit_code': 0}, red('rs', 2)],
              error='vitest exited 1', main=B)
    assert w.go() == 1
    (key, text), = w.sent
    assert 'nightly main check' in text and B[:8] in text and 'vitest exited 1; rs exited 2.' in text
    assert 'mna' not in text.split('Log:')[0].split(B[:8])[1] and '.log' in text
    w.result = 'pass'
    assert w.go() == 0 and len(w.sent) == 1  # class 5: the old failure is not told again


@pytest.mark.parametrize('result, error', [('error', 'runner setup error: no venv'), ('fail', L.TIMEOUT_ERROR)])
def test_a_setup_error_and_a_timeout_are_reported(result, error):
    w = World(result=result, error=error)
    assert w.go() == 1 and error in w.sent[0][1]


def test_a_main_that_cannot_be_read_is_reported():
    w = World()
    assert w.go(head=lambda: (None, 'git fetch failed')) == 1
    assert w.spawned == [] and 'did not start: git fetch failed' in w.sent[0][1]


def test_an_alert_that_is_not_delivered_is_sent_by_the_next_run_of_any_job():
    w = World(result='fail', groups=[red('rs')], delivered=False)
    assert w.go() == 1
    other = World(job='dictation', delivered=True)
    assert other.go() == 0
    assert other.sent == w.sent
    assert other.go() == 0 and len(other.sent) == 1  # delivered once


def test_an_alert_whose_send_raises_is_kept():
    def boom(text, key):
        raise OSError('no route')
    S.alert('x', 'k', send=boom, say=lambda *a: None)
    sent = []
    S.alert(send=lambda t, k: (sent.append((k, t)) or True, ''), say=lambda *a: None)
    assert sent == [('k', 'x')]


def test_the_default_channel_is_the_one_of_failed_workflow_runs(monkeypatch):
    sent = []
    monkeypatch.setattr(runalerts, 'send_notice', lambda text, key: (sent.append(key) or True, 'ok'))
    S.alert('x', 'k', say=lambda *a: None)
    assert sent == ['k']


# ---------------------------------------------------------------- interrupts, crashes, concurrency

def test_a_stop_ends_the_runner_reports_it_and_the_next_run_starts():
    w = World()

    def stop():
        raise SystemExit(143)
    w.on_sleep = stop
    with pytest.raises(SystemExit):
        w.go()
    assert L.read_state(S.REPO, A, S.state_dir('nightly'))['status'] == L.CANCELED
    assert len(w.sent) == 1 and 'interrupted (SystemExit: 143)' in w.sent[0][1]
    w.on_sleep = None
    assert w.go() == 0 and len(w.sent) == 1


def cut_off(w, at=None, **rec):
    """The state that a waiter leaves when it is killed: the marker, and the record rec."""
    d = S.state_dir(w.job)
    at = int(time.time()) if at is None else at
    L._atomic_write(d / 'waiting.json', json.dumps({'head': B, 'at': at}))
    if rec:
        L.write_state(S.REPO, B, {'repo': S.REPO, 'head': B, 'started': at, 'pr': 0, **rec}, d)


@pytest.mark.parametrize('rec, told', [
    ({'status': 'fail', 'groups': [red('mna')]}, 'mna exited 1'),  # the runner outlived its waiter
    ({'status': 'running', 'pid': 2 ** 22 + 1}, 'exited unexpectedly'),  # a reboot
    ({'status': 'running', 'pid': os.getpid()}, 'nothing waited for its result'),  # still runs: ended
    ({}, 'nothing waited for its result'),  # killed before the record was made
    ({'status': 'pass'}, None),
])
def test_a_run_whose_waiter_died_is_reported_by_the_next_run_once(rec, told):
    w = World()
    cut_off(w, **rec)
    assert w.go() == 0 and w.go() == 0
    assert [told in t for _, t in w.sent] == ([True] if told else [])
    assert (L.read_state(S.REPO, B, S.state_dir('nightly')) or {}).get('status') != 'running'


def test_the_record_of_an_older_run_of_the_head_is_not_taken_for_the_cut_off_run():
    w = World()
    cut_off(w, status='pass')
    m = S.state_dir('nightly') / 'waiting.json'
    m.write_text(json.dumps({'head': B, 'at': int(time.time()) + 100}))
    assert w.go() == 0
    assert len(w.sent) == 1 and 'nothing waited' in w.sent[0][1]


def test_a_second_run_of_a_job_is_busy_and_the_other_job_is_not():
    d = S.state_dir('nightly')
    d.mkdir(parents=True)
    with open(d / 'job.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        w = World()
        assert w.go() == S.BUSY and w.spawned == [] and w.sent == []
        assert World(job='dictation').go() == 0


def test_the_jobs_keep_their_records_of_one_head_apart():
    World().go()
    World(job='dictation', result='fail', error='x').go()
    assert (S.last('nightly')['status'], S.last('dictation')['status']) == ('pass', 'fail')
    assert L.verdict(S.REPO, A)[0] == 'missing'  # a PR with this head is not passed by it


def test_status_shows_the_last_result(capsys):
    assert S.main(['status']) == 0
    assert capsys.readouterr().out.count('no run is recorded') == len(S.JOBS)
    World(result='fail', error='rs exited 1').go()
    S.main(['status'])
    assert f'fail at {A[:8]}' in capsys.readouterr().out


# ---------------------------------------------------------------- the runner hooks in localtests

def runner(monkeypatch, tmp_path, groups):
    wt = tmp_path / 'wt'
    wt.mkdir()
    monkeypatch.setattr(L, 'parallel_groups', lambda: 1)
    monkeypatch.setattr(L, '_prepare_worktree', lambda *a: wt)
    monkeypatch.setattr(L, '_load_affected_tests', lambda w: SimpleNamespace())  # no changed() or plan()
    monkeypatch.setattr(S, 'groups', lambda job, repo, mod, wt, log: groups)
    woke = []
    monkeypatch.setattr(L, '_wake_cascade', lambda *a: woke.append(a))
    return woke


def test_a_red_suite_does_not_stop_the_others_and_wakes_no_cascade(monkeypatch, tmp_path):
    woke = runner(monkeypatch, tmp_path, [Group('rs', ['false']), Group('mna', ['true']), Group('ci', ['false'])])
    d = S.state_dir('nightly')
    assert L.run_once(S.REPO, 0, A, 'main', state_dir=d, job='nightly') == 1
    st = L.read_state(S.REPO, A, d)
    assert [(g['name'], g['status']) for g in st['groups']] == [('rs', 'fail'), ('mna', 'pass'), ('ci', 'fail')]
    assert st['status'] == 'fail' and woke == []
    assert 'rs exited 1; ci exited 1.' in S.failure('nightly', st)


def test_a_scheduled_run_waits_for_the_lock_of_the_merging_runs(monkeypatch, tmp_path):
    seen = []

    class Mod:
        def __init__(self, wt):
            with open(L.STATE_DIR / 'runner.lock') as f, pytest.raises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(1)
    runner(monkeypatch, tmp_path, [Group('rs', ['true'])])
    monkeypatch.setattr(L, '_load_affected_tests', Mod)
    assert L.run_once(S.REPO, 0, A, 'main', state_dir=S.state_dir('nightly'), job='nightly') == 0 and seen


def test_the_limit_of_a_job_is_its_own_and_reaches_test_slot(cfg, monkeypatch, tmp_path):
    cfg('[staging_tests]\ntimeout_minutes = 1\n[scheduled_ci]\nnightly_minutes = 7\n')
    assert S.limit_s('nightly') == 7 * 60 and S.limit_s('dictation') == S.DEFAULT_MINUTES['dictation'] * 60
    d, now = S.state_dir('nightly'), int(time.time())
    st = {'repo': S.REPO, 'head': A, 'status': 'running', 'pid': os.getpid(), 'started': now - 5 * 60, 'pr': 0}
    L.write_state(S.REPO, A, dict(st, limit_s=S.limit_s('nightly')), d)
    assert L.verdict(S.REPO, A, d)[0] == 'running'
    assert L.verdict(S.REPO, A, d, now=now + 3 * 60)[0] == 'fail'
    L.write_state(S.REPO, B, dict(st, head=B))  # a Merging run keeps timeout_minutes
    assert L.verdict(S.REPO, B)[0] == 'fail'

    out = tmp_path / 'max'
    runner(monkeypatch, tmp_path, [Group('rs', ['sh', '-c', f'echo $TEST_SLOT_MAX_SECONDS > {out}'])])
    L.write_state(S.REPO, A, dict(st, limit_s=420), d)
    assert L.run_once(S.REPO, 0, A, 'main', state_dir=d, job='nightly') == 0
    assert out.read_text().strip() == '420'


# ---------------------------------------------------------------- what the jobs run

NAMES = ('api', 'api-ts', 'mna', 'mna-app', 'mna-diagram', 'rs', 'ptw-ref', 'ci', 'auth', 'api-docs')


def test_the_nightly_run_has_every_configured_suite_and_the_extra_steps(tmp_path):
    gs = S.nightly_groups(S.REPO, fake_mod(NAMES), tmp_path)
    names = [g.name for g in gs]
    assert set(names) == set(L.suites(S.REPO)) | {'mna-release', 'front-door'} and len(names) == len(set(names))
    by = {g.name: g for g in gs}
    assert by['mna'].argv == ['py', 'mna'] and by['mna'].env == {'K': 'mna'}
    assert by['api-docs'].argv == ['npm', 'run', 'api-docs']
    assert by['rs'].argv[-2:] == ['py', 'rs'] and by['ptw-ref'].argv[-2:] == ['py', 'ptw-ref']
    assert by['mna-release'].cwd == 'tools/mna'


def test_a_configured_suite_that_main_lost_is_an_error_not_a_gap(tmp_path):
    with pytest.raises(L.SetupError, match='mna-app'):
        S.nightly_groups(S.REPO, fake_mod([n for n in NAMES if n != 'mna-app']), tmp_path)


def bash(script, *argv, **kw):
    return subprocess.run(['bash', '-c', script, *argv], capture_output=True, text=True, timeout=60, **kw)


@pytest.mark.parametrize('cmd, rc', [
    ('echo "OK"', 0), ('echo "OK (skipped=3)"', 1), ('echo "test_skipped ... ok"', 0), ('exit 5', 5),
    ('echo "FAILED (failures=1, skipped=3)"; exit 4', 4)])
def test_a_skipped_test_fails_the_suite(cmd, rc):
    assert bash(S.NO_SKIP, 'no-skip', 'sh', '-c', cmd).returncode == rc


def test_the_render_tests_get_dist_gs_and_it_is_removed(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    npm = tmp_path / 'bin' / 'npm'
    npm.parent.mkdir()
    npm.write_text('#!/bin/sh\n[ "$*" = "run build-gs" ] && mkdir -p dist/gs && touch dist/gs/x\n')
    npm.chmod(0o755)
    (tmp_path / 'svc/rs').mkdir(parents=True)
    env = dict(os.environ, PATH=f'{npm.parent}:{os.environ["PATH"]}')
    r = bash(S.BUILD_GS, S.NO_SKIP, 'sh', '-c', 'test -e ../../dist/gs/x && echo ran', cwd=tmp_path / 'svc/rs', env=env)
    assert r.returncode == 0 and 'ran' in r.stdout and not (tmp_path / 'dist/gs').exists()
    npm.write_text('#!/bin/sh\nexit 3\n')
    r = bash(S.BUILD_GS, S.NO_SKIP, 'sh', '-c', 'echo ran', cwd=tmp_path / 'svc/rs', env=env)
    assert r.returncode == 1 and 'ran' not in r.stdout


def test_the_front_door_starts_from_a_production_install_of_the_tested_commit(tmp_path):
    top, temp = tmp_path / 'top', tmp_path / 'tmp'
    temp.mkdir()
    for d in ('scripts', 'api/ts', 'bin'):
        (top / d).mkdir(parents=True)
    (top / 'api/ts/x').write_text('')
    (top / 'scripts/nvm-node').write_text('#!/bin/sh\necho "nvm-node $*"; cat api/ts/npm.log npm.log; exit ${RC:-0}\n')
    (top / 'bin/npm').write_text('#!/bin/sh\necho "npm $*" >> npm.log\n')
    for f in ('scripts/nvm-node', 'bin/npm'):
        (top / f).chmod(0o755)
    git = ['git', '-C', str(top), '-c', 'user.name=t', '-c', 'user.email=t@example.com']
    for a in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'x']):
        subprocess.run([*git, *a], check=True)
    env = dict(os.environ, PATH=f'{top}/bin:{os.environ["PATH"]}', TMPDIR=str(temp))
    for rc in (0, 1):
        r = bash(S.FRONT_DOOR, cwd=top, env=dict(env, RC=str(rc)))
        assert r.returncode == rc and 'nvm-node --test api/ts/test/scene-parity' in r.stdout
        assert r.stdout.count('npm ci --omit=dev') == 2
        assert list(temp.iterdir()) == [] and not (top / 'npm.log').exists()  # nothing stays, the tree is untouched


def test_the_dictation_group_names_real_options_and_its_own_venvs(monkeypatch, tmp_path):
    built = []
    monkeypatch.setattr(L, '_runner_venv', lambda repo, wt, reqs, log: built.append(reqs) or tmp_path / reqs[0])
    g, = S.groups('dictation', S.REPO, fake_mod(NAMES), tmp_path, None)
    assert built == [S.PIPER_REQS, S.STT_REQS]
    r = subprocess.run([*g.argv, '--help'], capture_output=True, text=True, timeout=60)  # also: runs with -I
    assert r.returncode == 0, r.stderr
    assert all(a in r.stdout for a in g.argv if a.startswith('--'))


# ---------------------------------------------------------------- the dictation script

@pytest.fixture
def drive(tmp_path, monkeypatch):
    """A fake platform tree: cargo, the STT service and the drive; no network."""
    top = tmp_path / 'top'
    for d in ('tools/mna/drives', 'svc/stt', 'bin'):
        (top / d).mkdir(parents=True)
    (top / 'bin/cargo').write_text('#!/bin/sh\nexit ${CARGO_RC:-0}\n')
    (top / 'bin/cargo').chmod(0o755)
    (top / 'svc/stt/stt_service.py').write_text(
        'import os, sys, time\nopen("stt.pid", "w").write(str(os.getpid()))\nprint("stt here", flush=True)\n'
        'sys.exit(3) if os.environ.get("STT_DIES") else time.sleep(60)\n')
    (top / D.DRIVE).write_text(
        'import json, os, sys\njson.dump({k: os.environ.get(k) for k in ("STT_URL", "PIPER_BIN", "PIPER_MODEL", '
        '"MNA", "MNA_HOME")}, open("env.json", "w"))\nsys.exit(int(os.environ.get("DRIVE_RC", 0)))\n')
    monkeypatch.chdir(top)
    monkeypatch.setenv('PATH', f'{top}/bin:{os.environ["PATH"]}')
    monkeypatch.setenv('CARGO_TARGET_DIR', '/t')
    monkeypatch.setattr(D, 'fetch', lambda url, path: None)
    monkeypatch.setattr(D, 'healthy', lambda url: (top / 'stt.pid').exists() and not os.environ.get('STT_DIES'))
    monkeypatch.setattr(D.wait_stt, '__defaults__', (30, D.healthy, lambda s: time.sleep(0.05), time.monotonic))
    old = signal.getsignal(signal.SIGTERM)
    args = ['--piper', '/p', '--stt-python', sys.executable, '--models', str(tmp_path / 'm'), '--home', str(tmp_path / 'h')]
    yield SimpleNamespace(top=top, home=tmp_path / 'h', go=lambda: D.main(args))
    signal.signal(signal.SIGTERM, old)


def stt_gone(top):
    with pytest.raises(ProcessLookupError):
        os.kill(int((top / 'stt.pid').read_text()), 0)


def test_the_drive_gets_its_own_stt_service_which_ends_with_it(drive):
    (drive.home / 'runs').mkdir(parents=True)
    assert drive.go() == 0
    env = json.loads((drive.top / 'env.json').read_text())
    assert env['STT_URL'].startswith('http://127.0.0.1:') and not env['STT_URL'].endswith(':5017')
    assert env['MNA'] == '/t/release/mna' and env['MNA_HOME'] == str(drive.home) and env['PIPER_BIN'] == '/p'
    assert not (drive.home / 'runs').exists()  # the old evidence is gone
    stt_gone(drive.top)


@pytest.mark.parametrize('var, text', [('DRIVE_RC', 'the drive exited 1'), ('STT_DIES', 'the STT service exited 3')])
def test_a_red_drive_or_a_dead_stt_service_fails_and_shows_the_stt_log(drive, monkeypatch, capfd, var, text):
    monkeypatch.setenv(var, '1')
    assert drive.go() == 1
    out = capfd.readouterr().out
    assert text in out and 'stt here' in out
    stt_gone(drive.top)


def test_a_failed_build_starts_nothing(drive, monkeypatch):
    monkeypatch.setenv('CARGO_RC', '101')
    assert drive.go() == 1 and not (drive.top / 'stt.pid').exists()


def test_a_download_that_fails_halfway_leaves_no_voice(tmp_path):
    class Resp:
        def __init__(self, *parts):
            self.parts = list(parts)
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None

        def read(self, n=-1):
            x = self.parts.pop(0) if self.parts else b''
            if isinstance(x, Exception):
                raise x
            return x
    p = tmp_path / 'm' / 'voice'
    with pytest.raises(OSError):
        D.fetch('u', p, urlopen=lambda *a, **k: Resp(b'half', OSError('reset')))
    assert list(p.parent.iterdir()) == []
    D.fetch('u', p, urlopen=lambda *a, **k: Resp(b'whole'))
    assert p.read_bytes() == b'whole'
    D.fetch('u', p, urlopen=None)  # kept: no second download


# ---------------------------------------------------------------- the units

@pytest.mark.parametrize('name, job', [('swarm-nightly-main', 'nightly'), ('swarm-weekly-dictation', 'dictation')])
def test_the_units_start_the_job_on_their_schedule(name, job):
    def read(kind):
        c = configparser.ConfigParser(strict=False, interpolation=None)
        c.optionxform = str
        c.read(ROOT / 'deploy' / f'{name}.{kind}')
        return c
    svc, timer = read('service'), read('timer')
    assert shlex.split(svc['Service']['ExecStart'])[-4:] == ['-m', 'tangentswarm.scheduledci', 'run', job]
    assert svc['Service']['Type'] == 'oneshot' and svc['Service']['TimeoutStartSec'] == 'infinity'
    assert '%h/.cargo/bin' in (ROOT / 'deploy' / f'{name}.service').read_text()
    when = timer['Timer']['OnCalendar']
    assert when.startswith('Mon ') == (job == 'dictation') and when.endswith('America/New_York')
    assert timer['Timer']['Persistent'] == 'true' and timer['Install']['WantedBy'] == 'timers.target'
