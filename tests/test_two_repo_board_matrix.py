"""tangentswarm #594: a second repo on Project 4 (tangentcode/minavo.app next to platform).

The [project] entry lists both repos. The staging cascade serves tangentcode/platform only, so
the swarm makes two boards from the entry: the staging board (platform) and its flow part
(minavo.app), which runs the flow of a board without staging on the same project. Every
GitHub, git, tmux and HTTP call is a fake: no network.

State matrix (AGENTS.md, #243; the board-flow files this change touches are boardflow.py and
promoted.py: the board pass of `swarm-advance --promote-board N`):
- the project: Project 4 with one repo (the staging board alone), Project 4 with two repos
  (the staging board and its flow part), Project 6 (no staging);
- Auto Review: empty, one PR (partly full), PRs of both repos (full: every PR is checked,
  the column has no cap), and a draft PR;
- Ready: a human-review PR and an unlabeled PR at its head, on each part (the Ready sweep by
  the project number);
- no feature flag: the split comes from the config alone.
"""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tangentswarm import alerts, board, boardcache, boardflow, boards, boardstore, codexrounds, config
from tangentswarm import p6launch, p6merge, promoted, readysweep, readywake, resume_resolve, sitting, slots, status_api
from tangentswarm import swarm_parking as sp
from tangentswarm import webhook as W

PLAT, MINAVO = 'tangentcode/platform', 'tangentcode/minavo.app'
TS = 'tangentcode/tangentswarm'
B6 = board.for_repo(TS)
HEAD = 'c' * 40
ROOT = Path(__file__).resolve().parent.parent


def entry(**kw):
    """The [project] entry of the example config with both repos."""
    d = dict(config.get('project'), repos=[PLAT, MINAVO], window_code={PLAT: 'mn', MINAVO: 'mnv'})
    d.update(kw)
    return d


def flow_part(**kw):
    main, part = board._project_boards(entry(**kw), board.OPTION)
    assert main.repos == board.DEFAULT.repos and main.staging and main.id == board.DEFAULT.id
    return part


@pytest.fixture
def part(monkeypatch):
    """Project 4 with two repos: board.DEFAULT (platform) and the flow part (minavo.app)."""
    p = flow_part()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, p, B6])
    return p


# -- the config entry: one repos list, two parts -------------------------------------------------

def test_the_entry_with_one_repo_is_the_staging_board_alone():
    assert [b for b in board.BOARDS if b.id == board.DEFAULT.id] == [board.DEFAULT]
    assert board.DEFAULT.repos == (PLAT,) and board.DEFAULT.staging and not board.DEFAULT.swarm_flow
    assert board.DEFAULT.window_for(PLAT) == 'mn'
    d = {k: v for k, v in config.get('project').items() if k not in ('number', 'window_code')}
    (only,) = board._config_boards({'project': d})  # tangentswarm #874: no number and no code of one installation
    assert only.repos == (PLAT,) and only.staging and not only.swarm_flow
    assert only.number == 0 and only.window_for(PLAT) == 'platform'
    d.pop('repos')
    (empty,) = board._config_boards({'project': d})
    assert empty.repos == ()


def test_a_second_repo_makes_a_flow_part_and_platform_stays_as_it_was():
    main, part = board._project_boards(entry(), board.OPTION)
    for key in ('number', 'id', 'status_field', 'option', 'owner', 'repos', 'staging', 'flow', 'merge',
                'window_code', 'checks', 'base', 'hold_merge'):
        assert getattr(main, key) == getattr(board.DEFAULT, key), key
    assert main.protected_for(PLAT) == board.DEFAULT.protected_for(PLAT)
    assert part.repos == (MINAVO,) and not part.staging and part.swarm_flow
    assert (part.number, part.id, part.status_field, part.option) == (main.number, main.id, main.status_field,
                                                                      main.option)
    assert part.window_for(MINAVO) == 'mnv' and part.base_for(MINAVO) == 'main'
    assert part.protected_for(MINAVO) == frozenset({'main'})  # the platform list is platform's only


@pytest.mark.parametrize('staging,staged', [
    (True, (PLAT,)),                 # the cascade serves platform only
    ([PLAT], (PLAT,)),
    ([PLAT, MINAVO], (PLAT, MINAVO)),  # every repo named: no flow part
    (False, ()),
])
def test_the_staging_key_names_the_staged_repos(staging, staged):
    assert board._staged(staging, (PLAT, MINAVO), 4) == staged
    got = board._project_boards(entry(staging=staging), board.OPTION)
    if staged == (PLAT,):
        assert [b.repos for b in got] == [(PLAT,), (MINAVO,)] and [b.staging for b in got] == [True, False]
    else:
        assert [b.repos for b in got] == [(PLAT, MINAVO)] and got[0].staging == bool(staged)


def test_true_stages_every_repo_of_an_entry_without_platform_and_a_typo_is_refused():
    assert board._staged(True, ('x/a', 'x/b'), 4) == ('x/a', 'x/b')
    assert board._staged(True, (PLAT,), 4) == (PLAT,)
    with pytest.raises(ValueError, match='not in its repos'):
        board._staged(['tangentcode/minavo'], (PLAT, MINAVO), 4)
    with pytest.raises(ValueError, match='staging must be'):
        board._staged('yes', (PLAT, MINAVO), 4)


def test_one_window_code_string_is_the_staged_repos_code_only():
    main, part = board._project_boards(entry(window_code='mn'), board.OPTION)
    assert main.window_for(PLAT) == 'mn'
    assert part.window_for(MINAVO) == 'minavoapp'  # the repo name with no dot: tmux reads "window.pane"
    assert '.' not in board.Board(9, 'P', 'F', {}, ['x/a.b.c'], False).window_for('x/a.b.c')
    assert board.Board(9, 'P', 'F', {}, ['x/mn-workflow'], False).window_for('x/mn-workflow') == 'mn-workflow'


