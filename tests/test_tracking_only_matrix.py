"""tangentswarm #1017: a tracking-only board. The swarm leaves each card alone that has no `swarm`
label, and handles a card with the label as on any other board. Every GitHub, git and tmux call is
a fake: no network.

State matrix: a tracking-only board, a normal board and a manager board; the card with and without
the label; an issue and a PR (its own label, or the label of an issue that it closes); each issue
column and each PR column. The feature flag of this change is tracking_only (on and off).

Classes checked (AGENTS.md): 1 (the label is removed between the pull and the launch, and between the
read and the move of the column sweep), 3 and 6 (a failed label read launches nothing, and a refused
launch drops its held record), 4 (the same number in a tracking-only repo and in a normal repo) and
5 (a label event for an issue that is closed)."""
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tangentswarm import autosit, blocked, blockers, board, boards, colsweep, p6merge, readymerge, readysweep
from tangentswarm import runalerts, selfparked, sitting, sweep, tracking, tslaunch, webhook as W
from test_autosit import node as autosit_node
from test_colsweep import Fake as ColFake, issue as col_issue, pr as col_pr
from test_selfparked_matrix import Ops
from test_sitting import Gql as BoardGql, node as sit_node
from test_tslaunch import World
from test_tslaunch_pr import PRWorld

VID, TS = 'tangentcode/avo-demos', 'tangentcode/tangentswarm'
B6 = board.for_repo(TS)
HEAD = 'c' * 40
T0 = 1_900_000_000
ON, OFF = (tracking.LABEL,), ()


def make_board(tracking_only=True, flow='swarm', repo=VID, number=13, **kw):
    # the option ids of Project 6: the fakes of the other test files use them
    return board.Board(number, B6.id, B6.status_field, dict(B6.option), [repo], False, flow=flow,
                       tracking_only=tracking_only, **kw)


def use(monkeypatch, b):
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, B6, b])
    return b


@pytest.fixture
def vid(monkeypatch):
    return use(monkeypatch, make_board())


def names(labels):
    return {'nodes': [{'name': x} for x in labels]}


class Labels:
    """A fake gql for the label reads of tracking.py: {(repo, n): labels} and {(repo, n): labels
    of the closed issues}."""

    def __init__(self, own=None, closes=None, nodes=None, fail=False):
        self.own, self.closes, self.nodes, self.fail, self.reads = own or {}, closes or {}, nodes or {}, fail, []

    def item(self, k):
        if k not in self.own and k not in self.closes:
            return None
        return {'labels': names(self.own.get(k, ())),
                'closingIssuesReferences': {'nodes': [{'labels': names(x)} for x in self.closes.get(k, ())]}}

    def __call__(self, q, **v):
        assert q in (tracking.CARD_Q, tracking.NODE_Q, tracking.ITEM_Q), q[:80]
        if self.fail:
            raise RuntimeError('GitHub is down')
        if q == tracking.ITEM_Q:  # the item id of card #7 is I7
            k = (VID, int(v['id'].lstrip('I')))
            self.reads.append(k)
            return {'node': {'content': self.item(k)}}
        k = self.nodes[v['id']] if q == tracking.NODE_Q else (f"{v['owner']}/{v['name']}", v['n'])
        self.reads.append(k)
        return {'node': self.item(k)} if q == tracking.NODE_Q else {'repository': {'issueOrPullRequest': self.item(k)}}


# -- the config -------------------------------------------------------------------------------

def test_the_flag_and_the_icon_come_from_the_board_entry():
    d = dict(number=13, id='P', status_field='F', repos=[VID], staging=False, options={})
    b = board._board(dict(d, tracking_only=True), {}, False)
    assert b.tracking_only and b.card_icon == 'triangle' and b.swarm_flow
    assert board._board(dict(d, tracking_only=True, card_icon='play'), {}, False).card_icon == 'play'
    plain = board._board(d, {}, False)
    assert not plain.tracking_only and plain.card_icon == 'square'


@pytest.mark.parametrize('kw', [dict(tracking_only='yes'), dict(card_icon='star')])
def test_a_wrong_value_is_refused(kw):
    with pytest.raises(ValueError, match=next(iter(kw))):
        make_board(**{'tracking_only': True, **kw})


def test_tracking_only_is_refused_with_staging():
    with pytest.raises(ValueError, match='staging'):
        board.Board(13, 'P', 'F', {}, [VID], True, tracking_only=True)


# -- the rule ---------------------------------------------------------------------------------

@pytest.mark.parametrize('own, closes, alone', [
    ((), [], True), (('bug',), [('docs',)], True), (ON, [], False), (('Swarm',), [], False),
    ((), [('bug',), ON], False)])
def test_a_card_is_opted_in_by_its_own_label_or_by_an_issue_it_closes(vid, own, closes, alone):
    g = Labels({(VID, 5): own}, {(VID, 5): closes})
    assert tracking.read_alone(g, vid, VID, 5) is alone


def test_an_item_that_is_not_found_is_left_alone_and_a_failed_read_raises(vid):
    assert tracking.read_alone(Labels(), vid, VID, 5) is True
    with pytest.raises(RuntimeError):
        tracking.read_alone(Labels(fail=True), vid, VID, 5)


@pytest.mark.parametrize('b', [B6, make_board(False), make_board(False, flow='manager'), None])
def test_a_board_without_the_flag_costs_no_read(b):
    g = Labels(fail=True)
    assert tracking.read_alone(g, b, VID, 5) is False and tracking.node_alone(g, b, 'X') is False


# -- the pull ---------------------------------------------------------------------------------

def rec(n, col, labels, b, repo=VID):
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': b.option[col]},
            'content': {'__typename': 'Issue', 'number': n, 'state': 'OPEN', 'title': f't{n}', 'body': '',
                        'labels': names(labels), 'repository': {'nameWithOwner': repo}}}


PULL_MATRIX = [(track, col, labels, col == board.BACKLOG and (not track or labels == ON))
               for track in (True, False) for col in (board.TRIAGE, board.BACKLOG, board.ACTIVE, board.NEEDS_INPUT)
               for labels in (OFF, ON)]


