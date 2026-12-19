"""tangentswarm #547: a worker window whose Claude exited by itself gets a park record (the last
screen and the session id), so that its session can be resumed. tmux, /proc and the session
files are fakes: no real pane is read."""
import contextlib

import pytest

from tangentswarm import parking, slots

# tangentswarm #538/#556: the worker trees here are bare scratch paths with no swarm marker (conftest)
pytestmark = pytest.mark.usefixtures('swarm_made_trees')

EXITED_PASS = parking.exited_pass  # conftest replaces the module's name with a no-op
SID = '9ef2d77c-8079-4b66-9267-c677ec95a5be'
TS = 'tangentcode/tangentswarm'
NOW = 1_800_000_000


def worktree(parent, name='platform.feat', branch='feat', sid=SID):
    """A worker worktree with a saved session transcript (when sid)."""
    w = parent / name
    (w / '.git').mkdir(parents=True)
    (w / '.git' / 'HEAD').write_text(f'ref: refs/heads/{branch}\n')
    if sid:
        t = parking.transcript(str(w), sid)
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text('{}\n')
    return str(w)


class Ops:
    """One tmux pane per row: {pane, window, cwd, cmd, agent, session, panes, dead}."""

    def __init__(self, *rows):
        self.rows = {r['pane']: dict(dict(cmd='bash', agent=None, session=parking.SESSION, panes=1, dead=0, activity=0), **r)
                     for r in rows}
        self.sent, self.second, self.before_lock = [], {}, None

    def tmux(self, *args):
        if args[0] == 'list-panes':
            return ''.join(f"{r['session']}\t{r['window']}\t{p}\t{r['dead']}\t{r['panes']}\t{r['activity']}\n"
                           for p, r in self.rows.items())
        self.sent.append(args)
        return ''

    def show(self, pane, fmt):
        r = self.rows[pane]
        return {'#{pane_current_command}': r['cmd'], '#{pane_current_path}': r['cwd'],
                '#{window_name}': r['window'], '#{pane_pid}': '9'}[fmt]

    def agent(self, pane):
        a = self.rows[pane]['agent']
        return (a, 4100) if a else (None, None)

    def second_claude(self, cwd):
        return self.second.get(cwd)

    def history(self, pane):
        return self.rows[pane].get('screen', f'\x1b[32m$ \x1b[0mlast screen of {pane}\n')

    def procs(self):
        return {}


