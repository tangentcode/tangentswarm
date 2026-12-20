"""tangentswarm #787: the fast-track, blocked and slow-track labels end at Done. A merged PR and
an issue closed as completed lose them; an open item, a closed unmerged PR and an issue closed
as not planned keep them. Every GitHub read and write is a fake: no network."""
import pytest

from tangentswarm import board, colsweep, donelabels, gqlmeter, webhook as W

from test_webhook import MICHAL, Fake, closed_ex, issue_closed, p6

TS = 'tangentcode/tangentswarm'
DONE_SET = ['fast-track', 'blocked', 'slow-track']


class Hub:
    """GitHub in memory for donelabels: items by (repo, n), each {kind, state, reason, merged,
    labels}. gql answers ISSUE_Q and PR_Q; sh does the REST DELETE of a label."""

    def __init__(self, **items):
        self.items = {}
        self.deletes, self.reads = [], []
        self.fail = {}  # label name -> exception the DELETE raises (the label stays on)
        self.before_delete = None  # a hook: change the item between the read and the removal

    def add(self, repo, n, kind='issue', state='CLOSED', reason='COMPLETED', merged=False, labels=()):
        self.items[(repo, n)] = dict(kind=kind, state=state, reason=reason, merged=merged, labels=list(labels))

    def gql(self, q, **v):
        if q not in (donelabels.ISSUE_Q, donelabels.PR_Q):
            return None
        key = (f"{v['owner']}/{v['name']}", v['n'])
        self.reads.append(key)
        it = self.items.get(key)
        kind = donelabels.PR if q == donelabels.PR_Q else donelabels.ISSUE
        if not it or it['kind'] != kind:
            return {'repository': {'pullRequest' if kind == donelabels.PR else 'issue': None}}
        node = {'state': it['state'], 'labels': {'nodes': [{'name': x} for x in it['labels']]}}
        node.update({'merged': it['merged']} if kind == donelabels.PR else {'stateReason': it['reason']})
        return {'repository': {'pullRequest' if kind == donelabels.PR else 'issue': node}}

    def sh(self, argv):
        assert argv[:4] == ['gh', 'api', '-X', 'DELETE'], argv
        path = argv[4]
        repo, n, label = path.split('/issues/')[0][len('repos/'):], int(path.split('/')[4]), path.split('/labels/')[1]
        from urllib.parse import unquote
        label = unquote(label)
        self.deletes.append((repo, n, label))
        if self.before_delete:
            self.before_delete(self)
        if label in self.fail:
            raise self.fail[label]
        it = self.items[(repo, n)]
        if label not in it['labels']:
            raise RuntimeError('gh api: HTTP 404: Label does not exist')
        it['labels'].remove(label)
        return ''


# -- the label names ------------------------------------------------------------------------

@pytest.mark.parametrize('name', ['fast-track', 'Fast-Track', 'fast track', 'fast_track', 'fasttrack',
                                  ' FAST-TRACK ', 'blocked', 'Blocked', 'slow-track', 'slow track', 'SlowTrack'])
def test_each_spelling_of_the_three_labels_ends_at_done(name):
    assert donelabels.done_labels([name]) == [name]


@pytest.mark.parametrize('name', ['high-priority', 'human-review', 'blocked-by-ci', 'unblocked', 'fast-tracked',
                                  'track', '', None])
def test_other_labels_stay(name):
    assert donelabels.done_labels([name]) == []


# -- donelabels.drop ------------------------------------------------------------------------

@pytest.mark.parametrize('kind, state, reason, merged', [
    ('pr', 'MERGED', None, True),
    ('issue', 'CLOSED', 'COMPLETED', False),
    ('issue', 'CLOSED', None, False),  # no reason: GitHub's default close is completed
])
def test_a_done_item_loses_the_three_labels_and_keeps_the_rest(kind, state, reason, merged):
    hub = Hub()
    hub.add(TS, 5, kind, state, reason, merged, labels=['bug'] + DONE_SET + ['human-review'])
    removed, why = donelabels.drop(hub.gql, hub.sh, TS, 5, kind)
    assert removed == DONE_SET and why == ''
    assert hub.items[(TS, 5)]['labels'] == ['bug', 'human-review']


