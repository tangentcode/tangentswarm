"""tangentswarm #606: a PR whose branch is checked out in a worktree made by hand. A clean tree
at (or behind) the PR head is the worker's worktree; any other one parks the card in Needs
Input with one comment and one MethBot exception (key launch:<repo>#<n>), and is not retried.
Every GitHub, git, tmux and Claude call is a fake (test_p6launch.World): no network."""
import json

import pytest

from tangentswarm import board, p6launch as L, worktrees
from tangentswarm.worktrees import CheckedOutElsewhere
from test_p6launch import METH, SLUG, TS, World, B6, status
from test_p6launch_pr import BR, PRWorld

HAND = '/ver/hand-made'
REASONS = {
    'dirty': 'it has uncommitted or untracked changes (1 paths, first: M x)',
    'ahead': 'its HEAD aaaaaaaa is ahead of the PR head bbbbbbbb or off it',
    'live': 'a live process is in it: pid 42 (claude)',
}


class Tells:
    def __init__(self):
        self.sent = []

    def __call__(self, kind, repo, pr, head=None, key='', reason=None):
        self.sent.append(dict(kind=kind, repo=repo, pr=pr, head=head, key=key, reason=reason))
        return True


def _tree(w, tree, branch):
    """The worktree step of world w: the hand tree is taken (clean) or refused with a reason."""
    def make(name, b):
        w.worktrees.append((name, b))
        if tree == 'clean':
            return HAND
        raise CheckedOutElsewhere(f"branch {b!r} is already checked out at {HAND}, and it cannot be the "
                                  f"worker's worktree: {REASONS[tree]}", path=HAND, branch=b, reason=REASONS[tree])
    return make


def _setup(tmp_path, kind, repo, tree):
    """(world, launcher, card item, card number) for one matrix row."""
    if kind == 'pr':
        w = PRWorld(tmp_path, repo=repo)
        lz = w.pr_launcher()
        card, n, branch = 'PRITEM40', 40, BR
    elif kind == 'issue-pr':
        w = World(tmp_path, repo=repo, remote={'x'}, prs={'x': (77, 'Fixes #98')},
                  linked=[(77, 'x', 'OPEN', repo)], pr_col=board.IN_PROGRESS)
        lz = w.launcher()
        card, n, branch = 'PR77', 77, 'x'
    else:  # an issue with no PR yet: its own card is parked
        w = World(tmp_path, repo=repo)
        lz = w.launcher()
        card, n, branch = 'ISSUE98', 98, SLUG
    lz._worktree = _tree(w, tree, branch)
    lz._park_tell = Tells()
    return w, lz, card, n


# (launch kind, repo, hand tree) -> 'start' (the worker runs in the hand tree) or 'park'
STATE_MATRIX = [
    (kind, repo, tree, 'start' if tree == 'clean' else 'park')
    for kind in ('pr', 'issue-pr', 'issue')
    for repo in (TS, METH)
    for tree in ('clean', 'dirty', 'ahead', 'live')
]


@pytest.mark.parametrize('kind, repo, tree, want', STATE_MATRIX)
def test_state_matrix(tmp_path, kind, repo, tree, want):
    w, lz, card, n = _setup(tmp_path, kind, repo, tree)
    launch_n = lz.n
    if want == 'start':
        lz.run()
        assert len(w.starts) == 1 and w.starts[0][1] == HAND
        assert (card, B6.option[board.NEEDS_INPUT]) not in w.moves()
        assert lz._park_tell.sent == []
        return
    with pytest.raises(L.Parked, match=HAND):
        lz.run()
    assert w.starts == []
    assert w.moves()[-1] == (card, B6.option[board.NEEDS_INPUT])
    comments = [a for a in w.gh if a[:4] == ['gh', 'api', '-X', 'POST'] and a[4].endswith(f'/issues/{n}/comments')]
    assert len(comments) == 1 and HAND in comments[0][-1] and REASONS[tree] in comments[0][-1]
    body = comments[0][-1].removeprefix('body=')
    assert len([x for x in body.splitlines() if x.strip() and not x.startswith('<!--')]) == 1  # one line
    sent, = lz._park_tell.sent
    assert sent['kind'] == 'exception' and sent['repo'] == repo and sent['pr'] == n
    assert sent['key'] == f'launch:{repo}#{launch_n}' and HAND in sent['reason'] and REASONS[tree] in sent['reason']
    assert len(sent['head']) == 40
    assert f'{repo}#{launch_n}' not in json.dumps(L.held())  # parked: no held run again


