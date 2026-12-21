"""Project 6 launcher with no AI (tangentswarm #98). Every GitHub, git, tmux and Claude call is
a fake: no network in these tests."""
import json

import pytest

from tangentswarm import alerts, board, boards, eventdb, p6launch as L, spool

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
B6 = board.for_repo(TS)
HEAD = 'c' * 40
TITLE = 'Project 6 launcher: start Backlog workers with no AI'
SLUG = 'project-6-launcher-start'


def status(col):
    return {'name': col, 'optionId': B6.option[col]}


class World:
    """GitHub (gql, gh), git, the worktree maker, the Claude start and admission, all fake."""

    def __init__(self, tmp_path, repo=TS, issue_state='OPEN', issue_col=board.BACKLOG, remote=(), prs=None,
                 pr_col=None, admit=(True, 'room'), refuse=None, start=None, tips=None,
                 local=None, wts=None, linked=(), labels=(), running=None):
        self.tmp, self.repo = tmp_path, repo
        self.issue_state, self.issue_col, self.pr_col = issue_state, issue_col, pr_col
        self.remote = set(remote)            # branches on origin
        self.tips = dict(tips or {})         # branch -> its tip commit subject
        self.local = dict(local or {})       # local branch -> its tip ('tip:<b>' is origin's tip)
        self.wts = dict(wts or {})           # worktree path -> the branch it has
        self.body = 'Build a Project 6 launcher with no AI.'
        self.labels = list(labels)           # the issue's labels (agent:<name> picks the worker)
        self._running = running              # pane -> the agent that runs in it (default: the one started)
        self.linked = list(linked)           # [(PR, branch, state, repo)] PRs that close #98
        self.prs = dict(prs or {})           # branch -> (number, body)
        self.gh, self.gits, self.worktrees, self.starts, self.agents = [], [], [], [], []
        self._admit, self._refuse, self._start = admit, refuse, start
        self.project_items = []              # the project's own items (tangentswarm #544)

    # -- fakes ---------------------------------------------------------------------------
    def gql(self, q, owner=None, name=None, n=None, **v):
        if q == boards.CONTENT_ITEMS_Q:  # tangentswarm #544: the project's own items
            return {'node': {'items': {'nodes': self.project_items}}}
        assert f'{owner}/{name}' == self.repo
        if n == 98:
            items = [{'id': 'ISSUE98', 'project': {'id': B6.id}, 'fieldValueByName': status(self.issue_col)}] \
                if self.issue_col else []
            refs = {'nodes': [{'number': p, 'headRefName': b, 'state': st, 'repository': {'nameWithOwner': rp}}
                              for p, b, st, rp in self.linked]}
            return {'repository': {'issueOrPullRequest': {'state': self.issue_state, 'projectItems': {'nodes': items},
                                                          'body': self.body,
                                                          'labels': {'nodes': [{'name': x} for x in self.labels]},
                                                          'closedByPullRequestsReferences': refs}}}
        items = [{'id': 'OTHER', 'project': {'id': 'P4'}, 'fieldValueByName': None}]
        if self.pr_col:
            items.append({'id': f'PR{n}', 'project': {'id': B6.id}, 'fieldValueByName': status(self.pr_col)})
        return {'repository': {'issueOrPullRequest': {'state': 'OPEN', 'projectItems': {'nodes': items}}}}

    def sh(self, argv, check=True):
        self.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'list']:
            b = argv[argv.index('--head') + 1]
            if b in self.prs:
                n, body = self.prs[b]
                return json.dumps({'number': n, 'body': body})
            return ''
        if argv[:3] == ['gh', 'pr', 'create']:
            b = argv[argv.index('--head') + 1]
            self.prs[b] = (108, argv[argv.index('--body') + 1])
            return f'https://github.com/{self.repo}/pull/108'
        if argv[:3] == ['gh', 'project', 'item-add']:
            return json.dumps({'id': 'PRITEM'})
        return ''

    def git(self, args, check=True):
        self.gits.append(args)
        if args[0] == 'ls-remote':
            b = args[2].removeprefix('refs/heads/')
            return f'tip:{b}\trefs/heads/{b}' if b in self.remote else ''
        if args[0] == 'rev-parse':
            return self.local.get(args[-1].removeprefix('refs/heads/'), '')
        if args[0] == 'log':
            return self.tips.get(args[-1].removeprefix('tip:'), 'Some other work')
        if args[0] == 'commit-tree':
            return 'f' * 40
        if args[0] == 'push':
            self.remote.add(args[-1].split('refs/heads/')[1])
        return ''

    def worktree(self, name, branch):
        self.worktrees.append((name, branch))
        return f'/ver/{name}.{branch}'

    def start(self, window, wt, path, agent='claude'):
        self.starts.append((window, str(wt), str(path)))
        self.agents.append(agent)
        if self._start:
            return self._start(window, wt, path)
        return {'window': window, 'pane': '%9', 'unit': f'swarm-{window}-abc'}

    def launcher(self, n=98, title=TITLE, **kw):
        return L.P6Launcher(self.repo, n, title, gql=self.gql, sh=self.sh, git=self.git, worktree=self.worktree,
                            start=self.start, admit=lambda: self._admit, refuse=lambda wt: self._refuse,
                            briefs=self.tmp / 'briefs', agent_root='/ver', wt_branch=lambda p: self.wts.get(str(p)),
                            running=self._running or (lambda pane: self.agents[-1] if self.agents else None), **kw)

    def moves(self):
        return [(a[a.index('--id') + 1], a[-1]) for a in self.gh if a[:3] == ['gh', 'project', 'item-edit']]

    def writes(self):
        return [a for a in self.gh if a[:3] in (['gh', 'pr', 'create'], ['gh', 'project', 'item-add'],
                                                ['gh', 'project', 'item-edit'])] + \
               [a for a in self.gits if a[0] in ('push', 'commit-tree')]


