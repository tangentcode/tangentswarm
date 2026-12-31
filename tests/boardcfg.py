"""A scratch config file with one board (number 9), for the tests of board.reload (tangentswarm
#851, #1022). The fixture is conftest.board_cfg."""
import json
import os
import time

from tangentswarm import board, config

OWN = 'tangentcode/own'


def toml(repos, project='id = "PVT_4"\nstatus_field = "F4"\nrepos = ["o/platform"]'):
    return f'[project]\n{project}\n[[boards]]\nnumber = 9\nid = "PVT_9"\nrepos = {json.dumps(repos)}\n'


def make_board_cfg(tmp_path, monkeypatch):
    """write(text, age): write the config file as it was `age` s ago (default: long settled)."""
    p = tmp_path / 'swarm.toml'
    ticks = iter(range(1, 100))

    def write(text, age=None):
        p.write_text(text)
        at = time.time() - (config.SETTLE * 1000 - next(ticks) if age is None else age)
        os.utime(p, (at, at))
    write.path = p
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
    monkeypatch.setattr(config, '_cache', {})
    monkeypatch.setattr(config, '_stamps', {})
    for k in ('BOARDS', 'DEFAULT', 'REPOS', 'BY_ID', 'OPTION', 'PROJECT_ID', 'STATUS_FIELD', '_refused', 'reload_waits'):
        monkeypatch.setattr(board, k, getattr(board, k))  # put back after the test
    write(toml([OWN]))
    config.load()
    board.BOARDS = board._config_boards(config.load())
    return write
