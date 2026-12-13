"""tangentswarm #535: a launch clones a board repo whose plain checkout is missing.

No network: clone_url is pointed at a local bare repo."""
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from tangentswarm import p6launch as L
from tangentswarm import worktrees
from tangentswarm.worktrees import WorktreeError

B4 = 'tangentstorm/b4-gd'
TS = 'tangentcode/tangentswarm'


def sh(*argv, cwd):
    return subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def w(tmp_path, monkeypatch):
    for k, v in {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
                 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
                 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}.items():
        monkeypatch.setenv(k, v)
    seed = tmp_path / 'seed'
    seed.mkdir()
    sh('git', 'init', '-q', '-b', 'main', cwd=seed)
    (seed / 'README').write_text('hello\n')
    sh('git', 'add', '.', cwd=seed)
    sh('git', 'commit', '-q', '-m', 'base', cwd=seed)
    origins = tmp_path / 'origins'
    urls = []

    def url(repo):  # owner/name -> a local bare repo: two repos with one name stay apart
        urls.append(repo)
        return str(origins / (repo + '.git'))
    for repo in (B4, TS):
        (origins / repo.split('/')[0]).mkdir(parents=True, exist_ok=True)
        sh('git', 'clone', '-q', '--bare', str(seed), url(repo), cwd=tmp_path)
    urls.clear()
    top = tmp_path / 'ver'
    top.mkdir()
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(top))
    monkeypatch.setattr(worktrees, 'clone_url', url)
    return SimpleNamespace(top=top.resolve(), urls=urls, origins=origins, seed=seed)


def test_the_url_is_https_on_github():
    assert worktrees.clone_url(B4) == 'https://github.com/tangentstorm/b4-gd.git'


def test_a_missing_checkout_is_cloned_on_main(w):
    path = worktrees.clone_missing(B4)
    assert path == str(w.top / 'b4-gd') and w.urls == [B4]
    assert worktrees.plain_repo('b4-gd') == path
    assert sh('git', 'branch', '--show-current', cwd=path) == 'main'
    assert sh('git', 'remote', 'get-url', 'origin', cwd=path) == str(w.origins / (B4 + '.git'))
    assert worktrees.default_branch(path, network=False) == 'main'
    assert not [n for n in os.listdir(w.top) if n.endswith('.tangentswarm-clone')]


def test_an_existing_path_is_never_cloned_or_changed(w):
    here = w.top / 'b4-gd'
    here.mkdir()
    (here / 'keep.txt').write_text('mine\n')
    assert worktrees.clone_missing(B4) is None
    assert w.urls == [] and (here / 'keep.txt').read_text() == 'mine\n'
    assert sorted(os.listdir(here)) == ['keep.txt']


def test_a_dangling_link_at_the_path_is_not_cloned_over(w):
    os.symlink(str(w.top / 'nowhere'), str(w.top / 'b4-gd'))
    assert worktrees.clone_missing(B4) is None and w.urls == []


@pytest.mark.parametrize('bad', ['b4-gd', 'a/b/c', '../x/y', 'o/..', 'o/.git', 'o/x.git', '', None, 'o/a b'])
def test_a_bad_repo_name_is_refused(w, bad):
    with pytest.raises(WorktreeError, match='owner/name'):
        worktrees.clone_missing(bad)
    assert w.urls == []


def test_a_failed_clone_leaves_nothing_and_the_next_call_clones(w, monkeypatch):
    """Class 3: no checkout is recorded (no directory at the path) when the clone failed."""
    monkeypatch.setattr(worktrees, 'clone_url', lambda repo: str(w.origins / 'no-such.git'))
    with pytest.raises(WorktreeError, match='b4-gd is missing, and the clone of tangentstorm/b4-gd failed'):
        worktrees.clone_missing(B4)
    assert [n for n in os.listdir(w.top) if n != worktrees.CLONE_LOCK] == []
    monkeypatch.setattr(worktrees, 'clone_url', lambda repo: str(w.origins / (repo + '.git')))
    assert worktrees.clone_missing(B4) == str(w.top / 'b4-gd')


def test_the_leftover_of_a_killed_clone_is_replaced(w):
    left = w.top / '.b4-gd.tangentswarm-clone'
    left.mkdir()
    (left / 'half').write_text('x')
    path = worktrees.clone_missing(B4)
    assert not left.exists() and not os.path.exists(os.path.join(path, 'half'))
    assert worktrees.plain_repo('b4-gd') == path


