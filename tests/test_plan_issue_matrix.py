"""tangentswarm #982: a plan issue that only groups child issues never becomes launchable work.

Classes checked (AGENTS.md): 1 (the issue is read again right before a sweep move and a launch),
3 (a failed read moves nothing, and the next sweep does it), 4 (the same number in two repos), 5
(an older body edit changes nothing) and 6 (a refused launch gives back its mark and held record).

State matrix: each column the issue sweep reads, for a plan and for real work, with and without
an open PR; Project 4 and Project 6 for the pickers, the launchers and the approval move."""
import json

import pytest

from test_approved_active_matrix import Gh, edits, move, run
from test_board_fold_matrix import BL, Hub, issue, issue_ev
from test_slots import issue_nodes, pr_node
from test_watchdog import T0, Rig, _snap, snap_node

from tangentswarm import board, boardcache, boards, launcher, p6merge, slots, tslaunch, umbrella as U, watchdog as WD

TS = 'tangentcode/tangentswarm'
B6 = board.for_repo(TS)
# the form of platform #1415: a full ticket whose last section lists the children
PLAN = ("## Goal\n\nThe hourly full CI finishes in 5 minutes.\n\n## Approach\n\nOption 1.\n\n"
        "## Child issues\n\n- #1416 change-based test selection (the main child)\n- #1417 vitest uses all 4 CPUs\n")
WORK = "## Goal\n\nThis is the main child of #1415.\n\n## Tests\n\n- #1366 shows the run time.\n"


def gh(bodies):
    """umbrella._gh: {(repo, n): body, or an exception}; the reads are kept in .reads."""
    def call(argv):
        repo, n = argv[2].removeprefix('repos/').split('/issues/')
        n = int(n)
        call.reads.append((repo, n))
        body = bodies.get((repo, n), WORK)
        if isinstance(body, Exception):
            raise body
        return json.dumps({'number': n, 'body': body})
    call.reads = []
    return call


# -- what a plan is --------------------------------------------------------------------------

@pytest.mark.parametrize('body, native, want', [
    (PLAN, 0, True),
    (PLAN.replace('\n', '\r\n'), 0, True),                       # an edit in the browser
    ('### Sub-issues:\n1. [ ] tangentcode/platform#12', 0, True),
    ('## Child tickets (in order)\n* [#12](https://github.com/o/r/issues/12) x', 0, True),
    ('## Child issues\n### First\n- https://github.com/o/r/issues/12', 0, True),
    ('', 3, True),                                               # only native sub-issues
    ('## Tickets\n- #12\n- #13', 2, True),
    (WORK, 0, False),
    (WORK, 2, False),                                            # real work with sub-issues
    ('', 0, False),
    (None, 0, False),
    ('## Child issues\n\nNone.', 0, False),
    ('## Child issues\n\nNone.\n\n## Related\n- #12', 0, False),   # the list is in another section
    ('## Child issues should copy labels\n- #12', 0, False),
    ('```\n## Child issues\n- #12\n```\nFix the parser.', 0, False),
    ('<!--\n## Child issues\n- #12\n-->\nFix it.', 0, False),
    ('> ## Child issues\n> - #12\n\nFix it.', 0, False),
])
def test_is_plan(body, native, want):
    assert U.is_plan({'body': body, 'subIssuesSummary': {'total': native}}) is want
    assert U.is_plan({'body': body, 'sub_issues_summary': {'total': native}}) is want


# -- the hourly sweep ------------------------------------------------------------------------

@pytest.mark.parametrize('col', WD.ISSUE_SWEEP_COLS)
@pytest.mark.parametrize('body, closes, moved', [
    (PLAN, [], False), (WORK, [], True), (WORK, [1415], False), (PLAN, [1415], False)])
def test_the_sweep_moves_real_work_to_backlog_and_leaves_a_plan(monkeypatch, col, body, closes, moved):
    monkeypatch.setattr(U, '_gh', gh({(WD.REPO, 1415): body}))
    r = Rig([snap_node(1415, col, kind='Issue'), snap_node(9, board.IN_PROGRESS, closes=closes)])
    out = r.w.sweep_pass(_snap(r), T0)
    assert r.moves == ([('ITEM1415', board.BACKLOG)] if moved else [])
    assert len(r.incidents) == len(r.moves)
    if not closes and not moved:
        assert out == [f'#1415 stays in {col}: {WD.REPO}#1415 is a plan that only groups child issues: '
                       'no worker and no PR']


def test_a_failed_read_leaves_the_card_and_the_next_sweep_moves_it(monkeypatch):
    bodies = {(WD.REPO, 1): RuntimeError('HTTP 502')}
    monkeypatch.setattr(U, '_gh', gh(bodies))
    r = Rig([snap_node(1, board.ACTIVE, kind='Issue'), snap_node(2, board.ACTIVE, kind='Issue')])
    out = r.w.sweep_pass(_snap(r), T0)
    assert r.moves == [('ITEM2', board.BACKLOG)] and 'not read (RuntimeError: HTTP 502' in out[0]
    bodies[(WD.REPO, 1)] = WORK
    r.w.sweep_pass(_snap(r), T0)
    assert ('ITEM1', board.BACKLOG) in r.moves


