"""The cookie login of the site (tangentswarm #554): the PIN file writer, the [web] keys and
the nginx blocks. Only repo files and temp files are read; nothing touches nginx or the network."""
import importlib
import io
import re
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB_SERVER = ROOT / 'web' / 'server'
NGINX = ROOT / 'deploy' / 'nginx' / 'swarm-site-login.conf'


@pytest.fixture
def mods(monkeypatch, tmp_path):
    """(webconfig, set_site_pin) loaded with a config text and a temp config directory."""
    def load(toml='[project]\nnumber = 4\n'):
        cfg = tmp_path / 'config.toml'
        cfg.write_text(toml)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
        monkeypatch.setenv('TANGENTSWARM_CONFIG_DIR', str(tmp_path / 'confdir'))
        monkeypatch.syspath_prepend(str(WEB_SERVER))
        import webconfig as wc
        import set_site_pin as sp
        return importlib.reload(wc), importlib.reload(sp)
    return load


# ---- the PIN file ---------------------------------------------------------------------------

def test_pin_file_holds_a_scrypt_line_and_not_the_pin(mods, tmp_path):
    _, sp = mods()
    path = tmp_path / 'sub' / 'pin'
    sp.write_pin_file(str(path), '4711')
    text = path.read_text()
    assert re.fullmatch(rf'scrypt\${sp.N}\${sp.R}\${sp.P}\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+\n', text)
    assert '4711' not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ['pin']         # no temp file is left


def test_same_pin_gives_a_new_salt_each_time(mods):
    _, sp = mods()
    assert sp.hash_pin('4711') != sp.hash_pin('4711')
    assert sp.hash_pin('4711', salt=b'0' * 16) == sp.hash_pin('4711', salt=b'0' * 16)
    assert sp.hash_pin('4711', salt=b'0' * 16) != sp.hash_pin('4712', salt=b'0' * 16)


@pytest.mark.parametrize('bad', ['', 'a\x00b', 'x' * 500])
def test_a_bad_pin_leaves_the_old_file(mods, tmp_path, bad):
    _, sp = mods()
    path = tmp_path / 'pin'
    sp.write_pin_file(str(path), '4711')
    before = path.read_text()
    with pytest.raises(ValueError):
        sp.write_pin_file(str(path), bad)
    assert path.read_text() == before


def test_a_failed_write_leaves_the_old_file_and_no_temp_file(mods, tmp_path, monkeypatch):
    _, sp = mods()
    path = tmp_path / 'pin'
    sp.write_pin_file(str(path), '4711')
    before = path.read_text()

    def fail(src, dst):
        raise OSError('disk full')
    monkeypatch.setattr(sp.os, 'replace', fail)
    with pytest.raises(OSError):
        sp.write_pin_file(str(path), '9999')
    assert path.read_text() == before
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith('.site-login-pin')] == []


def test_main_writes_the_configured_file_from_stdin(mods, tmp_path, monkeypatch, capsys):
    target = tmp_path / 'my-pin'
    wc, sp = mods(f'[web]\nsite_pin_file = "{target}"\n')
    monkeypatch.setattr(sys, 'stdin', io.StringIO('4711\n'))
    assert sp.main(['--stdin']) == 0
    assert target.read_text().startswith('scrypt$')
    assert str(target) in capsys.readouterr().out


def test_main_refuses_an_empty_pin_and_unknown_arguments(mods, tmp_path, monkeypatch):
    wc, sp = mods()
    monkeypatch.setattr(sys, 'stdin', io.StringIO('\n'))
    assert sp.main(['--stdin']) == 1
    assert sp.main(['4711']) == 2                # a PIN on the command line would show in `ps`
    assert not Path(wc.site_pin_file()).exists()


# ---- the [web] keys -------------------------------------------------------------------------

def test_site_login_defaults(mods, tmp_path):
    wc, _ = mods()
    s = wc.settings()
    assert s['site_pin_file'] == str(tmp_path / 'confdir' / wc.SITE_PIN_FILE)
    assert s['site_secret_file'] == str(tmp_path / 'confdir' / wc.SITE_SECRET_FILE)
    assert s['site_session_days'] == wc.DEFAULT_SITE_SESSION_DAYS
    assert wc.DEFAULT_SITE_SESSION_DAYS >= 14            # the issue asks for weeks


def test_site_login_keys_come_from_the_config(mods, tmp_path):
    wc, _ = mods(f'[web]\nsite_pin_file = "{tmp_path}/p"\nsite_secret_file = "~/s"\nsite_session_days = 45\n')
    s = wc.settings()
    assert s['site_pin_file'] == f'{tmp_path}/p'
    assert s['site_secret_file'] == str(Path('~/s').expanduser())
    assert s['site_session_days'] == 45


@pytest.mark.parametrize('days', ['0', '-3', '99999'])
def test_a_bad_session_time_is_an_error(mods, days):
    wc, _ = mods(f'[web]\nsite_session_days = {days}\n')
    with pytest.raises(ValueError):
        wc.settings()


# ---- the nginx blocks -----------------------------------------------------------------------

def blocks():
    """{location header: body} of the nginx file (the blocks have no nested braces)."""
    text = re.sub(r'#.*', '', NGINX.read_text())
    return {m.group(1).strip(): m.group(2) for m in re.finditer(r'location\s+([^{]+)\{([^}]*)\}', text)}


def node_address():
    sys.path.insert(0, str(WEB_SERVER))
    try:
        import webconfig as wc
        return f'http://{wc.DEFAULT_HOST}:{wc.DEFAULT_PORT}'
    finally:
        sys.path.remove(str(WEB_SERVER))


def test_nginx_gate_is_internal_and_goes_to_the_status_server():
    gate = blocks()['= /site-auth/gate']
    assert re.search(r'^\s*internal;', gate, re.M)
    assert f'proxy_pass {node_address()};' in gate
    assert 'proxy_pass_request_body off;' in gate
    assert 'proxy_set_header Host $host;' in gate


def test_nginx_page_api_and_websocket_use_the_cookie_gate_and_no_basic_auth():
    b = blocks()
    for loc in ('/', '^~ /status/api/'):
        assert 'auth_request /site-auth/gate;' in b[loc], loc
        # the refreshed cookie of the gate reaches the browser
        assert 'auth_request_set $site_cookie $upstream_http_set_cookie;' in b[loc], loc
        assert 'add_header Set-Cookie $site_cookie;' in b[loc], loc
    assert 'auth_basic' not in re.sub(r'#.*', '', NGINX.read_text())
    # The WebSocket: the upgrade headers and Host (the Origin check of ws.mts needs Host).
    api = b['^~ /status/api/']
    assert 'proxy_set_header Upgrade $http_upgrade;' in api
    assert 'proxy_set_header Host $host;' in api
    assert 'error_page' not in api               # the page gets the 401 itself
    assert 'error_page 401 = @site_login;' in b['/']
    assert 'return 302 /site-login?goal=$request_uri;' in b['@site_login']


def test_nginx_login_and_logout_have_no_gate():
    b = blocks()
    for loc in ('= /site-login', '= /site-logout'):
        assert 'auth_request' not in b[loc], loc
        assert f'proxy_pass {node_address()};' in b[loc], loc
    assert 'limit_req ' in b['= /site-login']


def test_nginx_file_leaves_the_oauth_and_mcp_locations_alone():
    locs = set(blocks())
    assert locs == {'= /site-auth/gate', '= /site-login', '= /site-logout', '@site_login',
                    '^~ /status/api/', '/'}
