"""tangentswarm #401: the deploy builds and publishes web/ (the swarm status page) after it moved
the live checkout. A fake runner stands in for git, npm and systemctl and writes the build
output to tmp_path: no network, no real nginx root, no real restart."""
import json
import os
from pathlib import Path

import pytest

from tangentswarm import deploy as D
from tangentswarm import webdeploy as WD

OLD, NEW, MERGED = 'a' * 40, 'b' * 40, 'c' * 40


class Web:
    """The web/ commands. trees/locks: the web tree and lockfile id per target sha."""

    def __init__(self, tmp_path, has_web=True, server='server v1', fail=(), restart_rc=0):
        self.live = tmp_path / 'live'
        (self.live / 'web').mkdir(parents=True, exist_ok=True)
        self.has_web, self.server, self.fail, self.restart_rc = has_web, server, set(fail), restart_rc
        self.trees, self.locks = {}, {}
        self.calls = []

    def tree(self, sha, tree, lock='lock1'):
        self.trees[sha], self.locks[sha] = tree, lock

    def __call__(self, argv, cwd=None, env=None, timeout=None):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if argv[0] == 'git':
            where, a = argv[2], argv[3:]
            if a[0] == 'cat-file':
                return (0 if self.has_web else 128), ''
            if a[0] == 'rev-parse' and ':web' in a[-1]:
                sha, path = a[-1].split(':', 1)
                return 0, (self.trees[sha] if path == 'web' else self.locks[sha])
            if a[:2] == ['worktree', 'add']:
                b = Path(a[-2])
                (b / 'web').mkdir(parents=True, exist_ok=True)
                (b / '.git').write_text('gitdir: x\n')
                return 0, ''
            return 0, ''
        if argv[0] == 'npm':
            web = Path(cwd)
            step = argv[-1] if argv[1] == 'run' else 'ci'
            if step in self.fail:
                return 1, f'npm {step} broke'
            if step == 'ci':
                (web / 'node_modules').mkdir(exist_ok=True)
            elif step == 'build:root':
                (web / 'dist-root' / 'assets').mkdir(parents=True, exist_ok=True)
                (web / 'dist-root' / 'index.html').write_text(f"<html><head><title>s</title></head>"
                                                              f"<body>{env['VITE_WEB_SHA']}</body></html>")
                (web / 'dist-root' / 'assets' / 'a.js').write_text('js')
            elif step == 'build:server':
                (web / 'dist-server').mkdir(exist_ok=True)
                (web / 'dist-server' / 'server.mjs').write_text(self.server)
            return 0, ''
        if argv[:2] == ['sudo', '-n'] or argv[0] == 'restart-status':
            return self.restart_rc, '' if self.restart_rc == 0 else 'sudo: a password is required'
        raise AssertionError(f"unexpected command {argv}")

    def did(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]

    def npm(self):
        return [c[-1] if c[1] == 'run' else 'ci' for c in self.did('npm')]

    def restarts(self):
        return self.did('restart-status')


class FakeDeploy:
    """The part of deploy.Deploy that the web step uses."""

    def __init__(self, fake, sha=MERGED):
        self.sha, self.live, self._run = sha, str(fake.live), fake
        self.reports = []

    def git(self, *args, timeout=300):
        return self._run(['git', '-C', self.live, *args], timeout=timeout)

    def drop_tree(self, tree):
        import shutil
        shutil.rmtree(tree, ignore_errors=True)

    def report(self, why):
        self.reports.append(why)
        return 'reported'


def web(tmp_path, clock=None, **kw):
    clock = clock or iter(range(1000, 10 ** 6, 10))
    args = dict(root=tmp_path / 'site' / 'dist-root', releases=tmp_path / 'site' / 'web-releases',
                build=tmp_path / 'state' / 'web-build', state=tmp_path / 'state' / 'web.json',
                restart=['restart-status'], keep=3, now=lambda: next(clock))
    args.update(kw)
    return WD.WebDeploy(**args)