def test_a_parked_card_is_not_parked_again(tmp_path):
    """Class 5: the same launch again (the unpark, the sweep) finds the card in Needs Input and
    stops before the worktree step: no second comment, no second exception."""
    w, lz, card, n = _setup(tmp_path, 'pr', TS, 'dirty')
    with pytest.raises(L.Parked):
        lz.run()
    w.col = board.NEEDS_INPUT
    w2 = w.pr_launcher()
    w2._worktree, w2._park_tell = lz._worktree, Tells()
    notes = w2.run()
    assert 'held on purpose' in notes[-1] and w2._park_tell.sent == []
    assert len([a for a in w.gh if a[-1].startswith('body=')]) == 1


def test_a_failed_park_is_not_recorded_and_the_launch_is_kept(tmp_path):
    """Class 3: the card move fails: no exception is sent, the launch is kept for a run again."""
    w, lz, card, n = _setup(tmp_path, 'pr', TS, 'dirty')
    real = w.sh

    def sh(argv, check=True):
        if argv[:3] == ['gh', 'project', 'item-edit']:
            raise RuntimeError('GitHub is down')
        return real(argv, check=check)
    lz._sh = sh
    with pytest.raises(RuntimeError, match='GitHub is down'):
        lz.run()
    assert lz._park_tell.sent == []
    a, kw = w.held
    assert kw['fails'] == 1 and 'GitHub is down' in kw['why']


def test_execute_reports_a_park_as_no_fail(tmp_path):
    """No failed record (the pull backoff) and no second exception from execute."""
    class Fake:
        def __init__(self, *a, **k):
            pass

        def run(self):
            raise L.Parked('parked in Needs Input')
    out = L.execute({'repo': TS, 'issue': 40, 'title': 'PR #40', 'kind': L.PR, 'brief': '/b.md',
                     'by': 'pull'}, launcher=Fake, tell=lambda *a, **k: pytest.fail('told twice'))
    assert out == {'ok': True, 'issue': 40, 'repo': TS, 'parked': 'parked in Needs Input'}
    assert L.failed_records() == {}


def test_the_adopted_tree_is_moved_to_the_worker_path_and_the_brief_names_it(tmp_path, monkeypatch):
    w = World(tmp_path)
    lz = w.launcher()
    lz._worktree = None
    monkeypatch.setattr(lz, 'plain', lambda: '/ver/tangentswarm')
    monkeypatch.setattr(board, 'mark_tree', lambda p: None)
    asked = []

    def ensure(name, branch, adopt=False):
        asked.append((name, branch, adopt))
        return {'path': f'/ver/tangentswarm.{SLUG}', 'source': 'adopted', 'moved_from': HAND}
    monkeypatch.setattr(worktrees, 'ensure_worktree', ensure)
    notes = lz.run()
    assert asked == [('tangentswarm', SLUG, True)]
    assert any('made by hand' in x and HAND in x and f'moved to /ver/tangentswarm.{SLUG}' in x for x in notes)
    assert w.starts[0][1] == f'/ver/tangentswarm.{SLUG}'
    assert f'/ver/tangentswarm.{SLUG}' in (tmp_path / 'briefs' / f'swarm-108-{SLUG}.md').read_text()


class Elsewhere(World):
    """A local branch ahead of origin's tip; git worktree list says where it is checked out."""

    def __init__(self, tmp_path, at, **kw):
        super().__init__(tmp_path, **kw)
        self.at = at

    def git(self, args, check=True):
        if args[:2] == ['worktree', 'list']:
            self.gits.append(args)
            return (f"worktree /ver/tangentswarm\nHEAD {'a' * 40}\nbranch refs/heads/main\n\n"
                    + (f"worktree {self.at}\nHEAD {'b' * 40}\nbranch refs/heads/x\n" if self.at else ''))
        return super().git(args, check=check)


@pytest.mark.parametrize('at, want', [(HAND, 'ours'), (None, 'conflict'), ('/ver/tangentswarm.x', 'conflict')])
def test_a_local_branch_off_origin_in_a_hand_tree_goes_to_the_worktree_step(tmp_path, at, want):
    """owner(): the hand tree's HEAD is the local branch, so its tip differs from origin's. The
    worktree step decides (adopt or park); with no hand tree it is still a conflict."""
    w = Elsewhere(tmp_path, at, remote={'x'}, prs={'x': (77, 'Fixes #98')}, local={'x': 'b' * 40})
    assert w.launcher().owner('x') == want