@pytest.mark.parametrize('track, col, labels, pulled', PULL_MATRIX)
def test_the_pull_takes_only_an_opted_in_backlog_card(track, col, labels, pulled):
    b = make_board(track)
    rows = p6merge._backlog_rows({'I5': rec(5, col, labels, b)}, b, False)
    assert [r['number'] for r in rows] == ([5] if pulled else [])


@pytest.mark.parametrize('b, want', [(make_board(), [6]), (make_board(False), [5, 6]),
                                     (make_board(False, flow='manager'), [])])
def test_pull_all_launches_only_what_the_board_allows(b, want):
    def gql(q, **v):
        assert q == p6merge.ISSUES_Q
        nodes = [rec(5, board.BACKLOG, OFF, b), rec(6, board.BACKLOG, ON, b)]
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
    seen = []

    def read(g, x):
        seen.extend(p6merge.backlog_issues(g, x, slow=False))
        return []  # the launch has its own tests
    p6merge.pull_all(gql, boards=[b], read=read, live=lambda: 0, inflight=lambda: set())
    assert sorted({r['number'] for r in seen}) == want


# -- the launch ------------------------------------------------------------------------------

class VidWorld(World):
    """test_tslaunch.World on a repo of the board under test."""

    def __init__(self, tmp_path, **kw):
        super().__init__(tmp_path, repo=VID, **kw)


@pytest.mark.parametrize('col', [board.BACKLOG, board.ACTIVE])
def test_an_unlabeled_card_never_gets_a_worker_or_a_pr(tmp_path, vid, col):
    w = VidWorld(tmp_path, issue_col=col)
    with pytest.raises(blockers.Blocked, match='tracking-only'):
        w.launcher().run()
    assert w.writes() == [] and w.starts == [] and w.worktrees == []


def test_a_labeled_backlog_card_is_launched_as_on_any_board(tmp_path, vid):
    w = VidWorld(tmp_path, labels=ON)
    w.launcher().run()
    assert len(w.starts) == 1
    assert [a[:3] for a in w.gh].count(['gh', 'pr', 'create']) == 1
    assert (('ISSUE98', vid.option[board.ACTIVE])) in w.moves()


def test_a_label_removed_after_the_pull_stops_the_launch_and_drops_its_held_record(tmp_path, vid, monkeypatch):
    """Classes 1 and 6: a launch that was held goes through the same check again."""
    dropped = []
    monkeypatch.setattr(tslaunch, 'drop_held', lambda *k: dropped.append(k))
    w = VidWorld(tmp_path, labels=ON)
    launcher = w.launcher()
    w.labels = []
    with pytest.raises(tracking.TrackingOnly):
        launcher.run()
    assert dropped == [(VID, 98)] and w.starts == []


def test_a_label_removed_during_the_steps_stops_the_worker_start(tmp_path, vid):
    w = VidWorld(tmp_path, labels=ON)
    real = w.worktree

    def worktree(name, branch):
        w.labels = []
        return real(name, branch)
    w.worktree = worktree
    try:
        w.launcher().run()
    except Exception:
        pass  # only the start matters here
    assert w.starts == []


def test_a_failed_label_read_launches_nothing(tmp_path, vid):
    w = VidWorld(tmp_path, labels=ON)
    real = w.gql

    def gql(q, **v):
        if q == tracking.CARD_Q:
            raise RuntimeError('GitHub is down')
        return real(q, **v)
    w.gql = gql
    with pytest.raises(RuntimeError, match='GitHub is down'):
        w.launcher().run()
    assert w.writes() == [] and w.starts == []


@pytest.mark.parametrize('labels, starts', [(OFF, 0), (ON, 1)])
def test_a_pr_launch_needs_the_opt_in_too(tmp_path, monkeypatch, labels, starts):
    monkeypatch.setattr(B6, 'tracking_only', True)  # the fakes of PRWorld know only Project 6
    w = PRWorld(tmp_path, pr_labels=labels)
    if starts:
        w.pr_launcher().run()
    else:
        with pytest.raises(tracking.TrackingOnly):
            w.pr_launcher().run()
    assert len(w.starts) == starts


def test_the_launch_check_keys_the_card_by_its_repo(vid):
    """Class 4: #98 of a normal repo is not #98 of the tracking-only repo."""
    g = Labels({(VID, 98): OFF, (TS, 98): OFF})
    tracking.check(g, B6, TS, 98)
    with pytest.raises(tracking.TrackingOnly):
        tracking.check(g, vid, VID, 98)
    assert g.reads == [(VID, 98)]


# -- the board read: every pass that reads the snapshot (sanity, watchdog, parking, gates) ----

def pr_card(n, col, b, own=(), closes=(), repo=VID):
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': b.option[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': False,
                        'headRefName': f'b{n}', 'headRefOid': HEAD, 'repository': {'nameWithOwner': repo},
                        'labels': names(own), 'closingIssuesReferences': {'nodes': [
                            {'number': 90 + n, 'state': 'OPEN', 'repository': {'nameWithOwner': repo},
                             'labels': names(x)} for x in closes]}}}


@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.NEEDS_INPUT])
@pytest.mark.parametrize('track', [True, False])
def test_the_snapshot_has_only_the_opted_in_prs(col, track, monkeypatch):
    b = use(monkeypatch, make_board(track))
    nodes = [pr_card(1, col, b), pr_card(2, col, b, own=ON), pr_card(3, col, b, closes=[ON]), pr_card(4, col, b, closes=[('x',)])]

    def gql(q, **v):
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
    want = [2, 3] if track else [1, 2, 3, 4]
    assert sorted(p['number'] for p in boards.snapshot(gql, b, max_age=0).get(col, [])) == want
    item = {x['id']: x for x in nodes}
    for x in nodes:
        got = boards.item_card(lambda q, **v: {'node': item[v['id']]}, b, x['id'])
        assert (got != (None, None)) is (x['content']['number'] in want)


def test_the_ready_sweep_reads_no_unlabeled_pr(vid):
    nodes = [pr_card(1, board.READY, vid), pr_card(2, board.READY, vid, closes=[ON])]

    def gql(q, **v):
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
    cls = next(c for c in vars(readysweep).values() if isinstance(c, type) and hasattr(c, 'staged_in'))
    s = cls.__new__(cls)
    s._ready, s._gql, s.b = None, gql, vid
    assert [p['number'] for p in s.ready()] == [2]