def test_a_backlog_issue_gets_branch_pr_cards_brief_worktree_window_and_claude(tmp_path):
    w = World(tmp_path)
    notes = w.launcher().run()
    # 1. the branch from origin/main with one empty start commit
    assert ['fetch', '-q', 'origin', 'main'] in w.gits
    assert ['commit-tree', 'origin/main^{tree}', '-p', 'origin/main', '-m', 'Start work on tangentswarm #98'] in w.gits
    assert ['push', '-q', 'origin', f"{'f' * 40}:refs/heads/{SLUG}"] in w.gits
    # 2. the draft PR, Fixes #N
    create = [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]
    assert create == [['gh', 'pr', 'create', '-R', TS, '--draft', '--base', 'main', '--head', SLUG,
                       '--title', TITLE, '--body', 'Fixes #98\n\nWorker agent: claude']]
    # 3. the PR card on Project 6 in In Progress; the issue card Backlog -> Active
    assert ['gh', 'project', 'item-add', str(B6.number), '--owner', 'tangentcode', '--url',
            f'https://github.com/{TS}/pull/108', '--format', 'json'] in w.gh
    assert w.moves() == [('PRITEM', B6.option[board.IN_PROGRESS]), ('ISSUE98', B6.option[board.ACTIVE])]
    assert all(a[a.index('--project-id') + 1] == B6.id for a in w.gh if a[:3] == ['gh', 'project', 'item-edit'])
    # 4. the brief file
    brief = tmp_path / 'briefs' / f'swarm-108-{SLUG}.md'
    text = brief.read_text()
    assert f'/ver/tangentswarm.{SLUG}' in text and f'branch {SLUG}' in text and 'PR is #108' in text
    assert f'gh issue view 98 --repo {TS} --comments' in text and 'MERGE-READY <full head sha>' in text
    assert '~/.venvs/swarm-tmux/bin/python -m pytest' in text
    # 5. the worktree and 6. the window with Claude and the brief line
    assert w.worktrees == [('tangentswarm', SLUG)]
    assert w.starts == [(f'swarm-108-{SLUG}', f'/ver/tangentswarm.{SLUG}', str(brief))]
    assert notes[-1] == f'started Claude in swarm-108-{SLUG} (%9, scope swarm-swarm-108-{SLUG}-abc); brief line sent'
    rows = eventdb.store().rows("source='board'")
    assert [r['action'] for r in rows] == [board.IN_PROGRESS, board.ACTIVE]


class Stacked(World):
    """tangentswarm #164: the issue body says "Builds on #90"; PR #90 is `pull`."""

    def __init__(self, tmp_path, pull, body='Builds on #90', **kw):
        super().__init__(tmp_path, **kw)
        self.body, self.pull = body, pull

    def sh(self, argv, check=True):
        if argv[:2] == ['gh', 'api'] and len(argv) == 3:
            self.gh.append(argv)
            return json.dumps(self.pull(argv[2])) if self.pull(argv[2]) else ''
        return super().sh(argv, check=check)


def open_pull(ref='parser-pr', state='open', repo=TS):
    return lambda path: ({'state': state, 'head': {'ref': ref, 'repo': {'full_name': repo}}}
                         if path == f'repos/{TS}/pulls/90' else None)


def test_an_issue_that_builds_on_an_open_pr_is_launched_on_its_branch(tmp_path):
    """tangentswarm #164: the new PR targets the parent's branch, so it shows only its own
    commits and files; its body and brief say so, with a compare link."""
    w = Stacked(tmp_path, open_pull())
    notes = w.launcher().run()
    assert ['gh', 'api', f'repos/{TS}/pulls/90'] in w.gh
    assert ['fetch', '-q', 'origin', 'parser-pr'] in w.gits
    assert ['commit-tree', 'origin/parser-pr^{tree}', '-p', 'origin/parser-pr', '-m',
            'Start work on tangentswarm #98'] in w.gits
    create, = [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]
    assert create[create.index('--base') + 1] == 'parser-pr'
    body = create[create.index('--body') + 1]
    assert body.startswith('Fixes #98\n\nWorker agent: claude\n\nBuilds on #90 (`parser-pr`).')
    assert f'https://github.com/{TS}/compare/parser-pr...{SLUG}' in body
    assert 'builds on #90: branch and PR on parser-pr' in notes
    text = (tmp_path / 'briefs' / f'swarm-108-{SLUG}.md').read_text()
    assert 'This PR builds on #90: its base is parser-pr' in text and 'rebase on main' in text


@pytest.mark.parametrize('pull, body', [
    (open_pull(state='closed'), 'Builds on #90'),                   # merged: build on main
    (open_pull(repo='someone/tangentswarm'), 'Builds on #90'),      # a fork's branch
    (open_pull(), 'Builds on tangentcode/methodology#90'),          # another repo (class 4)
    (lambda path: None, 'Builds on #90'),                           # the read failed
])
def test_a_parent_that_is_not_an_open_pr_of_the_repo_launches_on_main(tmp_path, pull, body):
    w = Stacked(tmp_path, pull, body=body)
    w.launcher().run()
    assert ['commit-tree', 'origin/main^{tree}', '-p', 'origin/main', '-m', 'Start work on tangentswarm #98'] in w.gits
    create, = [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]
    assert create[create.index('--base') + 1] == 'main' and 'Builds on' not in create[create.index('--body') + 1]


