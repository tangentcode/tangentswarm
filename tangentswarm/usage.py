"""swarm-usage: collect the usage of the AI accounts for the swarm page (tangentswarm #232).

Plain stdlib Python, no LLM and no AI tokens. One small reader per provider returns one row:

    {provider, plan, used, limit, unit, resets_at, fetched_at, source, error}

plus `window` (the window the row shows) and `windows` (every window the source gave).
A provider with several windows (a 5-hour block and a weekly one) shows the window that is
nearest to its limit. A provider with no readable source gives error "no source", so the page
shows it as unknown and never guesses a number.

Sources (checked on tcode, 2026-12-08). No reader ever scrapes a browser session.

  Claude  GET https://api.anthropic.com/api/oauth/usage (header anthropic-beta: oauth-2025-04-20),
          the endpoint that Claude Code's own /usage reads. The token is claudeAiOauth.accessToken in
          ~/.claude/.credentials.json (chmod 600), which Claude Code writes and renews. This reader
          never renews the token itself: a renewal turns the refresh token over and would sign
          Claude Code out. An expired token gives error "token expired".
  Codex   GET https://chatgpt.com/backend-api/wham/usage, the endpoint that the Codex CLI's
          /status reads. The token is tokens.access_token (and tokens.account_id) in
          ~/.codex/auth.json (chmod 600), written by `codex login`. An API-key login has no plan
          usage: "no source". The Codex CLI renews the token when it runs; a stale token gives
          "HTTP 401". With no ~/.codex/auth.json Codex shows "no source" until someone runs
          `codex login` with the ChatGPT account (#376). The answer names its windows primary and
          secondary, not 5-hour and weekly, and one can be null: the label comes from the
          duration, and only a reported window is in the row (#1076).
  Muse    `muse usage --json`, the Muse CLI's own command (no model turn), run on the host.
          It prints {"allowance": SubscriptionUsage or null, "reason", "hint"}. The shape of
          SubscriptionUsage comes from `muse schema generate-json-schema --experimental`:
          {tier, observedAtMs, window: {usedPercent, resetsAtMs, windowDurationMins},
          weekly: {usedPercent, resetsAtMs}}. usedPercent may pass 100 (over quota); it is kept.
          This is the only source: `muse usage` is the CLI form of the MSP method usage/refresh
          (`muse serve`), and usage/read gives only what a live session saw. Checked on tcode
          2026-12-08 (#378): usage/refresh says subscriptionActive true (tier "Muse Code Power
          Usage") but the server sends no usage object, so the CLI prints reason
          "server_sent_no_usage". That happens with Muse use inside the current weekly window
          too, and no session log under ~/.local/share/muse ever held a usage event. So the row
          keeps the honest error "no usage data (server_sent_no_usage)" until the server sends
          numbers; the reader then fills used, limit and resets_at with no change.
          Next to it, the row has `tokens`: the local token counts of the Muse sessions on this
          host over 5 hours, 7 days and 30 days (muselogs.py, #1077), or `tokens_error` when the
          logs cannot be read. They are never turned into a percentage.
          usage/changed (#1077, checked 2027-01-02): a host sends it to its own clients only. A
          swarm worker is the Muse terminal UI, which has no attach endpoint by default, and it
          writes no such event to its session log. So there is no observation to save.
  Gemini  `agy usage --json`, the account quota command of the Antigravity CLI (agy, the Gemini
          agent on tcode; no model turn), run on the host (checked 2026-12-08, tangentswarm #377).
          agy reads its own login, ~/.gemini/antigravity-cli/antigravity-oauth-token (chmod 600);
          this reader never opens that file. It prints {"status": "SUCCESS", "command": {"data":
          {"groups": [{name, buckets: [{id, window ("weekly" or "5h"), remaining_fraction (0..1),
          reset_time (ISO; 1970-01-01 when the bucket was never used)}]}]}}}. The row shows the
          "Gemini Models" group: used = 100 * (1 - remaining_fraction). agy gives no plan name.
          The old Gemini CLI (gemini) has no account usage command; its /stats counts one session.
  Grok    pushed (tangentswarm #434). `grok usage` prints the tokens of one session, not the account,
          so there is no host source. A MethBot routine reads the Grok Bot account usage tool and
          POSTs the row to /api/usage/push (status_api.py) with the push key
          (~/.config/tangentswarm/usage-push-key, chmod 600). push() keeps the newest row per
          provider in usage-pushed.json next to the cache, and public() shows it like a read row.
          A row whose resets_at has passed shows as unknown: the old number is no longer true.
  Cursor: no row. Its usage page needs a browser session.

Credentials are read from files on the host only. A credential file that group or others can
read is refused. A token never goes into a row, an error or a log line.

Cache and debounce: the rows go to $TANGENTSWARM_STATE_DIR/usage.json (default
~/.local/state/tangentswarm/usage.json). A refresh holds usage.lock across the read of the
cache, the fetch and the atomic write. A refresh is a no-op while the cache is younger than
$SWARM_USAGE_MIN_AGE_MIN minutes (default 3). The swarm-usage timer (deploy/) runs a refresh
every 15 minutes; POST /api/usage/refresh (status_api.py) runs one on demand.

    swarm-usage              refresh (debounced) and print one line per provider
    swarm-usage --force      refresh even when the cache is young
    swarm-usage --show       print the cache, fetch nothing
    swarm-usage --json       print the report as JSON
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import muselogs, paths

FIELDS = ('provider', 'plan', 'used', 'limit', 'unit', 'resets_at', 'fetched_at', 'source', 'error')
NO_SOURCE = 'no source'
DEFAULT_MIN_AGE_MIN = 3
HTTP_TIMEOUT = 15
RUN_TIMEOUT = 60
USER_AGENT = 'swarm-usage (tangentswarm)'

CLAUDE_URL = 'https://api.anthropic.com/api/oauth/usage'
CODEX_URL = 'https://chatgpt.com/backend-api/wham/usage'


class NoSource(Exception):
    """The provider has no readable source on this host."""


class UsageError(Exception):
    """A source exists but did not give usage. The message is safe to show (no token)."""


class PushError(ValueError):
    """A pushed row is not valid. The message is safe to show."""


def iso(t):
    """Epoch seconds -> '2026-12-08T03:04:05Z' (None stays None)."""
    if t is None:
        return None
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def row(provider, **kw):
    r = dict.fromkeys(FIELDS)
    r['provider'] = provider
    r.update(kw)
    return r


# ---------------------------------------------------------------------------
# the host: files, HTTP and commands (tests replace each one)

def http_get(url, headers, timeout=HTTP_TIMEOUT):
    """GET url and parse JSON. Errors name the status or the error type, never a header."""
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json', **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raise UsageError(f'HTTP {e.code}') from None
    except (urllib.error.URLError, OSError) as e:
        raise UsageError(f'fetch failed: {type(getattr(e, "reason", e)).__name__}') from None
    except ValueError:
        raise UsageError('the answer is not JSON') from None


def run_cmd(argv, timeout=RUN_TIMEOUT):
    """Run argv with no stdin. -> (exit code, stdout)."""
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise UsageError(f'{Path(argv[0]).name} gave no answer in {timeout} s') from None
    except OSError as e:
        raise UsageError(f'{Path(argv[0]).name} did not run: {type(e).__name__}') from None
    return p.returncode, p.stdout


class Host:
    """Where the readers look. home, http, run, which and now can be replaced (tests use fixtures).
    muse_state: the file that keeps what muselogs read before (None: read every log)."""

    def __init__(self, home=None, http=None, run=None, which=None, now=None, muse_state=None):
        self.home = Path(home) if home else Path.home()
        self.http = http or http_get
        self.run = run or run_cmd
        self.which = which or shutil.which
        self.now = now or time.time
        self.muse_state = muse_state

    def cred(self, rel):
        """The JSON of a private credential file under home. Missing: NoSource."""
        p = self.home / rel
        try:
            st = p.stat()
        except FileNotFoundError:
            raise NoSource(rel) from None
        if st.st_mode & 0o077:
            raise UsageError(f'~/{rel} is readable by group/others; chmod 600 it')
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            raise UsageError(f'~/{rel} is not readable JSON') from None


# ---------------------------------------------------------------------------
# readers

def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _pick(provider, plan, source, windows):
    """One row from [(label, used %, resets_at iso)]: the window nearest to its limit."""
    wins = [{'window': lb, 'used': u, 'resets_at': r} for lb, u, r in windows if _num(u) is not None]
    if not wins:
        raise UsageError('the answer has no usage window')
    top = max(wins, key=lambda w: w['used'])
    return row(provider, plan=plan, used=round(top['used'], 1), limit=100, unit='%', resets_at=top['resets_at'],
               source=source, window=top['window'], windows=wins)


def _label(secs):
    secs = _num(secs)
    if not secs:
        return 'window'
    if secs % 86400 == 0:
        return f'{int(secs // 86400)}-day'
    return f'{round(secs / 3600)}-hour'


def read_claude(host):
    cred = host.cred('.claude/.credentials.json').get('claudeAiOauth') or {}
    token = cred.get('accessToken')
    if not token:
        raise NoSource('no Claude Code login')
    exp = _num(cred.get('expiresAt'))
    if exp is not None and exp / 1000 <= host.now():
        raise UsageError('token expired; Claude Code renews it on its next request')
    d = host.http(CLAUDE_URL, {'Authorization': f'Bearer {token}', 'anthropic-beta': 'oauth-2025-04-20'})
    if not isinstance(d, dict):
        raise UsageError('the answer is not an object')
    names = (('five_hour', '5-hour'), ('seven_day', '7-day'), ('seven_day_opus', '7-day Opus'),
             ('seven_day_sonnet', '7-day Sonnet'))
    wins = [(lb, (d.get(k) or {}).get('utilization'), (d.get(k) or {}).get('resets_at'))
            for k, lb in names if isinstance(d.get(k), dict)]
    return _pick('Claude', cred.get('subscriptionType'), 'api.anthropic.com/api/oauth/usage', wins)


def read_codex(host):
    tokens = host.cred('.codex/auth.json').get('tokens') or {}
    token = tokens.get('access_token')
    if not token:
        raise NoSource('an API-key login has no plan usage')
    h = {'Authorization': f'Bearer {token}'}
    if tokens.get('account_id'):
        h['ChatGPT-Account-Id'] = str(tokens['account_id'])
    d = host.http(CODEX_URL, h)
    if not isinstance(d, dict):
        raise UsageError('the answer is not an object')
    rl = d.get('rate_limit') or {}
    wins = []
    for k in ('primary_window', 'secondary_window'):
        w = rl.get(k)
        if isinstance(w, dict):
            reset = _num(w.get('reset_at'))
            wins.append((_label(w.get('limit_window_seconds')), w.get('used_percent'), iso(reset)))
    return _pick('Codex', d.get('plan_type'), 'chatgpt.com/backend-api/wham/usage', wins)


def read_muse(host):
    exe = host.which('muse') or next((str(p) for p in [host.home / '.local/bin/muse'] if p.exists()), None)
    if not exe:
        raise NoSource('no muse CLI')
    try:
        r = _muse_allowance(host, exe)
    except UsageError as e:
        r = row('Muse', error=str(e))
    try:
        r['tokens'] = muselogs.totals(host.home / muselogs.ROOT, host.muse_state, host.now)
    except muselogs.Unreadable as e:
        r['tokens_error'] = str(e)
    except Exception as e:   # the percentage stays when the log reader has a bug
        r['tokens_error'] = f'log reader failed: {type(e).__name__}'
    return r


def _muse_allowance(host, exe):
    rc, out = host.run([exe, 'usage', '--json'])
    if rc != 0:
        raise UsageError(f'muse usage --json exited {rc}')
    try:
        d = json.loads(out)
    except ValueError:
        raise UsageError('muse usage --json did not print JSON') from None
    d = d if isinstance(d, dict) else {}
    a = d.get('allowance')
    if not isinstance(a, dict):
        reason = d.get('reason') if isinstance(d.get('reason'), str) else None
        raise UsageError(f"no usage data ({reason or 'no allowance'})")
    wins = []
    for k in ('window', 'weekly'):
        w = a.get(k)
        if isinstance(w, dict):
            lb = _label((_num(w.get('windowDurationMins')) or 0) * 60) if k == 'window' else '7-day'
            reset = _num(w.get('resetsAtMs'))
            wins.append((lb, w.get('usedPercent'), iso(reset / 1000 if reset is not None else None)))
    return _pick('Muse', a.get('tier'), 'muse usage --json', wins)


AGY_WINDOWS = {'weekly': '7-day', '5h': '5-hour'}
AGY_GROUP = 'Gemini Models'


def _agy_reset(v):
    """agy's reset_time, or None when it is not a time (agy gives the epoch for a bucket never used)."""
    if not isinstance(v, str) or not v or v.startswith('1970-01-01'):
        return None
    return v


