"""tangentswarm #1022: swarm-promoted takes a changed config.toml with no restart, so a board that
gets flow = "manager" leaves the shared Backlog pull and the checks. No network.

Classes checked (AGENTS.md): 1 (the boards are read again before each pull; no pull while the new
file settles) and 3 (a refused config changes nothing, and the next good one is taken)."""
import pytest
import test_refill
from test_cross_owner_card_851 import OWN, cfg, toml  # noqa: F401 (cfg is a fixture)

from tangentswarm import board, p6merge, promoted as P

SWARM = toml([OWN])
MANAGER = SWARM + 'flow = "manager"\n'
OTHER = '[[boards]]\nnumber = 11\nid = "PVT_11"\nrepos = ["tangentcode/other"]\n'


@pytest.fixture
def daemon(cfg, monkeypatch):  # noqa: F811
    """A Promoter whose each_second runs only the reload and the real Backlog pull: pulls has
    the board numbers of each pull, said the log lines."""
    cfg(SWARM + OTHER)
    board.reload()
    p = P.Promoter(g={'gql': None})
    p.pulls, p.said, clock = [], [], iter(range(10 ** 6, 10 ** 9, int(p6merge.PULL_EVERY) + 1))
    monkeypatch.setattr(P, 'say', p.said.append)
    monkeypatch.setattr(p, 'deploy_watch', lambda: None)
    for name in test_refill.EACH_SECOND_PASSES:
        monkeypatch.setattr(p, name, lambda: None)
    p.events = type('E', (), {'mn_pending': False, 'poll': lambda self: []})()
    monkeypatch.setattr(p, 'p6_pull', lambda: P.Promoter.p6_pull(p, now=next(clock), live=lambda: 1, thread=False))
    monkeypatch.setattr(p6merge, 'cross_board_backlog',
                        lambda gql, flow, **kw: p.pulls.append([b.number for b in flow]) or [])
    monkeypatch.setattr(p6merge, 'cloud_pull', lambda read, **kw: [])

    def backlog_pull(b, gql, backlog=None, **kw):
        backlog()
        return {'pulled': [], 'failed': [], 'ran': True, 'note': ''}
    monkeypatch.setattr(p6merge, 'backlog_pull', backlog_pull)
    return p


def test_the_next_pull_uses_the_new_board_list(cfg, daemon):  # noqa: F811
    daemon.each_second()
    assert daemon.pulls == [[9, 11]]
    cfg(MANAGER + OTHER)
    daemon.each_second()
    assert daemon.pulls == [[9, 11], [11]] and daemon.said == ['config reloaded']
    assert [b.number for b in board.BOARDS if b.manager] == [9]  # what the watchdog checks read
    cfg(SWARM + OTHER)  # and back
    daemon.each_second()
    assert daemon.pulls[-1] == [9, 11]


def test_no_pull_while_the_new_file_settles(cfg, daemon):  # noqa: F811
    cfg(MANAGER + OTHER, age=0)
    daemon.each_second()
    assert daemon.pulls == []
    cfg(MANAGER + OTHER)
    daemon.each_second()
    assert daemon.pulls == [[11]]


def test_a_refused_config_keeps_the_old_boards_and_the_pull(cfg, daemon):  # noqa: F811
    cfg('[project\n')
    daemon.each_second()
    daemon.each_second()
    assert daemon.pulls == [[9, 11], [9, 11]] and len(daemon.said) == 1 and 'refused' in daemon.said[0]
    cfg(MANAGER + OTHER)
    daemon.each_second()
    assert daemon.pulls[-1] == [11]


def test_a_reload_that_raises_does_not_stop_the_thread(daemon, monkeypatch):
    def boom():
        raise RuntimeError('disk')
    monkeypatch.setattr(board, 'reload', boom)
    daemon.each_second()
    assert daemon.pulls == [[9, 11]] and 'config reload failed: RuntimeError: disk' in daemon.said
