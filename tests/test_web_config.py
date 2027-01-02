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


def test_header_load_settings(webconfig, monkeypatch):
    """tangentswarm #854: the limit is the one of the start gate; the samples are in the state directory."""
    from tangentswarm import p6cap, paths
    monkeypatch.setattr(p6cap, 'LOAD_PER_CPU', 2.25)
    s = webconfig('[project]\nnumber = 4\n').settings()
    assert s['load_per_cpu'] == 2.25
    assert s['load_history'] == str(paths.state_dir() / 'web' / 'load-history.json')


def test_load_history_file_comes_from_the_config(webconfig):
    assert webconfig('[web]\nload_history = "~/lh.json"\n').settings()['load_history'] == os.path.expanduser('~/lh.json')


def test_host_history_is_in_the_state_directory(webconfig):
    """tangentswarm #1044: the RAM and disk samples of the header bars."""
    from tangentswarm import paths
    s = webconfig('[project]\nnumber = 4\n').settings()
    assert s['host_history'] == str(paths.state_dir() / 'web' / 'host-history.json')


def test_host_history_file_comes_from_the_config(webconfig):
    assert webconfig('[web]\nhost_history = "~/hh.json"\n').settings()['host_history'] == os.path.expanduser('~/hh.json')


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
        ds = importlib.reload(ds)
        # tangentswarm #904: never the real tmux and host (tests/test_launchstatus.py tests it)
        monkeypatch.setattr(ds.launchstatus, 'status', lambda: {'headroom': None, 'held': [], 'error': ''})
        monkeypatch.setattr(ds.fullci, 'status', lambda: None)  # #918 (tests/test_unit_merging.py)
        return ds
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

def test_the_code_has_no_board_label_of_its_own(webconfig):
    assert webconfig('[project]\nnumber = 4\n').board_labels() == {}  # tangentswarm #874


def test_board_labels_come_from_the_config(webconfig):
    wc = webconfig('[web]\nboard_labels = { "TangentCode/4" = "plat", "other-org/4" = "theirs", "tangentcode/9" = "" }\n')
    labels = wc.board_labels()
    assert labels['tangentcode/4'] == 'plat'                         # key in any letter case
    assert labels['other-org/4'] == 'theirs'                         # the same number of another owner: its own label
    assert set(labels) == {'tangentcode/4', 'other-org/4'}           # an empty label is no label


def test_board_labels_ignore_a_value_that_is_no_table(webconfig):
    wc = webconfig('[web]\nboard_labels = "mn"\n')
    assert wc.board_labels() == {}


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
    assert {'Human Review', 'Merging', 'Done'} <= set(out['no_ticket_columns'])  # tangentswarm #832
    assert 'Backlog' not in out['no_ticket_columns']


# ---- tangentswarm #770: the ticket prefix of a repo (mb for minbot) ------------------------

def test_the_code_has_no_repo_prefix_of_its_own(webconfig):
    assert webconfig('[project]\nnumber = 4\n').repo_prefixes() == {}  # tangentswarm #874


def test_repo_prefixes_come_from_the_config(webconfig):
    wc = webconfig('[web]\nrepo_prefixes = { "TangentCode/Foo" = " fo ", "other-org/minbot" = "omb" }\n')
    prefixes = wc.repo_prefixes()
    assert prefixes['tangentcode/foo'] == 'fo'                       # added, key lower case, value trimmed
    assert prefixes['other-org/minbot'] == 'omb'                     # the same repo name of another owner: its own
    assert set(prefixes) == {'tangentcode/foo', 'other-org/minbot'}


def test_an_empty_repo_prefix_is_no_prefix(webconfig):
    wc = webconfig('[web]\nrepo_prefixes = { "tangentcode/minbot" = "" }\n')
    assert 'tangentcode/minbot' not in wc.repo_prefixes()


def test_repo_prefixes_ignore_a_value_that_is_no_table(webconfig):
    wc = webconfig('[web]\nrepo_prefixes = "mb"\n')
    assert wc.repo_prefixes() == {}            # a value that is no table is ignored


