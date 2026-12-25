"""tangentswarm #874: the details of one installation are in config.toml, not in the code.

Each case starts a new Python process with its own config file, because the modules read these
values once, at import. No case reads the real config or uses the network."""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tangentswarm import board, config, localcfg

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / 'tangentswarm'

ACME = '''
methodology_board = 12
[human]
name = "Robin"
login = "Robin-H"
[host]
name = "box"
worktrees = "/work/trees"
[minbot]
login = "acme-gate"
[default_owner_bot]
name = "AcmeBot"
login = "acme-bot"
[incidents]
repo = "acme/process"
[start_hold]
repos = ["acme/shop", "acme/api"]
[cleanup]
keep = ["shop.keepme"]
skip_prefixes = ["prover"]
[parking]
never_sessions = ["prover*"]
[window_codes]
"acme/shop" = "sh"
[platform_main]
entry = "/opt/deploy.sh"
user = "deployer"
targets = [{ name = "main", checks = [["check.sh", "https://shop.example.test", "{sha}"]] }, { name = "auth" }]
[project]
number = 11
id = "PVT_a"
status_field = "F_a"
repos = ["acme/shop", "acme/api"]
staging = true
protected = { "acme/shop" = ["main", "release"] }
[staging]
sites = { shop = "shop.example.test" }
[staging_tests]
suites = { "acme/shop" = ["unit"] }
postgres_groups = { "acme/shop" = { unit = ["unit-pg", "DB_URL"] } }
[[boards]]
number = 12
id = "PVT_b"
status_field = "F_b"
repos = ["acme/process", "acme/tangentswarm"]
staging = false
[web]
board_labels = { "Acme/11" = "shop" }
'''
BARE = '[project]\nnumber = 1\nrepos = ["acme/shop"]\nid = "P"\n'


