"""tangentswarm #563: protected branch names are per repo. `work` is the integration branch of
tangentcode/platform only; on every other repo it is an ordinary branch (tanco PR #9 sat as a
draft: the handoff refused its head `work`). The launch never names a worker branch after a
name that is protected on any repo."""
import pytest

from conftest import _git
from test_launcher import Run, gate
from test_p6launch import TS, World
from tangentswarm import board, flow, launcher, slots, stophook, webhook, worker_mcp

P4, B6 = board.DEFAULT, board.for_repo(TS)
PLATFORM = board.PLATFORM_REPO
TANCO = 'tangentcode/tanco'


def make_board(repos, **kw):
    return board.Board(9, 'PVT_9', 'F9', B6.option, repos, False, **kw)


# -- the per-repo list (board config) ---------------------------------------------------------

def test_the_platform_list_is_kept_as_it_is():
    assert board.protected_branches(PLATFORM) == board.PLATFORM_PROTECTED
    assert {'main', 'work', 'deploy', 'pages-site', 'pr-screenshots', 'parked', 'swarm-shots'} == board.PLATFORM_PROTECTED
    assert flow.PROTECTED_BRANCHES == webhook.PROTECTED_BRANCHES == board.PLATFORM_PROTECTED


def test_another_repo_protects_main_and_its_default_branch_only():
    assert board.protected_branches(TS) == {'main'}
    assert 'work' not in board.protected_branches(TS)
    assert board.protected_branches(TS, 'trunk') == {'main', 'trunk'}
    # a repo on no board, and an unknown repo
    assert board.protected_branches(TANCO, 'master') == {'main', 'master'}
    assert board.protected_branches(None) == {'main'}


def test_a_board_sets_its_own_list_for_every_repo_or_per_repo(monkeypatch):
    b = make_board([TANCO, 'tangentcode/b4'], protected=['main', 'release'])
    assert b.protected_for(TANCO) == b.protected_for('tangentcode/b4') == {'main', 'release'}
    b = make_board([TANCO, 'tangentcode/b4'], protected={TANCO: ['gh-pages']}, base={'tangentcode/b4': 'dev'})
    assert b.protected_for(TANCO) == {'gh-pages', 'main'}          # its list, plus its base (main)
    assert b.protected_for('tangentcode/b4') == {'main', 'dev'}    # the default, plus its base
    monkeypatch.setattr(board, 'BOARDS', [P4, b])
    assert board.protected_branches(TANCO, 'trunk') == {'gh-pages', 'main', 'trunk'}
    assert 'work' not in board.protected_branches(TANCO)


def test_the_key_is_read_from_the_boards_entry():
    d = {'number': 9, 'id': 'PVT_9', 'status_field': 'F9', 'repos': [TANCO], 'protected': ['main', 'live']}
    assert board._board(d, B6.option, False).protected_for(TANCO) == {'main', 'live'}


@pytest.mark.parametrize('bad', ['work', [1], {TANCO: 'work'}, [''], True])
def test_a_wrong_protected_value_raises(bad):
    with pytest.raises(ValueError, match='board 9: protected must be'):
        make_board([TANCO], protected=bad)


def test_the_union_of_every_repo_has_the_platform_list_and_each_boards_names(monkeypatch):
    assert board.PLATFORM_PROTECTED <= board.protected_anywhere()
    b = make_board([TANCO], protected=['live'], base='dev')
    monkeypatch.setattr(board, 'BOARDS', [P4, b])
    assert board.protected_anywhere() == board.PLATFORM_PROTECTED | {'live', 'dev'}


# -- the handoff (stophook.pushed_head: the Stop hook, the MCP tools, the done report) --------