@pytest.mark.parametrize('kind, state, reason, merged', [
    ('pr', 'OPEN', None, False),
    ('pr', 'CLOSED', None, False),  # closed, not merged: canceled
    ('issue', 'OPEN', None, False),
    ('issue', 'CLOSED', 'NOT_PLANNED', False),
    ('issue', 'CLOSED', 'DUPLICATE', False),
])
def test_an_open_or_canceled_item_keeps_its_labels(kind, state, reason, merged):
    hub = Hub()
    hub.add(TS, 5, kind, state, reason, merged, labels=DONE_SET)
    removed, why = donelabels.drop(hub.gql, hub.sh, TS, 5, kind)
    assert removed == [] and 'labels kept' in why
    assert hub.deletes == [] and hub.items[(TS, 5)]['labels'] == DONE_SET


def test_a_label_with_a_space_is_url_quoted():
    hub = Hub()
    hub.add(TS, 5, labels=['fast track'])
    assert donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')[0] == ['fast track']
    assert hub.items[(TS, 5)]['labels'] == []


def test_a_second_call_removes_nothing_and_writes_nothing():
    """Edge case 2/4 (a repeated event, two callers): the second run finds no label."""
    hub = Hub()
    hub.add(TS, 5, labels=DONE_SET)
    donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')
    n = len(hub.deletes)
    assert donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue') == ([], '')
    assert len(hub.deletes) == n


def test_a_label_another_caller_removed_meanwhile_is_a_404_and_counts_as_gone():
    """Edge case 4: two callers race; the 404 is fine, the read after the removal decides."""
    hub = Hub()
    hub.add(TS, 5, labels=['fast-track'])
    hub.before_delete = lambda h: h.items[(TS, 5)]['labels'].clear()
    assert donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')[0] == ['fast-track']


def test_a_failed_removal_raises_and_a_later_call_tries_again():
    """Edge case 1: a removal that did not take raises (nothing recorded as done), and the
    next call removes the label."""
    hub = Hub()
    hub.add(TS, 5, labels=['fast-track', 'slow-track'])
    hub.fail['slow-track'] = gqlmeter.RateLimited('API rate limit exceeded')
    with pytest.raises(gqlmeter.RateLimited):
        donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')
    assert hub.items[(TS, 5)]['labels'] == ['slow-track']
    hub.fail.clear()
    assert donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')[0] == ['slow-track']


def test_an_item_reopened_since_the_event_keeps_its_labels():
    """Edge case 2: the event said closed; the read now says open: nothing goes."""
    hub = Hub()
    hub.add(TS, 5, state='OPEN', reason=None, labels=DONE_SET)
    assert donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')[0] == []
    assert hub.deletes == []


def test_the_same_number_in_two_repos_does_not_collide():
    hub = Hub()
    hub.add(TS, 5, labels=['blocked'])
    hub.add('tangentcode/methodology', 5, state='OPEN', reason=None, labels=['blocked'])
    donelabels.drop(hub.gql, hub.sh, TS, 5, 'issue')
    donelabels.drop(hub.gql, hub.sh, 'tangentcode/methodology', 5, 'issue')
    assert hub.items[(TS, 5)]['labels'] == []
    assert hub.items[('tangentcode/methodology', 5)]['labels'] == ['blocked']


# -- the webhook: the move into Done --------------------------------------------------------

def _move(frm, to, who=MICHAL, node='NODE_x', b=None):
    b = b or board.DEFAULT
    return {'action': 'edited', 'sender': who,
            'projects_v2_item': {'content_node_id': node, 'project_node_id': b.id},
            'changes': {'field_value': {'field_node_id': b.status_field, 'from': {'id': b.option[frm]},
                                        'to': {'id': b.option[to]}}}}


