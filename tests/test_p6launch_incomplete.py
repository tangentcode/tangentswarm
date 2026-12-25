"""A Project 6 launch that fails after its PR is kept and launched again (tangentswarm #372).
Every GitHub, git, tmux and Claude call is a fake: no network in these tests."""
import pytest

from tangentswarm import p6launch as L

from test_p6launch import METH, SLUG, TITLE, TS, World


def refusing(name, branch):
    raise RuntimeError('REFUSING: /home/x/ver/tangentswarm has uncommitted changes')


def failing_start(window, wt, path):
    raise RuntimeError('tmux: no server')


def creates(w):
    return [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]


# -- the worktree comes before the draft PR --------------------------------------------------

def test_a_worktree_that_cannot_be_made_leaves_no_pr_no_card_and_no_held_record(tmp_path):
    """The incident of 2026-12-07: the sync refused, and 22 empty draft PRs stayed in In Progress."""
    w = World(tmp_path)
    lz = w.launcher()
    lz._worktree = refusing
    with pytest.raises(RuntimeError, match='REFUSING'):
        lz.run()
    assert creates(w) == [] and w.moves() == [] and w.starts == []
    assert not [a for a in w.gh if a[:3] == ['gh', 'project', 'item-add']]
    assert L.held() == {}  # no PR: the issue stays in Backlog, and the pull launches it again
    assert SLUG in w.remote  # only the pushed start branch, which a run again reuses
    w.tips[SLUG] = 'Start work on tangentswarm #98'
    notes = w.launcher().run()
    assert not [a for a in w.gits if a[0] == 'push'][1:]  # pushed once, reused
    assert len(creates(w)) == 1 and w.worktrees == [('tangentswarm', SLUG)] and len(w.starts) == 1
    assert notes[-1].startswith('started Claude')


# -- a launch incomplete is kept and launched again -------------------------------------------

def test_a_start_that_fails_after_the_pr_is_kept_with_its_fail_count_and_a_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'INCOMPLETE_TRIES', 3)
    monkeypatch.setattr(L, 'INCOMPLETE_WAIT', 900)
    w = World(tmp_path, start=failing_start)
    import time
    t0 = time.time()
    with pytest.raises(RuntimeError, match='no server'):
        w.launcher().run()
    assert len(creates(w)) == 1  # the PR is there, with no worker
    rec = L.held()[f'{TS}#98']
    assert rec['fails'] == 1 and rec['not_before'] >= t0 + 900 and 'launch incomplete: PR #108' in rec['why']
    assert (TS, 98) in L.in_flight()  # the pull and the idle sweep do not start a second one


def test_a_launch_incomplete_is_queued_again_only_after_its_wait_with_its_fail_count(monkeypatch):
    L.hold(TS, 98, TITLE, now=1.0, fails=1, not_before=5000.0, why='launch incomplete')
    sent = []
    kw = dict(live=lambda: 0, flying=set, out=lambda s: None, submit=lambda op, cwd, **k: sent.append(k) or {})
    assert L.retry_held(now=4999.0, **kw) == ([], 1) and sent == []
    assert L.retry_held(now=5000.0, **kw) == ([f'{TS}#98'], 0)
    assert sent[0]['issue'] == 98 and sent[0]['fails'] == 1


def test_a_waiting_launch_incomplete_does_not_block_the_next_held_launch(monkeypatch):
    L.hold(TS, 1, 'first', now=1.0, fails=1, not_before=9e9)
    L.hold(TS, 2, 'second', now=2.0)
    sent = []
    L.retry_held(live=lambda: 0, flying=set, out=lambda s: None, now=100.0,
                 submit=lambda op, cwd, **k: sent.append(k['issue']) or {})
    assert sent == [2] and set(L.held()) == {f'{TS}#1'}


def test_execute_passes_the_fail_count_to_the_launcher():
    seen = {}

    class Fake:
        def __init__(self, repo, n, title, **kw):
            seen.update(kw)

        def run(self):
            return ['ok']
    L.execute({'repo': TS, 'issue': 98, 'title': TITLE, 'fails': 2}, launcher=Fake)
    assert seen['fails'] == 2


def test_the_fail_count_grows_and_after_the_last_try_the_launch_is_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'INCOMPLETE_TRIES', 3)
    w = World(tmp_path, start=failing_start)
    with pytest.raises(RuntimeError):
        w.launcher(fails=1).run()
    assert L.held()[f'{TS}#98']['fails'] == 2
    L.drop_held(TS, 98)  # retry_held takes the record off when it queues it again
    lz = w.launcher(fails=L.INCOMPLETE_TRIES - 1)
    with pytest.raises(RuntimeError):
        lz.run()
    assert L.held() == {}  # given up: the idle sweep finds the PR later
    assert 'not kept again' in lz.notes[-1]


def test_a_worktree_that_fails_on_a_run_again_of_an_open_pr_is_a_launch_incomplete(tmp_path):
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (77, 'Fixes #98')}, linked=[(77, SLUG, 'OPEN', TS)])
    lz = w.launcher()
    lz._worktree = refusing
    with pytest.raises(RuntimeError, match='REFUSING'):
        lz.run()
    assert creates(w) == [] and 'PR #77' in L.held()[f'{TS}#98']['why']


@pytest.mark.parametrize('err', [L.Deferred('slice full'), L.AtCap('cap')])
def test_a_hold_or_a_deferral_after_the_pr_is_not_a_fail(tmp_path, err):
    w = World(tmp_path)

    def stop(window, wt, path):
        raise err
    w._start = stop
    with pytest.raises(type(err)):
        w.launcher().run()
    assert 'fails' not in (L.held().get(f'{TS}#98') or {})


