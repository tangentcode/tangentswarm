"""tangentswarm #538: a worker tree is a tree the swarm made, not a tree with a worker's name.

board.worktree_repo reads the swarm marker of the tree (board.mark_tree: a file in the tree's
own git directory). A tree made by hand (~/ver/implish.rtl-eval) has none: no cap counts it,
no worker tool takes it for a worker tree and no cleanup removes it. Every test uses real
git worktrees under a temp directory."""
import os
import subprocess

import pytest

from tangentswarm import board, brief, mergecleanup as C, p6launch, p6merge, slots, worktrees
from tangentswarm.worktrees import WorktreeError

from test_mergecleanup import World, gone

TS, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'


def git(cwd, *args):
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def w(tmp_path, monkeypatch):
    for k, v in {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com', 'GIT_COMMITTER_NAME': 't',
                 'GIT_COMMITTER_EMAIL': 't@example.com', 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'),
                 'GIT_CONFIG_NOSYSTEM': '1'}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [])
    world = World(tmp_path)
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(world.top))
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', world.top)
    return world


def by_hand(w, name, branch):
    """A tree that a person made with git worktree add: no swarm marker."""
    return w.worktree(name, branch, made=False)[0]


# -- board.worktree_repo ---------------------------------------------------------------------------

def test_a_tree_made_by_hand_is_not_a_worker_tree_and_a_marked_one_is(w):
    hand = by_hand(w, 'tangentswarm', 'rtl-eval')
    made, _ = w.worktree('tangentswarm', 'fix-x')
    assert board.worktree_repo('tangentswarm.rtl-eval', hand) is None
    assert board.worktree_repo('tangentswarm.fix-x', made) == TS
    assert slots.project6_repo(hand) is None and slots.project6_repo(made) == TS


def test_the_marker_is_read_again_on_every_call(w):
    """Class 1: the answer is never kept. A tree that is marked later counts from then on, and
    a tree whose marker is gone no longer counts."""
    path = by_hand(w, 'tangentswarm', 'later')
    assert board.worktree_repo('tangentswarm.later', path) is None
    marker = board.mark_tree(path)
    assert board.worktree_repo('tangentswarm.later', path) == TS
    marker.unlink()
    assert board.worktree_repo('tangentswarm.later', path) is None


def test_the_marker_is_not_in_the_work_tree_and_goes_with_the_tree(w):
    path, _ = w.worktree('tangentswarm', 'fix-x')
    assert worktrees._dirty_lines(path) == []  # the marker never makes the tree dirty
    assert board.MARKER not in os.listdir(path)
    plain = w.top / 'tangentswarm'
    git(plain, 'worktree', 'remove', path)
    git(plain, 'branch', '-D', 'fix-x')
    git(plain, 'worktree', 'add', '-q', '-b', 'fix-x', path, 'main')  # a person makes a tree at the same path later
    assert board.worktree_repo('tangentswarm.fix-x', path) is None


def test_a_path_that_is_no_linked_worktree_is_never_a_worker_tree(w, tmp_path):
    plain = w.repo('tangentswarm')
    clone = w.top / 'tangentswarm.copy'  # a plain clone with a worker's name: its .git is a directory
    subprocess.run(['git', 'clone', '-q', str(plain), str(clone)], check=True, capture_output=True)
    assert board.tree_gitdir(clone) is None and board.worktree_repo('tangentswarm.copy', clone) is None
    assert board.worktree_repo('tangentswarm.none', w.top / 'tangentswarm.none') is None  # no tree there
    with pytest.raises(OSError):
        board.mark_tree(clone)
    with pytest.raises(OSError):
        board.mark_tree(w.top / 'tangentswarm.none')


def test_a_name_with_no_path_is_only_read_as_a_name():
    assert board.worktree_repo('tangentswarm.fix-x') == TS  # no tree is checked: nothing acts on it
    assert board.worktree_repo('platform.x') is None


