"""bin/active-gate --sweep --demote --promote-missing: both passes from one board read
(tangentswarm #968), with no network. The world of these tests keeps the columns, so a move of
one pass is seen by the next read, as on GitHub.
"""
import copy
import re
import subprocess

import pytest

from tangentswarm import activegate, gqlmeter, tick
from tangentswarm import webhook as W
from test_active_gate import issue, issue_item, load_gate, pr_item
from test_active_gate_promote_matrix import ColLabels
from test_webhook import Fake

COMBINED = list(activegate.COMBINED)
SEQUENTIAL = [list(a) for a in activegate.SEPARATE]


class World:
    """Issues {num: issue dict} and PRs {num: column}; every read is a copy of the state now."""

    def __init__(self, g, issues, prs, drafts=()):
        self.g, self.issues, self.prs, self.drafts = g, copy.deepcopy(issues), dict(prs), dict(drafts)
        self.boards, self.batches, self.singles, self.moves = 0, [], [], []
        self.before_single = lambda n: None
        self.fail_move = {}
        g._labels = lambda: ColLabels()
        g.project_items, g.fetch_issues, g.fetch_issue, g.move = self.board, self.batch, self.single, self.move

    def col(self, n):
        return self.issues[n]['projectItems']['nodes'][0]['fieldValueByName']['name']

    def set_col(self, n, col):
        self.issues[n]['projectItems']['nodes'][0]['fieldValueByName'] = {'name': col}

    def board(self):
        self.boards += 1
        out = []
        for n, i in self.issues.items():
            it = issue_item(n, self.col(n))
            it['content']['state'] = i['state']
            out.append(it)
        out += [pr_item(n, c) for n, c in self.prs.items()]
        out += [{'id': k, 'type': 'DRAFT_ISSUE', 'fieldValueByName': {'name': c},
                 'content': {'__typename': 'DraftIssue', 'title': k}} for k, c in self.drafts.items()]
        return out

    def batch(self, nums):
        self.batches.append(list(nums))
        return {n: copy.deepcopy(self.issues[n]) for n in nums}

    def single(self, n):
        self.before_single(n)
        self.singles.append(n)
        return copy.deepcopy(self.issues[n])

    def move(self, item, col):
        if item in self.fail_move:
            raise self.fail_move[item]
        self.moves.append((item, col))
        if item.startswith('PRITEM'):
            self.prs[int(item[6:])] = col
        elif item.startswith('ITEM'):
            self.set_col(int(item[4:]), col)
        else:
            self.drafts[item] = col


@pytest.fixture
def gate(tmp_path, monkeypatch):
    return load_gate(tmp_path, monkeypatch)


def closed(n, reason, **kw):
    return dict(issue(n, state='CLOSED', **kw), stateReason=reason)


# name: (issues, PRs {num: column}, drafts {item: column}, the moves of both passes)
STATE_MATRIX = {
    'empty board': ({}, {}, {}, []),
    'nothing in Active, one to promote': (
        {1: issue(1, col='Backlog', prs=[9])}, {9: 'In Progress'}, {}, [('ITEM1', 'Active')]),
    'all pass': ({1: issue(1, prs=[9])}, {9: 'In Progress'}, {}, []),
    'needs-launch stays': ({1: issue(1), 2: issue(2, labels=['needs-input'])}, {}, {}, []),
    'closed, canceled, deferred': (
        {1: closed(1, 'COMPLETED'), 2: closed(2, 'NOT_PLANNED'), 3: issue(3, prs=[8])}, {8: 'Deferred'}, {},
        [('ITEM1', 'Done'), ('ITEM2', 'Canceled'), ('ITEM3', 'Deferred')]),
    'work2 is demoted to Inbox, reconsidered, and stays there': (
        {1: issue(1, prs=[9], labels=['work2'])}, {9: 'In Progress'}, {}, [('ITEM1', 'Inbox')]),
    'a PR demoted from Active counts for its issue': (
        {1: issue(1, col='Backlog', prs=[9])}, {9: 'Active'}, {},
        [('PRITEM9', 'In Progress'), ('ITEM1', 'Active')]),
    'the same for an issue in Active': ({1: issue(1, prs=[9])}, {9: 'Active'}, {}, [('PRITEM9', 'In Progress')]),
    'a draft card': ({}, {}, {'DRAFT': 'Active'}, [('DRAFT', 'Triage')]),
    'a held Triage issue': (
        {1: issue(1, col='Triage', prs=[9], labels=['human-review'])}, {9: 'Active'}, {}, [('PRITEM9', 'In Progress')]),
    'a full board': (
        {1: closed(1, 'COMPLETED'), 2: issue(2, col='Inbox', prs=[9]), 3: issue(3, col='In Progress', prs=[9]),
         4: issue(4, col='Discuss', subs=[(1, 'OPEN')]), 5: issue(5, prs=[8]), 6: issue(6, col='Done', prs=[9])},
        {8: 'Deferred', 9: 'Human Review'}, {},
        [('ITEM1', 'Done'), ('ITEM5', 'Deferred'), ('ITEM2', 'Active'), ('ITEM3', 'Active')]),
}


