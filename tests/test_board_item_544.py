"""tangentswarm #544: GitHub leaves the card of a repo of another owner (tangentstorm/b4 on the
tangentcode Project 8) out of the issue's or PR's own projectItems. The add then answers
"Content already exists in this project" and the card read finds no item. The card is read from
the project's own items instead. No network."""
import json

import pytest
from tangentswarm import board, boards, harmless, tslaunch
from tangentswarm import webhook as W

TANCO, B4, B4GD = 'tangentcode/tanco', 'tangentstorm/b4', 'tangentstorm/b4-gd'
ALREADY = 'gh project item-add...: GraphQL: Content already exists in this project (addProjectV2ItemById)'


def b8_board():
    return board.Board(8, 'PVT_8', 'F8', {c: f'o8-{c}' for c in board.COLUMNS}, [TANCO, B4, B4GD], False,
                       owner='tangentcode', window_code={B4: 'b4'})


@pytest.fixture
def b8(monkeypatch):
    b = b8_board()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    return b


def node(b, item, repo, n, col=None, kind='PullRequest', archived=False):
    return {'id': item, 'isArchived': archived,
            'fieldValueByName': {'name': col, 'optionId': b.option[col]} if col else None,
            'content': {'__typename': kind, 'number': n, 'repository': {'nameWithOwner': repo}}}


class Project:
    """The project's own items, served in pages of `size`, filtered by repo like the server."""

    def __init__(self, nodes, size=100):
        self.nodes, self.size, self.reads = nodes, size, []

    def __call__(self, q, **v):
        assert q == boards.CONTENT_ITEMS_Q
        self.reads.append(dict(v))
        repo = v['search'].removeprefix('repo:')
        rows = [x for x in self.nodes if x['content']['repository']['nameWithOwner'] == repo]
        at = int(v['c'] or 0)
        more = at + self.size < len(rows)
        return {'node': {'items': {'nodes': rows[at:at + self.size],
                                   'pageInfo': {'hasNextPage': more, 'endCursor': str(at + self.size) if more else None}}}}


# -- boards.content_item ---------------------------------------------------------------------------

def test_the_card_is_found_on_a_later_page_of_the_projects_items(b8):
    g = Project([node(b8, f'I{n}', B4, n, board.BACKLOG) for n in range(1, 8)], size=3)
    assert boards.content_item(g, b8, B4, 7) == ('I7', board.BACKLOG)
    assert [r['c'] for r in g.reads] == [None, '3', '6']  # every page, by its cursor
    assert {r['id'] for r in g.reads} == {b8.id} and {r['search'] for r in g.reads} == {f'repo:{B4}'}


def test_the_same_number_in_two_repos_does_not_collide(b8):
    """Class 4: #73 of b4 and #73 of b4-gd are two cards."""
    g = Project([node(b8, 'GD73', B4GD, 73, board.READY), node(b8, 'B473', B4, 73, board.IN_PROGRESS)])
    assert boards.content_item(g, b8, B4, 73) == ('B473', board.IN_PROGRESS)
    assert boards.content_item(g, b8, B4GD, 73) == ('GD73', board.READY)
    assert boards.content_item(g, b8, TANCO, 73) == (None, None)
    # a server that does not filter: the reader still checks the repo itself
    assert boards.content_item(lambda q, **v: {'node': {'items': {'nodes': g.nodes}}}, b8, B4, 73)[0] == 'B473'


def test_a_card_with_no_status_an_archived_card_and_no_card(b8):
    g = Project([node(b8, 'NOSTATUS', B4, 5), node(b8, 'ARCH', B4, 6, board.DONE, archived=True)])
    assert boards.content_item(g, b8, B4, 5) == ('NOSTATUS', None)
    assert boards.content_item(g, b8, B4, 6) == (None, None)  # an archived card is no card
    assert boards.content_item(g, b8, B4, 7) == (None, None)
    assert boards.content_item(lambda q, **v: {}, b8, B4, 7) == (None, None)


def test_cross_owner_is_the_repo_owner_against_the_boards(b8):
    assert boards.cross_owner(b8, B4) and not boards.cross_owner(b8, TANCO)
    assert not boards.cross_owner(b8, 'TangentCode/tanco') and not boards.cross_owner(None, B4)


# -- the launch (tslaunch) -------------------------------------------------------------------------

