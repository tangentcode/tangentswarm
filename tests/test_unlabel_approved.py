"""tangentswarm #472: a move from Human Review to Ready removes the human-review label from
the PR and from every issue it closes, so a later head routes to Ready. tangentswarm #487:
whoever made the move (Michal or a bot such as minbot)."""
import subprocess

import pytest

from tangentswarm import board, boards, gqlmeter, readymerge, webhook as W

HR = board.HUMAN_REVIEW_LABEL
P6 = ('tangentcode/tangentswarm', 'tangentcode/methodology')
REPOS = (W.REPO,) + P6
HEAD = 'c' * 40
MOVED = '2026-12-09T15:30:00Z'  # Michal's move to Ready (the item's updated_at)


class GitHub:
    """Fake labels of PR 541 of repo and the issues it closes (one in its own repo, one in
    another repo, one with no label). DELETE of a label takes it off."""

    def __init__(self, repo, other='tangentcode/other'):
        self.repo, self.deletes, self.fail, self.limit_reads = repo, [], set(), False
        self.labels = {(repo, 541): {HR, 'bug'}, (repo, 472): {HR}, (other, 9): {'Human-Review'},
                       (repo, 10): {'docs'}}
        self.closes = [(repo, 472), (other, 9), (repo, 10)]
        self.col, self.status_at, self.labeled_at = board.READY, MOVED, {}  # labeled_at: (repo, n) -> time
        self.reads = []

    def status(self):
        b = board.for_repo(self.repo)
        return {'name': self.col, 'optionId': b.option[self.col], 'updatedAt': self.status_at}

    def gql(self, q, **v):
        if 'node(id:' in q:
            return {'node': {'__typename': 'PullRequest', 'number': 541, 'headRefOid': HEAD,
                             'repository': {'nameWithOwner': self.repo}}}
        if q == W.STATUS_AT_Q:
            self.reads.append('status')
            b = board.for_repo(self.repo)
            return {'repository': {'pullRequest': {'projectItems': {'nodes': [
                {'id': 'OTHER', 'project': {'id': 'PVT_other'}, 'fieldValueByName': {'name': 'Done'}},
                {'id': 'ITEM', 'project': {'id': b.id}, 'fieldValueByName': self.status()}]}}}}
        if q == boards.LABELED_Q:
            key = (f"{v['o']}/{v['r']}", v['n'])
            ev = [{'createdAt': '2026-12-01T00:00:00Z', 'label': {'name': HR}}]
            if key in self.labeled_at:
                ev.append({'createdAt': self.labeled_at[key], 'label': {'name': HR}})
            return {'repository': {'issueOrPullRequest': {'timelineItems': {'nodes': ev}}}}
        if q == boards.ROUTE_Q:
            if self.limit_reads:
                raise gqlmeter.RateLimited('API rate limit exceeded')
            assert f"{v['o']}/{v['r']}" == self.repo and v['n'] == 541
            return {'repository': {'pullRequest': {
                'labels': self.conn((self.repo, 541)),
                'closingIssuesReferences': {'pageInfo': {'hasNextPage': False}, 'nodes': [
                    {'number': n, 'repository': {'nameWithOwner': r}, 'labels': self.conn((r, n))}
                    for r, n in self.closes]}}}}
        return {'repository': {'pullRequest': {'commits': {'nodes': []}, 'comments': {'nodes': []}}}}

    def conn(self, key):
        return {'pageInfo': {'hasNextPage': False}, 'nodes': [{'name': l} for l in sorted(self.labels[key])]}

    def sh(self, argv):
        if argv[:4] == ['gh', 'api', '-X', 'DELETE']:
            self.deletes.append(argv[4])
            path = argv[4]  # repos/<owner>/<name>/issues/<n>/labels/<label>
            parts = path.split('/')
            key = (f'{parts[1]}/{parts[2]}', int(parts[4]))
            if key in self.fail:
                err = self.fail[key] if isinstance(self.fail, dict) else RuntimeError('HTTP 422: Validation Failed')
                if isinstance(self.fail, dict):
                    del self.fail[key]  # fails once
                raise err
            if not {l for l in self.labels[key] if l.lower() == parts[6]}:
                raise RuntimeError('HTTP 404: Label does not exist')
            self.labels[key] = {l for l in self.labels[key] if l.lower() != parts[6]}
        return '{}'