@pytest.mark.parametrize('name', STATE_MATRIX)
@pytest.mark.parametrize('size', [1, 2, 50])
def test_the_combined_run_moves_what_the_two_runs_move(gate, name, size, monkeypatch):
    issues, prs, drafts, want = STATE_MATRIX[name]
    monkeypatch.setattr(gate, 'ISSUE_BATCH', size)
    two = World(gate, issues, prs, drafts)
    sweep_rc = gate.main(SEQUENTIAL[0])
    assert gate.main(SEQUENTIAL[1]) == 0
    one = World(gate, issues, prs, drafts)
    assert gate.main(COMBINED) == sweep_rc
    assert one.moves == two.moves == want
    assert {n: one.col(n) for n in issues} == {n: two.col(n) for n in issues}
    assert (one.prs, one.drafts) == (two.prs, two.drafts)
    assert two.boards == 2 and one.boards == 1


def test_issues_are_read_in_batches_and_only_a_moved_one_is_read_again(gate, monkeypatch):
    monkeypatch.setattr(gate, 'ISSUE_BATCH', 3)
    issues = {n: issue(n, prs=[90]) for n in range(1, 8)}
    issues[4] = issue(4, prs=[90], labels=['work2'])
    issues[8] = issue(8, col='Backlog', prs=[90])
    w = World(gate, issues, {90: 'In Progress'})
    gate.main(COMBINED)
    assert w.moves == [('ITEM4', 'Inbox'), ('ITEM8', 'Active')]
    # Active in batches of 3; then only the new issue and the moved one
    assert w.batches == [[1, 2, 3], [4, 5, 6], [7], [4, 8]]
    assert w.singles == [4, 8]  # each right before its move


def test_a_demotion_is_decided_from_the_read_right_before_it(gate, capsys):
    """Class 1: the issue lost work2, or its card left Active, after the batch read."""
    w = World(gate, {1: issue(1, prs=[9], labels=['work2']), 2: closed(2, 'COMPLETED')}, {9: 'In Progress'})

    def change(n):
        if n == 1:
            w.issues[1]['labels']['nodes'] = []
        elif n == 2:
            w.set_col(2, 'Canceled')
    w.before_single = change
    gate.main(COMBINED)
    assert w.moves == []
    assert 'not moved (the card is in Canceled now)' in capsys.readouterr().out


def test_a_promotion_is_decided_from_the_read_right_before_it(gate, capsys):
    """Class 1: the issue was closed, or got work2, after the batch read."""
    w = World(gate, {n: issue(n, col='Backlog', prs=[9]) for n in (1, 2, 3)}, {9: 'In Progress'})

    def change(n):
        if n == 1:
            w.issues[1]['state'] = 'CLOSED'
        elif n == 2:
            w.issues[2]['labels']['nodes'] = [{'name': 'work2'}]
    w.before_single = change
    gate.main(COMBINED)
    assert w.moves == [('ITEM3', 'Active')]


@pytest.mark.parametrize('error', [RuntimeError('HTTP 502'), KeyError('data'), SystemExit(3)])
def test_a_failed_demotion_does_not_stop_the_promotions(gate, capsys, error):
    """The failed move is no success in the log, and the promotions read the board again: what the
    failed sweep did is not known."""
    w = World(gate, {1: closed(1, 'COMPLETED'), 2: issue(2, col='Backlog', prs=[9])}, {9: 'In Progress'})
    w.fail_move['ITEM1'] = error
    assert gate.main(COMBINED) == 2
    assert w.moves == [('ITEM2', 'Active')] and w.boards == 2
    assert 'active-gate error: --sweep: ' in capsys.readouterr().err
    assert 'DEMOTED' not in open(gate.LOG).read()


def test_a_failed_board_read_of_the_sweep_does_not_stop_the_promotions(gate):
    w = World(gate, {2: issue(2, col='Backlog', prs=[9])}, {9: 'In Progress'})
    fails = [RuntimeError('HTTP 502')]

    def board():
        if fails:
            raise fails.pop()
        return w.board()
    gate.project_items = board
    assert gate.main(COMBINED) == 2
    assert w.moves == [('ITEM2', 'Active')]