@pytest.mark.parametrize('who', [MICHAL, {'login': 'tangentswarm-bot[bot]'}])
@pytest.mark.parametrize('frm', [board.HUMAN_REVIEW, board.ACTIVE, board.READY, board.CANCELED])
def test_any_move_into_done_by_anyone_is_a_done_labels_action(frm, who):
    acts = W.classify('projects_v2_item', _move(frm, board.DONE, who=who))
    dl = [a for a in acts if a.kind == 'done_labels']
    assert len(dl) == 1 and dl[0].args == {'node': 'NODE_x', 'board': board.DEFAULT.number}


@pytest.mark.parametrize('b', board.BOARDS, ids=lambda b: f'project{b.number}')
def test_a_move_into_done_is_a_done_labels_action_on_every_board(b):
    frm = next(c for c in (board.HUMAN_REVIEW, board.ACTIVE, board.BACKLOG) if b.option.get(c))
    if not b.option.get(board.DONE):
        pytest.skip(f'Project {b.number} has no Done column')
    acts = W.classify('projects_v2_item', _move(frm, board.DONE, b=b))
    assert [a.args for a in acts if a.kind == 'done_labels'] == [{'node': 'NODE_x', 'board': b.number}]


@pytest.mark.parametrize('frm, to', [(board.DONE, board.ACTIVE), (board.READY, board.CANCELED),
                                     (board.HUMAN_REVIEW, board.READY)])
def test_a_move_to_another_column_is_no_done_labels_action(frm, to):
    assert not any(a.kind == 'done_labels' for a in W.classify('projects_v2_item', _move(frm, to)))


def _node_ex(hub, kind, n=541, repo=W.REPO):
    ex = W.Executor(g={'gql': None}, sh=hub.sh)
    typename = 'PullRequest' if kind == 'pr' else 'Issue'

    def gql(q, **v):
        if 'node(id:$id)' in q:
            return {'node': {'__typename': typename, 'number': n, 'repository': {'nameWithOwner': repo}}}
        return hub.gql(q, **v)
    ex._g['gql'] = gql
    return ex


@pytest.mark.parametrize('kind', ['pr', 'issue'])
def test_a_done_item_moved_into_done_loses_its_labels(kind):
    hub = Hub()
    hub.add(W.REPO, 541, kind, 'MERGED' if kind == 'pr' else 'CLOSED', merged=kind == 'pr', labels=DONE_SET)
    ex = _node_ex(hub, kind)
    for a in W.classify('projects_v2_item', _move(board.HUMAN_REVIEW, board.DONE)):
        if a.kind == 'done_labels':
            ex.run(a)
    assert hub.items[(W.REPO, 541)]['labels'] == [] and ex.errors == []
    assert any('fast-track, blocked, slow-track removed' in d for d in ex.done)


@pytest.mark.parametrize('kind, state, reason', [('pr', 'OPEN', None), ('issue', 'OPEN', None),
                                                 ('issue', 'CLOSED', 'NOT_PLANNED'), ('pr', 'CLOSED', None)])
def test_an_open_or_canceled_item_moved_into_done_by_hand_keeps_its_labels(kind, state, reason):
    hub = Hub()
    hub.add(W.REPO, 541, kind, state, reason, labels=DONE_SET)
    ex = _node_ex(hub, kind)
    ex.run(W.Action('done_labels', 0, 'x', {'node': 'N', 'board': board.DEFAULT.number}))
    assert hub.deletes == [] and hub.items[(W.REPO, 541)]['labels'] == DONE_SET and ex.errors == []


def test_a_rate_limited_removal_holds_the_delivery_for_the_replay():
    """Edge case 1: the rate limit is raised; the replay removes the label."""
    hub = Hub()
    hub.add(W.REPO, 541, labels=['fast-track'])
    hub.fail['fast-track'] = gqlmeter.RateLimited('API rate limit exceeded')
    ex = _node_ex(hub, 'issue')
    ex.run(W.Action('done_labels', 0, 'x', {'node': 'N', 'board': board.DEFAULT.number}))
    assert ex.limited is not None and hub.items[(W.REPO, 541)]['labels'] == ['fast-track']
    hub.fail.clear()
    ex2 = _node_ex(hub, 'issue')
    ex2.run(W.Action('done_labels', 0, 'x', {'node': 'N', 'board': board.DEFAULT.number}))
    assert hub.items[(W.REPO, 541)]['labels'] == []


