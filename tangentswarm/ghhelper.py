#!/usr/bin/env python3
"""The persistent minbot read helper (tangentswarm #969). No AI. See docs/gh-helper.md.

One process runs as the minbot Unix user and answers the read-only `gh api` calls of the gh
shims (tangentswarm/ghclient.py) over a Unix socket. It replaces three processes per read
(sudo, the minbot Python, and its token request) with one long-lived Python. Each read still
starts one /usr/bin/gh, so jq, pagination, output and error texts stay those of gh.

INSTALL: this file must be a root-owned copy (/opt/minbot/helper/ghhelper.py). It holds the
App credentials. When memnar could change the file that minbot runs, memnar could read them.
It imports only the standard library and the installed minbot package.

Rules:
  who        systemd owns the socket (mode 0660, group memnar). The helper also checks the uid
             of each peer (SO_PEERCRED) against --allow-user.
  what       minbot.api.parse and check decide, the same code as `minbot api`: reads only. A
             refused call gets exit 2 and the text of `minbot api`, and starts nothing.
  identity   the credentials must belong to tangentcode-minbot (verify_identity, once per load).
  secrets    the token is only in this process and in the environment of its gh child. An
             answer that contains the token is not sent.
  errors     the exit codes of `minbot api`: gh's own, 2 refused, 3 credentials, 75 rate limit.
  401        a kept token can be revoked early. The first HTTP 401 loads new credentials and
             runs the read once more.
  client     when the client goes away, its gh is killed.
  stop       SIGTERM stops new requests and waits DRAIN s for the running ones. systemd keeps
             the socket, so a new request waits for the next helper process.

Wire format: length = 4 bytes, big endian.
  request    length, JSON {"argv": [the arguments after `gh api`]}
  answer     ACK (one byte, when the request is accepted), then length, JSON
             {"exit", "out", "err", "identity"} (out and err are byte counts), stdout, stderr
"""
import argparse
import datetime
import json
import os
import pwd
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import traceback

ACK = b'\x06'
MAX_REQUEST = 8 << 20
REQUEST_TIMEOUT = 10   # s for a client to send its request
WORKERS = 64           # requests at the same time; more wait in the socket backlog
DRAIN = 10             # s to finish the running requests at a stop
REFUSED, NO_AUTH, TEMPFAIL = 2, 3, 75


class Gone(Exception):
    """The client closed its connection."""


def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        part = conn.recv(min(n - len(buf), 1 << 20))
        if not part:
            raise Gone()
        buf += part
    return bytes(buf)


def read_request(conn):
    size, = struct.unpack('>I', recv_exact(conn, 4))
    if size > MAX_REQUEST:
        raise ValueError(f'request of {size} bytes')
    argv = json.loads(recv_exact(conn, size))['argv']
    if not isinstance(argv, list) or not all(isinstance(a, str) and '\0' not in a for a in argv):
        raise ValueError('argv is not a list of strings')
    return argv


def answer(conn, rc, out=b'', err=b'', identity=None):
    head = json.dumps({'exit': rc & 255, 'out': len(out), 'err': len(err), 'identity': identity}).encode()
    conn.sendall(struct.pack('>I', len(head)) + head + out + err)


def peer_uid(conn):
    raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    return struct.unpack('3i', raw)[1]


class Tokens:
    """The credentials of the App, loaded once and shared by all requests."""

    def __init__(self, load):
        self.load, self.lock, self.creds, self.last = load, threading.Lock(), None, None

    def get(self):
        """(token, who). Raises what minbot raises (AuthError, RateLimited)."""
        with self.lock:
            if self.creds is None:
                creds = self.load()
                creds.verify_identity()
                self.creds = creds
            self.last = self.creds.token()
            return self.last, self.creds.account()

    def drop(self, token):
        """Forget the credentials, unless another request already replaced token."""
        with self.lock:
            if self.last == token:
                self.creds = None


