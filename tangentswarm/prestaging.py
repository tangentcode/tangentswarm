"""swarm-prestaging: build and smoke test the next staging version first, then redeploy
staging without taking it down (tangentswarm #209; it carries #121).

Michal (2026-12-05 3:02 PM ET): "we have a mock staging area where we make sure all that
works, and then redeploy staging. ... the more important thing is we don't take down
staging. We don't introduce a lag." He approved the build on tcode, in a second checkout
and on a second port (#121, 1:59 PM ET).

  1. Pre-staging. A separate checkout (PRESTAGING_DIR) and port (PORT). Its commit is
     main + every Human Review PR + every open Ready PR + the ONE candidate (the first
     Merging PR in the pick order), merged in that order (compose). A merge with a
     conflict or a conflict marker is refused (flow.merge_commit): that PR is left out,
     never half-merged.
  2. Smoke test (smoke). The commit is checked out in pre-staging, built (BUILD) and
     started on PORT (START); each page in PAGES must answer. Throwaway data dirs only
     (DATA), never the staging or prod data. A failure finds the PR that caused it
     (culprit: the longest passing prefix of the merge chain): that card goes to In
     Progress with the failure (Flow.fail), and pre-staging is built again without it.
  3. Fast redeploy (publish). Only a tree that passed the smoke test reaches origin work
     (a fast-forward commit with that tree; Flow.push_work refuses any other tree while
     pre-staging is on). The push starts the staging deploy (deploy-hook-reconcile.service,
     tangentswarm #618); it builds in its own checkout
     while staging keeps serving, then swaps the docroot. After it, the served .deploy-sha
     must be the pushed commit (confirm).
  4. Next-version branch. A PR that does not merge cleanly onto the PRs before it gets
     <branch>-premerge from the merged state (Flow.premerge_one); its worker resolves it there,
     and the next run takes the resolved preview tip.
  5. Stay current. After every merge to main swarm-promoted starts a run (kick): the new
     main + the Human Review and Ready PRs, smoke tested and redeployed. A Human Review PR
     that no longer merges cleanly gets its preview branch in the same way (4).

SWARM_PRESTAGING=1 turns it on (default off until the column routing of #210 lands). Off:
Flow.push_work pushes as before, and swarm-promoted starts no run.

    swarm-prestaging run [--dry-run]   one rebuild, smoke test and redeploy, in this process
    swarm-prestaging start             the same in its own transient user unit
    swarm-prestaging status            the last run and the smoke results
"""
import argparse
import contextlib
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import board, gatelock, localcfg
from .proc import signal_group
from .runners import TEST_RULE  # tangentswarm #746

HOME = Path.home()
PRESTAGING_DIR = os.path.expanduser(os.environ.get('SWARM_PRESTAGING_DIR', str(
    localcfg.path('prestaging', 'dir', default=localcfg.WORKTREES / f'{localcfg.MAIN_NAME}-prestaging'))))
PORT = int(os.environ.get('SWARM_PRESTAGING_PORT', '6893'))  # staging's ptw-api is 6793
APP = localcfg.env_or('SWARM_PRESTAGING_APP', 'prestaging', 'app')
BUILD = localcfg.env_or('SWARM_PRESTAGING_BUILD', 'prestaging', 'build', default='npx vite build')
START = localcfg.env_or('SWARM_PRESTAGING_START', 'prestaging', 'start')
# "PATH" answers below 400 (a redirect counts); "PATH=CODE" answers exactly CODE
PAGES = localcfg.env_words('SWARM_PRESTAGING_PAGES', 'prestaging', 'pages', default=('/',))
BUILD_TIMEOUT = int(os.environ.get('SWARM_PRESTAGING_BUILD_TIMEOUT', '900'))
START_TIMEOUT = int(os.environ.get('SWARM_PRESTAGING_START_TIMEOUT', '60'))
MAX_LOAD = float(os.environ.get('SWARM_PRESTAGING_MAX_LOAD', '6'))  # #121: keep an eye on tcode's load
MAX_BUILDS = int(os.environ.get('SWARM_PRESTAGING_MAX_BUILDS', '6'))  # smoke tests per run
DEPLOY_WAIT = int(os.environ.get('SWARM_PRESTAGING_DEPLOY_WAIT', '1800'))  # s for the served .deploy-sha
STATE = Path(os.environ.get('SWARM_PRESTAGING_STATE',
                            str(HOME / '.local' / 'state' / 'swarm-flow' / 'prestaging.json')))