def run(tmp_path, toml, code, **env):
    """The JSON that code prints in a new process with the config toml."""
    cfg = tmp_path / 'config.toml'
    cfg.write_text(toml)
    clean = {k: v for k, v in os.environ.items() if not k.startswith(('SWARM_', 'TANGENTSWARM_'))}
    clean.update(TANGENTSWARM_CONFIG=str(cfg), HOME=str(tmp_path), PYTHONPATH=f'{ROOT}:{ROOT / "web/server"}', **env)
    r = subprocess.run([sys.executable, '-c', 'import json\n' + code], env=clean, cwd=tmp_path,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_another_installation_gets_its_own_values(tmp_path):
    got = run(tmp_path, ACME, '''
from tangentswarm import (alerts, board, boardcache, deploy, intake, launches, localtests, mergecleanup, parking,
                          platformmain, sanity, slots, stagingdeploy, statematrix, swarm_parking, watchdog, webhook)
import webconfig
print(json.dumps(dict(
    repo=[webhook.REPO, slots.REPO, launches.PLATFORM], swarm=[deploy.REPO, statematrix.REPO],
    owner=board.owner_of(99), q=boardcache.query(boardcache.PRS), codex=watchdog.CODEX_Q.format(n=7),
    staged=[b.repos for b in board.BOARDS], first=board.METHODOLOGY_BOARD,
    protected=sorted(board.protected_branches('acme/shop')), other=sorted(board.protected_branches('acme/api')),
    human=[webhook.MICHAL, intake.TELL[4]], bots=[webhook.MINBOT_APP, alerts.owner_bot('acme/process')['name']],
    logins=alerts.owner_bot_logins('acme/process'), incidents=[alerts.INCIDENT_REPO, alerts.incident_project()],
    hold=sanity.HOLD_REPOS, keep=mergecleanup.KEEP, skip=mergecleanup.SKIP_PREFIXES, park=parking.NEVER_SESSIONS,
    code=swarm_parking.repo_code('acme/shop'),
    tree=str(launches.worktree_of('a/b')), clone=str(swarm_parking.PLATFORM), live=deploy.live_path(),
    main=[platformmain.ENTRY, platformmain.TARGETS], site=stagingdeploy.SITE,
    suites=[localtests.suites('acme/shop'), localtests.suites('acme/api'), localtests.postgres_groups('acme/shop')],
    labels=webconfig.board_labels())))
''')
    assert set(got['repo']) == {'acme/shop'} and set(got['swarm']) == {'acme/tangentswarm'}
    assert got['owner'] == 'acme' and 'login:"acme"' in got['q'] and 'number:11' in got['q']
    assert 'owner:"acme",name:"shop"){p: pullRequest(number:7){' in got['codex']
    assert got['staged'] == [['acme/shop'], ['acme/api'], ['acme/process', 'acme/tangentswarm']] and got['first'] == 12
    assert got['protected'] == ['main', 'release'] and got['other'] == ['main']
    assert got['human'][0] == 'robin-h' and "Robin's explicit" in got['human'][1]
    assert got['bots'] == ['acme-gate', 'AcmeBot'] and got['logins'] == {'acme-bot': True}
    assert got['incidents'] == ['acme/process', 'acme/12'] and got['hold'] == ['acme/shop', 'acme/api']
    assert 'shop.keepme' in got['keep'] and 'tangentswarm.flow-live' in got['keep']
    assert got['skip'] == ['prover'] and got['park'] == ['prover*'] and got['code'] == 'sh'
    assert got['tree'] == '/work/trees/shop.a-b' and got['clone'] == '/work/trees/shop'
    assert got['live'] == '/work/trees/tangentswarm.flow-live'
    assert got['main'] == ['/opt/deploy.sh', [['main', [['check.sh', 'https://shop.example.test', '{sha}']]], ['auth', []]]]
    assert got['site'] == 'shop' and got['labels'] == {'acme/11': 'shop'}
    assert got['suites'] == [['unit'], None, {'unit': ['unit-pg', 'DB_URL']}]


def test_a_key_that_is_not_set_matches_nobody_and_protects_the_default(tmp_path):
    """Legacy state: a config from before #874. No login, also not a missing author, is the maintainer."""
    got = run(tmp_path, BARE, '''
from tangentswarm import alerts, board, gatechecks, intake, localcfg, mergecleanup, platformmain, sanity, webhook
print(json.dumps(dict(
    human=[localcfg.is_human(x) for x in (None, '', 'tangentstorm')], intake=intake.by_michal({'author': None}),
    minbot=[webhook.is_minbot_app(x) for x in (None, {}, {'login': '', '__typename': 'Bot'})],
    login=webhook.login({}) == webhook.MICHAL, hold=sanity.HOLD_REPOS, protected=sorted(board.PLATFORM_PROTECTED),
    first=board.METHODOLOGY_BOARD, incidents=[alerts.INCIDENT_REPO, alerts.incident_project()],
    skip='x'.startswith(mergecleanup.SKIP_PREFIXES), missing=localcfg.missing(), main=platformmain.main(['run']))))
''')
    assert not any(got['human']) and not any(got['minbot']) and not got['login'] and not got['intake']
    assert got['hold'] == ['acme/shop'] and got['protected'] == ['main'] and got['first'] == 0
    assert got['incidents'] == ['', ''] and got['skip'] is False
    assert got['missing'] == ['[human] name', '[human] login']
    assert got['main'] == 2   # platform main is not reported as deployed


# Codex on PR #876: a project number is not unique. Here two owners have a board 11 and a repo "process".
SAME_NUMBER = '''
methodology_board = "other/11"
[human]
name = "Robin"
login = "robin-h"
[minbot]
login = "acme-gate"
[default_owner_bot]
name = "AcmeBot"
login = "acme-bot"
[incidents]
repo = "other/process"
%s
[window_codes]
"acme/process" = "ap"
"other/process" = "op"
"acme/shop" = "sh"
[project]
number = 11
id = "PVT_shop"
repos = ["acme/shop"]
[[boards]]
number = 11
owner = "other"
id = "PVT_process"
status_field = "F_b"
repos = ["other/process"]
staging = false
'''


@pytest.mark.parametrize('project, want, pid', [
    ('', 'other/11', 'PVT_process'),
    ('project = 11', 'other/11', 'PVT_process'),
    ('project = "Other/11"', 'Other/11', 'PVT_process'),
    ('project = "acme/11"', 'acme/11', 'PVT_shop'),
    ('project = 7', 'other/7', 'asked:other/7'),
    ('project = "third/11"', 'third/11', 'asked:third/11')])
def test_two_owners_with_the_same_project_number_do_not_collide(tmp_path, project, want, pid):
    got = run(tmp_path, SAME_NUMBER % project, '''
from types import SimpleNamespace
from tangentswarm import alerts, board, intake, oneactive, swarm_parking
def adds(call):
    out = []
    def sh(argv):
        f = dict(a.split('=', 1) for a in argv if a[:2] in ('o=', 'n=', 'p=', 'c='))
        if 'p' in f:
            out.append(f['p'])
        return f"asked:{f['o']}/{f['n']}" if 'o' in f else 'I_1'
    call(sh)
    return out
url = 'https://github.com/other/process/issues/5'
shop, process = board.for_repo('acme/shop'), board.for_repo('other/process')
print(json.dumps(dict(
    where=alerts.incident_project(), add=adds(lambda sh: alerts.project_add(url, sh)),
    one=adds(lambda sh: oneactive.Fixer._project_add(SimpleNamespace(repo='other/process', b=process, sh=sh), 5)),
    bot=[alerts.owner_bot_logins(r) for r in ('acme/shop', 'other/process')],
    minbot=[bool(alerts._builtin_minbot(b)) for b in (shop, process)], intake=[intake.applies(b) for b in (shop, process)],
    tier=[board.board_tier({'repo': r}) for r in ('acme/shop', 'other/process')],
    codes=[swarm_parking.repo_code(r) for r in ('acme/process', 'other/process')], stems=swarm_parking.PATH_STEM_CODES)))
''')
    assert got['where'] == want and got['add'] == [pid]
    assert got['one'] == ['PVT_process']
    assert got['bot'] == [{'acme-gate': True}, {'acme-bot': True}]
    assert got['minbot'] == [True, False] and got['intake'] == [True, False]
    assert got['tier'] == [2, 0]
    assert got['codes'] == ['ap', 'op'] and got['stems'] == {'shop': 'sh'}


@pytest.mark.parametrize('ref', ['x', 'acme/', '/11', 'a/b/11', '-1'])
def test_a_wrong_project_reference_raises(ref):
    with pytest.raises(ValueError):
        board.split_ref(ref)


@pytest.mark.parametrize('module', ['webhook', 'promoted'])
def test_a_daemon_refuses_a_config_without_a_required_key(tmp_path, module, monkeypatch):
    got = run(tmp_path, BARE, f'''
from tangentswarm import {module} as m
m.serve = m.run = m.Promoter = lambda *a, **k: print('started')
try:
    m.main([])
    print(json.dumps('started'))
except SystemExit as e:
    print(json.dumps(e.code))
''')
    assert got == 2


def test_the_example_config_has_every_required_key():
    assert localcfg.missing() == []


@pytest.mark.parametrize('toml, call', [
    ('[cleanup]\nskip_prefixes = 3\n', lambda: localcfg.words('cleanup', 'skip_prefixes')),
    ('[cleanup]\nskip_prefixes = [3]\n', lambda: localcfg.words('cleanup', 'skip_prefixes')),
    ('window_codes = "mn"\n', lambda: localcfg.table('window_codes')),
])
def test_a_wrong_shape_raises(cfg, toml, call):
    cfg(toml)
    with pytest.raises(ValueError):
        call()


def test_no_project_number_is_a_missing_key_and_not_board_4(cfg):
    from tangentswarm import board
    cfg('[project]\nrepos = ["acme/shop"]\n[human]\nname = "Robin"\nlogin = "robin"\n')
    assert localcfg.missing() == ['[project] number']
    assert board._config_boards(config.load())[0].number == 0


# -- the guard: no detail of one installation comes back into the code ------------------------

LOCAL = re.compile(r'tangentcode|tangentstorm|tangentproofs|tangentforks|memnar|michal|minavo|minneron|ceomatic|'
                   r'pawntakes|lean-?nyc|\btcode\b|/home/|/run/user/\d|~/ver\b|\bPVT(?:SSF)?_\w{8}', re.I)
ALLOWED = {('intake.py', 'rule why rewrite michal'),  # the field names of a namedtuple
           ('localcfg.py', '~/ver')}                  # the documented default of [host] worktrees
LIBRARY = 'https://make.minneron.com/lib/gs/'  # the public home of the GS library, pinned like a package


def literals(path):
    """(line, text) of every string in a Python file that is not a docstring."""
    tree = ast.parse(path.read_text())
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def test_no_string_of_the_code_names_this_installation():
    files = sorted(PKG.rglob('*.py')) + sorted((ROOT / 'web' / 'server').glob('*.py'))
    found = [f'{p.relative_to(ROOT)}:{n}: {s[:80]!r}' for p in files for n, s in literals(p)
             if LOCAL.search(s) and (p.name, s) not in ALLOWED]
    assert not found, 'move these to config.toml (tangentswarm/localcfg.py):\n' + '\n'.join(found)


def test_no_web_code_names_this_installation():
    files = [p for d in ('server', 'src', 'js') for ext in ('*.ts', '*.mts', '*.mjs', '*.js')
             for p in (ROOT / 'web' / d).rglob(ext) if '.test.' not in p.name]
    found = []
    for p in files:
        for n, line in enumerate(p.read_text().splitlines(), 1):
            code = re.sub(r'(^|\s)//.*|^\s*/?\*.*', '', line)
            if LOCAL.search(code.replace(LIBRARY, '')):
                found.append(f'{p.relative_to(ROOT)}:{n}: {code.strip()[:80]}')
    assert files and not found, '\n'.join(found)
