"""tangentswarm #592: `claude --resume` works in a worktree where Claude ran, also when the swarm
recorded no session. So the resume path of a Project 6 PR finds the session from the newest
transcript of its worktree when no park row names it. A park row stays the first source.

The three cases: a park row, a transcript only, neither. tmux, /proc and the session files are
fakes (the Ops of test_parking_exited): no real pane is read."""
import contextlib

import pytest

from tangentswarm import parking, slots, sweep
from test_parking_exited import NOW, SID, TS, Ops, worktree

pytestmark = pytest.mark.usefixtures('swarm_made_trees')

ADOPT = parking.adopt_of_pr  # conftest replaces the module's name with a no-op
PLAT = slots.REPO
OTHER = SID.replace('9', '8')


def free(window):
    return contextlib.nullcontext(True)


def adopt(ops, repo=TS, branch='fix-x', **kw):
    kw.setdefault('lock', free)
    kw.setdefault('now', NOW)
    return ADOPT(repo, branch, ops=ops, excludes=[], **kw)


@pytest.fixture
def parent(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    return tmp_path


@pytest.fixture
def wired(monkeypatch):
    """The callers' adopt_of_pr is the real one, on the fake panes of wired.ops."""
    box = type('Box', (), {'ops': Ops()})()
    monkeypatch.setattr(parking, 'adopt_of_pr', lambda repo, branch, **kw: adopt(box.ops, repo, branch, **kw))
    return box


def p6_window(parent, sid=SID, pane='%7', **row):
    wt = worktree(parent, 'tangentswarm.fix-x', 'fix-x', sid=sid)
    return wt, Ops(dict(dict(pane=pane, window='swarm-592-fix-x', cwd=wt), **row))


# -- the three cases --------------------------------------------------------------------------------

def test_a_park_row_stays_the_first_source(parent):
    """Case 1: the row names another session than the newest transcript. The row wins."""
    wt, ops = p6_window(parent)
    t = parking.transcript(wt, OTHER)
    t.write_text('{}\n')
    parking.append('park', session=OTHER, pane='%7', window='swarm-592-fix-x', cwd=wt, branch='fix-x', repo=TS)
    assert adopt(ops) is None and adopt(ops, dry=True) is None
    assert [r['session'] for r in parking.read_rows()] == [OTHER]
    assert parking.find_of_pr(repo=TS, branch='fix-x')['session'] == OTHER


def test_a_transcript_only_window_gets_a_park_row_with_the_found_session(parent):
    """Case 2 (mn-125): a shell window, no park row, and a transcript of the worktree."""
    wt, ops = p6_window(parent)
    row = adopt(ops)
    assert row['session'] == SID and row['pane'] == '%7' and row['cwd'] == wt and row['event'] == 'park'
    rec = parking.find_of_pr(repo=TS, branch='fix-x')
    assert rec['session'] == SID and parking.resumable(rec)
    assert open(rec['screen']).read().endswith('last screen of %7\n')    # the last screen, as a planned park
    assert parking.read_meta(rec['screen'].replace('.ansi', '.meta'))['session'] == SID
    assert ops.sent == []                                                # nothing is typed into the pane
    assert adopt(ops) is None and len(parking.read_rows()) == 1          # twice: one row


def test_no_row_and_no_transcript_gives_nothing(parent):
    """Case 3 (bvm-81): Claude never ran in the worktree."""
    _, ops = p6_window(parent, sid=None)
    assert adopt(ops) is None and adopt(ops, dry=True) is None and parking.read_rows() == []


def test_a_dry_look_names_the_session_and_writes_nothing(parent):
    wt, ops = p6_window(parent)
    rec = adopt(ops, dry=True)
    assert rec['session'] == SID and rec['cwd'] == wt and parking.read_rows() == []


def test_the_newest_transcript_is_the_found_session(parent):
    import os
    wt, ops = p6_window(parent)
    new = parking.transcript(wt, OTHER)
    new.write_text('{}\n')
    os.utime(parking.transcript(wt, SID), (NOW - 100, NOW - 100))
    os.utime(new, (NOW, NOW))
    assert adopt(ops)['session'] == OTHER


def test_a_worktree_named_after_the_branch_is_found_on_a_copy_branch(parent):
    """#168: the worker sits on fix-x-v2 in the folder named after the PR branch."""
    wt = worktree(parent, 'tangentswarm.fix-x', 'fix-x-v2')
    assert adopt(Ops(dict(pane='%7', window='swarm-592-fix-x', cwd=wt)))['cwd'] == wt


# -- what is never adopted --------------------------------------------------------------------------

@pytest.mark.parametrize('row, why', [
    (dict(cmd='claude', agent='claude'), 'a live Claude'),
    (dict(agent='claude'), 'a Claude under the shell'),
    (dict(cmd='vim'), 'a program in the foreground'),
    (dict(session='other'), 'another tmux session'),
    (dict(panes=2), 'a window with two panes'),
    (dict(dead=1), 'a dead pane'),
    (dict(activity=NOW - parking.EXITED_QUIET + 1), 'a window with activity just now: a launch may start its Claude'),
])
def test_a_window_that_is_not_an_exited_worker_is_not_adopted(parent, row, why):
    _, ops = p6_window(parent, **row)
    assert adopt(ops) is None and parking.read_rows() == [], why


def test_a_slots_json_record_of_the_worktree_comes_first(parent):
    wt, ops = p6_window(parent)
    with slots.update() as st:
        st['parked']['592'] = dict(session=OTHER, pane='%7', worktree=wt, branch='fix-x')
    assert adopt(ops) is None and parking.read_rows() == []


def test_the_same_branch_in_another_repo_is_not_adopted(parent):
    """Class 4: branch fix-x of platform is not the worker of tangentswarm's fix-x."""
    plat = worktree(parent, 'platform.fix-x', 'fix-x')
    ops = Ops(dict(pane='%1', window='mn-592-fix-x', cwd=plat))
    assert adopt(ops, repo=TS) is None and parking.read_rows() == []
    ts = worktree(parent, 'tangentswarm.fix-x', 'fix-x', sid=OTHER)
    ops = Ops(dict(pane='%1', window='mn-592-fix-x', cwd=plat), dict(pane='%2', window='swarm-592-fix-x', cwd=ts))
    assert adopt(ops, repo=TS)['cwd'] == ts and adopt(ops, repo=PLAT)['cwd'] == plat
    assert parking.find_of_pr(repo=TS, branch='fix-x')['session'] == OTHER
    assert parking.find_of_pr(repo=PLAT, branch='fix-x')['session'] == SID


def test_a_claude_started_between_the_look_and_the_lock_is_not_adopted(parent):
    """Class 1: the pane is read again under its locks. A resume that started meanwhile wins."""
    _, ops = p6_window(parent)

    @contextlib.contextmanager
    def lock(window):
        ops.rows['%7'].update(cmd='claude', agent='claude')
        yield True
    said = []
    assert adopt(ops, lock=lock, out=said.append) is None and parking.read_rows() == []
    assert 'its foreground is claude' in said[-1]


@pytest.mark.parametrize('name, branch, why', [
    ('platform.fix-x', 'fix-x', 'the same branch in another repo (class 4)'),
    ('tangentswarm.other', 'other', 'another branch of the same repo'),
])
def test_a_shell_that_went_to_another_worktree_before_the_lock_is_not_adopted(parent, name, branch, why):
    """Class 1 (Codex on PR #593): the pane is read again under its locks, and the second read
    must still be the worker of the PR. Else the row, and the wake after it, names another PR."""
    _, ops = p6_window(parent)
    other = worktree(parent, name, branch, sid=OTHER)

    @contextlib.contextmanager
    def lock(window):
        ops.rows['%7']['cwd'] = other                 # `cd` to another worker worktree
        yield True
    said = []
    assert adopt(ops, lock=lock, out=said.append) is None and parking.read_rows() == [], why
    assert 'not the worker that was asked for' in said[-1]


def test_the_wake_of_a_card_never_wakes_a_pane_that_went_to_another_worktree(parent, wired, monkeypatch):
    """The same race through parking.execute: no wake of the wrong worker, and no "resumed"."""
    _, ops = p6_window(parent)
    other = worktree(parent, 'platform.fix-x', 'fix-x', sid=OTHER)

    @contextlib.contextmanager
    def lock(window):
        ops.rows['%7']['cwd'] = other
        yield True
    monkeypatch.setattr(parking, 'adopt_of_pr', lambda repo, branch, **kw: adopt(ops, repo, branch, lock=lock, **kw))
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, *a, **kw: (None, 'no live Claude'))
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=592, branch='fix-x'), wake_fn=lambda p: 1 / 0)
    assert out['ok'] and 'nothing parked' in out['note'] and parking.read_rows() == []


