"""tangentswarm #898: a blocked issue or PR never sits in Backlog. The `blocked` label, a move into
Backlog by anyone and the sweep each move it to Blocked; an item that is not blocked stays.
Every GitHub call is a fake: no network."""
import threading

import pytest

from tangentswarm import blocked as B, blockers, board, webhook as W
from pairwise import pairs
from test_blocked import Hub as BaseHub, Waker
from test_blocked_follow_matrix import PTW, TS, Mover, follows

BOT = 'tangentcode-minbot[bot]'
OTHER_COLS = [c for c in board.COLUMNS if c != board.BACKLOG]


class Hub(BaseHub):
    """The fake GitHub, with the sweep's read of every open card of a board (BACKLOG_Q)."""
    board_fail = ()

    def gql(self, query, **v):
        if query != B.BACKLOG_Q:
            return super().gql(query, **v)
        if v['n'] in self.board_fail:
            raise RuntimeError('board boom')
        rows = []
        for (r, n), it in self.items.items():
            b = board.for_repo(r)
            if it['state'] == 'OPEN' and b and (b.owner, b.number) == (v['org'], v['n']):
                links = [x for x in self.deps.get((r, n), []) if self.items[x]['state'] == 'OPEN']
                rows.append({'fieldValueByName': {'name': it['col']} if it['col'] else None, 'content': {
                    '__typename': it['kind'], 'number': n, 'state': 'OPEN', 'repository': {'nameWithOwner': r},
                    'labels': {'nodes': [{'name': x} for x in it['labels']]},
                    'issueDependenciesSummary': {'blockedBy': len(links)}}})
        at = int(v.get('c') or 0)  # one card a page: every page is read
        return {'organization': {'projectV2': {'items': {'nodes': rows[at:at + 1], 'pageInfo': {
            'hasNextPage': at + 1 < len(rows), 'endCursor': str(at + 1)}}}}}


def world(repo=TS, kind='Issue', labels=(), col=board.BACKLOG):
    """Item 50 in col; 203 is open and 204 is closed; PR 50 closes issue 40."""
    h = Hub().add(repo, 203, kind='Issue', col=board.ACTIVE).add(repo, 204, kind='Issue', state='CLOSED', col=board.DONE)
    if kind == 'PullRequest':
        h.add(repo, 40, kind='Issue', col=board.ACTIVE)
    return h.add(repo, 50, kind=kind, labels=labels, col=col, closes=[(repo, 40)] if kind == 'PullRequest' else [])


def hold(h, repo=TS, n=50, m=None, wake=None):
    m = m or Mover(h)
    return B.hold_backlog(repo, n, gql=h.gql, sh=h.sh, wake=wake or Waker(h), move=m), m


@pytest.fixture
def sweep(monkeypatch):
    def run(h, repos=(PTW, TS), fail=0):
        m = Mover(h, fail)
        monkeypatch.setattr(B, '_move', m)
        return B.sweep(gql=h.gql, sh=h.sh, repos=list(repos), wake=Waker(h)), m
    return run


# -- the matrix: board, what blocks the issue, the column --------------------------------------

# (label, native blocker, blocked?)
WHY = [((), None, False), ((), 204, False), (('blocked',), None, True), (('Blocked',), None, True),
       ((), 203, True), (('blocked',), 203, True)]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('labels,by,want', WHY)
def test_a_blocked_issue_in_backlog_goes_to_blocked_and_another_stays(repo, labels, by, want):
    h = world(repo, labels=labels)
    if by:
        h.block((repo, 50), (repo, by))
    r, m = hold(h, repo)
    it = h.items[(repo, 50)]
    if want:
        assert r['state'] == 'blocked' and it['col'] == board.BLOCKED and B.is_blocked(it['labels'])
        assert m.calls == [(repo, 50, 'issue', board.BLOCKED, board.BACKLOG)] and len(it['labels']) == 1
    else:
        assert r['state'] == 'skip' and it['col'] == board.BACKLOG and it['labels'] == [] and m.calls == h.calls == []
    n = len(h.calls)  # class 5: the same event again
    assert hold(h, repo, m=m)[0]['state'] == 'skip' and len(h.calls) == n and len(m.calls) == int(want)