# -- the merge gates --------------------------------------------------------------------------

def test_no_merge_and_no_ready_of_a_pr_that_is_not_opted_in(vid):
    g = Labels({(VID, 7): OFF})
    for trigger in ('done', 'merge-ready'):
        r = p6merge.P6Merge(VID, 7, HEAD, trigger, gql=g, sh=lambda a: pytest.fail(f'ran {a}')).run()
        assert r['merged'] is False and 'tracking-only' in r['why']
    r = p6merge.P6Merge(VID, 7, HEAD, 'done', gql=g, sh=lambda a: pytest.fail(f'ran {a}')).ready_draft()
    assert r['ready'] is False and 'tracking-only' in r['why']


def test_the_ready_merge_refuses_a_pr_that_is_not_opted_in(vid):
    m = readymerge.ReadyMerge(VID, 7, head=HEAD, gql=Labels({(VID, 7): OFF}), sh=lambda a: pytest.fail(f'ran {a}'),
                              ex=object(), sleep=lambda s: None)
    res = m.run()
    assert res['state'] == 'refused' and 'tracking-only' in json.dumps(res)


# -- Codex on PR #1034, P1: the label is read again right before each action --------------------

MERGE_HEAD = 's' * 40


class OptOut(Labels):
    """The label of (VID, 7) is there for the first `after` reads, then a person removes it."""

    def __init__(self, after):
        super().__init__({(VID, 7): ON})
        self.after = after

    def __call__(self, q, **v):
        if len(self.reads) >= self.after:
            self.own[(VID, 7)] = OFF
        return super().__call__(q, **v)


def ready_merge(labels, reads, monkeypatch):
    """test_readymerge.make on the vid repo, with the label reads answered by labels."""
    import test_readymerge as RM
    from tangentswarm import mergesuite
    m = RM.make(reads, repo=VID, head=MERGE_HEAD)
    real = m.gql
    m.gql = lambda q, **v: labels(q, **v) if q == tracking.CARD_Q else real(q, **v)
    m.plain = False
    readymerge.note_staged(VID, 7, MERGE_HEAD, board.READY)
    monkeypatch.setattr(mergesuite, 'problem', lambda *a, **k: (None, None, None))
    return m


def merges(m):
    return [c for c in m.calls if c[:3] == ['gh', 'pr', 'merge']]


def vid_pr(**kw):
    import test_readymerge as RM
    return RM.pr(repo=VID, **kw)


def test_the_ready_merge_merges_an_opted_in_pr(vid, monkeypatch):
    m = ready_merge(Labels({(VID, 7): ON}), [vid_pr()], monkeypatch)
    assert m.run()['state'] == 'merged' and len(merges(m)) == 1


@pytest.mark.parametrize('after', [1, 2])
def test_a_label_removed_while_the_ready_merge_waits_stops_the_merge(vid, monkeypatch, after):
    """The scenario of the finding: mergeable is UNKNOWN, the merge waits, and the label goes away."""
    labels = OptOut(after)
    m = ready_merge(labels, [vid_pr(mergeable='UNKNOWN'), vid_pr()], monkeypatch)
    res = m.run()
    assert res['state'] == 'refused' and 'tracking-only' in json.dumps(res) and merges(m) == []
    assert len(labels.reads) == after + 1


def test_a_label_removed_before_a_send_back_stops_the_comment_and_the_move(vid, monkeypatch):
    m = ready_merge(Labels({(VID, 7): OFF}), [vid_pr()], monkeypatch)
    m.b = vid
    assert m.send_back('I7', 'a reason')['state'] == 'refused'
    assert m.calls == [] and m.ex.moves == []


def test_a_label_removed_during_the_conflict_relay_stops_the_move(vid, monkeypatch):
    """conflict_now runs before the relay and again before the move."""
    m = ready_merge(OptOut(1), [vid_pr(mergeable='CONFLICTING')], monkeypatch)
    m.b = vid
    assert m.conflict_now('I7', MERGE_HEAD, 'before the send-back')[1] is not None
    item, pr, why = m.conflict_now('I7', MERGE_HEAD, 'during the relay')
    assert pr is None and 'tracking-only' in why


@pytest.mark.parametrize('after, merged', [(1, False), (99, True)])
@pytest.mark.parametrize('suite', [True, False])
def test_the_done_merge_reads_the_label_again_on_every_repo(vid, monkeypatch, suite, after, merged):
    """Codex: the second read ran only where mergesuite.applies(repo) is true."""
    from tangentswarm import mergesuite
    pr = {'state': 'OPEN', 'headRefOid': HEAD, 'baseRefName': 'main'}
    monkeypatch.setattr(mergesuite, 'applies', lambda repo: suite)
    monkeypatch.setattr(mergesuite, 'problem', lambda *a, **k: (None, None, None))
    monkeypatch.setattr(p6merge.P6Merge, 'verify', lambda self: (pr, []))
    monkeypatch.setattr(p6merge.P6Merge, 'confirm_merged', lambda self: None)
    monkeypatch.setattr(p6merge.P6Merge, 'after_merge', lambda self, pr: None)
    monkeypatch.setattr(mergesuite, 'merging', lambda *a: contextlib.nullcontext())  # the wait for main
    ran = []
    m = p6merge.P6Merge(VID, 7, HEAD, 'done', gql=OptOut(after), sh=lambda a: ran.append(a) or '')
    m.tell = lambda *a, **k: pytest.fail('a wake of the bot')
    r = m.run()
    assert r['merged'] is merged and len(ran) == (1 if merged else 0)


def test_the_fresh_card_read_before_an_action_has_no_card_for_an_opted_out_pr(vid):
    """board.pr_card: the last read of the idle sweep, the parking, the hold and the Ready move."""
    labels = Labels({(VID, 7): ON})

    def gql(q, **v):
        if q == tracking.CARD_Q:
            return labels(q, **v)
        return {'repository': {'pullRequest': {'state': 'OPEN', 'isDraft': False, 'headRefOid': HEAD, 'projectItems': {
            'nodes': [{'id': 'I7', 'project': {'id': vid.id}, 'fieldValueByName': {
                'name': board.READY, 'optionId': vid.option[board.READY]}}]}}}}
    assert board.pr_card(gql, VID, 7)['item'] == 'I7'
    labels.own[(VID, 7)] = OFF
    assert board.pr_card(gql, VID, 7) is None


