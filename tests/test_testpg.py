"""tangentswarm #838: the auth suites on SQLite and on a throwaway Postgres server.

Edge cases (AGENTS.md classes):
  1 failure and rollback (3, 6): a server that does not start or dies is 'error', never a PR failure
    or a pass; the cluster is removed on every path; a failed npm install leaves no marker.
  2 stale state (1): the readiness check trusts only the server's own pid file.
  3 legacy state: the cluster of a killed run is removed by the next start; a real node_modules
    directory is never replaced.
  4 concurrent callers (2): two starts at once keep both clusters.
  Keys by repo (4): only tangentcode/platform gets the Postgres group.
"""
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from tangentswarm import localtests as L, suiteprogress, testpg
from test_localtests_parallel import Group, runner

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
H = 'cafebabe' * 5
SCRIPT = str(Path(testpg.__file__).resolve())

INITDB = '''#!{py}
import os, sys
d = sys.argv[sys.argv.index('-D') + 1]
os.mkdir(d)
sys.exit({rc})
'''
# A server that writes postmaster.pid as Postgres does. {mode}: ok, refuse (exits at once), or
# dies (exits when the file "die" is in the root of the clusters).
POSTGRES = '''#!{py}
import os, signal, sys, time
d = sys.argv[sys.argv.index('-D') + 1]
if '{mode}' == 'refuse':
    print('FATAL: no start'); sys.exit(1)
for s in (signal.SIGINT, signal.SIGQUIT):
    signal.signal(s, lambda *a: os._exit(0))
open(d + '/postmaster.pid', 'w').write('\\n'.join([str(os.getpid()), d, '0', '1', '', '', '', 'ready   ']) + '\\n')
while not os.path.exists(d + '/../../die'):
    time.sleep(0.02)
sys.exit(3)
'''


def fake_bin(tmp_path, mode='ok', initdb_rc=0):
    b = tmp_path / 'pgbin'
    b.mkdir(exist_ok=True)
    for name, text in (('initdb', INITDB.format(py=sys.executable, rc=initdb_rc)),
                       ('postgres', POSTGRES.format(py=sys.executable, mode=mode))):
        (b / name).write_text(text)
        (b / name).chmod(0o755)
    return b


def argv(b, root, *cmd):
    return [sys.executable, '-I', SCRIPT, '--bin', str(b), '--root', str(root), '--env', 'DB_URL', '--', *cmd]


def pg(b, root, code):
    return subprocess.run(argv(b, root, sys.executable, '-c', code), capture_output=True, text=True, timeout=60)


def clusters(root):
    return sorted(p.name for p in root.glob('pg-*'))


def until(check, limit=20):
    end = time.monotonic() + limit
    while not check():
        assert time.monotonic() < end, 'timed out'
        time.sleep(0.02)