def test_per_repo_keys_go_to_the_part_of_their_repo():
    main, part = board._project_boards(entry(checks={MINAVO: 'npm test'}, hold_merge=[MINAVO],
                                             protected={MINAVO: ['main', 'live']}, base={MINAVO: 'trunk'}),
                                       board.OPTION)
    assert part.checks_for(MINAVO) == 'npm test' and main.checks_for(PLAT) == board.DEFAULT_CHECKS
    assert part.holds_merge(MINAVO) and not main.holds_merge(PLAT)
    assert part.protected_for(MINAVO) == frozenset({'main', 'live', 'trunk'})
    assert main.protected_for(PLAT) == board.DEFAULT.protected_for(PLAT)


# -- lookups: a repo picks its part --------------------------------------------------------------

def test_a_repo_gets_its_part_and_a_number_or_project_id_gets_the_staging_board(part):
    assert board.for_repo(PLAT) is board.DEFAULT and board.for_repo(MINAVO) is part
    assert board.by_number(4) is board.DEFAULT and board.for_project(part.id) is board.DEFAULT
    assert board.by_number(4, MINAVO) is part and board.for_project(part.id, MINAVO) is part
    assert board.by_number(4, PLAT) is board.DEFAULT and board.by_number(4, 'x/none') is None
    assert board.parts(board.DEFAULT) == [board.DEFAULT, part] == board.parts(part)
    assert board.part_for(board.DEFAULT, MINAVO) is part and board.part_for(part, PLAT) is board.DEFAULT
    assert board.project_repos(part) == (PLAT, MINAVO)
    assert board.parts(B6) == [B6] and board.project_repos(B6) == B6.repos
    assert [b.number for b in board.projects()] == [4, B6.number]
    lone = board.Board(77, 'P77', 'F', {}, ['x/y'], False)  # a test's own board is its only part
    assert board.parts(lone) == [lone] and board.part_for(lone, 'x/y') is lone


def test_platform_is_not_a_flow_repo_and_minavo_is(part):
    assert board.is_flow_repo(MINAVO) and not board.is_flow_repo(PLAT)
    assert MINAVO in board.flow_repos() and PLAT not in board.flow_repos()
    assert board.window_code(MINAVO) == 'mnv' and board.window_code(PLAT) == 'mn'
    assert board.protected_branches(MINAVO) == frozenset({'main'})


# -- the layout is per repo: ~/ver/<repo name> and ~/ver/<repo name>.<slug> ----------------------

@pytest.mark.usefixtures('swarm_made_trees')
def test_a_worker_tree_of_a_dotted_repo_name_is_that_repos_tree(part):
    assert board.worktree_repo('minavo.app.fix-hero') == MINAVO
    assert board.worktree_repo('minavo.app') is None and board.worktree_repo('minavo.app.') is None
    assert board.worktree_repo('minavo.fix') is None  # not a tree of minavo.app
    assert slots.project6_repo(slots.WORKTREE_PARENT / 'minavo.app.fix-hero') == MINAVO
    assert not slots.is_platform_worktree(slots.WORKTREE_PARENT / 'minavo.app.fix-hero')
    assert slots.project6_repo(slots.WORKTREE_PARENT / 'platform.fix-hero') is None
    from tangentswarm import stophook
    assert stophook.folder_slug('/ver/minavo.app.fix-hero') == 'fix-hero'


def test_the_checkout_name_of_a_folder_knows_dotted_repo_names(part):
    assert board.checkout_name('minavo.app') == 'minavo.app'
    assert board.checkout_name('minavo.app.fix-hero') == 'minavo.app'
    assert board.checkout_name('Minavo.App.x') == 'Minavo.App'
    assert board.checkout_name('platform.fix') == 'platform' and board.checkout_name('platform') == 'platform'
    assert board.checkout_name('other.thing.x') == 'other'  # no configured repo: as before
    assert board.checkout_name('minavo.application') == 'minavo'  # not a tree of minavo.app


def test_the_resume_index_has_the_dotted_checkout_and_never_a_worker_tree(tmp_path, part):
    for name in ('platform', 'minavo.app', 'other.clone'):
        (tmp_path / name / '.git').mkdir(parents=True)
    for name in ('platform.fix', 'minavo.app.fix-hero'):
        (tmp_path / name).mkdir()
        (tmp_path / name / '.git').write_text('gitdir: /x\n')
    assert [d.name for d in resume_resolve.managed_repos(tmp_path)] == ['minavo.app', 'platform']
    assert resume_resolve.repo_name(tmp_path / 'minavo.app.fix-hero' / 'web', tmp_path) == 'minavo.app'
    assert resume_resolve.repo_name(tmp_path / 'platform.fix', tmp_path) == 'platform'
    # two workers with one PR number in two repos are two repos' panes
    panes = [{'path': str(tmp_path / 'minavo.app.fix-hero')}, {'path': str(tmp_path / 'platform.fix')}]
    assert resume_resolve.same_repo_panes(panes, str(tmp_path / 'minavo.app.fix-hero'), tmp_path) == panes[:1]


def test_the_window_code_of_a_tree_is_the_launchs_own_code(part):
    host = SimpleNamespace(git=lambda path, *a: SimpleNamespace(
        returncode=0, stdout='https://github.com/tangentcode/minavo.app.git\n'))
    assert sp.code_for_path('/ver/minavo.app.fix-hero', host) == 'mnv'
    assert sp.canonical_window_name('/ver/minavo.app.fix-hero', 'fix-hero', 3, host) == 'mnv-3-fix-hero'
    assert sp.code_for_path('/ver/platform.fix') == 'mn' and sp.repo_code(PLAT) == 'mn'
    assert sp.repo_code('someone/unknown-repo') == 'unknownr'  # no board: the compact name, as before