def test_another_failure_is_an_error_line_and_the_label_stays():
    hub = Hub()
    hub.add(W.REPO, 541, labels=['blocked'])
    hub.fail['blocked'] = RuntimeError('gh api: HTTP 422: Validation Failed')  # not transient: no replay
    ex = _node_ex(hub, 'issue')
    ex.run(W.Action('done_labels', 0, 'x', {'node': 'N', 'board': board.DEFAULT.number}))
    assert any('Done labels were not removed' in e for e in ex.errors)
    assert hub.items[(W.REPO, 541)]['labels'] == ['blocked']


# -- the webhook: the issue close -----------------------------------------------------------

def _closed_hub_ex(col, b, monkeypatch, reason, labels=DONE_SET, state='CLOSED'):
    ex, calls = closed_ex(col, b, monkeypatch, state=state, reason=reason.upper())
    hub = Hub()
    hub.add(TS, 122, 'issue', state, reason.upper(), labels=labels)
    card_gql = ex.g['gql']
    ex.g['gql'] = lambda q, **v: hub.gql(q, **v) if q in (donelabels.ISSUE_Q, donelabels.PR_Q) else card_gql(q, **v)
    ex.sh = lambda argv: hub.sh(argv) if argv[:4] == ['gh', 'api', '-X', 'DELETE'] else calls.append(argv) or ''
    return ex, calls, hub


@pytest.mark.parametrize('col', [board.ACTIVE, board.DONE, None])
def test_an_issue_closed_as_completed_loses_the_labels_wherever_its_card_is(col, monkeypatch):
    b = p6()
    ex, calls, hub = _closed_hub_ex(col, b, monkeypatch, 'completed')
    for a in W.classify('issues', issue_closed(reason='completed')):
        ex.run(a)
    assert hub.items[(TS, 122)]['labels'] == [] and ex.errors == []


@pytest.mark.parametrize('reason', ['not_planned', 'duplicate'])
def test_an_issue_closed_as_not_planned_keeps_the_labels(reason, monkeypatch):
    ex, calls, hub = _closed_hub_ex(board.ACTIVE, p6(), monkeypatch, reason)
    for a in W.classify('issues', issue_closed(reason=reason)):
        ex.run(a)
    assert hub.deletes == [] and hub.items[(TS, 122)]['labels'] == DONE_SET


def test_a_late_close_event_of_a_reopened_issue_keeps_the_labels(monkeypatch):
    """Edge case 2: the issue is open again when the close event is handled."""
    ex, calls, hub = _closed_hub_ex(board.ACTIVE, p6(), monkeypatch, 'completed', state='OPEN')
    ex.g['gql'] = (lambda inner: lambda q, **v: (
        {'repository': {'s': {'state': 'OPEN'}}} if 's: issueOrPullRequest' in q else inner(q, **v)))(ex.g['gql'])
    for a in W.classify('issues', issue_closed(reason='completed')):
        ex.run(a)
    assert hub.deletes == [] and hub.items[(TS, 122)]['labels'] == DONE_SET


# -- the webhook: the merge -----------------------------------------------------------------