def test_a_new_web_tree_is_built_published_and_the_server_restarted(tmp_path):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    out = w.step(d, NEW)
    assert out['result'] == 'published' and out['restart'] == 'done' and out['served'] == NEW
    assert f.npm() == ['ci', 'build:root', 'build:server']
    # the nginx root is a symlink to a release with the build, version.json and the sha meta tag
    assert w.root.is_symlink() and Path(out['release']) == Path(os.readlink(w.root))
    assert json.loads((w.root / 'version.json').read_text())['sha'] == NEW
    html = (w.root / 'index.html').read_text()
    assert f'<meta name="swarm-web-sha" content="{NEW}">' in html and (w.root / 'assets' / 'a.js').is_file()
    assert oct((w.root / 'index.html').stat().st_mode & 0o777) == oct(0o644)
    # the server bundle is in the live checkout, where the unit runs it
    assert (f.live / 'web' / 'dist-server' / 'server.mjs').read_text() == 'server v1'
    assert len(f.restarts()) == 1 and d.reports == []
    st = w.read_state()
    assert st['sha'] == NEW and st['tree'] == 'tree1' and st['lock'] == 'lock1' and st['restarted'] == st['server']


def test_a_deploy_that_does_not_change_web_builds_and_restarts_nothing(tmp_path):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    f.tree(MERGED, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    w.step(d, NEW)
    f.calls.clear()
    out = w.step(d, MERGED)  # also a duplicate run of one target
    assert out['result'] == 'unchanged' and out['restart'] == 'not-needed' and out['served'] == NEW
    assert f.npm() == [] and f.restarts() == []


def test_npm_ci_runs_only_when_the_lockfile_changed(tmp_path):
    f = Web(tmp_path)
    f.tree(OLD, 'tree1', 'lock1')
    f.tree(NEW, 'tree2', 'lock1')
    f.tree(MERGED, 'tree3', 'lock2')
    w, d = web(tmp_path), FakeDeploy(f)
    w.step(d, OLD)
    f.calls.clear()
    w.step(d, NEW)
    assert f.npm() == ['build:root', 'build:server']
    f.calls.clear()
    w.step(d, MERGED)
    assert f.npm() == ['ci', 'build:root', 'build:server']


def test_the_server_restarts_only_when_its_bundle_changed(tmp_path):
    f = Web(tmp_path)
    f.tree(OLD, 'tree1')
    f.tree(NEW, 'tree2')
    f.tree(MERGED, 'tree3')
    w, d = web(tmp_path), FakeDeploy(f)
    w.step(d, OLD)
    out = w.step(d, NEW)  # a page change only: same bundle
    assert out['result'] == 'published' and out['restart'] == 'not-needed' and len(f.restarts()) == 1
    f.server = 'server v2'
    out = w.step(d, MERGED)
    assert out['restart'] == 'done' and len(f.restarts()) == 2
    assert (f.live / 'web' / 'dist-server' / 'server.mjs').read_text() == 'server v2'


def test_the_previous_release_stays_and_old_ones_are_pruned_to_keep(tmp_path):
    f = Web(tmp_path)
    shas = [f"{i:x}" * 40 for i in range(1, 6)]
    for i, s in enumerate(shas):
        f.tree(s, f'tree{i}')
    w, d = web(tmp_path, keep=2), FakeDeploy(f)
    rels = []
    for s in shas:
        out = w.step(d, s)
        rels.append(Path(out['release']))
        if len(rels) > 1:
            assert Path(out['prev_release']) == rels[-2] and rels[-2].is_dir()
    left = sorted(p for p in w.releases.iterdir() if WD.RELEASE_RE.match(p.name))
    assert left == sorted(rels[-2:]) and Path(os.readlink(w.root)) == rels[-1]


@pytest.mark.parametrize('broken', ['ci', 'build:root', 'build:server'])
def test_a_failed_build_keeps_the_previous_build_served_and_is_reported_once(tmp_path, broken):
    f = Web(tmp_path)
    f.tree(OLD, 'tree0', 'lock0')
    f.tree(NEW, 'tree1', 'lock1')
    f.tree(MERGED, 'tree1', 'lock1')
    w, d = web(tmp_path), FakeDeploy(f)
    first = w.step(d, OLD)
    f.fail = {broken}
    out = w.step(d, NEW)
    assert out['result'] == 'build-failed' and broken in out['detail'] and out['served'] == OLD
    assert Path(os.readlink(w.root)) == Path(first['release']) and (w.root / 'index.html').is_file()
    assert len(d.reports) == 1 and 'keeps serving' in d.reports[0]
    out = w.step(d, MERGED)  # the same web tree fails again: tried again, not reported again
    assert out['result'] == 'build-failed' and len(d.reports) == 1
    assert w.read_state()['sha'] == OLD and len(f.restarts()) == 1


def test_a_failed_npm_ci_is_not_recorded_so_the_next_build_runs_it_again(tmp_path):
    f = Web(tmp_path, fail={'ci'})
    f.tree(NEW, 'tree1')
    f.tree(MERGED, 'tree2')
    w, d = web(tmp_path), FakeDeploy(f)
    (w.build / 'web' / 'node_modules').mkdir(parents=True)  # a half install from the failed run
    (w.build / '.git').write_text('gitdir: x\n')
    w.step(d, NEW)
    assert w.read_state().get('lock') is None
    f.fail = set()
    f.calls.clear()
    out = w.step(d, MERGED)
    assert out['result'] == 'published' and f.npm()[0] == 'ci'


def test_a_failed_restart_is_reported_once_and_tried_again_without_a_build(tmp_path):
    f = Web(tmp_path, restart_rc=1)
    f.tree(NEW, 'tree1')
    f.tree(MERGED, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    out = w.step(d, NEW)
    assert out['result'] == 'published' and out['restart'] == 'failed'
    st = w.read_state()
    assert st.get('restarted') is None and len(d.reports) == 1 and 'restart failed' in d.reports[0]
    f.calls.clear()
    out = w.step(d, MERGED)  # still failing: no second report
    assert out['restart'] == 'failed' and len(d.reports) == 1 and f.npm() == []
    f.restart_rc = 0
    out = w.step(d, MERGED)
    assert out['result'] == 'unchanged' and out['restart'] == 'done' and f.npm() == []
    assert w.read_state()['restarted'] == w.read_state()['server']


def test_a_bundle_changed_on_disk_before_the_restart_is_not_restarted_as_published(tmp_path, monkeypatch):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    real = WD.copy_atomic

    def copy_then_hand_edit(src, dst):  # someone writes the bundle between the install and the restart
        real(src, dst)
        Path(dst).write_text('changed by hand')
    monkeypatch.setattr(WD, 'copy_atomic', copy_then_hand_edit)
    out = w.step(d, NEW)
    assert out['restart'] == 'failed' and f.restarts() == [] and 'not the published bundle' in out['detail']
    assert w.read_state().get('restarted') is None


def test_a_bundle_changed_by_hand_is_installed_again_from_the_build(tmp_path):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    w.step(d, NEW)
    live = f.live / 'web' / 'dist-server' / 'server.mjs'
    live.write_text('changed by hand')
    f.calls.clear()
    out = w.step(d, NEW)
    assert out['result'] == 'unchanged' and live.read_text() == 'server v1' and f.npm() == []


def test_a_failed_server_install_is_tried_again_with_the_same_web_tree(tmp_path, monkeypatch):
    # Codex on PR #402: the page of v2 was published, the copy of server v2 failed once
    f = Web(tmp_path)
    f.tree(OLD, 'tree1')
    f.tree(NEW, 'tree2')
    f.tree(MERGED, 'tree2')
    w, d = web(tmp_path), FakeDeploy(f)
    w.step(d, OLD)
    f.server = 'server v2'
    real = WD.copy_atomic
    monkeypatch.setattr(WD, 'copy_atomic', lambda src, dst: (_ for _ in ()).throw(OSError('disk full')))
    out = w.step(d, NEW)
    assert out['result'] == 'error' and len(d.reports) == 1 and len(f.restarts()) == 1
    live = f.live / 'web' / 'dist-server' / 'server.mjs'
    assert live.read_text() == 'server v1' and w.read_state()['tree'] == 'tree2'
    monkeypatch.setattr(WD, 'copy_atomic', real)
    f.calls.clear()
    out = w.step(d, MERGED)  # the same web tree: no build, but the install and the restart
    assert out['result'] == 'unchanged' and out['restart'] == 'done' and f.npm() == []
    assert live.read_text() == 'server v2' and len(f.restarts()) == 1
    st = w.read_state()
    assert st['server'] == st['restarted'] == st['want_server'] == WD.file_hash(live)


def test_a_lost_build_of_an_uninstalled_bundle_builds_the_tree_again(tmp_path, monkeypatch):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    f.tree(MERGED, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    # tangentswarm #530: never monkeypatch.undo(): it undoes the conftest isolation of the live state too
    with monkeypatch.context() as m:
        m.setattr(WD, 'copy_atomic', lambda src, dst: (_ for _ in ()).throw(OSError('disk full')))
        w.step(d, NEW)
    import shutil
    shutil.rmtree(w.build / 'web' / 'dist-server')  # the build tree lost the bundle
    f.calls.clear()
    out = w.step(d, MERGED)
    assert out['result'] == 'published' and 'build:server' in f.npm() and out['restart'] == 'done'


def test_the_release_dirs_are_traversable_by_nginx_under_umask_077(tmp_path):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    w, d = web(tmp_path, root=tmp_path / 'site' / 'new' / 'dist-root',
               releases=tmp_path / 'site' / 'new' / 'rel' / 'web-releases'), FakeDeploy(f)
    old = os.umask(0o077)
    try:
        out = w.step(d, NEW)
    finally:
        os.umask(old)
    assert out['result'] == 'published'
    for p in (w.releases, w.releases.parent, w.root.parent, Path(out['release']), Path(out['release']) / 'assets'):
        assert p.stat().st_mode & 0o005 == 0o005, p
    assert (w.root / 'index.html').stat().st_mode & 0o004


def test_the_first_run_moves_the_old_real_root_aside_and_links_the_release(tmp_path):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    w.root.mkdir(parents=True)
    (w.root / 'index.html').write_text('old hand build')
    out = w.step(d, NEW)
    assert out['result'] == 'published' and w.root.is_symlink()
    (old,) = [p for p in w.releases.iterdir() if p.name.startswith('pre-deploy-')]
    assert (old / 'index.html').read_text() == 'old hand build' and Path(out['prev_release']) == old


def test_a_root_changed_by_hand_since_the_last_publish_is_published_again(tmp_path):
    f = Web(tmp_path)
    f.tree(NEW, 'tree1')
    f.tree(MERGED, 'tree1')
    w, d = web(tmp_path), FakeDeploy(f)
    w.step(d, NEW)
    os.unlink(w.root)
    w.root.mkdir()  # someone put a real directory back
    f.calls.clear()
    out = w.step(d, MERGED)
    assert out['result'] == 'published' and w.root.is_symlink() and f.npm() == ['build:root', 'build:server']


def test_a_main_without_web_package_json_does_nothing(tmp_path):
    f = Web(tmp_path, has_web=False)
    w, d = web(tmp_path), FakeDeploy(f)
    out = w.step(d, NEW)
    assert out['result'] == 'no-web' and f.did('npm') == [] and not w.root.exists() and d.reports == []


def test_an_error_in_the_web_step_is_reported_and_never_raises(tmp_path):
    f = Web(tmp_path)  # no tree for NEW: rev-parse raises in the fake
    w, d = web(tmp_path), FakeDeploy(f)
    out = w.step(d, NEW)
    assert out['result'] == 'error' and len(d.reports) == 1


def test_from_env_reads_the_settings_and_off_turns_it_off(tmp_path, monkeypatch):
    monkeypatch.setenv('SWARM_WEB_ROOT', str(tmp_path / 'r' / 'dist-root'))
    monkeypatch.setenv('SWARM_WEB_RESTART', 'restart-status now')
    monkeypatch.setenv('SWARM_WEB_KEEP', '5')
    monkeypatch.delenv('SWARM_WEB_RELEASES', raising=False)
    w = WD.from_env(tmp_path / 'state')
    assert w.root == tmp_path / 'r' / 'dist-root' and w.releases == tmp_path / 'r' / 'web-releases'
    assert w.restart_argv == ['restart-status', 'now'] and w.keep == 5
    assert w.state_path == tmp_path / 'state' / 'web.json' and w.build == tmp_path / 'state' / 'web-build'
    monkeypatch.setenv('SWARM_WEB_RESTART', 'off')
    assert WD.from_env(tmp_path).restart_argv is None
    monkeypatch.setenv('SWARM_WEB_ROOT', 'off')
    assert WD.from_env(tmp_path) is None


def test_the_test_run_never_points_at_the_real_root_or_restart():
    w = WD.from_env(D.state_dir())
    assert '/ver/swarm-status-page/' not in str(w.root) and w.restart_argv is None


# -- inside deploy.Deploy ----------------------------------------------------------------------
from tests.test_deploy import Fake  # noqa: E402


class Both(Fake):
    """test_deploy's Fake for the swarm deploy, Web for the web/ commands."""

    def __init__(self, webfake, **kw):
        super().__init__(**kw)
        self.web = webfake

    def __call__(self, argv, cwd=None, env=None, timeout=None, watch=None):
        argv = [str(a) for a in argv]
        if argv[0] == 'npm' or argv[0] == 'restart-status' or (
                argv[0] == 'git' and (argv[3] == 'cat-file' or ':web' in argv[-1] or argv[2] != self.live_dir
                                      or argv[3:5] == ['worktree', 'add'] and 'web-build' in argv[-2])):
            return self.web(argv, cwd=cwd, env=env, timeout=timeout)
        return super().__call__(argv, cwd=cwd, env=env, timeout=timeout, watch=watch)


def deploy_with_web(tmp_path, **kw):
    wf = Web(tmp_path)
    wf.tree(NEW, 'tree1')
    f = Both(wf, **kw)
    f.live_dir = str(wf.live)
    reports = []
    w = web(tmp_path)
    d = D.Deploy(MERGED, pr=120, live=str(wf.live), run=f, sleep=lambda s: None, python='/venv/python',
                 report=lambda why, key, pr: reports.append((why, key, pr)) or 'reported',
                 scratch=tmp_path / 'scratch', web=w)
    return d.run(), reports, wf, w


def test_a_deployed_main_publishes_web_and_logs_the_served_sha(tmp_path, capsys):
    row, reports, wf, w = deploy_with_web(tmp_path)
    assert row['result'] == 'deployed' and row['web']['result'] == 'published' and row['web']['served'] == NEW
    assert reports == [] and w.root.is_symlink()
    (logged,) = D.read_log()
    assert logged['web']['served'] == NEW
    D.main(['log'])
    assert f"web=published@{NEW[:8]}" in capsys.readouterr().out


def test_a_web_build_failure_keeps_the_swarm_deploy_deployed(tmp_path):
    wf = Web(tmp_path, fail={'build:root'})
    wf.tree(NEW, 'tree1')
    f = Both(wf)
    f.live_dir = str(wf.live)
    reports = []
    d = D.Deploy(MERGED, pr=120, live=str(wf.live), run=f, sleep=lambda s: None, python='/venv/python',
                 report=lambda why, key, pr: reports.append((why, key, pr)) or 'reported',
                 scratch=tmp_path / 'scratch', web=web(tmp_path))
    row = d.run()
    assert row['result'] == 'deployed' and row['web']['result'] == 'build-failed'
    assert len(reports) == 1 and reports[0][1] == f'deploy:{MERGED}'


@pytest.mark.parametrize('kw', [dict(tests=(False,)), dict(check=(False, True)), dict(head=NEW)])
def test_no_web_step_when_the_swarm_deploy_did_not_deploy(tmp_path, kw):
    row, reports, wf, w = deploy_with_web(tmp_path, **kw)
    assert row['result'] != 'deployed' and 'web' not in row and wf.did('npm') == [] and not w.root.exists()