def test_the_parent_is_read_at_launch_not_before(tmp_path):
    """Class 1: the parent PR is read right before the branch is made, so a parent that merged
    after the issue was written gets a PR on main."""
    states = ['open']
    w = Stacked(tmp_path, lambda path: {'state': states[0], 'head': {'ref': 'parser-pr', 'repo': {'full_name': TS}}})
    lz = w.launcher()
    states[0] = 'closed'  # the parent merges between the pick and the launch
    lz.run()
    create, = [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]
    assert create[create.index('--base') + 1] == 'main'


def test_methodology_uses_meth_windows_and_its_own_checks(tmp_path):
    w = World(tmp_path, repo=METH)
    w.launcher().run()
    assert w.starts[0][0] == f'meth-108-{SLUG}' and w.worktrees == [('methodology', SLUG)]
    assert ['commit-tree', 'origin/main^{tree}', '-p', 'origin/main', '-m', 'Start work on methodology #98'] in w.gits
    text = (tmp_path / 'briefs' / f'meth-108-{SLUG}.md').read_text()
    assert "the repo's own checks" in text and 'swarm-tmux' not in text


def test_a_second_run_reuses_every_step(tmp_path):
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, pr_col=board.IN_PROGRESS,
              issue_col=board.ACTIVE)
    (tmp_path / 'briefs').mkdir()
    brief = tmp_path / 'briefs' / f'swarm-108-{SLUG}.md'
    brief.write_text('kept')
    notes = w.launcher().run()
    assert w.writes() == []  # no push, no new PR, no card add or move
    assert brief.read_text() == 'kept'
    assert f'branch {SLUG} exists' in notes and 'draft PR #108 exists' in notes
    assert len(w.starts) == 1  # the start itself refuses a window that runs an agent


def test_a_pr_card_in_another_column_moves_to_in_progress(tmp_path):
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, pr_col=board.BACKLOG)
    w.launcher().run()
    assert w.moves()[0] == ('PR108', B6.option[board.IN_PROGRESS])
    assert not [a for a in w.gh if a[:3] == ['gh', 'project', 'item-add']]


def test_a_branch_name_of_another_issue_gets_the_number(tmp_path):
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (50, 'Fixes #980')})
    w.launcher().run()
    assert ['push', '-q', 'origin', f"{'f' * 40}:refs/heads/{SLUG}-98"] in w.gits
    assert w.worktrees == [('tangentswarm', f'{SLUG}-98')] and w.starts[0][0] == f'swarm-108-{SLUG}-98'


def test_admission_that_holds_makes_nothing(tmp_path):
    w = World(tmp_path, admit=(False, 'slice full'))
    with pytest.raises(L.Deferred, match='slice full'):
        w.launcher().run()
    assert w.writes() == [] and w.worktrees == [] and w.starts == []
    assert not (tmp_path / 'briefs').exists()


def test_a_closed_issue_is_not_launched(tmp_path):
    w = World(tmp_path, issue_state='CLOSED')
    notes = w.launcher().run()
    assert notes == [f'{TS}#98 is closed: no launch'] and w.writes() == [] and w.starts == []


def test_a_live_claude_in_the_worktree_starts_nothing(tmp_path):
    w = World(tmp_path, refuse='another Claude is live in /ver/x (pid 7)')
    notes = w.launcher().run()
    assert w.starts == [] and notes[-1] == 'no start: another Claude is live in /ver/x (pid 7)'


def test_a_window_that_runs_an_agent_starts_nothing(tmp_path):
    w = World(tmp_path, start=lambda window, wt, path: {'window': window, 'pane': '%3', 'already': 'claude'})
    notes = w.launcher().run()
    assert notes[-1] == f'swarm-108-{SLUG} already runs claude in %3: no start'


def test_a_brief_line_that_was_not_sent_is_a_failure(tmp_path):
    w = World(tmp_path, start=lambda window, wt, path: {'window': window, 'pane': '%3', 'unit': 'u',
                                                        'brief_error': 'no ready Claude prompt'})
    with pytest.raises(RuntimeError, match='brief line was not sent: no ready Claude prompt'):
        w.launcher().run()


def test_only_project_6_repos():
    with pytest.raises(ValueError):
        L.P6Launcher('tangentcode/platform', 1, 't')


def test_closes_is_exact():
    p = L.P6Launcher(TS, 98, 't')
    assert p.closes('Fixes #98') and p.closes(f'closes {TS}#98') and not p.closes('Fixes #980')
    assert not p.closes('see #98')


# -- the spool op -------------------------------------------------------------------------

AFTER = {'repo': TS, 'pr': 90, 'head': HEAD}


class Fake:
    def __init__(self, raise_=None, notes=('ok',)):
        self.raise_, self.notes, self.made = raise_, list(notes), []

    def __call__(self, repo, n, title, **kw):
        self.made.append((repo, n, title))
        return self

    def run(self):
        if self.raise_:
            raise self.raise_
        return self.notes


def test_a_launch_is_queued_in_the_spool_and_counts_as_in_flight():
    rid = L.queue(TS, 98, TITLE, after=AFTER)
    req = json.loads((spool.SPOOL / f'{rid}.req.json').read_text())
    assert req['op'] == 'p6launch' and req['repo'] == TS and req['issue'] == 98 and req['after'] == AFTER
    assert L.in_flight() == {(TS, 98)}


def test_the_spool_serves_p6launch(monkeypatch):
    seen = []
    monkeypatch.setattr(L, 'execute', lambda req: seen.append(req) or {'ok': True})
    assert spool.execute({'op': 'p6launch', 'repo': TS, 'issue': 98}) == {'ok': True}
    assert seen == [{'op': 'p6launch', 'repo': TS, 'issue': 98}]


def test_execute_launches_and_logs_one_event():
    f = Fake()
    out = L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'after': AFTER}, launcher=f)
    assert out == {'ok': True, 'issue': 98, 'repo': TS, 'notes': ['ok']} and f.made == [(TS, 98, TITLE)]
    assert [r['action'] for r in eventdb.store().rows("source='p6launch'")] == ['launched']