# -- the launch: an issue of the flow part starts through the no-AI launch ------------------------

class LaunchWorld:
    """p6launch's fakes for minavo.app issue 1 on Project 4."""

    def __init__(self, tmp_path, b, repo=MINAVO):
        self.tmp, self.b, self.repo, self.gh, self.gits, self.starts, self.trees = tmp_path, b, repo, [], [], [], []

    def gql(self, q, owner=None, name=None, n=None, **v):
        if q == boards.CONTENT_ITEMS_Q:
            return {'node': {'items': {'nodes': []}}}
        assert f'{owner}/{name}' == self.repo
        items = [{'id': f'IT{n}', 'project': {'id': self.b.id},
                  'fieldValueByName': {'name': board.BACKLOG, 'optionId': self.b.option[board.BACKLOG]}}] \
            if n == 1 else []
        return {'repository': {'issueOrPullRequest': {'state': 'OPEN', 'body': 'spec', 'projectItems': {'nodes': items},
                                                      'closedByPullRequestsReferences': {'nodes': []}}}}

    def sh(self, argv, check=True):
        self.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'create']:
            return f'https://github.com/{self.repo}/pull/2'
        if argv[:3] == ['gh', 'project', 'item-add']:
            return json.dumps({'id': 'PRITEM'})
        return ''

    def git(self, args, check=True):
        self.gits.append(args)
        return 'f' * 40 if args[0] == 'commit-tree' else ''

    def launcher(self):
        def tree(name, br):
            self.trees.append(f'/ver/{name}.{br}')
            return self.trees[-1]
        return p6launch.P6Launcher(self.repo, 1, 'Fix the hero image', gql=self.gql, sh=self.sh, git=self.git,
                                   worktree=tree,
                                   start=lambda w, wt, p, agent=None: self.starts.append((w, str(wt))) or {
                                       'window': w, 'pane': '%1', 'unit': 'u'},
                                   admit=lambda: (True, 'room'), refuse=lambda wt: None, briefs=self.tmp / 'briefs',
                                   agent_root='/ver', wt_branch=lambda p: None, check_agent=lambda a: None,
                                   running=lambda pane: 'claude')


def test_a_minavo_issue_launches_into_its_own_layout_on_project_4(tmp_path, part):
    w = LaunchWorld(tmp_path, part)
    w.launcher().run()
    add = next(a for a in w.gh if a[:3] == ['gh', 'project', 'item-add'])
    assert add[3] == '4' and add[add.index('--url') + 1] == f'https://github.com/{MINAVO}/pull/2'
    create = next(a for a in w.gh if a[:3] == ['gh', 'pr', 'create'])
    assert create[create.index('-R') + 1] == MINAVO
    assert w.trees == ['/ver/minavo.app.fix-hero-image']
    assert w.starts == [('mnv-2-fix-hero-image', '/ver/minavo.app.fix-hero-image')]
    brief = (tmp_path / 'briefs' / 'mnv-2-fix-hero-image.md').read_text()
    assert 'gh issue view 1 --repo tangentcode/minavo.app' in brief and 'Project 4 issues' in brief
    assert 'You are in /ver/minavo.app.fix-hero-image' in brief


def test_platform_has_no_no_ai_launch_and_its_launcher_is_unchanged(tmp_path, part):
    from tangentswarm import launcher
    with pytest.raises(ValueError, match='swarm flow'):
        LaunchWorld(tmp_path, board.DEFAULT, repo=PLAT).launcher()
    assert launcher.REPO == PLAT and launcher.GIT.parts[-2:] == ('ver', 'platform')
    assert launcher.runnerfield_window(7, 'fix-x').endswith('mn-7-fix-x')


def test_the_first_start_trusts_the_new_worktree_before_the_launch_line(monkeypatch, part):
    """Pre-trust (tangentswarm #549) is the launch's own step for every repo: the flow part too."""
    order = []

    class Host:
        def type_line(self, pane, line):
            order.append('launch line')
    import contextlib
    monkeypatch.setattr(sp, 'Host', Host)
    monkeypatch.setattr(sp, 'worktree_window', lambda host, wt, window: window)
    monkeypatch.setattr(sp, 'flocked', lambda lock, blocking=True: contextlib.nullcontext(True))
    monkeypatch.setattr(sp, 'resume_lock', lambda window: None)
    monkeypatch.setattr(sp, 'live_pane', lambda host, window: None)
    monkeypatch.setattr(sp, 'shell_for', lambda host, window, wt, existing: ('%9', False))
    monkeypatch.setattr(sp, 'pretrust', lambda wt, agent='claude': order.append(('trust', str(wt), agent)) or {})
    monkeypatch.setattr(sp, 'scoped_command', lambda window, resume=False: (['claude'], 'unit-1'))
    monkeypatch.setattr(sp, 'launch_line', lambda argv: 'claude')
    monkeypatch.setattr(p6launch, 'send_first_brief', lambda agent, pane, unit, path: order.append('brief'))
    out = p6launch.start_claude('mnv-2-fix-hero-image', '/ver/minavo.app.fix-hero-image', '/b.md')
    assert order == [('trust', '/ver/minavo.app.fix-hero-image', 'claude'), 'launch line', 'brief']
    assert out == dict(window='mnv-2-fix-hero-image', pane='%9', unit='unit-1')


# -- the Backlog: each fill sees its own repo's issues only ---------------------------------------

def issue_node(n, repo, col, b, labels=()):
    return {'id': f'II{repo}{n}', 'fieldValueByName': {'name': col, 'optionId': b.option[col]},
            'content': {'__typename': 'Issue', 'number': n, 'state': 'OPEN', 'title': f'{repo} issue {n}',
                        'repository': {'nameWithOwner': repo}, 'labels': {'nodes': [{'name': x} for x in labels]}}}


