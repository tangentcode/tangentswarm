"""The gh shim: the client side of the minbot read helper (tangentswarm #969). No AI.

~/bin/ghshim/gh (deploy/ghshim/gh) runs main(). It uses only the standard library and imports
little, because it starts once per gh call. docs/gh-helper.md has the install steps.

Which identity serves a call:
  the minbot App  a read-only `gh api` call, through the helper socket.
  the minbot App  the same call, through the `minbot` command (sudo and a new Python), when the
                  helper cannot answer, or when stdout is a terminal.
  the gh login    every other gh command, every write, every call with GH_SHIM_OFF=1, and a read
                  that minbot refuses (exit 2, for example --input).
A helper failure never changes the identity. GH_SHIM_TRACE=1 prints on stderr who served the call,
with the App login of [minbot] login in config.toml.

A write never goes to the helper, and the helper refuses writes. So a request that a helper
restart cut off is always a read, and it is safe to send it again. Nothing is printed before
the whole answer is here, so a second try never prints an answer twice.
"""
import json
import os
import re
import signal
import socket
import struct
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
REAL = os.path.join(os.path.dirname(HERE), 'gh')  # ~/bin/gh, beside ~/bin/ghshim
MINBOT = '/usr/local/bin/minbot'
SOCKET = '/run/minbot-gh/helper.sock'
ACK = b'\x06'
ACK_TIMEOUT = 10  # s for a helper to connect and accept; a helper that starts needs about 1 s


def tracing():
    return os.environ.get('GH_SHIM_TRACE') == '1'


def app():
    """[minbot] login of config.toml, as localcfg.MINBOT_LOGIN, else 'minbot'. It is only a name
    for the trace, so a missing or bad config never stops a gh call. This file is installed alone
    (docs/gh-helper.md) and cannot import localcfg: the file is found as config.path() finds it."""
    env = os.environ.get
    path = env('TANGENTSWARM_CONFIG') or os.path.join(
        env('TANGENTSWARM_CONFIG_DIR') or os.path.join(env('XDG_CONFIG_HOME') or '~/.config', 'tangentswarm'),
        'config.toml')
    try:
        import tomllib  # here: only a traced call needs it, and Python 3.10 has none
        with open(os.path.expanduser(path), 'rb') as f:
            return str(tomllib.load(f)['minbot']['login']).strip().lower() or 'minbot'
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        return 'minbot'


def trace(text):
    if tracing():
        print(f'gh-shim: {text}', file=sys.stderr, flush=True)


def real(args):
    """Become the real gh, as the gh login."""
    trace('served by the gh login (real gh)')
    os.execv(REAL, [REAL] + args)


def _exact(s, n):
    buf = bytearray()
    while len(buf) < n:
        part = s.recv(min(n - len(buf), 1 << 20))
        if not part:
            raise EOFError('the helper closed the connection')
        buf += part
    return bytes(buf)


def ask(argv, path=None):
    """(exit code, stdout, stderr, identity) from the helper. Raises OSError, EOFError or
    ValueError when there is no complete answer."""
    body = json.dumps({'argv': argv}).encode()
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(ACK_TIMEOUT)
        s.connect(path or SOCKET)
        s.sendall(struct.pack('>I', len(body)) + body)
        if _exact(s, 1) != ACK:
            raise ValueError('not a helper answer')
        s.settimeout(None)  # the read itself has no limit here, as before: the caller has one
        size, = struct.unpack('>I', _exact(s, 4))
        head = json.loads(_exact(s, size))
        return head['exit'], _exact(s, head['out']), _exact(s, head['err']), head.get('identity')


def helper(argv):
    """ask(), and once more when the helper went away during the request. None: no answer."""
    for _ in range(2):
        try:
            return ask(argv)
        except (FileNotFoundError, ConnectionRefusedError, PermissionError, TimeoutError):
            return None  # no helper, not for this user, or stuck: a second try does not help
        except (OSError, EOFError, ValueError, KeyError):
            continue
    return None


def minbot_api(argv, capture=False):
    """`minbot api argv` as the App. Prints its output and returns the exit code, or with
    capture returns (exit code, stdout, stderr) in bytes."""
    got = None if not capture and sys.stdout.isatty() else helper(argv)
    if got is None:
        import subprocess
        if tracing():
            trace(f'served by {app()} (minbot command)')
        p = subprocess.run([MINBOT, 'api'] + argv, capture_output=capture)
        return (p.returncode, p.stdout, p.stderr) if capture else p.returncode
    rc, out, err, who = got
    if tracing():
        trace(f'served by {app()} (helper, {who})' if who else f'answered by the helper (exit {rc})')
    if capture:
        return rc, out, err
    emit(out, err)
    return rc


def emit(out, err=b''):
    """Write bytes to stderr and stdout. A closed pipe ends this process, as it ends gh."""
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    for stream, data in ((sys.stderr, err), (sys.stdout, out)):
        stream.flush()
        stream.buffer.write(data)
        stream.flush()


def reads(args):
    """The `minbot api` arguments when this gh call is a read for the App, else None. The rule
    is that of the first shim; gqlmeter.credential has the same one."""
    if os.environ.get('GH_SHIM_OFF') == '1' or args[:1] != ['api']:
        return None
    rest = args[1:]
    if '--cache' in rest:
        i = rest.index('--cache')
        rest = rest[:i] + rest[i + 2:]
    joined = ' '.join(rest)
    if re.search(r'(^|\s)(-X|--method)\s*(?!GET\b)', joined) or re.search(r'\bmutation\b', joined):
        return None
    if '--slurp' in rest and any(x in rest for x in ('--jq', '-q', '--template', '-t')):
        return None
    return rest


def slurp(text):
    """One JSON list of the pages that gh --paginate printed one after the other. The gh of
    minbot is too old for --slurp."""
    dec, i, pages = json.JSONDecoder(), 0, []
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            return json.dumps(pages) + '\n'
        page, i = dec.raw_decode(text, i)
        pages.append(page)


def main(args=None):
    args = sys.argv[1:] if args is None else args
    rest = reads(args)
    if rest is None:
        real(args)
    if '--slurp' in rest:
        rc, out, err = minbot_api([x for x in rest if x != '--slurp'], capture=True)
        if rc == 0:
            emit(slurp(out.decode()).encode())
        elif rc != 2:
            emit(b'', err)
    else:
        rc = minbot_api(rest)
    if rc == 2:  # minbot refused the arguments: the gh login serves it, as before
        real(args)
    sys.exit(rc)