@pytest.mark.parametrize('err, ok', [(RuntimeError('gh pr create: boom'), False), (L.Deferred('slice full'), True)])
def test_a_failed_or_deferred_launch_tells_methbot_once(err, ok):
    posts = []
    tell = lambda *a, **k: alerts.tell_methbot(*a, post=posts.append, **k)  # noqa: E731
    req = {'repo': METH, 'issue': 120, 'title': 't', 'after': AFTER}
    out = L.execute(req, launcher=Fake(err), tell=tell)
    assert out['ok'] is ok and out['methbot'] == 'True'
    assert len(posts) == 1 and posts[0]['kind'] == 'exception' and posts[0]['pr'] == 90
    assert f'{METH}#120 was not started' in posts[0]['reason'] and str(err) in posts[0]['reason']
    L.execute(req, launcher=Fake(err), tell=tell)
    assert len(posts) == 1  # once per merge and issue


def test_a_hand_launch_with_no_merge_tells_nobody():
    out = L.execute({'repo': TS, 'issue': 98}, launcher=Fake(RuntimeError('x')),
                    tell=lambda *a, **k: pytest.fail('no MethBot POST'))
    assert out['ok'] is False and out['methbot'] == 'None'


# -- Codex on PR #108: a branch or PR of other work is never reused ----------------------------

def test_both_names_of_other_work_give_the_next_free_name(tmp_path):
    # Codex's case: the slug and <slug>-98 both belong to other issues' open PRs
    w = World(tmp_path, remote={SLUG, f'{SLUG}-98'}, prs={SLUG: (50, 'Fixes #980'), f'{SLUG}-98': (60, 'Fixes #7')})
    w.launcher().run()
    assert ['push', '-q', 'origin', f"{'f' * 40}:refs/heads/{SLUG}-98-2"] in w.gits
    assert w.worktrees == [('tangentswarm', f'{SLUG}-98-2')]
    assert not [a for a in w.gh if a[:3] == ['gh', 'project', 'item-edit'] and 'PR60' in a]


def test_a_branch_with_no_pr_is_ours_only_with_this_issues_start_commit(tmp_path):
    # a launch that stopped after the push and before the PR: the branch is reused, no new push
    w = World(tmp_path, remote={SLUG}, tips={SLUG: 'Start work on tangentswarm #98'})
    w.launcher().run()
    assert not [a for a in w.gits if a[0] == 'push'] and w.worktrees == [('tangentswarm', SLUG)]
    # a branch with no PR and any other tip (another issue's start, or hand work) is not ours
    w = World(tmp_path / 'b', remote={SLUG}, tips={SLUG: 'Start work on tangentswarm #9'})
    w.launcher().run()
    assert w.worktrees == [('tangentswarm', f'{SLUG}-98')]


def test_no_free_name_makes_nothing(tmp_path):
    names = [SLUG, f'{SLUG}-98'] + [f'{SLUG}-98-{k}' for k in range(2, 6)]
    w = World(tmp_path, remote=set(names))
    with pytest.raises(RuntimeError, match='no free branch name'):
        w.launcher().run()
    assert w.writes() == [] and w.worktrees == [] and w.starts == []


def test_a_reused_pr_that_does_not_close_the_issue_is_refused(tmp_path):
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (50, 'Fixes #98')})
    lau = w.launcher()
    w.prs[SLUG] = (50, 'Fixes #7')  # the branch changed hands after the pick
    with pytest.raises(RuntimeError, match='PR #50 of .* does not close'):
        lau.draft_pr(SLUG)


# -- Codex on PR #108: a MethBot exception whose POST fails is kept and sent again --------------

@pytest.mark.parametrize('err', [RuntimeError('gh pr create: boom'), L.Deferred('slice full')])
def test_a_failed_methbot_post_is_kept_until_it_is_delivered(err):
    req = {'repo': METH, 'issue': 120, 'title': 't', 'after': AFTER}
    out = L.execute(req, launcher=Fake(err), tell=lambda *a, **k: alerts.tell_methbot(*a, post=lambda p: False, **k))
    assert 'True' not in out['methbot'] and len(list(L.pending_dir().glob('*.json'))) == 1
    down = lambda *a, **k: alerts.tell_methbot(*a, post=lambda p: False, **k)  # noqa: E731
    assert L.retry_pending(tell=down) == (0, 1)  # still down: kept
    posts = []
    up = lambda *a, **k: alerts.tell_methbot(*a, post=posts.append, **k)  # noqa: E731
    assert L.retry_pending(tell=up) == (1, 0)
    assert len(posts) == 1 and f'{METH}#120 was not started' in posts[0]['reason'] and posts[0]['pr'] == 90
    assert list(L.pending_dir().glob('*.json')) == [] and L.retry_pending(tell=up) == (0, 0)


def test_a_delivered_exception_leaves_no_pending_file():
    posts = []
    L.execute({'repo': TS, 'issue': 98, 'after': AFTER}, launcher=Fake(RuntimeError('x')),
              tell=lambda *a, **k: alerts.tell_methbot(*a, post=posts.append, **k))
    assert len(posts) == 1 and not list(L.pending_dir().glob('*.json'))


def test_an_unreadable_pending_file_is_dropped():
    L.pending_dir().mkdir(parents=True)
    (L.pending_dir() / 'bad.json').write_text('{')
    assert L.retry_pending(tell=lambda *a, **k: pytest.fail('no POST')) == (0, 0)
    assert not (L.pending_dir() / 'bad.json').exists()


