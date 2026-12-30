"""tangentswarm #530: no test may write the live swarm state (tests/liveguard.py).

A test called monkeypatch.undo(), which undid the conftest isolation too, and then wrote its
fake board (ISSUEITEM, platform#412, title "t", Backlog) into the live board snapshot. The web
board showed it as a phantom card. These tests check the guard, run the tests that leaked in a
child pytest with a scratch home as the "real" one, and check that nothing lands there."""
import ast
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import innerpytest
import liveguard

TESTS = Path(__file__).resolve().parent
CHECKOUT = TESTS.parent
NESTED_WAIT = 600  # s for a child pytest run: generous, so a loaded box never fails it


@pytest.fixture
def fake_home(tmp_path):
    """The guard with tmp_path/home as the real home (tmp_path/home/ok allowed), restored after.
    The refusals made here are dropped, so the conftest check does not fail this test."""
    saved = (liveguard.HOME[0], list(liveguard.ALLOW), list(liveguard.ALLOW_FILES))
    mark = len(liveguard.REFUSED)
    home = tmp_path / 'home'
    (home / '.cache').mkdir(parents=True)
    (home / 'ok').mkdir()
    liveguard.install(str(home), [str(home / 'ok')], allow_files=[str(home / 'watch')])
    try:
        yield home
    finally:
        del liveguard.REFUSED[mark:]
        liveguard.HOME[0], liveguard.ALLOW[:], liveguard.ALLOW_FILES[:] = saved[0], saved[1], saved[2]


def refused_since(mark):
    return [(ev, p) for _, ev, p in liveguard.REFUSED[mark:]]


def test_a_write_under_the_real_home_is_refused_and_recorded(fake_home):
    mark = len(liveguard.REFUSED)
    snap = fake_home / '.cache' / 'swarm-board-snapshot.json'
    with pytest.raises(PermissionError, match='#530'):
        snap.write_text('{"items": ["ISSUEITEM"]}')
    assert not snap.exists()
    with pytest.raises(PermissionError):
        os.open(str(fake_home / '.cache' / 'x.lock'), os.O_WRONLY | os.O_CREAT)
    with pytest.raises(PermissionError):
        sqlite3.connect(str(fake_home / '.cache' / 'events.sqlite'))
    with pytest.raises(PermissionError):
        (fake_home / '.local' / 'state').mkdir(parents=True)
    assert [ev for ev, _ in refused_since(mark)] == ['open', 'open', 'sqlite3.connect', 'os.mkdir']


def test_a_rename_into_the_real_home_is_refused(fake_home, tmp_path):
    """boardcache._write: a temp file renamed over the snapshot (os.replace)."""
    mark = len(liveguard.REFUSED)
    src = tmp_path / 'snap.tmp'
    src.write_text('{}')
    with pytest.raises(PermissionError):
        os.replace(src, fake_home / '.cache' / 'swarm-board-snapshot.json')
    with pytest.raises(PermissionError):
        os.remove(fake_home / '.cache')
    assert [ev for ev, _ in refused_since(mark)] == ['os.rename', 'os.remove']


def test_reads_and_allowed_paths_pass(fake_home, tmp_path):
    """A read, an existing dir, a read-only DB, the allowed dir and the watch file pass."""
    mark = len(liveguard.REFUSED)
    (fake_home / '.cache').mkdir(exist_ok=True)              # there already: nothing changes
    assert list((fake_home / '.cache').iterdir()) == []
    (fake_home / 'ok' / 'a.txt').write_text('ok')            # an allowed dir
    (fake_home / 'watch.123.tmp').write_text('test id')      # the watch file and its suffixes
    (tmp_path / 'scratch.txt').write_text('ok')              # outside the real home
    sqlite3.connect(str(tmp_path / 'db.sqlite')).close()
    assert refused_since(mark) == []
    assert (fake_home / 'ok' / 'a.txt').read_text() == 'ok'


def test_the_guard_is_off_outside_a_test(fake_home):
    mark = len(liveguard.REFUSED)
    liveguard.off()
    try:
        (fake_home / '.cache' / 'between-tests.txt').write_text('x')
    finally:
        liveguard.on(os.environ.get('PYTEST_CURRENT_TEST', '').split(' ')[0])
    assert refused_since(mark) == []


def test_a_run_with_no_real_home_guards_nothing(fake_home):
    mark = len(liveguard.REFUSED)
    liveguard.install('/', [])
    assert liveguard.HOME[0] is None and not liveguard.live(fake_home / '.cache' / 'x')
    (fake_home / '.cache' / 'x').write_text('x')
    assert refused_since(mark) == []


def test_the_failure_names_each_refused_write():
    seen = [len(liveguard.REFUSED)]
    assert liveguard.new_failure(seen) is None
    liveguard.REFUSED.append(('t', 'os.rename', '/home/u/.cache/swarm-board-snapshot.json'))
    try:
        why = liveguard.new_failure(seen)
    finally:
        liveguard.REFUSED.pop()
    assert 'os.rename /home/u/.cache/swarm-board-snapshot.json' in why and 'monkeypatch.undo()' in why
    assert seen[0] == len(liveguard.REFUSED) + 1