def test_a_tree_from_before_the_marker_counts_by_its_worker_brief(w, tmp_path):
    """The swarm wrote a brief <window code>-<PR>-<slug>.md for each worker it started. That is
    the record of a tree it made before this change. The brief is keyed by the repo's window
    code (class 4): a brief of another repo with the same slug says nothing."""
    old = by_hand(w, 'tangentswarm', 'old-worker')
    hand = by_hand(w, 'tangentswarm', 'rtl-eval')
    meth = by_hand(w, 'methodology', 'old-worker')
    briefs = tmp_path / 'briefs'
    briefs.mkdir()
    (briefs / f"{board.window_code(TS)}-12-old-worker.md").write_text('brief')
    (briefs / f"{board.window_code(TS)}-13-rtl-eval-2.md").write_text('brief')   # another slug
    (briefs / '14.txt').write_text('a platform brief')
    assert board.worktree_repo('tangentswarm.old-worker', old) == TS
    assert board.worktree_repo('tangentswarm.rtl-eval', hand) is None
    assert board.worktree_repo('methodology.old-worker', meth) is None  # the brief is tangentswarm's
    (briefs / f"{board.window_code(METH)}-12-old-worker.md").write_text('brief')
    assert board.worktree_repo('methodology.old-worker', meth) == METH
    # a brief alone, with no tree, is no worker tree
    assert board.worktree_repo('tangentswarm.old-worker', w.top / 'nowhere' / 'tangentswarm.old-worker') is None


def test_a_tree_from_before_the_marker_counts_by_the_idle_sweeps_brief(w, tmp_path, monkeypatch):
    """Codex on PR #556: a PR that the idle sweep adopted has only the brief sweep-<repo>-<PR>.md
    (sweep.write_brief), with no slug in its name. Its text names the repo and the branch. The
    repo is read as owner/name (class 4), so the brief of another repo's PR says nothing."""
    from tangentswarm import sweep
    monkeypatch.setattr(sweep, 'original_brief', lambda c: None)
    adopted = by_hand(w, 'tangentswarm', 'docs-adopted')
    other = by_hand(w, 'tangentswarm', 'docs-other')
    meth = by_hand(w, 'methodology', 'docs-adopted')

    def card(repo, n, branch):
        return dict(repo=repo, n=n, branch=branch, url=f'https://github.com/{repo}/pull/{n}', issues=[(1, 't')])
    path = sweep.write_brief(card(TS, 41, 'docs/adopted'), 'rule', 'in Auto Review with no worker')
    assert path.name == 'sweep-tangentswarm-41.md'
    assert board.worktree_repo('tangentswarm.docs-adopted', adopted) == TS  # docs/adopted is docs-adopted
    assert board.worktree_repo('tangentswarm.docs-other', other) is None     # another branch
    assert board.worktree_repo('methodology.docs-adopted', meth) is None     # another repo
    # the worker cap counts the adopted worker, as before the marker
    assert p6merge.live_workers(panes=[(adopted, 'claude'), (other, 'claude')], root=str(w.top)) == 1
    (tmp_path / 'briefs' / 'sweep-tangentswarm-42.md').write_text('not a sweep brief')  # an unreadable one is skipped
    assert board.worktree_repo('tangentswarm.docs-other', other) is None


def test_a_sweep_brief_of_a_branch_that_is_no_worker_branch_name_is_skipped(w, monkeypatch):
    """Codex on PR #556: the sweep writes its brief before the launch checks the branch name. A
    brief of a branch such as feature+test must not make the read of any tree of the repo raise
    (the worker cap reads every tree): it is skipped, and the briefs after it are still read."""
    from tangentswarm import sweep
    monkeypatch.setattr(sweep, 'original_brief', lambda c: None)
    adopted = by_hand(w, 'tangentswarm', 'adopted')
    hand = by_hand(w, 'tangentswarm', 'rtl-eval')
    for n, branch in ((40, 'feature+test'), (41, '../x'), (42, 'adopted')):  # the bad ones sort first
        sweep.write_brief(dict(repo=TS, n=n, branch=branch, url='u', issues=[(1, 't')]), 'rule', 'idle')
    with pytest.raises(WorktreeError):
        worktrees.branch_slug('feature+test')
    assert board.worktree_repo('tangentswarm.rtl-eval', hand) is None
    assert board.worktree_repo('tangentswarm.adopted', adopted) == TS
    assert p6merge.live_workers(panes=[(hand, 'claude'), (adopted, 'claude')], root=str(w.top)) == 1


# -- the swarm marks the trees it makes ------------------------------------------------------------