@pytest.mark.parametrize('kind', ['Issue', 'PullRequest'])
@pytest.mark.parametrize('col', OTHER_COLS + [None])
def test_a_blocked_item_in_any_other_column_is_left_alone(kind, col):
    h = world(kind=kind, col=col, labels=['blocked']).block((TS, 50), (TS, 203))
    r, m = hold(h)
    assert r['state'] == 'skip' and m.calls == h.calls == []


def test_a_closed_item_is_left_alone():
    h = world(labels=['blocked'])
    h.items[(TS, 50)]['state'] = 'CLOSED'
    assert hold(h)[0]['state'] == 'skip' and h.calls == []


# -- a PR in Backlog ---------------------------------------------------------------------------

@pytest.mark.parametrize('how', ['label', 'issue label', 'issue link', 'own link', 'none'])
def test_a_blocked_pr_in_backlog_goes_to_blocked_with_its_hold(how):
    h = world(kind='PullRequest', labels=['blocked'] if how == 'label' else ())
    if how == 'issue label':
        h.items[(TS, 40)]['labels'].append('blocked')
    if how.endswith('link'):
        h.block((TS, 40 if how == 'issue link' else 50), (TS, 203))
    r, m = hold(h)
    pr, issue = h.items[(TS, 50)], h.items[(TS, 40)]
    if how == 'none':
        assert r['state'] == 'skip' and pr['col'] == board.BACKLOG and m.calls == h.calls == []
        return
    assert r['state'] == 'blocked' and m.calls == [(TS, 50, 'pr', board.BLOCKED, board.BACKLOG)]
    assert pr['col'] == board.BLOCKED and pr['labels'] == ['blocked']
    if how != 'label':  # tangentswarm #590: the issue has the label too, and the follow lifts it
        assert issue['labels'] == ['blocked'] and len(follows(h, (TS, 50))) == 1


def test_a_failed_pr_label_is_an_error_that_the_next_sweep_finishes(monkeypatch):
    """Class 3: the PR is in Blocked with no label; unheld() of a later sweep holds it."""
    h = world(kind='PullRequest').block((TS, 40), (TS, 203))
    h.fail.add(('gh', 'api', '-X', 'POST'))
    with pytest.raises(RuntimeError):
        hold(h)
    assert h.items[(TS, 50)]['col'] == board.BLOCKED and h.items[(TS, 50)]['labels'] == []
    h.fail.clear()
    from tangentswarm import boards
    monkeypatch.setattr(boards, 'SNAP_TTL', 0)
    B.unheld(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker(h))
    assert h.items[(TS, 50)]['labels'] == h.items[(TS, 40)]['labels'] == ['blocked']


# -- the sweep ----------------------------------------------------------------------------------

def test_the_sweep_moves_each_blocked_backlog_card_of_every_board(sweep):
    h = Hub()
    for repo in (PTW, TS):  # class 4: the same numbers in two repos
        h.add(repo, 203, kind='Issue', col=board.ACTIVE)
        for n in (51, 52, 53):
            h.add(repo, n, kind='Issue', col=board.BACKLOG)
    h.items[(TS, 51)]['labels'].append('blocked')
    h.block((PTW, 52), (PTW, 203))
    rs, m = sweep(h)
    assert sorted((r['repo'], r['n']) for r in rs if r['state'] == 'blocked') == [(PTW, 52), (TS, 51)]
    assert sorted(c[:2] for c in m.calls) == [(PTW, 52), (TS, 51)]
    assert h.items[(PTW, 52)]['labels'] == ['blocked']
    assert not any('/52/' in x or '/53/' in x for x in h.reads if TS in x)  # no read for an unblocked issue
    assert sweep(h)[1].calls == []


