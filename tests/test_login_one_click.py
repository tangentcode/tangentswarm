"""One-click /login approval: admin session cookie, CSRF, ?code= prefill, magic links (#703)."""
import base64
import hashlib
import json
import secrets
import sqlite3
import urllib.parse

import pytest

from tangentswarm import auth as A
from tangentswarm import auth_cli
from tests.test_http_auth import Server, http

REDIRECT = 'http://127.0.0.1:9999/callback'


def hdr(h, name):
    return {k.lower(): v for k, v in h.items()}.get(name.lower())


def set_cookies(h):
    """All Set-Cookie values (urllib folds repeated headers into one, comma-joined)."""
    raw = hdr(h, 'set-cookie') or ''
    return [raw] if raw else []


def cookie_of(h):
    for c in set_cookies(h):
        name, _, rest = c.partition('=')
        if name.strip() == A.SESSION_COOKIE:
            return rest.split(';')[0]
    return None


def pending(store, state='s1'):
    params = {'state': state, 'scopes': [A.SCOPE_READ], 'code_challenge': 'x' * 43,
              'redirect_uri': REDIRECT, 'redirect_uri_provided_explicitly': True, 'resource': None}
    return store.put_pending('client-x', json.dumps(params))


def csrf_from(page):
    marker = 'name="csrf" value="'
    i = page.index(marker) + len(marker)
    return page[i:page.index('"', i)]


def session_for(store):
    return A.make_session(store)


# ---------------------------------------------------------------------------
# signed session cookie

def test_session_cookie_verifies_and_rejects_tampering():
    store = A.AuthStore()
    value = A.make_session(store)
    assert A.verify_session(store, value)
    body, sig = value.rsplit('.', 1)
    assert A.verify_session(store, body + '.' + ('0' if sig[0] != '0' else '1') + sig[1:]) is None
    # a longer expiry with the old signature
    v, exp, nonce = body.split('.')
    assert A.verify_session(store, f'{v}.{int(exp) + 1}.{nonce}.{sig}') is None
    for junk in (None, '', 'x', 'v1.1.2', 'v2.1.2.3', 'v1.abc.n.sig'):
        assert A.verify_session(store, junk) is None


def test_session_cookie_expires_after_ttl():
    store = A.AuthStore()
    now = 1_000_000.0
    value = A.make_session(store, now=now)
    assert A.verify_session(store, value, now=now + A.SESSION_TTL - 1)
    assert A.verify_session(store, value, now=now + A.SESSION_TTL + 1) is None


def test_session_key_is_shared_across_store_instances_and_rotates():
    """Two processes (two AuthStore objects on one db) see one key; logout-all rotates it."""
    a, b = A.AuthStore(), A.AuthStore()
    value = A.make_session(a)
    assert A.verify_session(b, value)
    assert auth_cli.main(['logout-all']) == 0
    assert A.verify_session(a, value) is None


def test_legacy_auth_db_without_meta_table_gets_a_session_key(tmp_path):
    """An auth.db made by an older version has no meta table."""
    path = tmp_path / 'old-auth.db'
    db = sqlite3.connect(str(path))
    db.executescript(A.SCHEMA.split('CREATE TABLE IF NOT EXISTS meta')[0])
    db.close()
    store = A.AuthStore(path)
    assert A.verify_session(store, A.make_session(store))


# ---------------------------------------------------------------------------
# single use under races

def test_approval_code_single_use_when_two_callers_race():
    """Both callers pass the read; only one guarded UPDATE wins."""
    a, b = A.AuthStore(), A.AuthStore()
    code = a.create_approval()
    assert a.check_approval(code) and b.check_approval(code)
    assert [a.consume_approval(code), b.consume_approval(code)].count(True) == 1


def test_pop_pending_one_winner_when_row_goes_between_read_and_delete(monkeypatch):
    store, other = A.AuthStore(), A.AuthStore()
    req = pending(store)
    real = store.changed

    def other_wins_first(sql, args=()):
        assert other.pop_pending(req) is not None   # a second tab approves in between
        return real(sql, args)
    monkeypatch.setattr(store, 'changed', other_wins_first)
    assert store.pop_pending(req) is None


# ---------------------------------------------------------------------------
# /login over HTTP

def test_login_page_without_session_has_password_manager_fields_and_safe_headers():
    with Server() as srv:
        req = pending(srv.provider.store)
        st, h, page = http('GET', f'{srv.base}/login?req={req}')
        assert st == 200
        assert 'name="username" value="admin" autocomplete="username"' in page
        assert 'autocomplete="current-password"' in page
        assert 'name="csrf"' not in page
        assert hdr(h, 'x-frame-options') == 'DENY'
        assert hdr(h, 'referrer-policy') == 'no-referrer'
        assert 'no-store' in hdr(h, 'cache-control')


