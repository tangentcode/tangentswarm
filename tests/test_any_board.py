"""tangentswarm #220: run any board from its [[boards]] entry. A board whose repos have three
owners (tangentcode, tangentstorm, tangentproofs) on a tangentcode project, a "swarm" flow and
a "manager" flow. Every GitHub, git, tmux and HTTP call is a fake: no network."""
import json
from pathlib import Path

import pytest

from tangentswarm import advance, alerts, board, boards, labels, mergecleanup, p6launch, p6merge, readywake
from tangentswarm import sanity, sitting, slots, status_api
from tangentswarm import webhook as W

TANCO, B4, TURYN = 'tangentcode/tanco', 'tangentstorm/b4', 'tangentproofs/turyn'
IMPLISH = 'tangentcode/implish'
B6 = board.for_repo('tangentcode/tangentswarm')
HEAD = 'c' * 40


def opts(tag):
    return {c: f'{tag}-{c}' for c in board.COLUMNS}


def three_owner_board(flow='swarm', owner_bot=None, number=8):
    return board.Board(number, f'PVT_{number}', f'F{number}', opts(f'o{number}'), [TANCO, B4, TURYN], False,
                       owner='tangentcode', window_code={TANCO: 'tanco', B4: 'b4'},
                       checks={B4: './test', TURYN: 'cargo test'}, owner_bot=owner_bot, flow=flow)


def manager_board(owner_bot=None):
    return board.Board(5, 'PVT_5', 'F5', opts('o5'), [IMPLISH], False, flow='manager', owner_bot=owner_bot,
                       checks='PATH=/usr/bin:$PATH npm run build && npx vite build')


@pytest.fixture
def b8(monkeypatch):
    b = three_owner_board()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, b])
    return b


@pytest.fixture
def b5(monkeypatch):
    b = manager_board()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, b])
    return b


# -- the config entry ----------------------------------------------------------------------------

def test_a_board_entry_has_owner_window_codes_checks_base_owner_bot_and_flow():
    b = three_owner_board(owner_bot={'name': 'tangentbot', 'url_file': '~/u', 'key_file': '~/k'})
    assert b.owner == 'tangentcode' and b.flow == 'swarm' and b.swarm_flow and not b.manager
    assert [b.window_for(r) for r in b.repos] == ['tanco', 'b4', 'turyn']  # default: the repo name
    assert b.checks_for(B4) == './test' and b.checks_for(TANCO) == board.DEFAULT_CHECKS
    assert b.base_for(TURYN) == 'main' and b.owner_bot['name'] == 'tangentbot'
    m = manager_board()
    assert m.manager and not m.swarm_flow and m.checks_for(IMPLISH).startswith('PATH=/usr/bin:$PATH')
    assert board.Board(9, 'P', 'F', {}, ['x/y'], False).owner == board.DEFAULT_OWNER
    assert board.Board(9, 'P', 'F', {}, ['x/y'], False, base={'x/y': 'dev'}).base_for('x/y') == 'dev'
    with pytest.raises(ValueError):
        board.Board(9, 'P', 'F', {}, ['x/y'], False, flow='auto')


def test_the_example_config_keeps_project_6_on_its_windows_and_checks():
    assert B6.window_for('tangentcode/tangentswarm') == 'swarm' and B6.window_for('tangentcode/methodology') == 'meth'
    assert 'pytest' in B6.checks_for('tangentcode/tangentswarm') and B6.flow == 'swarm' and B6.owner == 'tangentcode'
    assert board.DEFAULT.window_for('tangentcode/platform') == 'mn'


@pytest.mark.usefixtures('swarm_made_trees')
def test_flow_repos_and_worker_worktrees_come_from_the_swarm_flow_boards(monkeypatch, b8):
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, b8, manager_board()])
    assert set(board.flow_repos()) == {'tangentcode/tangentswarm', 'tangentcode/methodology', 'tangentcode/minbot',
                                      TANCO, B4, TURYN}
    assert board.worktree_repo('b4.fix-x') == B4 and board.worktree_repo('turyn.y') == TURYN
    assert board.worktree_repo('implish.wip') is None  # a manager board's hand-made trees are not workers
    assert board.worktree_repo('b4.') is None and board.worktree_repo('platform.x') is None
    assert slots.project6_repo(slots.WORKTREE_PARENT / 'b4.fix-x') == B4
    assert slots.project6_repo(slots.WORKTREE_PARENT / 'implish.wip') is None
    assert board.window_code(TURYN) == 'turyn' and board.window_code('x/none') is None


