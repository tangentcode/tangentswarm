"""External issuer with an account allowlist (#945): auth.minavo.app signs in anyone, and does
not know the tangentswarm:* scopes. Only the allowed account gets in, and gets our scopes."""
import json
import pathlib
import shlex
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from tangentswarm import auth as A
from test_http_auth import ISSUER, Mcp, Server, http

UNIT = pathlib.Path(__file__).resolve().parent.parent / 'deploy' / 'swarm-mcp-oauth.service'
OWNER = 'owner'


@pytest.fixture
def issuer(tmp_path, monkeypatch):
    """An ES256 issuer like tc-auth. Returns mint(**claims)."""
    for env in [*A.ENV_KEYS.values(), *A.LIST_ENV_KEYS.values(), 'TANGENTSWARM_AUTH_ACCEPT_LOCAL_TOKENS']:
        monkeypatch.delenv(env, raising=False)
    key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    jwk.update({'kid': 'k1', 'use': 'sig', 'alg': 'ES256'})
    f = tmp_path / 'jwks.json'
    f.write_text(json.dumps({'keys': [jwk]}))
    monkeypatch.setenv('TANGENTSWARM_AUTH_MODE', 'external')
    monkeypatch.setenv('TANGENTSWARM_AUTH_ISSUER', ISSUER)
    monkeypatch.setenv('TANGENTSWARM_AUTH_JWKS_FILE', str(f))

    def mint(aud, **claims):
        now = int(time.time())
        body = {'iss': ISSUER, 'sub': '7', 'uid': OWNER, 'aud': aud, 'scope': 'files:read',
                'client_id': 'grok', 'iat': now, 'exp': now + 600, **claims}
        return jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm='ES256',
                          headers={'kid': 'k1', 'typ': 'at+jwt'})
    return mint


@pytest.fixture
def allow(issuer, monkeypatch):
    monkeypatch.setenv('TANGENTSWARM_AUTH_SUBJECT_CLAIM', 'uid')
    monkeypatch.setenv('TANGENTSWARM_AUTH_ALLOWED_SUBJECTS', OWNER)
    monkeypatch.setenv('TANGENTSWARM_AUTH_REQUIRED_SCOPES', ' '.join(A.ALL_SCOPES))
    monkeypatch.setenv('TANGENTSWARM_AUTH_GRANTED_SCOPES', ' '.join(A.ALL_SCOPES))
    return issuer


def test_owner_connects_and_every_other_account_is_refused(allow, capfd):
    with Server() as srv:
        aud = srv.base + '/mcp'
        m = Mcp(srv, allow(aud))
        assert m.initialize()[0] == 200
        res = m.call('tools/call', {'name': 'send_keys', 'arguments': {'target': 'x:0', 'text': 'no'}})
        assert 'insufficient_scope' not in json.dumps(res)
        for claims in ({'uid': 'mallory'}, {'uid': None}, {'uid': [OWNER]}, {'uid': OWNER.upper()},
                       # another account cannot get in with our scopes, or with the owner's name in sub
                       {'uid': 'mallory', 'scope': ' '.join(A.ALL_SCOPES), 'sub': OWNER}):
            assert Mcp(srv, allow(aud, **claims)).initialize()[0] == 401, claims
        # the owner's token for another resource of the same issuer
        assert Mcp(srv, allow('https://api.example.test/mcp')).initialize()[0] == 401
    assert "uid='mallory' is not in allowed_subjects" in capfd.readouterr().err


@pytest.mark.parametrize('advertised', [None, 'files:read'])
def test_metadata_never_names_scopes_the_issuer_does_not_know(allow, monkeypatch, advertised):
    if advertised:
        monkeypatch.setenv('TANGENTSWARM_AUTH_ADVERTISED_SCOPES', advertised)
    with Server() as srv:
        st, _, text = http('GET', srv.base + '/.well-known/oauth-protected-resource/mcp')
        prm = json.loads(text)
        assert st == 200 and prm['resource'] == srv.base + '/mcp'
        assert [u.rstrip('/') for u in prm['authorization_servers']] == [ISSUER]
        assert prm.get('scopes_supported') == ([advertised] if advertised else None)
        # no sign-in of our own is left
        assert http('GET', srv.base + '/login')[0] == 404
        assert http('POST', srv.base + '/register', body={})[0] == 404


