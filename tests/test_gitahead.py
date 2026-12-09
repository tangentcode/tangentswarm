"""tangentswarm #451: a local merge of origin/main is not counted as unpushed work.

Real git in tmp_path (a bare origin and two clones); no network."""
import subprocess
from types import SimpleNamespace

import pytest

from tangentswarm import gitahead, tick


def git(cwd, *args):
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(cwd, msg):
    git(cwd, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', msg)


@pytest.fixture
def repos(tmp_path):
    """origin (bare), wt (the worker clone, on branch feat with 2 own commits pushed), other."""
    origin = tmp_path / 'origin.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(origin)], check=True)
    other = tmp_path / 'other'
    subprocess.run(['git', 'clone', '-q', str(origin), str(other)], check=True, capture_output=True)
    git(other, 'checkout', '-q', '-b', 'main')
    commit(other, 'base')
    git(other, 'push', '-q', 'origin', 'main')
    wt = tmp_path / 'wt'
    subprocess.run(['git', 'clone', '-q', str(origin), str(wt)], check=True, capture_output=True)
    git(wt, 'checkout', '-q', '-b', 'feat')
    commit(wt, 'own 1')
    commit(wt, 'own 2')
    git(wt, 'push', '-q', '-u', 'origin', 'feat')
    return SimpleNamespace(origin=origin, wt=wt, other=other)


def merge_main_locally(r, n):
    """Main gets n new commits on origin; the worker fetches and merges origin/main (not pushed)."""
    for i in range(n):
        commit(r.other, f'main {i}')
    git(r.other, 'push', '-q', 'origin', 'main')
    git(r.wt, 'fetch', '-q', 'origin')
    git(r.wt, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '-q', '--no-edit', 'origin/main')


def count(wt):
    return int(git(wt, *gitahead.unpushed_args()))


def test_local_merge_of_main_counts_only_the_merge_commit(repos):
    merge_main_locally(repos, 7)
    assert int(git(repos.wt, 'rev-list', '--count', '@{u}..HEAD')) == 8   # the old count: the bug
    assert count(repos.wt) == 1                                              # only the merge commit


def test_own_unpushed_commits_still_count_after_a_merge(repos):
    commit(repos.wt, 'own 3')
    merge_main_locally(repos, 5)
    commit(repos.wt, 'own 4')
    assert count(repos.wt) == 3


def test_pushed_branch_counts_zero(repos):
    merge_main_locally(repos, 4)
    git(repos.wt, 'push', '-q')
    assert count(repos.wt) == 0


def test_missing_origin_main_falls_back_to_upstream_count(repos):
    commit(repos.wt, 'own 3')
    git(repos.wt, 'update-ref', '-d', 'refs/remotes/origin/main')
    assert count(repos.wt) == 1


def test_no_upstream_still_fails(repos):
    git(repos.wt, 'checkout', '-q', '-b', 'local-only')
    r = subprocess.run(['git', '-C', str(repos.wt), *gitahead.unpushed_args()], capture_output=True, text=True)
    assert r.returncode != 0


def test_worktree_facts_reports_branch_commits_not_merged_main(repos, monkeypatch):
    """The pane watcher alert and its incident read wt['ahead'] (panewatch.dirty_bits, tick)."""
    monkeypatch.setattr(tick, 'PLATFORM_GIT', repos.wt)
    merge_main_locally(repos, 9)
    wt = tick.worktree_facts(str(repos.wt))
    assert wt['ahead'] == 1
    git(repos.wt, 'checkout', '-q', '-b', 'local-only')
    assert tick.worktree_facts(str(repos.wt))['ahead'] is None