# -- reads and card adds use the board's owner, never the repo's ----------------------------------

class OrgGql:
    def __init__(self, nodes):
        self.nodes, self.orgs = nodes, []

    def __call__(self, q, org, n, c=None):
        self.orgs.append(org)
        return {'organization': {'projectV2': {'items': {'nodes': self.nodes,
                                                         'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}


def pr_node(n, repo, col, b, labels=()):
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': b.option[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': False,
                        'headRefName': f'br{n}', 'headRefOid': HEAD, 'repository': {'nameWithOwner': repo},
                        'labels': {'nodes': [{'name': x} for x in labels]}, 'closingIssuesReferences': {'nodes': []}}}


def test_the_board_read_keeps_every_owners_repo_and_reads_the_boards_org(b8):
    g = OrgGql([pr_node(1, TANCO, board.AUTO_REVIEW, b8), pr_node(2, B4, board.AUTO_REVIEW, b8),
                pr_node(3, TURYN, board.READY, b8), pr_node(4, 'someone/else', board.READY, b8)])
    cols = boards.open_prs(g, b8)
    assert sorted(p['repo'] for p in cols[board.AUTO_REVIEW]) == [TANCO, B4]
    assert [p['repo'] for p in cols[board.READY]] == [TURYN]
    assert g.orgs == ['tangentcode']
    other = board.Board(9, 'P9', 'F9', opts('o9'), [B4], False, owner='tangentstorm')
    g2 = OrgGql([])
    boards.open_prs(g2, other)
    p6merge.backlog_issues(g2, other, slow=False)
    sitting.cards_from_board(g2, other)
    assert g2.orgs == ['tangentstorm'] * 3


class LaunchWorld:
    """p6launch's fakes for one issue of B4 on the three-owner board."""

    def __init__(self, tmp_path, b, repo=B4):
        self.tmp, self.b, self.repo, self.gh, self.gits, self.starts = tmp_path, b, repo, [], [], []

    def gql(self, q, owner=None, name=None, n=None, **v):
        if q == boards.CONTENT_ITEMS_Q:  # tangentswarm #544: the project's own items; no card there
            return {'node': {'items': {'nodes': []}}}
        assert f'{owner}/{name}' == self.repo
        items = [{'id': f'IT{n}', 'project': {'id': self.b.id},
                  'fieldValueByName': {'name': board.BACKLOG, 'optionId': self.b.option[board.BACKLOG]}}] \
            if n == 12 else []
        return {'repository': {'issueOrPullRequest': {'state': 'OPEN', 'body': 'spec', 'projectItems': {'nodes': items},
                                                      'closedByPullRequestsReferences': {'nodes': []}}}}

    def sh(self, argv, check=True):
        self.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'create']:
            return f'https://github.com/{self.repo}/pull/108'
        if argv[:3] == ['gh', 'project', 'item-add']:
            return json.dumps({'id': 'PRITEM'})
        return ''

    def git(self, args, check=True):
        self.gits.append(args)
        return 'f' * 40 if args[0] == 'commit-tree' else ''

    def launcher(self):
        return p6launch.P6Launcher(self.repo, 12, 'Fix the stack', gql=self.gql, sh=self.sh, git=self.git,
                                   worktree=lambda name, br: f'/ver/{name}.{br}',
                                   start=lambda w, wt, p, agent=None: self.starts.append(w) or {
                                       'window': w, 'pane': '%1', 'unit': 'u'},
                                   admit=lambda: (True, 'room'), refuse=lambda wt: None, briefs=self.tmp / 'briefs',
                                   agent_root='/ver', wt_branch=lambda p: None, check_agent=lambda a: None,
                                   running=lambda pane: 'claude')


def test_a_launch_on_another_owners_repo_adds_the_card_with_the_boards_owner(tmp_path, b8):
    w = LaunchWorld(tmp_path, b8)
    w.launcher().run()
    add = [a for a in w.gh if a[:3] == ['gh', 'project', 'item-add']]
    assert add and add[0][add[0].index('--owner') + 1] == 'tangentcode'  # never tangentstorm
    assert add[0][3] == '8'
    assert w.starts == ['b4-108-fix-stack']
    brief = (tmp_path / 'briefs' / 'b4-108-fix-stack.md').read_text()
    assert 'Checks: ./test. They must pass.' in brief and 'Project 8 issues' in brief
    assert 'gh issue view 12 --repo tangentstorm/b4' in brief
    w2 = LaunchWorld(tmp_path, b8, repo=TURYN)
    w2.launcher().run()
    assert w2.starts == ['turyn-108-fix-stack']


def test_a_launch_uses_the_boards_base_branch(tmp_path, monkeypatch):
    b = board.Board(8, 'PVT_8', 'F8', opts('o8'), [B4], False, base='dev')
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    w = LaunchWorld(tmp_path, b)
    w.launcher().run()
    assert ['fetch', '-q', 'origin', 'dev'] in w.gits
    create = next(a for a in w.gh if a[:3] == ['gh', 'pr', 'create'])
    assert create[create.index('--base') + 1] == 'dev'


def test_a_manager_board_gets_no_no_ai_launch_and_no_backlog_pull(tmp_path, b5):
    with pytest.raises(ValueError, match='swarm flow'):
        LaunchWorld(tmp_path, b5, repo=IMPLISH).launcher()
    m = p6merge.P6Merge(IMPLISH, 3, HEAD, 'done', backlog=lambda: pytest.fail('no Backlog read'),
                        live=lambda: 0, inflight=lambda: set())
    m.pull({})
    assert 'not on a board that runs the swarm flow' in m.notes[0]
    assert 'not on a board that runs the swarm flow' in p6merge.P6Merge(IMPLISH, 3, HEAD, 'done').run()['why']


# -- the webhook ---------------------------------------------------------------------------------

def merged(repo, n=5, ref='fix-x', head_repo=None):
    return {'action': 'closed', 'repository': {'full_name': repo},
            'pull_request': {'number': n, 'merged': True, 'base': {'ref': 'main'}, 'merge_commit_sha': 'd' * 40,
                             'head': {'sha': HEAD, 'ref': ref, 'repo': {'full_name': head_repo or repo}}}}


def test_a_merge_on_another_owners_repo_keeps_its_branch_and_runs_the_flow_cleanup(b8):
    for repo in (B4, TURYN):
        acts = W.classify('pull_request', merged(repo))
        assert [a.kind for a in acts] == ['merged', 'p6cleanup']
        assert acts[0].args['branch'] == 'fix-x'  # #220: compared with this repo, not platform
    fork = W.classify('pull_request', merged(B4, head_repo='someone/b4'))
    assert fork[0].args['branch'] is None


def test_a_manager_boards_merge_runs_the_plain_cleanup_and_merge_ready_does_not_merge(b5):
    acts = W.classify('pull_request', merged(IMPLISH))
    assert [a.kind for a in acts] == ['merged', 'cleanup'] and acts[1].args['branch'] == 'fix-x'
    assert W.p6_merge_ready(IMPLISH, {'login': W.MICHAL}, f'MERGE-READY {HEAD}', 5) is None


def test_merge_ready_on_a_swarm_flow_board_of_another_owner_merges(b8):
    (a,) = W.p6_merge_ready(TURYN, {'login': W.MICHAL}, f'MERGE-READY {HEAD}', 5)
    assert a.kind == 'p6merge' and a.args['head'] == HEAD


def test_a_new_pr_of_another_owner_gets_its_card_with_the_boards_owner_and_a_label_sync(b8):
    calls = []
    ex = W.Executor(g={'gql': lambda q, **v: {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': []}}}}},
                    sh=lambda argv: calls.append(argv) or '{"id": "NEW"}')
    (a,) = W.classify('pull_request', {'action': 'opened', 'repository': {'full_name': B4},
                                       'pull_request': {'number': 9, 'draft': True, 'base': {'ref': 'main'}}})
    ex.run(a)
    assert ex.errors == []
    add = next(c for c in calls if c[:3] == ['gh', 'project', 'item-add'])
    assert add[3] == '8' and add[add.index('--owner') + 1] == 'tangentcode'
    assert add[add.index('--url') + 1] == 'https://github.com/tangentstorm/b4/pull/9'
    sync = next(c for c in calls if c[0].endswith('swarm-label-sync'))
    assert sync[1:] == ['9', '--repo', B4, '--apply']  # #220: every board's PRs, not only platform


# -- labels per board ---------------------------------------------------------------------------

def test_assigned_by_card_uses_the_boards_number_and_option_ids(b8):
    items = {'nodes': [{'project': {'number': 4}, 'fieldValueByName': {'optionId': board.OPTION[board.ACTIVE]}},
                       {'project': {'number': 8}, 'fieldValueByName': {'name': 'Active',
                                                                       'optionId': b8.option[board.ACTIVE]}}]}
    assert labels.assigned_by_card(items, b8) == (True, 'Project 8 card in Active')
    items['nodes'][1]['fieldValueByName'] = {'optionId': b8.option[board.TRIAGE]}
    assert labels.assigned_by_card(items, b8)[0] is False
    assert labels.assigned_by_card(items)[0] is True  # Project 4 as before


def test_the_label_sync_reads_and_writes_the_prs_own_repo(b8):
    seen, calls = [], []
    pr = {'number': 9, 'state': 'OPEN', 'labels': {'nodes': []}, 'milestone': None,
          'closingIssuesReferences': {'nodes': [{'number': 3, 'labels': {'nodes': [{'name': 'human-review'}]},
                                                  'milestone': None, 'timelineItems': {'nodes': [
                                                      {'label': {'name': 'human-review'},
                                                       'actor': {'__typename': 'User', 'login': 'tangentstorm'}}]}}]}}
    s = labels.Sync(apply=True, out=lambda line: None, repo=TURYN, run=lambda *a: calls.append(a),
                    gql=lambda q: seen.append(q) or {'repository': {'p9': pr}})
    s.main([9])
    assert 'owner:"tangentproofs",name:"turyn"' in seen[0]
    assert calls == [('label', 'add', 9, 'human-review', '--repo', TURYN)]


# -- the owner bot -------------------------------------------------------------------------------

def test_each_board_wakes_its_own_owner_bot_with_files_read_at_call_time(tmp_path, monkeypatch, b8):
    url, key = tmp_path / 'bot.url', tmp_path / 'bot.key'
    bot = three_owner_board(owner_bot={'name': 'tangentbot', 'url_file': str(url), 'key_file': str(key)})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, bot, manager_board()])
    got = alerts.owner_bot(B4)
    assert (got['name'], got['url_file'], got['key_file'], got['default']) == ('tangentbot', url, key, False)
    assert alerts.owner_bot('tangentcode/tangentswarm')['default'] is True  # Project 6: MethBot
    assert alerts.owner_bot(IMPLISH) is None and alerts.owner_bot('tangentcode/platform') is None
    posts = []

    def post_wake(payload, url_file=None, key_file=None, background=True):
        posts.append((payload, Path(url_file).read_text(), Path(key_file).read_text(), background))
        return True
    monkeypatch.setattr(W, 'post_wake', post_wake)
    url.write_text('https://bot.example/hook')
    key.write_text('k1')  # written after the board was read: the file is read at call time
    assert alerts.tell_owner_bot('exception', B4, 7, head=HEAD, reason='red CI') is True
    (payload, u, k, bg), = posts
    assert (payload['repo'], payload['kind'], u, k, bg) == (B4, 'exception', 'https://bot.example/hook', 'k1', False)
    assert 'has no board owner bot' in alerts.tell_owner_bot('exception', IMPLISH, 7, head=HEAD, reason='x')


def test_a_merge_cleanup_problem_goes_to_the_boards_owner_bot(monkeypatch, b8):
    sent = []
    monkeypatch.setattr(alerts, 'tell_owner_bot', lambda *a, **k: sent.append((a, k)) or True)
    monkeypatch.setattr(alerts, 'alert', lambda *a, **k: pytest.fail('no swarmbot alert'))
    assert mergecleanup._report(TURYN, 4, HEAD, 'dirty worktree', 'dirty') is True
    assert sent[0][0][:3] == ('exception', TURYN, 4)


def test_a_card_entering_ready_wakes_the_boards_owner_bot_once_per_head(tmp_path, monkeypatch):
    url = tmp_path / 'implish.url'
    url.write_text('https://implish.example/ready')
    b = manager_board(owner_bot={'name': 'ImplishBot', 'url_file': str(url), 'key_file': str(tmp_path / 'k')})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, b])
    monkeypatch.setattr(readywake, 'queue', lambda *a: pytest.fail('a manager board is not swept: its bot merges'))
    posts = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: posts.append((payload, bot['name'])) or True)
    assert readywake.wake(5, IMPLISH, 22, HEAD) == f"Ready wake for {IMPLISH}#22 at cccccccc: sent to ImplishBot"
    assert 'already sent' in readywake.wake(5, IMPLISH, 22, HEAD)
    assert 'sent to ImplishBot' in readywake.wake(5, IMPLISH, 22, 'e' * 40)  # a new head
    assert [(p['event'], p['repo'], p['pr'], p['head'], n) for p, n in posts] == [
        ('ready', IMPLISH, 22, HEAD, 'ImplishBot'), ('ready', IMPLISH, 22, 'e' * 40, 'ImplishBot')]