def test_allowlist_alone_keeps_the_scopes_of_the_token(allow, monkeypatch):
    monkeypatch.delenv('TANGENTSWARM_AUTH_GRANTED_SCOPES')
    with Server() as srv:
        aud = srv.base + '/mcp'
        assert Mcp(srv, allow(aud)).initialize()[0] == 403
        assert Mcp(srv, allow(aud, scope=' '.join(A.ALL_SCOPES))).initialize()[0] == 200


def test_tokens_of_the_old_builtin_server_are_refused_when_local_tokens_are_off(allow, monkeypatch):
    tok, _, _ = A.AuthStore().issue_token('grok', A.ALL_SCOPES, 3600)
    monkeypatch.setenv('TANGENTSWARM_AUTH_ACCEPT_LOCAL_TOKENS', 'false')
    with Server() as srv:
        assert Mcp(srv, tok).initialize()[0] == 401


def test_introspected_token_is_checked_against_the_allowlist(monkeypatch):
    cfg = A.AuthConfig(mode='external', issuer_url=ISSUER, resource_url='http://127.0.0.1:1/mcp',
                       introspection_url='http://introspect.test/', accept_local_tokens=False,
                       allowed_subjects=['7'], granted_scopes=[A.SCOPE_READ])
    v = A.ExternalTokenVerifier(cfg, jwks={'keys': []})
    monkeypatch.setattr(v, 'introspect', lambda t: {'sub': 7 if t == 'mine' else 8, 'scope': A.SCOPE_SHELL})
    assert v.verify_sync('mine').scopes == [A.SCOPE_READ]
    assert v.verify_sync('other') is None


@pytest.mark.parametrize('env', [
    {'ALLOWED_SUBJECTS': ''},                                         # empty is not "everyone"
    {'GRANTED_SCOPES': A.SCOPE_READ},                                 # scopes for every account
    {'ALLOWED_SUBJECTS': OWNER, 'GRANTED_SCOPES': 'tangentswarm:raed'},
    {'ALLOWED_SUBJECTS': OWNER, 'GRANTED_SCOPES': ''},
])
def test_unsafe_config_refuses_to_start(issuer, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv('TANGENTSWARM_AUTH_' + k, v)
    with pytest.raises(ValueError):
        A.load_auth_config()


@pytest.mark.parametrize('text,want', [('allowed_subjects: 7', ['7']), ('allowed_subjects: [7, x]', ['7', 'x']),
                                       ('allowed_subjects:', None)])
def test_yaml_allowlist(issuer, text, want):
    A.config_file().parent.mkdir(parents=True, exist_ok=True)
    A.config_file().write_text(text + '\n')
    if want is None:
        with pytest.raises(ValueError):
            A.load_auth_config()
    else:
        assert A.load_auth_config().allowed_subjects == want


def test_shipped_unit_lets_in_one_account_only(issuer, monkeypatch):
    lines = UNIT.read_text().splitlines()
    env = dict(shlex.split(l.split('=', 1)[1])[0].split('=', 1) for l in lines if l.startswith('Environment='))
    for k, v in env.items():
        if k.startswith('TANGENTSWARM_AUTH_'):
            monkeypatch.setenv(k, v)
    argv = shlex.split(next(l for l in lines if l.startswith('ExecStart=')).split('=', 1)[1])
    opt = {a: argv[i + 1] for i, a in enumerate(argv[:-1]) if a.startswith('--')}
    cfg = A.load_auth_config(overrides={'mode': opt['--auth-mode'], 'issuer_url': opt['--issuer'],
                                        'resource_url': opt['--public-url']})
    assert cfg.mode == 'external' and cfg.issuer_url == 'https://auth.minavo.app'
    assert len(cfg.allowed_subjects) == 1 and cfg.subject_claim == 'uid'
    assert cfg.required_scopes == cfg.granted_scopes == A.ALL_SCOPES
    assert not set(cfg.advertised_scopes) & set(A.ISSUABLE_SCOPES)
    assert not cfg.accept_local_tokens
