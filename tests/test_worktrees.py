"""One worktree per agent: layout, syncing the plain checkout, .swarm.yaml, retry and removal.
Every test runs against throwaway repos: a bare origin, and a plain clone under a temp ~/ver."""
import os
import shlex
import subprocess
import threading
from types import SimpleNamespace

import anyio
import pytest

from tangentswarm import mcp_server, registry, tmux, worktrees
from tangentswarm.worktrees import WorktreeError

from fake_shell import FakeShell


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text='x'):
    with open(os.path.join(repo, name), 'w') as f:
        f.write(text)
    sh('git', 'add', name, cwd=repo)
    sh('git', 'commit', '-q', '-m', f'add {name}', cwd=repo)
    return sh('git', 'rev-parse', 'HEAD', cwd=repo)


SWARM_YAML = """\
worktree:
  symlink:
    - node_modules
    - .lake/packages
  copy:
    - .claude/settings.local.json
"""


@pytest.fixture
def w(tmp_path, monkeypatch):
    for k, v in {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com',
                 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com',
                 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}.items():
        monkeypatch.setenv(k, v)
    seed = tmp_path / 'seed'
    seed.mkdir()
    sh('git', 'init', '-q', '-b', 'main', cwd=seed)
    (seed / '.gitignore').write_text('node_modules/\n.lake/\n.claude/\n')
    (seed / '.swarm.yaml').write_text(SWARM_YAML)
    sh('git', 'add', '.', cwd=seed)
    commit(str(seed), 'README')
    origin = tmp_path / 'origin.git'
    sh('git', 'clone', '-q', '--bare', str(seed), str(origin), cwd=tmp_path)
    top = tmp_path / 'ver'
    top.mkdir()
    sh('git', 'clone', '-q', str(origin), 'proj', cwd=top)
    other = tmp_path / 'other'                  # someone else pushing to origin
    sh('git', 'clone', '-q', str(origin), str(other), cwd=tmp_path)
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(top))
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [])
    return SimpleNamespace(top=str(top.resolve()), repo=str((top / 'proj').resolve()),
                           origin=str(origin), other=str(other), tmp=tmp_path)


def head(path, ref='HEAD'):
    return sh('git', 'rev-parse', ref, cwd=path)


# ---------------------------------------------------------------------------
# names

def test_branch_slug_maps_slashes_to_dashes():
    assert worktrees.branch_slug('minavo/auth-fix') == 'minavo-auth-fix'
    assert worktrees.branch_slug('a/b/c.d_e') == 'a-b-c.d_e'
    assert worktrees.worktree_path('/v', 'platform', 'x/y') == '/v/platform.x-y'


@pytest.mark.parametrize('bad', ['', '-x', '../x', 'a..b', 'a b', 'x/', 'x.lock', '$(id)',
                                 'a//b', '.hidden', 'a/.b', 'x' * 101, 'a\nb', None])
def test_bad_branch_names_rejected(bad):
    with pytest.raises(WorktreeError):
        worktrees.validate_branch(bad)


# ---------------------------------------------------------------------------
# creating worktrees and keeping the plain checkout current

def test_new_branch_is_cut_from_up_to_date_default(w):
    upstream = commit(w.other, 'news')
    sh('git', 'push', '-q', 'origin', 'main', cwd=w.other)
    wt = worktrees.ensure_worktree('proj', 'minavo/feat')
    assert wt['path'] == os.path.join(w.top, 'proj.minavo-feat')
    assert wt['source'] == 'new' and wt['default_branch'] == 'main'
    assert head(w.repo) == upstream                 # plain checkout fast-forwarded
    assert head(wt['path']) == upstream             # branch cut from it
    assert sh('git', 'branch', '--show-current', cwd=wt['path']) == 'minavo/feat'
    r = subprocess.run(['git', 'config', 'branch.minavo/feat.remote'], cwd=w.repo,
                       capture_output=True, text=True)
    assert r.returncode != 0                        # no accidental upstream of main


def test_retry_reuses_the_worktree(w):
    a = worktrees.ensure_worktree('proj', 'feat')
    commit(a['path'], 'work')
    b = worktrees.ensure_worktree(os.path.join(w.top, 'proj'), 'feat')
    assert b['path'] == a['path'] and b['source'] == 'existing'
    assert os.path.exists(os.path.join(b['path'], 'work'))


def test_concurrent_spawns_of_one_branch_serialise(w):
    out, errs = [], []

    def go():
        try:
            out.append(worktrees.ensure_worktree('proj', 'feat'))
        except Exception as e:      # pragma: no cover - reported below
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs
    assert sorted(o['source'] for o in out) == ['existing', 'existing', 'new']


def test_existing_local_and_origin_branches_are_resumed(w):
    sh('git', 'branch', 'local-only', cwd=w.repo)
    assert worktrees.ensure_worktree('proj', 'local-only')['source'] == 'local'
    sh('git', 'switch', '-q', '-c', 'pushed/one', cwd=w.other)
    tip = commit(w.other, 'remote-work')
    sh('git', 'push', '-q', 'origin', 'pushed/one', cwd=w.other)
    wt = worktrees.ensure_worktree('proj', 'pushed/one')
    assert wt['source'] == 'origin' and head(wt['path']) == tip
    assert sh('git', 'config', 'branch.pushed/one.remote', cwd=w.repo) == 'origin'


def test_refuses_dirty_plain_checkout(w):
    (w.tmp / 'ver' / 'proj' / 'stray.txt').write_text('x')
    with pytest.raises(WorktreeError, match='(?s)REFUSING.*uncommitted.*stray.txt'):
        worktrees.ensure_worktree('proj', 'feat')
    assert not os.path.exists(os.path.join(w.top, 'proj.feat'))