DATA = Path(os.environ.get('SWARM_PRESTAGING_DATA', str(STATE.with_name('prestaging-data'))))
LOCK = STATE.with_name('prestaging.lock')
HOST_LOCK = localcfg.env_or('SWARM_PRESTAGING_HOST_LOCK', 'prestaging', 'host_lock',
                            default=str(STATE.with_name('prestaging-host.lock')))  # one vite build at a time
SMOKE_LOCK = STATE.with_name('prestaging-smoke.lock')  # the one checkout, build output and port
PENDING = STATE.with_name('prestaging.pending')  # a run was asked for: holds the time it is due
DEFER = int(os.environ.get('SWARM_PRESTAGING_DEFER', '300'))  # s before a put-off run is tried again
TIP_REF = 'refs/swarm-prestaging/tip'
MAIN_REF = 'refs/swarm-prestaging/main'
UNIT_PREFIX = 'prestaging-'
KEEP = 50  # smoke results kept in STATE
FAIL_TTL = int(os.environ.get('SWARM_PRESTAGING_FAIL_TTL', '1800'))  # s a failed result is kept (a pass stays)


def enabled():
    return os.environ.get('SWARM_PRESTAGING', '0') == '1' and bool(START)


# ---------------------------------------------------------------------------
# state

def load_state(path=None):
    try:
        d = json.loads(Path(path or STATE).read_text())
    except (OSError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


def save_state(d, path=None):
    """Write the state file whole (atomic replace). A caller that changes what it read uses
    update_state, so no other writer's change is lost."""
    path = Path(path or STATE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # one per writer
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True) + '\n')
    tmp.replace(path)


@contextlib.contextmanager
def state_lock(path=None):
    """Codex on PR #229: every read-modify-write of the pre-staging state (the smoke results,
    the last run, the pending mark) holds this lock, in every process. Short; it blocks."""
    lock = Path(path or STATE)
    lock = lock.with_name(lock.name + '.lock')
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def update_state(change, path=None):
    """Read the state, change(d) it in place and write it, under state_lock."""
    with state_lock(path):
        d = load_state(path)
        change(d)
        save_state(d, path)


def smoked(tree, path=None, now=None):
    """The kept smoke result of a tree: {'ok', 'why', 'at'} or None. A failure is kept only
    FAIL_TTL s, so a passing chance (a busy port, a flaky start) is not lost for good."""
    r = (load_state(path).get('smoked') or {}).get(tree)
    if r and not r.get('ok') and (time.time() if now is None else now) - r.get('at', 0) > FAIL_TTL:
        return None
    return r


def keep_smoke(tree, ok, why, now=None, path=None):
    def change(d):
        s = d.get('smoked') or {}
        s[tree] = dict(ok=bool(ok), why=why or '', at=time.time() if now is None else now)
        d['smoked'] = dict(sorted(s.items(), key=lambda kv: kv[1].get('at', 0))[-KEEP:])
    update_state(change, path)


# ---------------------------------------------------------------------------
# 1. the queue and the merge chain

def queue(cols, active=None):
    """(base, candidate): the Human Review PRs, then the open Ready PRs (no drafts), each in
    the pick order; the candidate is the first Merging PR in the pick order (or None)."""
    def order(key):
        ps = [p for p in cols.get(key, []) if p.get('state', 'OPEN') == 'OPEN' and not p.get('draft')]
        return sorted(ps, key=lambda p: board.pick_key(p, active))
    staging = order(board.STAGING)
    return order(board.HUMAN_REVIEW) + order(board.READY), (staging[0] if staging else None)


def smoke_text(n, reason):
    """The relay of a PR that the pre-staging smoke test rejects."""
    return (f"Coordinator: #{n} left Merging: {reason}. Pre-staging is rebuilt without it, so it does not reach "
            f"staging. Fix the root cause. {TEST_RULE} Then push, and report the head commit.")


