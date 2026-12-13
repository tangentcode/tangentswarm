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
    from tangentswarm import boardcache, parking, tmux_status
    wc = webconfig('[project]\nnumber = 4\n')
    s = wc.settings()
    assert s['port'] == wc.DEFAULT_PORT
    assert s['host'] == wc.DEFAULT_HOST
    assert s['parked_dir'] == str(parking.SCREENS)      # where the swarm parks them (#510)
    assert s['board_snapshot'] == str(boardcache.PATH)
    assert s['tmux_session'] == tmux_status.SESSION


def test_web_root_defaults_to_the_root_of_the_deploy(webconfig, monkeypatch):
    """tangentswarm #528: the server reads version.json in the directory that the deploy serves."""
    from tangentswarm import webdeploy
    monkeypatch.delenv('SWARM_WEB_ROOT', raising=False)
    wc = webconfig('[project]\nnumber = 4\n')
    assert wc.settings()['web_root'] == os.path.expanduser(webdeploy.DEFAULT_ROOT)


def test_web_root_comes_from_the_config_and_the_deploy_setting_wins(webconfig, monkeypatch, tmp_path):
    monkeypatch.delenv('SWARM_WEB_ROOT', raising=False)
    wc = webconfig('[web]\nweb_root = "~/site/root"\n')
    assert wc.settings()['web_root'] == os.path.expanduser('~/site/root')
    monkeypatch.setenv('SWARM_WEB_ROOT', str(tmp_path / 'served'))
    assert wc.settings()['web_root'] == str(tmp_path / 'served')     # the deploy's own setting wins
    monkeypatch.setenv('SWARM_WEB_ROOT', 'off')                       # only the deploy step is off
    assert wc.settings()['web_root'] == os.path.expanduser('~/site/root')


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


# ---- tangentswarm #510: the Parked section needs no [web] parked_dir ---------------------

def park(root, key, window):
    """One parked worker, written the way tangentswarm.parking writes it."""
    root.mkdir(parents=True, exist_ok=True)
    (root / f'{key}.meta').write_text(f'window={window}\nparked=2026-12-13T10:00:00+00:00\n')
    (root / f'{key}.ansi').write_text('the last screen\n')


@pytest.fixture
def dump_status(monkeypatch, tmp_path):
    """dump_status.py loaded with a config text and the given parking environment."""
    def load(toml, screens=None, status_parked_dir=None):
        from tangentswarm import parking
        cfg = tmp_path / 'config.toml'
        cfg.write_text(toml)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
        monkeypatch.delenv('STATUS_PARKED_DIR', raising=False)
        if status_parked_dir is not None:
            monkeypatch.setenv('STATUS_PARKED_DIR', str(status_parked_dir))
        if screens is not None:
            monkeypatch.setattr(parking, 'SCREENS', screens)
        monkeypatch.syspath_prepend(str(WEB_SERVER))
        import webconfig as wc
        importlib.reload(wc)
        import dump_status as ds
        return importlib.reload(ds)
    return load


def test_no_web_table_lists_the_parked_rows_of_the_parking_directory(dump_status, tmp_path):
    screens = tmp_path / 'parked-screens'
    park(screens, 'w1-510', 'status-page')
    ds = dump_status('[project]\nnumber = 4\n', screens=screens)
    rows = ds.parked_sessions()
    assert [(r['key'], r['name'], r['has_screen']) for r in rows] == [('w1-510', 'status-page', True)]


def test_web_parked_dir_overrides_the_parking_directory(dump_status, tmp_path):
    screens, other = tmp_path / 'parked-screens', tmp_path / 'other'
    park(screens, 'from-parking', 'a')
    park(other, 'from-config', 'b')
    ds = dump_status(f'[web]\nparked_dir = "{other}"\n', screens=screens)
    assert [r['key'] for r in ds.parked_sessions()] == ['from-config']


def test_status_parked_dir_overrides_the_config_and_the_parking_directory(dump_status, tmp_path):
    screens, other, env = tmp_path / 'parked-screens', tmp_path / 'other', tmp_path / 'env'
    park(screens, 'from-parking', 'a')
    park(other, 'from-config', 'b')
    park(env, 'from-env', 'c')
    ds = dump_status(f'[web]\nparked_dir = "{other}"\n', screens=screens, status_parked_dir=env)
    assert [r['key'] for r in ds.parked_sessions()] == ['from-env']


