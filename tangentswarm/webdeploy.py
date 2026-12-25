"""The web/ part of the tangentswarm deploy: the swarm status page (tangentswarm #401).

After the deploy moved the live checkout to a new main (result 'deployed') and that main has
web/package.json, deploy.Deploy calls WebDeploy.step(deploy, target). No GitHub Actions and no
model calls: plain git, npm and systemctl.

  1. Build: a build worktree (BUILD, default <deploy state>/web-build) goes to the target.
     `npm ci` runs only when web/package-lock.json changed (or node_modules is missing), then
     `npm run build:root` and `npm run build:server`. VITE_WEB_SHA is the target sha.
  2. Publish: web/dist-root is copied to a new release dir under RELEASES (default
     <ROOT parent>/web-releases), with version.json ({sha, tree, built_at}) and a
     <meta name="swarm-web-sha"> in index.html. Then the nginx root ROOT (default
     ~/ver/swarm-status-page/dist-root) becomes a symlink to it: a new symlink is renamed over
     the old one, so nginx sees the old build or the new one, never a mix. The previous
     releases stay (KEEP in all) for a rollback by hand. A ROOT that is still a real directory
     (the first run) is moved into RELEASES as pre-deploy-<time> first.
  3. Server: web/dist-server/server.mjs is copied (atomically) into the live checkout's
     web/dist-server/server.mjs. The status server unit runs that file. The unit is restarted
     (RESTART, default `sudo -n systemctl restart swarm-status-page`) only when the bundle
     differs from the one the last good restart loaded. A failed copy or restart is tried again
     on the next deploy, with no new build while the build tree still holds the bundle.
  4. A failed build or publish keeps the previous build served. It is reported once per web
     tree (and a failed restart once per bundle), through the deploy's report.
  5. The served web sha is in the deploy log row ('web'), in STATE and at /version.json.

STATE (default <deploy state>/web.json) holds what is live: the served sha and web tree, the
release dir, the lockfile id of the last good `npm ci`, and the bundle hashes. It is written
only after the step it records has succeeded, atomically, under the deploy lock.

Settings (environment, passed on to the deploy unit like every SWARM_* variable):
  SWARM_WEB_ROOT      the nginx root (a symlink the deploy owns); 'off' turns the web step off
  SWARM_WEB_RELEASES  the release dirs (nginx must be able to read them)
  SWARM_WEB_BUILD     the build worktree
  SWARM_WEB_RESTART   the restart command; 'off' never restarts
  SWARM_WEB_KEEP      the releases to keep (default 3)
  SWARM_WEB_BUILD_TIMEOUT  s for each npm command (default 900)
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import time
from pathlib import Path

from . import localcfg

DEFAULT_ROOT = localcfg.WORKTREES_TEXT + '/swarm-status-page/dist-root'
DEFAULT_RESTART = 'sudo -n systemctl restart swarm-status-page'
RELEASE_RE = re.compile(r'^[0-9a-f]{12}-\d+$')


def _env(name, default=''):
    return os.environ.get(name, default).strip()


def from_env(state_dir):
    """The WebDeploy the settings ask for, or None when SWARM_WEB_ROOT is 'off'."""
    root = _env('SWARM_WEB_ROOT') or DEFAULT_ROOT
    if root.lower() == 'off':
        return None
    root = Path(os.path.expanduser(root))
    restart = _env('SWARM_WEB_RESTART') or DEFAULT_RESTART
    return WebDeploy(
        root=root,
        releases=Path(os.path.expanduser(_env('SWARM_WEB_RELEASES') or str(root.parent / 'web-releases'))),
        build=Path(os.path.expanduser(_env('SWARM_WEB_BUILD') or str(Path(state_dir) / 'web-build'))),
        state=Path(state_dir) / 'web.json',
        restart=None if restart.lower() == 'off' else shlex.split(restart),
        keep=int(_env('SWARM_WEB_KEEP') or 3),
        timeout=int(_env('SWARM_WEB_BUILD_TIMEOUT') or 900))


def file_hash(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def write_json(path, data):
    """Temp file plus rename: a reader sees the old file or the new one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + '\n')
    os.replace(tmp, path)


def public_dirs(path):
    """mkdir -p path with every directory it creates 0755 whatever the umask, so nginx
    (www-data) can pass through it (Codex on PR #402). Existing parents are not changed."""
    path = Path(path)
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for p in reversed(missing):
        p.mkdir(exist_ok=True)
        os.chmod(p, 0o755)


def copy_atomic(src, dst):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)