class Chain:
    """The result of compose: main, then one commit per merged PR, in order.
    merged: [(PR card, the tip merged, the commit after it)]; left: [(PR card, why)]."""
    def __init__(self, main):
        self.main, self.merged, self.left = main, [], []

    @property
    def tip(self):
        return self.merged[-1][2] if self.merged else self.main

    def prefix(self, k):
        """The commit with only the first k merged PRs."""
        return self.merged[k - 1][2] if k else self.main

    def key(self):
        return ' '.join([self.main[:12]] + [f"#{p['number']}@{p['head'][:12]}" for p, _, _ in self.merged])

    def names(self):
        return ', '.join(f"#{p['number']}" for p, _, _ in self.merged) or 'none'


def compose(f, scratch, main, prs, skip=()):
    """Merge each PR in prs onto main, in order (flow.merge_commit: refused on a conflict
    and on a conflict marker). A PR that does not merge cleanly goes through
    f.premerge_one onto the chain so far: a resolved preview tip of its worker is used, else a
    reset <branch>-premerge holds the chain for its worker and the PR is left out (never
    half-merged). skip: PR numbers left out on purpose (a failed smoke test)."""
    from . import flow
    c = Chain(main)
    for p in prs:
        n = p['number']
        if n in skip:
            continue
        if not f.have(scratch, p['head']):
            c.left.append((p, f"head {p['head'][:8]} is not in the scratch repo"))
            continue
        cur = c.tip
        if f.ancestor(scratch, p['head'], cur):
            c.merged.append((p, p['head'], cur))  # already in (main has it)
            continue
        why = []
        nxt = flow.merge_commit(scratch, cur, p['head'], f"pre-staging: + #{n} ({p.get('branch') or 'head'})", why=why)
        tip = p['head']
        if nxt is None:
            tip = f.premerge_one(p, scratch, (c.key(), cur, None))
            nxt = tip and f.onto(scratch, cur, tip, f"pre-staging: + #{n} (pre-merged tip)")
        if not nxt:
            rec = flow.load_premerge().get(str(n)) or {}
            where = f"; its worker resolves it on {rec['vbranch']}" if rec.get('vbranch') else ''
            c.left.append((p, f"does not merge cleanly onto {c.key()}: {(why or ['conflict'])[0]}{where}"))
            continue
        c.merged.append((p, tip, nxt))
    return c


# ---------------------------------------------------------------------------
# 2. the smoke test

def run_cmd(cmd, cwd, env=None, timeout=300, popen=subprocess.Popen):
    """(returncode, output tail). Never raises. Codex on PR #229: the command runs in its own
    session (process group), and on a timeout the whole group is stopped and reaped before
    this returns, so no build child goes on writing in the checkout after the locks are let go."""
    try:
        proc = popen(cmd, cwd=cwd, env=env, shell=isinstance(cmd, str), stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, text=True, start_new_session=True)
    except OSError as e:
        return 127, f"{type(e).__name__}: {e}"
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop(proc)
        with contextlib.suppress(Exception):
            proc.communicate(timeout=5)
        return 124, f"timed out after {timeout}s"
    return proc.returncode, (out or '').strip()[-1500:]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def http_status(url, timeout=10):
    """The HTTP status of a GET of url (no redirect is followed), or 0 when it does not answer."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(url, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError, ValueError):
        return 0


def page_problem(page, status):
    """None if status is what page wants ("PATH": below 400; "PATH=CODE": CODE), else why."""
    path, _, want = page.partition('=')
    if status == 0:
        return f"GET {path}: no answer"
    if want and str(status) != want:
        return f"GET {path} -> {status} (want {want})"
    if not want and status >= 400:
        return f"GET {path} -> {status}"
    return None


def server_env(port, data=None):
    """The pre-staging server's environment: throwaway data dirs under DATA only."""
    data = Path(data or DATA)
    env = dict(os.environ, APP=APP, PORT=str(port), PYTHONUNBUFFERED='1')
    for k, sub in (('FS_ROOT', 'fs'), ('FS_UPLOAD_DIR', 'uploads'), ('FS_LOCK_DIR', 'locks'), ('DB_ROOT', 'db'),
                   ('STT_TAKE_DIR', 'take-jobs')):
        (data / sub).mkdir(parents=True, exist_ok=True)
        env[k] = str(data / sub)
    return env