def test_a_failed_ready_post_is_tried_again(tmp_path, monkeypatch):
    b = manager_board(owner_bot={'name': 'ImplishBot', 'url_file': str(tmp_path / 'u')})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    answers = iter([False, True])
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: next(answers))
    assert 'failed' in readywake.wake(5, IMPLISH, 22, HEAD)
    assert 'sent to ImplishBot' in readywake.wake(5, IMPLISH, 22, HEAD)


def test_a_board_without_its_own_owner_bot_queues_the_plain_ready_merge(b8):
    """tangentswarm #414: no helper and no POST to MethBot: the board's plain Ready sweep is queued."""
    assert readywake.wake(6, 'tangentcode/tangentswarm', 3, HEAD) == \
        f"Ready merge of board 6 queued for tangentcode/tangentswarm#3 at {HEAD[:8]}"
    assert readywake.CALLS == [['6', 'tangentcode/tangentswarm', '3', HEAD]]


# -- merge cleanup and window names ---------------------------------------------------------------

def test_the_merge_cleanup_sweeps_every_owners_repos(b8):
    assert set(mergecleanup.sweep_repos()) >= {TANCO, B4, TURYN, 'tangentcode/platform'}


def test_the_merge_cleanup_finds_the_windows_of_another_owners_repo(b8):
    c = mergecleanup.Cleanup(TURYN, 30, 'fix-x', HEAD)
    rows = ('@1\tturyn-30-fix-x\t/elsewhere\tbash\n@2\tturyn-300-y\t/elsewhere\tbash\n'
            '@3\tb4-30-fix-x\t/elsewhere\tbash\n')
    closed = []

    def tmux(args):
        if args[0] == 'list-panes':
            return rows
        closed.append(args)
        return ''
    c._tmux = tmux
    c.close_windows(None)
    assert closed and all('@1' in a for a in closed)