def test_refuses_plain_checkout_off_the_default_branch(w):
    sh('git', 'switch', '-q', '-c', 'wip', cwd=w.repo)
    with pytest.raises(WorktreeError, match='REFUSING.*is on wip.*must stay on main'):
        worktrees.ensure_worktree('proj', 'feat')


def test_refuses_diverged_default_branch(w):
    commit(w.repo, 'local-only')
    commit(w.other, 'upstream')
    sh('git', 'push', '-q', 'origin', 'main', cwd=w.other)
    with pytest.raises(WorktreeError, match=r'REFUSING.*diverged.*1 commits ahead, 1 behind'):
        worktrees.ensure_worktree('proj', 'feat')


def test_refuses_unpushed_commits_on_default_branch(w):
    commit(w.repo, 'local-only')
    with pytest.raises(WorktreeError, match='diverged'):
        worktrees.ensure_worktree('proj', 'feat')


def test_finds_default_branch_without_origin_head(w):
    sh('git', 'remote', 'set-head', 'origin', '-d', cwd=w.repo)
    assert worktrees.ensure_worktree('proj', 'feat')['default_branch'] == 'main'


def test_refuses_the_default_branch_itself(w):
    with pytest.raises(WorktreeError, match='tracks main'):
        worktrees.ensure_worktree('proj', 'main')


def test_slug_collision_is_refused(w):
    worktrees.ensure_worktree('proj', 'a/b')
    with pytest.raises(WorktreeError, match='maps to the same directory'):
        worktrees.ensure_worktree('proj', 'a-b')


def test_branch_checked_out_elsewhere_is_refused(w):
    sh('git', 'worktree', 'add', '-q', '-b', 'feat', os.path.join(w.top, 'proj-old'), cwd=w.repo)
    with pytest.raises(WorktreeError, match='already checked out at .*proj-old'):
        worktrees.ensure_worktree('proj', 'feat')


def test_stray_directory_at_the_target_is_refused(w):
    os.mkdir(os.path.join(w.top, 'proj.feat'))
    with pytest.raises(WorktreeError, match='not a worktree'):
        worktrees.ensure_worktree('proj', 'feat')


@pytest.mark.parametrize('repo', ['', 'nope', '..', '/tmp', 'proj/sub', '../other', 'proj.feat'])
def test_repo_must_be_a_plain_checkout_directly_under_top(w, repo):
    os.makedirs(os.path.join(w.repo, 'sub'), exist_ok=True)
    sh('git', 'worktree', 'add', '-q', '-b', 'feat', os.path.join(w.top, 'proj.feat'), cwd=w.repo)
    with pytest.raises(WorktreeError):
        worktrees.ensure_worktree(repo, 'other-branch')


def test_symlinked_repo_cannot_escape_top(w):
    os.symlink(w.other, os.path.join(w.top, 'sneaky'))
    with pytest.raises(WorktreeError, match='directly under'):
        worktrees.ensure_worktree('sneaky', 'feat')


# ---------------------------------------------------------------------------
# .swarm.yaml

def test_config_links_and_copies_and_keeps_worktree_clean(w):
    os.makedirs(os.path.join(w.repo, 'node_modules', 'left-pad'))
    os.makedirs(os.path.join(w.repo, '.lake', 'packages', 'mathlib'))
    os.makedirs(os.path.join(w.repo, '.claude'))
    with open(os.path.join(w.repo, '.claude', 'settings.local.json'), 'w') as f:
        f.write('{}')
    wt = worktrees.ensure_worktree('proj', 'feat')
    p = wt['path']
    assert sorted(wt['linked']) == ['.lake/packages', 'node_modules']
    assert wt['copied'] == ['.claude/settings.local.json'] and wt['skipped'] == []
    assert os.readlink(os.path.join(p, 'node_modules')) == os.path.join(w.repo, 'node_modules')
    assert os.path.isdir(os.path.join(p, '.lake')) and not os.path.islink(os.path.join(p, '.lake'))
    assert not os.path.islink(os.path.join(p, '.claude', 'settings.local.json'))
    # a `node_modules/` gitignore rule does not match a symlink; the managed exclude does
    assert sh('git', 'status', '--porcelain', cwd=p) == ''
    again = worktrees.ensure_worktree('proj', 'feat')
    assert sorted(again['linked']) == ['.lake/packages', 'node_modules']
    exclude = open(os.path.join(w.repo, '.git', 'info', 'exclude')).read()
    assert exclude.count(worktrees.EXCLUDE_BEGIN) == 1 and '/node_modules\n' in exclude
    # removing the worktree removes the link, not the shared directory
    worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(os.path.join(w.repo, 'node_modules', 'left-pad'))


def test_config_missing_sources_and_escaping_sources_are_skipped(w, tmp_path):
    os.makedirs(os.path.join(w.repo, '.lake'))
    os.symlink(str(tmp_path), os.path.join(w.repo, '.lake', 'packages'))  # points outside the repo
    wt = worktrees.ensure_worktree('proj', 'feat')
    reasons = {s['path']: s['reason'] for s in wt['skipped']}
    assert reasons['.lake/packages'] == 'resolves outside the repo'
    assert reasons['node_modules'].startswith('missing')
    assert not os.path.lexists(os.path.join(wt['path'], '.lake', 'packages'))


def test_config_does_not_overwrite_tracked_files(w):
    commit(w.other, 'node_modules', 'tracked file')
    sh('git', 'push', '-q', 'origin', 'main', cwd=w.other)
    worktrees.ensure_worktree('proj', 'warmup')        # fast-forward proj first
    wt = worktrees.ensure_worktree('proj', 'feat')
    assert {'path': 'node_modules', 'reason': 'already exists in the worktree'} in wt['skipped']
    assert open(os.path.join(wt['path'], 'node_modules')).read() == 'tracked file'


@pytest.mark.parametrize('entry', ['../x', '/etc', '.git/hooks', 'a/../b', 'a/*', '!x', 'a b',
                                   './x', 'x/', '', 7])
