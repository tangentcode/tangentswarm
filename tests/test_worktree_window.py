"""tangentswarm #404: one worktree has one agents window. The idle sweep's starts made a second,
unprefixed window (storage-meter-refresh %586) in a worktree whose mn-461-... window (%148)
still existed. A start now uses the window that already has its pane in the worktree. Fake
panes only: no tmux, no network."""
import contextlib

import pytest

from tangentswarm import launches, p6launch, swarm_parking as sp

WT = '/home/u/ver/platform.storage-meter-refresh'


class Host:
    def __init__(self, *panes, refuse=False):
        self.rows, self.refuse = list(panes), refuse

    def panes(self):
        if self.refuse:
            raise sp.Refused("cannot list tmux session 'agents': no server")
        return self.rows


def row(window, path=WT, session=sp.SESSION, dead=False):
    return dict(session=session, window_index='1', window=window, pane='%1', pid=1, dead=dead, activity=0,
                path=path, panes=1)


WANT = 'mn-461-storage-meter-refresh'


def test_no_window_in_the_worktree_gives_the_wanted_name():
    assert sp.worktree_window(Host(), WT, WANT) == WANT
    assert sp.worktree_window(Host(row('mn-9-other', path='/home/u/ver/platform.other')), WT, WANT) == WANT
    assert sp.worktree_window(Host(refuse=True), WT, WANT) == WANT  # no agents session yet


def test_the_wanted_window_in_the_worktree_is_used():
    assert sp.worktree_window(Host(row('storage-meter-refresh'), row(WANT)), WT, WANT) == WANT


def test_the_pr_window_of_the_worktree_is_used_under_another_name():
    """platform #461: the mn-461- window exists with an older branch slug in its name."""
    got = sp.worktree_window(Host(row('storage-meter-refresh'), row('mn-461-storage-meter')), WT, WANT)
    assert got == 'mn-461-storage-meter'


def test_an_unprefixed_window_of_the_worktree_is_used_never_a_second_one():
    assert sp.worktree_window(Host(row('storage-meter-refresh')), WT, WANT) == 'storage-meter-refresh'
    # a <code>-<PR>- name comes before an unprefixed one
    assert sp.worktree_window(Host(row('aaa'), row('mn-5-x')), WT, WANT) == 'mn-5-x'


def test_a_folder_inside_the_worktree_counts_a_sibling_copy_or_other_session_does_not():
    assert sp.worktree_window(Host(row('in-sub', path=WT + '/src/app')), WT, WANT) == 'in-sub'
    assert sp.worktree_window(Host(row('copy', path=WT + '-v2')), WT, WANT) == WANT
    assert sp.worktree_window(Host(row('elsewhere', session='other')), WT, WANT) == WANT
    assert sp.worktree_window(Host(row('gone', dead=True)), WT, WANT) == WANT


def test_start_window_names_the_pr_window_or_reuses_the_worktrees_window(monkeypatch):
    monkeypatch.setattr(launches, 'worktree_of', lambda branch: WT)
    assert launches.start_window('storage-meter-refresh', 461, host=Host()) == WANT
    assert launches.start_window('storage-meter-refresh', 461, host=Host(row('storage-meter-refresh'))) \
        == 'storage-meter-refresh'

    class Boom:
        def panes(self):
            raise OSError('tmux crashed')
    assert launches.start_window('storage-meter-refresh', 461, host=Boom()) == WANT


def test_launch_passes_the_worktree_window_to_swarm_start_scoped():
    seen = []

    def start(branch, window):
        seen.append(window)
        return 1, {'refused': 'test'}
    launches.launch('feat/x', pr=461, start=start, window_of=lambda b, pr: f'win-{pr}-{b}')
    launches.launch('feat/x', start=start, window_of=lambda b, pr: pytest.fail('no PR: no window lookup'))
    launches.launch('feat/x', window='given', pr=461, start=start, window_of=lambda b, pr: pytest.fail('given'))
    assert seen == ['win-461-feat/x', None, 'given']


def test_a_project6_start_uses_the_worktrees_window(monkeypatch):
    """p6launch.start_claude: the start lock, the live check and the shell are on the window
    that already has its pane in the worktree."""
    host, asked = object(), []
    monkeypatch.setattr(sp, 'Host', lambda: host)
    monkeypatch.setattr(sp, 'worktree_window', lambda h, wt, want: asked.append((h, str(wt), want)) or 'old-window')

    @contextlib.contextmanager
    def busy(path, blocking=True):
        yield False
    monkeypatch.setattr(sp, 'flocked', busy)
    monkeypatch.setattr(sp, 'resume_lock', lambda window: window)
    with pytest.raises(RuntimeError, match='another start of old-window is running'):
        p6launch.start_claude('swarm-404-x', WT, '/b.md')
    assert asked == [(host, WT, 'swarm-404-x')]
