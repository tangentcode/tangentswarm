"""State matrix (tangentswarm #243) for the fast park pass that swarm-promoted runs (#367).

promoted.Promoter.park_idle_workers runs parking.fast_pass every FAST_EVERY s. The pass reads
no board: no column, no label, no card. So the cells it can reach are the worktree kind
(Project 4 platform, Project 6 tangentswarm or methodology, not a worker), the feature flag
SWARM_PARK_FAST (on, off) and the Claude (idle, working). Each column state (empty, partly
full, full) and a human-review PR at the head of Ready lead to the same rows: the board_state
column runs every row under each of them, with a board that fails on any read."""
import pytest

from tangentswarm import board, parking, promoted, slots

from pairwise import each

# tangentswarm #538: the worker trees here are bare paths and scratch repos (conftest)
pytestmark = pytest.mark.usefixtures('swarm_made_trees')

NOW = 1_800_000_000
BLANK = 'blank'


class Ops:
    """One Claude (pid 4100) in pane %55 of the agents session, idle for an hour."""

    def __init__(self, cwd, working):
        self.cwd, self.working = cwd, working

    def tmux(self, *args):
        if args[0] == 'list-panes':
            return f"agents\tw-55\t%55\t0\t1\t{NOW - 3600}\n"
        return ''

    def agent(self, pane):
        return 'claude', 4100

    def cwd_of(self, pid):
        return self.cwd

    def age(self, pid):
        return 3600.0

    def procs(self):
        t = {4100: dict(ppid=1, comm='claude', cmd='claude', ticks=0)}
        if self.working:
            t[4200] = dict(ppid=4100, comm='bash', cmd='bash -c pytest', ticks=0)
        return t

    def raw(self, pane):
        return BLANK

    def plain(self, raw):
        return raw

    def blank(self, raw):
        return raw == BLANK

    def blocking(self, raw):
        return False

    def footer_tasks(self, raw):
        return ''

    def sleep(self, s):
        pass


def no_board(*a, **k):
    raise AssertionError('the fast park pass must not read the board')


BOARD_STATES = ['empty', 'partly full', 'full', 'human-review at the head of Ready']

# (worktree kind, worktree dir name, flag on, Claude working, parked)
ROWS = [
    ('Project 6', 'tangentswarm.fix-x', True, False, True),
    ('Project 6', 'tangentswarm.fix-x', True, True, False),
    ('Project 6', 'tangentswarm.fix-x', False, False, False),
    ('Project 6 methodology', 'methodology.fix-y', True, False, True),
    ('Project 4', 'platform.fix-z', True, False, True),
    ('Project 4', 'platform.fix-z', True, True, False),
    ('Project 4', 'platform.fix-z', False, False, False),
    ('not a worker', 'notes', True, False, False),
]


@pytest.mark.parametrize('board_state, kind, name, flag, working, parked',  # a read of the board fails
                         [(state, *row) for state, row in each(BOARD_STATES, ROWS)])
def test_the_fast_park_matrix(tmp_path, monkeypatch, board_state, kind, name, flag, working, parked):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    monkeypatch.setattr(board, 'flow_repos', lambda: ['tangentcode/tangentswarm', 'tangentcode/methodology'])
    for fn in ('card_of', 'column_of', 'items', 'project_items'):
        if hasattr(board, fn):
            monkeypatch.setattr(board, fn, no_board)
    monkeypatch.setattr(parking, 'FAST', flag)
    (tmp_path / name).mkdir()
    ops = Ops(str(tmp_path / name), working)
    done = []

    def run(out):
        done.extend(parking.fast_pass(ops=ops, now=NOW, out=out, sample=0, hz=100, excludes=[],
                                      park_fn=lambda pane, **kw: (True, f'{pane} parked')))
    d = promoted.Promoter.__new__(promoted.Promoter)
    d.park_idle_workers(now=NOW, run=run, thread=False)
    assert (done == ['%55']) is parked, (kind, board_state, flag, working)