def test_dump_boards_prints_the_repo_prefixes(tmp_path):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[web]\nrepo_prefixes = { "tangentcode/foo" = "fo" }\n')
    env = {**os.environ, 'TANGENTSWARM_CONFIG': str(cfg),
           'TANGENTSWARM_SRC': str(Path(__file__).resolve().parents[1])}
    r = subprocess.run([sys.executable, str(WEB_SERVER / 'dump_boards.py')], env=env,
                       capture_output=True, text=True, timeout=60)
    out = json.loads(r.stdout)
    assert out['ok'] is True
    assert out['prefixes'] == {'tangentcode/foo': 'fo'}


# ---- the start capacity in the windows snapshot (tangentswarm #553) --------------------------
def _host(ds, claudes, load=0.0, working=None):
    from tangentswarm import slots
    return dict(load=[load, load, load], cpus=64, mem=None, mem_error='no cgroup', claudes=claudes,
                claudes_working=working, max_claudes=slots.MAX_CLAUDES)


def test_start_capacity_is_the_capacity_line_of_the_agents_screen(dump_status):
    from tangentswarm import agents_view, livestate, slots
    ds = dump_status('[project]\nnumber = 4\n')
    free = ds.start_capacity(_host(ds, 0))
    assert free == {'free': slots.MAX_CLAUDES, 'why': '', 'claudes': 0, 'max_claudes': slots.MAX_CLAUDES,
                    'working': None}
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
    assert ds.start_capacity() == {'free': None, 'why': 'OSError: no /proc', 'claudes': None, 'max_claudes': None,
                                   'working': None}


def test_the_windows_snapshot_carries_the_launcher_status(dump_status, monkeypatch):
    from tangentswarm import livestate, tmux_status
    ds = dump_status('[project]\nnumber = 4\n')
    monkeypatch.setattr(tmux_status, 'read_windows', lambda session: [])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(livestate, 'host', lambda: _host(ds, 1))
    want = {'headroom': {'free': 2, 'why': ''}, 'held': [], 'error': ''}
    monkeypatch.setattr(ds.launchstatus, 'status', lambda: want)
    assert ds.snapshot('swarm-test')['launcher'] == want


def test_the_windows_snapshot_carries_the_last_full_ci_run(dump_status, monkeypatch):
    from tangentswarm import livestate, tmux_status
    ds = dump_status('[project]\nnumber = 4\n')
    monkeypatch.setattr(tmux_status, 'read_windows', lambda session: [])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(livestate, 'host', lambda: _host(ds, 1))
    assert ds.snapshot('swarm-test')['full_ci'] is None
    want = {'status': 'pass', 'sha': 'a' * 40, 'suites': []}
    monkeypatch.setattr(ds.fullci, 'status', lambda: want)
    assert ds.snapshot('swarm-test')['full_ci'] == dict(want, label='MN')
    monkeypatch.setattr(ds.fullci, 'own', lambda: dict(want, sha='b' * 40))  # tangentswarm #1026
    got = ds.snapshot('swarm-test')['swarm_ci']
    assert (got['sha'], got['label']) == ('b' * 40, 'swarm')


# ---- tangentswarm #1071: the labels of the CI buttons ----------------------------------------

@pytest.mark.parametrize('toml', ['[project]\nnumber = 4\n', '[web]\nci_badge_label = "x"\n',
                                  '[web]\nci_badge_label = { "%s" = " ", "%s" = 7 }\n'])
def test_a_ci_button_without_a_label_has_the_default(webconfig, toml):
    from tangentswarm import localcfg
    repos = localcfg.MAIN_REPO, localcfg.SWARM_REPO
    got = webconfig(toml % repos if '%s' in toml else toml).ci_badge_labels()
    assert [got[r.lower()] for r in repos] == ['MN', 'swarm']


def test_the_ci_button_labels_come_from_the_config(dump_status):
    from tangentswarm import localcfg
    main, own = localcfg.MAIN_REPO, localcfg.SWARM_REPO
    ds = dump_status(f'[web]\nci_badge_label = {{ "{main.upper()}" = " plat " }}\n')
    assert ds.ci_run({'status': 'pass'}, main)['label'] == 'plat'
    assert ds.ci_run({'status': 'pass'}, own)['label'] == 'swarm'  # the other one keeps its default
    assert ds.ci_run(None, main) is None