def test_a_launch_that_runs_clears_its_incomplete_record(tmp_path):
    L.hold(TS, 98, TITLE, fails=1, not_before=1.0, why='launch incomplete')
    World(tmp_path).launcher(fails=1).run()
    assert L.held() == {}


def test_a_cap_hold_keeps_the_fail_count(tmp_path):
    w = World(tmp_path)
    with pytest.raises(L.AtCap):
        w.launcher(fails=2, cap=lambda: 'at cap').run()
    assert L.held()[f'{TS}#98']['fails'] == 2


# -- duplicates and repos ---------------------------------------------------------------------

def test_a_duplicate_hold_keeps_the_first_place_and_the_highest_fail_count():
    L.hold(TS, 98, TITLE, now=1.0, fails=2, not_before=50.0)
    L.hold(TS, 98, TITLE, now=9.0, fails=1, not_before=60.0)
    rec = L.held()[f'{TS}#98']
    assert rec['at'] == 1.0 and rec['fails'] == 2 and rec['not_before'] == 60.0


def test_the_same_issue_number_in_two_repos_keeps_two_records():
    L.hold(TS, 98, 'a', fails=1, not_before=1.0)
    L.hold(METH, 98, 'b', fails=2, not_before=1.0)
    h = L.held()
    assert h[f'{TS}#98']['fails'] == 1 and h[f'{METH}#98']['fails'] == 2
    L.drop_held(TS, 98)
    assert set(L.held()) == {f'{METH}#98'}



# -- Codex on PR #379: a hold set by a person stops the run again ----------------------------

def held_world(tmp_path, cols, labels=()):
    """An open PR #77 of the issue on its branch; the PR card's column at each read of it."""
    from tangentswarm import board
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (77, 'Fixes #98')}, linked=[(77, SLUG, 'OPEN', TS)],
              pr_col=board.IN_PROGRESS)
    cols = list(cols)
    gql = w.gql

    def read(q, owner, name, n):
        d = gql(q, owner, name, n)
        if n == 77:
            if cols:
                w.pr_col = cols.pop(0)
                d = gql(q, owner, name, n)
            d['repository']['issueOrPullRequest']['labels'] = {'nodes': [{'name': x} for x in labels]}
        return d
    w.gql = read
    return w


@pytest.mark.parametrize('col', ['Needs Input', 'Blocked', 'Done', 'Canceled'])
def test_a_retry_of_a_pr_in_a_hold_column_makes_and_starts_nothing(tmp_path, col):
    from tangentswarm import sweep
    assert col in sweep.HOLD_COLS
    L.hold(TS, 98, TITLE, fails=1, not_before=1.0, why='launch incomplete')
    w = held_world(tmp_path, [col] * 10)
    notes = w.launcher(fails=1).run()
    assert w.worktrees == [] and w.moves() == [] and w.starts == [] and creates(w) == []
    assert f'held on purpose (its card is in {col})' in notes[-1]
    assert L.held() == {}  # not a fail: no retry of a held PR


@pytest.mark.parametrize('label', ['blocked', 'Blocked'])
def test_a_retry_of_a_pr_with_a_hold_label_makes_and_starts_nothing(tmp_path, label):
    w = held_world(tmp_path, [], labels=(label,))
    notes = w.launcher(fails=1).run()
    assert w.worktrees == [] and w.moves() == [] and w.starts == []
    assert f'it has the label {label.lower()}' in notes[-1]


def test_a_retry_of_a_pr_with_a_parked_label_starts_its_worker(tmp_path):
    """tangentswarm #870: the GitHub label `parked` is no hold."""
    w = held_world(tmp_path, [], labels=('parked',))
    w.launcher(fails=1).run()
    assert len(w.starts) == 1


def test_a_hold_set_during_the_steps_stops_the_card_move(tmp_path):
    from tangentswarm import board
    # read 1: before the worktree (In Progress); read 2: before the card move (Needs Input)
    w = held_world(tmp_path, [board.IN_PROGRESS, board.NEEDS_INPUT])
    notes = w.launcher().run()
    assert w.worktrees == [('tangentswarm', SLUG)] and w.moves() == [] and w.starts == []
    assert 'no card move' in notes[-1]


def test_a_hold_set_after_the_card_move_stops_the_start(tmp_path):
    from tangentswarm import board
    # the reads of PR #77: before the worktree, before the card move, in cards(), before the start
    w = held_world(tmp_path, [board.IN_PROGRESS, board.IN_PROGRESS, board.IN_PROGRESS, board.NEEDS_INPUT])
    notes = w.launcher().run()
    assert w.starts == [] and 'no start' in notes[-1]


def test_a_pr_with_no_hold_is_launched_again(tmp_path):
    w = held_world(tmp_path, [], labels=('bug',))
    w.launcher(fails=1).run()
    assert w.worktrees == [('tangentswarm', SLUG)] and len(w.starts) == 1


def test_a_hold_on_purpose_takes_the_held_first_start_mark_off(tmp_path):
    """tangentswarm #388 marks a PR whose first start the gate held. When a person then holds
    the PR on purpose, no start waits any more: the mark and its label come off."""
    L.mark_held_pr(TS, 77, 98, 'cap', branch=SLUG)
    w = held_world(tmp_path, ['Needs Input'] * 10)
    w.launcher(fails=1).run()
    assert L.held(L.held_prs_file()) == {} and w.starts == []
    assert ['gh', 'api', '-X', 'DELETE', f'repos/{TS}/issues/77/labels/{L.HELD_LABEL}'] in w.gh
