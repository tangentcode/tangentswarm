"""tangentswarm #969: the persistent minbot read helper (ghhelper.py) and the gh shim (ghclient.py).

The helper runs as a real child process with a fake `minbot` package and a fake gh. The shim runs
as a child process too, with a fake real gh and a fake minbot command. No network, no sudo.
Each fake writes one JSON line per call to calls.jsonl.
"""
import json
import os
import pwd
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tangentswarm import ghclient, gqlmeter, localcfg

ROOT = Path(__file__).resolve().parents[1]
ME = pwd.getpwuid(os.getuid()).pw_name
WAIT = 20  # s, a limit for a broken run only

API = '''
import os
LOG = os.environ['FAKE_DIR'] + '/actions.log'
class Refused(Exception): pass
def parse(argv):
    if '--input' in argv: raise Refused('--input is refused')
    opts, ep, it = [], None, iter(argv)
    for a in it:
        if a == '--paginate': opts.append(('paginate', None))
        elif a in ('--jq', '-f', '-X'): opts.append(({'--jq': 'jq', '-f': 'raw-field', '-X': 'method'}[a], next(it)))
        else: ep = a
    return ep, opts
def check(endpoint, opts):
    for n, v in opts:
        if n == 'method' and v != 'GET' or 'mutation' in (v or ''): raise Refused('reads only')
    return 'GET'
def to_gh_args(endpoint, opts):
    return ['api', endpoint] + ['--' + n if v is None else f'--{n}={v}' for n, v in opts]
'''
AUTH = '''
import json, os
D = os.environ['FAKE_DIR']
class AuthError(Exception): pass
def note(what):
    with open(D + '/creds.log', 'a') as f: f.write(what + '\\n')
def load_config():
    note('load')
    return {}
class Credentials:
    def __init__(self, cfg): self.n = open(D + '/creds.log').read().count('load')
    def verify_identity(self):
        note('verify')
        if os.path.exists(D + '/wrong-app'): raise AuthError('refusing: app is other, not tangentcode-minbot')
    def token(self):
        from .ratelimit import RateLimited
        if os.path.exists(D + '/limited'): raise RateLimited('rate limit: it resets at noon')
        return f'app-token-{self.n}'
    def account(self): return 'app installation ID 7'
'''
GH = '''#!%s
import json, os, sys, time
D = %r
with open(D + '/calls.jsonl', 'a') as f:
    f.write(json.dumps({'who': 'app gh', 'argv': sys.argv[1:], 'token': os.environ.get('GH_TOKEN'),
                        'ppid': os.getppid(), 'pid': os.getpid(), 'env': sorted(os.environ)}) + '\\n')
ep = sys.argv[2]
if ep == 'slow':
    while not os.path.exists(D + '/go'): time.sleep(0.02)
if ep == 'old-token' and os.environ['GH_TOKEN'] == 'app-token-1':
    sys.stderr.write('gh: Bad credentials (HTTP 401)\\n'); sys.exit(1)
if ep == 'always-401':
    sys.stderr.write('gh: Bad credentials (HTTP 401)\\n'); sys.exit(1)
if ep == 'missing':
    print('{"message":"Not Found"}', end=''); sys.stderr.write('gh: Not Found (HTTP 404)\\n'); sys.exit(1)
if ep == 'limit':
    sys.stderr.write('gh: API rate limit exceeded for installation ID 7. (HTTP 403)\\n'); sys.exit(1)
if ep == 'leak': print(os.environ['GH_TOKEN']); sys.exit(0)
if ep == 'big': sys.stdout.write('x' * 3000000); sys.exit(0)
if '--paginate' in sys.argv: print('[1, 2][3]', end=''); sys.exit(0)
print('caf\\u00e9 ' + ep)
'''
OTHER = '''#!%s
import json, sys
with open(%r, 'a') as f: f.write(json.dumps({'who': %r, 'argv': sys.argv[1:]}) + '\\n')
print(%r)
'''