def pr_node(n, repo, col, b, labels=(), draft=False):
    return {'id': f'I{repo}{n}', 'fieldValueByName': {'name': col, 'optionId': b.option[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': draft,
                        'headRefName': f'br{n}', 'headRefOid': HEAD, 'repository': {'nameWithOwner': repo},
                        'labels': {'nodes': [{'name': x} for x in labels]}, 'closingIssuesReferences': {'nodes': []}}}


class ProjectGql:
    """One project's items, whoever asks; counts the board reads."""

    def __init__(self, nodes):
        self.nodes, self.reads = nodes, 0

    def __call__(self, q, **v):
        self.reads += 1
        return {'organization': {'projectV2': {'items': {'nodes': self.nodes,
                                                         'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}


def test_issue_1_of_each_repo_is_in_its_own_fill_only(part):
    """The same number in two repos (class 4): minavo.app#1 is pulled by the flow part, and the
    platform fill (the board cache views) never sees it as platform issue 1."""
    nodes = [issue_node(1, MINAVO, board.BACKLOG, part), issue_node(1, PLAT, board.BACKLOG, part),
             issue_node(5, MINAVO, board.TRIAGE, part)]
    got = p6merge.backlog_issues(ProjectGql(nodes), part, slow=False)
    assert [(i['repo'], i['number']) for i in got] == [(MINAVO, 1)]
    snap = {'prs': [pr_node(1, MINAVO, board.READY, part), pr_node(1, PLAT, board.READY, part)], 'issues': nodes}
    assert [(c['repository']['nameWithOwner'], c['number']) for _, c in boardcache.open_issues(snap)] == [(PLAT, 1)]
    assert [(c['repository']['nameWithOwner'], c['number']) for _, c in boardcache.open_prs(snap)] == [(PLAT, 1)]


def test_the_backlog_pull_reads_the_flow_part_of_project_4(part):
    read = []
    p6merge.pull_all(None, out=lambda line: None, read=lambda gql, b: read.append((b.number, b.repos)) or [],
                     live=lambda: 0, inflight=lambda: set(), launch=lambda i: None)
    assert (4, (MINAVO,)) in read and (4, (PLAT,)) not in read and (B6.number, B6.repos) in read


# -- the shared snapshot: one file a project, each part its own cards -----------------------------

@pytest.fixture
def snap_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(boards, 'SNAP_DIR', tmp_path / 'snaps')
    if boards.SNAP_TTL <= 0:
        monkeypatch.setattr(boards, 'SNAP_TTL', 300.0)


def test_pr_1_of_each_repo_stays_in_its_own_part_of_the_shared_snapshot(part, snap_dir):
    """Class 4: the snapshot file is keyed by the project. Without the split of its cards by
    part, the part that read last gave its cards to the other part's reader."""
    g = ProjectGql([pr_node(1, PLAT, board.READY, part), pr_node(1, MINAVO, board.READY, part),
                    pr_node(2, MINAVO, board.AUTO_REVIEW, part), pr_node(9, 'someone/else', board.READY, part)])
    assert boards.snap_path(board.DEFAULT) == boards.snap_path(part)
    mine = boards.snapshot(g, part)
    plat = boards.snapshot(g, board.DEFAULT)
    assert g.reads == 1  # the second reader took the file
    assert [(p['repo'], p['number']) for p in mine[board.READY]] == [(MINAVO, 1)]
    assert [(p['repo'], p['number']) for p in mine[board.AUTO_REVIEW]] == [(MINAVO, 2)]
    assert [(p['repo'], p['number']) for p in plat[board.READY]] == [(PLAT, 1)] and board.AUTO_REVIEW not in plat
    assert [(p['repo'], p['number']) for p in boards.snapshot(g, part)[board.READY]] == [(MINAVO, 1)]
    assert g.reads == 1


def test_an_event_of_either_part_makes_the_shared_snapshot_old(part, snap_dir):
    g = ProjectGql([pr_node(1, MINAVO, board.READY, part)])
    boards.snapshot(g, part)
    assert boards.note_event('pull_request', {'repository': {'full_name': PLAT}}) == [board.DEFAULT]
    boards.snapshot(g, part)
    assert g.reads == 2
    assert boards.note_event('pull_request', {'repository': {'full_name': MINAVO}}) == [part]
    boards.snapshot(g, board.DEFAULT)
    assert g.reads == 3
    assert boards.note_event('projects_v2_item', {'projects_v2_item': {'project_node_id': part.id}})
    boards.snapshot(g, part)
    assert g.reads == 4


def test_a_snapshot_from_before_the_second_repo_is_read_again(snap_dir, monkeypatch):
    """A file that holds platform cards only (the config had one repo) is not the flow part's
    answer: the reader sees another repo list and reads the board."""
    g = ProjectGql([pr_node(1, PLAT, board.READY, board.DEFAULT), pr_node(1, MINAVO, board.READY, board.DEFAULT)])
    assert [(p['repo']) for p in boards.snapshot(g, board.DEFAULT)[board.READY]] == [PLAT]
    part = flow_part()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, part, B6])
    assert [(p['repo']) for p in boards.snapshot(g, part)[board.READY]] == [MINAVO]
    assert g.reads == 2


# -- the webhook: a card move names the project; the card's repo picks the part -------------------

def move(frm, to, who=W.MICHAL, kind='PullRequest', b=board.DEFAULT):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'N_x', 'project_node_id': b.id, 'content_type': kind},
            'changes': {'field_value': {'field_node_id': b.status_field,
                                        'from': {'id': b.option[frm], 'name': frm} if frm else None,
                                        'to': {'id': b.option[to], 'name': to}}}}


class Ex(W.Executor):
    """An executor whose card node is PR 3 (or an issue) of repo."""

    def __init__(self, repo, kind='PullRequest'):
        self.parked, self.cascades, self.queued, self.pulls = [], [], [], []
        super().__init__(g={'gql': lambda q, **v: {
            'node': {'__typename': kind, 'number': 3, 'headRefOid': HEAD, 'repository': {'nameWithOwner': repo}},
            'repository': {'pullRequest': {'headRefName': 'fix-hero'}}}},
            sh=lambda argv: '', cascade=lambda: self.cascades.append(1) or 'queued',
            enqueue=lambda argv, by='': self.queued.append(argv[1:]),
            park_queue=lambda op, cwd, **kw: self.parked.append(dict(kw, op=op)))
        self.request_pull = lambda why: self.pulls.append(why) or True


@pytest.fixture
def no_flag(monkeypatch):
    from tangentswarm import advance
    monkeypatch.setattr(advance, 'flag_rerun', lambda by='': None)


def test_project_4_alone_keeps_its_own_park_step():
    acts = W.classify('projects_v2_item', move(board.IN_PROGRESS, board.AUTO_REVIEW, who='x[bot]'), poke=False)
    # tangentswarm #625: the move into Auto Review gets its MinBot check of an answered head; no park
    assert [a.kind for a in acts] == ['entered_review']


@pytest.mark.parametrize('to', [board.AUTO_REVIEW, board.NEEDS_INPUT, board.READY])
def test_a_minavo_card_that_leaves_in_progress_parks_its_worker_and_a_platform_card_does_not(part, to):
    acts = W.classify('projects_v2_item', move(board.IN_PROGRESS, to, who='x[bot]'), poke=False)
    (park,) = [a for a in acts if a.kind == 'park']
    ex = Ex(MINAVO)
    ex.run(park)
    assert ex.errors == [] and ex.board_ is part
    assert ex.parked == [dict(op='park', mode='park', repo=MINAVO, pr=3, branch='fix-hero',
                              why=f'its card moved to {to}')]
    ex = Ex(PLAT)  # the same delivery for a platform card: the cascade parks it, as before
    ex.run(park)
    assert ex.errors == [] and ex.parked == [] and ex.board_ is board.DEFAULT
    assert 'staging board' in ex.done[-1]


def test_a_minavo_card_back_in_in_progress_resumes_its_worker(part):
    acts = W.classify('projects_v2_item', move(board.AUTO_REVIEW, board.IN_PROGRESS, who='x[bot]'), poke=False)
    (unpark,) = [a for a in acts if a.kind == 'unpark']
    ex = Ex(MINAVO)
    ex.run(unpark)
    assert [p['mode'] for p in ex.parked] == ['wake'] and ex.parked[0]['repo'] == MINAVO
    ex = Ex(PLAT)
    ex.run(unpark)
    assert ex.parked == []


def test_a_card_of_a_repo_that_is_on_no_part_is_never_acted_on(part):
    ex = Ex('someone/else')
    ex.run(W.Action('park', 0, args=dict(node='N_x', board=4, to=board.AUTO_REVIEW)))
    assert ex.parked == [] and 'not a PR of this board' in ex.done[-1]


@pytest.mark.usefixtures('no_flag')
def test_an_issue_that_comes_into_backlog_runs_the_cascade_and_the_backlog_pull_once_each(part):
    for frm, who in ((None, 'x[bot]'), (board.TRIAGE, W.MICHAL), (board.HUMAN_REVIEW, W.MICHAL)):
        ex = Ex(MINAVO, kind='Issue')
        acts = W.classify('projects_v2_item', move(frm, board.BACKLOG, who=who, kind='Issue'), poke=False)
        for i, a in enumerate(acts):
            if a.kind in ('fill', 'cascade'):
                ex.action_i = i
                ex.run(a)
        assert ex.errors == [] and len(ex.cascades) == 1 and len(ex.pulls) == 1, (frm, who, ex.done)


@pytest.mark.usefixtures('no_flag')
def test_without_a_flow_part_a_backlog_move_asks_for_no_backlog_pull():
    ex = Ex(PLAT, kind='Issue')
    acts = W.classify('projects_v2_item', move(board.TRIAGE, board.BACKLOG, kind='Issue'), poke=False)
    for i, a in enumerate(acts):
        ex.action_i = i
        ex.run(a)
    assert len(ex.cascades) == 1 and ex.pulls == [] and ex.queued == []


@pytest.mark.usefixtures('no_flag')
def test_a_card_move_that_frees_a_place_queues_the_cascade_and_the_flow_parts_promote(part):
    ex = Ex(MINAVO)
    ex.run(W.Action('cascade', 0, 'card moved Human Review -> Done', dict(board=4, freed=False)))
    assert ex.errors == [] and len(ex.cascades) == 1
    assert ex.queued == [['--promote-board', '4']] and ex.board_ is board.DEFAULT
    ex = Ex(PLAT)  # a platform event (it has its repo): the platform cascade only
    ex.run(W.Action('cascade', 0, '#7 merged', dict(repo=PLAT)))
    assert len(ex.cascades) == 1 and ex.queued == []


def test_a_minavo_card_in_ready_queues_the_ready_merge_of_its_part(part, monkeypatch):
    woke = []
    monkeypatch.setattr(readywake, 'wake', lambda n, repo, pr, head, dry=False: woke.append((n, repo, pr, head)) or 'ok')
    ex = Ex(MINAVO)
    ex.run(W.Action('ready', 0, args=dict(node='N_x', board=4, approved=False, at='')))
    assert ex.errors == [] and woke == [(4, MINAVO, 3, HEAD)] and ex.board_ is part and ex.repo == MINAVO


def test_a_new_minavo_pr_gets_its_card_on_project_4(part):
    calls = []
    ex = W.Executor(g={'gql': lambda q, **v: {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': []}}}}},
                    sh=lambda argv: calls.append(argv) or '{"id": "NEW"}')
    (a,) = W.classify('pull_request', {'action': 'opened', 'repository': {'full_name': MINAVO},
                                       'pull_request': {'number': 2, 'draft': True, 'base': {'ref': 'main'}}})
    ex.run(a)
    assert ex.errors == [] and ex.board_ is part
    add = next(c for c in calls if c[:3] == ['gh', 'project', 'item-add'])
    assert add[3] == '4' and add[add.index('--url') + 1] == f'https://github.com/{MINAVO}/pull/2'
    edit = next(c for c in calls if c[:3] == ['gh', 'project', 'item-edit'])
    assert edit[edit.index('--single-select-option-id') + 1] == part.option[board.IN_PROGRESS]


def test_a_minavo_merge_runs_the_flow_cleanup_and_a_platform_merge_does_not(part):
    def merged(repo):
        return {'action': 'closed', 'repository': {'full_name': repo},
                'pull_request': {'number': 5, 'merged': True, 'base': {'ref': 'main'}, 'merge_commit_sha': 'd' * 40,
                                 'head': {'sha': HEAD, 'ref': 'fix-x', 'repo': {'full_name': repo}}}}
    assert [a.kind for a in W.classify('pull_request', merged(MINAVO), poke=False)] == ['merged', 'p6cleanup']
    assert 'p6cleanup' not in [a.kind for a in W.classify('pull_request', merged(PLAT), poke=False)]
    (a,) = W.p6_merge_ready(MINAVO, {'login': W.MICHAL}, f'MERGE-READY {HEAD}', 5)
    assert a.kind == 'p6merge'
    assert W.p6_merge_ready(PLAT, {'login': W.MICHAL}, f'MERGE-READY {HEAD}', 5) is None


# -- the state matrix: the board pass by the project number ---------------------------------------

def auto_review(repo, n, draft=False):
    return dict(number=n, repo=repo, head=HEAD, branch=f'br{n}', item=f'I{repo}{n}', draft=draft)


# (the cell, BOARDS has the flow part, the board number, Auto Review of the pass, the checks made)
PASS_MATRIX = [
    ('P4 one repo: no pass (the cascade)', False, 4, [], []),
    ('P4 two repos, Auto Review empty', True, 4, [], []),
    ('P4 two repos, one PR', True, 4, [auto_review(MINAVO, 2)], [(MINAVO, 2)]),
    ('P4 two repos, a draft PR', True, 4, [auto_review(MINAVO, 2, draft=True)], []),
    ('P4 two repos, several PRs', True, 4, [auto_review(MINAVO, 2), auto_review(MINAVO, 3)],
     [(MINAVO, 2), (MINAVO, 3)]),
    ('P6, one PR', True, B6.number, [auto_review(TS, 9)], [(TS, 9)]),
    ('P6 with no flow part on P4', False, B6.number, [auto_review(TS, 9)], [(TS, 9)]),
]


@pytest.mark.parametrize('cell,split,number,rows,checked', PASS_MATRIX, ids=[r[0] for r in PASS_MATRIX])
def test_the_board_pass_of_a_project_number_runs_on_each_part_without_staging(monkeypatch, cell, split, number, rows,
                                                                              checked):
    part = flow_part()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, part, B6] if split else [board.DEFAULT, B6])
    asked, said, done = [], [], []
    monkeypatch.setattr(boards, 'snapshot', lambda gql, b, **kw: asked.append(b) or {
        board.AUTO_REVIEW: [p for p in rows if p['repo'] in b.repos]})
    monkeypatch.setattr(boards, 'item_cards', lambda gql, b, items: {i: (board.AUTO_REVIEW, {}) for i in items})
    monkeypatch.setattr(boardflow, '_in_auto_review', lambda col, card, n, repo: True)
    from tangentswarm import advance
    monkeypatch.setattr(advance, 'codex_cached', lambda gql, repo, ns, **kw: ({n: {} for n in ns}, set()))
    monkeypatch.setattr(boardflow, 'minbot_repo', lambda adv, n, repo, **kw: done.append((repo, n)) or True)
    monkeypatch.setattr(boardflow, '_say', lambda adv, line: said.append(line))
    adv = SimpleNamespace(g={'gql': None})
    assert boardflow.main(SimpleNamespace(promote_board=number, minbot=None, repo=None), adv) == 0
    assert done == checked
    assert all(not b.staging for b in asked)  # the staging board's cards are the cascade's
    if number == 4 and not split:
        assert asked == [] and 'has a staging site' in said[0]
    elif number == 4:
        assert asked == [part] and not said
    else:
        assert asked == [B6]


def test_an_unknown_board_number_is_refused(monkeypatch):
    said = []
    monkeypatch.setattr(boardflow, '_say', lambda adv, line: said.append(line))
    assert boardflow.main(SimpleNamespace(promote_board=77, minbot=None, repo=None), None) == 2
    assert 'not configured' in said[0]


@pytest.mark.parametrize('split', [False, True], ids=['P4 one repo', 'P4 two repos'])
def test_the_daemon_queues_one_board_pass_a_project(monkeypatch, split):
    part = flow_part()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, part, B6] if split else [board.DEFAULT, B6])
    queued = []
    monkeypatch.setattr(promoted.gatelock, 'enqueue', lambda argv, by='': queued.append(argv[1:]))
    monkeypatch.setattr(promoted, 'BOARD_EVERY', 300)
    got = promoted.Promoter.board_passes(SimpleNamespace(), now=10 ** 9)
    want = ([4] if split else []) + [B6.number]
    assert got == want
    assert queued == [['--promote-board', str(n), '--board-pass'] for n in want]