def test_the_windows_snapshot_carries_the_start_capacity(dump_status, monkeypatch):
    from tangentswarm import livestate, tmux_status
    ds = dump_status('[project]\nnumber = 4\n')
    monkeypatch.setattr(tmux_status, 'read_windows', lambda session: [])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(livestate, 'host', lambda: _host(ds, 1, working=1))
    from tangentswarm import slots
    snap = ds.snapshot('swarm-test')
    assert snap['ok'] and snap['windows'] == []
    assert snap['capacity'] == {'free': slots.MAX_CLAUDES - 1, 'why': '', 'claudes': 1, 'max_claudes': slots.MAX_CLAUDES,
                                'working': 1}


# tangentswarm #745: the capacity carries K, how many of the counted Claudes are busy (the Table
# view does not show it since #767). K is None when it is not known or more than N.
def test_start_capacity_carries_the_working_claudes(dump_status, monkeypatch):
    from tangentswarm import slots
    ds = dump_status('[project]\nnumber = 4\n')
    cap = slots.MAX_CLAUDES + 3
    monkeypatch.setattr(slots, 'MAX_CLAUDES', cap)
    got = ds.start_capacity(_host(ds, 3, working=1))
    assert (got['claudes'], got['max_claudes'], got['working']) == (3, cap, 1)
    assert ds.start_capacity(_host(ds, 3, working=4))['working'] is None    # never more than open
    assert ds.start_capacity(_host(ds, None, working=1))['working'] is None
    assert ds.start_capacity(_host(ds, 3, working=True))['working'] is None
    legacy = _host(ds, 3)
    del legacy['claudes_working']                                            # an older host dict
    assert ds.start_capacity(legacy)['working'] is None
    json.dumps(got)


# tangentswarm #663, #767: the Table view shows "<X>/<Y> active" from the counted Claudes
# and their cap in the capacity of the windows snapshot.
def test_start_capacity_carries_the_counted_claudes_and_their_cap(dump_status, monkeypatch):
    from tangentswarm import slots
    ds = dump_status('[project]\nnumber = 4\n')
    cap = slots.MAX_CLAUDES + 3
    monkeypatch.setattr(slots, 'MAX_CLAUDES', cap)
    got = ds.start_capacity(_host(ds, 2))
    assert (got['claudes'], got['max_claudes']) == (2, cap)
    json.dumps(got)


def test_start_capacity_says_none_when_the_claudes_cannot_be_counted(dump_status):
    from tangentswarm import slots
    ds = dump_status('[project]\nnumber = 4\n')
    got = ds.start_capacity(_host(ds, None))
    assert got['free'] == 0 and got['why'] == 'cannot count the running Claudes'
    assert got['claudes'] is None and got['max_claudes'] == slots.MAX_CLAUDES
    for bad in (-1, True, 1.5, 'x'):
        assert ds.count_or_none(bad) is None, bad


# -- tangentswarm #592: the session found from the transcripts of a worktree -------------------------

SID_OLD = '11111111-1111-4111-8111-111111111111'
SID_NEW = '22222222-2222-4222-8222-222222222222'


def transcripts(projects, worktree, *sids):
    import re
    d = projects / re.sub(r'[^A-Za-z0-9]', '-', str(worktree))
    d.mkdir(parents=True, exist_ok=True)
    for i, sid in enumerate(sids):
        (d / f'{sid}.jsonl').write_text('{}\n')
        os.utime(d / f'{sid}.jsonl', (1_800_000_000 + i, 1_800_000_000 + i))
    return d