def script(path, text):
    path.write_text(text)
    path.chmod(0o755)


class World:
    def __init__(self, tmp):
        self.tmp, self.sock, self.helpers = tmp, str(tmp / 'h.sock'), []
        pkg = tmp / 'pkg' / 'minbot'
        pkg.mkdir(parents=True)
        (pkg / '__init__.py').write_text('')
        (pkg / 'api.py').write_text(API)
        (pkg / 'auth.py').write_text(AUTH)
        (pkg / 'ratelimit.py').write_text('class RateLimited(RuntimeError): pass\n')
        (tmp / 'appbin').mkdir()
        calls = str(tmp / 'calls.jsonl')
        script(tmp / 'appbin' / 'gh', GH % (sys.executable, str(tmp)))
        # the layout of ~/bin: the real gh, and the shim dir beside it
        (tmp / 'bin' / 'ghshim').mkdir(parents=True)
        script(tmp / 'bin' / 'gh', OTHER % (sys.executable, calls, 'user gh', 'from the gh login'))
        script(tmp / 'minbot-cmd', OTHER % (sys.executable, calls, 'minbot command', 'from the minbot command'))
        (tmp / 'bin' / 'ghshim' / 'ghclient.py').write_text(
            (ROOT / 'tangentswarm' / 'ghclient.py').read_text()
            + f'\nMINBOT, SOCKET = {str(tmp / "minbot-cmd")!r}, {self.sock!r}\n')
        script(tmp / 'bin' / 'ghshim' / 'gh', (ROOT / 'deploy' / 'ghshim' / 'gh').read_text())

    def start(self, user=ME, wait=True):
        env = {'PATH': f'{self.tmp}/appbin:/usr/bin:/bin', 'PYTHONPATH': str(self.tmp / 'pkg'),
               'FAKE_DIR': str(self.tmp), 'LANG': 'C.UTF-8'}
        Path(self.sock).unlink(missing_ok=True)
        p = subprocess.Popen([sys.executable, str(ROOT / 'tangentswarm' / 'ghhelper.py'),
                              '--allow-user', user, '--socket', self.sock], env=env,
                             stderr=open(self.tmp / 'helper.err', 'a'))
        self.helpers.append(p)
        until(lambda: self.up())
        return p

    def up(self):
        with socket.socket(socket.AF_UNIX) as s:
            return s.connect_ex(self.sock) == 0

    def shim(self, *args, **env):
        return subprocess.Popen([str(self.tmp / 'bin' / 'ghshim' / 'gh'), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', **env})

    def gh(self, *args, **env):
        """(exit code, stdout, stderr) of one shim call."""
        p = self.shim(*args, **env)
        out, err = p.communicate(timeout=WAIT)
        return p.returncode, out.decode(), err.decode()

    def calls(self):
        f = self.tmp / 'calls.jsonl'
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def who(self):
        return [c['who'] for c in self.calls()]

    def creds(self):
        return (self.tmp / 'creds.log').read_text().split()


def until(ok):
    end = time.time() + WAIT
    while not ok():
        assert time.time() < end, 'timed out'
        time.sleep(0.02)


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    yield world
    (tmp_path / 'go').touch()
    for p in world.helpers:
        p.kill()
        p.wait()


# -- identity and reuse --------------------------------------------------------------------------

def test_many_reads_use_one_helper_process_and_one_login(w):
    h = w.start()
    for i in range(3):
        assert w.gh('api', f'repos/o/r/pulls/{i}') == (0, f'caf\u00e9 repos/o/r/pulls/{i}\n', '')
    assert w.who() == ['app gh'] * 3 and {c['ppid'] for c in w.calls()} == {h.pid}
    assert {c['token'] for c in w.calls()} == {'app-token-1'}
    assert w.creds() == ['load', 'verify']
    log = [json.loads(x) for x in (w.tmp / 'actions.log').read_text().splitlines()]
    assert [(r['caller'], r['result'], r['detail']) for r in log] == [(ME, 'allowed', {'exit': 0})] * 3


def test_credentials_of_another_app_serve_nothing(w):
    (w.tmp / 'wrong-app').touch()
    w.start()
    rc, out, err = w.gh('api', 'x')
    assert (rc, out) == (3, '') and 'not tangentcode-minbot' in err
    assert w.calls() == []


def test_the_token_never_reaches_the_client(w):
    w.start()
    rc, out, err = w.gh('api', 'leak', GH_SHIM_TRACE='1')
    assert rc == 1 and 'app-token' not in out + err and 'not sent' in err
    assert 'app-token' not in (w.tmp / 'actions.log').read_text()


def test_another_unix_user_is_refused(w):
    other = next(u.pw_name for u in pwd.getpwall() if u.pw_uid != os.getuid())
    w.start(user=other)
    assert w.gh('api', 'x')[1] == 'from the minbot command\n'
    assert w.who() == ['minbot command']
    assert 'refused a connection' in (w.tmp / 'helper.err').read_text()


def test_trace_names_the_identity(w):
    """#975: the App login comes from config.toml. The shim is one file and cannot import localcfg."""
    cfg = w.tmp / 'config.toml'
    cfg.write_text('[minbot]\nlogin = " Acme-Gate "\n')
    env = {'GH_SHIM_TRACE': '1', 'TANGENTSWARM_CONFIG': str(cfg)}
    assert 'served by acme-gate (minbot command)' in w.gh('api', 'x', **env)[2]
    assert 'the gh login' in w.gh('pr', 'view', '1', **env)[2]
    w.start()
    assert 'served by acme-gate (helper, app installation ID 7)' in w.gh('api', 'x', **env)[2]


@pytest.mark.parametrize('toml', [None, '', 'minbot = 3\n', '[minbot]\nlogin = ""\n', '[minbot\n', b'\xff'])
def test_a_config_without_the_login_does_not_stop_the_call(w, toml):
    cfg = w.tmp / 'config.toml'
    if toml is not None:
        cfg.write_bytes(toml if isinstance(toml, bytes) else toml.encode())
    rc, out, err = w.gh('api', 'x', GH_SHIM_TRACE='1', TANGENTSWARM_CONFIG=str(cfg))
    assert (rc, out) == (0, 'from the minbot command\n')
    assert err == 'gh-shim: served by minbot (minbot command)\n'


def test_the_shim_finds_the_config_as_the_package_does(monkeypatch, tmp_path):
    from tangentswarm import config
    assert ghclient.app() == localcfg.MINBOT_LOGIN  # the config of the tests
    for unset in ('TANGENTSWARM_CONFIG', 'TANGENTSWARM_CONFIG_DIR', 'XDG_CONFIG_HOME'):
        monkeypatch.delenv(unset, raising=False)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    for var, value in ((None, ''), ('XDG_CONFIG_HOME', 'xdg'), ('TANGENTSWARM_CONFIG_DIR', 'dir'),
                       ('TANGENTSWARM_CONFIG', 'one.toml')):  # each one wins over those before it
        if var:
            monkeypatch.setenv(var, str(tmp_path / value))
        p = config.path()
        assert p.is_relative_to(tmp_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'[minbot]\nlogin = "app-{value}"\n')
        assert ghclient.app() == f'app-{value}'


def test_a_call_without_the_trace_does_not_read_the_config(monkeypatch):
    monkeypatch.delenv('GH_SHIM_TRACE', raising=False)
    monkeypatch.setattr(ghclient, 'app', lambda: pytest.fail('read the config'))
    monkeypatch.setattr(ghclient, 'helper', lambda argv: (0, b'ok', b'', 'app'))
    assert ghclient.minbot_api(['x'], capture=True) == (0, b'ok', b'')


# -- routing -------------------------------------------------------------------------------------

@pytest.mark.parametrize('argv, env, want', [
    (['api', 'x'], {}, 'app gh'),
    (['api', '--cache', '60s', 'x'], {}, 'app gh'),
    (['api', 'graphql', '-f', 'query=query{x}'], {}, 'app gh'),
    (['api', 'graphql', '-f', 'query=mutation{x}'], {}, 'user gh'),
    (['api', '-X', 'POST', 'repos/o/r/issues'], {}, 'user gh'),
    (['api', '--method=DELETE', 'x'], {}, 'user gh'),
    (['api', 'x', '--slurp', '--jq', '.'], {}, 'user gh'),
    (['pr', 'view', '1'], {}, 'user gh'),
    (['api', 'x'], {'GH_SHIM_OFF': '1'}, 'user gh'),
    ([], {}, 'user gh'),
])
def test_routing(w, monkeypatch, argv, env, want):
    w.start()
    assert w.gh(*argv, **env)[0] == 0
    assert w.who() == [want]
    if want == 'user gh':
        assert w.calls()[0]['argv'] == argv  # unchanged
    if '--slurp' not in argv and argv:  # the meter charges the same identity
        shim = str(w.tmp / 'bin' / 'ghshim' / 'gh')
        assert (gqlmeter.credential([shim, *argv], env) == gqlmeter.MINBOT) == (want == 'app gh')


@pytest.mark.parametrize('slurp', [[], ['--slurp']])
def test_a_refused_request_goes_to_the_gh_login_once(w, slurp):
    w.start()
    argv = ['api', 'x', '--input', '-', *slurp]
    rc, out, err = w.gh(*argv)
    assert (rc, out) == (0, 'from the gh login\n')
    assert err == ('' if slurp else 'minbot api: refused: --input is refused\n')
    assert [(c['who'], c['argv']) for c in w.calls()] == [('user gh', argv)]


def test_the_helper_itself_refuses_a_write(w):
    w.start()
    rc, out, err, _ = ghclient.ask(['x', '-X', 'DELETE'], w.sock)
    assert rc == 2 and b'refused' in err and w.calls() == []


# -- output, pagination, errors ------------------------------------------------------------------

def test_pagination_and_slurp(w):
    w.start()
    assert w.gh('api', '--paginate', 'x') == (0, '[1, 2][3]', '')
    assert w.gh('api', '--paginate', '--slurp', 'x') == (0, '[[1, 2], [3]]\n', '')
    assert all('--slurp' not in c['argv'] for c in w.calls())


def test_a_big_answer_is_complete(w):
    w.start()
    assert w.gh('api', 'big') == (0, 'x' * 3000000, '')


def test_gh_errors_keep_code_stdout_and_stderr(w):
    w.start()
    assert w.gh('api', 'missing') == (1, '{"message":"Not Found"}', 'gh: Not Found (HTTP 404)\n')
    assert w.gh('api', '--slurp', 'missing') == (1, '', 'gh: Not Found (HTTP 404)\n')
    assert w.gh('api', 'limit')[::2] == (1, 'gh: API rate limit exceeded for installation ID 7. (HTTP 403)\n')
    assert gqlmeter.is_rate_limit(w.gh('api', 'limit')[2])
    assert set(w.who()) == {'app gh'}  # an error never changes the identity


def test_a_rate_limited_login_is_a_tempfail_and_heals(w):
    (w.tmp / 'limited').touch()
    w.start()
    assert w.gh('api', 'x') == (75, '', 'minbot: rate limit: it resets at noon\n')
    (w.tmp / 'limited').unlink()
    assert w.gh('api', 'x')[0] == 0
    assert w.who() == ['app gh']


def test_a_revoked_token_is_replaced_once(w):
    w.start()
    assert w.gh('api', 'old-token')[0] == 0
    assert [c['token'] for c in w.calls()] == ['app-token-1', 'app-token-2']
    rc, _, err = w.gh('api', 'always-401')
    assert rc == 1 and 'HTTP 401' in err and len(w.calls()) == 4  # two tries, no loop


# -- restarts and concurrent callers -------------------------------------------------------------

def test_no_helper_uses_the_minbot_command(w):
    assert w.gh('api', 'x') == (0, 'from the minbot command\n', '')
    assert w.gh('api', '-X', 'POST', 'x')[1] == 'from the gh login\n'
    assert w.who() == ['minbot command', 'user gh']


def test_a_read_cut_off_by_a_killed_helper_is_never_printed_twice_and_ends_as_the_app(w):
    h = w.start()
    p = w.shim('api', 'slow')
    until(w.calls)
    h.kill()
    h.wait()
    out, err = p.communicate(timeout=WAIT)
    assert (p.returncode, out, err) == (0, b'from the minbot command\n', b'')
    os.kill(w.calls()[0]['pid'], signal.SIGKILL)  # under systemd the cgroup kill does this
    w.start()
    assert w.gh('api', 'x')[0] == 0


def test_a_lost_answer_is_asked_again_on_the_next_helper(monkeypatch):
    seen = []

    def ask(argv):
        seen.append(argv)
        if len(seen) == 1:
            raise EOFError('the helper closed the connection')
        return 0, b'ok', b'', 'app'
    monkeypatch.setattr(ghclient, 'ask', ask)
    assert ghclient.helper(['x']) == (0, b'ok', b'', 'app')
    assert seen == [['x'], ['x']]


def test_a_stuck_helper_is_left_after_the_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(ghclient, 'ACK_TIMEOUT', 0.05)
    monkeypatch.setattr(ghclient, 'SOCKET', str(tmp_path / 's'))
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(ghclient.SOCKET)
        s.listen()
        assert ghclient.helper(['x']) is None


def test_sigterm_lets_a_running_read_end(w):
    h = w.start()
    p = w.shim('api', 'slow')
    until(w.calls)
    h.terminate()
    until(lambda: not w.up())
    (w.tmp / 'go').touch()
    assert p.communicate(timeout=WAIT) == ('caf\u00e9 slow\n'.encode(), b'')
    assert h.wait(timeout=WAIT) == 0
    assert w.who() == ['app gh']


def test_a_client_that_goes_away_ends_its_gh(w):
    w.start()
    p = w.shim('api', 'slow')
    until(w.calls)
    p.kill()
    p.communicate()
    until(lambda: gone(w.calls()[0]['pid']))
    assert w.gh('api', 'x')[0] == 0


def test_concurrent_reads_do_not_wait_for_each_other_and_log_in_once(w):
    w.start()
    slow = [w.shim('api', 'slow') for _ in range(4)]
    until(lambda: len(w.calls()) == 4)
    assert w.gh('api', 'x')[0] == 0
    (w.tmp / 'go').touch()
    assert [p.communicate(timeout=WAIT)[0] for p in slow] == ['caf\u00e9 slow\n'.encode()] * 4
    assert w.creds() == ['load', 'verify']


@pytest.mark.parametrize('raw', [b'', b'\0\0', struct.pack('>I', 1 << 31), struct.pack('>I', 3) + b'{}x',
                                 struct.pack('>I', 13) + b'{"argv": "x"}'])
def test_a_bad_request_does_not_stop_the_helper(w, raw):
    w.start()
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(w.sock)
        s.sendall(raw)
        s.shutdown(socket.SHUT_WR)
        assert s.recv(1) == b''
    assert w.gh('api', 'x')[0] == 0


# -- the units -----------------------------------------------------------------------------------

def test_the_units_keep_the_identity_and_the_socket_private():
    sock = (ROOT / 'deploy' / 'minbot-gh-helper.socket').read_text()
    unit = (ROOT / 'deploy' / 'minbot-gh-helper.service').read_text().split('[Unit]')[1]
    assert f'ListenStream={ghclient.SOCKET}\n' in sock and 'SocketMode=0660\n' in sock
    assert 'User=minbot\n' in unit and '/home/' not in unit and 'flow-live' not in unit