def test_a_merge_removes_the_labels_from_the_pr_and_the_issues_it_closes():
    hub = Hub()
    hub.add(W.REPO, 540, 'pr', 'MERGED', merged=True, labels=['fast-track', 'bug'])
    hub.add(W.REPO, 418, 'issue', 'CLOSED', 'COMPLETED', labels=['slow-track', 'blocked'])
    ex = Fake(col=board.HUMAN_REVIEW, full={'closingIssuesReferences': {'nodes': [
        {'number': 418, 'repository': {'nameWithOwner': W.REPO}}]}})
    fake_gql = ex._g['gql']
    ex._g['gql'] = lambda q, **v: hub.gql(q, **v) if q in (donelabels.ISSUE_Q, donelabels.PR_Q) else fake_gql(q, **v)
    plain = ex.sh
    ex.sh = lambda argv: hub.sh(argv) if argv[:4] == ['gh', 'api', '-X', 'DELETE'] else plain(argv)
    ex.run(W.Action('merged', 540))
    assert hub.items[(W.REPO, 540)]['labels'] == ['bug']
    assert hub.items[(W.REPO, 418)]['labels'] == []


def test_a_failed_label_removal_never_stops_the_merge_handling():
    hub = Hub()
    hub.add(W.REPO, 540, 'pr', 'MERGED', merged=True, labels=['fast-track'])
    hub.fail['fast-track'] = RuntimeError('gh api: HTTP 500')
    ex = Fake(col=board.HUMAN_REVIEW, full={'closingIssuesReferences': {'nodes': []}})
    fake_gql = ex._g['gql']
    ex._g['gql'] = lambda q, **v: hub.gql(q, **v) if q in (donelabels.ISSUE_Q, donelabels.PR_Q) else fake_gql(q, **v)
    plain = ex.sh
    ex.sh = lambda argv: hub.sh(argv) if argv[:4] == ['gh', 'api', '-X', 'DELETE'] else plain(argv)
    ex.run(W.Action('merged', 540))
    assert ex.cascades == [1] and any('#540 merged: cascade' in d for d in ex.done)
    assert any('Done labels were not removed' in e for e in ex.errors)


# -- the column sweep: an event that was lost -----------------------------------------------

B6 = board.Board(6, 'P6', 'SF', {c: f'opt-{c}' for c in board.COLUMNS}, [TS], False)


def _card(kind, col, state, reason=None, merged=False, labels=()):
    return dict(board=6, item='IT', repo=TS, n=9, kind=kind, col=col, state=state, reason=reason,
                merged=merged, draft=False, base='main', main='main', url='', prs=[], prs_partial=False,
                labels=set(labels))


@pytest.mark.parametrize('card, due', [
    (_card('pr', board.DONE, 'MERGED', merged=True, labels=DONE_SET + ['bug']), sorted(DONE_SET)),
    (_card('issue', board.DONE, 'CLOSED', 'COMPLETED', labels=['fast track']), ['fast track']),
    (_card('issue', board.DONE, 'CLOSED', None, labels=['blocked']), ['blocked']),
    (_card('issue', board.DONE, 'CLOSED', 'NOT_PLANNED', labels=DONE_SET), []),
    (_card('issue', board.DONE, 'OPEN', labels=DONE_SET), []),
    (_card('pr', board.DONE, 'CLOSED', labels=DONE_SET), []),
    (_card('pr', board.DONE, 'OPEN', labels=DONE_SET), []),
    (_card('issue', board.ACTIVE, 'CLOSED', 'COMPLETED', labels=DONE_SET), []),  # not in Done yet
    (_card('issue', board.DONE, 'CLOSED', 'COMPLETED', labels=['bug']), []),
])
def test_the_sweep_names_the_labels_due(card, due):
    assert colsweep.done_labels_due(card) == due


def _item(kind, n, col, state, labels, reason=None, merged=False):
    content = {'__typename': 'PullRequest' if kind == 'pr' else 'Issue', 'number': n, 'state': state,
               'url': '', 'repository': {'nameWithOwner': TS}, 'labels': {'nodes': [{'name': x} for x in labels]}}
    if kind == 'pr':
        content.update(merged=merged, isDraft=False, baseRefName='main')
    else:
        content.update(stateReason=reason, closedByPullRequestsReferences={'pageInfo': {'hasNextPage': False},
                                                                          'nodes': []})
    return {'id': f'IT{n}', 'fieldValueByName': {'name': col, 'optionId': B6.option[col]}, 'content': content}