def test_password_login_sets_session_cookie_then_one_click_approve():
    with Server() as srv:
        store = srv.provider.store
        store.set_admin_password('correct horse battery')
        st, h, _ = http('POST', srv.base + '/login', form={'req': pending(store), 'password': 'correct horse battery'})
        assert st == 302 and hdr(h, 'location').startswith(REDIRECT)
        raw = set_cookies(h)[0].lower()
        assert 'httponly' in raw and 'samesite=lax' in raw and 'path=/login' in raw
        assert f'max-age={A.SESSION_TTL}' in raw
        cookie = cookie_of(h)
        assert A.verify_session(store, cookie)
        # a second connector: one button, no password field
        req2 = pending(store, 's2')
        st, _, page = http('GET', f'{srv.base}/login?req={req2}', headers={'Cookie': f'{A.SESSION_COOKIE}={cookie}'})
        assert st == 200 and 'type="password"' not in page and 'Approve' in page
        st, h, _ = http('POST', srv.base + '/login', form={'req': req2, 'csrf': csrf_from(page)},
                        headers={'Cookie': f'{A.SESSION_COOKIE}={cookie}'})
        assert st == 302
        assert urllib.parse.parse_qs(urllib.parse.urlsplit(hdr(h, 'location')).query)['state'] == ['s2']
        # a session approve does not reissue the cookie
        assert cookie_of(h) is None


def test_cookie_is_secure_when_issuer_is_https():
    with Server({'issuer_url': 'https://swarm.example.test'}) as srv:
        code = srv.provider.store.create_approval()
        st, h, _ = http('POST', srv.base + '/login', form={'req': pending(srv.provider.store), 'approval': code})
        assert st == 302 and 'secure' in set_cookies(h)[0].lower()


def test_one_click_rejected_without_csrf_or_cookie_or_for_another_request():
    with Server() as srv:
        store = srv.provider.store
        cookie = session_for(store)
        jar = {'Cookie': f'{A.SESSION_COOKIE}={cookie}'}
        req, other = pending(store), pending(store, 's2')
        _, _, page = http('GET', f'{srv.base}/login?req={req}', headers=jar)
        csrf = csrf_from(page)
        assert http('POST', srv.base + '/login', form={'req': req}, headers=jar)[0] == 401
        assert http('POST', srv.base + '/login', form={'req': req, 'csrf': csrf})[0] == 401
        assert http('POST', srv.base + '/login', form={'req': other, 'csrf': csrf}, headers=jar)[0] == 401
        bad = {'Cookie': f'{A.SESSION_COOKIE}={A.make_session(store, ttl=-10)}'}
        assert http('POST', srv.base + '/login', form={'req': req, 'csrf': csrf}, headers=bad)[0] == 401
        # nothing was approved: the request is still pending
        assert store.pop_pending(req, consume=False) and store.pop_pending(other, consume=False)


def test_double_click_approves_once():
    with Server() as srv:
        store = srv.provider.store
        jar = {'Cookie': f'{A.SESSION_COOKIE}={session_for(store)}'}
        req = pending(store)
        _, _, page = http('GET', f'{srv.base}/login?req={req}', headers=jar)
        form = {'req': req, 'csrf': csrf_from(page)}
        assert http('POST', srv.base + '/login', form=form, headers=jar)[0] == 302
        assert http('POST', srv.base + '/login', form=form, headers=jar)[0] == 400


def test_code_query_prefills_never_approves_on_get_and_stays_single_use():
    with Server() as srv:
        store = srv.provider.store
        code = store.create_approval()
        req = pending(store)
        for _ in range(2):   # a link preview and the real open
            st, _, page = http('GET', f'{srv.base}/login?req={req}&code={code}')
            assert st == 200 and f'value="{code}"' in page
        assert store.check_approval(code)
        assert store.pop_pending(req, consume=False)
        st, h, _ = http('POST', srv.base + '/login', form={'req': req, 'approval': code})
        assert st == 302 and A.verify_session(store, cookie_of(h))
        assert not store.check_approval(code)
        st, _, page = http('GET', f'{srv.base}/login?req={pending(store)}&code={code}')
        assert 'expired or already used' in page and f'value="{code}"' not in page
        assert http('POST', srv.base + '/login', form={'req': pending(store), 'approval': code})[0] == 401


def test_code_is_released_when_the_approve_step_fails(monkeypatch):
    with Server() as srv:
        store = srv.provider.store
        code = store.create_approval()

        def boom(req_id, subject='admin'):
            raise ValueError('authorization request expired or unknown')
        monkeypatch.setattr(srv.provider, 'complete_authorization', boom)
        st, h, _ = http('POST', srv.base + '/login', form={'req': pending(store), 'approval': code})
        assert st == 400 and cookie_of(h) is None
        assert store.check_approval(code)