# (the cell, the Ready cards of the project, the parts swept with their cards)
SWEEP_MATRIX = [
    ('Ready empty', [], {(PLAT,): [], (MINAVO,): []}),
    ('an unlabeled minavo PR at the head', [(MINAVO, 2, ())], {(PLAT,): [], (MINAVO,): [(MINAVO, 2)]}),
    ('a human-review minavo PR at the head, then a platform PR',
     [(MINAVO, 2, ('human-review',)), (PLAT, 2, ())], {(PLAT,): [(PLAT, 2)], (MINAVO,): [(MINAVO, 2)]}),
    ('the same number in both repos', [(PLAT, 1, ()), (MINAVO, 1, ())], {(PLAT,): [(PLAT, 1)], (MINAVO,): [(MINAVO, 1)]}),
]


@pytest.mark.parametrize('cell,ready,want', SWEEP_MATRIX, ids=[r[0] for r in SWEEP_MATRIX])
def test_the_ready_sweep_of_project_4_runs_each_part_on_its_own_cards(part, monkeypatch, cell, ready, want):
    cards = [dict(number=n, repo=repo, head=HEAD, labels=list(labels)) for repo, n, labels in ready]
    monkeypatch.setattr(boards, 'snapshot', lambda gql, b, **kw: {board.READY: [c for c in cards if c['repo'] in b.repos]})
    seen = {}

    class FakeSweep(readysweep.Sweep):
        def run(self):
            seen[self.b.repos] = [(c['repo'], c['number']) for c in self.ready()]
            return [dict(repo=r, pr=n) for r, n in seen[self.b.repos]]
    monkeypatch.setattr(readysweep, 'Sweep', FakeSweep)
    out = readysweep.run(4, gql=lambda q, **v: None, out=lambda line: None)
    assert seen == want
    assert [(r['repo'], r['pr']) for r in out] == [x for rows in want.values() for x in rows]


