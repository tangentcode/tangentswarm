"""Run a gate subprocess with a hard timeout, so a hung git fetch cannot hold the serial lock.

A pending-promote run hung for hours on one `git fetch` in hr-gate's scratch repo while it
held the lock, and an hr-gate --sweep hung the same way. Every git and gh call on the gate
path goes through sh():

  - timeout SH_TIMEOUT seconds (env HR_GATE_SH_TIMEOUT, default 120);
  - on a timeout: one line on stderr, then RuntimeError if check, else a result with
    returncode 124 (the code timeout(1) uses), so a caller's normal failure path runs and
    its lock is released by its own finally;
  - on a non-zero exit with check: RuntimeError with the start of stderr.

commit_tree() is the merge-check commit (git commit-tree) with the same timeout.

tangentswarm #205 (platform #736, Dec 4 2026): subprocess.run's timeout kills only the
child it started. A `gh api --paginate` child that hit the 120 s limit while tcode thrashed
(load about 117) was still running 11 minutes later. Now:

  run_group  a drop-in for subprocess.run. The child starts in its own session and process
             group. On a timeout (or any error while it waits) the whole group gets SIGKILL
             and the child is reaped, then TimeoutExpired is raised as before. sh() uses it.
  harden     put run_group under the name subprocess.run inside a namespace loaded with
             runpy (the live ~/bin/hr-gate), so its own sh() kills and reaps the group too.
  transient  True for a tooling error that is not an answer: a timeout, a truncated
             `gh api --paginate` reply ("unexpected end of JSON input", bad JSON), or a
             GitHub 5xx reply (HTTP 500/502/503/504, "Server Error"; tangentswarm #751).
  commit     tangentswarm #957: a `gh api repos/<owner>/<repo>/commits/<full sha>` read never
             changes, so one process asks GitHub once for each (in run_group, so sh() and a
             hardened hr-gate have it too). Only a whole JSON answer that
             names that sha is kept.
  read_json  a read-only gh call that returns parsed JSON; a transient error is tried again
             after each READ_BACKOFF delay. Only reads are retried: a write can have happened.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
import types

SH_TIMEOUT = int(os.environ.get('HR_GATE_SH_TIMEOUT', '120'))
TIMED_OUT = 124
REAP_TIMEOUT = 5          # s to wait for the pipes to close after the group is killed
READ_BACKOFF = (5, 20)    # s between the tries of a read after a transient error
# tangentswarm #751: a GitHub 5xx reply (gh: HTTP 503, 502 Bad Gateway, Server Error) is a
# temporary GitHub fault, not an answer about the PR: tried again and held, like a timeout.
TRANSIENT_RE = re.compile(r'timed out after \d+s|unexpected end of JSON input'
                          r'|\bHTTP 50[0234]\b'
                          r'|\b50[0234] (?:Internal Server Error|Bad Gateway|Service Unavailable|Gateway Time-?out)\b'
                          r'|\bServer Error\b', re.I)


def signal_group(pgid, sig):
    """os.killpg that refuses group 1 and lower (tangentswarm #1013). killpg(1) is kill(-1): it
    signals every process of the user, the user's systemd and the tmux server too. A mocked
    Popen has pid 1 (int(MagicMock())), and a pid read from a bad record can be 1 or 0. The
    refusal is a PermissionError, an OSError as from a killpg that failed."""
    if int(pgid) <= 1:
        raise PermissionError(f'refused: a signal to process group {int(pgid)} reaches every process of the user')
    os.killpg(pgid, sig)


def kill_group(p):
    """SIGKILL the process group of p (p started a new session, so its pgid is its pid)."""
    try:
        signal_group(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            p.kill()
        except ProcessLookupError:
            pass


def _reap(p):
    """Collect the output of a killed child and wait for it, so it is no zombie. A grandchild
    that left the group can keep a pipe open: then the pipes are closed and only p is waited."""
    try:
        return p.communicate(timeout=REAP_TIMEOUT)
    except subprocess.TimeoutExpired:
        for f in (p.stdin, p.stdout, p.stderr):
            if f:
                try:
                    f.close()
                except OSError:
                    pass
        p.wait()
        return None, None


COMMIT_RE = re.compile(r'repos/[^/\s]+/[^/\s]+/commits/[0-9a-f]{40}')
COMMITS_MAX = 500  # answers kept in one process (the daemon lives for days)
_commits = {}      # API path (it names owner/repo and the full sha) -> stdout


def _commit_path(args, kw):
    """The API path when the call is a plain text read of one commit by its full sha, else None."""
    argv = [str(a) for a in args] if isinstance(args, (list, tuple)) else []
    if len(argv) == 3 and argv[:2] == ['gh', 'api'] and COMMIT_RE.fullmatch(argv[2]) \
            and kw.get('capture_output') and kw.get('text') and kw.get('env') is None:
        return argv[2]
    return None


def _is_commit(text, path):
    """True when text is the whole JSON answer for the commit that path names. An exit code of 0
    is not enough (Codex on PR #961): a kept truncated answer would defeat each retry."""
    try:
        d = json.loads(text or '')
    except ValueError:
        return False
    return isinstance(d, dict) and d.get('sha') == path.rsplit('/', 1)[1]


def run_group(args, **kw):
    """subprocess.run, but the child gets its own process group, and on a timeout the whole
    group is killed and the child is reaped before TimeoutExpired is raised. A read of one
    commit that this process already made starts no child (tangentswarm #957)."""
    path = _commit_path(args, kw)
    if path is None:
        return _run_group(args, **kw)
    kept = _commits.get(path)  # one look: another thread may clear the dict
    if kept is not None:
        return subprocess.CompletedProcess(args, 0, kept, '')
    r = _run_group(args, **kw)
    if r.returncode == 0 and _is_commit(r.stdout, path):
        if len(_commits) >= COMMITS_MAX:
            _commits.clear()
        _commits[path] = r.stdout
    return r


def _run_group(args, *, input=None, timeout=None, check=False, capture_output=False, **kw):
    if input is not None:
        kw['stdin'] = subprocess.PIPE
    if capture_output:
        kw['stdout'] = kw['stderr'] = subprocess.PIPE
    kw.pop('start_new_session', None)
    p = subprocess.Popen(args, start_new_session=True, **kw)
    try:
        out, err = p.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_group(p)
        out, err = _reap(p)
        raise subprocess.TimeoutExpired(p.args, timeout, output=out, stderr=err) from None
    except BaseException:
        kill_group(p)
        _reap(p)
        raise
    finally:
        if p.returncode is None:
            p.wait()
    if check and p.returncode:
        raise subprocess.CalledProcessError(p.returncode, p.args, out, err)
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


class _Subprocess(types.ModuleType):
    """The subprocess module with run = run_group."""
    run = staticmethod(run_group)

    def __getattr__(self, name):
        return getattr(subprocess, name)


SUBPROCESS = _Subprocess('subprocess')


def harden(g):
    """g: a namespace from runpy.run_path (the live hr-gate). Its functions look up
    subprocess.run at call time in their own globals; point that name at run_group.
    Returns g."""
    fn = g.get('sh')
    for ns in {id(d): d for d in (g, getattr(fn, '__globals__', None)) if isinstance(d, dict)}.values():
        if ns.get('subprocess') is subprocess:
            ns['subprocess'] = SUBPROCESS
    return g


def transient(e):
    """True for a tooling error that says nothing about the PR: a timeout, a truncated reply
    or a GitHub 5xx reply (tangentswarm #751)."""
    if isinstance(e, (subprocess.TimeoutExpired, json.JSONDecodeError)):
        return True
    if isinstance(e, BaseException) and isinstance(e.__cause__, (subprocess.TimeoutExpired, json.JSONDecodeError)):
        return True
    return bool(TRANSIENT_RE.search(str(e) or ''))


def read_json(*a, who='hr-gate', timeout=None, sleep=None, backoff=None, run=None, what=None):
    """Parsed JSON from a read-only call (gh api ...). A timeout, a truncated reply or a 5xx is tried
    again after each backoff delay; the last one is raised. Any other failure is a
    RuntimeError at once."""
    waits = list(READ_BACKOFF if backoff is None else backoff)
    sleep = sleep or time.sleep
    what = what or ' '.join(a[:4])
    while True:
        r = sh(*a, check=False, timeout=timeout, who=who, **({'run': run} if run else {}))
        try:
            if r.returncode:
                raise RuntimeError(f"{what}: {(r.stderr or r.stdout or '').strip()[:160]}")
            try:
                return json.loads(r.stdout or 'null')
            except json.JSONDecodeError as e:
                raise RuntimeError(f"{what}: unexpected end of JSON input ({e})") from e
        except RuntimeError as e:
            if not (transient(e) or r.returncode == TIMED_OUT) or not waits:
                raise
            print(f"{who}: {e}; trying again in {waits[0]}s", file=sys.stderr, flush=True)
            sleep(waits.pop(0))


def sh(*a, check=True, timeout=None, env=None, who='hr-gate', run=run_group):
    from . import gqlmeter
    a = tuple(gqlmeter.prepare(a))  # tangentswarm #903: a query also asks for its cost
    t = timeout or SH_TIMEOUT
    try:
        r = run(a, capture_output=True, text=True, timeout=t, env=env)
    except subprocess.TimeoutExpired:
        msg = f"{who}: timed out after {t}s: {' '.join(a[:6])}"
        _log(a, TIMED_OUT, who, msg)
        print(msg, file=sys.stderr, flush=True)
        if check:
            raise RuntimeError(msg)
        return subprocess.CompletedProcess(a, TIMED_OUT, '', msg)
    _log(a, r.returncode, who, r.stderr or r.stdout)
    gqlmeter.meter(a, r, env)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(a[:3])}...: {(r.stderr or '').strip()[:200]}")
    return r


def _log(argv, rc, who, output):
    """tangentswarm #32: every minbot call and gh write goes to the events DB."""
    from . import eventdb
    eventdb.log_command(argv, rc, who, output)


def commit_env(name='hr-gate'):
    env = os.environ.copy()
    env.setdefault('GIT_AUTHOR_NAME', name)
    env.setdefault('GIT_AUTHOR_EMAIL', f'{name}@localhost')
    env.setdefault('GIT_COMMITTER_NAME', name)
    env.setdefault('GIT_COMMITTER_EMAIL', f'{name}@localhost')
    return env


def commit_tree(gitdir, tree, *parents, msg='hr-gate tmp', timeout=None, run=run_group):
    """git commit-tree in a bare repo; the new commit SHA. RuntimeError on a failure or timeout."""
    args = ['git', '--git-dir', gitdir, 'commit-tree', tree]
    for p in parents:
        args += ['-p', p]
    r = sh(*args, '-m', msg, check=False, timeout=timeout, env=commit_env(), run=run)
    if r.returncode:
        raise RuntimeError(f"git commit-tree failed for the merge check (exit {r.returncode})")
    return r.stdout.strip()
