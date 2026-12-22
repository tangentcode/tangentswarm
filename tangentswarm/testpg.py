"""Run one command against a throwaway Postgres server (tangentswarm #838).

    python -I tangentswarm/testpg.py --bin DIR --root DIR --env VAR -- COMMAND [ARG ...]

It makes a new cluster under ROOT, starts it on a free port of 127.0.0.1 with a random password,
sets VAR to its postgres:// URL, runs COMMAND, stops the server and removes the cluster. The exit
status is that of COMMAND. It never connects to the host's own Postgres server.

SETUP_EXIT with a SETUP_MARK line in the output means that the server failed, not the command:
it did not start, or it died while a command that then failed was running.

Nothing outlives this process. A signal stops the command and the server, and removes the
cluster. After a SIGKILL the kernel tells the server and the command to stop (PR_SET_PDEATHSIG),
and the next start removes the cluster. A cluster in use is never removed: its lock file is held
by this process and by the server.

Only the standard library is imported: localtests runs this file with -I in the tested worktree.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

SETUP_EXIT = 97
SETUP_MARK = 'testpg: setup error: '
MAJOR = 17
DEFAULT_BIN = f'/usr/lib/postgresql/{MAJOR}/bin'
PROGRAMS = ('initdb', 'postgres')
USER = 'postgres'
START_TRIES = 3  # another process can take the free port before the server binds it
START_TIMEOUT_S = 60.0
STOP_WAIT_S = 5.0
PR_SET_PDEATHSIG = 1
# The data is thrown away, so nothing is synced to disk. Every other setting is the default.
SETTINGS = ('listen_addresses=127.0.0.1', 'unix_socket_directories=', 'fsync=off',
            'synchronous_commit=off', 'full_page_writes=off')


class PgError(Exception):
    """The throwaway server could not be made or started: the host's fault, not the tests'."""


class Stopped(BaseException):
    def __init__(self, signum: int):
        self.signum = signum


def missing(bindir) -> list[str]:
    """The programs that bindir lacks."""
    return [p for p in PROGRAMS if not os.access(Path(bindir) / p, os.X_OK)]


def _die_with_parent(sig: int):
    """A preexec_fn: the kernel sends sig to the child when this process dies."""
    libc = ctypes.CDLL(None, use_errno=True)
    parent = os.getpid()

    def set_it():
        libc.prctl(PR_SET_PDEATHSIG, int(sig), 0, 0, 0)
        if os.getppid() != parent:  # the parent died before the call
            os._exit(1)
    return set_it


@contextlib.contextmanager
def cluster_dir(root: Path):
    """A new directory under root, with its lock held. Yields (directory, lock fd). Directories
    that no process holds (a killed run) are removed first. The lock of root covers the sweep
    and the creation, so no other start can sweep a directory that is not locked yet."""
    root.mkdir(parents=True, exist_ok=True)
    with open(root / '.lock', 'a') as rl:
        fcntl.flock(rl, fcntl.LOCK_EX)
        for old in root.glob('pg-*'):
            with contextlib.suppress(OSError):
                with open(old / 'lock', 'a') as f:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    shutil.rmtree(old, ignore_errors=True)
        d = Path(tempfile.mkdtemp(prefix='pg-', dir=root))
        lock = open(d / 'lock', 'a')
        fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        yield d, lock.fileno()
    finally:
        shutil.rmtree(d, ignore_errors=True)
        lock.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _tail(path: Path, n: int = 2000) -> str:
    try:
        return path.read_text(errors='replace')[-n:].strip()
    except OSError:
        return ''


def init(bindir: Path, d: Path, password: str) -> None:
    pw = d / 'pw'
    pw.touch(mode=0o600)
    pw.write_text(password + '\n')
    r = subprocess.run([str(bindir / 'initdb'), '-D', str(d / 'data'), '-U', USER, '-A', 'scram-sha-256',
                        f'--pwfile={pw}', '-E', 'UTF8', '--locale=en_US.UTF-8', '--no-sync'],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, preexec_fn=_die_with_parent(signal.SIGTERM))
    pw.unlink()
    if r.returncode:
        raise PgError(f'initdb exited {r.returncode}: {r.stdout[-2000:].strip()}')


def ready(data: Path, pid: int) -> bool:
    """True when the server pid says in its own data directory that it takes connections. (A
    probe of the port could reach another server that took the port first.)"""
    try:
        lines = (data / 'postmaster.pid').read_text().splitlines()
    except OSError:
        return False
    return len(lines) >= 8 and lines[0].strip() == str(pid) and lines[7].strip() == 'ready'


def stop(proc) -> None:
    """Stop the server: a fast shutdown, then an immediate one, then SIGKILL."""
    for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGKILL):
        if proc.poll() is not None:
            return
        proc.send_signal(sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(STOP_WAIT_S)


@contextlib.contextmanager
def server(bindir: Path, d: Path, lock_fd: int):
    """Start the server of the cluster in d. Yields (process, port); stops it at the end."""
    log = d / 'server.log'
    proc = None
    try:
        for _ in range(START_TRIES):
            port = free_port()
            argv = [str(bindir / 'postgres'), '-D', str(d / 'data'), '-p', str(port)]
            for s in SETTINGS:
                argv += ['-c', s]
            with open(log, 'a') as out:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out,
                                        stderr=subprocess.STDOUT, pass_fds=(lock_fd,),
                                        preexec_fn=_die_with_parent(signal.SIGQUIT))
            deadline = time.monotonic() + START_TIMEOUT_S
            while proc.poll() is None and not ready(d / 'data', proc.pid):
                if time.monotonic() > deadline:
                    raise PgError(f'the server was not ready in {START_TIMEOUT_S:.0f}s: {_tail(log)}')
                time.sleep(0.05)
            if proc.poll() is None:
                break
        else:
            raise PgError(f'the server exited {proc.returncode} at its start: {_tail(log)}')
        yield proc, port
    finally:
        if proc is not None:
            stop(proc)


def run(bindir: Path, root: Path, var: str, argv: list[str]) -> int:
    gone = missing(bindir)
    if gone:
        raise PgError(f'{bindir} has no {", ".join(gone)}')
    password = secrets.token_hex(16)
    with cluster_dir(root) as (d, lock_fd):
        init(bindir, d, password)
        with server(bindir, d, lock_fd) as (pg, port):
            env = {**os.environ, var: f'postgres://{USER}:{password}@127.0.0.1:{port}/postgres'}
            print(f'testpg: Postgres {bindir} on 127.0.0.1:{port}, {var} is set', flush=True)
            cmd = subprocess.Popen(argv, env=env, preexec_fn=_die_with_parent(signal.SIGTERM))
            try:
                rc = cmd.wait()
            finally:
                if cmd.poll() is None:
                    cmd.terminate()
                    try:
                        cmd.wait(STOP_WAIT_S)
                    except subprocess.TimeoutExpired:
                        cmd.kill()
                        cmd.wait()
            if rc and pg.poll() is not None:
                raise PgError(f'the server exited {pg.returncode} during the tests: {_tail(d / "server.log")}')
    return rc if rc >= 0 else 128 - rc


def _on_signal(signum, _frame):
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)  # a second signal must not stop the cleanup
    raise Stopped(signum)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='testpg', description=__doc__.split('\n')[0])
    ap.add_argument('--bin', default=DEFAULT_BIN, help='the directory of initdb and postgres')
    ap.add_argument('--root', required=True, help='where the throwaway clusters are made')
    ap.add_argument('--env', required=True, help='the variable that gets the postgres:// URL')
    ap.add_argument('command', nargs='+')
    a = ap.parse_args(argv)
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, _on_signal)
    try:
        return run(Path(a.bin), Path(a.root), a.env, a.command)
    except Stopped as e:
        return 128 + e.signum
    except (PgError, OSError) as e:
        print(f'{SETUP_MARK}{e}', flush=True)
        return SETUP_EXIT


if __name__ == '__main__':
    sys.exit(main())