# -- the flow switch ------------------------------------------------------------------------------

def test_no_live_claude_is_never_raised_on_a_manager_board(b5):
    cards = [dict(board=5, kind='pr', repo=IMPLISH, n=3, col=board.IN_PROGRESS, draft=True, branch='wip',
                  labels=set(), closes=None),
             dict(board=6, kind='pr', repo='tangentcode/tangentswarm', n=4, col=board.IN_PROGRESS, draft=True,
                  branch='b', labels=set(), closes=None)]
    found = sanity.check(cards, [])
    assert [(f['rule'], f['repo']) for f in found] == [('no-live-claude', 'tangentcode/tangentswarm')]


def test_sitting_leaves_an_untagged_triage_issue_of_a_manager_board_to_its_bot(b5):
    def issue(n, col, labels=()):
        return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': b5.option[col],
                                                    'updatedAt': '2026-12-01T00:00:00Z'},
                'content': {'__typename': 'Issue', 'number': n, 'title': 't', 'state': 'OPEN', 'url': 'u',
                            'repository': {'nameWithOwner': IMPLISH}, 'comments': {'nodes': []},
                            'labels': {'nodes': [{'name': x} for x in labels]}}}
    g = OrgGql([issue(1, board.TRIAGE), issue(2, board.TRIAGE, ['human-review']), issue(3, board.DISCUSS)])
    assert sorted(c['number'] for c in sitting.cards_from_board(g, b5)) == [2, 3]
    swarm = board.Board(7, 'P7', 'F7', b5.option, [IMPLISH], False)
    assert sorted(c['number'] for c in sitting.cards_from_board(g, swarm)) == [1, 2, 3]