def read_gemini(host):
    exe = host.which('agy') or next((str(p) for p in [host.home / '.local/bin/agy'] if p.exists()), None)
    if not exe:
        raise NoSource('no agy CLI')
    rc, out = host.run([exe, 'usage', '--json'])
    if rc != 0:
        raise UsageError(f'agy usage --json exited {rc}')
    try:
        d = json.loads(out)
    except ValueError:
        raise UsageError('agy usage --json did not print JSON') from None
    if not isinstance(d, dict):
        raise UsageError('agy usage --json did not print an object')
    if d.get('status') != 'SUCCESS':
        st = d.get('status')
        raise UsageError(f"agy usage status {st if isinstance(st, str) and st.isidentifier() else 'not SUCCESS'}")
    data = (d.get('command') or {}).get('data') if isinstance(d.get('command'), dict) else None
    groups = (data or {}).get('groups') if isinstance(data, dict) else None
    group = next((g for g in groups or [] if isinstance(g, dict) and g.get('name') == AGY_GROUP), None)
    if group is None:
        raise UsageError(f'agy usage has no {AGY_GROUP} group')
    wins = []
    for b in group.get('buckets') or []:
        if not isinstance(b, dict):
            continue
        left = _num(b.get('remaining_fraction'))
        w = b.get('window')
        lb = AGY_WINDOWS.get(w) or (w if isinstance(w, str) and w else 'window')
        wins.append((lb, None if left is None else max(0.0, min(100.0, 100 * (1 - left))),
                     _agy_reset(b.get('reset_time'))))
    return _pick('Gemini', None, 'agy usage --json', wins)


