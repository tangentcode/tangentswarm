"""tangentswarm #472: Michal's own move from Human Review to Ready removes the human-review
label from the PR and from every issue it closes, so a later head routes to Ready."""
import pytest

from tangentswarm import board, boards, gqlmeter, readymerge, webhook as W

HR = board.HUMAN_REVIEW_LABEL
P6 = ('tangentcode/tangentswarm', 'tangentcode/methodology')
REPOS = (W.REPO,) + P6
HEAD = 'c' * 40


class GitHub:
    """Fake labels of PR 541 of repo and the issues it closes (one in its own repo, one in
    another repo, one with no label). DELETE of a label takes it off."""

    def __init__(self, repo, other='tangentcode/other'):
        self.repo, self.deletes, self.fail, self.limit_reads = repo, [], set(), False
        self.labels = {(repo, 541): {HR, 'bug'}, (repo, 472): {HR}, (other, 9): {'Human-Review'},
                       (repo, 10): {'docs'}}
        self.closes = [(repo, 472), (other, 9), (repo, 10)]

    def gql(self, q, **v):
        if 'node(id:' in q:
            return {'node': {'__typename': 'PullRequest', 'number': 541, 'headRefOid': HEAD,
                             'repository': {'nameWithOwner': self.repo}}}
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
                raise RuntimeError('HTTP 500')
            if not {l for l in self.labels[key] if l.lower() == parts[6]}:
                raise RuntimeError('HTTP 404: Label does not exist')
            self.labels[key] = {l for l in self.labels[key] if l.lower() != parts[6]}
        return '{}'


def executor(gh):
    ex = W.Executor(g={'gql': gh.gql, 'project_id': lambda: 'P', 'STATUS_FIELD': 'F'}, sh=gh.sh,
                    enqueue=lambda argv, by='': None, cascade=lambda: 'queued',
                    give=lambda n, text: (True, 'sent'), wake_post=lambda payload: None)
    return ex


def move(frm, to, b, who=W.MICHAL):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'PR_x', 'project_node_id': b.id},
            'changes': {'field_value': {'field_node_id': b.status_field, 'from': {'id': b.option[frm]},
                                        'to': {'id': b.option[to]}}}}


def has_label(gh, key):
    return any(l.lower() == HR for l in gh.labels[key])


@pytest.mark.parametrize('repo', REPOS)
def test_michals_move_removes_the_label_from_the_pr_and_its_closing_issues(repo):
    from tangentswarm import readywake
    gh = GitHub(repo)
    ex = executor(gh)
    W.handle('projects_v2_item', move(board.HUMAN_REVIEW, board.READY, board.for_repo(repo)), ex=ex)
    assert ex.errors == []
    assert not any(has_label(gh, k) for k in gh.labels)
    assert gh.labels[(repo, 541)] == {'bug'} and gh.labels[(repo, 10)] == {'docs'}
    assert f'repos/{repo}/issues/10/labels/{HR}' not in gh.deletes  # no label there: no removal
    assert (f"{repo}#541: Michal approved it: the {HR} label is removed from "
            f"{repo}#541, {repo}#472, tangentcode/other#9") in ex.done
    assert readymerge.approved_head(repo, 541) == HEAD
    assert readywake.CALLS == [[str(board.for_repo(repo).number), repo, '541', HEAD]]


@pytest.mark.parametrize('repo', REPOS)
@pytest.mark.parametrize('frm,who', [(board.HUMAN_REVIEW, 'tangentcode-swarm'), (board.STAGING, W.MICHAL),
                                     (board.STAGING, 'tangentcode-swarm'), (board.AUTO_REVIEW, W.MICHAL)])
def test_a_move_into_ready_that_is_not_michals_approval_removes_nothing(repo, frm, who):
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
    assert (f"{repo}#541: Michal approved it: the {HR} label is removed from "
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