def _sweep(nodes, hub, apply=True, records=None):
    def gql(q, **v):
        if q in (donelabels.ISSUE_Q, donelabels.PR_Q):
            return hub.gql(q, **v)
        return {'organization': {'projectV2': {'items': {'nodes': nodes,
                                                         'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}
    return colsweep.run(gql, apply=apply, boards=[B6], held=lambda c: False, move=lambda *a: None,
                        close=lambda *a: None, record=lambda text, c: (records if records is not None else []).append(text),
                        sh=hub.sh, lock=None)


def test_the_sweep_removes_the_labels_a_lost_event_left_and_only_those(tmp_path, monkeypatch):
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'alerts.json')
    hub = Hub()
    hub.add(TS, 1, 'pr', 'MERGED', merged=True, labels=['fast-track', 'bug'])
    hub.add(TS, 2, 'issue', 'CLOSED', 'COMPLETED', labels=['slow-track'])
    hub.add(TS, 3, 'issue', 'CLOSED', 'NOT_PLANNED', labels=['blocked'])
    hub.add(TS, 4, 'issue', 'OPEN', None, labels=['fast-track'])
    nodes = [_item('pr', 1, board.DONE, 'MERGED', ['fast-track', 'bug'], merged=True),
             _item('issue', 2, board.DONE, 'CLOSED', ['slow-track'], reason='COMPLETED'),
             _item('issue', 3, board.CANCELED, 'CLOSED', ['blocked'], reason='NOT_PLANNED'),
             _item('issue', 4, board.ACTIVE, 'OPEN', ['fast-track'])]
    records = []
    lines = _sweep(nodes, hub, records=records)
    assert hub.items[(TS, 1)]['labels'] == ['bug'] and hub.items[(TS, 2)]['labels'] == []
    assert hub.items[(TS, 3)]['labels'] == ['blocked'] and hub.items[(TS, 4)]['labels'] == ['fast-track']
    assert sum('(done-labels): it is done' in ln for ln in lines) == 2 and len(records) == 2


def test_the_sweep_dry_run_writes_nothing(tmp_path, monkeypatch):
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'alerts.json')
    hub = Hub()
    hub.add(TS, 1, 'pr', 'MERGED', merged=True, labels=['fast-track'])
    lines = _sweep([_item('pr', 1, board.DONE, 'MERGED', ['fast-track'], merged=True)], hub, apply=False)
    assert hub.deletes == [] and any('would remove fast-track' in ln for ln in lines)


def test_the_sweep_reads_again_and_skips_an_item_reopened_since_the_board_read(tmp_path, monkeypatch):
    """Edge case 2: the board read says closed in Done; the item was reopened since."""
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'alerts.json')
    hub = Hub()
    hub.add(TS, 2, 'issue', 'OPEN', None, labels=['fast-track'])
    records = []
    lines = _sweep([_item('issue', 2, board.DONE, 'CLOSED', ['fast-track'], reason='COMPLETED')], hub,
                   records=records)
    assert hub.deletes == [] and records == []
    assert any('nothing removed' in ln for ln in lines)


def test_a_failed_sweep_removal_records_nothing_and_the_next_pass_tries_again(tmp_path, monkeypatch):
    """Edge case 1: no success recorded on a failure; the next pass removes it."""
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'alerts.json')
    hub = Hub()
    hub.add(TS, 2, 'issue', 'CLOSED', 'COMPLETED', labels=['fast-track'])
    hub.fail['fast-track'] = RuntimeError('gh api: HTTP 500')
    nodes = [_item('issue', 2, board.DONE, 'CLOSED', ['fast-track'], reason='COMPLETED')]
    records = []
    lines = _sweep(nodes, hub, records=records)
    assert records == [] and any('failed' in ln for ln in lines)
    hub.fail.clear()
    _sweep(nodes, hub, records=records)
    assert hub.items[(TS, 2)]['labels'] == [] and len(records) == 1