def card(kind='issue', col=board.TRIAGE, labels=('human-review',)):
    return {'number': 4, 'kind': kind, 'col': col, 'labels': list(labels), 'repo': TURYN, 'item': 'IT4'}


@pytest.mark.parametrize('to', [board.BACKLOG, board.ACTIVE, board.DISCUSS])
def test_a_human_review_issue_leaves_triage_only_by_michals_move(to):
    assert 'only Michal' in board.triage_hold(card(), to, None)
    assert 'only Michal' in board.triage_hold(card(), to, 'tangentbot')
    assert board.triage_hold(card(), to, W.MICHAL) is None
    assert board.triage_hold(card(labels=()), to, 'tangentbot') is None  # the manager approves it
    assert board.triage_hold(card(kind='pr'), to, 'tangentbot') is None
    assert board.triage_hold(card(col=board.BACKLOG), board.ACTIVE, None) is None


def test_the_api_triage_refuses_a_human_review_issue_for_anyone_but_michal(b8):
    class Src:
        moved = []

        def cards(self, b, fresh=False):
            return [card()]

        def move(self, b, c, col):
            self.moved.append(col)
    bot = status_api.Identity('token', 'tangentbot-key', 'tangentbot', [status_api.SCOPE_ACT])
    with pytest.raises(status_api.ApiError) as e:
        status_api.triage(Src(), b8, 4, 'approve', bot)
    assert e.value.status == 409 and 'only Michal' in str(e.value)
    me = status_api.Identity('human', W.MICHAL, W.MICHAL, [status_api.SCOPE_ACT])
    assert status_api.triage(Src(), b8, 4, 'approve', me)['col'] == board.BACKLOG and Src.moved == [board.BACKLOG]


