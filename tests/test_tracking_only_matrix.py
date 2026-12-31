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
        assert q in (tracking.CARD_Q, tracking.NODE_Q), q[:80]
        if self.fail:
            raise RuntimeError('GitHub is down')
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
    monkeypatch.setattr(blocked, 'read_item', lambda *a: it)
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