def test_ensure_worktree_marks_each_tree_it_makes_and_no_tree_that_was_there(w):
    plain = w.repo('tangentswarm')
    git(plain, 'branch', 'local-one', 'main')
    git(plain, 'push', '-q', 'origin', 'main:refs/heads/pushed-one')
    for branch, source in (('new-one', 'new'), ('local-one', 'local'), ('pushed-one', 'origin')):
        out = worktrees.ensure_worktree('tangentswarm', branch)
        assert out['source'] == source and board.is_marked(out['path'])
        assert board.worktree_repo(os.path.basename(out['path']), out['path']) == TS
    hand = by_hand(w, 'tangentswarm', 'rtl-eval')
    assert worktrees.ensure_worktree('tangentswarm', 'rtl-eval')['source'] == 'existing'
    assert not board.is_marked(hand)  # a reused tree made by hand stays a tree made by hand


def test_a_tree_that_cannot_be_marked_is_not_left_as_an_unmarked_worker_tree(w, monkeypatch):
    """Class 3: the tree counts as made only when the marker is written. A failed mark removes
    the new tree, so the run again makes it and marks it (never 'existing' with no marker)."""
    w.repo('tangentswarm')
    real = board.mark_tree

    def fail(path):
        raise OSError('disk full')
    monkeypatch.setattr(board, 'mark_tree', fail)
    with pytest.raises(WorktreeError, match='could not be marked'):
        worktrees.ensure_worktree('tangentswarm', 'feat')
    assert gone(w.top / 'tangentswarm.feat')
    monkeypatch.setattr(board, 'mark_tree', real)
    out = worktrees.ensure_worktree('tangentswarm', 'feat')
    assert out['source'] != 'existing' and board.is_marked(out['path'])


def test_a_launch_marks_the_tree_it_starts_its_worker_in(w, monkeypatch):
    """A launch that reuses a tree (a run again of a held launch, or a tree from before the
    marker that owner() found to be the issue's) starts a worker there: it is a worker tree."""
    path = by_hand(w, 'tangentswarm', 'feat')
    monkeypatch.setattr(worktrees, 'ensure_worktree', lambda name, branch, adopt=False: {'path': path, 'source': 'existing'})
    run = p6launch.P6Launcher(TS, 538, 'title')
    assert str(run.worktree('feat')) == path and board.is_marked(path)
    assert str(run.worktree('feat')) == path and board.is_marked(path)  # safe to run again


# -- the worker cap --------------------------------------------------------------------------------

def test_a_claude_in_a_tree_made_by_hand_does_not_count_against_the_worker_cap(w):
    hand = by_hand(w, 'tangentswarm', 'rtl-eval')
    made, _ = w.worktree('tangentswarm', 'fix-x')
    panes = [(hand, 'claude'), (os.path.join(hand, 'tests'), 'node'), (made, 'claude')]
    # p6merge.live_workers is p6cap's own function (conftest replaces the name in p6cap)
    assert p6merge.live_workers(panes=panes, root=str(w.top)) == 1


# -- the cleanup -----------------------------------------------------------------------------------

def test_the_cleanup_never_removes_a_tree_made_by_hand(w):
    """The issue's case: PR #20 of the tree's branch merged, and the cleanup removed
    ~/ver/implish.front-rev-example. Now the tree, its branch and its windows stay."""
    path, head = w.worktree('tangentswarm', 'front-rev-example', made=False)
    w.panes.append(('@3', 'mine', path, 'bash'))
    r = C.after_merge(TS, 20, 'front-rev-example', head, **w.kw())
    assert r['state'] == C.DONE and any('no swarm marker' in n for n in r['notes'])
    assert os.path.isdir(path) and 'front-rev-example' in w.branches('tangentswarm')
    assert w.killed == [] and w.exited == [] and w.reports == [] and C.load() == {}


def test_the_sweep_removes_the_marked_tree_and_leaves_the_one_made_by_hand(w):
    hand, h1 = w.worktree('tangentswarm', 'by-hand', made=False)
    made, h2 = w.worktree('tangentswarm', 'by-swarm')
    prs = {'by-hand': [dict(number=20, state='MERGED', headRefName='by-hand', headRefOid=h1)],
           'by-swarm': [dict(number=21, state='MERGED', headRefName='by-swarm', headRefOid=h2)]}
    C.sweep(repos=[TS], prs=lambda repo: prs, out=lambda line: None, **w.kw())
    assert os.path.isdir(hand) and 'by-hand' in w.branches('tangentswarm')
    assert gone(made) and 'by-swarm' not in w.branches('tangentswarm')


