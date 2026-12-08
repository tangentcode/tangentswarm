"""tangentswarm #434: the Grok row that a MethBot routine pushes to /api/usage/push, how the
cache shows it, and the Grok and Muse rows of the status page (web/server/dump_limits.py).
No network: the push goes through Api.handle, the cache is a temp dir."""
import importlib
import json
import os
import threading
from pathlib import Path

import pytest

from tangentswarm import auth as A
from tangentswarm import status_api as S
from tangentswarm import usage as U

NOW = 1_800_000_000.0
KEY = 'k' * 40
SECRET = 's' * 40
HUMAN = {'X-Swarm-User': 'tangentstorm', 'X-Swarm-Proxy-Secret': SECRET}
WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'

GROK = {'provider': 'grok', 'used': 37.5, 'limit': 100, 'unit': '%',
        'resets_at': U.iso(NOW + 3600), 'plan': 'SuperGrok'}


def cache(tmp_path, clock=lambda: NOW):
    return U.Cache(path=tmp_path / 'state' / 'usage.json', min_age=180, readers=(), clock=clock)


def key_file(tmp_path, key=KEY, mode=0o600):
    p = tmp_path / 'usage-push-key'
    p.write_text(key + '\n')
    os.chmod(p, mode)
    return p


def api(tmp_path, c, key_path=None, read_only=True):
    auth = S.AuthConfig(proxy_secret=SECRET, read_only=read_only,
                        store_factory=lambda: A.AuthStore(tmp_path / 'auth.db'))
    return S.Api(S.Sources(usage=c), auth, push_key_file=key_path or key_file(tmp_path))


def push(a, body, key=KEY, **h):
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json', **h}
    return a.handle('POST', '/api/usage/push', headers, json.dumps(body).encode())


# -- parse_push -------------------------------------------------------------------------------

def test_a_push_becomes_a_row_with_the_numbers_it_sent():
    r = U.parse_push(GROK, NOW)
    assert (r['provider'], r['used'], r['limit'], r['unit'], r['plan']) == ('Grok', 37.5, 100, '%', 'SuperGrok')
    assert r['resets_at'] == U.iso(NOW + 3600) and r['fetched_at'] == U.iso(NOW)
    assert r['source'] == U.PUSH_SOURCE and r['error'] is None


@pytest.mark.parametrize('bad', [
    {'provider': 'claude'}, {'provider': ''}, dict(GROK, used=None), dict(GROK, used=-1),
    dict(GROK, used='37'), dict(GROK, used=True), dict(GROK, limit=0), dict(GROK, resets_at='soon'),
    dict(GROK, plan='x' * 81), dict(GROK, unit=5), dict(GROK, observed_at='yesterday'), [], 'grok'])
def test_a_bad_push_is_refused(bad):
    with pytest.raises(U.PushError):
        U.parse_push(bad, NOW)


def test_observed_at_in_the_future_counts_as_now():
    r = U.parse_push(dict(GROK, observed_at=NOW + 9999), NOW)
    assert r['observed_ts'] == NOW


# -- the store --------------------------------------------------------------------------------

def test_the_pushed_row_shows_in_the_report_next_to_the_read_rows(tmp_path):
    c = cache(tmp_path)
    c.push(U.parse_push(GROK, NOW))
    assert c.pushed_path.parent == c.path.parent
    assert oct(os.stat(c.pushed_path).st_mode & 0o777) == '0o600'
    rep = {'providers': [U.row('Claude', used=10, limit=100, unit='%')], 'fetched_ts': NOW, 'fetched_at': U.iso(NOW)}
    out = c.public(rep)
    assert [r['provider'] for r in out['providers']] == ['Claude', 'Grok']
    g = out['providers'][1]
    assert g['used'] == 37.5 and 'observed_ts' not in g


def test_a_pushed_row_takes_the_place_of_a_read_row_of_its_provider(tmp_path):
    c = cache(tmp_path)
    c.push(U.parse_push(GROK, NOW))
    out = c.public({'providers': [U.row('Grok', error=U.NO_SOURCE)]})
    assert len(out['providers']) == 1 and out['providers'][0]['used'] == 37.5


def test_after_the_reset_the_pushed_number_is_not_shown(tmp_path):
    t = [NOW]
    c = cache(tmp_path, lambda: t[0])
    c.push(U.parse_push(GROK, NOW))
    t[0] = NOW + 3601
    g = c.public(None)['providers'][0]
    assert g['used'] is None and 'reset' in g['error']


def test_a_late_push_does_not_replace_a_newer_row(tmp_path):
    c = cache(tmp_path)
    c.push(U.parse_push(dict(GROK, used=50, observed_at=NOW - 10), NOW))
    stored, accepted = c.push(U.parse_push(dict(GROK, used=20, observed_at=NOW - 60), NOW))
    assert not accepted and stored['used'] == 50
    assert c.read_pushed()['Grok']['used'] == 50
    # the same push twice is harmless
    again = U.parse_push(dict(GROK, used=50, observed_at=NOW - 10), NOW)
    assert c.push(again)[1] and c.read_pushed()['Grok']['used'] == 50