def test_a_window_whose_resume_lock_is_held_is_not_adopted(parent):
    _, ops = p6_window(parent)
    assert adopt(ops, lock=lambda window: contextlib.nullcontext(False)) is None and parking.read_rows() == []


def test_a_failed_screen_save_writes_no_row_and_the_next_try_works(parent):
    """Class 3: no screen, no park row. Nothing says "parked" after the failed try."""
    _, ops = p6_window(parent, screen='')
    assert adopt(ops) is None and parking.read_rows() == []
    ops.rows['%7']['screen'] = 'a screen\n'
    assert adopt(ops)['session'] == SID


def test_adopt_safe_reads_a_failed_tmux_as_nothing_found(monkeypatch):
    monkeypatch.setattr(parking, 'adopt_of_pr', lambda repo, branch, **kw: 1 / 0)
    assert parking.adopt_safe(TS, 'fix-x') is None


# -- the resume paths use it ------------------------------------------------------------------------

def test_a_project_6_relay_resumes_the_found_session_then_sends(parent, wired):
    """No park row: the relay writes it from the transcript, wakes the pane and sends."""
    wt, wired.ops = p6_window(parent)
    live, told, woke = [], [], []

    def wake(pane):
        rec = parking.find(pane=pane)                 # the wake finds the row that was just written
        assert rec and rec['session'] == SID
        woke.append(pane)
        live.append(dict(cwd=wt, branch='fix-x', pane=pane))
        return True, 'resumed'
    ok, note = slots.tell_p6(TS, 592, 'fix-x', 'Coordinator: fix it', claudes=live,
                             tell=lambda p, t: told.append((p, t)), wake=wake)
    assert ok and woke == ['%7'] and told == [('%7', 'Coordinator: fix it')]