def tree(tmp_path, monkeypatch, name, branch, default='main'):
    monkeypatch.setattr(board, 'swarm_made', lambda repo, name, path: True)  # #556 x #570: as conftest's swarm_made_trees
    """A worker worktree <tmp>/<name> on a pushed branch, cloned from a bare origin."""
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    origin = tmp_path / f'{name}-origin.git'
    _git(tmp_path, 'init', '-q', '--bare', '-b', default, str(origin))
    w = tmp_path / name
    _git(tmp_path, 'clone', '-q', str(origin), str(w))
    _git(w, 'config', 'user.email', 't@example.com')
    _git(w, 'config', 'user.name', 't')
    (w / 'a.txt').write_text('1\n')
    _git(w, 'add', '.')
    _git(w, 'commit', '-qm', 'base')
    _git(w, 'push', '-q', 'origin', f'HEAD:{default}')
    _git(w, 'remote', 'set-head', 'origin', default)
    _git(w, 'checkout', '-q', '-B', branch)
    (w / 'b.txt').write_text('x\n')
    _git(w, 'add', '.')
    _git(w, 'commit', '-qm', 'feat')
    _git(w, 'push', '-q', 'origin', branch)
    return w


def test_the_same_branch_name_is_refused_on_platform_and_fine_on_another_repo(tmp_path, monkeypatch):
    """Class 4: `work` in two repos must not collide."""
    p = tree(tmp_path, monkeypatch, 'platform.x', 'work')
    t = tree(tmp_path, monkeypatch, 'tangentswarm.x', 'work')
    assert stophook.repo_of(p) == PLATFORM and stophook.repo_of(t) == TS
    assert stophook.pushed_head(p) == (None, 'on work')
    assert stophook.pushed_head(t) == ('work', _git(t, 'rev-parse', 'HEAD'))


@pytest.mark.parametrize('name', sorted(board.PLATFORM_PROTECTED - {'main', 'work'}))
def test_a_platform_only_name_is_an_ordinary_branch_elsewhere(tmp_path, monkeypatch, name):
    t = tree(tmp_path, monkeypatch, 'tangentswarm.x', name)
    assert stophook.pushed_head(t)[0] == name


def test_main_and_the_default_branch_are_refused_on_every_repo(tmp_path, monkeypatch):
    t = tree(tmp_path, monkeypatch, 'tangentswarm.x', 'main', default='trunk')
    assert stophook.default_branch(t) == 'trunk'
    assert stophook.pushed_head(t) == (None, 'on main')
    _git(t, 'checkout', '-q', 'trunk')
    assert stophook.pushed_head(t) == (None, 'on trunk')


def test_a_configured_name_is_refused_on_its_repo_only(tmp_path, monkeypatch):
    b = make_board([TS], protected={TS: ['main', 'live']})
    monkeypatch.setattr(board, 'BOARDS', [P4, b])
    t = tree(tmp_path, monkeypatch, 'tangentswarm.x', 'live')
    p = tree(tmp_path, monkeypatch, 'platform.x', 'live')
    assert stophook.pushed_head(t) == (None, 'on live')
    assert stophook.pushed_head(p)[0] == 'live'


def test_a_tree_of_a_repo_on_no_board_is_read_by_its_origin(tmp_path, monkeypatch):
    """A tanco tree is no swarm-flow worker tree here: its origin remote names the repo."""
    t = tree(tmp_path, monkeypatch, 'tanco.x', 'work')
    assert stophook.pushed_head(t)[0] == 'work'
    monkeypatch.setattr(board, 'origin_repo', lambda path: PLATFORM)  # the same tree, were it platform's
    assert stophook.pushed_head(t) == (None, 'on work')


def test_the_done_report_of_a_work_branch_passes_the_branch_check(tmp_path, monkeypatch):
    """The handoff of a Project 6 worktree on `work` gets as far as the PR lookup (tanco #9)."""
    t = tree(tmp_path, monkeypatch, 'tangentswarm.x', 'work')
    asked = []
    res = worker_mcp.p6_done(t, TS, sh=lambda argv: asked.append(argv) or '[]')
    assert asked and 'on work' not in res['why'] and 'no open' in res['why']


# -- the launch: never a protected name of any repo -------------------------------------------