def test_a_label_removed_during_a_launch_stops_its_card_moves(tmp_path, vid):
    w = VidWorld(tmp_path, labels=OFF)
    with pytest.raises(tracking.TrackingOnly):
        w.launcher().move('PRITEM', board.IN_PROGRESS, 108, 'pr')
    assert w.moves() == []


def test_a_label_removed_during_the_wait_for_a_slot_makes_no_branch_and_no_pr(tmp_path, vid):
    w = VidWorld(tmp_path, labels=ON)

    def admit():
        w.labels = []
        return True, 'room'
    launcher = w.launcher()
    launcher._admit = admit
    with pytest.raises(tracking.TrackingOnly):
        launcher.run()
    assert w.writes() == [] and w.starts == []


def test_a_label_removed_during_a_webhook_action_stops_its_move(vid, monkeypatch):
    moved = []
    monkeypatch.setattr(board, '_move', lambda g, item, col, sh=None, b=None: moved.append(int(item[1:])))
    labels = Labels({(VID, 7): ON})
    ex = W.Executor(g={'gql': labels}, sh=lambda a: '')

    def handler(self, a):
        self.move(7, 'I7', board.READY)
        labels.own[(VID, 7)] = OFF
        self.move(7, 'I7', board.READY)
    monkeypatch.setattr(W.Executor, 'do_ready', handler)
    ex.run(W.Action('ready', 7, 'test', dict(repo=VID)))
    assert ex.errors == [] and moved == [7]
    monkeypatch.setattr(W.Executor, 'do_issue_closed', lambda self, a: self.move(7, 'I7', board.DONE))
    ex.run(W.Action('issue_closed', 7, 'test', dict(repo=VID)))  # the board sync needs no label
    assert moved == [7, 7]


def test_a_kept_wake_of_an_opted_out_card_moves_and_resumes_nothing(vid, monkeypatch):
    it = {'__typename': 'PullRequest', 'state': 'OPEN', 'labels': names(OFF), 'headRefOid': HEAD}
    monkeypatch.setattr(blocked, 'read_item', lambda *a, **k: it)
    note = blocked.next_step(VID, 7, [], HEAD, 'k', gql=Labels({(VID, 7): OFF}), move=lambda *a: pytest.fail('a move'),
                             resume=lambda *a: pytest.fail('a resume'), owner=lambda *a: pytest.fail('a wake'))
    assert 'tracking-only' in note


@pytest.mark.parametrize('labels, want', [(Labels({(VID, 7): OFF}), 'drop:'), (Labels({(VID, 7): ON}), None),
                                          (Labels(fail=True), 'wait:')])
def test_a_held_relay_goes_only_to_the_worker_of_an_opted_in_card(vid, labels, want):
    from tangentswarm import parking
    got = parking.pr_gate(VID, 7, state_fn=lambda r, n: 'OPEN', col_fn=lambda r, n: board.IN_PROGRESS, gql=labels)
    assert (got or '').startswith(want) if want else got is None


# -- Codex on PR #1034, round 2: the check sits in the one mover, asker and step read ------------

class Moves:
    """The board writes: board._move and board.make_draft are fakes, board.move_card is real."""

    def __init__(self, monkeypatch, fail=()):
        self.moves, self.drafts, self.fail = [], [], list(fail)
        monkeypatch.setattr(board, '_move', self.move)
        monkeypatch.setattr(board, 'make_draft', lambda n, repo, sh=None: self.drafts.append(n) or True)

    def move(self, g, item, col, sh=None, b=None):
        if self.fail:
            raise self.fail.pop(0)
        self.moves.append((item, col))


def test_a_label_removed_during_the_send_back_comment_stops_the_move(vid, monkeypatch):
    """The scenario of the finding, with the real Executor that ReadyMerge makes: run() never ran on it."""
    done, labels = Moves(monkeypatch), Labels({(VID, 7): ON})
    ran = []

    def sh(argv):
        ran.append(argv[:3])
        labels.own[(VID, 7)] = OFF  # a person removes the label while the comment is posted
        return ''
    ex = W.Executor(g={'gql': labels}, sh=sh)
    ex.repo, ex.board_ = VID, vid
    m = readymerge.ReadyMerge(VID, 7, head=MERGE_HEAD, gql=labels, sh=sh, ex=ex, sleep=lambda s: None)
    m.b = vid
    res = m.send_back('I7', 'a reason')
    assert ran == [['gh', 'pr', 'comment']]
    assert res['state'] == 'refused' and done.moves == [] and done.drafts == []


@pytest.mark.parametrize('labels, col, kw, moved', [
    (OFF, board.IN_PROGRESS, {}, False), (ON, board.IN_PROGRESS, {}, True), (OFF, board.READY, {}, False),
    (OFF, board.DONE, {}, True), (OFF, board.CANCELED, {}, True),         # GitHub closed it
    (OFF, board.TRIAGE, {'no_status': True}, True), (OFF, board.TRIAGE, {}, False),
    (OFF, board.ACTIVE, {'sync': True}, True)])                           # the board sync, or a person
@pytest.mark.parametrize('by_gh', [True, False])
def test_the_one_mover_reads_the_label(vid, monkeypatch, labels, col, kw, moved, by_gh):
    from tangentswarm import harmless
    done, g = Moves(monkeypatch), Labels({(VID, 7): labels})

    def sh(argv):  # a caller with g = {}: the read goes through gh
        q = next(a[6:] for a in argv if a.startswith('query='))
        return json.dumps({'data': g(q, id=next(a[3:] for a in argv if a.startswith('id=')))})
    go = lambda: board.move_card({} if by_gh else {'gql': g}, 'I7', col, sh, n=7, b=vid, repo=VID, **kw)  # noqa: E731
    if moved:
        go()
    else:
        with pytest.raises(harmless.Skip, match='not opted in'):
            go()
    assert done.moves == ([('I7', col)] if moved else []) and bool(done.drafts) is (moved and col in board.DRAFT_COLS)


