"""The deploy's test suite, run before a tangentswarm PR can merge (tangentswarm #977).

On 2026-12-29 main went red five times: each PR passed its own checks, then its merge failed the
deploy's test run, and the deploys stalled for hours. Some failures were in the PR alone (an
installation name in the code: tests/test_localcfg.py); others came only from two PRs together (a
rename in one, the old name in the other). So the suite runs before the merge, on the tree that
the merge makes:

  - the PR head merged onto the current origin/main. The swarm merges with a merge commit, so
    this tree is the one that the deploy tests after the merge. `git merge-tree` makes it in the
    object store of the live checkout: no branch, no index and no checkout changes.
  - with the deploy's own code (deploy.Deploy.tests): the same command, the same scratch
    worktree, knobs and timeouts, and no service setting. tests/conftest.py gives the suite the
    example config and refuses each read of the real config.toml.

The two merge paths ask for it: readymerge (the Ready sweep and swarm-ready-merge) and p6merge (a
done report or a MERGE-READY comment). A result counts only for its exact PR head and main sha.
When main moved since, the suite runs again.

  problem   the result for a PR head and the main of now. It starts a run when there is none.
              pass   no reason
              wait   the suite runs, waits for another PR's run, or main itself is red
              red    the suite failed: rework for the worker, as red CI is (#531)
              judge  the run hung, broke or was ended by a signal TRIES times: a person or a bot must look
  merging   the merge itself runs in this block. It holds one lock, and reads main and the result
            again under it: two merges can never both use a result of the same main. The wait for
            the lock and the read of main take time, so the caller then reads the card and the PR
            again, and checks every merge blocker, right before the merge.
  start     one run in its own transient user unit. One suite runs at a time. It runs with a Python
            that has pytest (deploy.suite_python), not with the Python of the caller (#985). No such
            Python, or a suite that cannot start, is an 'error' of the host and never a 'fail'.
  run       the run. Each start has its own id, and a runner whose id is not in the record any more
            was replaced: it changes nothing. At its end it queues the board's Ready sweep, which merges the PR, sends it
            back with the log, or starts the next PR's run. The periodic sweep is the fallback.

It runs the fixed unit set of the suite (suiteparts, #1026) in up to suiteparts.SHARDS parts at once
(#1003). hourlyci runs every test, on main. The deploy after the merge has the same tree, so it uses
this result and runs no test. The run waits for the serial test lock (#1025) before it reads main.

    python -m tangentswarm.mergesuite run --repo OWNER/NAME --pr N --head SHA
    python -m tangentswarm.mergesuite status
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

from . import deploy, fetchretry, suiteparts

LOCK_TRIES = 10  # tries of a new run to take the run lock, 1 s apart
START_GRACE = 120  # s a started unit has to take the run lock; after that the run is dead
TRIES = int(os.environ.get('SWARM_MERGE_SUITE_TRIES', '2'))  # runs of one head and main that may hang or break
RETRY = int(os.environ.get('SWARM_MERGE_SUITE_RETRY', '1800'))  # s before one more run after TRIES
KEEP = 14 * 24 * 3600  # s a record is kept
UNIT_PREFIX = 'merge-suite-tangentswarm-'  # not swarm*: swarm-unit-check does not check it
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
BROKEN = ('timeout', 'error')  # no result of the PR: the run hung, broke or died
NO_PYTHON = 'no Python with pytest on this host (set [swarm] python in config.toml)'


def applies(repo):
    """True for the repo that tangentswarm.deploy deploys: no other repo has this test run."""
    return repo == deploy.REPO


# -- the records ----------------------------------------------------------------------------

def store_path():
    return deploy.state_dir() / 'merge-suite.json'  # read at call time: tests move the state dir


def log_path(repo, n):
    return deploy.state_dir() / 'merge-suite' / f"{repo.replace('/', '__')}-{int(n)}.log"


def _key(repo, n):
    return f"{repo}#{int(n)}"


def load():
    try:
        d = json.loads(store_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _flock(name, block=True, how=fcntl.LOCK_EX):
    """The lock file `name` of the state dir. Yields False when block is off and it is held."""
    path = deploy.state_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        try:
            fcntl.flock(f, how | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True  # the close releases it


@contextlib.contextmanager
def _store():
    """The records under one lock across the read, the change and the atomic write."""
    with _flock('merge-suite.lock'):
        d = load()
        yield d
        tmp = store_path().with_name(f'{store_path().name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d, indent=0, sort_keys=True))
        os.replace(tmp, store_path())


def _save(repo, n, rec):
    with _store() as d:
        d[_key(repo, n)] = rec


# -- the state of now -----------------------------------------------------------------------

def main_sha(run=None):
    """The sha of main on GitHub now (git ls-remote: no API quota), or None."""
    rc, out = (run or deploy.run_cmd)(['git', '-C', deploy.live_path(), 'ls-remote', 'origin', 'refs/heads/main'],
                                      timeout=60)
    sha = out.split()[0] if rc == 0 and out.strip() else ''
    return sha if SHA_RE.match(sha) else None


def running(now=None):
    """The key of the PR whose suite runs or was just started, or None. The runner holds the run
    lock for its whole life, so a run that died is never counted."""
    now = time.time() if now is None else now
    with _flock('merge-suite.run.lock', block=False, how=fcntl.LOCK_SH) as free:  # a look, not a claim
        held = not free
    for key, rec in load().items():
        if held and rec.get('status') == 'running':
            return key
        if rec.get('status') == 'queued' and 0 <= now - float(rec.get('at') or 0) < START_GRACE:
            return key
    return 'another run' if held else None


def main_red(main):
    """True when the deploy ran the suite on main itself and it failed."""
    return any(r.get('target') == main and r.get('tests') == 'fail' for r in deploy.read_log())


def result(repo, n, head, main, now=None):
    """(state, record) of PR n at head on main: 'none' (no run of this head and main), 'running',
    'pass', 'fail', 'conflict', 'timeout' or 'error' (also a run that died)."""
    rec = load().get(_key(repo, n)) or {}
    if rec.get('head') != head or rec.get('main') != main:
        return 'none', {}
    state = rec.get('status')
    if state in ('queued', 'running'):
        if running(now) == _key(repo, n):
            return 'running', rec
        return 'error', dict(rec, status='error', detail='the run ended with no result')
    return state, rec


# -- the check ------------------------------------------------------------------------------

def problem(repo, n, head, begin=None, dry=False, now=None):
    """(kind, why, record): why PR n of repo may not merge at head now; kind is None, 'wait',
    'red' or 'judge' (see the module doc). It starts a run when one is needed and none runs."""
    if not applies(repo):
        return None, '', {}
    now = time.time() if now is None else now
    main = main_sha()
    if not main:
        return 'wait', 'the main of GitHub could not be read for the deploy test suite', {}
    state, rec = result(repo, n, head, main, now)
    if state == 'pass':
        return None, '', rec
    if state == 'fail':
        if main_red(main):
            return 'wait', 'main itself fails the deploy test suite: this PR is tested again when main moves', rec
        return 'red', (f"the deploy test suite failed on {head[:8]} merged onto main {main[:8]} "
                       f"(rebase on origin/main to see it): {failed_line(rec)}"), rec
    if state == 'conflict':
        return 'wait', 'the head does not merge onto the current main: no deploy test suite', rec
    if state == 'running':
        return 'wait', 'the deploy test suite still runs on the head merged onto main', rec
    broken = state in BROKEN and int(rec.get('tries') or 0) >= TRIES
    if not broken or now - float(rec.get('at') or 0) >= RETRY:
        other = running(now)
        if other:
            return 'wait', 'the deploy test suite waits for a run that is not finished yet', rec
        if not dry:
            (begin or start)(repo, n, head, main)
        if not broken:
            return 'wait', 'the deploy test suite must pass on the head merged onto main: a run is started', rec
    # no count and no output here: the sweep sends each new text to the bot once
    return 'judge', (f"the deploy test suite gave no result on {head[:8]} merged onto main {main[:8]} "
                     f"({state}; log: {rec.get('log') or 'none'})"), rec


def failed_line(rec):
    """The FAILED (or ERROR) line of the pytest summary, else the end of the output."""
    out = rec.get('detail') or ''
    lines = [x.strip() for x in out.splitlines() if x.startswith(('FAILED ', 'ERROR '))]
    return ' '.join((lines[-1] if lines else out[-200:]).split())[:300]


def red(repo, head, rec):
    """The failed run as one entry of readymerge.ReadyMerge.red (as readymerge.local_red). Its
    fields come from the record only, so two reads of one record are equal."""
    return {'name': 'deploy test suite', 'repo': repo, 'head': head, 'status': 'completed',
            'conclusion': 'failure', 'local': rec}


@contextlib.contextmanager
def merging(repo, n, head):
    """Hold the merge lock while the caller merges PR n. Yields None when it may merge, else why
    not: main or the result changed since problem()."""
    if not applies(repo):
        yield None
        return
    with _flock('merge-suite.merge.lock'):
        main = main_sha()
        state = result(repo, n, head, main)[0] if main else 'none'
        yield None if state == 'pass' else ('main moved after the deploy test suite passed: '
                                            'it runs again on the new main')


# -- the run --------------------------------------------------------------------------------

def start(repo, n, head, main, run=None, now=None):
    """Start the suite of PR n at head in its own transient user unit (as deploy.start: a
    restart of a swarm unit cannot kill it). Returns a note line. A start that fails is a
    recorded 'error', so a later look tries again."""
    now = time.time() if now is None else now
    with _store() as d:
        for key in [k for k, r in d.items() if now - float(r.get('at') or 0) > KEEP]:
            d.pop(key)
        other = running(now)  # again, under the store lock: two callers never both start
        if other:
            return f"no suite started for {_key(repo, n)}: {other} runs"
        old = d.get(_key(repo, n)) or {}
        same = old.get('head') == head and old.get('main') == main
        rec = {'head': head, 'main': main, 'status': 'queued', 'at': now, 'run': uuid.uuid4().hex,
               'tries': (int(old.get('tries') or 0) if same else 0) + 1}
        d[_key(repo, n)] = rec
    live = deploy.live_path()
    from .gatelock import detached_env
    env = detached_env(os.environ, deploy.FORWARD)
    env.update(PYTHONPATH=live, PATH=os.environ.get('PATH', '/usr/bin:/bin'), SWARM_FLOW_LIVE=live,
               SWARM_DEPLOY_STATE=str(deploy.state_dir()))
    unit = f"{UNIT_PREFIX}{int(n)}-{head[:12]}-{int(now)}"
    python = deploy.suite_python()
    rc, out = (1, NO_PYTHON) if not python else (run or deploy.run_cmd)(
        ['systemd-run', '--user', '--quiet', '--collect', f'--unit={unit}', f'--working-directory={live}',
         *(f'--setenv={k}={v}' for k, v in sorted(env.items())),
         python, '-m', 'tangentswarm.mergesuite', 'run', '--repo', repo, '--pr', str(int(n)), '--head', head,
         '--run', rec['run']],
        timeout=60)
    if rc:
        with _store() as d:  # a systemd-run that timed out can have started the unit: its record stays
            if d.get(_key(repo, n)) == rec:
                d[_key(repo, n)] = dict(rec, status='error', detail=f"the unit did not start: {out[-200:]}")
        return f"the suite of {_key(repo, n)} did not start: {out[-200:]}"
    return f"suite of {_key(repo, n)} at {head[:8]} started (unit {unit})"


def merged_commit(d, n, head):
    """(commit, main, why) for deploy.Deploy d: the commit of head merged onto the main of now.
    commit is None on a conflict. The fetch has its own refs and leaves FETCH_HEAD alone: a deploy
    that runs at the same time reads it."""
    ours, theirs = 'refs/merge-suite/main', f'refs/merge-suite/pr-{int(n)}'
    rc, out = fetchretry.retry(
        lambda: d.git('fetch', '--quiet', '--no-tags', '--no-write-fetch-head', 'origin',
                      f'+refs/heads/main:{ours}', f'+refs/pull/{int(n)}/head:{theirs}', timeout=120),
        lambda r: r[1] if r[0] else '', d.sleep)
    if rc:
        raise RuntimeError(f"git fetch failed: {out[-300:]}")
    main, now = d.rev(ours), d.rev(theirs)
    if not main or now != head:
        raise RuntimeError(f"cannot test {head[:8]}: main is {main}, the PR head is {now}")
    rc, out = d.git('merge-tree', '--write-tree', main, head)
    if rc == 1:
        return None, main, out[-600:]
    tree = out.split()[0] if out.strip() else ''
    if rc or not SHA_RE.match(tree):
        raise RuntimeError(f"git merge-tree failed (exit {rc}): {out[-300:]}")
    rc, out = d.git('-c', 'user.name=merge-suite', '-c', 'user.email=merge-suite@localhost', 'commit-tree', tree,
                    '-p', main, '-p', head, '-m', f'Test merge of #{int(n)}')
    commit = out.strip()
    if rc or not SHA_RE.match(commit):
        raise RuntimeError(f"git commit-tree failed (exit {rc}): {out[-300:]}")
    return commit, main, ''


def run(repo, n, head, d=None, wake=None, sleep=time.sleep, run_id=None):
    """Run the suite for PR n at head, record the result and wake the Ready sweep. Returns the
    record, or None when another run holds the run lock or replaced this one. run_id: the id
    that start() gave this run (None: a run by hand)."""
    for left in range(LOCK_TRIES, 0, -1):  # a look of running() holds the lock for a moment
        with _flock('merge-suite.run.lock', block=False) as free:
            if free:
                rec = _run(repo, n, head, d, run_id)
                break
        if left == 1:
            return None
        sleep(1)
    if rec is None:
        return None
    (wake or wake_sweep)(repo)  # after the run lock is free: the sweep may start the next run
    return rec


def _run(repo, n, head, d, run_id=None):
    """The run, under the run lock. Returns the record, or None when a newer start replaced it."""
    with _store() as recs:  # the claim: one lock for the look and the write (start() holds it too)
        old = recs.get(_key(repo, n)) or {}
        if run_id and (old.get('run') != run_id or old.get('status') != 'queued'):
            return None  # late: a newer start has the record, whatever its state is now
        rec = {'head': head, 'main': old.get('main') if old.get('head') == head else None, 'status': 'running',
               'at': time.time(), 'run': run_id,
               'tries': int(old.get('tries') or 1) if old.get('head') == head else 1}
        recs[_key(repo, n)] = rec
    out = ''
    try:
        if d is None:
            python = deploy.suite_python()  # a run by hand can have any Python too
            if not python:
                raise deploy.NotStarted(NO_PYTHON)
            d = deploy.Deploy(head, n, python=python, scratch=deploy.state_dir() / 'merge-suite-test')
        with d.turn():  # first the test lock: main can move while the run waits for it
            commit, rec['main'], out = merged_commit(d, n, head)
            _save(repo, n, rec)  # the main that is tested now, not the one at the start
            if commit is None:
                state = 'conflict'
            else:
                ok, out, hung, _ = d.tests(commit)
                state = 'pass' if ok else 'timeout' if hung is not None else 'fail'
                if state == 'fail' and out.startswith('git worktree add failed'):
                    state = 'error'  # the host, not the PR
    except Exception as e:
        state, out = 'error', f"{type(e).__name__}: {str(e)[:400]}"
    rec = dict(rec, status=state, detail='' if state == 'pass' else out[-2000:], at=time.time(),
               seconds=round(time.time() - rec['at']), suite=getattr(d, 'suite', None))
    if state != 'pass':
        try:
            log_path(repo, n).parent.mkdir(parents=True, exist_ok=True)
            log_path(repo, n).write_text(out)
            rec['log'] = str(log_path(repo, n))
        except OSError:
            pass  # the record has the end of the output
    _save(repo, n, rec)
    return rec


def wake_sweep(repo):
    """Queue the Ready sweep of repo's board. Never raises: the periodic sweep is the fallback."""
    from . import board, readysweep
    try:
        readysweep.queue(board.for_repo(repo).number, by='merge-suite')
    except Exception as e:
        print(f"Ready sweep not queued: {type(e).__name__}: {str(e)[:160]}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m tangentswarm.mergesuite', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['run', 'status'])
    ap.add_argument('--repo', default=deploy.REPO)
    ap.add_argument('--pr', type=int)
    ap.add_argument('--head')
    ap.add_argument('--run', help='the id that start() gave this run')
    a = ap.parse_args(argv)
    if a.cmd == 'status':
        for key, r in sorted(load().items()):
            print(f"{key} {(r.get('head') or '')[:8]} on main {(r.get('main') or '-')[:8]}: {r.get('status')} "
                  f"(try {r.get('tries')}, {r.get('seconds', '-')} s) {suiteparts.line(r.get('suite'))} {failed_line(r)}".rstrip())
        return 0
    if not a.pr or not SHA_RE.match(a.head or ''):
        ap.error('--pr and the full --head sha are needed')
    from . import board, readysweep  # noqa: F401  loaded now: a deploy can change the code on disk
    rec = run(a.repo, a.pr, a.head, run_id=a.run)
    print(json.dumps(rec))
    return 0 if rec and rec.get('status') == 'pass' else 1


if __name__ == '__main__':
    sys.exit(main())
