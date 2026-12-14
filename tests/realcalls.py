"""tangentswarm #470: no test may call the real gh, minbot or sudo.

The #459 deploy test made real `minbot api` calls through sudo against tangentcode/platform
issues. A fake that a test forgot, or a child process that the conftest monkeypatches do not
reach, must fail the test, not reach the live GitHub API. Two guards:

  1. The shims: install() makes a private bin dir with a `gh`, `minbot` and `sudo` that only
     write one line to LOG and exit 97, and puts it first on PATH. A child process (a CLI run
     with subprocess, a forked worker) inherits PATH, so a bare `gh` in it hits the shim.
  2. The in-process check: Popen refuses to start the real program (the gh, minbot and sudo that
     the caller's PATH resolves to, and the usual absolute paths) by its absolute path too. A
     fake gh that a test writes in its tmp_path is not a real program and still runs.

Each refused call is one line in LOG: the test (PYTEST_CURRENT_TEST), the program and its args.
The conftest fails the test that made the call, and the session when a line is left over.
"""
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

NAMES = ('gh', 'minbot', 'sudo')
RC = 97
EXTRA_DIRS = ('/usr/bin', '/bin', '/usr/local/bin', '/opt/minbot/venv/bin', '/usr/sbin', '/sbin')

SHIM = """#!/bin/sh
printf '%s\\t%s\\t%s\\n' "${{PYTEST_CURRENT_TEST:-no test}}" "{name}" "$*" >> '{log}'
echo "tangentswarm tests: a test called the real {name} ($*); use a fake (tests/realcalls.py)" >&2
exit {rc}
"""

DIR = None   # the shim dir, after install()
LOG = None   # the refused-call log, after install()
SESSION_LOG = None  # the same path, never patched by a test
REAL = set()  # the realpaths of the real programs
_real_popen_init = None


class RealCallError(AssertionError):
    """A test tried to run the real gh, minbot or sudo."""


def real_programs(path):
    """The realpaths of every gh, minbot and sudo on path and in EXTRA_DIRS."""
    out = set()
    dirs = [d for d in (path or '').split(os.pathsep) if d] + list(EXTRA_DIRS)
    for d in dirs:
        for name in NAMES:
            p = os.path.join(d, name)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                out.add(os.path.realpath(p))
    return out


def program_of(args, executable=None, shell=False):
    """The program that Popen(args) runs, or None when it cannot tell."""
    if executable and not shell:
        return str(executable)
    if isinstance(args, (str, bytes, os.PathLike)):
        text = os.fsdecode(args)
        if not shell:
            return text
        words = text.split()
        return words[0] if words else None
    try:
        first = args[0]
    except (IndexError, TypeError):
        return None
    return os.fsdecode(first) if isinstance(first, (str, bytes, os.PathLike)) else None


def resolve(program, env=None):
    """The realpath of program as Popen would find it, or None."""
    if not program:
        return None
    if os.sep in program:
        return os.path.realpath(program)
    path = (env if env is not None else os.environ).get('PATH', os.defpath)
    found = shutil.which(program, path=path)
    return os.path.realpath(found) if found else None


def refused(args, executable=None, shell=False, env=None):
    """The real program that this Popen would start, or None when it may run."""
    real = resolve(program_of(args, executable, shell), env)
    return real if real and real in REAL else None


def record(name, args_text):
    test = os.environ.get('PYTEST_CURRENT_TEST', 'no test')
    with open(LOG, 'a') as f:
        f.write(f"{test}\t{name}\t{args_text}\n")


def install(base=None):
    """Make the shims, put them first on PATH and guard Popen. Returns the shim dir."""
    global DIR, LOG, SESSION_LOG, REAL, _real_popen_init
    REAL = real_programs(os.environ.get('PATH', ''))
    DIR = Path(tempfile.mkdtemp(prefix='tangentswarm-noreal-', dir=base))
    LOG = SESSION_LOG = DIR / 'refused.log'
    LOG.touch()
    for name in NAMES:
        p = DIR / name
        p.write_text(SHIM.format(name=name, log=LOG, rc=RC))
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    os.environ['PATH'] = os.pathsep.join([str(DIR), os.environ.get('PATH', os.defpath)])
    if _real_popen_init is None:
        _real_popen_init = subprocess.Popen.__init__

        def guarded_init(self, args, *a, **kw):
            real = refused(args, kw.get('executable'), kw.get('shell', False), kw.get('env'))
            if real:
                record(os.path.basename(real), f"{real} " + ' '.join(map(str, args[1:] if isinstance(args, (list, tuple)) else [])))
                raise RealCallError(f"a test tried to run the real {real}: {args!r}. Use a fake (tests/realcalls.py).")
            return _real_popen_init(self, args, *a, **kw)
        subprocess.Popen.__init__ = guarded_init
    return DIR


def uninstall():
    """Put Popen back and remove the shim dir (pytest_unconfigure)."""
    global _real_popen_init
    if _real_popen_init is not None:
        subprocess.Popen.__init__ = _real_popen_init
        _real_popen_init = None
    if DIR is not None:
        shutil.rmtree(DIR, ignore_errors=True)


def lines(log=None):
    """The refused calls so far in log (default LOG), as lines."""
    log = log or LOG
    try:
        return Path(log).read_text().splitlines() if log else []
    except OSError:
        return []


def new_calls_failure(log, seen):
    """The failure text for the refused calls in log past seen[0], or ''. seen[0] moves to the
    end of log, so each call fails one test only (the conftest's no_real_calls)."""
    calls = lines(log)
    new, seen[0] = calls[seen[0]:], len(calls)
    if not new:
        return ''
    return 'a test called the real gh/minbot/sudo; fake it (tests/realcalls.py):\n' + '\n'.join(new[:20])