def test_config_rejects_unsafe_paths(w, entry):
    with open(os.path.join(w.repo, '.swarm.yaml'), 'w') as f:
        f.write(f"worktree:\n  symlink: [{entry!r}]\n" if isinstance(entry, str)
                else f"worktree:\n  symlink: [{entry}]\n")
    with pytest.raises(WorktreeError, match='plain relative path'):
        worktrees.load_config(w.repo)


def test_config_rejects_unknown_keys(w):
    with open(os.path.join(w.repo, '.swarm.yaml'), 'w') as f:
        f.write("worktree:\n  run: [npm ci]\n")
    with pytest.raises(WorktreeError, match='only symlink, copy'):
        worktrees.load_config(w.repo)


def test_no_config_file_is_fine(w):
    os.remove(os.path.join(w.repo, '.swarm.yaml'))
    assert worktrees.load_config(w.repo) == {'symlink': [], 'copy': []}


# ---------------------------------------------------------------------------
# listing and removing

def test_list_worktrees_reports_layout_dirt_and_panes(w, monkeypatch):
    wt = worktrees.ensure_worktree('proj', 'x/y')
    sh('git', 'worktree', 'add', '-q', '-b', 'old', os.path.join(w.top, 'proj-old'), cwd=w.repo)
    open(os.path.join(wt['path'], 'scratch'), 'w').close()
    pane = {'session': 'agents', 'window_index': 3, 'window_name': 'claude-x-y', 'pane_id': '%7',
            'current_command': 'claude', 'current_path': os.path.join(wt['path'], 'src')}
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [pane])
    data = worktrees.list_worktrees()
    [repo] = data['repos']
    assert repo['repo'] == 'proj' and repo['default_branch'] == 'main'
    by = {x['branch']: x for x in repo['worktrees']}
    assert by['main']['main'] and by['main']['layout'] is True and by['main']['dirty'] is False
    assert by['x/y']['layout'] is True and by['x/y']['dirty'] is True
    assert by['x/y']['panes'] == [{'pane_id': '%7', 'target': 'agents:3',
                                   'window_name': 'claude-x-y', 'command': 'claude'}]
    assert by['old']['layout'] is False


def test_remove_refuses_dirty_worktrees(w):
    wt = worktrees.ensure_worktree('proj', 'feat')
    open(os.path.join(wt['path'], 'untracked'), 'w').close()
    with pytest.raises(WorktreeError, match='(?s)REFUSING.*untracked'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(wt['path'])


def test_remove_refuses_worktrees_in_use(w, monkeypatch):
    wt = worktrees.ensure_worktree('proj', 'feat')
    pane = {'session': 'agents', 'window_index': 1, 'window_name': 'claude-feat', 'pane_id': '%9',
            'current_command': 'claude', 'current_path': wt['path']}
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [pane])
    with pytest.raises(WorktreeError, match=r'in use by %9 \(claude-feat'):
        worktrees.remove_worktree('proj', 'feat')
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [])
    proc = subprocess.Popen(['sleep', '30'], cwd=wt['path'])
    try:
        with pytest.raises(WorktreeError, match=f'in use by pid {proc.pid}'):
            worktrees.remove_worktree('proj', 'feat')
    finally:
        proc.kill()
        proc.wait()
    assert worktrees.remove_worktree('proj', 'feat')['removed']
    assert not os.path.exists(wt['path'])


# -- tangentswarm #581: a tree with submodules. git removes it only with --force --------------

FILE_OK = ('-c', 'protocol.file.allow=always')  # the submodule's origin is a local path here


def lib_origin(w):
    """A bare repo with one commit: the origin of the submodule `lib`."""
    seed, origin = w.tmp / 'libseed', w.tmp / 'lib.git'
    if not origin.exists():
        seed.mkdir()
        sh('git', 'init', '-q', '-b', 'main', cwd=seed)
        commit(str(seed), 'lib.txt')
        sh('git', 'clone', '-q', '--bare', str(seed), str(origin), cwd=w.tmp)
    return str(origin)


def tree_with_submodule(w, branch='feat'):
    """A worktree of proj with the submodule `lib` checked out and committed: (tree, lib)."""
    wt = worktrees.ensure_worktree('proj', branch)
    sh('git', *FILE_OK, 'submodule', '--quiet', 'add', lib_origin(w), 'lib', cwd=wt['path'])
    sh('git', 'commit', '-q', '-m', 'add lib', cwd=wt['path'])
    return wt['path'], os.path.join(wt['path'], 'lib')


def test_remove_takes_a_clean_tree_with_a_checked_out_submodule(w):
    tree, lib = tree_with_submodule(w)
    assert os.path.isfile(os.path.join(lib, 'lib.txt'))
    plain = subprocess.run(['git', 'worktree', 'remove', tree], cwd=w.repo, capture_output=True, text=True)
    assert plain.returncode != 0 and os.path.isdir(tree)  # git alone refuses it: the bug
    assert worktrees.submodule_work(tree) == []
    assert worktrees.remove_worktree('proj', 'feat')['removed']
    assert not os.path.exists(tree)
    assert all(e['branch'] != 'feat' for e in worktrees.worktree_entries(w.repo))
    assert sh('git', 'branch', '--list', 'feat', cwd=w.repo)  # the branch has the commit still


def test_remove_takes_a_tree_whose_submodule_is_not_checked_out(w):
    sh('git', *FILE_OK, 'submodule', '--quiet', 'add', lib_origin(w), 'lib', cwd=w.other)
    sh('git', 'commit', '-q', '-m', 'add lib', cwd=w.other)
    sh('git', 'push', '-q', 'origin', 'main', cwd=w.other)
    wt = worktrees.ensure_worktree('proj', 'feat')
    assert worktrees.has_submodules(wt['path']) and os.listdir(os.path.join(wt['path'], 'lib')) == []
    assert worktrees.remove_worktree('proj', 'feat')['removed']
    assert not os.path.exists(wt['path'])