def test_found_session_is_the_newest_transcript_of_the_worktree(dump_status, tmp_path):
    projects, wt = tmp_path / 'projects', tmp_path / 'ver' / 'platform.min48-storage_plans'
    (wt / '.git').mkdir(parents=True)
    (wt / 'src').mkdir()
    ds = dump_status(f'[web]\nclaude_projects = "{projects}"\n')
    assert ds.found_session(str(wt)) == ''                       # neither a row nor a transcript
    d = transcripts(projects, wt, SID_OLD, SID_NEW)
    assert ds.found_session(str(wt)) == SID_NEW
    assert ds.found_session(str(wt / 'src')) == SID_NEW          # the shell is in a sub-directory
    (d / 'agent-1.jsonl').write_text('{}\n')                     # not a session id: never offered
    (d / 'notes.txt').write_text('x')
    assert ds.found_session(str(wt)) == SID_NEW
    assert ds.found_session(str(tmp_path / 'ver' / 'platform.other')) == ''   # another worktree
    assert ds.found_session('') == '' and ds.found_session(None) == ''


def test_the_snapshot_gives_found_session_only_for_a_window_with_no_claude(dump_status, tmp_path, monkeypatch):
    from types import SimpleNamespace as W
    projects = tmp_path / 'projects'
    ds = dump_status(f'[web]\nclaude_projects = "{projects}"\n', screens=tmp_path / 'screens')
    wts = {}
    for name in ('shell', 'idle', 'none'):
        wts[name] = tmp_path / 'ver' / f'platform.{name}'
        (wts[name] / '.git').mkdir(parents=True)
    transcripts(projects, wts['shell'], SID_NEW)
    transcripts(projects, wts['idle'], SID_OLD)

    def win(i, name, cls):
        return W(index=i, name=f'mn-{i}-{name}', ticket='', cls=cls, command='bash', branch='b', path=str(wts[name]),
                 activity='', idle_s=None, pr=None, draft=False, card='', panes=1, pane=f'%{i}', pid=0)
    monkeypatch.setattr(ds.tmux_status, 'read_windows', lambda session: [
        win(1, 'shell', 'shell'), win(2, 'idle', 'idle'), win(3, 'none', 'shell')])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(ds, 'claude_records', lambda windows: {})
    monkeypatch.setattr(ds, 'start_capacity', lambda host=None: {'free': 0, 'why': ''})
    rows = {r['index']: r['found_session'] for r in ds.snapshot('agents')['windows']}
    assert rows == {1: SID_NEW, 2: '', 3: ''}   # a transcript only; Claude runs; neither



# ---- tangentswarm #895: the interactive windows of the Table view ------------------------------

@pytest.mark.parametrize('name,cls,found,want', [
    ('dol-cert-caller', 'shell', SID_NEW, True),        # a Claude ran in its worktree
    ('dol-cert-caller', 'working', '', True),
    ('dol-cert-caller', 'blocked', '', True),
    ('dol-cert-caller', 'limit', '', True),
    ('dol-cert-caller', 'shell', '', False),            # no Claude ran there
    ('events', 'program', '', False),
    ('claude-swarm-shells', 'shell', SID_NEW, False),   # a utility window, also with a transcript
    ('merge-queue-x', 'working', '', False),            # the configured Merge Queue window
    ('mn-883-avo-explore', 'working', '', False),       # swarm workers
    ('b4-gd-7-board', 'working', '', False),            # a window code with a hyphen
    ('mn-883', 'idle', '', False),                      # a ticket name with no branch
])
def test_is_interactive(dump_status, monkeypatch, name, cls, found, want):
    ds = dump_status('[project]\nnumber = 4\n')
    monkeypatch.setattr(ds.mergequeue, 'WINDOW', 'merge-queue-x')
    assert ds.is_interactive(name, cls, found, ds.webconfig.utility_windows()) is want


@pytest.mark.parametrize('value,want', [
    ('["events", " ", 5]', {'events'}), ('[]', set()), ('"events"', None)])   # no list: the defaults
def test_utility_windows_come_from_the_config(webconfig, monkeypatch, value, want):
    from tangentswarm import mergequeue
    monkeypatch.setattr(mergequeue, 'WINDOW', 'mq-x')
    wc = webconfig(f'[web]\nutility_windows = {value}\n')
    assert wc.utility_windows() == (set(wc.DEFAULT_UTILITY_WINDOWS) if want is None else want) | {'mq-x'}