def test_code_not_spent_on_an_expired_request():
    with Server() as srv:
        store = srv.provider.store
        code = store.create_approval()
        assert http('POST', srv.base + '/login', form={'req': 'gone', 'approval': code})[0] == 400
        assert store.check_approval(code)


def test_full_pkce_flow_with_one_click_approve():
    with Server() as srv:
        jar = {'Cookie': f'{A.SESSION_COOKIE}={session_for(srv.provider.store)}'}
        st, _, body = http('POST', srv.base + '/register', body={
            'redirect_uris': [REDIRECT], 'token_endpoint_auth_method': 'none',
            'grant_types': ['authorization_code'], 'response_types': ['code'], 'client_name': '<Grok>'})
        client = json.loads(body)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        q = urllib.parse.urlencode({'response_type': 'code', 'client_id': client['client_id'],
                                    'redirect_uri': REDIRECT, 'code_challenge': challenge,
                                    'code_challenge_method': 'S256', 'state': 'z', 'scope': A.SCOPE_READ})
        _, h, _ = http('GET', srv.base + '/authorize?' + q)
        login_url = hdr(h, 'location')
        st, _, page = http('GET', login_url, headers=jar)
        assert '&lt;Grok&gt;' in page and '<Grok>' not in page   # client name shown, escaped
        req = urllib.parse.parse_qs(urllib.parse.urlsplit(login_url).query)['req'][0]
        st, h, _ = http('POST', srv.base + '/login', form={'req': req, 'csrf': csrf_from(page)}, headers=jar)
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(hdr(h, 'location')).query)['code'][0]
        st, _, body = http('POST', srv.base + '/token', form={
            'grant_type': 'authorization_code', 'code': code, 'redirect_uri': REDIRECT,
            'client_id': client['client_id'], 'code_verifier': verifier})
        assert st == 200, body


# ---------------------------------------------------------------------------
# /login/session magic link

def test_login_session_link_get_does_not_consume_and_post_signs_in():
    with Server() as srv:
        store = srv.provider.store
        code = store.create_approval()
        st, h, page = http('GET', f'{srv.base}/login/session?code={code}')
        assert st == 200 and cookie_of(h) is None and store.check_approval(code)
        assert f'name="approval" value="{code}"' in page
        st, h, page = http('POST', srv.base + '/login/session', form={'approval': code})
        assert st == 200 and 'Signed in' in page and A.verify_session(store, cookie_of(h))
        assert http('POST', srv.base + '/login/session', form={'approval': code})[0] == 401


def test_login_session_opens_the_newest_pending_request():
    with Server() as srv:
        store = srv.provider.store
        pending(store)
        newest = pending(store, 's2')
        code = store.create_approval()
        st, h, _ = http('POST', srv.base + '/login/session', form={'approval': code})
        assert st == 303 and hdr(h, 'location') == f'/login?req={newest}'
        assert store.pop_pending(newest, consume=False)   # opened, not approved


# ---------------------------------------------------------------------------
# CLI

def test_approve_link_points_at_latest_pending_or_session_page(capsys, monkeypatch):
    monkeypatch.setenv('TANGENTSWARM_AUTH_ISSUER', 'https://swarm.example.test')
    store = A.AuthStore()
    assert auth_cli.main(['approve', '--link']) == 0
    url = urllib.parse.urlsplit(capsys.readouterr().out.strip())
    assert (url.scheme, url.netloc, url.path) == ('https', 'swarm.example.test', '/login/session')
    assert store.check_approval(urllib.parse.parse_qs(url.query)['code'][0])

    req = pending(store)
    assert auth_cli.main(['approve', '--link']) == 0
    url = urllib.parse.urlsplit(capsys.readouterr().out.strip())
    q = urllib.parse.parse_qs(url.query)
    assert url.path == '/login' and q['req'] == [req] and store.check_approval(q['code'][0])

    assert auth_cli.main(['login-link']) == 0      # always the session page
    assert urllib.parse.urlsplit(capsys.readouterr().out.strip()).path == '/login/session'

    assert auth_cli.main(['approve']) == 0          # plain approve is unchanged
    assert capsys.readouterr().out.startswith('one-time approval code')


def test_approve_link_ttl_is_honored(capsys, monkeypatch):
    monkeypatch.setattr(A.time, 'time', lambda: 5000.0)
    assert auth_cli.main(['login-link', '--ttl', '90']) == 0
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(capsys.readouterr().out.strip()).query)['code'][0]
    store = A.AuthStore()
    assert store.check_approval(code)
    monkeypatch.setattr(A.time, 'time', lambda: 5000.0 + 91)
    assert not store.check_approval(code)
    with pytest.raises(SystemExit):
        auth_cli.main(['login-link', '--ttl', '0'])