def test_the_periodic_ready_sweep_is_queued_once_a_project(part, monkeypatch):
    monkeypatch.setattr(readysweep, 'SWEEP_EVERY', 300)
    queued = []
    got = readysweep.periodic(now=10 ** 9, last=0, enqueue=lambda n, by='': queued.append(n))
    assert got == queued and queued.count(4) == 1 and B6.number in queued


def test_the_ready_wake_of_a_minavo_pr_queues_the_sweep_of_project_4(part, monkeypatch):
    queued = []
    monkeypatch.setattr(readywake, 'queue', lambda n, repo, pr, head: queued.append((n, repo, pr)))
    assert 'queued' in readywake.wake(4, MINAVO, 3, HEAD)
    assert queued == [(4, MINAVO, 3)]


def test_the_backfill_of_project_4_runs_on_the_staging_board_only(part, monkeypatch):
    ran = []

    class FakeBackfill:
        def __init__(self, b, **kw):
            self.b = b

        def run(self):
            ran.append(self.b)
            return []
    monkeypatch.setattr(readysweep, 'Backfill', FakeBackfill)
    readysweep.backfill(4)
    assert ran == [board.DEFAULT]
    with pytest.raises(ValueError, match='no board 77'):
        readysweep.run(77)


# -- the bots: the flow part has the platform board's bots, never MethBot --------------------------

