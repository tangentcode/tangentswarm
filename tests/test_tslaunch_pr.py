"""tangentswarm #474: a worker start keyed by an open PR that closes no issue (TSPRLauncher).
Every GitHub, git, tmux and Claude call is a fake (test_tslaunch.World): no network."""
import json

import pytest

from tangentswarm import tslaunch as L, spool
from test_tslaunch import TS, World, B6, status

BR = 'docs-for-472'


class PRWorld(World):
    """World with PR #40: open on branch BR, labels, a card in a column, closing no issue."""

    def __init__(self, tmp_path, pr_state='OPEN', pr_labels=(), col='In Progress', **kw):
        kw.setdefault('remote', {BR})
        kw.setdefault('prs', {BR: (40, 'Docs for tangentswarm#472')})
        super().__init__(tmp_path, **kw)
        # tangentswarm #818: a given brief is used only when it is an existing file
        (tmp_path / 'rework.md').write_text('rework the PR')
        self.pr_state, self.pr_labels, self.col = pr_state, list(pr_labels), col

    def gql(self, q, owner=None, name=None, n=None, **kw):
        if n != 40:
            raise RuntimeError(f'unexpected read {q[:40]}')  # the runner field write: a note, not a fail
        items = [{'id': 'PRITEM40', 'project': {'id': B6.id}, 'fieldValueByName': status(self.col)}]
        return {'repository': {'issueOrPullRequest': {
            'state': self.pr_state, 'headRefName': BR, 'projectItems': {'nodes': items},
            'labels': {'nodes': [{'name': x} for x in self.pr_labels]}}}}

    def pr_launcher(self, **kw):
        kw.setdefault('brief', self.tmp / 'rework.md')
        return L.TSPRLauncher(self.repo, 40, 'PR #40', gql=self.gql, sh=self.sh, git=self.git,
                              worktree=self.worktree, start=self.start, admit=lambda: self._admit,
                              refuse=lambda wt: self._refuse, briefs=self.tmp / 'briefs', agent_root='/ver',
                              wt_branch=lambda p: self.wts.get(str(p)),
                              running=self._running or (lambda pane: self.agents[-1] if self.agents else None),
                              cap=lambda: None, slot=_slot, hold=self.hold, **kw)

    def hold(self, *a, **kw):
        self.held = (a, kw)


class _slot:
    def __enter__(self):
        return True

    def __exit__(self, *a):
        return False


def test_a_pr_with_no_issue_gets_a_worker_on_its_own_branch(tmp_path):
    w = PRWorld(tmp_path)
    notes = w.pr_launcher().run()
    assert w.worktrees == [('tangentswarm', BR)]
    assert w.starts == [(f'swarm-40-{BR}', f'/ver/tangentswarm.{BR}', str(tmp_path / 'rework.md'))]
    assert notes[-1].startswith('started Claude') and 'brief line sent' in notes[-1]
    assert w.writes() == []  # no branch, no PR, no card move: the PR and its card are there


def test_a_branch_whose_open_pr_is_another_one_is_refused(tmp_path):
    w = PRWorld(tmp_path, prs={BR: (41, 'Closes #9')})
    with pytest.raises(RuntimeError, match='not this PR'):
        w.pr_launcher().run()
    assert w.starts == []


@pytest.mark.parametrize('state', ['CLOSED', 'MERGED'])
def test_a_pr_closed_after_the_queue_starts_nothing(tmp_path, state):
    """Class 1: read right before the start."""
    w = PRWorld(tmp_path, pr_state=state)
    assert 'no worker start' in w.pr_launcher().run()[-1]
    assert w.starts == [] and w.worktrees == []


def test_a_hold_label_set_after_the_queue_starts_nothing(tmp_path):
    w = PRWorld(tmp_path, pr_labels=['blocked'])
    w.pr_launcher().run()
    assert w.starts == [] and w.worktrees == []


def test_a_full_cap_keeps_it_as_a_pr_launch(tmp_path):
    """A held PR launch is queued again as a PR launch, never as an issue launch."""
    w = PRWorld(tmp_path)
    lz = w.pr_launcher()
    lz._cap = lambda: 'cap 3 of 3'
    with pytest.raises(L.AtCap):
        lz.run()
    a, kw = w.held
    assert a[:2] == (TS, 40) and kw['kind'] == L.PR and kw['brief'] == tmp_path / 'rework.md'
    assert w.starts == []


def test_a_deferred_retry_goes_back_to_the_held_queue_as_a_pr_launch(tmp_path):
    """tangentswarm #920: retry_held queued it (held_at), then admission holds the start."""
    w = PRWorld(tmp_path, admit=(False, 'slice full'))
    with pytest.raises(L.Deferred, match='slice full'):
        w.pr_launcher(held_at=7.0).run()
    a, kw = w.held
    assert a[:2] == (TS, 40) and kw['kind'] == L.PR and kw['at'] == 7.0
    assert kw['brief'] == tmp_path / 'rework.md' and w.starts == []