def test_the_daemon_retries_kept_exceptions_every_retry_every_seconds(monkeypatch):
    from tangentswarm import promoted
    p = promoted.Promoter(g={}, dry_run=False)
    calls = []
    retry = lambda: calls.append(1) or (0, 0)  # noqa: E731
    p.retry_p6launch(now=1000.0, retry=retry)
    p.retry_p6launch(now=1000.0 + L.RETRY_EVERY - 1, retry=retry)
    p.retry_p6launch(now=1000.0 + L.RETRY_EVERY, retry=retry)
    assert len(calls) == 2
    p.retry_p6launch(now=5000.0, retry=lambda: (_ for _ in ()).throw(OSError('x')))  # never raises


# -- Codex on PR #108 (adfa44e): local branches and worktrees count too ------------------------

def test_a_local_branch_or_worktree_of_other_work_is_never_used(tmp_path):
    # a local branch left after an old cleanup, not on origin: the name is not free
    w = World(tmp_path, local={SLUG: 'old'})
    w.launcher().run()
    assert w.worktrees == [('tangentswarm', f'{SLUG}-98')]
    # a worktree dir at the path with no origin branch
    w = World(tmp_path / 'b', wts={f'/ver/tangentswarm.{SLUG}': SLUG})
    w.launcher().run()
    assert w.worktrees == [('tangentswarm', f'{SLUG}-98')]


def test_local_state_of_our_own_branch_is_reused(tmp_path):
    # origin's branch is ours (open PR closes #98), the local branch has origin's tip, and the
    # worktree is on that branch: a run again of a launch
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, local={SLUG: f'tip:{SLUG}'},
              wts={f'/ver/tangentswarm.{SLUG}': SLUG})
    w.launcher().run()
    assert w.worktrees == [('tangentswarm', SLUG)] and not [a for a in w.gits if a[0] == 'push']


@pytest.mark.parametrize('kw, why', [
    ({'local': {SLUG: 'unpushed'}}, "local branch is at unpushed, not at origin's tip"),  # ahead (eb00f6b)
    ({'local': {SLUG: 'behind00'}}, "local branch is at behind00, not at origin's tip"),  # behind (1b255ee)
    ({'wts': {f'/ver/tangentswarm.{SLUG}': 'something-else'}}, 'is on something-else, not'),
])
def test_local_state_that_is_not_origins_tip_refuses_the_launch(tmp_path, kw, why):
    # Codex on PR #108: never a new name, PR and second worker for the same issue (eb00f6b), and
    # never a worker on a stale local tip, with no fast-forward (1b255ee)
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, **kw)
    with pytest.raises(RuntimeError, match='no second worker') as e:
        w.launcher().run()
    assert why in str(e.value) and 'nothing is made' in str(e.value)
    assert w.writes() == [] and w.worktrees == [] and w.starts == []


@pytest.mark.parametrize('kw', [
    {'local': {'renamed-branch': 'unpushed'}},
    {},
])
def test_an_open_pr_of_the_issue_on_another_name_is_used_or_refused(tmp_path, kw):
    # the issue's open PR is on a branch the title slug does not give (the title changed)
    linked = [(77, 'renamed-branch', 'OPEN', TS)]
    w = World(tmp_path, remote={'renamed-branch'}, prs={'renamed-branch': (77, 'Fixes #98')}, linked=linked, **kw)
    if kw:
        with pytest.raises(RuntimeError, match='no second worker'):
            w.launcher().run()
        assert w.writes() == [] and w.starts == []
        return
    notes = w.launcher().run()
    assert f'{TS}#98 already has open PR #77 on renamed-branch' in notes
    assert w.worktrees == [('tangentswarm', 'renamed-branch')] and w.starts[0][0] == 'swarm-77-renamed-branch'
    assert not [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]


def test_an_open_pr_of_the_issue_on_a_branch_of_other_work_is_refused(tmp_path):
    # tangentswarm #711: GitHub's link of PR #77 makes #77 the issue's own, whatever its body
    # says. The branch is other work when its open PR, read right before the reuse, is another
    # PR (#78) that GitHub does not link and that does not close the issue.
    w = World(tmp_path, remote={'x'}, prs={'x': (78, 'Fixes #5')}, linked=[(77, 'x', 'OPEN', TS)])
    with pytest.raises(RuntimeError, match='already has open PR #77 on x'):
        w.launcher().run()
    assert w.writes() == [] and w.starts == []


def test_closed_prs_do_not_count(tmp_path):
    w = World(tmp_path, linked=[(70, 'old', 'CLOSED', TS), (71, 'm', 'CLOSED', METH)])
    w.launcher().run()
    assert w.worktrees == [('tangentswarm', SLUG)]


# -- tangentswarm #114: an issue and its PR are in the same repo -------------------------------

def test_a_pr_asked_for_in_another_repo_is_refused_and_says_why(tmp_path):
    w = World(tmp_path)
    with pytest.raises(L.CrossRepo) as e:
        w.launcher(pr_repo=METH).run()
    why = str(e.value)
    assert f'{TS}#98 was not launched: its PR would be in {METH}, not in {TS}' in why
    assert 'must be in the same repo' in why and f'open a new issue in {METH}' in why
    assert w.writes() == [] and w.worktrees == [] and w.starts == [] and w.gits == []
    assert not (tmp_path / 'briefs').exists()


def test_a_pr_asked_for_in_the_issues_own_repo_launches(tmp_path):
    w = World(tmp_path)
    w.launcher(pr_repo=TS).run()
    assert w.worktrees == [('tangentswarm', SLUG)] and len(w.starts) == 1


def test_an_open_pr_of_another_repo_that_closes_the_issue_refuses_the_launch(tmp_path):
    w = World(tmp_path, linked=[(111, 'one-flow-every-board', 'OPEN', METH)])
    with pytest.raises(L.CrossRepo, match=f'its open PR {METH}#111 is in {METH}, not in {TS}'):
        w.launcher().run()
    assert w.writes() == [] and w.worktrees == [] and w.starts == []


