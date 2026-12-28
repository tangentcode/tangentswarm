"""tangentswarm #902: the events keep each board's shared snapshot and Backlog current, with no
whole-board read (boardfold, boards.note_event, boards.moved, p6merge.cached_backlog).

A board is read again only for the periodic reconciliation (the TTL), a gap or an event that
cannot be placed. An event that only names a card costs one read of that card.

AGENTS.md classes: 2 (two writers, one journal), 3 (a failed read or move leaves state that the
next reader repairs), 4 (the same number in two repos), 5 (late, repeated and same-second events,
an event during a read)."""
import copy
import json
import threading

import pytest

from tangentswarm import board, boardfold, boards, p6merge as M
from test_boards import B6, TS

AR, HR, RD, IP, BL = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS, board.BACKLOG
METH = next(r for r in B6.repos if r != TS) if len(B6.repos) > 1 else 'tangentcode/methodology'
TTL = 900.0


def at(s):
    return f'2026-12-28T20:00:{s:02d}Z'


def pr(n, col, labels=(), repo=TS, closes=(), draft=False, state='OPEN', t=0, head=None):
    return {'id': f'I{n}', 'updatedAt': at(t), 'fieldValueByName': {'name': col, 'optionId': B6.option[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': state, 'isDraft': draft, 'updatedAt': at(t),
                        'headRefName': f'b{n}', 'headRefOid': head or 'a' * 40, 'mergeable': 'MERGEABLE',
                        'repository': {'nameWithOwner': repo}, 'milestone': None,
                        'labels': {'pageInfo': {'hasNextPage': False}, 'nodes': [{'name': x} for x in labels]},
                        'closingIssuesReferences': {'pageInfo': {'hasNextPage': False}, 'nodes': [
                            {'number': i, 'updatedAt': at(0), 'repository': {'nameWithOwner': r}, 'milestone': None,
                             'labels': {'nodes': []}} for r, i in closes]}}}


def issue(n, col, labels=(), repo=TS, state='OPEN', t=0):
    return {'id': f'S{n}', 'updatedAt': at(t), 'fieldValueByName': {'name': col, 'optionId': B6.option[col]},
            'content': {'__typename': 'Issue', 'number': n, 'state': state, 'title': f't{n}', 'updatedAt': at(t),
                        'repository': {'nameWithOwner': repo}, 'milestone': None,
                        'labels': {'nodes': [{'name': x} for x in labels]}}}


class Hub:
    """GitHub: the items as they are now. boards: whole-board reads; items: cards read alone."""

    def __init__(self, *nodes):
        self.nodes, self.boards, self.items, self.during, self.fail = {x['id']: x for x in nodes}, 0, [], None, None

    def __call__(self, q, **v):
        if self.fail:
            raise self.fail
        if 'items(first:' in q and 'organization' in q:
            self.boards += 1
            kind = 'Issue' if 'is:issue' in q else 'PullRequest'
            got = [copy.deepcopy(x) for x in self.nodes.values()
                   if x['content']['__typename'] == kind and x['content']['state'] == 'OPEN']
            if self.during:
                hook, self.during = self.during, None
                hook()
            return {'organization': {'projectV2': {'items': {'nodes': got, 'pageInfo': {'hasNextPage': False}}}}}
        if q == boards.PR_ITEM_Q:
            from boardfake import pr_item_answer
            self.items.append(v['n'])
            return pr_item_answer(list(self.nodes.values()), v, B6)
        self.items += list(v.values())
        if 'i0' in v:
            return {f'c{k}': copy.deepcopy(self.nodes.get(v[f'i{k}'])) for k in range(len(v))}
        return {'node': copy.deepcopy(self.nodes.get(v['id']))}


@pytest.fixture(autouse=True)
def ttl(monkeypatch):
    monkeypatch.setattr(boards, 'SNAP_TTL', TTL)
    monkeypatch.setattr(M, 'BACKLOG_TTL', TTL)
    monkeypatch.setattr(M, '_BACKLOG', {})


def value(col):
    return {'id': B6.option[col], 'name': col} if col else None


def item_ev(item, action, t, kind='PullRequest', b=B6, **changes):
    return 'projects_v2_item', {'action': action, 'changes': changes or None, 'projects_v2_item': {
        'node_id': item, 'project_node_id': b.id, 'content_type': kind, 'updated_at': at(t)}}


def col_ev(item, frm, to, t, kind='PullRequest'):
    return item_ev(item, 'edited', t, kind, field_value={
        'field_node_id': B6.status_field, 'field_name': 'Status', 'field_type': 'single_select',
        'from': value(frm), 'to': value(to)})


def pr_ev(n, action, t, repo=TS, extra=None, **fields):
    return 'pull_request', dict({'action': action, 'repository': {'full_name': repo},
                                 'pull_request': dict({'number': n, 'updated_at': at(t)}, **fields)}, **(extra or {}))


def issue_ev(n, action, t, repo=TS, **fields):
    return 'issues', {'action': action, 'repository': {'full_name': repo},
                      'issue': dict({'number': n, 'updated_at': at(t)}, **fields)}


def names(*labels):
    return [{'name': x} for x in labels]


def view(hub, **kw):
    return {col: [p['number'] for p in rows] for col, rows in boards.snapshot(hub, B6, **kw).items()}


def card(hub, n):
    return next(p for rows in boards.snapshot(hub, B6).values() for p in rows if p['number'] == n)


# -- one event: what the snapshot says, and what it cost ------------------------------------

FULL = [pr(40, AR, closes=[(TS, 7)]), pr(41, RD), pr(42, RD, ['human-review'])]
# (cell, the event, the item GitHub has after it (or None), the view, cards read alone, board reads)
SAME = {AR: [40], RD: [41, 42]}
ROWS = [
    ('a card move', col_ev('I40', AR, RD, 5), None, {RD: [40, 41, 42]}, [], 0),
    ('a card move to no Status', col_ev('I40', AR, None, 5), None, {None: [40], RD: [41, 42]}, [], 0),
    ('a card deleted', item_ev('I40', 'deleted', 5), None, {RD: [41, 42]}, [], 0),
    ('a card archived', item_ev('I41', 'archived', 5), None, {AR: [40], RD: [42]}, [], 0),
    ('a new PR card', item_ev('I43', 'created', 5), pr(43, IP), {**SAME, IP: [43]}, ['I43'], 0),
    ('a new issue card', item_ev('S9', 'created', 5, 'Issue'), None, SAME, [], 0),
    ('a restored card', item_ev('I43', 'restored', 5), pr(43, RD), {AR: [40], RD: [41, 42, 43]}, ['I43'], 0),
    ('another field of a card', item_ev('I40', 'edited', 5, field_value={
        'field_node_id': 'F_other', 'field_name': 'Worker', 'to': 'x'}), None, SAME, [], 0),
    ('a merge', pr_ev(41, 'closed', 5), None, {AR: [40], RD: [42]}, [], 0),
    ('the Done move of a merged PR', col_ev('I39', RD, board.DONE, 5), pr(39, board.DONE, state='MERGED'), SAME,
     ['I39'], 0),
    ('a PR opened: its card event follows', pr_ev(43, 'opened', 5), None, SAME, [], 0),
    ('a PR reopened', pr_ev(43, 'reopened', 5), pr(43, IP), {**SAME, IP: [43]}, [43], 0),
    ('a reorder: to the top', item_ev('I42', 'reordered', 5, previous_projects_v2_item_node_id={
        'from': 'I41', 'to': None}), None, {AR: [40], RD: [42, 41]}, [], 0),
    ('a reorder: after a card that is not kept', item_ev('I42', 'reordered', 5, previous_projects_v2_item_node_id={
        'from': 'I41', 'to': 'S9'}), None, SAME, [], 1),
    ('an event with no GitHub time', ('projects_v2_item', {'action': 'edited', 'projects_v2_item': {
        'node_id': 'I40', 'project_node_id': B6.id}}), None, SAME, [], 1),
]


@pytest.mark.parametrize('cell,event,after,want,items,reads', ROWS, ids=[r[0] for r in ROWS])
def test_event_matrix(cell, event, after, want, items, reads):
    hub = Hub(*copy.deepcopy(FULL))
    assert view(hub) == SAME and hub.boards == 1
    if after:
        hub.nodes[after['id']] = after
    boards.note_event(*event)
    assert view(hub) == want
    assert (hub.items, hub.boards - 1) == (items, reads)
    assert view(hub) == want and (hub.items, hub.boards - 1) == (items, reads)  # kept for the next reader


@pytest.mark.parametrize('n,nodes', [(0, []), (1, [pr(40, AR)]), (3, FULL)], ids=['empty', 'partly full', 'full'])
def test_a_card_enters_a_column_that_is_empty_partly_full_or_full(n, nodes):
    hub = Hub(*copy.deepcopy(nodes), pr(50, IP))
    before = view(hub).get(RD, [])
    boards.note_event(*col_ev('I50', IP, RD, 5))
    assert view(hub)[RD] == before + [50] and hub.boards == 1 and hub.items == []


# -- the data of a card ---------------------------------------------------------------------

def test_the_head_the_draft_state_the_labels_and_the_milestone_come_from_the_event():
    hub = Hub(pr(40, AR))
    view(hub)
    boards.note_event(*pr_ev(40, 'synchronize', 1, head={'sha': 'b' * 40}, extra={'before': 'a' * 40}))
    boards.note_event(*pr_ev(40, 'converted_to_draft', 2))
    boards.note_event(*pr_ev(40, 'labeled', 3, labels=names('human-review', 'fast-track')))
    boards.note_event(*pr_ev(40, 'milestoned', 4, milestone={'title': 'M1', 'due_on': '2027-01-02T00:00:00Z'}))
    c = card(hub, 40)
    assert (c['head'], c['draft'], c['mergeable']) == ('b' * 40, True, 'UNKNOWN')
    assert c['ft'] and board.after_staging(c) == HR and (c['due'], c['milestone']) == ('2027-01-02', 'M1')
    boards.note_event(*pr_ev(40, 'unlabeled', 5, labels=[]))
    assert board.after_staging(card(hub, 40)) == RD
    assert hub.boards == 1 and hub.items == []


@pytest.mark.parametrize('changes,items', [({'body': {'from': 'x'}}, ['I40']), ({'title': {'from': 'x'}}, [])])
def test_only_a_body_edit_reads_the_card(changes, items):
    """A body edit can add "Fixes #7"; only GitHub knows the closing issues."""
    hub = Hub(pr(40, AR))
    view(hub)
    hub.nodes['I40'] = pr(40, AR, closes=[(TS, 7)], t=5)
    boards.note_event(*pr_ev(40, 'edited', 5, extra={'changes': changes}))
    assert card(hub, 40)['closes'] == ([7] if items else []) and hub.items == items and hub.boards == 1


def test_a_label_of_a_closing_issue_routes_the_pr_on_its_board_and_on_another_board():
    other = next(b for b in board.projects() if not board.same_project(b, B6))
    theirs = pr(60, IP, repo=other.repos[0], closes=[(TS, 7)])
    theirs['fieldValueByName'] = {'name': AR, 'optionId': other.option.get(AR)}
    hub, hub2 = Hub(pr(40, AR, closes=[(TS, 7)]), pr(41, AR, closes=[(other.repos[0], 7)])), Hub(theirs)
    boards.snapshot(hub, B6)
    boards.snapshot(hub2, other)
    assert boards.note_event(*issue_ev(7, 'labeled', 5, labels=names('human-review'))) == [B6, other]
    assert board.after_staging(card(hub, 40)) == HR
    assert board.after_staging(card(hub, 41)) == RD  # class 4: issue 7 of another repo
    assert [board.after_staging(p) for rows in boards.snapshot(hub2, other).values() for p in rows] == [HR]
    assert (hub.boards, hub2.boards, hub.items, hub2.items) == (1, 1, [], [])


def test_a_new_closing_link_reads_the_kept_cards_alone():
    hub = Hub(pr(40, AR), pr(41, RD))
    view(hub)
    hub.nodes['I41'] = pr(41, RD, closes=[(TS, 7)], t=5)
    boards.note_event(*item_ev('S7', 'edited', 5, 'Issue', field_value={
        'field_type': 'linked_pull_requests', 'field_name': 'Linked pull requests'}))
    assert card(hub, 41)['closes'] == [7] and hub.items == ['I40', 'I41'] and hub.boards == 1


def test_the_same_number_in_two_repos_does_not_collide():
    if METH not in B6.repos:
        pytest.skip('board 6 has one repo in this config')
    mine, theirs = pr(40, AR), dict(pr(40, AR, repo=METH), id='J40')
    hub = Hub(mine, theirs)
    view(hub)
    boards.note_event(*pr_ev(40, 'closed', 5))
    assert [p['repo'] for p in boards.snapshot(hub, B6)[AR]] == [METH]


# -- class 5: late, repeated and same-second events ------------------------------------------

def test_moves_that_arrive_in_the_wrong_order_end_at_the_newest():
    hub = Hub(pr(40, IP))
    view(hub)
    for ev in (col_ev('I40', AR, RD, 9), col_ev('I40', IP, AR, 5), col_ev('I40', AR, RD, 9)):
        boards.note_event(*ev)
        assert view(hub) == {RD: [40]}
    assert hub.boards == 1 and hub.items == []


def test_an_event_from_before_the_board_read_changes_nothing():
    hub = Hub(pr(40, RD, t=9))
    view(hub)
    boards.note_event(*col_ev('I40', IP, AR, 5))
    boards.note_event(*pr_ev(40, 'labeled', 5, labels=names('human-review')))
    boards.note_event(*pr_ev(40, 'closed', 5))  # it was reopened since: the read saw it open
    assert view(hub) == {RD: [40]} and card(hub, 40)['labels'] == [] and hub.items == []


def test_two_changes_in_one_second_are_followed_in_order_and_read_when_out_of_order():
    hub = Hub(pr(40, IP))
    view(hub)
    boards.note_event(*col_ev('I40', IP, AR, 5))
    boards.note_event(*col_ev('I40', AR, RD, 5))
    assert view(hub) == {RD: [40]} and hub.items == []
    hub.nodes['I40'] = pr(40, HR, t=5)
    boards.note_event(*col_ev('I40', AR, HR, 5))  # not from the column we have, and the same second
    assert view(hub) == {HR: [40]} and hub.items == ['I40'] and hub.boards == 1


def test_an_older_event_of_one_field_does_not_block_another_field():
    hub = Hub(pr(40, AR))
    view(hub)
    boards.note_event(*pr_ev(40, 'labeled', 9, labels=names('x')))
    boards.note_event(*pr_ev(40, 'converted_to_draft', 5))
    assert card(hub, 40)['draft'] is True and card(hub, 40)['labels'] == ['x'] and hub.items == []


def test_an_event_during_the_board_read_is_folded_into_its_answer():
    hub = Hub(pr(40, AR))
    hub.during = lambda: boards.note_event(*col_ev('I40', AR, RD, 5))
    assert view(hub) == {AR: [40]}  # what the read saw
    assert view(hub) == {RD: [40]} and hub.boards == 1 and hub.items == []


# -- the moves of the swarm -----------------------------------------------------------------

def swarm_move(item, col, during=None):
    board._move({}, item, col, sh=lambda argv: during and during(), b=B6)


def test_a_swarm_move_and_its_echo_cost_no_read():
    hub = Hub(pr(40, AR))
    view(hub)
    swarm_move('I40', RD)
    assert view(hub) == {RD: [40]}
    boards.note_event(*col_ev('I40', AR, RD, 5))
    boards.note_event(*col_ev('I40', RD, HR, 6))
    assert view(hub) == {HR: [40]} and hub.boards == 1 and hub.items == []


def test_the_echo_before_the_move_returns_changes_nothing():
    hub = Hub(pr(40, AR))
    view(hub)
    swarm_move('I40', RD, during=lambda: boards.note_event(*col_ev('I40', AR, RD, 5)))
    assert view(hub) == {RD: [40]} and hub.items == []


def test_a_persons_move_while_the_swarm_move_returns_is_not_undone():
    """Class 1 and 5: the webhooks say Human Review; the journal gets our move last."""
    hub = Hub(pr(40, AR))
    view(hub)

    def meanwhile():
        boards.note_event(*col_ev('I40', AR, RD, 5))
        boards.note_event(*col_ev('I40', RD, HR, 6))
        hub.nodes['I40'] = pr(40, HR, t=6)
    swarm_move('I40', RD, during=meanwhile)
    assert view(hub) == {HR: [40]} and hub.items == ['I40'] and hub.boards == 1


def test_a_late_older_move_after_a_swarm_move_reads_the_card():
    hub = Hub(pr(40, IP))
    view(hub)
    swarm_move('I40', RD)
    hub.nodes['I40'] = pr(40, RD, t=6)
    boards.note_event(*col_ev('I40', BL, AR, 5))
    assert view(hub) == {RD: [40]} and hub.items == ['I40']


# -- gaps and failures: the board is read, or the next reader tries again ---------------------

def test_the_board_is_read_again_at_the_ttl_and_after_a_gap(monkeypatch):
    monkeypatch.setattr(boards, 'JOURNAL', 3)
    t = {'now': 1000.0}
    hub = Hub(pr(40, AR))
    view(hub, now=lambda: t['now'])
    boards.note_event(*col_ev('I40', AR, RD, 5))
    t['now'] += TTL - 1
    assert view(hub, now=lambda: t['now']) == {RD: [40]} and hub.boards == 1
    t['now'] += 1  # the fold did not make the answer younger: the reconciliation still comes
    assert view(hub, now=lambda: t['now']) == {AR: [40]} and hub.boards == 2
    for s in range(6, 11):
        boards.note_event(*pr_ev(40, 'labeled', s, labels=names(f'l{s}')))
    view(hub, now=lambda: t['now'])
    assert hub.boards == 3  # the journal lost two of the five


def test_a_failed_card_read_reads_the_board_and_a_rate_limit_is_raised():
    from tangentswarm import gqlmeter
    hub = Hub(pr(40, AR))
    view(hub)
    boards.note_event(*item_ev('I43', 'created', 5))
    hub.fail = gqlmeter.RateLimited('API rate limit exceeded')
    with pytest.raises(gqlmeter.RateLimited):
        view(hub)
    hub.fail = None
    hub.nodes['I43'] = pr(43, IP)
    assert view(hub) == {AR: [40], IP: [43]} and hub.boards == 1  # class 3: the event was not lost

    class Gone(Hub):
        def __call__(self, q, **v):
            if 'organization' not in q:
                raise RuntimeError('Could not resolve to a node')
            return super().__call__(q, **v)
    gone = Gone(*hub.nodes.values())
    boards.note_event(*item_ev('I44', 'created', 6))
    assert view(gone) == {AR: [40], IP: [43]} and gone.boards == 1


def test_a_file_from_before_902_is_used_and_read_again_at_its_first_event():
    hub = Hub(pr(40, AR))
    view(hub)
    path = boards.snap_path(B6)
    d = json.loads(path.read_text())
    path.write_text(json.dumps({'gen': 7, 'at': d['at'], 'cols': d['cols'], 'repos': d['repos']}))
    assert view(hub) == {AR: [40]} and hub.boards == 1
    hub.nodes['I40'] = pr(40, RD, t=5)
    boards.note_event(*col_ev('I40', AR, RD, 5))
    assert view(hub) == {RD: [40]} and hub.boards == 2
    boards.note_event(*col_ev('I40', RD, HR, 6))
    assert view(hub) == {HR: [40]} and hub.boards == 2


def test_two_writers_and_a_reader_lose_no_event():
    """Class 2: the webhook and a mover write while a reader folds."""
    nodes = [pr(n, AR) for n in range(1, 41)]
    hub = Hub(*nodes)
    view(hub)
    stop = threading.Event()

    def write(ns):
        for n in ns:
            boards.note_event(*col_ev(f'I{n}', AR, RD, 5))

    def read():
        while not stop.is_set():
            view(hub)
    ws = [threading.Thread(target=write, args=(range(k, 41, 2),)) for k in (1, 2)]
    r = threading.Thread(target=read)
    for t in ws + [r]:
        t.start()
    for t in ws:
        t.join()
    stop.set()
    r.join()
    assert sorted(view(hub)[RD]) == list(range(1, 41)) and AR not in view(hub)
    assert hub.boards == 1 and hub.items == []


# -- the Backlog of the pull ------------------------------------------------------------------

BACKLOG_ROWS = [
    ('an issue card moved to Backlog', col_ev('S8', board.TRIAGE, BL, 5, 'Issue'), None, [7, 8], []),
    ('an issue card moved out of Backlog', col_ev('S7', BL, IP, 5, 'Issue'), None, [], []),
    ('an issue closed', issue_ev(7, 'closed', 5), None, [], []),
    ('a new issue card', item_ev('S9', 'created', 5, 'Issue'), issue(9, BL), [7, 9], ['S9']),
    ('a fast-track label', issue_ev(7, 'labeled', 5, labels=names('fast-track')), None, [7], []),
    ('a PR event', pr_ev(40, 'closed', 5), None, [7], []),
    ('a PR card event', item_ev('I41', 'created', 5), None, [7], []),
]


@pytest.mark.parametrize('cell,event,after,want,items', BACKLOG_ROWS, ids=[r[0] for r in BACKLOG_ROWS])
def test_backlog_event_matrix(cell, event, after, want, items):
    hub = Hub(issue(7, BL), issue(8, board.TRIAGE))
    assert [i['number'] for i in M.cached_backlog(hub, B6)] == [7]
    if after:
        hub.nodes[after['id']] = after
    boards.note_event(*event)
    got = M.cached_backlog(hub, B6)
    assert [i['number'] for i in got] == want and hub.boards == 1 and hub.items == items
    if cell == 'a fast-track label':
        assert got[0]['ft'] is True
    assert [i['number'] for i in M.cached_backlog(hub, B6)] == want and hub.items == items


def test_a_swarm_move_takes_the_issue_out_of_the_backlog_and_a_reopen_reads_the_board():
    hub = Hub(issue(7, BL))
    M.cached_backlog(hub, B6)
    swarm_move('S7', IP)
    assert M.cached_backlog(hub, B6) == [] and hub.boards == 1
    boards.note_event(*issue_ev(9, 'reopened', 5))
    hub.nodes['S9'] = issue(9, BL)
    assert [i['number'] for i in M.cached_backlog(hub, B6)] == [7, 9] and hub.boards == 2


def test_an_event_during_the_backlog_read_is_seen_at_the_next_pull():
    hub = Hub(issue(7, BL))
    hub.during = lambda: boards.note_event(*issue_ev(7, 'closed', 5))
    M.cached_backlog(hub, B6)
    assert M.cached_backlog(hub, B6) == [] and hub.boards == 1


def test_a_failed_backlog_fold_keeps_the_event_for_the_next_pull():
    from tangentswarm import gqlmeter
    hub = Hub(issue(7, BL))
    M.cached_backlog(hub, B6)
    boards.note_event(*item_ev('S9', 'created', 5, 'Issue'))
    hub.nodes['S9'] = issue(9, BL)
    hub.fail = gqlmeter.RateLimited('API rate limit exceeded')
    with pytest.raises(gqlmeter.RateLimited):
        M.cached_backlog(hub, B6)
    hub.fail = None
    assert [i['number'] for i in M.cached_backlog(hub, B6)] == [7, 9] and hub.boards == 1


def test_the_one_item_reads_ask_for_the_fields_of_the_board_reads():
    assert boards.ITEM_FIELDS in boards.ITEMS_Q and M.ISSUE_FIELDS in M.ISSUES_Q
    assert M.ISSUES_Q.count('{') == M.ISSUES_Q.count('}') and boards.ITEMS_Q.count('{') == boards.ITEMS_Q.count('}')
    assert boards.PR_ITEM_Q.count('{') == boards.PR_ITEM_Q.count('}')


def test_a_delivery_of_an_unknown_form_reads_the_board(monkeypatch):
    hub = Hub(pr(40, AR))
    view(hub)
    monkeypatch.setattr(boardfold, 'ops_for', lambda *a: 1 / 0)
    assert boards.note_event(*col_ev('I40', AR, RD, 5)) == [B6]
    view(hub)
    assert hub.boards == 2


# -- an archived item is no card (Codex on PR #913) -------------------------------------------

def archived(node):
    return dict(node, isArchived=True)


def test_a_late_event_does_not_bring_an_archived_pr_or_issue_back():
    """GitHub still gives an archived item to a read of the item, and says so only when asked."""
    hub = Hub(pr(40, AR), pr(41, RD), issue(7, BL), issue(8, BL))
    view(hub)
    M.cached_backlog(hub, B6)
    boards.note_event(*item_ev('I40', 'archived', 9))
    boards.note_event(*item_ev('S7', 'archived', 9, 'Issue'))
    hub.nodes['I40'], hub.nodes['S7'] = archived(pr(40, AR, t=9)), archived(issue(7, BL, t=9))
    assert view(hub) == {RD: [41]} and [i['number'] for i in M.cached_backlog(hub, B6)] == [8]
    boards.note_event(*col_ev('I40', IP, AR, 5))
    boards.note_event(*col_ev('S7', board.TRIAGE, BL, 5, 'Issue'))
    assert view(hub) == {RD: [41]} and [i['number'] for i in M.cached_backlog(hub, B6)] == [8]
    assert hub.items == ['I40', 'S7'] and hub.boards == 2


def test_every_read_of_an_item_asks_for_the_archive_state_and_refuses_an_archived_one():
    for q in (boards.ITEMS_Q, boards.ITEM_Q, boards.PR_ITEM_Q, M.ISSUES_Q):
        assert 'isArchived' in q
    hub = Hub(archived(pr(40, AR)), pr(41, AR))
    assert boards.item_card(hub, B6, 'I40') == (None, None)
    got = boards.item_cards(hub, B6, ['I40', 'I41'])
    assert got['I40'] == (None, None) and got['I41'][0] == AR
    assert boards.pr_item(hub, B6, TS, 40) == (None, None)
    assert view(hub) == {AR: [41]}
    assert M.backlog_issues(Hub(archived(issue(7, BL)), issue(8, BL)), B6)[0]['number'] == 8


# -- the board order (Codex on PR #913) -------------------------------------------------------

def order_ev(n, after, t):
    return item_ev(f'I{n}', 'reordered', t, previous_projects_v2_item_node_id={
        'from': None, 'to': after and f'I{after}'})


# (cell, the reorders as they arrive (card, after, second), GitHub's order, board reads)
ORDER_ROWS = [
    ('in order', [(43, None, 5), (41, 42, 6)], [43, 42, 41], 0),
    ('the same card, the older one late', [(43, None, 9), (43, 42, 5)], [43, 41, 42], 1),
    ('another card, the older one late', [(43, None, 9), (42, None, 5)], [43, 42, 41], 1),
    ('two in one second', [(43, None, 5), (42, None, 5)], [43, 42, 41], 1),
    ('the same event twice', [(43, None, 5), (43, None, 5)], [43, 41, 42], 0),
]


@pytest.mark.parametrize('cell,events,want,reads', ORDER_ROWS, ids=[r[0] for r in ORDER_ROWS])
def test_reorder_matrix(cell, events, want, reads):
    hub = Hub(pr(41, RD), pr(42, RD), pr(43, RD))
    view(hub)
    hub.nodes = {f'I{n}': pr(n, RD, t=9) for n in want}  # what a board read finds after the events
    for e in events:
        boards.note_event(*order_ev(*e))
        if not reads:
            view(hub)  # each event in its own fold: the stamps are kept in the file
    assert view(hub) == {RD: want} and hub.boards == 1 + reads and hub.items == []


def test_a_late_reorder_in_a_later_fold_is_seen_as_late():
    hub = Hub(pr(41, RD), pr(42, RD), pr(43, RD))
    view(hub)
    boards.note_event(*order_ev(43, None, 9))
    assert view(hub) == {RD: [43, 41, 42]}
    hub.nodes = {f'I{n}': pr(n, RD, t=9) for n in (43, 41, 42)}
    boards.note_event(*order_ev(43, 42, 5))
    assert view(hub) == {RD: [43, 41, 42]} and hub.boards == 2


def test_a_reorder_from_before_the_board_read_changes_nothing():
    hub = Hub(pr(43, RD, t=9), pr(41, RD), pr(42, RD))
    view(hub)
    boards.note_event(*order_ev(43, 42, 5))
    assert view(hub) == {RD: [43, 41, 42]} and hub.boards == 1


def test_a_read_of_one_card_does_not_hide_its_reorder():
    """The read of the card is newer than the reorder, but it does not say the place."""
    hub = Hub(pr(41, RD), pr(42, RD))
    view(hub)
    hub.nodes['I42'] = pr(42, RD, t=9)
    boards.note_event(*pr_ev(42, 'edited', 9, extra={'changes': {'body': {'from': 'x'}}}))
    view(hub)
    boards.note_event(*order_ev(42, None, 5))
    assert view(hub) == {RD: [42, 41]} and hub.items == ['I42'] and hub.boards == 1