def test_a_first_deferral_keeps_the_pr_launch(tmp_path):
    """tangentswarm #942: no Backlog issue stands for it, so no pull would launch it again."""
    w = PRWorld(tmp_path, admit=(False, 'slice full'))
    lz = w.pr_launcher(by=L.UNBLOCKED)
    with pytest.raises(L.Deferred, match='waits in the held queue'):
        lz.run()
    a, kw = w.held
    assert a[:2] == (TS, 40) and kw['kind'] == L.PR and kw['brief'] == tmp_path / 'rework.md'
    assert kw['by'] == L.UNBLOCKED and not kw['fails'] and 'not_before' not in kw  # not a fail
    assert w.starts == [] and w.worktrees == [] and w.writes() == []


def test_a_pr_closed_before_the_deferral_is_not_kept(tmp_path):
    """Class 1: the PR is read before admission."""
    w = PRWorld(tmp_path, pr_state='MERGED', admit=(False, 'slice full'))
    w.held = None
    w.pr_launcher().run()
    assert w.held is None and w.starts == []


def test_the_held_queue_and_the_spool_keep_the_kind(tmp_path, monkeypatch):
    path = tmp_path / 'held.json'
    L.hold(TS, 40, 'PR #40', brief='/b.md', why='cap', path=path, kind=L.PR)
    L.hold(TS, 40, 'PR #40', why='cap again', path=path)  # a hold again keeps it a PR launch
    assert L.held(path)[f'{TS}#40']['kind'] == L.PR
    monkeypatch.setattr(L.p6cap, 'headroom', lambda **k: (5, 'room'))
    done, left = L.retry_held(path=path, live=0, out=lambda x: None)
    assert done == [f'{TS}#40'] and left == 0
    req, = spool.in_flight(ops=('tslaunch',))
    assert req['kind'] == L.PR and req['issue'] == 40 and req['brief'] == '/b.md'


def test_execute_starts_a_pr_launch_with_the_pr_launcher(monkeypatch):
    made = []

    class Fake:
        def __init__(self, repo, n, title, **kw):
            made.append((repo, n, kw.get('brief')))

        def run(self):
            return ['ok']
    monkeypatch.setattr(L, 'TSPRLauncher', Fake)
    out = L.execute({'repo': TS, 'issue': 40, 'title': 'PR #40', 'kind': L.PR, 'brief': '/b.md'},
                    launcher=None)
    assert out['ok'] and made == [(TS, 40, '/b.md')]


def test_a_pr_launch_needs_a_brief():
    with pytest.raises(ValueError, match='needs a brief'):
        L.queue_pr(TS, 40, 'PR #40', None)
    with pytest.raises(ValueError, match='needs a brief'):
        L.TSPRLauncher(TS, 40, 'PR #40')


def test_read_pick_skips_pr_launches():
    """A held PR launch never reads issue(number:) of a PR: that read fails the whole query."""
    seen = []
    recs = [(f'{TS}#40', {'repo': TS, 'issue': 40, 'kind': L.PR}), (f'{TS}#98', {'repo': TS, 'issue': 98})]
    L.read_pick(recs, gql=lambda q: seen.append(q) or {})
    assert 'number:98' in seen[0] and 'number:40' not in seen[0]


def test_every_issue_brief_names_the_cross_repo_closing_keyword(tmp_path):
    text = L.brief_text(TS, 98, 'T', 'b', 108, tmp_path)
    assert 'Closes OWNER/REPO#N' in text and 'Closes #N' in text


def test_the_spool_request_is_json(tmp_path):
    rid = L.queue_pr(TS, 40, 'PR #40', '/b.md')
    req = json.loads((spool.SPOOL / f'{rid}.req.json').read_text())
    assert req['kind'] == L.PR and L.in_flight() == {(TS, 40)}


@pytest.mark.parametrize('change', [{'pr_state': 'CLOSED'}, {'pr_state': 'MERGED'}, {'branch': 'other-branch'}])
def test_a_pr_closed_or_moved_during_the_worktree_step_gets_no_worker(tmp_path, change):
    """Codex on PR #480 (class 1): the PR is read again right before the start. It closes,
    merges or gets another head branch while the worktree is made: no worker starts."""
    w = PRWorld(tmp_path)
    w.branch = BR
    real_gql, real_wt = w.gql, w.worktree

    def gql(q, owner=None, name=None, n=None, **kw):
        d = real_gql(q, owner, name, n, **kw)
        d['repository']['issueOrPullRequest']['headRefName'] = w.branch
        return d

    def worktree(name, branch):
        out = real_wt(name, branch)
        if 'pr_state' in change:
            w.pr_state = change['pr_state']
        else:
            w.branch = change['branch']
        return out
    w.gql, w.worktree = gql, worktree
    notes = w.pr_launcher().run()
    assert w.worktrees == [('tangentswarm', BR)] and w.starts == []
    assert any('no start' in x for x in notes)


def test_the_issue_launch_reads_its_pr_state_before_the_start(tmp_path):
    """The same class in the issue launcher: its PR closed during the steps: no worker."""
    from test_tslaunch import World as IW
    w = IW(tmp_path)
    real = w.gql
    closed = {'now': False}

    def gql(q, owner, name, n):
        d = real(q, owner, name, n)
        if n != 98 and closed['now']:
            d['repository']['issueOrPullRequest']['state'] = 'CLOSED'
        return d
    real_wt = w.worktree

    def worktree(name, branch):
        closed['now'] = True
        return real_wt(name, branch)
    w.gql, w.worktree = gql, worktree
    w.launcher().run()
    assert w.starts == []