class WebDeploy:
    def __init__(self, root, releases, build, state, restart=None, keep=3, timeout=900, now=time.time):
        self.root, self.releases, self.build = Path(root), Path(releases), Path(build)
        self.state_path = Path(state)
        self.restart_argv = list(restart) if restart else None
        self.keep = max(2, int(keep))  # the live release and the one before it, at least
        self.timeout = timeout
        self.now = now

    # -- state ------------------------------------------------------------------------------
    def read_state(self):
        try:
            data = json.loads(self.state_path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, st, **changes):
        st.update(changes)
        write_json(self.state_path, st)

    def served(self):
        """The release dir ROOT points to now, or None."""
        try:
            return Path(os.readlink(self.root)) if self.root.is_symlink() else None
        except OSError:
            return None

    # -- the step ---------------------------------------------------------------------------
    def step(self, d, target):
        """Build, publish and restart for target (the live checkout is on it now). d is the
        deploy.Deploy: its runner, git and report. Never raises. Returns the log row part."""
        out = {'sha': target, 'result': None, 'detail': ''}
        try:
            self._step(d, target, out)
        except Exception as e:  # the web/ step never fails the deploy of the swarm itself
            out['result'] = 'error'
            out['detail'] = f"{type(e).__name__}: {str(e)[:300]}"
            self.report_failure(d, out, self.read_state(), out.get('tree') or target)
        st = self.read_state()
        out['served'] = st.get('sha')
        return out

    def _step(self, d, target, out):
        if d.git('cat-file', '-e', f'{target}:web/package.json')[0]:
            out['result'] = 'no-web'
            return
        tree = self.blob(d, f'{target}:web')
        lock = self.blob(d, f'{target}:web/package-lock.json')
        out['tree'] = tree
        st = self.read_state()
        served = self.served()
        if (st.get('tree') == tree and served is not None and served.is_dir()
                and served == Path(st.get('release', '')) and self.bundle_at_hand(d, st)):
            out['result'] = 'unchanged'
        else:
            if not self.build_and_publish(d, target, tree, lock, st, out):
                return
        self.server(d, st, out)

    def paths(self, d):
        return self.build / 'web' / 'dist-server' / 'server.mjs', Path(d.live) / 'web' / 'dist-server' / 'server.mjs'

    def bundle_at_hand(self, d, st):
        """True when the served tree's server bundle (want_server) is installed, or the build
        still holds it to install. Else the tree is built again (Codex on PR #402)."""
        want = st.get('want_server')
        built, live = self.paths(d)
        return not want or want in (file_hash(live), file_hash(built))

    def blob(self, d, spec):
        rc, text = d.git('rev-parse', '--verify', '--quiet', spec)
        if rc or not text.strip():
            raise RuntimeError(f"git rev-parse {spec} failed")
        return text.strip().splitlines()[-1]

    def build_and_publish(self, d, target, tree, lock, st, out):
        why = self.build_tree(d, target, lock, st)
        if why:
            out['result'] = 'build-failed'
            out['detail'] = why
            self.report_failure(d, out, st, tree)
            return False
        web = self.build / 'web'
        release = self.publish(web / 'dist-root', target, tree)
        prev = self.swap(release)
        # want_server: the bundle that goes with this page; it is installed in server(), and
        # a failed install is tried again on the next deploy, even with the same tree
        self.save(st, sha=target, tree=tree, release=str(release), published_at=self.stamp(),
                  failed_tree=None, want_server=file_hash(self.build / 'web' / 'dist-server' / 'server.mjs'))
        out['result'] = 'published'
        out['release'] = str(release)
        out['prev_release'] = str(prev) if prev else None
        self.prune(release, prev)
        return True

    def build_tree(self, d, target, lock, st):
        """None when web/dist-root and web/dist-server/server.mjs were built, else why not."""
        why = self.checkout(d, target)
        if why:
            return why
        web = self.build / 'web'
        env = dict(os.environ, VITE_WEB_SHA=target)
        if lock != st.get('lock') or not (web / 'node_modules').is_dir():
            self.save(st, lock=None)  # node_modules is in flux until npm ci succeeds
            rc, text = d._run(['npm', 'ci', '--no-audit', '--no-fund'], cwd=str(web), env=env,
                              timeout=self.timeout)
            if rc:
                return f"npm ci failed (exit {rc}): {text[-600:]}"
            self.save(st, lock=lock)
        for script in ('build:root', 'build:server'):
            rc, text = d._run(['npm', 'run', script], cwd=str(web), env=env, timeout=self.timeout)
            if rc:
                return f"npm run {script} failed (exit {rc}): {text[-600:]}"
        for need in (web / 'dist-root' / 'index.html', web / 'dist-server' / 'server.mjs'):
            if not need.is_file():
                return f"the build has no {need.relative_to(self.build)}"
        return None

    def checkout(self, d, target):
        """The build worktree at target, clean but for node_modules (kept for the next build)."""
        b = str(self.build)
        if (self.build / '.git').exists():
            rc, text = d._run(['git', '-C', b, 'checkout', '--quiet', '--detach', '--force', target], timeout=300)
            if rc == 0:
                rc, text = d._run(['git', '-C', b, 'clean', '-ffdxq', '-e', 'node_modules'], timeout=300)
                if rc == 0:
                    return None
        d.drop_tree(self.build)
        self.build.parent.mkdir(parents=True, exist_ok=True)
        rc, text = d.git('worktree', 'add', '--detach', b, target)
        return f"git worktree add {b} failed: {text[-300:]}" if rc else None

    def stamp(self):
        from .deploy import et_now
        return et_now(self.now())

    def publish(self, dist, target, tree):
        """A new release dir with the static build, its version.json and the sha meta tag."""
        public_dirs(self.releases)
        os.chmod(self.releases, 0o755)  # the deploy's own dir: nginx must pass through it
        name = f"{target[:12]}-{int(self.now() * 1000)}"
        release = self.releases / name
        tmp = self.releases / f".{name}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.copytree(dist, tmp)
        write_json(tmp / 'version.json', {'sha': target, 'tree': tree, 'built_at': self.stamp()})
        index = tmp / 'index.html'
        html = index.read_text()
        meta = f'<meta name="swarm-web-sha" content="{target}">'
        html = re.sub(r'(<head[^>]*>)', lambda m: m.group(1) + meta, html, count=1) if '<head' in html \
            else meta + html
        index.write_text(html)
        for p in [tmp, *tmp.rglob('*')]:  # nginx (www-data) reads it, whatever the umask
            os.chmod(p, 0o755 if p.is_dir() else 0o644)
        os.rename(tmp, release)
        return release

    def swap(self, release):
        """ROOT -> release, atomically. Returns the release ROOT pointed to before, or None."""
        # read ROOT again right before the swap: a first run finds the old real directory
        if self.root.exists() and not self.root.is_symlink():
            if not self.root.is_dir():
                raise RuntimeError(f"{self.root} is a file, not a directory or a symlink")
            old = self.releases / f"pre-deploy-{int(self.now())}"
            os.rename(self.root, old)
            prev = old
        else:
            prev = self.served()
        public_dirs(self.root.parent)
        link = self.root.with_name(f".{self.root.name}.{os.getpid()}.swap")
        if link.is_symlink() or link.exists():
            link.unlink()
        os.symlink(release, link)
        os.replace(link, self.root)
        return prev

    def prune(self, current, prev):
        """Keep the KEEP newest releases, always the live one and the one before it."""
        rels = sorted((p for p in self.releases.iterdir() if p.is_dir() and RELEASE_RE.match(p.name)),
                      key=lambda p: int(p.name.split('-')[1]), reverse=True)
        live = self.served()
        keep = {Path(current), *(p for p in (prev, live) if p)}
        for p in rels[self.keep:]:
            if p not in keep:
                shutil.rmtree(p, ignore_errors=True)

    def server(self, d, st, out):
        """Put the built server bundle in the live checkout; restart the unit when the bundle
        differs from the one the last good restart loaded."""
        built, live = self.paths(d)
        want = st.get('want_server')
        if want and file_hash(live) != want:
            if file_hash(built) != want:
                raise RuntimeError(f"the build has no server bundle {want[:12]} to install")
            copy_atomic(built, live)
        if want and st.get('server') != want:
            self.save(st, server=want)  # recorded after the copy succeeded
        if not st.get('server') or st.get('server') == st.get('restarted'):
            out['restart'] = 'not-needed'
            return
        if not self.restart_argv:
            out['restart'] = 'off'
            return
        # read the bundle again right before the restart: restart for what is on disk
        if file_hash(live) != st.get('server'):
            out['restart'] = 'failed'
            out['detail'] = f"{live} is not the published bundle: not restarted"
            self.report_restart(d, out, st)
            return
        rc, text = d._run(self.restart_argv, timeout=120)
        if rc:
            out['restart'] = 'failed'
            out['detail'] = f"{' '.join(self.restart_argv)} failed (exit {rc}): {text[-300:]}"
            self.report_restart(d, out, st)
            return
        self.save(st, restarted=st['server'], restart_failed=None)
        out['restart'] = 'done'

    # -- reports (once each) ----------------------------------------------------------------
    def report_failure(self, d, out, st, tree):
        if st.get('failed_tree') == tree:
            return
        self.save(st, failed_tree=tree)
        d.report(f"swarm status page: the web/ build of {out['sha'][:8]} failed; nginx keeps serving "
                 f"{(st.get('sha') or 'the previous build')[:8]}. {out['detail'][-500:]}")

    def report_restart(self, d, out, st):
        if st.get('restart_failed') == st.get('server'):
            return
        self.save(st, restart_failed=st.get('server'))
        d.report(f"swarm status page: the new web/ server of {out['sha'][:8]} is in place but the "
                 f"restart failed. {out['detail'][-400:]}")
