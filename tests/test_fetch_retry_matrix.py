"""tangentswarm #916: a git fetch that loses a ref-lock race to another worktree of the same clone
runs again. Real git with a local origin (no network). The race is a real lock file on
refs/remotes/origin/main; the fake sleep plays the other fetch that ends and drops its lock."""
import os
import shlex
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tangentswarm import board, deploy, fetchretry, launcher, localtests, p6launch, stophook, watchdog, worktrees

RACE = ("error: cannot lock ref 'refs/remotes/origin/main': is at 5ba0bcff00286c7160e10f7529b1002f6bbe3a26 "
        "but expected f86393f27a48989bbb8a2754f5400abd728f3415")
HELD = "fatal: Unable to create '/r/.git/packed-refs.lock': File exists."


def git(cwd, *a):
    return subprocess.run(['git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@x', *a],
                          capture_output=True, text=True, check=True).stdout.strip()


# -- the helper ------------------------------------------------------------------------------

@pytest.mark.parametrize('text,race', [
    (RACE, True),
    (HELD, True),
    ("error: cannot lock ref 'refs/remotes/origin/main': Unable to create "
     "'/r/.git/refs/remotes/origin/main.lock': File exists.", True),
    ("error: cannot lock ref 'refs/remotes/origin/a/b': 'refs/remotes/origin/a' exists; "
     "cannot create 'refs/remotes/origin/a/b'", False),  # a branch name that is a directory: lasts
    ("fatal: Unable to create '/r/.git/packed-refs.lock': Permission denied", False),
    ("fatal: Unable to create '/r/.git/packed-refs.lock': No space left on device", False),
    ('fatal: Could not read from remote repository.', False),
    ('timed out after 120s', False), ('', False), (None, False),
])
def test_only_a_ref_lock_race_is_a_race(text, race):
    assert fetchretry.lock_race(text) is race


def test_the_retry_ends_after_the_last_wait_with_the_last_result(monkeypatch):
    monkeypatch.setattr(fetchretry, 'WAITS', (1, 2, 3))
    calls, slept = [], []
    r = fetchretry.retry(lambda: calls.append(1) or (1, f'{RACE} {len(calls)}'), lambda r: r[1], slept.append)
    assert r == (1, f'{RACE} 4') and slept == [1, 2, 3]


# -- the deploy ------------------------------------------------------------------------------

OLD, NEW, MERGED = 'a' * 40, 'b' * 40, 'c' * 40


def run_deploy(tmp_path, fetches):
    """A deploy whose fetches give these results in turn. (row, fetch calls, sleeps, reports)."""
    from test_deploy import Fake
    fake, results, slept, reports = Fake(head=OLD, main=NEW), list(fetches), [], []

    def run(argv, **kw):
        out = fake(argv, **kw)
        return results.pop(0) if 'fetch' in argv[3:4] else out
    row = deploy.Deploy(MERGED, live='/live', run=run, sleep=slept.append, python='/venv/python',
                        report=lambda why, key, pr: reports.append(why), scratch=tmp_path / 's').run()
    return row, fake.git('fetch'), slept, reports


@pytest.mark.parametrize('error', [RACE, HELD])
def test_the_deploy_fetches_again_after_a_lock_race_and_deploys(tmp_path, error):
    row, calls, slept, reports = run_deploy(tmp_path, [(1, error), (0, '')])
    assert row['result'] == 'deployed' and row['target'] == NEW and reports == []
    assert calls == [['fetch', '--quiet', 'origin', 'main']] * 2 and slept[0] == fetchretry.WAITS[0]


def test_a_lasting_race_fails_the_deploy_once_and_stays_open_for_the_next_pass(tmp_path):
    tries = len(fetchretry.WAITS) + 1
    row, calls, slept, reports = run_deploy(tmp_path, [(1, RACE)] * tries)
    assert row['result'] == 'error' and 'cannot lock ref' in row['detail'] and len(reports) == 1
    assert len(calls) == tries and slept == list(fetchretry.WAITS)
    assert not deploy.tried(MERGED)


def test_the_deploy_does_not_repeat_another_fetch_error(tmp_path):
    row, calls, slept, reports = run_deploy(tmp_path, [(128, 'fatal: Could not read from remote repository.')])
    assert row['result'] == 'error' and len(calls) == 1 and slept == [] and len(reports) == 1


# -- every fetch in a shared clone, with a real lock -----------------------------------------