def test_minbot_is_the_coordinator_and_exception_bot_of_the_flow_part(part, tmp_path, monkeypatch):
    url = tmp_path / 'wake.url'
    monkeypatch.setattr(alerts, 'minbot_wake_files', lambda: (url, tmp_path / 'wake.key'))
    assert alerts.owner_bot(MINAVO) is None and alerts.owner_bot(PLAT) is None
    assert alerts.owner_bot(TS)['name'] == 'MethBot'  # Project 6 keeps its default
    assert alerts.exception_bot(MINAVO)['name'] == 'minbot' and alerts.exception_bot(MINAVO)['builtin']
    assert alerts.coordinator_bot(MINAVO) is None  # no wake URL: no bot, as for platform
    url.write_text('https://example.invalid/wake\n')
    assert alerts.coordinator_bot(MINAVO)['name'] == 'minbot'
    assert alerts.owner_bot_logins(MINAVO) == {alerts.MINBOT_LOGIN: True}
    assert readysweep.sweeps(part) and not part.bot_merges  # the script merges its Ready column


def test_a_project_4_entry_with_staging_off_keeps_the_default_owner_bot(monkeypatch):
    lone = board.Board(4, board.DEFAULT.id, board.DEFAULT.status_field, board.OPTION, [MINAVO], False)
    monkeypatch.setattr(board, 'DEFAULT', lone)
    monkeypatch.setattr(board, 'BOARDS', [lone, B6])
    assert alerts.owner_bot(MINAVO)['name'] == 'MethBot'


def test_a_codex_round_limit_of_a_minavo_pr_never_takes_the_platform_path(part, monkeypatch):
    """Class 4: the platform path looks PR n up by its bare number (a platform worker window,
    a platform cloud record). minavo.app#7 is not platform #7."""
    told = []
    monkeypatch.setattr(alerts, 'tell_owner_bot', lambda kind, repo, n, **kw: told.append((kind, repo, n)) or True)
    from tangentswarm import agent_report, cursor_workers
    monkeypatch.setattr(cursor_workers, 'record', lambda n: pytest.fail('a platform cloud record was read'))
    monkeypatch.setattr(agent_report, 'accept', lambda *a, **kw: pytest.fail('a platform report was made'))
    assert codexrounds.route_limit(7, MINAVO, 'Stop here?') is True
    assert told == [('needs-input', MINAVO, 7)]


# -- the readers of the whole project -------------------------------------------------------------