class LaunchWorld:
    """tslaunch's fakes for issue #69 of b4 on Project 8. The issue's and the PR's own
    projectItems are empty, like GitHub's; the cards are in `project` only."""

    def __init__(self, tmp_path, b, project, add_error=ALREADY, on_add=None, repo=B4):
        self.tmp, self.b, self.project, self.repo = tmp_path, b, project, repo
        self.add_error, self.on_add = add_error, on_add
        self.gh, self.starts = [], []
        self.ran = []  # the agent of each start
        self.agents, self.agent_reads = {}, []  # item id -> its Agent field; the items it was read of

    def gql(self, q, **v):
        if q == boards.CONTENT_ITEMS_Q:
            return self.project(q, **v)
        if q == tslaunch.AGENT_Q:  # tangentswarm #1030: the Agent field of the issue's own card
            self.agent_reads.append(v['id'])
            return {'node': {'agent': {'name': self.agents[v['id']]} if v['id'] in self.agents else None}}
        assert f"{v['owner']}/{v['name']}" == self.repo
        return {'repository': {'issueOrPullRequest': {'state': 'OPEN', 'body': 'spec', 'projectItems': {'nodes': []},
                                                      'closedByPullRequestsReferences': {'nodes': []}}}}

    def sh(self, argv, check=True):
        self.gh.append(argv)
        if argv[:3] == ['gh', 'pr', 'create']:
            return f'https://github.com/{self.repo}/pull/73'
        if argv[:3] == ['gh', 'project', 'item-add']:
            if self.on_add:
                self.on_add()
            if self.add_error:
                raise RuntimeError(self.add_error)
            return json.dumps({'id': 'NEW'})
        return ''

    def launcher(self):
        return tslaunch.TSLauncher(self.repo, 69, 'Add a workflow', gql=self.gql, sh=self.sh,
                                   git=lambda args, check=True: 'f' * 40 if args[0] == 'commit-tree' else '',
                                   worktree=lambda name, br: f'/ver/{name}.{br}',
                                   start=lambda w, wt, p, agent=None: self.starts.append(w) or self.ran.append(agent) or {
                                       'window': w, 'pane': '%1', 'unit': 'u'},
                                   admit=lambda: (True, 'room'), refuse=lambda wt: None, briefs=self.tmp / 'briefs',
                                   agent_root='/ver', wt_branch=lambda p: None, check_agent=lambda a: None,
                                   running=lambda pane: self.ran[-1])

    def moves(self):
        return [(a[a.index('--id') + 1], a[-1]) for a in self.gh if a[:3] == ['gh', 'project', 'item-edit']]

    def adds(self):
        return [a for a in self.gh if a[:3] == ['gh', 'project', 'item-add']]


def test_a_launch_finds_the_card_that_the_add_says_is_there_in_the_projects_items(tmp_path, b8):
    """The b4#69 failure. Class 1: the PR's card comes between the launch's read and its add."""
    project = Project([node(b8, 'ISSUE69', B4, 69, board.BACKLOG, 'Issue')])
    w = LaunchWorld(tmp_path, b8, project,
                    on_add=lambda: project.nodes.append(node(b8, 'PR73', B4, 73, board.BACKLOG)))
    notes = w.launcher().run()
    assert len(w.adds()) == 1 and len(w.starts) == 1  # the launch went on to the worker
    assert w.moves() == [('PR73', b8.option[board.IN_PROGRESS]), ('ISSUE69', b8.option[board.ACTIVE])]
    assert f'PR #73: {harmless.ALREADY_ON_BOARD} (item PR73, {board.BACKLOG})' in notes


def test_a_launch_reads_a_cross_owner_card_before_it_adds_one(tmp_path, b8):
    """The retry of the failed launch: the PR's card is on the board, so no add is made."""
    project = Project([node(b8, 'ISSUE69', B4, 69, board.BACKLOG, 'Issue'),
                       node(b8, 'PR73', B4, 73, board.IN_PROGRESS)])
    w = LaunchWorld(tmp_path, b8, project)
    w.launcher().run()
    assert w.adds() == [] and len(w.starts) == 1
    assert w.moves() == [('ISSUE69', b8.option[board.ACTIVE])]  # the PR card is in In Progress already


@pytest.mark.parametrize('nodes, agents, want, reads', [
    (['ISSUE69'], {'ISSUE69': 'gemini'}, 'gemini', ['ISSUE69']),                 # the field is set
    (['ISSUE69'], {}, 'claude', ['ISSUE69']),                                    # the field is empty
    ([], {}, 'claude', []),                                                      # no card: nothing to read
    (['GD69', 'ISSUE69'], {'GD69': 'gemini'}, 'claude', ['ISSUE69']),            # class 4: #69 of another repo
])
def test_a_cross_owner_launch_reads_the_agent_field_of_its_own_card(tmp_path, b8, nodes, agents, want, reads):
    """tangentswarm #1030: projectItems leaves the card out, so the field is read from the item."""
    repos = {'ISSUE69': B4, 'GD69': B4GD}
    w = LaunchWorld(tmp_path, b8, Project([node(b8, i, repos[i], 69, board.BACKLOG, 'Issue') for i in nodes]),
                    add_error=None)
    w.agents = agents
    assert f'worker agent {want}' in w.launcher().run()
    assert w.agent_reads == reads and w.ran == [want]


def test_a_failed_read_of_the_agent_field_starts_no_worker(tmp_path, b8):
    """Class 3: an unread field is not an empty one: a Claude would start on a card of another agent."""
    w = LaunchWorld(tmp_path, b8, Project([node(b8, 'ISSUE69', B4, 69, board.BACKLOG, 'Issue')]))
    real = w.gql

    def gql(q, **v):
        if q == tslaunch.AGENT_Q:
            raise RuntimeError('HTTP 502')
        return real(q, **v)
    w.gql = gql
    with pytest.raises(RuntimeError, match='HTTP 502'):
        w.launcher().run()
    assert w.starts == [] and w.adds() == [] and w.moves() == []