def test_two_pushes_at_once_both_land_whole(tmp_path):
    c = cache(tmp_path)
    rows = [U.parse_push(dict(GROK, used=u, observed_at=NOW - 100 + u), NOW) for u in (10, 20)]
    ths = [threading.Thread(target=c.push, args=(r,)) for r in rows]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    assert c.read_pushed()['Grok']['used'] == 20   # the newer observation wins, whatever the order
    assert not list(c.path.parent.glob('.usage-pushed.json.*'))


def test_a_failed_write_keeps_the_old_row(tmp_path, monkeypatch):
    c = cache(tmp_path)
    c.push(U.parse_push(dict(GROK, used=10), NOW))

    def broken(a, b):
        raise OSError('disk full')
    monkeypatch.setattr(U.os, 'replace', broken)
    with pytest.raises(OSError):
        c.push(U.parse_push(dict(GROK, used=90), NOW + 1))
    assert c.read_pushed()['Grok']['used'] == 10
    assert not list(c.path.parent.glob('.usage-pushed.json.*'))


# -- POST /api/usage/push ---------------------------------------------------------------------

def test_the_push_endpoint_stores_the_row(tmp_path):
    c = cache(tmp_path)
    a = api(tmp_path, c)
    st, h, obj = push(a, GROK)
    assert st == 200 and obj['accepted'] and obj['row']['used'] == 37.5
    st, h, obj = a.handle('GET', '/api/usage', HUMAN)
    assert [r['provider'] for r in obj['providers']] == ['Grok']


def test_the_push_needs_the_key(tmp_path):
    c = cache(tmp_path)
    a = api(tmp_path, c)
    assert push(a, GROK, key='w' * 40)[0] == 401
    assert a.handle('POST', '/api/usage/push', {'Content-Type': 'application/json'}, json.dumps(GROK).encode())[0] == 401
    # a site login is not the push key
    assert a.handle('POST', '/api/usage/push', dict(HUMAN, **{'Content-Type': 'application/json'}),
                    json.dumps(GROK).encode())[0] == 401
    assert c.read_pushed() == {}


def test_no_key_file_or_a_loose_one_turns_the_push_off(tmp_path):
    c = cache(tmp_path)
    assert push(api(tmp_path, c, key_path=tmp_path / 'missing'), GROK)[0] == 503
    loose = key_file(tmp_path, mode=0o644)
    assert push(api(tmp_path, c, key_path=loose), GROK)[0] == 503
    short = key_file(tmp_path, key='k' * 10)
    assert push(api(tmp_path, c, key_path=short), GROK, key='k' * 10)[0] == 503
    assert c.read_pushed() == {}


def test_a_bad_body_is_400_and_stores_nothing(tmp_path):
    c = cache(tmp_path)
    a = api(tmp_path, c)
    st, h, obj = push(a, dict(GROK, used='lots'))
    assert st == 400 and 'used' in obj['error']
    headers = {'Authorization': f'Bearer {KEY}', 'Content-Type': 'text/plain'}
    assert a.handle('POST', '/api/usage/push', headers, json.dumps(GROK).encode())[0] == 415
    assert c.read_pushed() == {}


def test_the_push_works_on_a_read_only_site_and_get_is_not_allowed(tmp_path):
    c = cache(tmp_path)
    a = api(tmp_path, c, read_only=True)
    assert push(a, GROK)[0] == 200
    assert a.handle('GET', '/api/usage/push', HUMAN)[0] == 405


def test_the_key_path_comes_from_the_environment(tmp_path):
    p = tmp_path / 'k'
    assert S.push_key_path({'TANGENTSWARM_USAGE_PUSH_KEY_FILE': str(p)}) == p
    assert S.push_key_path({}).name == U.PUSH_KEY_FILE


# -- web/server/dump_limits.py: the Grok and Muse rows of the page ----------------------------

@pytest.fixture
def limits(monkeypatch, tmp_path):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[project]\nnumber = 4\n')
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
    monkeypatch.setenv('TANGENTSWARM_STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import dump_limits as dl
    return importlib.reload(dl)


def test_grok_and_muse_are_unknown_with_no_rows(limits):
    grok, muse = limits.usage_accounts()
    assert (grok['short'], grok['status']) == ('Grok', 'unknown') and 'push' in grok['reason']
    assert (muse['short'], muse['status']) == ('Muse', 'unknown')
    assert grok['windows'] == [] and muse['windows'] == []


def test_the_pushed_grok_row_and_the_muse_error_reach_the_page(limits, tmp_path, monkeypatch):
    c = U.Cache(min_age=180, readers=(), clock=lambda: NOW)
    assert c.path.parent == tmp_path / 'state'
    c.push(U.parse_push(GROK, NOW))
    c._write({'providers': [U.row('Muse', error='no usage data (server_sent_no_usage)')], 'fetched_ts': NOW})
    real = U.Cache
    monkeypatch.setattr(limits.usage, 'Cache', lambda: real(min_age=180, readers=(), clock=lambda: NOW))
    grok, muse = limits.usage_accounts()
    assert grok['status'] == 'ok' and grok['plan'] == 'SuperGrok'
    w = grok['windows'][0]
    assert (w['remaining'], w['limit'], w['unit'], w['blocked']) == (62.5, 100.0, '%', False)
    assert w['reset_at'] == NOW + 3600
    assert muse['status'] == 'unknown' and muse['windows'] == [] and 'server_sent_no_usage' in muse['reason']