def test_a_failed_promotion_is_an_error_after_the_demotions(gate, capsys):
    w = World(gate, {1: closed(1, 'COMPLETED'), 2: issue(2, col='Backlog', prs=[9])}, {9: 'In Progress'})
    w.fail_move['ITEM2'] = RuntimeError('HTTP 502')
    assert gate.main(COMBINED) == 2
    assert w.moves == [('ITEM1', 'Done')]
    assert capsys.readouterr().err == 'active-gate error: --promote-missing: RuntimeError: HTTP 502\n'


def test_a_failed_batch_is_read_one_by_one(gate):
    w = World(gate, {n: issue(n, col='Backlog', prs=[9]) for n in (1, 2)}, {9: 'In Progress'})

    def batch(nums):
        raise RuntimeError('Could not resolve to an Issue')
    gate.fetch_issues = batch
    assert gate.main(COMBINED) == 0
    assert w.moves == [('ITEM1', 'Active'), ('ITEM2', 'Active')]


def test_a_second_run_moves_nothing(gate):
    w = World(gate, *STATE_MATRIX['a full board'][:3])
    gate.main(COMBINED)
    w.moves.clear()
    gate.main(COMBINED)
    assert w.moves == []


@pytest.mark.parametrize('argv', [['--promote-missing', '--sweep'], ['--promote-missing', '7'], [*COMBINED, '7'],
                                  ['--promote-missing', '--demote']])
def test_other_mixes_are_still_refused(gate, argv):
    w = World(gate, {}, {})
    assert gate.main(argv) == 2 and w.boards == 0


def test_the_batch_query_asks_each_issue_by_an_alias(gate):
    asked = []

    def gql(q, **v):
        asked.append(q)
        return {'repository': {f'i{n}': None if n == '3' else {'number': int(n)}
                               for n in re.findall(r'i\d+:issue\(number:(\d+)\)', q)}}
    gate.gql = gql
    assert gate.real_fetch_issues([1, 2, 3]) == {1: {'number': 1}, 2: {'number': 2}}
    assert len(asked) == 1 and 'mutation' not in asked[0] and asked[0].count('fragment F on Issue') == 1
    assert asked[0].count('{') == asked[0].count('}') and gate.ISSUE_Q.count('{') == gate.ISSUE_Q.count('}')


# -- the callers ----------------------------------------------------------------------------

OLD = 'active-gate: --promote-missing cannot mix with --sweep, --demote, or issue numbers\n'  # the text before #968


def gate_runs(ex, answers):
    """The active-gate runs of one merge; answers: {argv tuple: the exception it raises}."""
    runs = []

    def sh(argv):
        if argv[0].endswith('active-gate'):
            runs.append(tuple(argv[1:]))
            if runs[-1] in answers:
                raise answers[runs[-1]]
        return '[]'
    ex.sh = sh
    ex.run(W.Action('merged', 540))
    return runs


@pytest.mark.parametrize('answers,want', [
    ({}, [activegate.COMBINED]),
    ({activegate.COMBINED: RuntimeError('HTTP 502')}, [activegate.COMBINED]),
    ({activegate.COMBINED: RuntimeError(OLD)}, [activegate.COMBINED, *activegate.SEPARATE]),
    ({activegate.COMBINED: RuntimeError(OLD), activegate.SWEEP: RuntimeError('HTTP 502')},
     [activegate.COMBINED, *activegate.SEPARATE]),
    ({activegate.COMBINED: subprocess.TimeoutExpired('active-gate', 1)}, [activegate.COMBINED, activegate.PROMOTE]),
])
def test_a_merge_runs_the_combined_gate_once(answers, want):
    ex = Fake(col='Human Review', full={'closingIssuesReferences': {'nodes': []}})
    assert gate_runs(ex, answers) == want
    assert ex.errors == [] and any('#540 merged: cascade' in d for d in ex.done)
    assert not any('cannot mix' in d for d in ex.done)
    failed = [a for a, e in answers.items() if 'cannot mix' not in str(e)]
    assert [d.split(':')[0] for d in ex.done if d.startswith('--')] == ['--sweep'] * len(failed)


def tick_run(tools):
    """active_pass of a tick; tools: {argv tuple: (rc, output)}."""
    t = tick.Tick.__new__(tick.Tick)
    t.dry, runs, t.said = False, [], []
    t.tool = lambda argv: runs.append(tuple(argv[1:])) or tools[runs[-1]]
    t.change = lambda line: t.said.append(line)
    t.note = lambda n, pane, line: t.said.append(line)
    t.active_pass()
    return runs, t.said