# -- the pickers -----------------------------------------------------------------------------

def p4_snap(*rows):
    """A board snapshot of Backlog issues: rows of (number, body)."""
    nodes = issue_nodes([(n, board.BACKLOG) for n, _ in rows])
    for node, (_, body) in zip(nodes, rows):
        node['content'].update(body=body, updatedAt='2026-12-29T10:00:00Z')
    return {'at': 1000.0, 'issues': nodes, 'prs': [pr_node(90, [])]}


def test_the_project_4_picker_leaves_a_plan_out():
    snap = p4_snap((1415, PLAN), (1416, WORK))
    assert [i['number'] for i in slots.backlog_issues(snap, prs={}, now=0)] == [1416]


def test_the_project_6_picker_leaves_a_plan_out_and_follows_a_body_edit(monkeypatch):
    monkeypatch.setattr(p6merge, '_BACKLOG', {})
    hub = Hub(issue(7, BL), issue(8, BL))

    def picks():
        return [i['number'] for i in p6merge.cached_backlog(hub, B6)]

    def edit(t, body):
        event, p = issue_ev(8, 'edited', t, title='t', body=body)
        boards.note_event(event, dict(p, changes={'body': {'from': 'x'}}))
    assert picks() == [7, 8]
    edit(20, PLAN)
    assert picks() == [7]
    edit(10, WORK)  # class 5: an older edit that comes late
    assert picks() == [7]
    edit(30, WORK)
    assert picks() == [7, 8] and hub.boards == 1


def test_the_project_4_snapshot_follows_a_body_edit(tmp_path):
    path = tmp_path / 'snap.json'
    path.write_text(json.dumps(p4_snap((1415, WORK))))

    def edit(at, body, n=1415):
        ops = boardcache.ops_for('issues', {
            'action': 'edited', 'changes': {'body': {'from': 'x'}}, 'repository': {'full_name': slots.REPO},
            'issue': {'number': n, 'body': body, 'updated_at': at}})
        assert [boardcache.patch(op, path) for op in ops] == [True]
        return [i['number'] for i in slots.backlog_issues(json.loads(path.read_text()), prs={}, now=0)]
    assert edit('2026-12-29T11:00:00Z', PLAN) == []
    assert edit('2026-12-29T10:30:00Z', WORK) == []  # class 5
    assert edit('2026-12-29T12:00:00Z', WORK) == [1415]
    edit('2026-12-29T12:00:00Z', PLAN, n=5)  # not on the board: no board read for it
    assert not json.loads(path.read_text()).get('stale')


def test_the_board_reads_ask_for_what_is_plan_needs():
    for q in (boardcache.ISSUE_FIELDS, p6merge.ISSUES_Q, tslaunch.ITEM_Q):
        assert ' body ' in q and 'subIssuesSummary{total}' in q


# -- the launchers: a fresh read, also when the picker saw no plan ---------------------------

def test_a_project_4_launch_of_a_plan_makes_nothing_and_frees_its_mark(monkeypatch):
    monkeypatch.setattr(U, '_gh', gh({(launcher.REPO, 1415): PLAN}))
    monkeypatch.setattr(launcher.Launcher, 'make', lambda *a, **k: pytest.fail('a plan got a worker'))
    for req in ({}, {'cloud': True}):
        slots.launch_mark([1415])
        res = launcher.execute(dict(req, issue=1415, title='t'))
        assert res['ok'] and 'is a plan' in res['blocked'] and '1415' not in slots.load()['launching']


def test_a_project_6_launch_of_a_plan_makes_nothing_and_drops_its_held_record(tmp_path, monkeypatch):
    from test_tslaunch import World
    dropped = []
    monkeypatch.setattr(tslaunch, 'drop_held', lambda repo, n, path=None: dropped.append((repo, n)))
    w = World(tmp_path)
    lz = w.launcher()
    read = lz.node
    monkeypatch.setattr(lz, 'node', lambda n: dict(read(n), body=PLAN))
    with pytest.raises(U.Plan):
        lz.run()
    assert w.writes() == [] and w.starts == [] and dropped == [(TS, 98)]


# -- the approval move Active -> Backlog -------------------------------------------------------

@pytest.mark.parametrize('b, repo, other', [(board.DEFAULT, slots.REPO, TS), (B6, TS, slots.REPO)], ids=['P4', 'P6'])
def test_an_approved_plan_stays_in_active_and_the_same_number_elsewhere_does_not(monkeypatch, b, repo, other):
    fake = gh({(repo, 5): PLAN})
    monkeypatch.setattr(U, '_gh', fake)
    g = Gh()
    g.issue(repo, 5)
    run(g, move(b, board.DISCUSS))
    assert edits(g) == [] and fake.reads == [(repo, 5)]
    g.issue(other, 5)  # class 4
    run(g, move(board.for_repo(other), board.DISCUSS))
    assert len(edits(g)) == 1