def test_a_label_removed_during_the_wait_of_a_move_retry_stops_the_second_try(vid, monkeypatch):
    from tangentswarm import harmless
    labels = Labels({(VID, 7): ON})
    done = Moves(monkeypatch, fail=[RuntimeError('API rate limit exceeded')])
    monkeypatch.setattr(board, 'item_column', lambda *a, **k: board.AUTO_REVIEW)
    with pytest.raises(harmless.Skip, match='not opted in'):
        board.move_card({'gql': labels}, 'I7', board.READY, None, n=7, b=vid, repo=VID, expect=(board.AUTO_REVIEW,),
                        sleep=lambda s: labels.own.update({(VID, 7): OFF}))
    assert done.moves == [] and len(labels.reads) == 2


def test_a_move_whose_label_read_fails_does_not_happen(vid, monkeypatch):
    done = Moves(monkeypatch)
    with pytest.raises(RuntimeError, match='GitHub is down'):
        board.move_card({'gql': Labels(fail=True)}, 'I7', board.READY, None, n=7, b=vid, repo=VID)
    assert done.moves == []


def test_the_mover_reads_no_label_on_a_normal_board(monkeypatch):
    b, done = use(monkeypatch, make_board(False)), Moves(monkeypatch)
    board.move_card({'gql': Labels(fail=True)}, 'I7', board.READY, None, n=7, b=b, repo=VID)
    assert done.moves == [('I7', board.READY)]


def test_a_label_removed_after_the_move_of_an_action_stops_its_draft_and_relay(vid, monkeypatch):
    done, sent, labels = Moves(monkeypatch), [], Labels({(VID, 7): ON})
    ex = W.Executor(g={'gql': labels}, sh=lambda a: '')
    ex.give = lambda n, text: sent.append(n) or (True, 'sent')

    def handler(self, a):
        self.move(7, 'I7', board.AUTO_REVIEW)
        labels.own[(VID, 7)] = OFF
        self.draft(7)
        assert self.to_worker(7, 'go on')[0] is True  # nothing to wake a bot for
    monkeypatch.setattr(W.Executor, 'do_reject', handler)
    ex.run(W.Action('reject', 7, 'test', dict(repo=VID)))
    assert ex.errors == [] and done.moves == [('I7', board.AUTO_REVIEW)] and done.drafts == [] and sent == []


@pytest.mark.parametrize('labels, still, first, posts', [
    (ON, True, False, 1), (OFF, True, False, 0),
    (ON, False, False, 1),    # a handoff: its card can still be on its way to Auto Review
    (ON, False, True, 0)])    # guard_first: the caller's own guard counts
def test_the_one_asker_posts_only_for_an_opted_in_pr(vid, monkeypatch, tmp_path, labels, still, first, posts):
    from tangentswarm import codexrounds, ghretry, tick
    sent = []
    monkeypatch.setattr(ghretry, 'comment', lambda sh, repo, n, body, **kw: sent.append(body))
    full = {'headRefOid': HEAD, 'state': 'OPEN', 'commits': {'nodes': []}, 'comments': {'nodes': []},
            'reviews': {'nodes': []}}
    r = codexrounds.ask(7, HEAD, 'test', full, repo=VID, sh=lambda a: '', state=tick.State(tmp_path / 's.json'),
                        gql=Labels({(VID, 7): labels}), still=lambda: still, guard_first=first)
    assert len(sent) == posts and bool(r.get('posted')) is bool(posts)


@pytest.mark.parametrize('carry', [True, False])
@pytest.mark.parametrize('still, opts_out, tries', [
    (None, False, 2), (lambda: True, False, 2), (lambda: False, False, 1), (None, True, 1)])
def test_a_rate_limited_post_checks_the_guards_again_before_the_retry(vid, monkeypatch, tmp_path, carry, still,
                                                                     opts_out, tries):
    """Codex round 3: the carry branch rebound the name of the caller's guard, so the retry raised TypeError."""
    from tangentswarm import codexcarry, codexrounds, ghretry, tick
    monkeypatch.setattr(codexcarry, 'find', lambda *a, **k: ('b' * 40, 'pid', 'same patch') if carry
                        else (None, None, 'no earlier head'))
    labels, posts, logged = Labels({(VID, 7): ON}), [], []
    for name in ('log_carry', 'log_round'):
        monkeypatch.setattr(codexrounds, name, lambda *a, **k: logged.append(a) or 1)

    def sh(argv):
        if ghretry.comment_body(argv) is None:
            return f'open {HEAD}'
        posts.append(argv)
        if len(posts) == 1:
            raise RuntimeError('API rate limit exceeded')
        return ''

    def wait(s):
        if opts_out:
            labels.own[(VID, 7)] = OFF
    full = {'headRefOid': HEAD, 'state': 'OPEN', 'commits': {'nodes': []}, 'comments': {'nodes': []},
            'reviews': {'nodes': []}}

    def go():
        return codexrounds.ask(7, HEAD, 'test', full, repo=VID, sh=sh, state=tick.State(tmp_path / 's.json'),
                               gql=labels, still=still, sleep=wait)
    if tries == 2:
        assert go()['kind'] == ('carry' if carry else 'ask')
    else:
        with pytest.raises(ghretry.Stale):
            go()
    assert len(posts) == tries and len(logged) == tries - 1


def test_a_label_removed_before_the_post_of_the_ask_stops_it(vid, monkeypatch, tmp_path):
    from tangentswarm import codexrounds, ghretry, tick
    monkeypatch.setattr(ghretry, 'comment', lambda *a, **kw: pytest.fail('a post'))
    full = {'headRefOid': HEAD, 'state': 'OPEN', 'commits': {'nodes': []}, 'comments': {'nodes': []},
            'reviews': {'nodes': []}}
    r = codexrounds.ask(7, HEAD, 'test', full, repo=VID, sh=lambda a: '', state=tick.State(tmp_path / 's.json'),
                        gql=OptOut(1))
    assert r['posted'] is False and r['round'] is None


def blocked_pr(col, b, labels=()):
    return {'__typename': 'PullRequest', 'state': 'OPEN', 'headRefOid': HEAD, 'labels': names(labels),
            'comments': {'nodes': []}, 'closingIssuesReferences': {'nodes': [
                {'number': 5, 'state': 'OPEN', 'repository': {'nameWithOwner': VID}, 'labels': names(('blocked',))}]},
            'projectItems': {'nodes': [{'id': 'I7', 'project': {'id': b.id}, 'fieldValueByName': {
                'name': col, 'optionId': b.option[col]}}]}}