@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A clone whose origin/main is one commit behind, with refs/remotes/origin/main locked.
    c.free_after: the sleep (1 is the first) at which the other fetch drops its lock."""
    src, path = tmp_path / 'src', tmp_path / 'clone'
    git(tmp_path, 'init', '-q', '-b', 'main', str(src))
    git(src, 'commit', '-q', '--allow-empty', '-m', 'one')
    git(tmp_path, 'clone', '-q', str(src), str(path))
    git(src, 'commit', '-q', '--allow-empty', '-m', 'two')
    lock = path / '.git' / 'refs' / 'remotes' / 'origin' / 'main.lock'
    lock.write_text('')
    c = SimpleNamespace(path=path, new=git(src, 'rev-parse', 'main'), slept=[], free_after=1, log=tmp_path / 'log')

    def sleep(s):
        c.slept.append(s)
        if len(c.slept) == c.free_after:
            lock.unlink()
    # Only the name in fetchretry, never the global time.sleep: subprocess polls with that one while
    # it waits for a git with a timeout, and each poll would count as a retry wait (tangentswarm #933).
    monkeypatch.setattr(fetchretry, 'time', SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(watchdog, 'PLATFORM_GIT', path)
    return c


def by_launcher(c):
    launcher.Launcher(git_dir=c.path, run=subprocess.run).git('fetch', '-q', 'origin', 'main')


def by_p6launch(c):
    p6launch.P6Launcher.git(SimpleNamespace(_git=None, plain=lambda: str(c.path)), 'fetch', '-q', 'origin', 'main')


def by_worktrees(c):
    worktrees.git(['fetch', '--prune', 'origin'], str(c.path))


def by_localtests(c):
    with open(c.log, 'a') as log:
        localtests._fetch(c.path, log, 'main').check_returncode()


def by_stophook(c):
    if stophook.git(c.path, 'fetch', '-q', 'origin', 'main')[0]:
        raise RuntimeError('fetch failed')


SITES = [by_launcher, by_p6launch, by_worktrees, by_localtests, by_stophook]


@pytest.mark.parametrize('site', SITES)
def test_a_shared_clone_fetch_wins_after_the_other_fetch_ends(clone, site):
    site(clone)
    assert git(clone.path, 'rev-parse', 'origin/main') == clone.new
    assert clone.slept == [fetchretry.WAITS[0]]


@pytest.fixture
def late_git(tmp_path, monkeypatch):
    """A git on PATH that closes its output first and exits later, as a loaded host can do.
    subprocess.run(timeout=...) then polls for the exit with time.sleep."""
    real, bin_dir = shutil.which('git'), tmp_path / 'late-bin'
    bin_dir.mkdir()
    script = bin_dir / 'git'
    script.write_text(f'#!/bin/sh\n{shlex.quote(real)} "$@"\nrc=$?\nexec >&- 2>&-\nsleep 0.1\nexit $rc\n')
    script.chmod(0o755)
    monkeypatch.setenv('PATH', str(bin_dir), prepend=os.pathsep)


@pytest.mark.parametrize('site', SITES)
def test_the_exit_polls_of_subprocess_are_not_retry_waits(clone, late_git, site):
    """tangentswarm #933: the fake sleep was the global time.sleep, so it also took these polls."""
    site(clone)
    assert git(clone.path, 'rev-parse', 'origin/main') == clone.new
    assert clone.slept == [fetchretry.WAITS[0]]


@pytest.mark.parametrize('site', SITES)
def test_a_lock_that_stays_still_fails_the_fetch(clone, site):
    clone.free_after = None
    with pytest.raises((RuntimeError, worktrees.WorktreeError, subprocess.CalledProcessError)):
        site(clone)
    assert clone.slept == list(fetchretry.WAITS)


def test_the_local_run_log_keeps_the_output_of_each_try(clone):
    by_localtests(clone)
    assert 'main.lock' in clone.log.read_text() and 'FETCH_HEAD' in clone.log.read_text()


# -- the state matrix of the watchdog's Done check (#243) -------------------------------------
# (the merge commit is on GitHub's main, the lock is dropped) -> (on_main, where the Done card goes)
STATE_MATRIX = [
    (True, True, True, None),                    # was None (cannot tell) before #916
    (False, True, False, board.IN_PROGRESS),     # was None: the card stayed in Done
    (True, False, None, None),                   # a lasting lock: cannot tell, the card stays
    (False, False, None, None),
]


@pytest.mark.parametrize('merged_there,dropped,on_main,target', STATE_MATRIX)
def test_the_done_check_after_a_lock_race(clone, merged_there, dropped, on_main, target):
    clone.free_after = 1 if dropped else None
    commit = clone.new
    if not merged_there:
        git(clone.path, 'commit', '-q', '--allow-empty', '-m', 'only here')
        commit = git(clone.path, 'rev-parse', 'HEAD')
    got = watchdog.merge_on_main(commit, 7)
    assert got is on_main and watchdog.done_target('MERGED', True, 'main', got) == target
    assert clone.slept == list(fetchretry.WAITS)[:1 if dropped else None]