def test_an_issue_whose_blockers_closed_is_lifted_and_stays_in_backlog(sweep):
    h = world(labels=['blocked']).block((TS, 50), (TS, 204))
    rs, m = sweep(h)
    assert h.items[(TS, 50)]['labels'] == [] and h.items[(TS, 50)]['col'] == board.BACKLOG and m.calls == []


def test_the_unblock_step_returns_the_issue_to_backlog_and_it_stays(monkeypatch):
    h = world().block((TS, 50), (TS, 203))
    m = Mover(h)
    monkeypatch.setattr(B, '_move', m)
    hold(h, m=m)
    h.items[(TS, 203)]['state'] = 'CLOSED'
    assert B.check(TS, 50, gql=h.gql, sh=h.sh)['state'] == 'lifted'
    assert h.items[(TS, 50)]['col'] == board.BACKLOG and h.items[(TS, 50)]['labels'] == []
    assert hold(h, m=m)[0]['state'] == 'skip' and h.items[(TS, 50)]['col'] == board.BACKLOG


def test_one_failed_board_or_item_does_not_stop_the_rest(sweep):
    h = Hub().add(PTW, 51, kind='Issue', labels=['blocked'], col=board.BACKLOG)
    h.add(TS, 203, kind='Issue', col=board.ACTIVE)
    h.add(TS, 52, kind='Issue', col=board.BACKLOG).add(TS, 53, kind='Issue', labels=['blocked'], col=board.BACKLOG)
    h.block((TS, 52), (TS, 203))
    h.dep_fail.add((TS, 52))
    h.board_fail = (board.for_repo(PTW).number,)
    rs, m = sweep(h)
    assert [c[:2] for c in m.calls] == [(TS, 53)]
    assert {(r['repo'], r['n']) for r in rs if r['state'] == 'error'} >= {(None, None), (TS, 52)}
    assert h.items[(TS, 52)]['col'] == board.BACKLOG and h.items[(TS, 52)]['labels'] == []


@pytest.mark.parametrize('off', ['manager', 'no column'])
def test_a_manager_board_and_a_board_without_blocked_are_left_alone(monkeypatch, sweep, off):
    b = board.for_repo(TS)
    if off == 'manager':
        monkeypatch.setattr(type(b), 'manager', property(lambda self: self is b))
    else:
        monkeypatch.setattr(b, 'option', {k: v for k, v in b.option.items() if k != board.BLOCKED})
    h = world(labels=['blocked'])
    assert sweep(h, [TS])[1].calls == [] and hold(h)[0]['state'] == 'skip' and h.items[(TS, 50)]['col'] == board.BACKLOG


def test_with_the_blocked_by_reads_off_only_the_label_counts(monkeypatch, sweep):
    monkeypatch.setenv('SWARM_BLOCKED_BY', '0')
    assert not blockers.enabled()
    h = world().block((TS, 50), (TS, 203))
    assert sweep(h, [TS])[1].calls == [] and hold(h)[0]['state'] == 'skip'
    h.items[(TS, 50)]['labels'].append('blocked')
    assert len(sweep(h, [TS])[1].calls) == 1


# -- failures and changes between the reads --------------------------------------------------------

def test_a_failed_label_moves_nothing_and_the_next_pass_tries_again():
    h = world().block((TS, 50), (TS, 203))
    h.fail.add(('gh', 'api', '-X', 'POST'))
    m = Mover(h)
    with pytest.raises(RuntimeError):
        hold(h, m=m)
    assert m.calls == [] and h.items[(TS, 50)]['col'] == board.BACKLOG
    h.fail.clear()
    assert hold(h, m=m)[0]['state'] == 'blocked'