class Helper:
    def __init__(self, allowed, tokens=None):
        from minbot import api, auth, ratelimit
        self.api, self.auth, self.ratelimit = api, auth, ratelimit
        self.allowed = allowed  # {uid: name}
        self.tokens = tokens or Tokens(lambda: auth.Credentials(auth.load_config()))
        self.gh = shutil.which('gh') or '/usr/bin/gh'
        self.free = threading.BoundedSemaphore(WORKERS)

    def log(self, caller, method, path, result, detail):
        """One line in minbot's action log, in the format of minbot.api.log."""
        rec = {'ts': datetime.datetime.now().astimezone().isoformat(), 'caller': caller, 'action': 'api',
               'method': method, 'path': path.split('?', 1)[0][:200], 'result': result, 'detail': detail,
               'via': 'helper'}
        try:
            with open(self.api.LOG, 'a') as f:
                f.write(json.dumps(rec) + '\n')
        except OSError as e:
            print(f'warning: could not write log {self.api.LOG}: {e}', file=sys.stderr)

    def run_gh(self, conn, args, token):
        """(exit code, stdout, stderr) of one gh as the App. Raises Gone when the client left."""
        with tempfile.TemporaryDirectory(prefix='minbot-gh-', ignore_cleanup_errors=True) as tmp:
            home = os.path.join(tmp, 'home')
            os.mkdir(home)
            env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': home, 'GH_CONFIG_DIR': home,
                   'XDG_CONFIG_HOME': home, 'XDG_CACHE_HOME': os.path.join(home, 'cache'),
                   'XDG_STATE_HOME': home, 'XDG_DATA_HOME': home, 'GH_HOST': 'github.com',
                   'GH_TOKEN': token, 'GH_PROMPT_DISABLED': '1', 'GH_NO_UPDATE_NOTIFIER': '1',
                   'GH_PAGER': 'cat', 'PAGER': 'cat', 'LANG': os.environ.get('LANG', 'C.UTF-8')}
            with open(os.path.join(tmp, 'out'), 'w+b') as out, open(os.path.join(tmp, 'err'), 'w+b') as err:
                p = subprocess.Popen([self.gh] + args, env=env, cwd=home, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=err, start_new_session=True)
                try:
                    self.wait(conn, p)
                finally:
                    if p.poll() is None:
                        os.killpg(p.pid, signal.SIGKILL)
                        p.wait()
                out.seek(0)
                err.seek(0)
                return p.returncode, out.read(), err.read()

    @staticmethod
    def wait(conn, p):
        """Wait for p to end. The client sends nothing after its request: when its socket
        becomes readable, it is gone."""
        fd = os.pidfd_open(p.pid)
        try:
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            poll.register(conn, select.POLLIN)
            if fd not in [f for f, _ in poll.poll()]:
                raise Gone()
            p.wait()
        finally:
            os.close(fd)

    def read(self, conn, argv, caller):
        """The answer of one request: (exit code, stdout, stderr, identity)."""
        api = self.api
        try:
            endpoint, opts = api.parse(argv)
            method = api.check(endpoint, opts)
        except api.Refused as e:
            self.log(caller, '?', next((a for a in argv if not a.startswith('-')), '?'), 'refused', str(e)[:200])
            return REFUSED, b'', f'minbot api: refused: {e}\n'.encode('utf-8', 'replace'), None
        args = api.to_gh_args(endpoint, opts)
        try:
            token, who = self.tokens.get()
            rc, out, err = self.run_gh(conn, args, token)
            if rc and b'HTTP 401' in err:
                self.tokens.drop(token)
                token, who = self.tokens.get()
                rc, out, err = self.run_gh(conn, args, token)
        except self.ratelimit.RateLimited as e:
            return TEMPFAIL, b'', f'minbot: {e}\n'.encode(), None
        except self.auth.AuthError as e:
            return NO_AUTH, b'', f'minbot: {e}\n'.encode(), None
        self.log(caller, method, endpoint, 'allowed', {'exit': rc})
        if token.encode() in out or token.encode() in err:
            return 1, b'', b'minbot: the answer contains the token; it was not sent\n', who
        return rc, out, err, who

    def serve_one(self, conn):
        try:
            with conn:
                uid = peer_uid(conn)
                if uid not in self.allowed:
                    print(f'refused a connection of uid {uid}', file=sys.stderr)
                    return
                conn.settimeout(REQUEST_TIMEOUT)
                argv = read_request(conn)
                conn.sendall(ACK)
                conn.settimeout(None)
                try:
                    result = self.read(conn, argv, self.allowed[uid])
                except Gone:
                    raise
                except Exception as e:  # for example no network for the token request
                    traceback.print_exc()
                    result = 1, b'', f'minbot: helper error: {type(e).__name__}: {e}\n'.encode('utf-8', 'replace'), None
                answer(conn, *result)
        except (Gone, OSError):
            pass  # the client left
        except (ValueError, KeyError, TypeError) as e:
            print(f'bad request: {type(e).__name__}: {e}', file=sys.stderr)
        finally:
            self.free.release()

    def serve(self, listener):
        """Accept until SIGTERM, then wait for the running requests."""
        def stop(*_):
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, stop)
        running = []
        try:
            while True:
                self.free.acquire()
                conn, _ = listener.accept()
                running = [t for t in running if t.is_alive()]
                t = threading.Thread(target=self.serve_one, args=(conn,), daemon=True)
                running.append(t)
                t.start()
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            listener.close()
            end = datetime.datetime.now().timestamp() + DRAIN
            for t in running:
                t.join(max(0, end - datetime.datetime.now().timestamp()))


def listener_of(path):
    """The socket of systemd (LISTEN_FDS), or a new one at path (tests, a run by hand)."""
    if os.environ.get('LISTEN_PID') == str(os.getpid()) and os.environ.get('LISTEN_FDS') == '1':
        return socket.socket(fileno=3)
    if not path:
        raise SystemExit('no socket from systemd, and no --socket')
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    os.chmod(path, 0o600)
    s.listen(256)
    return s


def main(argv=None):
    ap = argparse.ArgumentParser(prog='ghhelper', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--allow-user', action='append', required=True, metavar='NAME')
    ap.add_argument('--socket', help='make this socket; not needed under systemd')
    a = ap.parse_args(argv)
    Helper({pwd.getpwnam(u).pw_uid: u for u in a.allow_user}).serve(listener_of(a.socket))


if __name__ == '__main__':
    main()