def test_the_backlog_pull_never_reads_triage(b8):
    def issue(n, col):
        return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': b8.option[col]},
                'content': {'__typename': 'Issue', 'number': n, 'state': 'OPEN', 'title': 't',
                            'repository': {'nameWithOwner': B4}, 'labels': {'nodes': [{'name': 'human-review'}]}}}
    g = OrgGql([issue(1, board.TRIAGE), issue(2, board.BACKLOG)])
    assert [i['number'] for i in p6merge.backlog_issues(g, b8, slow=False)] == [2]


def test_a_repo_with_no_ci_has_no_ci_problem():
    """tangentswarm #220 item 7: implish has no workflows yet; an empty check list is green."""
    assert advance.ci_problem([]) is None


def test_a_merge_on_another_repo_never_deletes_platforms_vn_branches(b8, monkeypatch):
    """The branch name of a b4 merge is kept now (#220); delete_vn is platform's alone."""
    monkeypatch.setattr(W.Executor, 'delete_vn', lambda self, n, branch: pytest.fail('no -vN delete off platform'))
    calls = []
    ex = W.Executor(g={'gql': lambda q, **v: {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': []}},
                                                             'pullRequest': {'closingIssuesReferences': {'nodes': []}}}}},
                    sh=lambda argv: calls.append(argv) or '', enqueue=lambda argv, by='': None)
    a = W.classify('pull_request', merged(B4))[0]
    assert a.kind == 'merged' and a.args['branch'] == 'fix-x'
    ex.run(a)
    assert ex.errors == []


