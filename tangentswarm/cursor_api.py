"""A small client for the Cursor cloud agents API (tangentswarm #188).

The key is a secret on tcode only, never in the repository. It comes from the first of:

1. $CURSOR_API_KEY
2. the file $SWARM_CURSOR_KEY_FILE
3. ~/.config/tangentswarm/cursor_api_key (or under $TANGENTSWARM_CONFIG_DIR)

A key file must not be readable by group or others (chmod 600). The key is never logged.
"""
import json
import os
import re
import urllib.error
import urllib.request

from . import apikey, paths

BASE = os.environ.get('SWARM_CURSOR_API', 'https://api.cursor.com')
ENV_KEY = 'CURSOR_API_KEY'
ENV_KEY_FILE = 'SWARM_CURSOR_KEY_FILE'
KEY_NAME = 'cursor_api_key'
TIMEOUT = 60
urlopen = urllib.request.urlopen  # tests replace it: no network in a test


class CursorError(RuntimeError):
    pass


class BillingError(CursorError):
    """tangentswarm #708: Cursor refused the call for billing ("Your prepaid balance is used up").
    A retry cannot help until someone adds funds, so the swarm does not retry it."""


BILLING_CODES = (400, 402, 403)
BILLING_RE = re.compile(r'prepaid balance|balance is used up|billing|quota|top[- ]?up|payment required|'
                        r'insufficient (?:funds|credits?|balance)|out of credits|add funds', re.I)


def is_billing(code, text):
    """True when an HTTP error is a billing or balance refusal: 402, or 400/403 with billing
    words. A 5xx, a 429 or a timeout is temporary and never counts."""
    return code == 402 or (code in BILLING_CODES and BILLING_RE.search(text or '') is not None)


def key_file(env=None):
    env = os.environ if env is None else env
    return env.get(ENV_KEY_FILE) or str(paths.config_dir() / KEY_NAME)


def key_configured(env=None):
    """True when a key is set ($CURSOR_API_KEY) or a key file exists. Reads no secret."""
    env = os.environ if env is None else env
    return bool(env.get(ENV_KEY)) or os.path.isfile(os.path.expanduser(key_file(env)))


def load_key(env=None):
    env = os.environ if env is None else env
    if env.get(ENV_KEY):
        key = env[ENV_KEY].strip()
    else:
        try:
            key = apikey._read_key_file(key_file(env), prog='swarm-cursor')
        except apikey.ApiKeyError as e:
            raise CursorError(str(e)) from None
    if not key:
        raise CursorError('the Cursor API key is empty')
    return key


class Client:
    """The calls the swarm uses: launch, status, follow-up and the conversation."""

    def __init__(self, key=None, base=None, opener=None):
        self._key = key
        self.base = (base or BASE).rstrip('/')
        self.opener = opener

    def call(self, method, path, body=None):
        key = self._key or load_key()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            'Authorization': f'Bearer {key}', 'Content-Type': 'application/json', 'Accept': 'application/json'})
        try:
            with (self.opener or urlopen)(req, timeout=TIMEOUT) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors='replace')[:300] if hasattr(e, 'read') else ''
            kind = BillingError if is_billing(e.code, text) else CursorError
            raise kind(f"{method} {path}: HTTP {e.code}: {text}") from None
        except (urllib.error.URLError, OSError) as e:
            raise CursorError(f"{method} {path}: {type(e).__name__}: {str(e)[:200]}") from None
        try:
            return json.loads(raw or b'{}')
        except ValueError:
            raise CursorError(f"{method} {path}: the answer is not JSON") from None

    def launch(self, prompt, pr_url, model=None):
        """Start an agent on the existing PR pr_url: it pushes to that PR's head branch
        (source.prUrl with target.autoBranch false; branchName would ask for a new branch). It
        opens no PR of its own (the swarm already made the draft). Returns the agent record."""
        body = {'prompt': {'text': prompt}, 'source': {'prUrl': pr_url},
                'target': {'autoCreatePr': False, 'autoBranch': False}}
        if model:
            body['model'] = model
        return self.call('POST', '/v0/agents', body)

    def models(self):
        """The model names a launch may ask for (GET /v0/models: {"models": [...]}). Raises
        CursorError when the answer has no list: a guess here could launch on the paid default."""
        names = self.call('GET', '/v0/models').get('models')
        if not isinstance(names, list):
            raise CursorError(f"GET /v0/models: no model list: {str(names)[:200]}")
        return [str(m) for m in names if isinstance(m, str) and m.strip()]

    def status(self, agent):
        """{id, status (CREATING, RUNNING, FINISHED, ERROR, EXPIRED), summary, target, ...}"""
        return self.call('GET', f'/v0/agents/{agent}')

    def followup(self, agent, text):
        return self.call('POST', f'/v0/agents/{agent}/followup', {'prompt': {'text': text}})

    def conversation(self, agent):
        return self.call('GET', f'/v0/agents/{agent}/conversation')
