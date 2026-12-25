"""Deploy platform main on tcode after a merge, with no GitHub Actions (tangentswarm #830).

swarm-platform-main.service (deploy/, a user unit) runs `swarm-platform-main run`. The
[deploy_on_merge] entry of tangentcode/platform starts it (repodeploy.py): swarm-webhook at each
merge into main, and swarm-promoted's reconcile pass when a webhook was missed. It replaces the
jobs of platform's .github/workflows/redeploy.yml for main, in the same order:

    main           redeploy, then check-live-sha.sh make.minneron.com
    auth-minneron  redeploy
    ceo-main       redeploy, then check-live-sha.sh web.ceomatic.com
    auth-ceomatic  redeploy
    avo-main       redeploy, then check-live-sha.sh web.minavo.app and check-site-auth.sh

Rules:
  - The sha is the head of origin main, read at the start of the run, not the sha of the event.
    A late or repeated event deploys nothing old.
  - A failed target never stops the later ones.
  - Each redeploy is `sudo -n -u michal redeploy-entry.sh TARGET SHA`: the root-owned host entry
    of platform (#976). It checks that the sha is on origin/main, and runs redeploy.sh of that
    sha under the host lock and its own 30 min limit. This process has no other right on the host.
  - The check scripts come from the deployed sha (git show), and run in the plain platform clone.
  - The outcome of each target is recorded after its checks, per repo and sha. The unit fails when
    a target failed, so repodeploy starts it again (SWARM_REPO_DEPLOY_TRIES); that run does only
    the targets that are not ok yet.
  - A 'config check fail' line (platform #1228: for example the node of web-avo-api.service cannot
    run public-url-check.mts) is a fault of the host setup. A new build cannot fix it, so the same
    sha is not built again for it. After the host is fixed: `swarm-platform-main run --force`.
  - Each failure wakes swarmbot once per sha and set of failed targets, with the cause.
  - One run at a time (a lock); a second one exits 75 and changes nothing.

    swarm-platform-main run [--force]   deploy origin main now (--force: every target again)
    swarm-platform-main status          the recorded outcome of the last sha
"""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import config, localcfg

REPO = localcfg.MAIN_REPO
ENTRY = localcfg.text('platform_main', 'entry')       # the deploy script of the host
DEPLOY_USER = localcfg.text('platform_main', 'user')  # sudo runs it as this user
SHA = '{sha}'


def targets():
    """[platform_main] targets: ((target, ((check script, *arguments), ...)), ...) in run order.
    An argument {sha} is the deployed sha. A wrong shape raises: a target must not lose its check."""
    out = []
    for t in config.get('platform_main', 'targets', default=[]) or []:
        checks = t.get('checks', []) if isinstance(t, dict) else None
        if not isinstance(checks, list) or not isinstance(t.get('name'), str) or not t['name'] or not all(
                isinstance(c, list) and c and all(isinstance(x, str) for x in c) for c in checks):
            raise ValueError(f'[platform_main] targets: each needs a name and a list of checks (got {t!r})')
        out.append((t['name'], tuple(tuple(c) for c in checks)))
    return tuple(out)


TARGETS = targets()
DEPLOY_TIMEOUT = int(os.environ.get('SWARM_PLATFORM_MAIN_TIMEOUT', '2400'))  # s; the entry stops itself first
CHECK_TIMEOUT = int(os.environ.get('SWARM_PLATFORM_MAIN_CHECK_TIMEOUT', '300'))
KILL_GRACE = 60  # s from SIGTERM (sudo passes it on; redeploy.sh restores the docroot) to SIGKILL
FETCH_RETRY = 5  # s
BUSY = 75
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
CONFIG_RE = re.compile(r'config check fail: .*')


def state_dir():
    from . import deploy
    return deploy.state_dir()


def state_path():
    return state_dir() / 'platform-main.json'


def clone():
    from . import localtests
    return str(localtests.checkout(REPO))


def run_cmd(argv, cwd=None, timeout=300):
    """(rc, whole output). Never raises. The output is also printed (the journal keeps it). A
    timeout sends SIGTERM first: SIGKILL on sudo would leave the deploy running with no parent."""
    with tempfile.TemporaryFile() as f:
        try:
            p = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)
        except OSError as e:
            return 127, f"{type(e).__name__}: {e}"
        late = ''
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            rc, late = 124, f"\ntimed out after {timeout}s"
            p.terminate()
            try:
                p.wait(timeout=KILL_GRACE)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        f.seek(0)
        out = f.read().decode('utf-8', 'replace') + late
    if out.strip():
        print(out.rstrip(), flush=True)
    return rc, out


def git_cmd(argv, timeout=300):
    """(rc, stdout), or (rc, stderr) on an error. Never raises. Not printed: a warning on stderr
    must not get into the text of a script, and a script is not a log line."""
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, f"{type(e).__name__}: {e}"
    return r.returncode, r.stderr if r.returncode else r.stdout


def read_state():
    """{sha, targets: {target: {result, why, at}}} of the last sha, or {}."""
    try:
        d = json.loads(state_path().read_text()).get(REPO)
    except (OSError, ValueError, AttributeError):
        return {}
    return d if isinstance(d, dict) and isinstance(d.get('targets'), dict) else {}


def write_state(d):
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({REPO: d}, indent=1, sort_keys=True))
    os.replace(tmp, p)


def cause(out, rc):
    """The line of a failed step that names the cause: a config check line, else the last error
    line, else the last line."""
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    config = [m.group(0) for m in map(CONFIG_RE.search, lines) if m]
    if config:
        return '; '.join(dict.fromkeys(config))[:600]
    errors = [x for x in lines if x.lower().startswith(('error', 'fatal', 'sudo:'))]
    return ((errors or lines or [''])[-1] or f"exit {rc}")[:300]