def test_the_idle_sweep_skips_a_manager_board_and_reads_the_boards_org(b8, monkeypatch):
    from tangentswarm import sweep
    read, real_read = [], sweep.read_cards
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: read.append(b.number) or [])
    sweep.run(None, now=1_900_000_000, force=True, dry=True, boards=[b8, manager_board()], live=set(),
              parked=lambda c: False, waiting=lambda c: False, out=lambda line: None)
    assert read == [8]
    g = OrgGql([])
    # tangentswarm #530: never monkeypatch.undo(): it undoes the conftest isolation of the live state too
    monkeypatch.setattr(sweep, 'read_cards', real_read)
    other = board.Board(9, 'P9', 'F9', opts('o9'), [B4], False, owner='tangentstorm')
    sweep.read_cards(g, other)
    assert g.orgs == ['tangentstorm']


def test_the_idle_sweep_starts_any_swarm_flow_repo_through_p6launch(b8):
    from tangentswarm import sweep
    queued = []
    c = {'repo': B4, 'n': 5, 'branch': 'x', 'issues': [(3, 'T')]}
    ok, note = sweep.start(c, '/b.md', p6queue=lambda repo, n, title, brief=None: queued.append((repo, n, brief)))
    assert ok and queued == [(B4, 3, '/b.md')]
    assert sweep.window_code(B4) == 'b4' and sweep.window_code('x/none') == 'mn'


# -- Codex on PR #276 ---------------------------------------------------------------------------

def implish_bot(tmp_path, monkeypatch):
    b = manager_board(owner_bot={'name': 'ImplishBot', 'url_file': str(tmp_path / 'u')})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, b])
    return b


def test_a_failed_ready_wake_is_kept_and_the_retry_delivers_it_once(tmp_path, monkeypatch):
    """Nothing calls wake again for a card that stays in Ready: the failed POST is kept."""
    implish_bot(tmp_path, monkeypatch)
    answers = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: answers.pop(0) if answers else True)
    answers[:] = [False]
    assert 'kept, and tried again' in readywake.wake(5, IMPLISH, 22, HEAD)
    assert len(list(readywake.pending_dir().glob('*.json'))) == 1
    answers[:] = [False]
    assert readywake.retry_pending() == (0, 1)  # still down: still kept
    assert readywake.retry_pending() == (1, 0)  # back up: delivered, and the file is gone
    assert readywake.retry_pending() == (0, 0)
    assert 'already sent' in readywake.wake(5, IMPLISH, 22, HEAD)  # a late duplicate event


def test_a_kept_ready_wake_is_dropped_when_too_old_or_its_bot_is_gone(tmp_path, monkeypatch):
    implish_bot(tmp_path, monkeypatch)
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: False)
    readywake.wake(5, IMPLISH, 22, HEAD)
    readywake.wake(5, IMPLISH, 23, HEAD)
    first = sorted(readywake.pending_dir().glob('*.json'))
    import time
    assert readywake.retry_pending(now=time.time() + readywake.PENDING_MAX_AGE + 10) == (0, 0)
    assert not any(p.exists() for p in first)
    readywake.wake(5, IMPLISH, 24, HEAD)
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, manager_board()])  # the owner_bot key removed
    assert readywake.retry_pending() == (0, 0) and not list(readywake.pending_dir().glob('*.json'))


def test_the_daemon_retries_the_kept_ready_wakes_at_most_once_per_interval():
    from tangentswarm import promoted
    p = promoted.Promoter.__new__(promoted.Promoter)
    calls = []
    p.retry_ready_wakes(now=1000, retry=lambda: calls.append(1) or (1, 0))
    p.retry_ready_wakes(now=1010, retry=lambda: calls.append(1) or (0, 0))
    p.retry_ready_wakes(now=1000 + p6launch.RETRY_EVERY, retry=lambda: calls.append(1) or (0, 0))
    assert calls == [1, 1]