READERS = (('Claude', read_claude), ('Codex', read_codex), ('Muse', read_muse), ('Gemini', read_gemini))


def read_one(name, fn, host):
    """Run one reader. Any failure is a row with an error, never an exception."""
    try:
        r = fn(host)
    except NoSource:
        r = row(name, error=NO_SOURCE)
    except UsageError as e:
        r = row(name, error=str(e))
    except Exception as e:   # a reader bug: show its type, never its text (it could hold a token)
        r = row(name, error=f'reader failed: {type(e).__name__}')
    r['fetched_at'] = iso(host.now())
    return r


def collect(host=None, readers=READERS):
    """Every provider's row, in the order of readers. The readers run in parallel."""
    host = host or Host()
    with ThreadPoolExecutor(max_workers=len(readers) or 1) as ex:
        futs = [ex.submit(read_one, name, fn, host) for name, fn in readers]
        return [f.result() for f in futs]


# ---------------------------------------------------------------------------
# pushed rows (tangentswarm #434): providers with no host source, posted by a routine

PUSH_PROVIDERS = {'grok': 'Grok'}
PUSH_SOURCE = 'pushed to /api/usage/push'
PUSH_KEY_FILE = 'usage-push-key'
PUSH_KEY_MIN = 32


def _epoch(v):
    """An ISO time (Z or an offset) or epoch seconds -> epoch seconds, else None."""
    if _num(v) is not None:
        return float(v)
    if not isinstance(v, str) or not v.strip():
        return None
    try:
        d = datetime.fromisoformat(v.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _text(body, k, n):
    v = body.get(k)
    if v is None:
        return None
    if not isinstance(v, str) or len(v) > n:
        raise PushError(f'{k} must be a string of at most {n} characters')
    return v.strip() or None


def parse_push(body, now):
    """The row of a POST /api/usage/push body: {provider, used, limit, unit, resets_at, plan}
    and optionally window and observed_at (when the routine read the numbers; default now).
    Raises PushError with a safe message."""
    if not isinstance(body, dict):
        raise PushError('the body must be a JSON object')
    prov = PUSH_PROVIDERS.get(str(body.get('provider') or '').strip().lower())
    if prov is None:
        raise PushError(f"provider must be one of: {', '.join(sorted(PUSH_PROVIDERS))}")
    used, limit = _num(body.get('used')), _num(body.get('limit'))
    if used is None or used < 0:
        raise PushError('used must be a number, 0 or more')
    if limit is None or limit <= 0:
        raise PushError('limit must be a number above 0')
    resets = None
    if body.get('resets_at') is not None:
        resets = _epoch(body.get('resets_at'))
        if resets is None:
            raise PushError('resets_at must be an ISO time or epoch seconds')
    observed = now
    if body.get('observed_at') is not None:
        observed = _epoch(body.get('observed_at'))
        if observed is None:
            raise PushError('observed_at must be an ISO time or epoch seconds')
        observed = min(observed, now)   # a clock ahead of ours cannot win over later pushes
    r = row(prov, plan=_text(body, 'plan', 80), used=round(used, 1), limit=limit,
            unit=_text(body, 'unit', 16) or '', resets_at=iso(resets), fetched_at=iso(observed),
            source=PUSH_SOURCE, window=_text(body, 'window', 40))
    r['observed_ts'] = observed
    r['pushed_at'] = iso(now)
    return r


def pushed_view(r, now):
    """A stored pushed row as the page shows it. After resets_at the number is no longer true:
    the row is unknown (no used), never a guess."""
    out = {k: v for k, v in r.items() if k != 'observed_ts'}
    reset = _epoch(r.get('resets_at'))
    if reset is not None and reset <= now:
        out['used'] = None
        out['error'] = f"the window reset at {r.get('resets_at')}, after the last push ({r.get('fetched_at')})"
    return out


def push_key(path=None):
    """The push key from ~/.config/tangentswarm/usage-push-key, or None when there is no file.
    A file that group or others can read, or a short key, is an error (ValueError)."""
    p = Path(path) if path else paths.config_dir() / PUSH_KEY_FILE
    try:
        st = p.stat()
    except FileNotFoundError:
        return None
    if st.st_mode & 0o077:
        raise ValueError(f'{p} is readable by group/others; chmod 600 it')
    key = p.read_text().strip()
    if len(key) < PUSH_KEY_MIN:
        raise ValueError(f'the push key in {p} is shorter than {PUSH_KEY_MIN} characters')
    return key


# ---------------------------------------------------------------------------
# cache and debounce

def min_age_s(env=None):
    """The debounce in seconds, from $SWARM_USAGE_MIN_AGE_MIN (minutes, default 3)."""
    env = os.environ if env is None else env
    v = (env.get('SWARM_USAGE_MIN_AGE_MIN') or '').strip()
    if not v:
        return DEFAULT_MIN_AGE_MIN * 60
    try:
        m = float(v)
    except ValueError:
        raise ValueError(f'SWARM_USAGE_MIN_AGE_MIN must be a number of minutes, not {v!r}') from None
    if m < 0:
        raise ValueError('SWARM_USAGE_MIN_AGE_MIN must not be negative')
    return m * 60


class Cache:
    """The usage cache file and its lock. refresh() is debounced; read() never fetches."""

    def __init__(self, path=None, host=None, min_age=None, readers=READERS, clock=time.time):
        self.path = Path(path) if path else paths.state_dir() / 'usage.json'
        self.host = host
        self._min_age = min_age
        self.readers = readers
        self.clock = clock

    @property
    def min_age(self):
        return self._min_age if self._min_age is not None else min_age_s()

    def read(self):
        """The cached report, or None when there is none (or it is unreadable)."""
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None
        return d if isinstance(d, dict) and isinstance(d.get('providers'), list) else None

    @contextlib.contextmanager
    def _locked(self):
        paths.ensure_private_dir(self.path.parent)
        fd = os.open(self.path.with_name(self.path.name + '.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _write(self, rep, path=None):
        path = path or self.path
        tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(rep, f, indent=1)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def refresh(self, force=False):
        """-> (report, refreshed). Under the lock: read the cache again; when it is younger than
        min_age (and not force), change nothing. Else fetch every provider and write the cache.
        A failed write leaves the old cache, so the next refresh fetches again."""
        min_age = self.min_age
        with self._locked():
            cur = self.read()
            ts = _num((cur or {}).get('fetched_ts'))
            if not force and ts is not None and 0 <= self.clock() - ts < min_age:
                return cur, False
            host = self.host or Host(muse_state=self.path.with_name(muselogs.STATE_FILE))
            rows = collect(host, self.readers)
            t = self.clock()
            rep = {'providers': rows, 'fetched_at': iso(t), 'fetched_ts': t}
            self._write(rep)
            return rep, True

    @property
    def pushed_path(self):
        """The pushed rows, next to the cache (tangentswarm #434)."""
        return self.path.with_name('usage-pushed.json')

    def read_pushed(self):
        """{provider: stored row} of the pushed rows ({} when there are none)."""
        try:
            d = json.loads(self.pushed_path.read_text())
        except (OSError, ValueError):
            return {}
        rows = d.get('rows') if isinstance(d, dict) else None
        return {k: v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}

    def push(self, r):
        """Store a row from parse_push. -> (stored row, accepted). Under usage.lock: read the
        pushed rows again; a row observed before the stored one (a late or replayed push) changes
        nothing. The file is written atomically, so a failed write keeps the old row."""
        with self._locked():
            rows = self.read_pushed()
            old = rows.get(r['provider'])
            if old and (_num(old.get('observed_ts')) or 0) > r['observed_ts']:
                return old, False
            rows[r['provider']] = r
            self._write({'rows': rows}, self.pushed_path)
            return r, True

    def public(self, rep):
        """The report for GET /api/usage: the rows, when they were fetched, and when the next
        real refresh is allowed. A pushed row takes the place of a read row of its provider."""
        rep = rep or {}
        ts = _num(rep.get('fetched_ts'))
        rows = list(rep.get('providers') or [])
        now = self.clock()
        for name, r in sorted(self.read_pushed().items()):
            view = pushed_view(r, now)
            i = next((i for i, x in enumerate(rows) if isinstance(x, dict) and x.get('provider') == name), None)
            if i is None:
                rows.append(view)
            else:
                rows[i] = view
        return {'providers': rows, 'fetched_at': rep.get('fetched_at'),
                'next_refresh_at': iso(ts + self.min_age) if ts is not None else None}


# ---------------------------------------------------------------------------
# CLI

def _line(r):
    if r.get('error') and isinstance(r.get('tokens'), dict):
        counts = ', '.join(f"{w['total']} / {w['window']}" for w in r['tokens']['windows'])
        return f"{r['provider']}: local tokens {counts} (percentage unknown: {r['error']})"
    if r.get('error'):
        return f"{r['provider']}: unknown ({r['error']})"
    s = f"{r['provider']}: {r['used']}{r.get('unit') or ''}"
    if r.get('window'):
        s += f" of the {r['window']} window"
    if r.get('resets_at'):
        s += f", resets {r['resets_at']}"
    return s


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-usage', description='collect AI account usage for the swarm page')
    ap.add_argument('--force', action='store_true', help='fetch even when the cache is young')
    ap.add_argument('--show', action='store_true', help='print the cache, fetch nothing')
    ap.add_argument('--json', action='store_true', help='print the report as JSON')
    a = ap.parse_args(argv)
    try:
        cache = Cache()
        if a.show:
            rep, did = cache.read(), False
        else:
            rep, did = cache.refresh(force=a.force)
        out = cache.public(rep)
    except (ValueError, OSError) as e:
        print(f'swarm-usage: {e}', file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(dict(out, refreshed=did), indent=1))
        return 0
    if not a.show:
        print(f"swarm-usage: {'fetched' if did else 'cache is young, no fetch'} ({out['fetched_at']})")
    for r in out['providers']:
        print(_line(r))
    return 0


if __name__ == '__main__':
    sys.exit(main())
