"""web/server/webconfig.py: the [web] table of the tangentswarm config."""
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'


@pytest.fixture
def webconfig(monkeypatch, tmp_path):
    def load(toml):
        cfg = tmp_path / 'config.toml'
        cfg.write_text(toml)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
        monkeypatch.syspath_prepend(str(WEB_SERVER))
        import webconfig as wc
        return importlib.reload(wc)
    return load


def test_web_values_come_from_the_config(webconfig, tmp_path):
    parked = tmp_path / 'parked'
    wc = webconfig(f'[web]\nport = 9123\nhost = "127.0.0.2"\nparked_dir = "{parked}"\n')
    s = wc.settings()
    assert s['port'] == 9123
    assert s['host'] == '127.0.0.2'
    assert s['parked_dir'] == str(parked)


def test_unset_keys_use_the_defaults(webconfig):
    from tangentswarm import boardcache, tmux_status
    wc = webconfig('[project]\nnumber = 4\n')
    s = wc.settings()
    assert s['port'] == wc.DEFAULT_PORT
    assert s['host'] == wc.DEFAULT_HOST
    assert s['parked_dir'] is None                      # no Parked section, no guessed path
    assert s['board_snapshot'] == str(boardcache.PATH)
    assert s['tmux_session'] == tmux_status.SESSION


def test_paths_expand_the_home_directory(webconfig):
    wc = webconfig('[web]\nclaude_projects = "~/cp"\n')
    assert wc.settings()['claude_projects'] == os.path.expanduser('~/cp')


def test_dump_config_prints_the_settings(tmp_path):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[web]\nport = 9124\n')
    env = {**os.environ, 'TANGENTSWARM_CONFIG': str(cfg),
           'TANGENTSWARM_SRC': str(Path(__file__).resolve().parents[1])}
    r = subprocess.run([sys.executable, str(WEB_SERVER / 'dump_config.py')], env=env,
                       capture_output=True, text=True, timeout=60)
    out = json.loads(r.stdout)
    assert out['ok'] is True
    assert out['port'] == 9124