@pytest.mark.parametrize('title', sorted(board.PLATFORM_PROTECTED))
def test_a_project6_launch_never_takes_a_protected_name_of_any_repo(tmp_path, title):
    w = World(tmp_path)
    assert launcher.slug(title, 98) == title  # the plain slug is the protected name
    w.launcher(title=title).run()
    assert w.worktrees == [('tangentswarm', f'{title}-98')]
    assert not [a for a in w.gits if a[0] == 'push' and a[-1].endswith(f'refs/heads/{title}')]


def test_a_launch_skips_a_configured_name_of_another_board(tmp_path, monkeypatch):
    monkeypatch.setattr(board, 'BOARDS', [P4, B6, make_board([TANCO], protected=['live', 'live-98'])])
    w = World(tmp_path)
    w.launcher(title='Live').run()
    assert w.worktrees == [('tangentswarm', 'live-98-2')]


def test_a_platform_launch_never_takes_a_protected_name():
    lz = launcher.Launcher(g=gate(), run=Run(), git_dir='/nowhere')
    assert lz.pick_branch(412, 'Work') == 'work-412'
    assert lz.pick_branch(412, 'The main') == 'main-412'
    assert lz.pick_branch(412, 'Save icon') == 'save-icon'


def test_an_open_pr_on_a_protected_branch_of_its_repo_gets_no_worker(tmp_path):
    w = World(tmp_path, remote={'main'}, prs={'main': (50, 'Fixes #98')}, linked=[(50, 'main', 'OPEN', TS)])
    with pytest.raises(RuntimeError, match='PR #50 on main, which is a protected branch'):
        w.launcher().run()
    assert w.worktrees == [] and w.starts == []


def test_an_open_pr_on_work_of_another_repo_keeps_its_worker(tmp_path):
    """`work` is protected on platform only: the PR of tangentswarm on `work` is reused."""
    w = World(tmp_path, remote={'work'}, prs={'work': (50, 'Fixes #98')}, linked=[(50, 'work', 'OPEN', TS)])
    w.launcher().run()
    assert w.worktrees == [('tangentswarm', 'work')]


def test_a_platform_launch_checks_the_numbered_fallback_too(monkeypatch):
    """Codex on PR #570: a list with both the slug and <slug>-<N> gave the protected <slug>-<N>."""
    monkeypatch.setattr(board, 'BOARDS', [P4, B6, make_board([TANCO], protected=['live', 'live-412'])])
    lz = launcher.Launcher(g=gate(), run=Run(), git_dir='/nowhere')
    assert lz.pick_branch(412, 'Live') == 'live-412-2'
    # the name is taken by another PR: the next name is never a protected one either
    monkeypatch.setattr(board, 'BOARDS', [P4, B6, make_board([TANCO], protected=['save-icon-412'])])
    taken = launcher.Launcher(g=gate(), run=Run(branch_exists=True, pr_exists='Fixes #7'), git_dir='/nowhere')
    assert taken.pick_branch(412, 'Save icon') == 'save-icon-412-2'
    own = launcher.Launcher(g=gate(), run=Run(branch_exists=True, pr_exists='Fixes #412'), git_dir='/nowhere')
    assert own.pick_branch(412, 'Save icon') == 'save-icon'


def test_a_platform_launch_with_no_name_left_makes_nothing(monkeypatch):
    names = ['live', 'live-412'] + [f'live-412-{k}' for k in range(2, 6)]
    monkeypatch.setattr(board, 'BOARDS', [P4, B6, make_board([TANCO], protected=names[:-1])])
    lz = launcher.Launcher(g=gate(), run=Run(), git_dir='/nowhere')
    with pytest.raises(RuntimeError, match='are protected names'):
        lz.pick_branch(412, 'Live')


def test_a_project6_launch_with_every_name_protected_makes_nothing(tmp_path, monkeypatch):
    names = ['live', 'live-98'] + [f'live-98-{k}' for k in range(2, 6)]
    monkeypatch.setattr(board, 'BOARDS', [P4, B6, make_board([TANCO], protected=names)])
    w = World(tmp_path)
    with pytest.raises(RuntimeError, match='no free branch name'):
        w.launcher(title='Live').run()
    assert w.worktrees == [] and w.starts == []