SWEPT = '#7 Issue x  card=Active\n        -> moved to Done (closed)\n'
PROMOTED = '  #8    Backlog          -> Active  y\n'
MOVED = ['#7 active-gate: Active moved to Done (closed)', 'active-gate: #8 Backlog -> Active y']


def test_the_tick_reports_the_moves_of_the_combined_run():
    runs, said = tick_run({activegate.COMBINED: (1, SWEPT + PROMOTED)})
    assert runs == [activegate.COMBINED] and said == MOVED


def test_the_tick_runs_the_two_passes_of_an_older_copy():
    runs, said = tick_run({activegate.COMBINED: (2, OLD), activegate.SWEEP: (1, SWEPT), activegate.PROMOTE: (0, PROMOTED)})
    assert runs == [activegate.COMBINED, *activegate.SEPARATE] and said == MOVED


def test_the_tick_reports_the_error_of_each_pass():
    err = 'active-gate error: --sweep: A: a\nactive-gate error: --promote-missing: B: b\n'
    runs, said = tick_run({activegate.COMBINED: (2, PROMOTED + err)})
    assert runs == [activegate.COMBINED]
    assert said == [MOVED[1], 'active-gate error: --sweep: A: a', 'active-gate error: --promote-missing: B: b']


# -- do_merged: the linked issues of the PR, from one query -----------------------------------

def linked(n, repo=W.REPO, labels=(), item='CARD', board_id=None):
    from tangentswarm import board
    nodes = [{'id': f'{item}{n}', 'project': {'id': board_id or board.DEFAULT.id},
              'fieldValueByName': {'name': 'Active'}}] if item else []
    return {'number': n, 'repository': {'nameWithOwner': repo}, 'projectItems': {'nodes': nodes},
            'labels': {'pageInfo': {'hasNextPage': False}, 'nodes': [{'name': x} for x in labels]}}


def merge(nodes, gql=None):
    ex = Fake(col='Human Review', full={'closingIssuesReferences': {'nodes': nodes}})
    ex.reads, ex.dropped = [], []
    plain = ex._g['gql']
    ex._g['gql'] = lambda q, **v: ex.reads.append(q) or (gql or plain)(q, **v)
    ex.card = lambda n: ex.reads.append(f'card {n}') or (f'READ{n}', 'Active')
    ex.drop_done_labels = lambda n, kind, repo=None: ex.dropped.append(n)
    ex.run(W.Action('merged', 540))
    ex.moved = [c[c.index('--id') + 1] for c in ex.calls if c[:3] == ['gh', 'project', 'item-edit']]
    return ex


def test_the_linked_issues_need_no_read_of_their_own():
    ex = merge([linked(1), linked(2, labels=['bug']), linked(3, labels=['Fast-Track'])])
    assert ex.moved == ['READ540', 'CARD1', 'CARD2', 'CARD3']
    assert [r for r in ex.reads if r.startswith('card')] == ['card 540']
    assert ex.dropped == [540, 3]  # donelabels.drop reads the issue again before it removes a label
    assert sum('closingIssuesReferences' in r for r in ex.reads) == 1


def test_a_linked_issue_with_no_card_on_this_board_is_not_moved():
    ex = merge([linked(1, item=None), linked(2, board_id='OTHER')])
    assert ex.moved == ['READ540'] and ex.errors == []
    assert sum(c[:3] == ['gh', 'issue', 'close'] for c in ex.calls) == 2


def test_a_cut_label_list_is_read_again():
    cut = linked(1)
    cut['labels']['pageInfo']['hasNextPage'] = True
    assert merge([cut]).dropped == [540, 1]


def test_a_refused_card_read_falls_back_to_the_plain_list():
    plain = {'repository': {'pullRequest': {'closingIssuesReferences': {'nodes': [
        {'number': 1, 'repository': {'nameWithOwner': W.REPO}}]}}}}

    def gql(q, **v):
        assert q.count('{') == q.count('}')
        if 'projectItems' in q and 'closingIssuesReferences' in q:
            raise RuntimeError('Resource not accessible by integration')
        return plain
    ex = merge(None, gql)
    assert 'READ1' in ex.moved and ex.dropped == [540, 1] and ex.errors == []


def test_a_rate_limited_read_is_not_tried_as_the_plain_list():
    asked = []

    def gql(q, **v):
        asked.append(q)
        raise gqlmeter.RateLimited('API rate limit exceeded')
    ex = Fake()
    ex._g['gql'] = gql
    with pytest.raises(gqlmeter.RateLimited):
        ex.closing_issues(540)
    assert len(asked) == 1