def report(why, key):
    from . import alerts, webhook
    note = alerts.wake_swarmbot(why, key, kind='deploy')
    webhook.drain_posts(60)
    return note


class Runner:
    """One run. run(argv, cwd=None, timeout=...) and git(argv) -> (rc, output);
    report(why, key) -> a note."""

    def __init__(self, run=None, git=None, report=report, repo_dir=None, now=time.time, sleep=time.sleep,
                 say=print):
        self._run, self._git, self._report = run or run_cmd, git or git_cmd, report
        self.now, self.sleep, self.say = now, sleep, say
        self.dir = repo_dir or clone()

    def git(self, *args):
        return self._git(['git', '-C', self.dir, *args])

    def head(self):
        """(sha of origin main, None) after a fetch, or (None, why)."""
        fetch = ('fetch', '--quiet', 'origin', '+refs/heads/main:refs/remotes/origin/main')
        rc, out = self.git(*fetch)
        if rc:  # once more: a worker's fetch in the same clone can hold the ref lock
            self.sleep(FETCH_RETRY)
            rc, out = self.git(*fetch)
        if rc:
            return None, f"git fetch of {REPO} main failed: {cause(out, rc)}"
        rc, out = self.git('rev-parse', '--verify', 'refs/remotes/origin/main^{commit}')
        sha = out.strip()
        return (sha, None) if rc == 0 and SHA_RE.match(sha) else (None, f"origin main not read: {cause(out, rc)}")

    def check(self, sha, script, args):
        """None when the check of the deployed sha passes, else why not."""
        rc, text = self.git('show', f'{sha}:{script}')
        if rc or not text.strip():
            return f"{script} of {sha[:8]} not read: {cause(text, rc)}"
        with tempfile.TemporaryDirectory(prefix='platform-main-') as d:
            path = Path(d) / script
            path.write_text(text)
            rc, out = self._run(['bash', str(path), *(sha if a == SHA else a for a in args)],
                                cwd=self.dir, timeout=CHECK_TIMEOUT)
        return f"{script}: {cause(out, rc)}" if rc else None

    def target(self, name, checks, sha):
        """(result, why) of one target: 'ok', 'failed' or 'config' (a host setup fault)."""
        rc, out = self._run(['sudo', '-n', '-u', DEPLOY_USER, ENTRY, name, sha], timeout=DEPLOY_TIMEOUT)
        if rc:
            return ('config' if CONFIG_RE.search(out) else 'failed'), cause(out, rc)
        for script, *args in checks:
            why = self.check(sha, script, args)
            if why:
                return 'failed', why
        return 'ok', ''

    def tell(self, why, key):
        try:
            self.say(self._report(why, key))
        except Exception as e:  # a lost report never changes the recorded outcome
            self.say(f"report failed: {type(e).__name__}: {str(e)[:160]}")

    def run(self, force=False):
        """0: every target is ok. 1: one failed. BUSY: another run holds the lock."""
        p = state_path().with_suffix('.lock')
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, 'a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.say('busy: another platform main deploy runs')
                return BUSY
            return self._locked(force)

    def _locked(self, force):
        sha, err = self.head()
        if err:
            self.say(err)
            self.tell(f"platform main deploy did not start: {err}", f"platform-main:head:{int(self.now() // 3600)}")
            return 1
        st = read_state()
        if st.get('sha') != sha or force:
            st = {'sha': sha, 'targets': {}}
        done = st['targets']
        for name, checks in TARGETS:
            old = done.get(name) or {}
            if old.get('result') == 'ok':
                self.say(f"{name}: already ok at {sha[:8]}")
                continue
            if old.get('result') == 'config':
                self.say(f"{name}: not built again at {sha[:8]}, fix the host setup first: {old.get('why')}")
                continue
            self.say(f"{name}: deploy {sha[:8]}")
            result, why = self.target(name, checks, sha)
            done[name] = {'result': result, 'why': why, 'at': int(self.now())}
            write_state(st)
            self.say(f"{name}: {result} at {sha[:8]}" + (f": {why}" if why else ''))
        bad = [(n, done[n]) for n, _ in TARGETS if done[n]['result'] != 'ok']
        if not bad:
            self.say(f"platform main {sha[:8]}: every target is ok")
            return 0
        lines = [f"{n}: " + ('HOST SETUP FAULT, no retry until it is fixed (then swarm-platform-main run --force): '
                             if r['result'] == 'config' else '') + r['why'] for n, r in bad]
        self.tell(f"platform main deploy of {sha[:8]} failed: " + ' | '.join(lines),
                  f"platform-main:{sha}:" + ','.join(f"{n}={r['result']}" for n, r in bad))
        return 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-platform-main', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['run', 'status'])
    ap.add_argument('--force', action='store_true', help='deploy every target again, also the ok ones')
    a = ap.parse_args(argv)
    if a.cmd == 'run':
        lost = [k for k, v in (('entry', ENTRY), ('user', DEPLOY_USER), ('targets', TARGETS)) if not v]
        if lost:  # never a green run that deployed nothing
            print(f"swarm-platform-main: [platform_main] {', '.join(lost)} not set in {config.path()}", file=sys.stderr)
            return 2
        return Runner().run(force=a.force)
    st = read_state()
    if not st:
        print('no platform main deploy is recorded')
        return 0
    print(f"{REPO} main {st.get('sha')}")
    for name, _ in TARGETS:
        r = st['targets'].get(name) or {}
        print(f"  {name}: {r.get('result') or 'not run'}" + (f": {r['why']}" if r.get('why') else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