def test_a_failed_move_is_not_a_success_and_the_next_pass_tries_again():
    h = world(labels=['blocked'])
    m = Mover(h, fail=1)
    with pytest.raises(RuntimeError):
        hold(h, m=m)
    assert hold(h, m=m)[0]['state'] == 'blocked' and h.items[(TS, 50)]['labels'] == ['blocked']


def test_a_move_that_did_not_take_is_an_error():
    h = world(labels=['blocked'])
    assert hold(h, m=lambda *a: None)[0]['state'] == 'error'


@pytest.mark.parametrize('labels', [(), ('blocked',)])
def test_a_card_that_moves_on_during_the_reads_is_not_moved(labels):
    """Class 1: a person takes the card to Active after the first read."""
    h = world(labels=labels).block((TS, 50), (TS, 203))
    first = h.gql

    def gql(q, **v):
        got = first(q, **v)
        if v.get('n') == 50:
            h.items[(TS, 50)]['col'] = board.ACTIVE
        return got
    m = Mover(h)
    r = B.hold_backlog(TS, 50, gql=gql, sh=h.sh, wake=Waker(h), move=m)
    assert r['state'] == 'skip' and m.calls == [] and h.items[(TS, 50)]['labels'] == list(labels)


def test_a_label_taken_off_during_the_reads_moves_nothing():
    h = world(labels=['blocked'])
    first, n = h.gql, []

    def gql(q, **v):
        got = first(q, **v)
        n.append(1)
        h.items[(TS, 50)]['labels'] = []
        return got
    m = Mover(h)
    assert B.hold_backlog(TS, 50, gql=gql, sh=h.sh, move=m)['state'] == 'error' and m.calls == []


# Codex on PR #899: the blocker goes after a read. (the step it goes at, removed or closed)
@pytest.mark.parametrize('how', ['removed', 'closed'])
@pytest.mark.parametrize('at', ['ensure', 'label'])
def test_a_blocker_that_goes_before_the_label_or_the_move_leaves_the_issue_free(at, how):
    h = world().block((TS, 50), (TS, 203))
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[1] == 'label' if at == 'ensure' else argv[3] == 'POST':
            if how == 'removed':
                h.deps.clear()
            else:
                h.items[(TS, 203)]['state'] = 'CLOSED'
        return out
    m = Mover(h)
    r = B.hold_backlog(TS, 50, gql=h.gql, sh=sh, wake=Waker(h), move=m)
    it = h.items[(TS, 50)]
    assert r['state'] == 'skip' and m.calls == [] and it['labels'] == [] and it['col'] == board.BACKLOG
    assert any(c[3] == 'POST' for c in h.calls) == (at == 'label')
    if at == 'label':  # the event of the swarm's own removal is no lift by hand
        assert 'own lift' in B.unlabeled(TS, 50, 's', gql=h.gql)


@pytest.mark.parametrize('link_of', [40, 50])
def test_a_blocker_of_a_pr_that_goes_before_the_move_moves_nothing(link_of):
    h = world(kind='PullRequest').block((TS, link_of), (TS, 203))
    real, reads = h.sh, []

    def sh(argv):
        out = real(argv)
        if argv[-1].endswith(f'/{link_of}/dependencies/blocked_by'):
            reads.append(1)
            h.deps.clear()  # right after the first read
        return out
    m = Mover(h)
    r = B.hold_backlog(TS, 50, gql=h.gql, sh=sh, wake=Waker(h), move=m)
    assert reads and r['state'] == 'skip' and m.calls == h.calls == []