def test_the_conftest_keeps_the_one_active_lock_in_tmp_path(tmp_path):
    """The spy run of #530: every webhook handoff test opened the live one-active.lock."""
    from tangentswarm import oneactive
    assert oneactive.LOCK == tmp_path / 'one-active.lock'
    assert oneactive.FILED == tmp_path / 'one-active-filed.json'


def test_no_test_calls_monkeypatch_undo():
    """monkeypatch.undo() undoes the autouse isolation of tests/conftest.py too (the #530 leak).
    Use monkeypatch.context() for a scoped patch, or set the attribute back."""
    bad = []
    for f in sorted(TESTS.glob('*.py')):
        for node in ast.walk(ast.parse(f.read_text(), str(f))):
            fn = getattr(node, 'func', None)
            if (isinstance(node, ast.Call) and isinstance(fn, ast.Attribute) and fn.attr == 'undo'
                    and isinstance(fn.value, ast.Name) and fn.value.id == 'monkeypatch'):
                bad.append(f"{f.name}:{node.lineno}")
    assert bad == []


# -- the child pytest runs: a scratch home is the "real" home of the run -------------------------

def child_env(tmp_path):
    """HOME is a scratch real home; TMPDIR is outside it (the guard allows the temp dir)."""
    home, tmp = tmp_path / 'realhome', tmp_path / 'tmp'
    home.mkdir()
    tmp.mkdir()
    env = innerpytest.env({'HOME': str(home), 'TMPDIR': str(tmp)})
    for k in [k for k in env if k.startswith(('SWARM_', 'TANGENTSWARM_'))]:
        del env[k]
    return home, env


def files_under(home):
    return sorted(str(p.relative_to(home)) for p in home.rglob('*'))


def run_child(argv, env, cwd):
    return subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=NESTED_WAIT)


def test_a_test_that_undoes_the_isolation_is_failed_and_writes_nothing_live(tmp_path):
    """The #530 path in small: undo(), then a board read writes the snapshot. The child run
    fails that test, and the live snapshot of the scratch home is never written."""
    home, env = child_env(tmp_path)
    f = innerpytest.write(tmp_path, (
        "from tangentswarm import boardcache\n"
        "from boardfake import answer\n"
        "ISSUE = {'id': 'ISSUEITEM', 'fieldValueByName': {'name': 'Backlog', 'optionId': 'o'},\n"
        "         'content': {'__typename': 'Issue', 'number': 412, 'title': 't', 'state': 'OPEN',\n"
        "                     'repository': {'nameWithOwner': 'tangentcode/platform'}, 'labels': {'nodes': []}}}\n"
        "def test_leaky(monkeypatch):\n"
        "    monkeypatch.undo()\n"
        "    try:\n"
        "        boardcache.snapshot(lambda q, **v: answer([ISSUE]), max_age=0)\n"
        "    except PermissionError:\n"
        "        pass\n"))
    r = run_child(innerpytest.argv(f), env, f.parent)
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert '1 error' in out and 'tangentswarm #530: this test wrote the live swarm state' in out
    assert str(home / '.cache') in out  # the snapshot's dir: the first write it tried
    assert not (home / '.cache' / 'swarm-board-snapshot.json').exists()
    assert 'ISSUEITEM' not in ''.join(p.read_text(errors='replace') for p in home.rglob('*') if p.is_file())