def test_the_snapshot_marks_the_interactive_windows(dump_status, tmp_path, monkeypatch):
    from types import SimpleNamespace as W
    projects = tmp_path / 'projects'
    ds = dump_status(f'[web]\nclaude_projects = "{projects}"\nutility_windows = ["tools"]\n', screens=tmp_path / 'screens')
    wt = tmp_path / 'ver' / 'dol'
    (wt / '.git').mkdir(parents=True)
    transcripts(projects, wt, SID_NEW)

    def win(i, name, cls):
        return W(index=i, name=name, ticket=ds.tmux_status.ticket(name), cls=cls, command='bash', branch='b', path=str(wt),
                 activity='', idle_s=None, pr=None, draft=False, card='', panes=1, pane=f'%{i}', pid=0)
    monkeypatch.setattr(ds.tmux_status, 'read_windows', lambda session: [
        win(1, 'dol-cert-caller', 'shell'), win(2, 'tools', 'shell'), win(3, 'mn-3-x', 'idle')])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(ds, 'claude_records', lambda windows: {})
    monkeypatch.setattr(ds, 'start_capacity', lambda host=None: {'free': 0, 'why': ''})
    assert {r['name']: r['interactive'] for r in ds.snapshot('agents')['windows']} == {
        'dol-cert-caller': True, 'tools': False, 'mn-3-x': False}


def test_the_snapshot_gives_the_start_of_the_running_claude(dump_status, tmp_path, monkeypatch):
    # tangentswarm #919: the age of an interactive window; None with no record or no start time
    from types import SimpleNamespace as W
    ds = dump_status('', screens=tmp_path / 'screens')
    monkeypatch.setattr(ds.tmux_status, 'read_windows', lambda session: [
        W(index=i, name=f'w{i}', ticket='', cls='idle', command='claude', branch='b', path='', activity='', idle_s=None,
          pr=None, draft=False, card='', panes=1, pane=f'%{i}', pid=0) for i in (1, 2, 3)])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(ds, 'claude_records', lambda windows: {1: {'startedAt': 1700000000123}, 2: {}})
    monkeypatch.setattr(ds, 'start_capacity', lambda host=None: {'free': 0, 'why': ''})
    assert [r['started_at'] for r in ds.snapshot('agents')['windows']] == [1700000000, None, None]


# ---- tangentswarm #896: the transcript that the worker popup offers ---------------------------

def test_transcript_of_takes_the_recorded_session_then_the_newest(dump_status, tmp_path):
    projects, wt = tmp_path / 'projects', tmp_path / 'ver' / 'platform.a_b'
    (wt / '.git').mkdir(parents=True)
    (wt / 'src').mkdir()
    ds = dump_status(f'[web]\nclaude_projects = "{projects}"\n')
    assert ds.transcript_of(str(wt), SID_OLD) == ('', '')         # recorded, but there is no file
    d = transcripts(projects, wt, SID_OLD, SID_NEW)
    assert ds.transcript_of(str(wt), SID_OLD) == (str(wt), SID_OLD)
    assert ds.transcript_of(str(wt / 'src'), SID_OLD) == (str(wt), SID_OLD)
    assert ds.transcript_of(str(wt / 'src')) == (str(wt), SID_NEW)
    assert ds.transcript_of('/elsewhere', SID_OLD, cwd=str(wt)) == (str(wt), SID_OLD)
    (d / f'{SID_OLD}.jsonl').unlink()
    assert ds.transcript_of(str(wt), SID_OLD) == (str(wt), SID_NEW)
    assert ds.transcript_of(str(wt), '../x') == (str(wt), SID_NEW)   # not a session id
    assert ds.transcript_of('') == ('', '') and ds.transcript_of(None) == ('', '')


def test_transcript_of_a_deleted_worktree_never_uses_the_checkout_above_it(dump_status, tmp_path):
    projects, top = tmp_path / 'projects', tmp_path / 'home'
    (top / '.git').mkdir(parents=True)
    gone = top / 'ver' / 'platform.gone'
    ds = dump_status(f'[web]\nclaude_projects = "{projects}"\n')
    transcripts(projects, top, SID_NEW)
    assert ds.transcript_of(str(gone)) == ('', '')
    transcripts(projects, gone, SID_OLD)
    assert ds.transcript_of(str(gone), SID_OLD) == (str(gone), SID_OLD)