def test_a_label_removed_during_the_follow_comment_stops_the_blocked_label(vid, monkeypatch):
    labels, ran = Labels({(VID, 7): ON}), []
    monkeypatch.setattr(blocked, 'read_item', lambda *a, **k: blocked_pr(board.BLOCKED, vid, labels.own[(VID, 7)]))

    def sh(argv):
        ran.append(argv)
        labels.own[(VID, 7)] = OFF
        return ''
    r = blocked.follow_pr(VID, 7, gql=labels, sh=sh, move=lambda *a: pytest.fail('a move'))
    assert r['state'] == 'skip' and len(ran) == 1 and ran[0][4].endswith('/comments')


def test_a_label_removed_during_the_unblock_move_stops_the_resume(vid, monkeypatch):
    labels, moved = Labels({(VID, 7): ON}), []
    monkeypatch.setattr(blocked, 'read_item', lambda *a, **k: blocked_pr(board.BLOCKED, vid, labels.own[(VID, 7)]))

    def move(*a):
        moved.append(a)
        labels.own[(VID, 7)] = OFF
    note = blocked.next_step(VID, 7, [], HEAD, 'k', gql=labels, sh=lambda a: '[]', move=move,
                             resume=lambda *a: pytest.fail('a resume'))
    assert len(moved) == 1 and 'not resumed' in note


def test_a_blocker_on_a_tracking_only_board_is_still_read(vid, monkeypatch):
    """The guard is for the item that the step acts on, never for the item that blocks it."""
    monkeypatch.setattr(blocked, 'read_item', lambda *a, **k: {'__typename': 'Issue', 'state': 'CLOSED', 'labels': names(OFF)})
    assert blocked.blocker_states(Labels({(VID, 5): OFF}), [(VID, 5)]) == {(VID, 5): 'CLOSED'}


def test_a_label_removed_during_the_minbot_check_moves_and_records_nothing(vid, monkeypatch):
    import types
    from tangentswarm import advance, boardflow
    done, labels, said = Moves(monkeypatch), Labels({(VID, 7): OFF}), []
    card = {'number': 7, 'repo': VID, 'head': HEAD, 'item': 'I7', 'draft': False}
    monkeypatch.setattr(boards, 'item_card', lambda *a: (board.AUTO_REVIEW, card))
    monkeypatch.setattr(boards, 'review_route', lambda *a, **k: board.READY)
    monkeypatch.setattr(advance, 'codex_details', lambda *a, **k: {'headRefOid': HEAD})
    monkeypatch.setattr(boardflow, 'quiet', lambda *a: None)
    monkeypatch.setattr(boardflow, 'gate_fail', lambda *a: None)
    monkeypatch.setattr(readymerge, 'closing_problem', lambda d: None)
    monkeypatch.setattr(readymerge, 'note_staged', lambda *a: pytest.fail('a staged record'))
    adv = types.SimpleNamespace(g={'gql': labels}, dry=False, out=said.append)
    assert boardflow.minbot_repo(adv, 7, VID, card=card, details=({'headRefOid': HEAD}, False)) is False
    assert done.moves == [] and any('not opted in' in x for x in said)


@pytest.mark.parametrize('labels', [ON, OFF])
def test_a_person_moves_any_card_on_the_page(vid, monkeypatch, labels):
    from tangentswarm import status_api
    done = Moves(monkeypatch)
    cls = next(c for c in vars(status_api).values() if isinstance(c, type) and 'move' in vars(c) and 'gate' in dir(c))
    api = cls.__new__(cls)
    api.sh, api._cards = (lambda a: pytest.fail('a read')), {}
    api.move(vid, {'item': 'I7', 'number': 7, 'repo': VID, 'kind': 'issue'}, board.ACTIVE)
    assert done.moves == [('I7', board.ACTIVE)]


# -- Codex on PR #1034, P2: a label list that was cut does not decide ---------------------------

def cut(conn):
    return dict(conn, pageInfo={'hasNextPage': True, 'endCursor': 'c1'})


def cut_card(vid, where):
    x = pr_card(7, board.READY, vid, closes=[('bug',)])
    refs = x['content']['closingIssuesReferences']
    if where == 'labels of the issue':
        refs['nodes'][0]['labels'] = cut(refs['nodes'][0]['labels'])
    elif where == 'closing issues':
        x['content']['closingIssuesReferences'] = cut(refs)
    else:
        x['content']['labels'] = cut(x['content']['labels'])
    return x


@pytest.mark.parametrize('labels, seen', [(ON, True), (OFF, False)])
@pytest.mark.parametrize('where', ['labels of the issue', 'closing issues', 'labels of the PR'])
def test_a_cut_label_list_is_read_again_before_the_pr_is_hidden(vid, where, labels, seen):
    x, fresh = cut_card(vid, where), Labels({(VID, 7): OFF}, {(VID, 7): [labels]})

    def gql(q, **v):
        if q == tracking.CARD_Q:
            return fresh(q, **v)
        return {'node': x, 'organization': {'projectV2': {'items': {'nodes': [x], 'pageInfo': {'hasNextPage': False}}}}}
    assert bool(boards.snapshot(gql, vid, max_age=0).get(board.READY)) is seen
    assert (boards.item_card(gql, vid, 'I7') != (None, None)) is seen
    assert bool([c for c in sweep.read_cards(gql, vid)]) is seen


def test_a_failed_read_of_a_cut_list_is_no_answer(vid):
    x = cut_card(vid, 'closing issues')

    def gql(q, **v):
        if q == tracking.CARD_Q:
            raise RuntimeError('GitHub is down')
        return {'node': x}
    with pytest.raises(RuntimeError, match='GitHub is down'):
        boards.item_card(gql, vid, 'I7')