def executor(gh):
    ex = W.Executor(g={'gql': gh.gql, 'project_id': lambda: 'P', 'STATUS_FIELD': 'F'}, sh=gh.sh,
                    enqueue=lambda argv, by='': None, cascade=lambda: 'queued',
                    give=lambda n, text: (True, 'sent'), wake_post=lambda payload: None)
    return ex


def move(frm, to, b, who=W.MICHAL, at=MOVED):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': b.id, 'updated_at': at},
            'changes': {'field_value': {'field_node_id': b.status_field, 'from': {'id': b.option[frm]},
                                        'to': {'id': b.option[to]}}}}


def has_label(gh, key):
    return any(l.lower() == HR for l in gh.labels[key])


MINBOT = 'tangentcode-minbot[bot]'


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('who', [W.MICHAL, MINBOT, 'tangentcode-swarm'])
def test_a_move_from_human_review_removes_the_label_from_the_pr_and_its_closing_issues(repo, who):
    """tangentswarm #487 (platform #762): the sender does not matter; minbot's move counts."""
    from tangentswarm import readywake
    gh = GitHub(repo)
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo), who=who), ex=ex)
    assert ex.errors == []
    assert not any(has_label(gh, k) for k in gh.labels)
    assert gh.labels[(repo, 541)] == {'bug'} and gh.labels[(repo, 10)] == {'docs'}
    assert f'repos/{repo}/issues/10/labels/{HR}' not in gh.deletes  # no label there: no removal
    assert (f"{repo}#541: approved: the {HR} label is removed from "
            f"{repo}#541, {repo}#472, tangentcode/other#9") in ex.done
    assert readymerge.approved_head(repo, 541) == HEAD
    assert readywake.CALLS == [[str(board.for_repo(repo).number), repo, '541', HEAD]]


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('frm,who', [(board.STAGING, W.MICHAL), (board.STAGING, 'tangentcode-swarm'),
                                     (board.STAGING, MINBOT), (board.AUTO_REVIEW, W.MICHAL),
                                     (board.AUTO_REVIEW, MINBOT)])
def test_a_move_into_ready_not_from_human_review_removes_nothing(repo, frm, who):
    gh = GitHub(repo)
    ex = executor(gh)
    W.handle('projects_v2_item', move(frm, board.READY, board.for_repo(repo), who=who), ex=ex)
    assert gh.deletes == [] and has_label(gh, (repo, 541)) and has_label(gh, (repo, 472))
    assert not any('label is removed' in d for d in ex.done)


@pytest.mark.parametrize('repo', REPOS)
def test_a_pr_whose_label_is_gone_routes_staging_to_ready_after_a_new_head(repo):
    gh = GitHub(repo)
    card = {'number': 541, 'repo': repo, 'route_complete': False}
    assert boards.review_route(gh.gql, card) == board.HUMAN_REVIEW
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=executor(gh))
    # a new head: his approval at the old head no longer counts, and the route reads the labels again
    assert readymerge.approved_head(repo, 541) == HEAD
    assert boards.review_route(gh.gql, dict(card, head='d' * 40)) == board.READY


@pytest.mark.parametrize('repo', REPOS)
def test_a_failed_removal_records_no_success_and_still_wakes_the_owner_bot(repo):
    from tangentswarm import readywake
    gh = GitHub(repo)
    gh.fail = {(repo, 472)}
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert has_label(gh, (repo, 472)) and not has_label(gh, (repo, 541))
    assert ex.errors == [f"{repo}#541: the {HR} label is still on {repo}#472"]
    assert (f"{repo}#541: approved: the {HR} label is removed from "
            f"{repo}#541, tangentcode/other#9") in ex.done
    assert readywake.CALLS == [[str(board.for_repo(repo).number), repo, '541', HEAD]]