def test_the_snapshot_gives_the_transcript_of_live_exited_and_parked_workers(dump_status, tmp_path, monkeypatch):
    from types import SimpleNamespace as W
    projects, screens = tmp_path / 'projects', tmp_path / 'screens'
    ds = dump_status(f'[web]\nclaude_projects = "{projects}"\n', screens=screens)
    wt = tmp_path / 'ver' / 'platform.x'
    (wt / '.git').mkdir(parents=True)
    transcripts(projects, wt, SID_OLD, SID_NEW)
    screens.mkdir(exist_ok=True)
    (screens / 'k1.meta').write_text(f'window=w\nworktree={wt}\nsession={SID_OLD}\n')

    def win(i, cls):
        return W(index=i, name=f'w{i}', ticket='', cls=cls, command='bash', branch='b', path=str(wt),
                 activity='', idle_s=None, pr=None, draft=False, card='', panes=1, pane=f'%{i}', pid=0)
    monkeypatch.setattr(ds.tmux_status, 'read_windows', lambda session: [win(1, 'idle'), win(2, 'shell')])
    monkeypatch.setattr(ds, 'window_activity', lambda session: {})
    monkeypatch.setattr(ds, 'claude_records', lambda windows: {1: {'sessionId': SID_OLD, 'cwd': str(wt)}})
    monkeypatch.setattr(ds, 'start_capacity', lambda host=None: {'free': 0, 'why': ''})
    snap = ds.snapshot('agents')
    assert [r['transcript_session'] for r in snap['windows']] == [SID_OLD, SID_NEW]
    assert [(r['transcript_cwd'], r['transcript_session']) for r in snap['parked']] == [(str(wt), SID_OLD)]


# ---- tangentswarm #661: the short title of each bar of the usage strip ----------------------

def test_bar_labels_default_to_minbot_and_talk(webconfig):
    wc = webconfig('[project]\nnumber = 4\n')
    assert wc.bar_labels() == wc.DEFAULT_BAR_LABELS
    assert wc.bar_labels() is not wc.DEFAULT_BAR_LABELS          # a copy: a caller cannot change the defaults
    assert wc.DEFAULT_BAR_LABELS['minbot'] == 'minbot'
    assert wc.DEFAULT_BAR_LABELS['talk'] == 'Talk'


def test_bar_labels_from_the_config_replace_and_ignore_empty_and_unknown(webconfig):
    wc = webconfig('[web]\nbar_labels = { MinBot = "bot", talk = "Key", gh = "", nosuch = "x", codex = 3 }\n')
    labels = wc.bar_labels()
    assert labels['minbot'] == 'bot'                              # replaced, key in any letter case
    assert labels['talk'] == 'Key'
    assert labels['gh'] == wc.DEFAULT_BAR_LABELS['gh']           # an empty label keeps the default
    assert labels['codex'] == wc.DEFAULT_BAR_LABELS['codex']     # a value that is no string keeps the default
    assert 'nosuch' not in labels                                # an unknown account gets no bar
    assert set(labels) == set(wc.DEFAULT_BAR_LABELS)


def test_bar_labels_ignore_a_value_that_is_no_table(webconfig):
    wc = webconfig('[web]\nbar_labels = "minbot"\n')
    assert wc.bar_labels() == wc.DEFAULT_BAR_LABELS


@pytest.fixture
def dump_limits(monkeypatch, tmp_path):
    def load(toml):
        cfg = tmp_path / 'config.toml'
        # every bar on, so each title shows (#659 leaves out an account that is not configured)
        on = 'accounts = { %s }\n' % ', '.join('%s = true' % k for k in
                                               ('claude', 'grok', 'muse', 'gemini', 'gh', 'minbot', 'codex', 'talk'))
        cfg.write_text(toml.replace('[web]\n', '[web]\n' + on) if '[web]\n' in toml else toml + '\n[web]\n' + on)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
        monkeypatch.setenv('TANGENTSWARM_STATE_DIR', str(tmp_path / 'state'))
        monkeypatch.syspath_prepend(str(WEB_SERVER))
        import webconfig as wc
        importlib.reload(wc)
        import dump_limits as dl
        dl = importlib.reload(dl)
        # no commands and no network: each source is a fake account named for its key
        fake = lambda key: (lambda *a: dl.account(key, 'api', 'src', short='source short'))
        for key, fn in (('claude', 'claude'), ('gemini', 'gemini'), ('gh', 'github_user'),
                        ('codex', 'codex'), ('talk', 'anthropic_api_key')):
            monkeypatch.setattr(dl, fn, fake(key))
        monkeypatch.setattr(dl, 'github_minbot', fake('minbot'))
        monkeypatch.setattr(dl, 'usage_accounts', lambda *a: [fake('grok')(), fake('muse')()])
        return dl
    return load