def test_a_project_6_relay_with_no_transcript_is_refused_as_before(parent, wired):
    _, wired.ops = p6_window(parent, sid=None)
    ok, note = slots.tell_p6(TS, 592, 'fix-x', 'go', claudes=[], tell=lambda p, t: 1 / 0, wake=lambda p: 1 / 0)
    assert not ok and 'no live Claude' in note and parking.read_rows() == []


def test_a_project_6_relay_uses_the_park_row_first(parent, wired):
    wt, wired.ops = p6_window(parent)
    parking.transcript(wt, OTHER).write_text('{}\n')
    parking.append('park', session=OTHER, pane='%9', window='swarm-592-fix-x', cwd=wt, branch='fix-x', repo=TS)
    woke = []
    slots.tell_p6(TS, 592, 'fix-x', 'go', claudes=[], tell=lambda p, t: 1 / 0,
                  wake=lambda p: woke.append(p) or (False, 'no ready prompt'))
    assert woke == ['%9'] and [r['session'] for r in parking.read_rows()] == [OTHER]


def test_swarm_revive_dry_run_names_the_found_session_and_writes_nothing(parent, wired):
    _, wired.ops = p6_window(parent)
    out = []
    rc = slots.revive_p6(TS, 592, 'fix', dry=True, out=out.append, branch_of=lambda r, n: 'fix-x', claudes=[])
    assert rc == 0 and SID in out[-1] and '%7' in out[-1] and parking.read_rows() == []
    _, wired.ops = p6_window(parent / 'none', sid=None)
    rc = slots.revive_p6(TS, 592, 'fix', dry=True, out=out.append, branch_of=lambda r, n: 'fix-x', claudes=[])
    assert rc == 1 and 'no parked session' in out[-1]


def test_swarm_revive_resumes_the_found_session(parent, wired):
    wt, wired.ops = p6_window(parent)
    live, told, out = [], [], []

    def wake(pane):
        live.append(dict(cwd=wt, branch='fix-x', pane=pane))
        return True, 'resumed'
    rc = slots.revive_p6(TS, 592, 'Codex P1', out=out.append, branch_of=lambda r, n: 'fix-x', claudes=live,
                         tell=lambda p, t: told.append((p, t)), wake=wake)
    assert rc == 0 and told == [('%7', 'Codex P1')]
    assert parking.find_of_pr(repo=TS, branch='fix-x')['session'] == SID


def test_the_wake_of_a_card_that_came_back_uses_the_found_session(parent, wired, monkeypatch):
    _, wired.ops = p6_window(parent)
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, *a, **kw: (None, 'no live Claude'))
    woke = []
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=592, branch='fix-x'),
                          wake_fn=lambda pane: woke.append(pane) or (True, 'resumed'))
    assert out == {'ok': True, 'note': 'resumed'} and woke == ['%7']
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=593, branch='other'), wake_fn=lambda p: 1 / 0)
    assert out['ok'] and 'nothing parked' in out['note']


def test_the_sweep_resumes_a_found_session_and_starts_a_worker_with_none(parent, wired):
    c = dict(repo=TS, n=592, branch='fix-x')
    wt, wired.ops = p6_window(parent, sid=None)
    assert not sweep.p6_can_resume(c)                   # neither: a worker start
    t = parking.transcript(wt, SID)
    t.parent.mkdir(parents=True)
    t.write_text('{}\n')
    assert sweep.p6_can_resume(c) and parking.read_rows() == []   # a transcript: a resume; the look writes nothing
    assert not sweep.p6_can_resume(dict(c, repo=PLAT))  # class 4