def test_a_refused_cross_repo_launch_from_a_pull_tells_methbot(tmp_path):
    posts = []
    tell = lambda *a, **k: alerts.tell_methbot(*a, post=posts.append, **k)  # noqa: E731
    w = World(tmp_path)
    made = lambda repo, n, title, **kw: w.launcher(n, title, **kw)  # noqa: E731
    out = L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'after': AFTER, 'pr_repo': METH},
                    launcher=made, tell=tell)
    assert out['ok'] is False and 'CrossRepo' in out['error'] and 'same repo' in out['error']
    assert len(posts) == 1 and f'{TS}#98 was not started' in posts[0]['reason']
    assert w.writes() == []


def test_queue_and_the_cli_carry_pr_repo(capsys):
    rid = L.queue(TS, 98, TITLE, pr_repo=METH)
    assert json.loads((spool.SPOOL / f'{rid}.req.json').read_text())['pr_repo'] == METH
    rid = L.queue(TS, 99, TITLE)
    assert 'pr_repo' not in json.loads((spool.SPOOL / f'{rid}.req.json').read_text())
    assert L.main([TS, '98', 't', '--pr-repo', METH]) == 1  # refused before any read
    assert 'must be in the same repo' in capsys.readouterr().err


def test_owner_with_real_git_repos(tmp_path, monkeypatch):
    """Codex's repro: a local branch of unrelated work that origin does not have is not free."""
    import subprocess

    def g(*a, cwd=tmp_path):
        return subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
    root = tmp_path / 'ver'
    root.mkdir()
    g('init', '-q', '--bare', '-b', 'main', str(tmp_path / 'origin.git'))
    g('clone', '-q', str(tmp_path / 'origin.git'), str(root / 'tangentswarm'))
    repo = root / 'tangentswarm'
    for k, v in (('user.name', 't'), ('user.email', 't@example.invalid')):
        g('config', k, v, cwd=repo)
    g('commit', '-q', '--allow-empty', '-m', 'base', cwd=repo)
    g('push', '-q', 'origin', 'HEAD:main', cwd=repo)
    g('branch', 'mine', cwd=repo)
    g('commit', '-q', '--allow-empty', '-m', 'Unrelated local work', cwd=repo)
    g('branch', 'unrelated', cwd=repo)
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(root))
    lau = L.P6Launcher(TS, 98, TITLE, sh=lambda argv, check=True: '', agent_root=str(root))
    assert lau.owner('unrelated') == 'other'  # local only: never free
    assert lau.owner('nothing-here') == 'free'
    g('push', '-q', 'origin', 'mine', cwd=repo)  # origin has 'mine' with no PR and no start commit
    assert lau.owner('mine') == 'other'
    sha = g('commit-tree', 'origin/main^{tree}', '-p', 'origin/main', '-m', 'Start work on tangentswarm #98', cwd=repo)
    g('push', '-q', 'origin', f'{sha}:refs/heads/started', cwd=repo)
    assert lau.owner('started') == 'ours'  # a launch that stopped before its PR
    g('branch', 'started', 'unrelated', cwd=repo)  # but a local 'started' of other work
    assert lau.owner('started') == 'conflict'


def test_a_local_branch_behind_its_pr_is_a_conflict_with_real_git(tmp_path, monkeypatch):
    """Codex's repro on 1b255ee: the PR branch on origin has a commit the local branch lacks."""
    import subprocess

    def g(*a, cwd=tmp_path):
        return subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
    root = tmp_path / 'ver'
    root.mkdir()
    g('init', '-q', '--bare', '-b', 'main', str(tmp_path / 'origin.git'))
    g('clone', '-q', str(tmp_path / 'origin.git'), str(root / 'tangentswarm'))
    repo = root / 'tangentswarm'
    for k, v in (('user.name', 't'), ('user.email', 't@example.invalid')):
        g('config', k, v, cwd=repo)
    g('commit', '-q', '--allow-empty', '-m', 'base', cwd=repo)
    g('push', '-q', 'origin', 'HEAD:main', cwd=repo)
    start = g('commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'Start work on tangentswarm #98', cwd=repo)
    g('branch', 'worker', start, cwd=repo)
    impl = g('commit-tree', 'HEAD^{tree}', '-p', start, '-m', 'implementation', cwd=repo)
    g('push', '-q', 'origin', f'{impl}:refs/heads/worker', cwd=repo)
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(root))
    sh = lambda argv, check=True: json.dumps({'number': 108, 'body': 'Fixes #98'})  # noqa: E731
    lau = L.P6Launcher(TS, 98, TITLE, sh=sh, agent_root=str(root))
    assert lau.owner('worker') == 'conflict' and 'not at origin' in lau.why
    g('branch', '-f', 'worker', impl, cwd=repo)  # synced by hand: the same tip is reused
    assert lau.owner('worker') == 'ours'


def test_the_brief_has_the_issue_text(tmp_path):
    # Codex on PR #108 (50112ca): the worker has the spec without a GitHub read
    w = World(tmp_path)
    w.launcher().run()
    text = (tmp_path / 'briefs' / f'swarm-108-{SLUG}.md').read_text()
    assert text.endswith('## The issue text at launch\n\nBuild a Project 6 launcher with no AI.\n')


def test_a_long_issue_text_is_cut_and_an_empty_one_is_left_out():
    assert L.spec_section('') == ''
    out = L.spec_section('q' * (L.SPEC_MAX + 50))
    assert out.count('q') == L.SPEC_MAX and out.endswith('[cut: read the rest on GitHub]\n')