@pytest.mark.parametrize('fail', ['move', 'read', 'moved on', 'move took'])
def test_the_own_label_comes_off_when_the_card_does_not_reach_blocked(fail):
    """Class 6: else a link removed before the next pass leaves a hold that nothing lifts."""
    h = world().block((TS, 50), (TS, 203))
    real, m = h.sh, Mover(h, fail=int(fail == 'move'))

    def sh(argv):
        out = real(argv)
        if argv[3] == 'POST' and fail == 'read':
            h.dep_fail.add((TS, 50))
        if argv[3] == 'POST' and fail == 'moved on':
            h.items[(TS, 50)]['col'] = board.ACTIVE
        return out

    def move(*a):
        m(*a)
        if fail == 'move took':
            raise RuntimeError('timeout after the move')
    if fail == 'moved on':
        assert B.hold_backlog(TS, 50, gql=h.gql, sh=sh, move=move)['state'] == 'skip'
    else:
        with pytest.raises(RuntimeError):
            B.hold_backlog(TS, 50, gql=h.gql, sh=sh, move=move)
    it = h.items[(TS, 50)]
    assert (it['col'], it['labels']) == {'moved on': (board.ACTIVE, []), 'move took': (board.BLOCKED, ['blocked'])}.get(
        fail, (board.BACKLOG, []))
    if fail in ('move', 'read'):  # the next pass decides again
        h.dep_fail.clear()
        assert hold(h)[0]['state'] == 'blocked' and it['labels'] == ['blocked']


def test_two_callers_at_once_move_the_card_once():
    """Class 2: the webhook and the daemon take the item's lock."""
    h = world().block((TS, 50), (TS, 203))
    m, got = Mover(h), []
    ts = [threading.Thread(target=lambda: got.append(hold(h, m=m)[0]['state'])) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(got) == ['blocked', 'skip'] and len(m.calls) == 1 and h.items[(TS, 50)]['labels'] == ['blocked']


def test_a_card_of_another_owners_repo_is_read_from_the_project(monkeypatch):
    """tangentswarm #544: GitHub leaves it out of the issue's projectItems. The lift reads it too."""
    from tangentswarm import boards
    h = world(labels=['blocked'])
    monkeypatch.setattr(B, 'card_of', lambda item, repo: (None, None))
    monkeypatch.setattr(boards, 'cross_owner', lambda b, repo: True)
    monkeypatch.setattr(boards, 'content_item', lambda gql, b, repo, n: ('IX', h.items[(repo, n)]['col']))
    m = Mover(h)
    assert hold(h, m=m)[0]['state'] == 'blocked'
    h.items[(TS, 50)]['labels'] = []
    B.next_step(TS, 50, [], None, 'k', gql=h.gql, move=m, sh=h.sh)
    assert h.items[(TS, 50)]['col'] == board.BACKLOG


# -- the webhook -----------------------------------------------------------------------------------

def labeled(event, label='blocked', repo=TS, action='labeled'):
    item = {'number': 50, 'state': 'open', 'draft': True, 'base': {'ref': 'main'}}
    return {'action': action, 'label': {'name': label}, 'repository': {'full_name': repo}, 'sender': {'login': BOT},
            'pull_request' if event == 'pull_request' else 'issue': item}


def move(frm, to, b, who=BOT, kind='Issue'):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'N_x', 'project_node_id': b.id, 'content_type': kind, 'node_id': 'I_x'},
            'changes': {'field_value': {'field_node_id': b.status_field,
                                        'from': {'id': b.option[frm], 'name': frm} if frm else None,
                                        'to': {'id': b.option[to], 'name': to}}}}


def kinds(event, p):
    return [a.kind for a in W.classify(event, p, poke=False)]


@pytest.mark.parametrize('event', ['issues', 'pull_request'])
def test_the_blocked_label_is_a_hold_check_and_another_label_is_not(event):
    acts = W.classify(event, labeled(event), poke=False)
    assert [(a.kind, a.pr, a.args['repo']) for a in acts] == \
        [('backlog_hold', 50, TS), ('blocked_link', 50, TS)]  # tangentswarm #1039: and its native link
    assert kinds(event, labeled(event, 'bug')) == ['skip']


@pytest.mark.parametrize('repo, who, kind, frm', pairs(
    [PTW, TS], [W.MICHAL, BOT], ['Issue', 'PullRequest'], OTHER_COLS + [None]))