@pytest.mark.parametrize('last, alone', [(ON, False), (OFF, True)])
def test_a_pr_with_more_closing_issues_than_a_page_is_read_to_the_end(vid, last, alone):
    def gql(q, **v):
        refs = {'nodes': [{'number': 1, 'repository': {'nameWithOwner': VID}, 'labels': names(OFF)}]}
        if q == tracking.CARD_Q:
            return {'repository': {'issueOrPullRequest': {'labels': names(OFF), 'closingIssuesReferences': cut(refs)}}}
        assert q == boards.ROUTE_Q
        if v.get('c'):
            refs = {'nodes': [{'number': 2, 'repository': {'nameWithOwner': VID}, 'labels': names(last)}]}
        return {'repository': {'pullRequest': {'labels': names(OFF), 'closingIssuesReferences': refs if v.get('c') else cut(refs)}}}
    assert tracking.read_alone(gql, vid, VID, 7) is alone


# -- the checks that report a card ------------------------------------------------------------

def active(ops, d, now, b, labels):
    it = {'state': 'OPEN', 'labels': names(labels), 'projectItems': {'nodes': [
        {'id': 'I', 'project': {'id': b.id}, 'fieldValueByName': {
            'name': board.ACTIVE, 'optionId': b.option[board.ACTIVE]}}]}}
    return selfparked.active_pass(ops, [], {VID}, d, now, False, flying=set(), read=lambda *a: it,
                                  listed=lambda x: [(VID, 5)] if VID in x.repos else [])


@pytest.mark.parametrize('b, labels, told', [
    (make_board(), OFF, 0), (make_board(), ON, 1), (make_board(False), OFF, 1),
    (make_board(False, flow='manager'), OFF, 0)])
def test_an_active_issue_with_no_pr_is_reported_only_when_the_swarm_works_it(monkeypatch, b, labels, told):
    use(monkeypatch, b)
    ops, d = Ops(), {}
    active(ops, d, T0, b, labels)
    active(ops, d, T0 + selfparked.START_GRACE, b, labels)
    assert len(ops.pings) == told


def test_an_active_issue_that_is_opted_in_later_is_reported(vid):
    ops, d = Ops(), {}
    active(ops, d, T0, vid, OFF)
    t = T0 + selfparked.START_GRACE
    active(ops, d, t, vid, OFF)
    assert ops.pings == []
    active(ops, d, t + selfparked.REALERT, vid, ON)
    assert len(ops.pings) == 1


def with_labels(board_gql, labels):
    return lambda q, **v: labels(q, **v) if q in (tracking.CARD_Q, tracking.NODE_Q) else board_gql(q, **v)


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.TRIAGE, board.DISCUSS])
def test_sitting_reports_only_an_opted_in_card(vid, col):
    nodes = [sit_node(n, col, T0, kind='Issue', repo=VID, b=vid) for n in (5, 6)]
    g = with_labels(BoardGql({13: nodes}), Labels({(VID, 5): OFF, (VID, 6): ON}))
    assert [c['number'] for c in sitting.cards_from_board(g, vid)] == [6]


def test_sitting_still_leaves_an_untagged_triage_issue_of_a_manager_board_alone(monkeypatch):
    b = use(monkeypatch, make_board(False, flow='manager'))
    g = BoardGql({13: [sit_node(5, board.TRIAGE, T0, kind='Issue', repo=VID, b=b)]})
    assert sitting.cards_from_board(g, b) == []


def test_the_auto_review_check_reads_only_an_opted_in_pr(vid):
    nodes = [autosit_node(n, T0, repo=VID, b=vid) for n in (5, 6)]
    g = with_labels(BoardGql({13: nodes}), Labels({(VID, 5): OFF}, {(VID, 6): [ON]}))
    assert [p['number'] for p in autosit.prs_from_board(g, vid)] == [6]


def test_the_idle_sweep_reads_only_an_opted_in_pr(vid):
    nodes = [pr_card(5, board.IN_PROGRESS, vid), pr_card(6, board.IN_PROGRESS, vid, closes=[ON])]

    def gql(q, **v):
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
    assert [c['n'] for c in sweep.read_cards(gql, vid)] == [6]


def test_the_run_alert_pass_skips_a_tracking_only_board(vid, monkeypatch):
    read = []
    monkeypatch.setattr(runalerts, 'check', lambda repo, **kw: read.append(repo) or {})
    monkeypatch.setattr(runalerts, 'summary', lambda repo, r: repo)
    runalerts.sweep()
    assert VID not in read and TS in read


# -- the column sweep -------------------------------------------------------------------------

def sweep_columns(b, nodes, labels, tmp_path):
    f = ColFake(nodes, b)
    real = f.gql
    f.gql = lambda q, **v: labels(q, **v) if q == tracking.CARD_Q else real(q, **v)
    f.run(tmp=tmp_path / 'lock')
    return f


@pytest.mark.parametrize('labels, moved', [(OFF, False), (ON, True)])
def test_the_column_sweep_moves_an_open_issue_only_when_it_is_opted_in(vid, tmp_path, labels, moved):
    f = sweep_columns(vid, [col_issue(5, board.BLOCKED, repo=VID)], Labels({(VID, 5): labels}), tmp_path)
    assert bool(f.moves) is moved


def test_the_column_sweep_keeps_the_board_in_step_with_github(vid, tmp_path):
    """A new issue with no column goes to Triage and a closed issue goes to Done: no label is read."""
    f = sweep_columns(vid, [col_issue(5, None, repo=VID), col_issue(6, board.ACTIVE, 'CLOSED', 'COMPLETED', repo=VID)],
                      Labels(fail=True), tmp_path)
    assert sorted((n, to) for _, n, _, to in f.moves) == [(5, board.TRIAGE), (6, board.DONE)]


def test_a_label_removed_before_the_move_stops_it(vid, tmp_path):
    """Class 1: opted in at the board read, opted out at the read before the action."""
    labels = Labels({(VID, 5): ON})
    f = ColFake([col_issue(5, board.BLOCKED, repo=VID)], vid)
    real = f.gql

    def opt_out(_):
        labels.own[(VID, 5)] = OFF
    f.before_reread = opt_out
    f.gql = lambda q, **v: labels(q, **v) if q == tracking.CARD_Q else real(q, **v)
    f.run(tmp=tmp_path / 'lock')
    assert f.moves == []


def test_the_column_sweep_leaves_a_pr_card_that_is_not_opted_in(vid, tmp_path):
    f = sweep_columns(vid, [col_pr(5, board.BACKLOG, repo=VID)], Labels({(VID, 5): OFF}), tmp_path)
    assert f.moves == []