@pytest.mark.parametrize('repo', REPOS)
def test_a_duplicate_delivery_or_a_label_gone_meanwhile_is_no_error(repo):
    gh = GitHub(repo)
    for _ in range(2):
        ex = executor(gh)
        W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
        assert ex.errors == []
    assert len(gh.deletes) == 3 and not any(has_label(gh, k) for k in gh.labels)
    # the label went between the read and the removal (a 404): it counts as removed
    gh = GitHub(repo)
    real = gh.sh
    gh.sh = lambda argv: (gh.labels.__setitem__((repo, 472), set()), real(argv))[1] \
        if argv[-1].endswith(f'/issues/472/labels/{HR}') else real(argv)
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert ex.errors == [] and any(f'{repo}#472' in d and 'label is removed' in d for d in ex.done)


def test_a_rate_limit_holds_the_action_for_replay_and_removes_nothing():
    from tangentswarm import readywake
    gh = GitHub(W.REPO)
    gh.limit_reads = True
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.DEFAULT), ex=ex)
    assert ex.limited is not None and gh.deletes == [] and readywake.CALLS == []
    assert has_label(gh, (W.REPO, 541))


def test_a_dry_run_removes_nothing():
    gh = GitHub(W.REPO)
    ex = executor(gh)
    ex.dry = True
    ex.run(W.Action('ready', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number, approved=True)))
    assert gh.deletes == []


# -- Codex on PR #473: a late, replayed or duplicate approval ---------------------------------

@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('col,status_at,why', [
    (board.IN_PROGRESS, '2026-12-09T15:31:00Z', 'the card is in In Progress now, not in Ready'),
    (board.HUMAN_REVIEW, '2026-12-09T15:31:00Z', 'the card is in Human Review now, not in Ready'),
    (board.READY, '2026-12-09T15:40:00Z', 'the card moved again at 2026-12-09T15:40:00Z'),
])
def test_an_approval_that_a_later_move_superseded_removes_nothing(repo, col, status_at, why):
    from tangentswarm import readywake
    gh = GitHub(repo)
    gh.col, gh.status_at = col, status_at  # he moved it on after the move that this delivery reports
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert gh.deletes == [] and has_label(gh, (repo, 541)) and has_label(gh, (repo, 472))
    assert ex.errors == [] and any(why in d and 'label is not removed' in d for d in ex.done)
    assert readywake.CALLS == [[str(board.for_repo(repo).number), repo, '541', HEAD]]


@pytest.mark.parametrize('repo', REPOS)
def test_the_status_time_of_the_same_move_is_no_new_move(repo):
    gh = GitHub(repo)
    gh.status_at = '2026-12-09T15:30:02Z'  # the Status value's updatedAt of this same move
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert ex.errors == [] and not has_label(gh, (repo, 541))


@pytest.mark.parametrize('repo', REPOS)
def test_a_label_put_back_after_his_move_is_kept(repo):
    gh = GitHub(repo)
    gh.labeled_at[(repo, 472)] = '2026-12-09T15:35:00Z'
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert has_label(gh, (repo, 472)) and not has_label(gh, (repo, 541))
    assert f'repos/{repo}/issues/472/labels/{HR}' not in gh.deletes and ex.errors == []
    assert f"{repo}#541: the {HR} label was added again after the move: kept on {repo}#472" in ex.done


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('err', [subprocess.TimeoutExpired(['gh'], 30),
                                 gqlmeter.RateLimited('API rate limit exceeded', reset=1),
                                 RuntimeError('gh: HTTP 502: Bad Gateway')])  # tangentswarm #751
def test_a_transient_or_rate_limited_removal_is_held_and_the_replay_removes_it(repo, err):
    from tangentswarm import readywake
    gh = GitHub(repo)
    gh.fail = {(repo, 472): err}
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert has_label(gh, (repo, 472)) and ex.held is not None and readywake.CALLS == []
    assert not any('still on' in e for e in ex.errors)
    ex = executor(gh)  # the replay of the held delivery
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex,
             replayed=True)
    assert not any(has_label(gh, k) for k in gh.labels) and ex.errors == []
    assert readywake.CALLS == [[str(board.for_repo(repo).number), repo, '541', HEAD]]