def test_every_move_into_backlog_is_checked_before_the_fill_and_pr_col(repo, who, kind, frm):
    got = kinds('projects_v2_item', move(frm, board.BACKLOG, board.for_repo(repo), who, kind))
    if who == W.MICHAL and frm == board.NEEDS_INPUT:  # do_answered makes this hold itself (#432)
        assert 'backlog_hold' not in got and 'answered' in got
        return
    assert got.count('backlog_hold') == 1
    assert all(got.index('backlog_hold') < got.index(k) for k in ('fill', 'pr_col') if k in got)


def test_other_moves_and_draft_issues_are_not_checked():
    b = board.for_repo(TS)
    assert all('backlog_hold' not in kinds('projects_v2_item', move(board.BACKLOG, c, b)) for c in OTHER_COLS)
    assert 'backlog_hold' not in kinds('projects_v2_item', move(board.TRIAGE, board.BACKLOG, b, kind='DraftIssue'))


def executor(h, monkeypatch, repo=TS):
    """The real executor on the fake GitHub; board.move_card is a Mover."""
    m = Mover(h)
    monkeypatch.setattr(board, 'move_card', lambda g, card, to, sh=None, *, n, b, repo, kind, frm:
                        m(repo, n, kind, card, to, frm))

    def gql(q, **v):
        if 'node(id:$id)' in q:
            return {'node': {'__typename': h.items[(repo, 50)]['kind'], 'number': 50, 'repository': {'nameWithOwner': repo}}}
        return h.gql(q, **v)
    ex = W.Executor(g={'gql': gql}, sh=h.sh)
    ex.wakes = []
    ex.wake = lambda *a, **k: ex.wakes.append(a)
    return ex, m


def run(ex, event, p):
    for a in W.classify(event, p, poke=False):
        if a.kind == 'backlog_hold':
            ex.run(a)


@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_label_added_in_backlog_moves_the_card_to_blocked(repo, monkeypatch):
    h = world(repo, labels=['blocked'])
    ex, m = executor(h, monkeypatch, repo)
    run(ex, 'issues', labeled('issues', repo=repo))
    run(ex, 'issues', labeled('issues', repo=repo))  # class 5: delivered twice
    assert ex.errors == [] and m.calls == [(repo, 50, 'issue', board.BLOCKED, board.BACKLOG)]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('labels,by,want', WHY)
def test_a_blocked_item_moved_into_backlog_goes_back_to_blocked(repo, labels, by, want, monkeypatch):
    h = world(repo, labels=labels)
    if by:
        h.block((repo, 50), (repo, by))
    ex, m = executor(h, monkeypatch, repo)
    run(ex, 'projects_v2_item', move(board.BLOCKED, board.BACKLOG, board.for_repo(repo)))
    assert ex.errors == [] and h.items[(repo, 50)]['col'] == (board.BLOCKED if want else board.BACKLOG)
    assert len(m.calls) == int(want)


def test_a_late_label_event_after_the_label_came_off_moves_nothing(monkeypatch):
    h = world()
    ex, m = executor(h, monkeypatch)
    run(ex, 'issues', labeled('issues'))
    assert ex.errors == [] and m.calls == h.calls == []


def test_a_failed_blocker_read_is_an_error_of_the_action_and_moves_nothing(monkeypatch):
    h = world()
    h.dep_fail.add((TS, 50))
    ex, m = executor(h, monkeypatch)
    run(ex, 'projects_v2_item', move(board.TRIAGE, board.BACKLOG, board.for_repo(TS)))
    assert len(ex.errors) == 1 and 'deps boom' in ex.errors[0] and m.calls == h.calls == []


def test_a_dry_run_changes_nothing(monkeypatch):
    h = world(labels=['blocked'])
    ex, m = executor(h, monkeypatch)
    ex.dry = True
    run(ex, 'issues', labeled('issues'))
    assert m.calls == h.calls == [] and any('would move' in d for d in ex.done)