class Smoke:
    """Check out a commit in pre-staging, build it, start it on PORT, check PAGES, stop it.
    Every outside call is injectable so a test runs without a network or a real build."""
    def __init__(self, path=None, port=None, run=run_cmd, get=http_status, popen=subprocess.Popen,
                 sleep=time.sleep, clock=time.monotonic, load=None, state=None, data=None):
        self.path, self.port = path or PRESTAGING_DIR, port or PORT
        self.run, self.get, self.popen, self.sleep, self.clock = run, get, popen, sleep, clock
        self.load = load or (lambda: os.getloadavg()[0])
        self.state, self.data = state, data

    def checkout(self, scratch, sha):
        """Put sha (a commit of the scratch repo) in the pre-staging checkout. Ignored files
        (node_modules, .env.local) stay; tracked and untracked files follow sha."""
        if not os.path.isdir(os.path.join(self.path, '.git')) and not os.path.isfile(os.path.join(self.path, '.git')):
            return f"no pre-staging checkout at {self.path} (git clone the platform repo there once)"
        from . import flow
        flow.git(scratch, 'update-ref', TIP_REF, sha)
        for argv in (['git', '-C', self.path, 'fetch', '--no-tags', '--quiet', scratch.dir, f'+{TIP_REF}:{TIP_REF}'],
                     ['git', '-C', self.path, 'checkout', '--quiet', '--detach', '--force', sha],
                     ['git', '-C', self.path, 'clean', '-fdq']):
            rc, out = self.run(argv, cwd=self.path, timeout=300)
            if rc:
                return f"{' '.join(argv[3:5])} failed: {out[-200:]}"
        return None

    def __call__(self, scratch, sha, tree):
        """(ok, why) for sha, kept per tree: the same tree is never built twice. Codex on PR
        #229: the whole checkout, build, start, check and keep runs under SMOKE_LOCK, so a
        swarm-prestaging run and a Flow.push_work never share the checkout or the port."""
        kept = smoked(tree, self.state)
        if kept is not None:
            return kept['ok'], kept['why'] or 'passed before'
        with smoke_lock(BUILD_TIMEOUT + START_TIMEOUT + 300) as got:
            if not got:  # not a result: nothing is kept
                return None, 'another pre-staging smoke test is running'
            kept = smoked(tree, self.state)  # the other one may have tested this tree
            if kept is not None:
                return kept['ok'], kept['why'] or 'passed before'
            load = self.load()
            if load > MAX_LOAD:  # not a result: nothing is kept, the next run tries again
                return None, f"{localcfg.HOST} load {load:.1f} is over {MAX_LOAD:g}: no build now"
            try:
                why = self.checkout(scratch, sha) or self.build_and_check()
            except Deferred as e:  # not a result: nothing is kept, the run is put off
                return None, str(e)
            keep_smoke(tree, why is None, why, path=self.state)
        return why is None, why or 'passed'

    def build_and_check(self):
        with host_lock(BUILD_TIMEOUT):
            rc, out = self.run(BUILD, cwd=self.path, env=dict(os.environ, APP=APP), timeout=BUILD_TIMEOUT)
        if rc:
            return f"build failed (rc={rc}): {' '.join(out.split())[-300:]}"
        if self.get(f"http://127.0.0.1:{self.port}/"):  # another server would answer for us
            return f"port {self.port} is busy before the start: not a smoke test of this build"
        try:
            proc = self.popen(START.format(port=self.port), cwd=self.path, shell=True, start_new_session=True,
                              env=server_env(self.port, self.data), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        except OSError as e:
            return f"start failed: {e}"
        try:
            return self.check_pages(proc)
        finally:
            stop(proc)

    def check_pages(self, proc):
        base, end, why = f"http://127.0.0.1:{self.port}", self.clock() + START_TIMEOUT, None
        while True:
            if proc.poll() is not None:
                return f"the server exited (rc={proc.returncode}) before the pages answered"
            bad = [x for x in (page_problem(pg, self.get(base + pg.partition('=')[0])) for pg in PAGES) if x]
            if not bad:
                return None
            why = '; '.join(bad)
            if self.clock() >= end:
                return f"pages did not answer within {START_TIMEOUT}s: {why}"
            self.sleep(2)


def stop(proc):
    """Stop a process started in its own session (the server, a build) and every process of
    that group, and reap it. A group member left after the leader exits is stopped too."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        signal_group(proc.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=10)
    # the leader may be gone while a child that ignores SIGTERM still writes: kill the group
    with contextlib.suppress(ProcessLookupError, PermissionError):
        signal_group(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


@contextlib.contextmanager
def smoke_lock(wait, path=None, sleep=None, clock=None):
    """Hold SMOKE_LOCK (waiting up to wait s). Yields True when held, False on a timeout."""
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    path = Path(path or SMOKE_LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        end = clock() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if clock() >= end:
                    yield False
                    return
                sleep(5)
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Deferred(Exception):
    """The smoke test cannot run now (a lock stays busy): not a result, nothing is kept."""


@contextlib.contextmanager
def host_lock(wait, path=None, sleep=None, clock=None):
    """The host's one-vite-build-at-a-time lock (ptw-staging-deploy and redeploy.sh take it),
    held exclusive for the build. No lock file at all: no host deploy here, no lock. Codex on
    PR #229: a lock file this user cannot open, or one still busy after wait s, raises
    Deferred: the build never runs beside another one."""
    sleep, clock = sleep or time.sleep, clock or time.monotonic
    path = path or HOST_LOCK
    try:
        f = open(path)
    except FileNotFoundError:
        yield
        return
    except OSError as e:
        raise Deferred(f"cannot open the host build lock {path}: {e.strerror}")
    with f:
        end = clock() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if clock() >= end:
                    raise Deferred(f"the host build lock {path} is still busy after {wait}s (another deploy builds)")
                sleep(5)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(f, fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# 3. the served .deploy-sha

def site_sha_file(g=None):
    from . import stagingdeploy
    sites = (g or {}).get('SITES') if hasattr(g or {}, 'get') else None
    if sites and stagingdeploy.SITE in sites:
        return sites[stagingdeploy.SITE][1]
    return localcfg.text('staging', 'deploy_sha')


def read_served(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''


def confirm(sha, read, wait=None, sleep=time.sleep, clock=time.monotonic):
    """(ok, served): the served .deploy-sha becomes sha within wait s (file reads only)."""
    end = clock() + (DEPLOY_WAIT if wait is None else wait)
    while True:
        served = read()
        if served == sha:
            return True, served
        if clock() >= end:
            return False, served
        sleep(10)


# ---------------------------------------------------------------------------
# the run

class Prestaging:
    def __init__(self, f, smoke=None, out=print, dry_run=False, read=None, wait=None):
        self.f, self.out, self.dry = f, out, dry_run
        # Michal (through MethBot on PR #229): a Human Review or Merging PR that conflicts gets its
        # preview-branch relay too (rules 4 and 5), and keeps its place
        f.vn_cols = (board.READY, board.HUMAN_REVIEW, board.STAGING)
        self.smoke = smoke or Smoke()
        self.read = read or (lambda: read_served(site_sha_file(f.g)))
        self.wait = wait
        self.builds = 0
        self.reread = None  # run(): the columns read again (the queue check at publish)
        self.deferred = False  # Codex on PR #229: the run was put off; try it again after DEFER s
        self.rejected_heads = {}  # {PR: the head this run sent back}

    def tree(self, scratch, sha):
        from . import flow
        return flow.git(scratch, 'rev-parse', f'{sha}^{{tree}}').stdout.strip()

    def test(self, scratch, sha):
        """The smoke result of sha. Codex on PR #229: only a real build counts against
        MAX_BUILDS, never a kept result, so a put-off culprit search goes on from where it
        stopped (the kept results) and does not stop at the same prefix again."""
        tree = self.tree(scratch, sha)
        if smoked(tree) is None:
            self.builds += 1
        return self.smoke(scratch, sha, tree)

    def culprit(self, scratch, c):
        """The PR whose merge breaks the smoke test: the first one after the longest passing
        prefix of the chain (the candidate first, as it is last). (index, why) or (None, why)
        when main alone fails or the run is out of builds."""
        w = ''
        for k in range(len(c.merged) - 1, -1, -1):
            if self.builds >= MAX_BUILDS:
                self.deferred = True
                return None, f"out of smoke tests ({MAX_BUILDS} in one run)"
            ok, w = self.test(scratch, c.prefix(k))
            if ok is None:
                self.deferred = True
                return None, w
            if ok:
                return k, None
        return None, f"main {c.main[:8]} alone fails the smoke test: {w}"

    def reject(self, p, why):
        n = p['number']
        reason = f"the pre-staging smoke test fails with it: {why}"
        text = smoke_text(n, reason)
        self.f.fail(p, reason, relay='smoke', text=text)

    def main_now(self, scratch):
        """origin main now (a fetch into the scratch repo; no 60 s cache)."""
        from . import flow
        flow.git(scratch, 'fetch', '--no-tags', '--quiet', self.f.g['origin_url'](), f'+refs/heads/main:{MAIN_REF}')
        return flow.git(scratch, 'rev-parse', MAIN_REF).stdout.strip()

    @staticmethod
    def tokens(prs):
        return [f"#{p['number']}@{p['head']}" for p in prs]

    def snapshot(self, scratch, cols):
        """(main, the queue, origin work) that a composition is built from."""
        base, cand = queue(cols, board.active_fast_track())
        prs = base + ([cand] if cand else [])
        return dict(main=self.main_now(scratch), queue=self.tokens(prs), work=self.f.fetch_work(scratch)), prs

    def run(self, cols, scratch, reread=None, max_stale=3):
        """Rebuild, smoke test, publish. Codex on PR #229: the publish checks under the gate
        lock that main, the queue and origin work are still those of the snapshot; when one
        moved (a pull pushed work meanwhile) it does not publish the old tree over it: the
        run reads the columns again (reread) and builds again. Returns a dict for STATE['last']."""
        reread = reread or (lambda: cols)
        self.reread = reread
        rejected, stale = [], 0
        while True:
            snap, prs = self.snapshot(scratch, cols)
            last = self.build(scratch, snap, prs, rejected)
            if last.get('result') != 'stale':
                return dict(last, rejected=rejected)
            stale += 1
            self.out(f"the snapshot is stale ({last['why']}): build again")
            if stale >= max_stale:
                self.deferred = True  # the next run tries again
                return dict(last, result='not-deployed', rejected=rejected)
            cols = reread()

    def build(self, scratch, snap, prs, rejected):
        """Compose, smoke test, drop a breaking PR and compose again, publish."""
        main = snap['main']
        # a PR rejected in this run stays out only at the head that failed (a new head is tried)
        skip = {p['number'] for p in prs if self.rejected_heads.get(p['number']) == p['head']}
        while True:
            # Codex on PR #229: a pre-merge kept for this pass may carry a PR dropped since
            # (a preview tip built on it): look at each PR again on the new base
            self.f._premerged, self.f._fm = {}, {}
            c = compose(self.f, scratch, main, prs, skip)
            for p, why in c.left:
                self.out(f"left out #{p['number']}: {why}")
            self.out(f"pre-staging {c.tip[:8]} = main {main[:8]} + {c.names()}")
            if self.dry:
                return dict(result='dry-run', tip=c.tip, prs=c.names())
            if self.builds >= MAX_BUILDS:
                self.deferred = True
                return dict(result='not-deployed', tip=c.tip, why=f"out of smoke tests ({MAX_BUILDS} in one run)")
            ok, why = self.test(scratch, c.tip)
            if ok is None:  # a high load or a busy smoke lock: not a result
                self.deferred = True
                return dict(result='waiting', tip=c.tip, why=why)
            if ok:
                break
            self.out(f"smoke test FAILED on {c.tip[:8]}: {why}")
            k, w = self.culprit(scratch, c)
            if k is None:  # staging keeps what it serves
                return dict(result='not-deployed', tip=c.tip, why=w or why)
            p = c.merged[k][0]
            with gatelock.gate_lock('swarm-prestaging reject'):
                # Codex on PR #229: the card may have a new head or another column by now: then
                # its old failure is not a reason to send it back; build again from fresh columns
                moved = self.card_moved(p)
                if moved:
                    return dict(result='stale', tip=c.tip, why=moved)
                self.out(f"#{p['number']} breaks the smoke test: it goes back to In Progress; rebuild without it")
                self.reject(p, why)
            skip.add(p['number'])
            rejected.append(p['number'])
            self.rejected_heads[p['number']] = p['head']
        return self.publish(scratch, c, snap, prs)

    def card_moved(self, p):
        """Why PR p of the snapshot is not as it was (a new head, another column, off the
        board), or None. Read from fresh columns (reread); without reread: None."""
        reread = getattr(self, 'reread', None)
        if reread is None:
            return None
        now = next((q for col in reread().values() for q in col if q['number'] == p['number']), None)
        if now is None:
            return f"#{p['number']} left the queue"
        if now.get('head') != p['head']:
            return f"#{p['number']} has a new head {str(now.get('head'))[:8]}"
        if now.get('col') != p.get('col'):
            return f"#{p['number']} moved to {now.get('col')}"
        return None

    def moved(self, scratch, snap, prs):
        """Why the snapshot is stale now, or None (read under the gate lock)."""
        now = dict(main=self.main_now(scratch), work=self.f.fetch_work(scratch))
        for k in ('main', 'work'):
            if now[k] != snap[k]:
                return f"origin {k} moved {snap[k][:8]} -> {now[k][:8]}"
        reread = getattr(self, 'reread', None)
        if reread is not None:
            base, cand = queue(reread(), board.active_fast_track())
            q = self.tokens(base + ([cand] if cand else []))
            if q != snap['queue']:
                return f"the queue changed ({' '.join(t.split('@')[0] for t in q) or 'empty'})"
        return None

    def publish(self, scratch, c, snap, prs):
        """Push a work commit with the tree of c.tip (a fast-forward) and confirm the served
        .deploy-sha. The push goes through Flow.push_work under the gate lock, and only while
        main and origin work are still those of the snapshot (moved)."""
        from . import flow
        with gatelock.gate_lock('swarm-prestaging publish'):
            why = self.moved(scratch, snap, prs)
            if why:
                return dict(result='stale', tip=c.tip, why=why)
            work = snap['work']
            if self.tree(scratch, work) == self.tree(scratch, c.tip):
                sha = work
                self.out(f"{flow.WORK} {work[:8]} already has this tree: no push")
            else:
                sha = self.f.work_commit(scratch, work, c.tip, [t for _, t, _ in c.merged],
                                         f"Staging: {flow.WORK} = pre-staging (main + {c.names()})\n\n"
                                         f"swarm-prestaging, smoke tested, main {c.main}.")
                if sha is None or not self.f.push_work(scratch, sha, f"pre-staging: {c.names()}"):
                    return dict(result='not-deployed', tip=c.tip, why=f"{flow.WORK} was not pushed")
        ok, served = confirm(sha, self.read, wait=self.wait)
        self.out(f"served .deploy-sha {served[:8] or 'none'}: " + ('the new version is live' if ok else
                 f"NOT {sha[:8]} after the wait; staging keeps serving the old version"))
        return dict(result='deployed' if ok else 'deploy-late', tip=c.tip, work=sha, served=served)


@contextlib.contextmanager
def run_lock(path=None):
    """One pre-staging run at a time. Raises BlockingIOError when one runs."""
    path = Path(path or LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def run_once(dry_run=False, out=print, one=None, max_runs=5):
    """Run until no run is pending. Codex on PR #229: a run asked for while one is going
    (a merge to main during a build) is not lost: it marks PENDING and exits; the going run
    sees the mark after it lets go of the lock and runs again with a fresh read of main and
    the columns. A caller that finds the lock held raises BlockingIOError."""
    one = one or _one_run
    rc, runs = 0, 0
    while True:
        try:
            with run_lock():
                if not dry_run:  # Codex on PR #229: a dry run builds nothing, so it takes no request
                    PENDING.unlink(missing_ok=True)  # this run reads main and the columns now
                try:
                    rc = one(dry_run, out)
                except Exception:
                    if not dry_run:
                        mark_pending(DEFER)  # Codex on PR #229: a failed run is not lost
                    raise
                runs += 1
        except BlockingIOError:
            if runs:  # another process took the lock and does the pending run
                return rc
            if not dry_run:
                mark_pending()
            raise
        if dry_run or not pending_due() or runs >= max_runs:
            return rc  # a put-off run (due later) is started by swarm-promoted (retry_pending)
        out('a run was asked for during this one: run again')


def _one_run(dry_run, out):
    from . import flow
    f = flow.Flow(dry_run=dry_run, out=out)
    _, cols = f.columns()
    with f.g['ScratchRepo']() as scratch:
        ps = Prestaging(f, out=out, dry_run=dry_run)
        last = ps.run(cols, scratch, reread=lambda: f.columns()[1])
    if ps.deferred and not dry_run:  # Codex on PR #229: a put-off run is kept, tried again after DEFER s
        mark_pending(DEFER)
        last = dict(last, retry_in=DEFER)
    for line in f.did + f.notes:
        out(line)
    if not dry_run:
        update_state(lambda d: d.update(last=dict(last, at=time.time())))
    out(f"result: {last['result']}" + (f" ({last['why']})" if last.get('why') else ''))
    return 0 if last['result'] in ('deployed', 'dry-run', 'waiting') else 1


def kick(why, run=None):
    """swarm-promoted after a merge to main: start a run in its own transient user unit (a
    run already going is enough: it reads main at its start or the next kick starts one).
    Returns a note line; never raises."""
    if not enabled():
        return None
    live = os.path.realpath(os.path.expanduser(os.environ.get('SWARM_FLOW_LIVE') or str(localcfg.live_checkout())))
    env = gatelock.detached_env(os.environ)  # Codex on PR #229: the unit holds no lock of its caller
    env.update(PYTHONPATH=live, PATH=os.environ.get('PATH', '/usr/bin:/bin'))
    unit = f"{UNIT_PREFIX}{int(time.time())}"
    argv = ['systemd-run', '--user', '--quiet', '--collect', f'--unit={unit}', f'--working-directory={live}',
            *(f'--setenv={k}={v}' for k, v in sorted(env.items())), sys.executable, '-m', 'tangentswarm.prestaging', 'run']
    try:
        r = (run or subprocess.run)(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        mark_pending()  # swarm-promoted starts it again (retry_pending)
        return f"pre-staging run did not start: {e}"
    if r.returncode:
        mark_pending()  # swarm-promoted starts it again (retry_pending)
        return f"pre-staging run did not start: {((r.stderr or '') + (r.stdout or '')).strip()[-200:]}"
    return f"pre-staging run started ({why}; unit {unit})"


def mark_pending(delay=0, now=None):
    """Keep a run request, due after delay s. An earlier due time already kept stays (a
    request for now is never put off by a deferred one)."""
    due = (time.time() if now is None else now) + delay
    with contextlib.suppress(OSError), state_lock():  # Codex on PR #229: read and write as one step
        old = pending_at()
        if old is not None and old <= due:
            return
        PENDING.parent.mkdir(parents=True, exist_ok=True)
        tmp = PENDING.with_name(f"{PENDING.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(f"{due!r}\n")  # exact: a rounded-up time is not due yet
        tmp.replace(PENDING)  # a reader never sees a half-written time


def pending_at():
    """When the kept run request is due (epoch s), or None when there is none."""
    try:
        text = PENDING.read_text().strip()
    except OSError:
        return None
    try:
        return float(text)
    except ValueError:
        return 0.0  # an older empty mark: due now


def pending_due(now=None):
    at = pending_at()
    return at is not None and at <= (time.time() if now is None else now)


def running(path=None):
    """True when a pre-staging run holds the run lock."""
    try:
        with run_lock(path):
            return False
    except BlockingIOError:
        return True


def retry_pending(now=None):
    """Start a run when one is pending and due (PENDING) and none is going. A note, or None."""
    if not enabled() or not pending_due(now) or running():
        return None
    return kick('a pending run')


def status(out=print):
    d = load_state()
    last = d.get('last')
    out('last run: ' + (json.dumps(last, sort_keys=True) if last else 'none'))
    for tree, r in list((d.get('smoked') or {}).items())[-10:]:
        out(f"smoke {tree[:8]}: {'pass' if r.get('ok') else 'FAIL'} {r.get('why', '')[:120]}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-prestaging', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['run', 'start', 'status'])
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    if a.cmd == 'status':
        return status()
    if a.cmd == 'start':
        print(kick('by hand') or 'pre-staging is off (SWARM_PRESTAGING=1 turns it on)')
        return 0
    if not enabled() and not a.dry_run:
        print('pre-staging is off (SWARM_PRESTAGING=1 turns it on)')
        return 0
    try:
        return run_once(dry_run=a.dry_run)
    except BlockingIOError:
        print('busy: another pre-staging run is going; it runs again after it ends (pending)')
        return 75
    except gatelock.Busy as e:
        print(f"busy: {e}; the next kick tries again")
        return gatelock.EXIT_BUSY
    except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
        print(f"swarm-prestaging error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