def load_active_gate():
    loader = importlib.machinery.SourceFileLoader('active_gate_594', str(ROOT / 'bin' / 'active-gate'))
    spec = importlib.util.spec_from_loader('active_gate_594', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_active_gate_never_reads_a_card_of_another_repo_as_a_platform_issue(monkeypatch):
    """Class 4: active-gate reads each issue card by its number in tangentcode/platform."""
    ag = load_active_gate()

    def item(n, repo):
        content = {'__typename': 'Issue', 'number': n, 'title': 't', 'state': 'OPEN', 'id': f'ID{n}'}
        if repo:
            content['repository'] = {'nameWithOwner': repo}
        return {'id': f'IT{repo}{n}', 'type': 'ISSUE', 'fieldValueByName': {'name': 'Active'}, 'content': content}
    nodes = [item(1, MINAVO), item(1, PLAT), item(4, None), {'id': 'D', 'type': 'DRAFT_ISSUE', 'content': {}}]
    monkeypatch.setattr(ag, 'gql', lambda q, **v: {'organization': {'projectV2': {'items': {
        'nodes': nodes, 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}})
    assert 'repository{nameWithOwner}' in ag.ITEM_Q
    assert [it['id'] for it in ag.project_items()] == [f'IT{PLAT}1', 'ITNone4', 'D']


def test_the_swarm_page_shows_one_project_4_with_the_cards_of_both_parts(part, monkeypatch):
    rows = status_api.swarms()
    assert [r['board'] for r in rows].count(4) == 1
    p4 = next(r for r in rows if r['board'] == 4)
    assert p4['repos'] == [PLAT, MINAVO] and p4['staging'] and p4['name'] == f'{board.DEFAULT.name} + minavo.app'
    src = SimpleNamespace(_cards={}, clock=lambda: 0.0, gql=None, sh=None)
    reads = []
    src._read_cards = lambda b: reads.append(b) or [dict(number=1, repo=MINAVO, item='IM', kind='issue')]
    src._part_cards = lambda b, fresh: status_api.Sources._part_cards(src, b, fresh) if b is not board.DEFAULT \
        else [dict(number=1, repo=PLAT, item='IP', kind='issue')]
    cards = status_api.Sources.cards(src, status_api.swarm(4))
    assert [(c['repo'], c['number']) for c in cards] == [(PLAT, 1), (MINAVO, 1)] and reads == [part]
    moved = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, **kw: moved.append((item, col, kw.get('b'))))
    src.gate = lambda: {'gate': 1}
    status_api.Sources.move(src, board.DEFAULT, cards[1], board.BACKLOG)
    status_api.Sources.move(src, board.DEFAULT, cards[0], board.BACKLOG)
    assert moved == [('IM', board.BACKLOG, part), ('IP', board.BACKLOG, None)]


def test_the_board_store_has_one_board_a_project(part):
    assert [b.number for b in boardstore._boards('4')] == [4]
    assert [b.number for b in boardstore._boards('')] == [4, B6.number]
    with pytest.raises(SystemExit):
        boardstore._boards('77')


def test_sitting_keeps_the_keys_of_a_project_when_one_part_was_not_read(part, monkeypatch):
    """A project is read only when every part's read worked: the keys go by the project number."""
    def cards(gql, b):
        if b is part:
            raise RuntimeError('rate limit')
        return [dict(board=b.number, repo=b.repos[0], number=1)]
    monkeypatch.setattr(sitting, 'cards_from_board', cards)
    failed = {}
    got, read = sitting.gather(None, failed)
    assert 4 in failed and 4 not in read and B6.number in read
    assert [(c['board'], c['repo']) for c in got] == [(4, PLAT), (B6.number, B6.repos[0])]


# -- a real config file with both repos, read by a new process ------------------------------------

def test_a_config_file_with_both_repos_loads_as_two_parts_and_the_board_dump_has_one_row(tmp_path):
    """The split happens at import, from the file. No network: only the config is read."""
    import os
    import subprocess
    import sys
    text = (ROOT / 'tangentswarm' / 'config.example.toml').read_text()
    one = 'repos = ["tangentcode/platform"]\nstaging = true\nwindow_code = "mn"\n'
    assert text.count(one) == 1
    cfg = tmp_path / 'config.toml'
    cfg.write_text(text.replace(one, f'repos = ["{PLAT}", "{MINAVO}"]\nstaging = true\n'
                                     f'window_code = {{ "{PLAT}" = "mn", "{MINAVO}" = "mnv" }}\n'))
    env = {k: v for k, v in os.environ.items() if not k.startswith(('SWARM_', 'TANGENTSWARM_'))}
    env.update(TANGENTSWARM_CONFIG=str(cfg), PYTHONPATH=str(ROOT))
    code = ("import json\nfrom tangentswarm import board\n"
            "print(json.dumps(dict(boards=[[b.number, list(b.repos), b.staging, b.swarm_flow] for b in board.BOARDS],"
            " default=list(board.DEFAULT.repos), minavo=board.for_repo('tangentcode/minavo.app').staging,"
            " code=board.window_code('tangentcode/minavo.app'), flow=list(board.flow_repos()))))")
    r = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got['boards'][:2] == [[4, [PLAT], True, False], [4, [MINAVO], False, True]]
    assert got['default'] == [PLAT] and got['minavo'] is False and got['code'] == 'mnv'
    assert MINAVO in got['flow'] and PLAT not in got['flow']
    r = subprocess.run([sys.executable, str(ROOT / 'web' / 'server' / 'dump_boards.py')], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    rows = [b for b in json.loads(r.stdout)['boards'] if b['number'] == 4]
    assert len(rows) == 1 and rows[0]['repos'] == [PLAT, MINAVO] and rows[0]['name'] == 'platform + minavo.app'