@pytest.fixture
def parent(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    return tmp_path


def run(ops, **kw):
    said = []
    kw.setdefault('lock', lambda window: contextlib.nullcontext(True))
    kw.setdefault('now', NOW)
    return EXITED_PASS(ops=ops, out=said.append, excludes=[], **kw), said


def test_a_bash_only_worker_window_gets_a_park_row_with_its_screen_and_session(parent):
    """platform #735: Claude exited, the window ran a plain bash, and nothing recorded it."""
    wt = worktree(parent)
    ops = Ops(dict(pane='%378', window='mn-735-feat', cwd=wt))
    done, said = run(ops)
    assert done == ['%378'] and 'parked' in said[-1] and SID in said[-1]
    rec = parking.find(cwd=wt)
    assert rec['session'] == SID and rec['pane'] == '%378' and rec['window'] == 'mn-735-feat'
    assert rec['repo'] == slots.REPO and rec['branch'] == 'feat' and '#547' in rec['note']
    assert parking.resumable(rec)
    # tangentswarm #367: the last screen with its colors, and the record the status page lists
    assert open(rec['screen']).read() == '\x1b[32m$ \x1b[0mlast screen of %378\n'
    meta = parking.read_meta(rec['screen'].replace('.ansi', '.meta'))
    assert meta['session'] == SID and meta['window'] == 'mn-735-feat' and meta['worktree'] == wt
    assert ops.sent == []  # nothing is typed into the pane and nothing is killed


def test_a_project_6_worker_window_is_found_by_its_branch_for_the_resume(parent):
    wt = worktree(parent, 'tangentswarm.fix-x', 'fix-x')
    done, _ = run(Ops(dict(pane='%7', window='swarm-547-fix-x', cwd=wt + '/tests')))  # a sub-directory
    assert done == ['%7']
    rec = parking.find_of_pr(repo=TS, branch='fix-x')
    assert rec and rec['cwd'] == wt and rec['session'] == SID


@pytest.mark.parametrize('row, why', [
    (dict(cmd='claude', agent='claude'), 'a live Claude'),
    (dict(agent='claude'), 'a Claude under the shell'),
    (dict(cmd='vim'), 'a program in the foreground'),
    (dict(session='other'), 'another tmux session'),
    (dict(panes=2), 'a window with two panes'),
    (dict(dead=1), 'a dead pane'),
])
def test_a_pane_that_is_not_an_exited_worker_is_left_alone(parent, row, why):
    wt = worktree(parent)
    done, _ = run(Ops(dict(dict(pane='%1', window='mn-735-feat', cwd=wt), **row)))
    assert done == [] and parking.read_rows() == [], why


def test_a_shell_outside_a_worker_worktree_is_left_alone(parent, tmp_path_factory):
    other = worktree(tmp_path_factory.mktemp('elsewhere'))                 # not under ~/ver
    main = worktree(parent, 'platform', 'main')                            # the main checkout
    done, _ = run(Ops(dict(pane='%1', window='scratch', cwd=other), dict(pane='%2', window='plat', cwd=main)))
    assert done == [] and parking.read_rows() == []


def test_no_saved_session_means_no_park_row(parent):
    wt = worktree(parent, sid=None)
    done, _ = run(Ops(dict(pane='%1', window='mn-735-feat', cwd=wt)))
    assert done == [] and parking.read_rows() == []


def test_a_window_that_is_parked_already_gets_no_second_row(parent):
    wt = worktree(parent)
    ops = Ops(dict(pane='%1', window='mn-735-feat', cwd=wt))
    assert run(ops)[0] == ['%1']
    assert run(ops)[0] == []                       # the same pass again: one row, not two
    assert len(parking.read_rows()) == 1
    parking.mark_live(wt, 'resumed')               # it was resumed, and then it exited again
    assert run(ops)[0] == ['%1'] and [r['event'] for r in parking.read_rows()] == ['park', 'live', 'park']


def test_a_slots_json_parked_record_of_the_worktree_counts_as_parked(parent):
    wt = worktree(parent)
    with slots.update() as st:
        st['parked']['735'] = dict(session=SID, pane='%1', worktree=wt, branch='feat')
    done, _ = run(Ops(dict(pane='%1', window='mn-735-feat', cwd=wt)))
    assert done == [] and parking.read_rows() == []


def test_another_claude_in_the_worktree_means_no_park(parent):
    wt = worktree(parent)
    ops = Ops(dict(pane='%1', window='mn-735-feat', cwd=wt))
    ops.second[wt] = f'another Claude is live in {wt} (pid 77)'
    done, _ = run(ops)
    assert done == [] and parking.read_rows() == []


def test_a_failed_screen_save_records_no_park_and_the_next_pass_tries_again(parent):
    """Class 3: no screen, no park row. The failed pass leaves nothing that says "parked"."""
    wt = worktree(parent)
    ops = Ops(dict(pane='%1', window='mn-735-feat', cwd=wt, screen=''))  # an empty capture
    done, said = run(ops)
    assert done == [] and parking.read_rows() == [] and 'not parked' in said[-1]
    ops.rows['%1']['screen'] = 'a screen\n'
    assert run(ops)[0] == ['%1'] and parking.find(cwd=wt)


def test_a_claude_resumed_between_the_first_read_and_the_lock_is_not_parked(parent):
    """Class 1: the pane is read again under its lock. A resume that started meanwhile wins."""
    wt = worktree(parent)
    ops = Ops(dict(pane='%1', window='mn-735-feat', cwd=wt))

    @contextlib.contextmanager
    def lock(window):
        ops.rows['%1'].update(cmd='claude', agent='claude')  # swarm-revive started Claude here
        yield True
    done, said = run(ops, lock=lock)
    assert done == [] and parking.read_rows() == [] and 'its foreground is claude' in said[-1]


def test_a_window_whose_resume_lock_is_held_is_skipped(parent):
    wt = worktree(parent)
    done, said = run(Ops(dict(pane='%1', window='mn-735-feat', cwd=wt)),
                     lock=lambda window: contextlib.nullcontext(False))
    assert done == [] and parking.read_rows() == [] and 'holds it' in said[-1]


def test_the_same_branch_in_two_repos_gives_two_records(parent):
    """Class 4: the park row is keyed by its worktree and names its repo."""
    a = worktree(parent, 'platform.fix-x', 'fix-x', sid=SID)
    b = worktree(parent, 'tangentswarm.fix-x', 'fix-x', sid=SID.replace('9', '8'))
    done, _ = run(Ops(dict(pane='%1', window='mn-5-fix-x', cwd=a), dict(pane='%2', window='swarm-5-fix-x', cwd=b)))
    assert done == ['%1', '%2']
    assert parking.find_of_pr(repo=slots.REPO, branch='fix-x')['cwd'] == a
    assert parking.find_of_pr(repo=TS, branch='fix-x')['cwd'] == b


def test_a_dry_run_records_nothing(parent):
    wt = worktree(parent)
    done, said = run(Ops(dict(pane='%1', window='mn-735-feat', cwd=wt)), dry=True)
    assert done == [] and parking.read_rows() == [] and said[-1].startswith('would park %1')


def test_a_window_with_recent_activity_waits(parent):
    """A launch may be starting its Claude there, or a person types in it."""
    wt = worktree(parent)
    ops = Ops(dict(pane='%1', window='mn-735-feat', cwd=wt, activity=NOW - parking.EXITED_QUIET + 1))
    assert run(ops)[0] == [] and parking.read_rows() == []
    ops.rows['%1']['activity'] = NOW - parking.EXITED_QUIET
    assert run(ops)[0] == ['%1']


def test_the_park_row_of_an_exited_worker_names_the_pr_of_its_window(parent, monkeypatch):
    """tangentswarm #718: the timeline of the status page reads the PR of the park row."""
    from tangentswarm import board
    got = []
    monkeypatch.setattr(parking, '_event', lambda event, **kw: got.append((event, kw)))
    monkeypatch.setattr(board, 'window_code', lambda repo: 'cd' if repo == slots.REPO else None)
    worktree(parent)
    worktree(parent, name='platform.other', branch='other', sid='0ef2d77c-8079-4b66-9267-c677ec95a5be')
    ops = Ops(dict(pane='%378', window='cd-735-feat', cwd=str(parent / 'platform.feat')),
              dict(pane='%379', window='cd-736-not-its-branch', cwd=str(parent / 'platform.other')))
    done, _ = run(ops)
    assert sorted(done) == ['%378', '%379']
    assert sorted((kw['actor'], kw['pr'], kw['repo']) for e, kw in got if e == 'park') == [
        ('cd-735-feat', 735, slots.REPO), ('cd-736-not-its-branch', None, slots.REPO)]