@pytest.mark.parametrize('hidden', [False, True])
def test_remove_refuses_a_dirty_submodule(w, hidden):
    """hidden: `submodule.<name>.ignore` keeps the change out of the tree's own status."""
    tree, lib = tree_with_submodule(w)
    if hidden:
        sh('git', 'config', 'submodule.lib.ignore', 'all', cwd=tree)
    open(os.path.join(lib, 'wip.txt'), 'w').close()
    assert bool(worktrees._dirty_lines(tree)) is not hidden
    assert worktrees.submodule_work(tree) == ['lib: ?? wip.txt']
    # the tree's own status names only the submodule; the submodule check names the file
    shown = 'lib: [?][?] wip.txt' if hidden else ' M lib'
    with pytest.raises(WorktreeError, match=f'(?s)REFUSING.*uncommitted.*{shown}'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isfile(os.path.join(lib, 'wip.txt'))
    with open(os.path.join(lib, 'lib.txt'), 'a') as f:  # a tracked change is refused too
        f.write('more')
    os.remove(os.path.join(lib, 'wip.txt'))
    assert worktrees.submodule_work(tree) == ['lib:  M lib.txt']
    with pytest.raises(WorktreeError, match='(?s)REFUSING.*uncommitted'):
        worktrees.remove_worktree('proj', 'feat')
    assert open(os.path.join(lib, 'lib.txt')).read().endswith('more')
    sh('git', 'checkout', '-q', '--', 'lib.txt', cwd=lib)
    assert worktrees.remove_worktree('proj', 'feat')['removed'] and not os.path.exists(tree)


def test_remove_refuses_a_submodule_commit_that_is_on_no_remote(w):
    tree, lib = tree_with_submodule(w)
    sha = commit(lib, 'new.txt')
    sh('git', 'commit', '-q', '-am', 'lib moves', cwd=tree)  # the tree itself is clean
    assert worktrees._dirty_lines(tree) == []
    with pytest.raises(WorktreeError, match=f'(?s)REFUSING.*unpushed work in its submodules.*lib: commit {sha[:7]}'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isfile(os.path.join(lib, 'new.txt'))
    sh('git', 'push', '-q', 'origin', 'HEAD:main', cwd=lib)
    assert worktrees.remove_worktree('proj', 'feat')['removed'] and not os.path.exists(tree)


def test_remove_refuses_a_submodule_stash_and_a_local_branch_commit(w):
    tree, lib = tree_with_submodule(w)
    with open(os.path.join(lib, 'lib.txt'), 'a') as f:
        f.write('more')
    sh('git', 'stash', '-q', cwd=lib)
    assert worktrees._dirty_lines(tree) == [] and worktrees._dirty_lines(lib) == []
    with pytest.raises(WorktreeError, match='is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    sh('git', 'stash', 'drop', '-q', cwd=lib)
    start = head(lib)
    sh('git', 'checkout', '-q', '-b', 'side', cwd=lib)
    commit(lib, 'side.txt')
    sh('git', 'checkout', '-q', '--detach', start, cwd=lib)  # HEAD is back at the recorded commit
    assert worktrees._dirty_lines(tree) == []
    with pytest.raises(WorktreeError, match='is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(tree)


def test_remove_refuses_a_submodule_commit_that_only_a_local_tag_has(w):
    """Codex on PR #582: a local tag is not proof of a push."""
    tree, lib = tree_with_submodule(w)
    start = head(lib)
    sha = commit(lib, 'tagged.txt')
    sh('git', 'tag', 'mine', cwd=lib)
    sh('git', 'tag', '-a', '-m', 'x', 'mine-annotated', cwd=lib)
    sh('git', 'checkout', '-q', '--detach', start, cwd=lib)  # HEAD is back at the recorded commit
    assert worktrees._dirty_lines(tree) == [] and worktrees._dirty_lines(lib) == []
    with pytest.raises(WorktreeError, match=f'lib: commit {sha[:7]} is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(lib)
    # the same tags on the remote: the commit is there, though no remote branch has it
    sh('git', 'push', '-q', 'origin', 'mine', 'mine-annotated', cwd=lib)
    assert worktrees.submodule_work(tree) == []
    sh('git', 'tag', '-f', 'mine', commit(lib, 'later.txt'), cwd=lib)  # moved here, not there
    sh('git', 'checkout', '-q', '--detach', start, cwd=lib)
    with pytest.raises(WorktreeError, match='is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    sh('git', 'push', '-q', '-f', 'origin', 'mine', cwd=lib)
    assert worktrees.remove_worktree('proj', 'feat')['removed'] and not os.path.exists(tree)


def test_a_tag_counts_as_pushed_only_while_the_remote_answers(w):
    tree, lib = tree_with_submodule(w)
    start = head(lib)
    commit(lib, 'tagged.txt')
    sh('git', 'tag', 'mine', cwd=lib)
    sh('git', 'push', '-q', 'origin', 'mine', cwd=lib)
    sh('git', 'checkout', '-q', '--detach', start, cwd=lib)
    assert worktrees.submodule_work(tree) == []
    os.rename(lib_origin(w), lib_origin(w) + '.gone')  # the remote cannot be asked
    with pytest.raises(WorktreeError, match='is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(lib)


@pytest.mark.parametrize('kind', ['branch', 'tag', 'stash'])
def test_remove_refuses_unpushed_work_in_a_deinitialized_submodule(w, kind):
    """Codex on PR #582: `git submodule deinit` drops the checkout and keeps the repository,
    and `git submodule foreach` skips it."""
    tree, lib = tree_with_submodule(w)
    start = head(lib)
    if kind == 'stash':
        with open(os.path.join(lib, 'lib.txt'), 'a') as f:
            f.write('more')
        sh('git', 'stash', '-q', cwd=lib)
    else:
        sh('git', 'checkout', '-q', '-b', 'side', cwd=lib)
        commit(lib, 'side.txt')
        if kind == 'tag':
            sh('git', 'tag', 'mine', cwd=lib)
            sh('git', 'checkout', '-q', '--detach', start, cwd=lib)
            sh('git', 'branch', '-q', '-D', 'side', cwd=lib)
        else:
            sh('git', 'checkout', '-q', '--detach', start, cwd=lib)
    sh('git', 'submodule', '--quiet', 'deinit', 'lib', cwd=tree)
    assert os.listdir(lib) == [] and worktrees._dirty_lines(tree) == []
    assert sh('git', 'submodule', '--quiet', 'foreach', 'pwd', cwd=tree) == ''
    with pytest.raises(WorktreeError, match=r'(?s)REFUSING.*lib \(not checked out\): commit \w+ is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(tree)


def test_remove_takes_a_tree_with_a_clean_deinitialized_submodule(w):
    tree, lib = tree_with_submodule(w)
    sh('git', 'submodule', '--quiet', 'deinit', 'lib', cwd=tree)
    assert worktrees.submodule_work(tree) == []
    assert worktrees.remove_worktree('proj', 'feat')['removed'] and not os.path.exists(tree)


def test_remove_refuses_a_retained_submodule_repository_that_cannot_be_read(w):
    tree, lib = tree_with_submodule(w)
    sh('git', 'submodule', '--quiet', 'deinit', 'lib', cwd=tree)
    git_dir = os.path.join(sh('git', 'rev-parse', '--absolute-git-dir', cwd=tree), 'modules', 'lib')
    with open(os.path.join(git_dir, 'HEAD'), 'w') as f:
        f.write('not a ref\n')
    with pytest.raises(WorktreeError):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(tree) and os.path.isdir(git_dir)


def test_remove_reads_nested_submodules_checked_out_and_retained(w):
    inner = w.tmp / 'inner.git'
    seed = w.tmp / 'innerseed'
    seed.mkdir()
    sh('git', 'init', '-q', '-b', 'main', cwd=seed)
    commit(str(seed), 'inner.txt')
    sh('git', 'clone', '-q', '--bare', str(seed), str(inner), cwd=w.tmp)
    tree, lib = tree_with_submodule(w)
    sh('git', *FILE_OK, 'submodule', '--quiet', 'add', str(inner), 'inner', cwd=lib)
    sh('git', 'commit', '-q', '-m', 'add inner', cwd=lib)
    sh('git', 'push', '-q', 'origin', 'HEAD:main', cwd=lib)
    sh('git', 'commit', '-q', '-am', 'lib moves', cwd=tree)
    assert worktrees.submodule_work(tree) == []
    sha = commit(os.path.join(lib, 'inner'), 'deep.txt')
    sh('git', 'commit', '-q', '-am', 'inner moves', cwd=lib)
    sh('git', 'push', '-q', 'origin', 'HEAD:main', cwd=lib)
    sh('git', 'commit', '-q', '-am', 'lib moves again', cwd=tree)
    assert worktrees._dirty_lines(tree) == []
    assert worktrees.submodule_work(tree) == [f'lib/inner: commit {sha[:7]} is on no remote']
    sh('git', 'submodule', '--quiet', 'deinit', '-f', 'lib', cwd=tree)  # both checkouts are gone
    assert worktrees.submodule_work(tree) == [f'lib/modules/inner (not checked out): commit {sha[:7]} is on no remote']
    with pytest.raises(WorktreeError, match='is on no remote'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(tree)


def test_remove_checks_again_right_before_the_forced_remove(w, monkeypatch):
    """Class 1: a file that shows up after the first check, while git refuses the plain remove,
    is seen by the check before --force."""
    tree, lib = tree_with_submodule(w)
    real, calls = worktrees.git, []

    def git(args, cwd, **kw):
        r = real(args, cwd, **kw)
        if args[:2] == ['worktree', 'remove']:
            calls.append(args)
            open(os.path.join(lib, 'late.txt'), 'w').close()
        return r
    monkeypatch.setattr(worktrees, 'git', git)
    with pytest.raises(WorktreeError, match='(?s)REFUSING.*uncommitted'):
        worktrees.remove_worktree('proj', 'feat')
    assert calls == [['worktree', 'remove', tree]]  # --force was never run
    assert os.path.isfile(os.path.join(lib, 'late.txt'))


def test_remove_never_forces_a_tree_without_submodules(w):
    wt = worktrees.ensure_worktree('proj', 'feat')
    sh('git', 'worktree', 'lock', wt['path'], cwd=w.repo)
    with pytest.raises(WorktreeError, match='git worktree remove .* failed'):
        worktrees.remove_worktree('proj', 'feat')
    assert os.path.isdir(wt['path'])
    sh('git', 'worktree', 'unlock', wt['path'], cwd=w.repo)
    assert worktrees.remove_worktree('proj', 'feat')['removed']


def test_remove_never_touches_the_plain_checkout(w):
    with pytest.raises(WorktreeError, match='plain checkout'):
        worktrees.remove_worktree('proj', 'main')
    with pytest.raises(WorktreeError, match='no worktree'):
        worktrees.remove_worktree('proj', 'nope')


def test_remove_deletes_only_merged_branches(w):
    worktrees.ensure_worktree('proj', 'merged')
    out = worktrees.remove_worktree('proj', 'merged', delete_branch=True)
    assert out['branch_deleted'] is True
    wt = worktrees.ensure_worktree('proj', 'unmerged')
    commit(wt['path'], 'work')
    out = worktrees.remove_worktree('proj', 'unmerged', delete_branch=True)
    assert out['removed'] and out['branch_deleted'] is False and 'not merged' in out['branch_kept']
    assert sh('git', 'branch', '--list', 'unmerged', cwd=w.repo)
    # the branch survives, so the next spawn resumes it
    assert worktrees.ensure_worktree('proj', 'unmerged')['source'] == 'local'


# ---------------------------------------------------------------------------
# spawning agents (tmux is recorded, not run)

class Recorder(FakeShell):
    """tmux stand-in: a new window is an idle bash at its -c directory (see fake_shell)."""
    def typed(self):
        return self.typed_argv()


@pytest.fixture
def claude_bin(tmp_path, monkeypatch):
    p = tmp_path / 'bin' / 'claude'
    p.parent.mkdir()
    p.write_text('#!/bin/sh\n')
    p.chmod(0o755)
    monkeypatch.setenv('TANGENTSWARM_AGENT_CLAUDE', str(p))
    monkeypatch.setenv('TANGENTSWARM_AGENT_MUSE', str(tmp_path / 'missing'))
    monkeypatch.setattr(tmux, 'has_session', lambda s: True)
    return str(p)


def test_spawn_starts_the_agent_in_its_worktree(w, claude_bin):
    rec = Recorder()
    out = worktrees.spawn_agent('claude', 'proj', 'minavo/feat', run=rec)
    argv = rec.new_windows()[0]
    assert argv[argv.index('-c') + 1] == os.path.join(w.top, 'proj.minavo-feat')
    assert argv[argv.index('-n') + 1] == 'claude-minavo-feat'
    assert argv[argv.index('--') + 1:] == ['/bin/bash', '-l']
    line, = rec.typed()
    assert line[-5:] == ['--', '/usr/bin/env', '--', 'CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=0', claude_bin] and '--slice=swarm-workers.slice' in line
    assert out['reused'] is False and out['worktree']['branch'] == 'minavo/feat'


def test_spawn_reuses_the_same_named_windows_idle_shell(w, claude_bin, monkeypatch):
    monkeypatch.setattr(tmux, 'ENTER_DELAY', 0)
    path = os.path.join(w.top, 'proj.feat')
    rec = Recorder(cwd=path, pane='%42', windows=[('@9', 'someone-elses-shell', '%43'),
                                                   ('@4', 'claude-feat', '%42')])
    out = worktrees.spawn_agent('claude', 'proj', 'feat', run=rec)
    assert rec.new_windows() == [] and out['shell_reused'] is True
    assert rec.calls[-1] == ['tmux', 'send-keys', '-t', '%42', 'Enter']


# P2: a retry finds the window by session and name, even if its shell left the worktree or
# runs a foreground command, and refuses it; it never opens a second window with that name
@pytest.mark.parametrize('kw, why', [(dict(fg='sleep'), 'busy: foreground is sleep'),
                                     (dict(cwd='/tmp'), 'shell is in /tmp'),
                                     (dict(pending='make deploy #'), 'not positively empty')])
def test_spawn_retry_never_duplicates_the_window(w, claude_bin, monkeypatch, kw, why):
    path = os.path.join(w.top, 'proj.feat')
    rec = Recorder(**{'cwd': path, 'pane': '%42', 'windows': [('@4', 'claude-feat', '%42')], **kw})
    with pytest.raises(registry.AgentError, match=why):
        worktrees.spawn_agent('claude', 'proj', 'feat', run=rec)
    assert rec.new_windows() == [] and rec.typed() == [] and rec.entered == []


def test_spawn_retry_returns_the_live_agent(w, claude_bin, monkeypatch):
    live = [{'pane_id': '%5', 'target': 'agents:2', 'window_name': 'claude-feat',
             'command': 'claude', 'agent': 'claude'}]
    monkeypatch.setattr(worktrees, '_live_agents', lambda path: live)
    rec = Recorder()
    out = worktrees.spawn_agent('claude', 'proj', 'feat', run=rec)
    assert out['reused'] is True and out['pane']['pane_id'] == '%5' and rec.calls == []
    live[0]['agent'] = 'muse'
    with pytest.raises(WorktreeError, match='muse is already working'):
        worktrees.spawn_agent('claude', 'proj', 'feat', run=rec)
    assert rec.calls == []


# Codex on PR #556 (tangentswarm #538): a start in a tree that was there with no swarm marker
def by_hand(w, branch):
    path = os.path.join(w.top, f'proj.{branch}')
    sh('git', 'worktree', 'add', '-q', '-b', branch, path, 'main', cwd=w.repo)
    return path


def test_spawn_marks_a_tree_made_by_hand_once_its_agent_is_started(w, claude_bin):
    from tangentswarm import board
    path = by_hand(w, 'feat')
    assert not board.is_marked(path)
    out = worktrees.spawn_agent('claude', 'proj', 'feat', run=Recorder())
    assert out['reused'] is False and out['worktree']['source'] == 'existing' and board.is_marked(path)


def test_a_spawn_that_starts_nothing_leaves_a_tree_made_by_hand_unmarked(w, claude_bin):
    """Class 3: the tree becomes a worker tree only when the start worked. A refused start (the
    window is busy, or another agent works there) marks nothing, so no cleanup takes the tree."""
    from tangentswarm import board
    path = by_hand(w, 'feat')
    rec = Recorder(cwd=path, pane='%42', windows=[('@4', 'claude-feat', '%42')], fg='sleep')
    with pytest.raises(registry.AgentError, match='busy'):
        worktrees.spawn_agent('claude', 'proj', 'feat', run=rec)
    assert not board.is_marked(path)


def test_a_spawn_that_finds_its_agent_or_another_one_in_a_tree_made_by_hand(w, claude_bin, monkeypatch):
    from tangentswarm import board
    path = by_hand(w, 'feat')
    live = [{'pane_id': '%5', 'target': 'agents:2', 'window_name': 'claude-feat', 'command': 'muse', 'agent': 'muse'}]
    monkeypatch.setattr(worktrees, '_live_agents', lambda path: live)
    with pytest.raises(WorktreeError, match='muse is already working'):
        worktrees.spawn_agent('claude', 'proj', 'feat', run=Recorder())
    assert not board.is_marked(path)  # another agent's tree: nothing started, nothing marked
    live[0]['agent'] = 'claude'
    assert worktrees.spawn_agent('claude', 'proj', 'feat', run=Recorder())['reused'] is True
    assert board.is_marked(path)  # the caller's agent runs there: the cap counts it


def test_a_mark_that_fails_after_the_start_is_reported_and_the_next_spawn_marks_the_tree(w, claude_bin, monkeypatch):
    from tangentswarm import board
    path = by_hand(w, 'feat')
    real = board.mark_tree

    def fail(p):
        raise OSError('disk full')
    monkeypatch.setattr(board, 'mark_tree', fail)
    rec = Recorder()
    with pytest.raises(WorktreeError, match='could not be marked as a worker tree'):
        worktrees.spawn_agent('claude', 'proj', 'feat', run=rec)
    assert rec.new_windows() and os.path.isdir(path) and not board.is_marked(path)  # the agent runs; the tree stays
    monkeypatch.setattr(board, 'mark_tree', real)
    monkeypatch.setattr(worktrees, '_live_agents', lambda p: [
        {'pane_id': '%5', 'target': 'agents:2', 'window_name': 'claude-feat', 'command': 'claude', 'agent': 'claude'}])
    assert worktrees.spawn_agent('claude', 'proj', 'feat', run=Recorder())['reused'] is True and board.is_marked(path)


def test_spawn_checks_the_agent_before_touching_git(w, claude_bin):
    with pytest.raises(registry.AgentError, match='not installed'):
        worktrees.spawn_agent('muse', 'proj', 'feat', run=Recorder())
    with pytest.raises(registry.AgentError, match='unknown agent'):
        worktrees.spawn_agent('bash', 'proj', 'feat', run=Recorder())
    assert not os.path.exists(os.path.join(w.top, 'proj.feat'))


# ---------------------------------------------------------------------------
# the MCP tools and the CLI share the implementation

def call_tool(name, **kw):
    server = mcp_server.build_server()

    async def go():
        return await server.call_tool(name, kw)
    return anyio.run(go)


def test_mcp_tools_round_trip(w, claude_bin, monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(tmux, 'run_checked', rec)
    # there is no command parameter, so an extra one is ignored and the fixed argv still runs
    call_tool('start_agent', agent='claude', repo='proj', branch='feat', command='bash -c id')
    argv = rec.new_windows()[0]
    assert argv[argv.index('-c') + 1] == os.path.join(w.top, 'proj.feat')
    assert argv[argv.index('--') + 1:] == ['/bin/bash', '-l']
    line, = rec.typed()
    assert line[-5:] == ['--', '/usr/bin/env', '--', 'CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=0', claude_bin]
    assert not any('bash -c id' in a or a == 'id' for call in rec.calls for a in call)
    call_tool('list_worktrees', repo='proj')
    call_tool('remove_worktree', repo='proj', branch='feat')
    assert not os.path.exists(os.path.join(w.top, 'proj.feat'))
    with pytest.raises(Exception, match='uncommitted'):
        open(os.path.join(w.repo, 'dirt'), 'w').close()
        call_tool('start_agent', agent='claude', repo='proj', branch='feat2')


def test_cli_matches(w, claude_bin, monkeypatch, capsys):
    from tangentswarm import cli
    rec = Recorder()
    monkeypatch.setattr(tmux, 'run_checked', rec)
    assert cli.run_subcommand('start-agent', ['claude', 'proj', 'x/y', '--window', 'w1']) == 0
    argv = rec.new_windows()[0]
    assert argv[argv.index('-c') + 1] == os.path.join(w.top, 'proj.x-y')
    assert argv[argv.index('-n') + 1] == 'w1'
    assert cli.run_subcommand('worktrees', ['proj']) == 0
    assert 'proj.x-y' in capsys.readouterr().out
    assert cli.run_subcommand('remove-worktree', ['proj', 'main']) == 1
    assert 'plain checkout' in capsys.readouterr().err
    assert cli.run_subcommand('remove-worktree', ['proj', 'x/y']) == 0


# -- tangentswarm #285: the Project 6 worker cap on start_agent --------------------------------

def test_start_agent_in_a_project_6_repo_over_the_cap_is_refused(w, claude_bin):
    from tangentswarm import p6cap

    def at_cap():
        return f"{p6cap.LIVE_TARGET} live Project 6 workers (cap {p6cap.LIVE_TARGET})"
    sh('git', 'clone', '-q', w.origin, 'tangentswarm', cwd=w.top)
    rec = Recorder()
    with pytest.raises(WorktreeError, match='worker cap'):
        worktrees.spawn_agent('claude', 'tangentswarm', 'feat', run=rec, refuse=lambda p: None, cap=at_cap)
    assert rec.new_windows() == []
    worktrees.spawn_agent('claude', 'tangentswarm', 'feat', run=rec, refuse=lambda p: None, cap=lambda: None)
    assert len(rec.new_windows()) == 1


def test_start_agent_in_a_project_6_repo_is_held_by_the_memory_gate_with_no_bypass(w, claude_bin, monkeypatch):
    """tangentswarm #317: an injected cap=lambda: None (the force launcher's) adds no bypass:
    the memory and load gate (p6cap.full) still holds the start."""
    from tangentswarm import p6cap
    monkeypatch.setattr(p6cap, 'host_state', lambda: dict(current=None, high=None, max=None, avail=1400 * 1024 ** 2,
                                                          load=[0.0] * 3, cpus=8))
    sh('git', 'clone', '-q', w.origin, 'tangentswarm', cwd=w.top)
    rec = Recorder()
    with pytest.raises(WorktreeError, match='MemAvailable 1400 MB'):
        worktrees.spawn_agent('claude', 'tangentswarm', 'feat', run=rec, refuse=lambda p: None, cap=lambda: None)
    assert rec.new_windows() == []


def test_start_agent_in_another_repo_does_not_read_the_project_6_cap(w, claude_bin):
    rec = Recorder()

    def never():
        raise AssertionError('the Project 6 cap was read')
    worktrees.spawn_agent('claude', 'proj', 'feat', run=rec, refuse=lambda p: None, cap=never)
    assert len(rec.new_windows()) == 1


def test_start_agent_by_absolute_path_of_a_project_6_checkout_is_capped(w, claude_bin):
    """Codex on PR #292: the cap classifies the resolved checkout, not the argument."""
    from tangentswarm import p6cap
    sh('git', 'clone', '-q', w.origin, 'methodology', cwd=w.top)
    rec = Recorder()
    with pytest.raises(WorktreeError, match='worker cap'):
        worktrees.spawn_agent('claude', os.path.join(w.top, 'methodology'), 'feat', run=rec,
                              refuse=lambda p: None, cap=lambda: f"cap {p6cap.LIVE_TARGET}")
    assert rec.new_windows() == []


def test_start_agent_holds_the_cap_lock_until_the_new_agent_shows(w, claude_bin, monkeypatch):
    """Codex on PR #292: a second start must not get the lock before the first agent is visible."""
    from tangentswarm import p6cap
    sh('git', 'clone', '-q', w.origin, 'tangentswarm', cwd=w.top)
    seen = []

    def watch(pane, agent, wait=None):
        with p6cap.slot(timeout=0) as got:  # another start tries the lock while this one watches
            seen.append(got)
        return {'state': 'ready', 'blocked': None}
    monkeypatch.setattr(worktrees, '_watch_startup', watch)
    worktrees.spawn_agent('claude', 'tangentswarm', 'feat', run=Recorder(), refuse=lambda p: None, cap=lambda: None)
    assert seen == [False]


# ---------------------------------------------------------------------------
# tangentswarm #606: a branch checked out in a worktree made by hand

def _hand_tree(w, branch='feat', ahead=0):
    """Push branch to origin, then check it out by hand at <top>/proj-hand."""
    sh('git', 'switch', '-q', '-c', branch, cwd=w.other)
    commit(w.other, 'feat.txt', 'one')
    sh('git', 'push', '-q', 'origin', branch, cwd=w.other)
    sh('git', 'fetch', '-q', 'origin', cwd=w.repo)
    hand = os.path.join(w.top, 'proj-hand')
    sh('git', 'worktree', 'add', '-q', '--track', '-b', branch, hand, f'origin/{branch}', cwd=w.repo)
    for i in range(ahead):
        commit(hand, f'local{i}.txt')
    return os.path.realpath(hand)


def test_a_clean_hand_tree_at_the_pr_head_is_adopted(w):
    from tangentswarm import board
    hand = _hand_tree(w)
    out = worktrees.ensure_worktree('proj', 'feat', adopt=True)
    want = os.path.join(w.top, 'proj.feat')
    assert out['source'] == 'adopted' and out['path'] == want and out['moved_from'] == hand
    assert out['head'] == head(w.origin, 'feat')
    assert board.is_marked(want) and not os.path.exists(hand)  # moved: a worker tree by its name


def test_a_hand_tree_behind_the_pr_head_is_fast_forwarded_and_adopted(w):
    hand = _hand_tree(w)
    commit(w.other, 'more.txt')
    sh('git', 'push', '-q', 'origin', 'feat', cwd=w.other)
    out = worktrees.ensure_worktree('proj', 'feat', adopt=True)
    assert out['source'] == 'adopted' and head(out['path']) == head(w.origin, 'feat')


def test_without_adopt_the_hand_tree_is_still_refused(w):
    hand = _hand_tree(w)
    with pytest.raises(worktrees.CheckedOutElsewhere, match='already checked out at') as e:
        worktrees.ensure_worktree('proj', 'feat')
    assert e.value.path == hand and e.value.branch == 'feat' and e.value.reason == ''


@pytest.mark.parametrize('case, why', [
    ('dirty', 'uncommitted or untracked'),
    ('untracked', 'uncommitted or untracked'),
    ('ahead', 'ahead of the PR head'),
    ('process', 'a live process'),
    ('pane', 'a live process'),
])
def test_a_hand_tree_that_cannot_be_used_is_refused_with_its_reason(w, monkeypatch, case, why):
    from tangentswarm import board
    hand = _hand_tree(w, ahead=1 if case == 'ahead' else 0)
    before = head(hand)
    if case == 'dirty':
        with open(os.path.join(hand, 'feat.txt'), 'w') as f:
            f.write('changed')
    if case == 'untracked':
        open(os.path.join(hand, 'new.txt'), 'w').close()
    if case == 'process':
        monkeypatch.setattr(worktrees, 'processes_in', lambda p: [(4242, 'claude')] if p == hand else [])
    if case == 'pane':
        monkeypatch.setattr(worktrees, '_all_panes', lambda: [{
            'pane_id': '%7', 'current_path': hand, 'window_name': 'hand', 'current_command': 'bash',
            'session': 's', 'window_index': '1'}])
    with pytest.raises(worktrees.CheckedOutElsewhere, match=why) as e:
        worktrees.ensure_worktree('proj', 'feat', adopt=True)
    assert e.value.path == hand and why in e.value.reason
    assert head(hand) == before and not board.is_marked(hand)  # nothing changed in the tree


def test_a_hand_tree_outside_the_agent_root_is_refused(w):
    _hand_tree(w)
    out = os.path.join(str(w.tmp), 'elsewhere')
    sh('git', 'worktree', 'move', os.path.join(w.top, 'proj-hand'), out, cwd=w.repo)
    with pytest.raises(worktrees.CheckedOutElsewhere, match='outside'):
        worktrees.ensure_worktree('proj', 'feat', adopt=True)