ONE, TWO = 'one/shared', 'two/shared'


@pytest.fixture
def twins(monkeypatch):
    b = board.Board(8, 'PVT_8', 'F8', opts('o8'), [ONE, TWO, B4], False)
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    return b


@pytest.mark.usefixtures('swarm_made_trees')
def test_a_worktree_of_a_shared_repo_name_is_told_apart_by_its_origin(twins):
    origins = {'/ver/shared.a': 'two/shared', '/ver/shared.b': 'one/shared', '/ver/shared.c': None}
    o = lambda path: origins[str(path)]  # noqa: E731
    assert board.worktree_repo('shared.a', '/ver/shared.a', origin=o) == TWO
    assert board.worktree_repo('shared.b', '/ver/shared.b', origin=o) == ONE
    assert board.worktree_repo('shared.c', '/ver/shared.c', origin=o) is None  # never the first match
    assert board.worktree_repo('shared.a') is None  # no path: no guess
    assert board.worktree_repo('b4.x') == B4  # a unique name needs no origin read


def test_origin_repo_reads_https_and_ssh_remotes(tmp_path):
    import subprocess
    for url in ('https://github.com/two/shared.git', 'git@github.com:two/shared.git', 'https://github.com/two/shared'):
        d = tmp_path / str(abs(hash(url)))
        subprocess.run(['git', 'init', '-q', str(d)], check=True)
        subprocess.run(['git', '-C', str(d), 'remote', 'add', 'origin', url], check=True)
        assert board.origin_repo(d) == TWO
    assert board.origin_repo(tmp_path / 'none') is None


def test_shared_repo_names_get_owner_window_codes_and_no_no_ai_launch(tmp_path, twins):
    assert board.window_code(ONE) == 'one-shared' and board.window_code(TWO) == 'two-shared'
    assert board.window_code(B4) == 'b4'
    with pytest.raises(ValueError, match='same name as two/shared'):
        LaunchWorld(tmp_path, twins, repo=ONE).launcher()


def test_an_explicit_window_code_is_kept_even_when_names_clash(monkeypatch):
    b = board.Board(8, 'PVT_8', 'F8', opts('o8'), [ONE, TWO], False, window_code={ONE: 'sh1'})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    assert board.window_code(ONE) == 'sh1' and board.window_code(TWO) == 'shared'


def ready_merge_board(monkeypatch, base='dev'):
    from tangentswarm import readymerge
    b = board.Board(8, 'PVT_8', 'F8', opts('o8'), [B4], False, base=base)
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    return readymerge.ReadyMerge(B4, 5, sleep=lambda s: None)


def test_the_ready_merge_takes_the_boards_base(monkeypatch):
    m = ready_merge_board(monkeypatch)
    assert m.merge_problem({'baseRefName': 'dev', 'mergeable': 'MERGEABLE'}) is None
    assert m.merge_problem({'baseRefName': 'main', 'mergeable': 'MERGEABLE'}) == 'it targets main, not dev'
    m2 = ready_merge_board(monkeypatch, base=None)
    assert m2.merge_problem({'baseRefName': 'main', 'mergeable': 'MERGEABLE'}) is None


def test_the_ready_merge_never_deletes_the_boards_base_branch(monkeypatch):
    m = ready_merge_board(monkeypatch)
    calls = []
    m._sh = lambda argv: calls.append(argv) or ''
    m.after_merge({'headRefName': 'dev', 'headRepository': {'nameWithOwner': B4}}, HEAD)
    assert not [c for c in calls if 'DELETE' in c]
    m.after_merge({'headRefName': 'fix-x', 'headRepository': {'nameWithOwner': B4}}, HEAD)
    assert [c[-1] for c in calls if 'DELETE' in c] == [f'repos/{B4}/git/refs/heads/fix-x']