def alive(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    except OSError:
        return False


# -- testpg.py --------------------------------------------------------------------------------

@pytest.mark.parametrize('rc', [0, 5])
def test_the_command_gets_the_url_and_its_status_comes_back(tmp_path, rc):
    root = tmp_path / 'root'
    r = pg(fake_bin(tmp_path), root, f'import os, sys; print(os.environ["DB_URL"]); sys.exit({rc})')
    assert r.returncode == rc
    assert 'postgres://postgres:' in r.stdout and '@127.0.0.1:' in r.stdout
    assert testpg.SETUP_MARK not in r.stdout and clusters(root) == []


@pytest.mark.parametrize('kw,why', [({'mode': 'refuse'}, 'no start'), ({'initdb_rc': 4}, 'initdb exited 4')])
def test_a_server_that_does_not_start_is_a_setup_error(tmp_path, kw, why):
    root = tmp_path / 'root'
    r = pg(fake_bin(tmp_path, **kw), root, 'print("RAN")')
    assert r.returncode == testpg.SETUP_EXIT and why in r.stdout
    assert testpg.SETUP_MARK in r.stdout and 'RAN' not in r.stdout and clusters(root) == []


def test_missing_programs_are_a_setup_error(tmp_path):
    r = pg(tmp_path / 'none', tmp_path / 'root', 'pass')
    assert r.returncode == testpg.SETUP_EXIT and 'has no initdb, postgres' in r.stdout


def test_a_server_that_dies_during_the_tests_is_a_setup_error(tmp_path):
    root = tmp_path / 'root'
    r = pg(fake_bin(tmp_path), root,
           f'import sys, time; open({str(root / "die")!r}, "w"); time.sleep(1); sys.exit(1)')
    assert r.returncode == testpg.SETUP_EXIT and 'exited 3 during the tests' in r.stdout
    assert clusters(root) == []


def started(tmp_path, root):
    """testpg.py with a command that waits. Returns (process, the pids of the server and the command)."""
    b = fake_bin(tmp_path)
    flag = tmp_path / 'cmd.pid'
    code = (f'import os, time; open({str(flag)!r} + ".t", "w").write(str(os.getpid())); '
            f'os.rename({str(flag)!r} + ".t", {str(flag)!r}); time.sleep(60)')
    p = subprocess.Popen(argv(b, root, sys.executable, '-c', code), stdout=subprocess.DEVNULL)
    until(flag.exists)
    server = int(next(root.glob('pg-*/data/postmaster.pid')).read_text().split()[0])
    return p, [server, int(flag.read_text())]


def test_a_signal_stops_the_server_and_removes_the_cluster(tmp_path):
    root = tmp_path / 'root'
    p, pids = started(tmp_path, root)
    p.send_signal(signal.SIGTERM)
    assert p.wait(30) == 128 + signal.SIGTERM
    assert not any(alive(x) for x in pids) and clusters(root) == []


def test_after_a_kill_nothing_runs_and_the_next_start_cleans_up(tmp_path):
    root = tmp_path / 'root'
    p, pids = started(tmp_path, root)
    p.kill()
    p.wait(30)
    until(lambda: not any(alive(x) for x in pids))
    old = clusters(root)
    assert len(old) == 1  # nobody could remove it
    assert pg(tmp_path / 'pgbin', root, 'pass').returncode == 0
    assert clusters(root) == []


def test_a_cluster_in_use_is_never_removed(tmp_path):
    root = tmp_path / 'root'
    with testpg.cluster_dir(root) as (one, _):
        with testpg.cluster_dir(root) as (two, _):
            assert one.is_dir() and two.is_dir() and one != two
        assert one.is_dir() and not two.exists()
    assert not one.exists()


def test_the_server_holds_the_lock_of_its_cluster(tmp_path):
    """A killed testpg.py: until its server is gone too, the cluster is in use."""
    root = tmp_path / 'root'
    p, pids = started(tmp_path, root)
    old = next(root.glob('pg-*'))
    try:
        held = [os.path.realpath(f) for f in Path(f'/proc/{pids[0]}/fd').iterdir()]
        assert os.path.realpath(old / 'lock') in held
        assert pg(tmp_path / 'pgbin', root, 'pass').returncode == 0  # another start sweeps
        assert old.is_dir()
    finally:
        p.terminate()
        p.wait(30)


def test_ready_trusts_only_the_own_pid(tmp_path):
    f = tmp_path / 'postmaster.pid'
    assert not testpg.ready(tmp_path, 7)
    f.write_text('\n'.join(['7', 'd', '0', '1', '', '', '', 'starting']))
    assert not testpg.ready(tmp_path, 7)
    f.write_text('\n'.join(['7', 'd', '0', '1', '', '', '', 'ready   ']))
    assert testpg.ready(tmp_path, 7) and not testpg.ready(tmp_path, 8)


@pytest.mark.skipif(bool(testpg.missing(testpg.DEFAULT_BIN)), reason='no Postgres 17 server programs here')
def test_a_real_postgres_17_server(tmp_path):
    psql = Path(testpg.DEFAULT_BIN) / 'psql'
    r = subprocess.run(argv(testpg.DEFAULT_BIN, tmp_path / 'root', 'sh', '-c',
                            f'{psql} "$DB_URL" -Atc "create schema a; show server_version"'),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines()[-1].startswith(f'{testpg.MAJOR}.') and clusters(tmp_path / 'root') == []


# -- the groups of the runner -----------------------------------------------------------------

def test_platform_auth_runs_on_both_backends(cfg):
    # cfg() replaces the whole config, so it must name every setting that this test needs (#880)
    cfg('[staging_tests]\npostgres_bin = "/x/pg/bin"\n'
        f'suites = {{ "{PTW}" = ["ci", "auth", "auth-postgres"] }}\n'
        f'postgres_groups = {{ "{PTW}" = {{ auth = ["auth-postgres", "AUTH_TEST_DB"] }} }}\n')
    g = Group('auth', ['npm', 'test'], 'auth')
    out = L.add_postgres_groups(PTW, [Group('ci', ['x']), g, Group('mcp', ['y'])])
    assert [x.name for x in out] == ['ci', 'auth', 'auth-postgres', 'mcp']
    lite, post = out[1:3]
    assert lite.argv == ['npm', 'test'] and lite.env == {'AUTH_TEST_DB': ''}
    assert post.argv[-3:] == ['--', 'npm', 'test'] and post.cwd == 'auth' and post.env == {}
    assert post.argv[post.argv.index('--bin') + 1] == '/x/pg/bin'
    assert post.argv[post.argv.index('--env') + 1] == 'AUTH_TEST_DB'
    assert g.env == {} and g.argv == ['npm', 'test']  # the repo's own group is not changed
    run, skipped = L.pick_groups(PTW, out)
    assert [x.name for x in run] == ['ci', 'auth', 'auth-postgres'] and skipped == ['mcp']


def test_no_postgres_group_for_other_repos_or_when_the_repo_makes_it():
    g = [Group('auth', ['npm', 'test'], 'auth')]
    assert L.add_postgres_groups(TS, g) == g
    own = g + [Group('auth-postgres', ['make', 'pg'], 'auth')]
    assert L.add_postgres_groups(PTW, own) == own
    assert L.add_postgres_groups(PTW, [Group('rs', ['x'])])[0].name == 'rs'


def auth_run(monkeypatch, tmp_path, code, **kw):
    """run_once with the auth group of the platform repo and a fake Postgres."""
    b = fake_bin(tmp_path, **kw)
    wt = runner(monkeypatch, tmp_path, [Group('auth', [sys.executable, '-c', code], 'auth')])
    (wt / 'auth').mkdir()
    monkeypatch.setattr(L, 'postgres_bin', lambda: b)
    monkeypatch.setattr(L, '_use_unlocked', lambda *a: None)
    monkeypatch.setenv('AUTH_TEST_DB', 'postgres://live/never')
    rc = L.run_once(PTW, 7, H)
    return rc, L.read_state(PTW, H)


SAY = 'import os; open("out." + (os.environ["AUTH_TEST_DB"][:11] or "sqlite").strip(":/"), "w")'


def test_a_run_passes_both_backends(monkeypatch, tmp_path):
    rc, st = auth_run(monkeypatch, tmp_path, SAY)
    assert rc == 0 and st['status'] == 'pass'
    assert {g['name']: g['status'] for g in st['groups']} == {'auth': 'pass', 'auth-postgres': 'pass'}
    # SQLite is really SQLite, also when the runner's own environment names a server
    assert sorted(p.name for p in (tmp_path / 'wt/auth').glob('out.*')) == ['out.postgres', 'out.sqlite']


def test_a_test_that_fails_only_on_postgres_fails_the_pr(monkeypatch, tmp_path):
    rc, st = auth_run(monkeypatch, tmp_path, 'import os, sys; sys.exit(bool(os.environ["AUTH_TEST_DB"]))')
    assert rc == 1 and st['status'] == 'fail' and st['failed_group'] == 'auth-postgres'


def test_a_server_that_does_not_start_is_not_the_prs_failure(monkeypatch, tmp_path):
    rc, st = auth_run(monkeypatch, tmp_path, 'pass', mode='refuse')
    assert rc == 1 and st['status'] == 'error' and 'test Postgres server failed' in st['error']
    assert suiteprogress.find(st['suites'], 'auth-postgres')['status'] == suiteprogress.ERROR


def test_the_exit_status_alone_is_a_test_failure(monkeypatch, tmp_path):
    code = f'import os, sys; sys.exit({testpg.SETUP_EXIT} if os.environ["AUTH_TEST_DB"] else 0)'
    _rc, st = auth_run(monkeypatch, tmp_path, code)
    assert st['status'] == 'fail' and st['failed_group'] == 'auth-postgres'


# -- npm packages of a package without a lockfile -----------------------------------------------

@pytest.fixture
def npm(tmp_path, monkeypatch):
    """Fake node and npm on PATH. npm install logs its call, and fails while tmp_path/broken exists."""
    b = tmp_path / 'npmbin'
    b.mkdir()
    (b / 'node').write_text(f'#!/bin/sh\ncat {tmp_path}/node-version\n')
    (b / 'npm').write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/npm.log\nmkdir -p node_modules\n'
                           f'test ! -e {tmp_path}/broken\n')
    for f in b.iterdir():
        f.chmod(0o755)
    (tmp_path / 'node-version').write_text('v20.1.0\n')
    monkeypatch.setenv('PATH', f'{b}:{os.environ["PATH"]}')
    pkg = tmp_path / 'wt/auth'
    pkg.mkdir(parents=True)
    (pkg / 'package.json').write_text('{}')
    return lambda: (tmp_path / 'npm.log').read_text().splitlines() if (tmp_path / 'npm.log').exists() else []


def use(tmp_path, *groups):
    L._use_unlocked(tmp_path / 'wt', groups, io.open(os.devnull, 'w'))
    return tmp_path / 'wt/auth/node_modules'


AUTH = Group('auth', ['npm', 'test'], 'auth')


def test_npm_install_runs_once_per_package_json_and_node(tmp_path, npm):
    assert not use(tmp_path, Group('rs', ['x'])).exists() and npm() == []  # no auth group: no install
    first = use(tmp_path, AUTH).resolve()
    assert use(tmp_path, AUTH).resolve() == first and len(npm()) == 1
    (tmp_path / 'wt/auth/package.json').write_text('{"a": 1}')
    second = use(tmp_path, AUTH).resolve()
    (tmp_path / 'node-version').write_text('v26.0.0\n')
    third = use(tmp_path, AUTH).resolve()
    assert len({first, second, third}) == 3 and len(npm()) == 3


def test_a_failed_npm_install_is_a_setup_error_and_is_tried_again(tmp_path, npm):
    (tmp_path / 'broken').touch()
    with pytest.raises(L.SetupError, match='npm packages of auth'):
        use(tmp_path, AUTH)
    assert not (tmp_path / 'wt/auth/node_modules').exists()
    (tmp_path / 'broken').unlink()
    assert use(tmp_path, AUTH).is_dir() and len(npm()) == 2


def test_a_tracked_lockfile_gets_npm_ci(tmp_path, npm):
    (tmp_path / 'wt/auth/package-lock.json').write_text('{}')
    use(tmp_path, AUTH)
    assert npm() == ['ci --no-audit --no-fund']


def test_a_real_node_modules_directory_is_not_replaced(tmp_path, npm):
    nm = tmp_path / 'wt/auth/node_modules'
    nm.mkdir()
    with pytest.raises(RuntimeError, match='real directory'):
        use(tmp_path, AUTH)
    assert nm.is_dir() and not nm.is_symlink()