# -- worker agents (tangentswarm #231) --------------------------------------------------------

def test_no_agent_label_starts_claude_and_puts_no_label_on_the_pr(tmp_path):
    w = World(tmp_path)
    notes = w.launcher(check_agent=lambda a: None).run()
    assert w.agents == ['claude'] and 'worker agent claude' in notes
    assert not [a for a in w.gh if a[:3] == ['gh', 'api', '-X']]


def test_an_agent_label_starts_that_agent_and_is_copied_to_the_pr(tmp_path):
    w = World(tmp_path, labels=['bug', 'agent:muse'])
    notes = w.launcher(check_agent=lambda a: None).run()
    assert w.agents == ['muse']
    create = [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']][0]
    assert create[create.index('--body') + 1] == 'Fixes #98\n\nWorker agent: muse'
    assert ['gh', 'api', '-X', 'POST', f'repos/{TS}/issues/108/labels', '-f', 'labels[]=agent:muse'] in w.gh
    assert notes[-1] == f'started Muse in swarm-108-{SLUG} (%9, scope swarm-swarm-108-{SLUG}-abc); brief line sent'


def test_an_agent_the_swarm_cannot_run_is_refused_before_anything_is_made(tmp_path):
    w = World(tmp_path, labels=['agent:gemini'])
    with pytest.raises(L.workeragent.UnsupportedAgent, match='cannot run gemini as a worker yet'):
        # the real rules, with no real CLI: gemini's prompt detector is not verified, revive is Claude-only
        w.launcher(check_agent=lambda a: L.workeragent.refuse(a, installed=lambda x: True,
                                                              mcp=lambda x: False)).run()
    assert w.writes() == [] and w.starts == [] and w.worktrees == []


@pytest.mark.parametrize('labels', [['agent:muse', 'agent:gemini'], ['agent:grok']])
def test_a_bad_agent_label_is_refused_before_anything_is_made(tmp_path, labels):
    w = World(tmp_path, labels=labels)
    with pytest.raises(L.workeragent.UnsupportedAgent):
        w.launcher(check_agent=lambda a: None).run()
    assert w.writes() == [] and w.starts == []


def test_the_launch_row_names_the_agent():
    class Fake:
        agent = 'muse'

        def __init__(self, *a, **k):
            pass

        def run(self):
            return ['ok']
    L.execute({'repo': TS, 'issue': 98, 'title': 't'}, launcher=Fake)
    row = eventdb.store().rows("event='p6-launch'")[-1]
    assert json.loads(row['body']) == {'agent': 'muse', 'issue': 98}


def test_the_brief_line_waits_for_the_agents_blank_prompt(brief_path):
    told = []
    L.send_brief_to('muse', '%4', brief_path, watch=lambda p, a, wait: {'state': 'ready'},
                    tell=lambda p, text, agent: told.append((p, agent, text)))
    assert told and told[0][:2] == ('%4', 'muse') and brief_path in told[0][2]
    with pytest.raises(RuntimeError, match=r'muse in %4 is blocked \(trust\): no brief line sent'):
        L.send_brief_to('muse', '%4', brief_path, watch=lambda p, a, wait: {'state': 'blocked', 'blocked': 'trust'},
                        tell=lambda *a, **k: told.append(a))
    assert len(told) == 1


def test_a_started_worker_writes_one_start_row_and_a_running_one_none(tmp_path):
    """Codex on PR #240: the report measures from the worker's start, not from the draft PR."""
    w = World(tmp_path, labels=['agent:muse'])
    w.launcher(check_agent=lambda a: None).run()
    rows = eventdb.store().rows("event='worker-start'")
    assert [(r['pr'], r['repo'], r['action']) for r in rows] == [(108, TS, 'muse')]
    w2 = World(tmp_path, start=lambda *a: {'window': 'w', 'pane': '%9', 'already': 'claude'})
    w2.launcher(check_agent=lambda a: None).run()
    assert len(eventdb.store().rows("event='worker-start'")) == 1


@pytest.mark.parametrize('runs, brief_error', [(None, None), ('claude', None), (None, 'no prompt')])
def test_a_launch_line_with_no_running_agent_writes_no_start_row(tmp_path, runs, brief_error):
    """Codex on PR #240: the start row needs the agent running in the pane, not only the typed
    line (it exited at once, another agent runs, or it never came up and the brief failed)."""
    start = (lambda *a: {'window': 'w', 'pane': '%9', 'unit': 'u', 'brief_error': brief_error}) if brief_error else None
    w = World(tmp_path, labels=['agent:muse'], running=lambda pane: runs, start=start)
    with pytest.raises(RuntimeError, match=f"no muse runs in %9 after the start \\(it runs {runs or 'nothing'}\\)"):
        w.launcher(check_agent=lambda a: None).run()
    assert eventdb.store().rows("event='worker-start'") == []


def test_a_running_agent_whose_brief_failed_keeps_its_start_row(tmp_path):
    w = World(tmp_path, start=lambda *a: {'window': 'w', 'pane': '%9', 'unit': 'u', 'brief_error': 'timeout'})
    with pytest.raises(RuntimeError, match='brief line was not sent: timeout'):
        w.launcher(check_agent=lambda a: None).run()
    assert [r['action'] for r in eventdb.store().rows("event='worker-start'")] == ['claude']


def test_running_agent_reads_the_pane(monkeypatch):
    from tangentswarm import agents
    monkeypatch.setattr(agents, 'pane_agent', lambda p: {'agent': 'muse'})
    assert L.running_agent('%1') == 'muse' and L.running_agent(None) is None

    def gone(p):
        raise agents.NotAnAgentPane('gone')
    monkeypatch.setattr(agents, 'pane_agent', gone)
    assert L.running_agent('%1') is None


# -- tangentswarm #250: the idle sweep starts a worker with its own brief ----------------------

def test_a_given_brief_is_used_in_place_of_the_launch_brief(tmp_path):
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, pr_col=board.IN_PROGRESS,
              issue_col=board.ACTIVE)
    given = tmp_path / 'sweep-tangentswarm-108.md'
    given.write_text('pick up idle work')
    notes = w.launcher(brief=str(given)).run()
    assert w.starts == [(f'swarm-108-{SLUG}', f'/ver/tangentswarm.{SLUG}', str(given))]
    assert not (tmp_path / 'briefs' / f'swarm-108-{SLUG}.md').exists()
    assert f'brief {given} (given)' in notes and w.writes() == []