def test_a_path_made_between_the_check_and_the_lock_is_kept(w, monkeypatch):
    """Class 1: the path is read again under the lock, right before the clone."""
    real = worktrees.fcntl.flock

    def flock(f, op):
        real(f, op)
        if op == worktrees.fcntl.LOCK_EX and not (w.top / 'b4-gd').exists():
            (w.top / 'b4-gd').mkdir()  # another caller finished its clone meanwhile
    monkeypatch.setattr(worktrees.fcntl, 'flock', flock)
    assert worktrees.clone_missing(B4) is None and w.urls == []


def test_two_callers_at_once_clone_once(w, monkeypatch):
    """Class 2: one lock across the check, the clone and the rename."""
    real, gate, calls = worktrees.git, threading.Barrier(2, timeout=5), []

    def git(args, cwd, **kw):
        if args[0] == 'clone':
            calls.append(args)
            try:
                gate.wait()  # a second clone at the same time would meet the first one here
            except threading.BrokenBarrierError:
                pass
        return real(args, cwd, **kw)
    monkeypatch.setattr(worktrees, 'git', git)
    out, errs = [], []

    def one():
        try:
            out.append(worktrees.clone_missing(B4))
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ts = [threading.Thread(target=one) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not errs and len(calls) == 1
    assert sorted(out, key=str) == [str(w.top / 'b4-gd'), None]


def test_one_name_in_two_owners_clones_the_asked_owner(w):
    """Class 4: the clone is keyed by owner/name, not by the bare name."""
    (w.origins / 'other').mkdir()
    sh('git', 'clone', '-q', '--bare', str(w.seed), str(w.origins / 'other' / 'b4-gd.git'), cwd=w.top.parent)
    path = worktrees.clone_missing(B4)
    assert sh('git', 'remote', 'get-url', 'origin', cwd=path) == str(w.origins / 'tangentstorm' / 'b4-gd.git')


# -- the launch -------------------------------------------------------------------------------

def launcher(w, repo=TS, **kw):
    return L.P6Launcher(repo, 8, 'Add the thing', sh=lambda argv, check=True: '', agent_root=str(w.top), **kw)


def test_a_launch_clones_the_missing_repo_and_goes_on(w):
    """The issue's case: ~/ver/<name> did not exist, and the launch failed with WorktreeError."""
    lau = launcher(w)
    assert not (w.top / 'tangentswarm').exists()
    assert lau.owner('add-the-thing') == 'free'  # the first git step of a launch
    assert w.urls == [TS]
    assert lau.notes == [f"cloned {TS} to {w.top / 'tangentswarm'} (the plain checkout was missing)"]
    wt = lau.worktree('add-the-thing')
    assert wt == w.top / 'tangentswarm.add-the-thing' and (wt / 'README').read_text() == 'hello\n'
    assert sh('git', 'branch', '--show-current', cwd=wt) == 'add-the-thing'
    assert w.urls == [TS] and len(lau.notes) == 1  # cloned once: the later steps find it


def test_the_worktree_step_clones_too(w):
    lau = launcher(w)
    assert lau.worktree('add-the-thing') == w.top / 'tangentswarm.add-the-thing'
    assert w.urls == [TS] and 'cloned' in lau.notes[0]


def test_a_launch_with_its_checkout_there_clones_nothing(w):
    sh('git', 'clone', '-q', str(w.origins / (TS + '.git')), 'tangentswarm', cwd=w.top)
    lau = launcher(w)
    assert lau.owner('add-the-thing') == 'free'
    assert w.urls == [] and lau.notes == []


def test_a_launch_whose_clone_fails_says_so_and_a_run_again_clones(w, monkeypatch):
    good = worktrees.clone_url
    monkeypatch.setattr(worktrees, 'clone_url', lambda repo: str(w.origins / 'gone.git'))
    lau = launcher(w)
    with pytest.raises(WorktreeError, match='the clone of tangentcode/tangentswarm failed'):
        lau.worktree('add-the-thing')
    assert lau.notes == [] and not (w.top / 'tangentswarm').exists()
    monkeypatch.setattr(worktrees, 'clone_url', good)
    assert launcher(w).worktree('add-the-thing') == w.top / 'tangentswarm.add-the-thing'
