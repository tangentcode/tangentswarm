#!/usr/bin/env python3
"""Set the PIN of the site login (tangentswarm #554, web/server/site-auth.mts).

    python web/server/set_site_pin.py            asks for the PIN two times (no echo)
    python web/server/set_site_pin.py --stdin    reads the PIN from the first line of stdin

Writes one line to the PIN file ([web] site_pin_file, default
~/.config/tangentswarm/site-login-pin), mode 0600: scrypt$N$r$p$<salt b64>$<hash b64>.
The PIN itself is not stored. The server reads the file for each login, so no restart is
needed. A new PIN ends every session.
"""
import base64
import getpass
import hashlib
import os
import sys
import tempfile

N, R, P, KEYLEN = 16384, 8, 1, 32
MAX_PIN = 128      # site-auth.mts refuses a longer PIN


def hash_pin(pin, salt=None):
    """The PIN line that site-auth.mts verifies."""
    salt = os.urandom(16) if salt is None else salt
    key = hashlib.scrypt(pin.encode('utf-8'), salt=salt, n=N, r=R, p=P, dklen=KEYLEN)
    b64 = lambda b: base64.b64encode(b).decode('ascii')
    return f'scrypt${N}${R}${P}${b64(salt)}${b64(key)}'


def write_pin_file(path, pin):
    """Write the PIN line to path with mode 0600. The old file stays until the new one is whole."""
    if not pin or len(pin) > MAX_PIN or any(ord(c) < 32 for c in pin):
        raise ValueError(f'the PIN must have 1 to {MAX_PIN} characters and no control characters')
    line = hash_pin(pin) + '\n'
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.site-login-pin.', dir=folder)   # mkstemp: mode 0600
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ['--stdin']):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    if argv:
        pin = sys.stdin.readline().rstrip('\r\n')
    else:
        pin = getpass.getpass('New PIN: ')
        if getpass.getpass('Again: ') != pin:
            print('The two PINs are not the same. Nothing was written.', file=sys.stderr)
            return 1
    try:
        import webconfig
        path = write_pin_file(webconfig.site_pin_file(), pin)
    except Exception as e:
        print(f'{type(e).__name__}: {e}', file=sys.stderr)
        return 1
    print(f'wrote {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