def test_a_launch_still_fails_when_the_project_has_no_card_either(tmp_path, b8):
    """Class 3: no item, so no move, no worker and no success."""
    w = LaunchWorld(tmp_path, b8, Project([node(b8, 'OTHER73', B4GD, 73, board.BACKLOG)]))
    with pytest.raises(RuntimeError, match='already on the board, but no item of Project 8'):
        w.launcher().run()
    assert w.starts == [] and w.moves() == []


def test_a_same_owner_launch_reads_the_project_only_after_already_on_the_board(tmp_path, b8):
    """tanco is the board owner's repo: its projectItems is trusted, so the project's items are
    read only when the add says the card is there and projectItems has none."""
    project = Project([])
    w = LaunchWorld(tmp_path, b8, project, repo=TANCO, add_error=None)
    w.launcher().run()
    assert project.reads == [] and len(w.adds()) == 1 and len(w.starts) == 1
    project = Project([])
    w = LaunchWorld(tmp_path, b8, project, repo=TANCO,
                    on_add=lambda: project.nodes.append(node(b8, 'PR73', TANCO, 73)))
    notes = w.launcher().run()
    assert len(project.reads) == 1 and w.moves() == [('PR73', b8.option[board.IN_PROGRESS])]
    assert f'PR #73: {harmless.ALREADY_ON_BOARD} (item PR73, no Status)' in notes


# -- the webhook's card action ----------------------------------------------------------------------

class Gh:
    def __init__(self, add=None, on_add=None):
        self.calls, self.add, self.on_add = [], add, on_add

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'project', 'item-add']:
            if self.on_add:
                self.on_add()
            if self.add:
                raise RuntimeError(self.add)
            return json.dumps({'id': 'NEW'})
        return ''

    def moves(self):
        return [(a[a.index('--id') + 1], a[-1]) for a in self.calls if a[:3] == ['gh', 'project', 'item-edit']]


def executor(monkeypatch, gh, project):
    """An Executor; the issue's own projectItems is empty and the cards are in `project`."""
    def gql(q, **v):
        if q == boards.CONTENT_ITEMS_Q:
            return project(q, **v)
        return {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': []}}}}
    ex = W.Executor(g={'gql': gql}, sh=gh)
    ex.woken = []
    monkeypatch.setattr(ex, 'wake', lambda n, why, key=None, now=None: ex.woken.append(why))
    monkeypatch.setattr(W, 'NEW_ISSUE_GRACE', 0)
    return ex


def card(repo=B4):
    return W.Action('card', 69, args=dict(what='issue', draft=False, repo=repo, board=8))


def test_the_webhook_finds_a_cross_owner_card_in_the_projects_items(monkeypatch, b8):
    """Class 1 and 5: a bot adds the card between the event's read and its add."""
    project = Project([])
    gh = Gh(add=ALREADY, on_add=lambda: project.nodes.append(node(b8, 'ISSUE69', B4, 69, kind='Issue')))
    ex = executor(monkeypatch, gh, project)
    ex.run(card())
    assert ex.errors == [] and ex.woken == []
    assert gh.moves() == [('ISSUE69', b8.option[board.TRIAGE])]
    assert any(f'{harmless.ALREADY_ON_BOARD} (item ISSUE69, no Status)' in d for d in ex.done)


def test_the_webhook_leaves_a_cross_owner_card_that_has_a_status_alone(monkeypatch, b8):
    """Class 5: the same event twice. The card is found before the add, so nothing is added."""
    gh = Gh(add=ALREADY)
    ex = executor(monkeypatch, gh, Project([node(b8, 'ISSUE69', B4, 69, board.BACKLOG, 'Issue')]))
    ex.run(card())
    assert ex.errors == [] and ex.woken == [] and gh.moves() == []
    assert not [a for a in gh.calls if a[:3] == ['gh', 'project', 'item-add']]


def test_the_webhook_still_fails_when_the_project_has_no_card_either(monkeypatch, b8):
    ex = executor(monkeypatch, Gh(add=ALREADY), Project([node(b8, 'GD69', B4GD, 69, board.BACKLOG, 'Issue')]))
    ex.run(card())
    assert ex.errors and len(ex.woken) == 1


def test_the_webhook_reads_a_same_owner_project_only_after_already_on_the_board(monkeypatch, b8):
    project = Project([])
    gh = Gh()
    ex = executor(monkeypatch, gh, project)
    ex.run(card(TANCO))
    assert ex.errors == [] and project.reads == [] and gh.moves() == [('NEW', b8.option[board.TRIAGE])]
    gh = Gh(add=ALREADY, on_add=lambda: project.nodes.append(node(b8, 'T69', TANCO, 69, kind='Issue')))
    ex = executor(monkeypatch, gh, project)
    ex.run(card(TANCO))
    assert ex.errors == [] and ex.woken == [] and gh.moves() == [('T69', b8.option[board.TRIAGE])]