def test_the_cleanup_reads_the_marker_on_each_attempt(w):
    """Class 1: a pending cleanup of a busy worker reads the marker again on the next pass. A
    marker that is gone by then (the tree is no longer the swarm's) stops the removal."""
    path, head = w.worktree('tangentswarm', 'busy')
    w.worker(path, '@7', status='busy')
    assert C.after_merge(TS, 30, 'busy', head, **w.kw())['state'] == C.BUSY
    w.claudes[path][0]['status'] = 'idle'
    (board.tree_gitdir(path) / board.MARKER).unlink()
    assert C.retry(TS, 30, **w.kw())['state'] == C.DONE
    assert os.path.isdir(path) and w.exited == [] and w.killed == [] and C.load() == {}


def test_the_trees_of_a_board_outside_the_swarm_flow_keep_their_cleanup(w):
    """Only board.worktree_repo's trees (the swarm-flow boards) need the marker. A platform
    worker tree is made by the platform launcher and is cleaned up as before."""
    path, head = w.worktree('platform', 'ptw-quiz', made=False)
    assert C.after_merge('tangentcode/platform', 501, 'ptw-quiz', head, **w.kw())['state'] == C.DONE
    assert gone(path) and 'ptw-quiz' not in w.branches('platform')


# -- tangentswarm #606, Codex on PR #608: an adopted hand tree is a normal worker tree ------------

def _hand_on_pushed_branch(w, branch='issue-deps'):
    """A tree made by hand at ~/ver/tangentswarm-hand on a branch that origin has."""
    plain = w.repo('tangentswarm')
    hand = w.top / 'tangentswarm-hand'
    git(plain, 'worktree', 'add', '-q', '-b', branch, str(hand), 'main')
    git(hand, 'commit', '-q', '--allow-empty', '-m', 'work')
    git(hand, 'push', '-q', 'origin', branch)
    return hand


def test_an_adopted_tree_is_moved_to_the_worker_path_and_counts_for_the_cap(w):
    """Codex P1 (1): the cap and the worker discovery find a worker tree by its <repo>.<slug>
    name, so the adopted tree is moved there. A Claude in it counts, like in any worker tree."""
    hand = _hand_on_pushed_branch(w)
    out = worktrees.ensure_worktree('tangentswarm', 'issue-deps', adopt=True)
    want = str((w.top / 'tangentswarm.issue-deps').resolve())
    assert out['source'] == 'adopted' and out['path'] == want and out['moved_from'] == str(hand.resolve())
    assert not hand.exists() and board.is_marked(want)
    assert board.worktree_repo('tangentswarm.issue-deps', want) == TS
    assert p6merge.live_workers(panes=[(want, 'claude')], root=str(w.top)) == 1


def test_a_later_launch_reuses_the_adopted_tree_with_its_worker_in_it(w, monkeypatch):
    """Codex P1 (2): the next launch (a run again, a resend of the brief) finds the tree at the
    worker path: 'existing', never a second adoption, even with the worker's pane in it."""
    _hand_on_pushed_branch(w)
    first = worktrees.ensure_worktree('tangentswarm', 'issue-deps', adopt=True)
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [{
        'pane_id': '%3', 'current_path': first['path'], 'window_name': 'swarm-5-issue-deps',
        'current_command': 'claude', 'session': 'agents', 'window_index': '1'}])
    again = worktrees.ensure_worktree('tangentswarm', 'issue-deps', adopt=True)
    assert again['source'] == 'existing' and again['path'] == first['path']


def test_a_hand_tree_is_not_adopted_when_the_worker_path_is_taken(w):
    hand = _hand_on_pushed_branch(w)
    (w.top / 'tangentswarm.issue-deps').mkdir()
    with pytest.raises(worktrees.CheckedOutElsewhere, match='worker path .* exists'):
        worktrees.ensure_worktree('tangentswarm', 'issue-deps', adopt=True)
    assert hand.exists() and not board.is_marked(hand)


def test_a_hand_tree_with_submodules_is_not_adopted(w, monkeypatch):
    """git worktree move refuses a tree with submodules: it is parked, never half moved."""
    hand = _hand_on_pushed_branch(w)
    monkeypatch.setattr(worktrees, 'has_submodules', lambda p: True)
    with pytest.raises(worktrees.CheckedOutElsewhere, match='submodules'):
        worktrees.ensure_worktree('tangentswarm', 'issue-deps', adopt=True)
    assert hand.exists()