def test_the_brief_goes_through_the_queue_and_execute(tmp_path):
    rid = L.queue(TS, 98, TITLE, brief=tmp_path / 'b.md')
    req = json.loads((spool.SPOOL / f'{rid}.req.json').read_text())
    assert req['brief'] == str(tmp_path / 'b.md')
    seen = []

    def make(repo, n, title, **kw):
        seen.append(kw)
        return Fake()
    L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'brief': '/b.md'}, launcher=make)
    L.execute({'repo': TS, 'issue': 98, 'title': TITLE}, launcher=make)
    assert seen == [{'brief': '/b.md'}, {}]


# -- tangentswarm #243: a board-flow issue gets the state-matrix section in its brief ----------

def test_a_board_flow_issue_gets_the_state_matrix_in_its_brief(tmp_path):
    w = World(tmp_path)
    w.body = 'With Final Review full, fill.py requests two pulls.'
    w.launcher().run()
    text = (tmp_path / 'briefs' / f'swarm-108-{SLUG}.md').read_text()
    assert '## State matrix (board-flow change)' in text and 'tests/test_*matrix*.py' in text


def test_an_issue_off_the_board_flow_gets_no_state_matrix(tmp_path):
    w = World(tmp_path)
    w.launcher().run()
    assert '## State matrix' not in (tmp_path / 'briefs' / f'swarm-108-{SLUG}.md').read_text()


class RaceWorld(World):
    """tangentswarm #315: the webhook adds the PR card between the launch's read and its
    item-add, so item-add fails with "Content already exists in this project"."""

    def __init__(self, tmp_path, race_col=board.BACKLOG, error='Content already exists in this project', **kw):
        super().__init__(tmp_path, **kw)
        self.race_col, self.error = race_col, error

    def sh(self, argv, check=True):
        if argv[:3] == ['gh', 'project', 'item-add']:
            self.gh.append(argv)
            self.pr_col = self.race_col  # the webhook's card is there now (None: not found)
            raise RuntimeError(f"gh project item-add: {self.error}")
        return super().sh(argv, check=check)


@pytest.mark.parametrize('race_col', [board.BACKLOG, board.IN_PROGRESS])
def test_item_add_already_exists_is_success_and_the_held_record_is_dropped(tmp_path, race_col):
    L.hold(TS, 98, TITLE, why='at cap')
    assert L.held()
    w = RaceWorld(tmp_path, race_col=race_col)
    notes = w.launcher().run()
    assert [a for a in w.gh if a[:3] == ['gh', 'project', 'item-add']]  # the add was tried
    moves = [('PR108', B6.option[board.IN_PROGRESS])] if race_col != board.IN_PROGRESS else []
    assert w.moves() == moves + [('ISSUE98', B6.option[board.ACTIVE])]
    assert f'PR #108: already on the board (item PR108, {race_col})' in notes
    assert len(w.starts) == 1  # the launch went on to the worker
    assert L.held() == {}  # tangentswarm #315: the held record is dropped


def test_item_add_already_exists_but_no_item_found_fails_and_keeps_the_held_record(tmp_path):
    L.hold(TS, 98, TITLE, why='at cap')
    w = RaceWorld(tmp_path, race_col=None)
    with pytest.raises(RuntimeError, match='already on the board, but no item'):
        w.launcher().run()
    assert w.starts == [] and w.moves() == []
    assert f'{TS}#98' in L.held()  # no success recorded: a retry launches it again


def test_item_add_already_exists_and_the_item_is_only_in_the_projects_items(tmp_path):
    """tangentswarm #544: the add says the card is there, the PR's projectItems has none, and
    the project's own items have it. The launch goes on with that item."""
    L.hold(TS, 98, TITLE, why='at cap')
    w = RaceWorld(tmp_path, race_col=None)
    w.project_items = [
        {'id': 'ELSE108', 'isArchived': False, 'fieldValueByName': status(board.READY),  # class 4: another repo's #108
         'content': {'__typename': 'PullRequest', 'number': 108, 'repository': {'nameWithOwner': 'tangentcode/methodology'}}},
        {'id': 'BOARD108', 'isArchived': False, 'fieldValueByName': status(board.BACKLOG),
         'content': {'__typename': 'PullRequest', 'number': 108, 'repository': {'nameWithOwner': TS}}}]
    notes = w.launcher().run()
    assert w.moves() == [('BOARD108', B6.option[board.IN_PROGRESS]), ('ISSUE98', B6.option[board.ACTIVE])]
    assert f'PR #108: already on the board (item BOARD108, {board.BACKLOG})' in notes
    assert len(w.starts) == 1 and L.held() == {}


def test_another_item_add_error_still_fails_the_launch(tmp_path):
    L.hold(TS, 98, TITLE, why='at cap')
    w = RaceWorld(tmp_path, race_col=None, error='Could not resolve to a node')
    with pytest.raises(RuntimeError, match='Could not resolve'):
        w.launcher().run()
    assert w.starts == [] and f'{TS}#98' in L.held()