# -- the blocked passes -----------------------------------------------------------------------

@pytest.mark.parametrize('labels, state', [(('blocked',), 'no-hold'), (('blocked',) + ON, 'held')])
def test_a_blocked_card_is_lifted_only_when_it_is_opted_in(vid, monkeypatch, labels, state):
    it = {'__typename': 'Issue', 'state': 'OPEN', 'labels': names(labels), 'comments': {'nodes': []}}
    monkeypatch.setattr(blocked, 'read_item', lambda *a, **k: it)
    monkeypatch.setattr(blocked, 'native_states', lambda *a: {})
    assert blocked.check(VID, 5, gql=lambda *a, **k: {}, sh=lambda a: '')['state'] == state


# -- the webhook ------------------------------------------------------------------------------

def labeled(name, repo=VID, state='open'):
    return {'action': 'labeled', 'repository': {'full_name': repo}, 'label': {'name': name},
            'sender': {'login': 'tangentstorm'}, 'issue': {'number': 5, 'state': state, 'labels': [{'name': name}]}}


@pytest.mark.parametrize('payload, fills', [
    (labeled('swarm'), True), (labeled('Swarm'), True), (labeled('bug'), False),
    (labeled('swarm', state='closed'), False), (labeled('swarm', repo=TS), False)])
def test_the_label_event_asks_for_a_pull_on_a_tracking_only_board(vid, payload, fills):
    acts = W.classify('issues', payload)
    assert any(a.kind == 'fill' and a.args.get('on_board') for a in acts) is fills


KINDS = sorted(k[3:] for k in dir(W.Executor) if k.startswith('do_'))
GATED = [k for k in KINDS if k not in W.Executor.SYNC_KINDS]


def ran(kind, b, labels, monkeypatch, **args):
    """Did Executor.run(kind) reach its handler, for card #5 of board b with these labels?"""
    calls = []
    monkeypatch.setattr(W.Executor, f'do_{kind}', lambda self, a: calls.append(a.kind))
    ex = W.Executor(g={'gql': Labels({(VID, 5): labels}, nodes={'N5': (VID, 5)})}, sh=lambda a: '',
                    wake_post=lambda p: pytest.fail('a wake'))
    ex.run(W.Action(kind, 5 if 'node' not in args else None, 'test', dict(repo=VID, **args)))
    assert ex.errors == []
    return bool(calls)


@pytest.mark.parametrize('kind', KINDS)
def test_each_action_runs_only_for_an_opted_in_card_or_to_sync_the_board(vid, monkeypatch, kind):
    assert ran(kind, vid, OFF, monkeypatch) is (kind in W.Executor.SYNC_KINDS)
    assert ran(kind, vid, ON, monkeypatch)


@pytest.mark.parametrize('kind', ['approved_active', 'triage'])
def test_a_card_move_that_names_only_its_node_has_the_same_rule(vid, monkeypatch, kind):
    assert not ran(kind, vid, OFF, monkeypatch, node='N5', board=vid.number)
    assert ran(kind, vid, ON, monkeypatch, node='N5', board=vid.number)


def test_every_action_still_runs_on_a_normal_board(monkeypatch):
    b = use(monkeypatch, make_board(False))
    assert all(ran(k, b, OFF, monkeypatch) for k in KINDS)


def test_the_launcher_actions_are_gated():
    assert {'approved_active', 'draft', 'park', 'ready', 'p6merge', 'triage'} <= set(GATED)


@pytest.mark.parametrize('labels, moved', [(OFF, False), (ON, True)])
def test_a_pr_closed_without_a_merge_sends_only_an_opted_in_issue_back(vid, monkeypatch, labels, moved):
    """The list of closing issues can come without labels (the fallback read): the label is read by itself."""
    from tangentswarm import kept
    settled = []
    monkeypatch.setattr(kept, 'settle', lambda gql, repo, n, *a, **kw: settled.append((repo, n)) or 'moved')
    ex = W.Executor(g={'gql': Labels({(VID, 5): labels})}, sh=lambda a: '')
    ex.repo, ex.board_ = VID, vid
    monkeypatch.setattr(ex, 'stale', lambda *a: False)
    monkeypatch.setattr(ex, 'closing_issues', lambda n: [{'number': 5, 'repository': {'nameWithOwner': VID}}])
    monkeypatch.setattr(ex, 'card_direct', lambda n: ('I5', board.ACTIVE))
    monkeypatch.setattr(ex, 'end_holds', lambda n: None)
    ex.do_closed_issue(W.Action('closed_issue', 7, 'closed', dict(repo=VID)))
    assert settled == ([(VID, 5)] if moved else [])


@pytest.mark.parametrize('labels, wakes', [(OFF, False), (ON, True)])
def test_a_new_issue_wakes_the_manager_bot_only_when_it_is_opted_in(vid, monkeypatch, labels, wakes):
    ex = W.Executor(g={'gql': Labels()}, sh=lambda a: '')
    ex.repo, ex.board_ = VID, vid
    read = []
    monkeypatch.setattr(ex, 'triage_issue', lambda n: {'state': 'OPEN', 'labels': names(labels)})
    monkeypatch.setattr(ex, 'card_direct', lambda n: read.append(n) or ('I5', board.BACKLOG))
    ex.triage_wake(5, 'opened')
    assert bool(read) is wakes  # the step after the rule: the card read right before the wake


# -- the status page --------------------------------------------------------------------------

def test_the_page_config_has_the_flag_and_the_icon(tmp_path):
    cfg = tmp_path / 'config.toml'
    cfg.write_text(f'''[project]
number = 4
[[boards]]
number = 13
id = "P13"
status_field = "F13"
repos = ["{VID}"]
staging = false
tracking_only = true
[boards.options]
"Backlog" = "o1"
''')
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, str(root / 'web' / 'server' / 'dump_boards.py')], capture_output=True, text=True,
                       timeout=60, env={**os.environ, 'TANGENTSWARM_CONFIG': str(cfg), 'TANGENTSWARM_SRC': str(root)})
    got = {b['number']: b for b in json.loads(r.stdout)['boards']}
    assert (got[13]['tracking_only'], got[13]['card_icon']) == (True, 'triangle')
    assert (got[4]['tracking_only'], got[4]['card_icon']) == (False, 'square')