@pytest.mark.parametrize('target', [
    'tests/test_launcher.py',  # the #530 leak: the fake platform#412 in the live board snapshot
    'tests/test_codex_once.py',  # the live one-active.lock of each webhook handoff
])
def test_the_tests_that_leaked_now_pass_and_leave_the_real_home_empty(tmp_path, target):
    home, env = child_env(tmp_path)
    r = run_child([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', target], env, CHECKOUT)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert files_under(home) == []


# -- tangentswarm #952: no test run reads the real config.toml -----------------------------------

READS_CONFIG = (
    "import os\n"
    "from pathlib import Path\n"
    "from tangentswarm import config\n"
    "REAL = Path(os.environ['REAL_CONFIG_952'])\n"
    "def read():\n"
    "    os.environ['TANGENTSWARM_CONFIG'] = str(REAL)\n"
    "    try:\n"
    "        return config.load()\n"
    "    except PermissionError:\n"
    "        return None\n"
    "    finally:\n"
    "        os.environ['TANGENTSWARM_CONFIG'] = str(config.EXAMPLE)\n")


def child_with_config(tmp_path, where):
    """A child env whose real config is in the home, or where a variable of the caller says."""
    home, env = child_env(tmp_path)
    env.pop('XDG_CONFIG_HOME', None)
    other = tmp_path / 'other'
    real = {'home': home / '.config' / 'tangentswarm' / 'config.toml',
            'XDG_CONFIG_HOME': other / 'tangentswarm' / 'config.toml',
            'TANGENTSWARM_CONFIG_DIR': other / 'config.toml',
            'TANGENTSWARM_CONFIG': other / 'mine.toml'}[where]
    real.parent.mkdir(parents=True)
    real.write_text('[staging_tests]\nfull_only = ["from-the-real-config"]\n')
    if where != 'home':
        env[where] = str(real if where == 'TANGENTSWARM_CONFIG' else other)
    env['REAL_CONFIG_952'] = str(real)
    return real, env


@pytest.mark.parametrize('where', ['home', 'XDG_CONFIG_HOME', 'TANGENTSWARM_CONFIG_DIR', 'TANGENTSWARM_CONFIG'])
def test_a_test_that_reads_the_real_config_is_failed(tmp_path, where):
    """Also when the code under test catches the error of the refused open."""
    real, env = child_with_config(tmp_path, where)
    f = innerpytest.write(tmp_path, READS_CONFIG + "def test_reads():\n    assert read() is None\n")
    r = run_child(innerpytest.argv(f), env, f.parent)
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert 'tangentswarm #952: this test run opened the real config.toml' in out and str(real) in out


def test_a_read_of_the_real_config_at_import_fails_the_run(tmp_path):
    """Modules read the config when they are imported, before any test runs."""
    real, env = child_with_config(tmp_path, 'home')
    f = innerpytest.write(tmp_path, READS_CONFIG + "GOT = read()\ndef test_ok():\n    assert GOT is None\n")
    r = run_child(innerpytest.argv(f), env, f.parent)
    out = r.stdout + r.stderr
    assert r.returncode == 1, out
    assert 'tangentswarm #952' in out and str(real) in out


def test_a_run_next_to_a_real_config_uses_the_example(tmp_path):
    _, env = child_with_config(tmp_path, 'home')
    f = innerpytest.write(tmp_path, (
        "from tangentswarm import config\n"
        "def test_example():\n"
        "    assert config.path() == config.EXAMPLE\n"
        "    assert 'from-the-real-config' not in str(config.load())\n"))
    r = run_child(innerpytest.argv(f), env, f.parent)
    assert r.returncode == 0, r.stdout + r.stderr


def test_this_run_guards_the_real_config_and_not_the_example():
    """The deploy's test run too: the guard is on in this process, for the real home."""
    import conftest
    from tangentswarm import config
    want = os.path.realpath(os.path.join(conftest.REAL_HOME, '.config', 'tangentswarm', 'config.toml'))
    assert want in liveguard.DENY_READ
    assert os.path.realpath(config.EXAMPLE) not in liveguard.DENY_READ
    assert liveguard.real_configs('/h', {'TANGENTSWARM_CONFIG': str(config.EXAMPLE)}, str(CHECKOUT)) == [
        '/h/.config/tangentswarm/config.toml']


# -- tangentswarm #1013: no test signals every process of the user ---------------------------------------

@pytest.fixture
def own_refusals():
    """The refusals that this test makes itself are dropped, so the conftest does not fail it."""
    mark, managers = len(liveguard.REFUSED), set(liveguard.MANAGERS)
    yield mark
    del liveguard.REFUSED[mark:]
    liveguard.MANAGERS.clear()
    liveguard.MANAGERS.update(managers)


def test_a_broadcast_signal_is_refused_and_named(own_refusals):
    """The audit hook is called with what os.kill would get: nothing is signalled if it fails."""
    from unittest import mock
    liveguard.MANAGERS.add(4242)
    bad = [('os.kill', (-1, 15)), ('os.killpg', (1, 15)), ('os.killpg', (0, 9)), ('os.killpg', (int(mock.MagicMock()), 15)),
           ('os.kill', (4242, 15)), ('os.kill', (-4242, 15)), ('os.killpg', (4242, 9))]
    for event, args in bad:
        with pytest.raises(PermissionError, match='#1013'):
            liveguard._hook(event, args)
    for event, args in [('os.kill', (-1, 0)), ('os.kill', (4242, 0)), ('os.kill', (77, 9)), ('os.kill', (-77, 9)),
                        ('os.killpg', (77, 9))]:
        liveguard._hook(event, args)
    assert len(liveguard.REFUSED) == own_refusals + len(bad)
    assert '#1013' in liveguard.new_failure([own_refusals])


def test_the_hook_sees_a_real_os_kill(own_refusals):
    """With the pid of a child of this test as the "user manager": the child is not signalled."""
    p = subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE)
    try:
        liveguard.MANAGERS.add(p.pid)
        with pytest.raises(PermissionError):
            os.kill(p.pid, 15)
        assert p.poll() is None
    finally:
        p.communicate(b'\n')
    assert p.returncode == 0


def test_the_user_managers_are_the_systemd_processes_of_this_user(tmp_path):
    for pid, comm in (('10', 'systemd'), ('11', 'bash'), ('self', 'systemd')):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / 'comm').write_text(comm + '\n')
    assert liveguard.user_managers(str(tmp_path)) == {10}
    assert liveguard.user_managers(str(tmp_path), uid=os.getuid() + 1) == set()