def test_bar_accounts_default_titles(dump_limits):
    dl = dump_limits('[project]\nnumber = 4\n')
    accts = dl.bar_accounts()
    assert [a['name'] for a in accts] == ['claude', 'grok', 'muse', 'gemini', 'gh', 'minbot', 'codex', 'talk']
    shorts = {a['name']: a['short'] for a in accts}
    assert shorts == dl.webconfig.DEFAULT_BAR_LABELS
    assert shorts['minbot'] == 'minbot' and shorts['talk'] == 'Talk'
    assert 'GitHub app' not in shorts.values() and 'API key' not in shorts.values()


def test_bar_accounts_titles_come_from_the_config(dump_limits):
    dl = dump_limits('[web]\nbar_labels = { minbot = "bot", talk = "Key", grok = "xAI" }\n')
    shorts = {a['name']: a['short'] for a in dl.bar_accounts()}
    assert (shorts['minbot'], shorts['talk'], shorts['grok']) == ('bot', 'Key', 'xAI')
    assert shorts['claude'] == dl.webconfig.DEFAULT_BAR_LABELS['claude']


def test_the_windows_snapshot_gives_the_merge_queue_status_and_window_pane(dump_status, monkeypatch):
    """tangentswarm #779: merge_queue of the snapshot: the runner status, and the pane of its
    window for the live modal ('' when the window is not there, so the modal says so)."""
    from tangentswarm import mergequeue, stagingplace
    ds = dump_status('[project]\nnumber = 4\n')
    monkeypatch.setattr(mergequeue, 'WINDOW', 'merge-queue')
    stagingplace.save({'current': None, 'waiting': {}})
    rows = [{'name': 'imp-3', 'pane': '%1'}, {'name': 'merge-queue', 'pane': '%9'}]
    got = ds.merge_queue(rows)
    assert (got['state'], got['text'], got['pane'], got['window']) == ('empty', 'empty', '%9', 'merge-queue')
    assert ds.merge_queue(rows[:1])['pane'] == ''
    monkeypatch.setattr(mergequeue, 'WINDOW', '')
    assert ds.merge_queue(rows)['pane'] == ''


# ---- tangentswarm #855: the display time zone of the status page --------------------------

def test_display_timezone_comes_from_the_config(webconfig):
    wc = webconfig('[web]\ndisplay_timezone = "Europe/London"\n')
    assert wc.settings()['display_timezone'] == 'Europe/London'


@pytest.mark.parametrize('toml', ['[project]\nnumber = 4\n', '[web]\ndisplay_timezone = ""\n'])
def test_display_timezone_defaults_to_eastern_time(webconfig, capsys, toml):
    assert webconfig(toml).settings()['display_timezone'] == 'America/New_York'
    assert 'display_timezone' not in capsys.readouterr().err


@pytest.mark.parametrize('value', ['"Mars/Olympus"', '"../etc/passwd"', '"America"', '" "', '5'])
def test_a_bad_display_timezone_falls_back_with_a_warning(webconfig, capsys, value):
    assert webconfig(f'[web]\ndisplay_timezone = {value}\n').settings()['display_timezone'] == 'America/New_York'
    assert 'display_timezone' in capsys.readouterr().err


def test_the_example_config_sets_eastern_time():
    from tangentswarm import config
    with open(config.EXAMPLE, 'rb') as f:
        assert config.tomllib.load(f)['web']['display_timezone'] == 'America/New_York'
