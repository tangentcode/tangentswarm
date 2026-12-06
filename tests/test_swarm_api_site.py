"""The swarm-api site files (tangentswarm #215): deploy/swarm-api.service and the nginx /api/
block. Only the repo files are read; nothing touches systemd, nginx or the network."""
import configparser
import re
import shlex
from pathlib import Path

from tangentswarm import status_api as S
from tangentswarm import unitcheck as U

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / 'deploy' / 'swarm-api.service'
NGINX = ROOT / 'deploy' / 'nginx' / 'swarm-api.location.conf'
H = '/home/u'
LIVE = f'{H}/ver/tangentswarm.flow-live'


def service():
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string(UNIT.read_text())
    return cp['Service']


def unit_env():
    env = {}
    for line in UNIT.read_text().splitlines():
        if line.startswith('Environment='):
            k, v = line[len('Environment='):].split('=', 1)
            env[k] = v.replace('%h', H)
    return env


def test_unit_runs_status_api_from_flow_live_on_loopback_read_only():
    svc = service()
    argv = shlex.split(svc['ExecStart'].replace('%h', H))
    cwd = svc['WorkingDirectory'].replace('%h', H)
    env = unit_env()
    assert argv[1:3] == ['-m', 'tangentswarm.status_api']
    assert argv[argv.index('--host') + 1] in S.LOOPBACK
    assert argv[argv.index('--port') + 1] == str(S.DEFAULT_PORT) == '8779'
    assert '--read-only' in argv and env['TANGENTSWARM_API_READ_ONLY'] == '1'
    assert env['PYTHONPATH'] == LIVE   # the same pattern as swarm-webhook and swarm-promoted
    # swarm-unit-check passes it (methodology #84): it imports tangentswarm from flow-live
    assert U.problems(argv, cwd, env, LIVE, has=lambda d: d == LIVE) == []
    assert not any('srv/swarm-tmux' in v for v in (svc['ExecStart'], cwd, *env.values()))
    assert UNIT.name.startswith('swarm') and UNIT.name.endswith('.service')   # unitcheck's PATTERN


def test_unit_read_only_flag_parses_as_true():
    assert S.AuthConfig.load({'TANGENTSWARM_API_PROXY_SECRET_FILE': '/nonexistent',
                              **unit_env()}).read_only is True


def test_nginx_api_block_proxies_to_swarm_api_behind_basic_auth():
    text = NGINX.read_text()
    conf = '\n'.join(l.split('#', 1)[0] for l in text.splitlines())   # directives only
    assert re.search(r'location \^~ /api/ \{', conf)
    assert 'auth_basic "swarm preview";' in conf
    assert 'auth_basic_user_file /etc/nginx/htpasswd-swarm-preview;' in conf
    assert re.search(r'proxy_pass http://127\.0\.0\.1:8779;', conf)
    assert 'try_files' not in conf and '/.no-api' not in conf   # the stub is gone
    # the login nginx checked, never the client's own header; the Basic password stays behind
    assert re.search(r'proxy_set_header X-Swarm-User \$remote_user;', conf)
    assert re.search(r'proxy_set_header Authorization "";', conf)
    assert 'include /etc/nginx/swarm-api-proxy-secret.conf;' in conf
    # a location-level proxy_set_header drops the server-level ones: Host must be set again
    assert re.search(r'proxy_set_header Host \$host;', conf)
    assert re.search(r'proxy_set_header X-Forwarded-Host \$host;', conf)
    # it does not touch the MCP or OAuth routes
    for p in ('/mcp', '/login', '/token', '/authorize', '/.well-known', 'location /'):
        assert f'location {p}' not in conf and f'location = {p}' not in conf
    assert conf.count('{') == conf.count('}') == 1