def test_dump_config_gives_the_node_server_the_parking_directory(tmp_path):
    """The real process path: no [web] table, $SWARM_PARK_SCREENS names the directory."""
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[project]\nnumber = 4\n')
    screens = tmp_path / 'parked-screens'
    env = {**os.environ, 'TANGENTSWARM_CONFIG': str(cfg), 'SWARM_PARK_SCREENS': str(screens),
           'TANGENTSWARM_SRC': str(Path(__file__).resolve().parents[1])}
    env.pop('STATUS_PARKED_DIR', None)
    r = subprocess.run([sys.executable, str(WEB_SERVER / 'dump_config.py')], env=env,
                       capture_output=True, text=True, timeout=60)
    out = json.loads(r.stdout)
    assert out['ok'] is True
    assert out['parked_dir'] == str(screens)


# ---- tangentswarm #512: the short label of each board on the Boards grid -------------------

def test_board_labels_default_to_the_org_labels(webconfig):
    wc = webconfig('[project]\nnumber = 4\n')
    assert wc.board_labels() == wc.DEFAULT_BOARD_LABELS
    assert wc.board_labels() is not wc.DEFAULT_BOARD_LABELS          # a copy: a caller cannot change the defaults


def test_board_labels_from_the_config_add_replace_and_remove(webconfig):
    wc = webconfig('[web]\nboard_labels = { "TangentCode/4" = "plat", "other-org/4" = "theirs", "tangentcode/9" = "" }\n')
    labels = wc.board_labels()
    assert labels['tangentcode/4'] == 'plat'                         # replaced, key in any letter case
    assert labels['other-org/4'] == 'theirs'                         # the same number of another owner: its own label
    assert 'tangentcode/9' not in labels                             # an empty label removes the default
    kept = {k: v for k, v in wc.DEFAULT_BOARD_LABELS.items() if k not in ('tangentcode/4', 'tangentcode/9')}
    assert kept and all(labels[k] == v for k, v in kept.items())


def test_board_labels_ignore_a_value_that_is_no_table(webconfig):
    wc = webconfig('[web]\nboard_labels = "mn"\n')
    assert wc.board_labels() == wc.DEFAULT_BOARD_LABELS


def test_dump_boards_prints_the_names_and_the_labels(tmp_path):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[web]\nboard_labels = { "tangentcode/77" = "new" }\n')
    env = {**os.environ, 'TANGENTSWARM_CONFIG': str(cfg),
           'TANGENTSWARM_SRC': str(Path(__file__).resolve().parents[1])}
    r = subprocess.run([sys.executable, str(WEB_SERVER / 'dump_boards.py')], env=env,
                       capture_output=True, text=True, timeout=60)
    out = json.loads(r.stdout)
    assert out['ok'] is True
    assert out['labels']['tangentcode/77'] == 'new'
    assert all('name' in b and 'owner' in b for b in out['boards'])


# ---- the start capacity in the windows snapshot (tangentswarm #553) --------------------------
def _host(ds, claudes, load=0.0):
    from tangentswarm import slots
    return dict(load=[load, load, load], cpus=4, mem=None, mem_error='no cgroup', claudes=claudes,
                max_claudes=slots.MAX_CLAUDES)


def test_start_capacity_is_the_capacity_line_of_the_agents_screen(dump_status):
    from tangentswarm import agents_view, livestate, slots
    ds = dump_status('[project]\nnumber = 4\n')
    free = ds.start_capacity(_host(ds, 0))
    assert free == {'free': slots.MAX_CLAUDES, 'why': ''}
    full = _host(ds, slots.MAX_CLAUDES)
    none = ds.start_capacity(full)
    assert none['free'] == 0 and none['why'] == f'{slots.MAX_CLAUDES} Claudes run (cap {slots.MAX_CLAUDES})'
    # the same words as the terminal's Agents screen
    f, why = livestate.capacity(full)
    assert agents_view.header(dict(host=full, capacity=dict(free=f, why=why)))[1] == f"capacity: none: {none['why']}"
    json.dumps(none)


def test_start_capacity_says_unknown_when_the_host_cannot_be_read(dump_status, monkeypatch):
    from tangentswarm import livestate
    ds = dump_status('[project]\nnumber = 4\n')

    def boom():
        raise OSError('no /proc')

    monkeypatch.setattr(livestate, 'host', boom)
    assert ds.start_capacity() == {'free': None, 'why': 'OSError: no /proc'}


def test_the_windows_snapshot_carries_the_start_capacity(dump_status, monkeypatch):
    from tangentswarm import livestate, tmux_status
    ds = dump_status('[project]\nnumber = 4\n')
    monkeypatch.setattr(tmux_status, 'read_windows', lambda session: [])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(livestate, 'host', lambda: _host(ds, 1))
    from tangentswarm import slots
    snap = ds.snapshot('swarm-test')
    assert snap['ok'] and snap['windows'] == []
    assert snap['capacity'] == {'free': slots.MAX_CLAUDES - 1, 'why': ''}
