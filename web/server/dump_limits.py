#!/usr/bin/env python3
"""Read-only JSON snapshot of AI-account and GitHub token limits, for the swarm status page.

Every source below is a fixed read. No request input reaches this script (the Node server
runs it with no arguments), and nothing here writes, sends keys, or makes a model call.

Sources:
  Claude Code (swarm Claudes)  GET https://api.anthropic.com/api/oauth/usage, the endpoint
                               behind Claude Code's own /usage screen. Uses the OAuth access
                               token from the Claude credentials file ([web] claude_credentials; read, never printed,
                               never refreshed). Not a model call.
  Gemini (agy)                 `agy usage` (Antigravity CLI account quota; no model call).
  GitHub gh login              `gh api rate_limit` with the gh login of this user (costs no quota).
  GitHub minbot app            `sudo -n -u <minbot_user> <minbot> api rate_limit` (read-only passthrough,
                               costs no quota). The status service runs with NoNewPrivileges,
                               so sudo is refused there; then the last GraphQL reading in the
                               swarm gql.log for the minbot reset bucket is shown, marked stale.
  Codex, Grok, Muse            the rows of tangentswarm.usage (swarm-usage): its cache file and the
                               rows MethBot pushes to /api/usage/push, read with
                               usage.Cache.public (a file read: no fetch, no command). A missing
                               row or a row with an error is "unknown"; no number is guessed.
                               Muse also has "tokens": the local token counts of its row
                               (#1077). With no percentage they are its number, never a share.
  Anthropic API key (Talk)     existence/readability of the key file only; the key is never read.
  slow-track queue             tangentswarm.slowtrack (config + state file) and the local board
                               snapshot cache (tangentswarm.boardcache.PATH). No GitHub call.

Which accounts are shown (tangentswarm #659): only the accounts that are configured on this
host. Other hosts use other providers, so an account that is not set up is left out of
"accounts", not shown as an empty "unknown" bar. A configured account whose check fails stays
in the list as "unknown" with the reason, so a broken monitor is not hidden. See shown() for the
rules, and [web] accounts to turn an account on or off by hand.

Output: one JSON object on stdout. Times are epoch seconds (UTC); the page shows ET.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import webconfig  # noqa: E402  (puts the tangentswarm checkout on sys.path)
from tangentswarm import boardcache, gqlmeter, paths, usage  # noqa: E402

# Commands and files, from the [web] table of the tangentswarm config (webconfig.py).
# A command without a path is looked up on PATH. An account whose source is not set is left
# out of the page (shown()).
GH_SET = webconfig.get("gh")                      # unset: shown when gh is on PATH
GH = GH_SET or "gh"
SUDO = webconfig.get("sudo", "sudo")
MINBOT = webconfig.get("minbot")                  # the minbot CLI; optional
MINBOT_USER = webconfig.get("minbot_user")        # the user that may run it; optional
AGY_SET = webconfig.get("agy")                    # unset: no Gemini account
AGY = AGY_SET or "agy"
CODEX_SET = webconfig.get("codex")                # unset: no Codex account (the command is not run here)
CLAUDE_CREDS_SET = webconfig.path("claude_credentials")  # unset: shown when the default file exists
CLAUDE_CREDS = CLAUDE_CREDS_SET or os.path.expanduser("~/.claude/.credentials.json")
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
TALK_KEY = webconfig.path("talk_key")             # Anthropic API key file; optional
GH_LABEL = webconfig.get("gh_label", "gh login")
MINBOT_LABEL = webconfig.get("minbot_label", "minbot app")
GQL_LOG = str(gqlmeter.LOG)
BOARD_SNAPSHOT = str(boardcache.PATH)


def iso_epoch(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        e = d.timestamp()
        return e if e > 86400 * 365 else None  # 1970-01-01 = "no reset" from agy
    except ValueError:
        return None


def run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout or "", r.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, "", str(e)


def window(label, remaining=None, limit=None, unit="", reset=None, blocked=None, note=None):
    w = {"label": label, "remaining": remaining, "limit": limit, "unit": unit, "reset_at": reset}
    if blocked is None and remaining is not None:
        blocked = remaining <= 0
    w["blocked"] = blocked
    if note:
        w["note"] = note
    return w


def account(name, api, source, status="ok", windows=None, reason=None, short=None, plan=None):
    a = {"name": name, "short": short or name, "api": api, "source": source, "status": status,
         "windows": windows or []}
    if plan:
        a["plan"] = plan
    if reason:
        a["reason"] = reason
    flags = [w.get("blocked") for w in a["windows"] if w.get("blocked") is not None]
    a["blocked"] = any(flags) if flags else None
    return a


# ---------------------------------------------------------------- Claude Code
def claude():
    name, api = "Claude Code (swarm Claudes)", "Anthropic subscription (Claude Code OAuth)"
    src = "GET api.anthropic.com/api/oauth/usage (Claude Code /usage; no model call)"
    try:
        with open(CLAUDE_CREDS) as f:
            oauth = json.load(f).get("claudeAiOauth") or {}
    except (OSError, ValueError) as e:
        return account(name, api, src, "unknown", reason="cannot read Claude credentials file: %s" % e.__class__.__name__)
    tok = oauth.get("accessToken")
    if not tok:
        return account(name, api, src, "unknown", reason="no Claude OAuth login in the Claude credentials file")
    tier = oauth.get("rateLimitTier")
    if tier:
        api += ", tier %s" % tier
    exp = oauth.get("expiresAt")
    if isinstance(exp, (int, float)) and exp / 1000 < time.time():
        return account(name, api, src, "unknown", reason="Claude OAuth access token expired (not refreshed by this page)")
    req = urllib.request.Request(CLAUDE_USAGE_URL, headers={
        "Authorization": "Bearer " + tok,
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "claude-code/2.1.337",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        return account(name, api, src, "unknown", reason="usage endpoint returned HTTP %d" % e.code)
    except Exception as e:  # network, JSON
        return account(name, api, src, "unknown", reason="usage endpoint failed: %s" % e.__class__.__name__)
    ws = []
    for key, label in (("five_hour", "5-hour session"), ("seven_day", "weekly (all models)")):
        b = body.get(key)
        if isinstance(b, dict) and b.get("utilization") is not None:
            used = float(b["utilization"])
            ws.append(window(label, round(100 - used, 1), 100, "%", iso_epoch(b.get("resets_at")),
                             blocked=bool(b.get("locked_reason")) or used >= 100))
        else:
            ws.append(window(label, None, None, "%", None, blocked=None, note="no active window reported"))
    for l in body.get("limits") or []:
        if l.get("kind") == "weekly_scoped" and l.get("is_active"):
            model = ((l.get("scope") or {}).get("model") or {}).get("display_name") or "model"
            used = float(l.get("percent") or 0)
            ws.append(window("weekly (%s)" % model, round(100 - used, 1), 100, "%", iso_epoch(l.get("resets_at")),
                             blocked=used >= 100))
    return account(name, api, src, "ok", ws, short="Claude", plan=oauth.get("subscriptionType"))


# ---------------------------------------------------------------- Gemini (agy)
AGY_RE = re.compile(r"^(.+?)\t(.+?)\t(\d+(?:\.\d+)?)%\t(\S+)\s*$")


def gemini():
    name, api, src = "Gemini (Antigravity CLI, agy)", "Google AI subscription via agy", "`agy usage` (no model call)"
    code, out, err = run([AGY, "usage"], timeout=30)
    ws = []
    for line in out.splitlines():
        m = AGY_RE.match(line)
        if not m:
            continue
        group, kind, pct, reset = m.groups()
        ws.append(window("%s: %s" % (group, kind.replace(" Limit Remaining", "").lower()),
                         float(pct), 100, "%", iso_epoch(reset)))
    if not ws:
        return account(name, api, src, "unknown", reason="agy usage gave no quota lines (exit %d)" % code)
    return account(name, api, src, "ok", ws)


# ---------------------------------------------------------------- GitHub
def gh_windows(data):
    res = data.get("resources") or {}
    ws = []
    for key, label in (("core", "REST core"), ("graphql", "GraphQL")):
        r = res.get(key)
        if isinstance(r, dict):
            ws.append(dict(window(label, r.get("remaining"), r.get("limit"), "calls", r.get("reset")), key=key))
    return ws


def with_counters(ws, who):
    """tangentswarm #903: GitHub can keep more than one GraphQL counter for a credential, and
    `gh api rate_limit` shows one. Add a window for each other counter that the answers in the
    swarm gql.log show and that is not reset yet, so a used-up counter is not hidden."""
    shown_ = next((w for w in ws if w.get("key") == "graphql"), {})
    for reset, left in sorted(gqlmeter.counters(who).items()):
        if reset != shown_.get("reset_at"):
            ws.append(dict(window("GraphQL (other counter)", left, shown_.get("limit"), "calls", reset,
                                  note="points left, last logged in swarm gql.log"), key="graphql"))
    return ws


def github_user():
    name, api, src = "GitHub: %s" % GH_LABEL, "GitHub REST / GraphQL quota", "`gh api rate_limit` (free)"
    code, out, err = run([GH, "api", "rate_limit"], timeout=20)
    try:
        data = json.loads(out)
    except ValueError:
        return account(name, api, src, "unknown", reason="gh api rate_limit failed (exit %d)" % code)
    return account(name, api, src, "ok", with_counters(gh_windows(data), gqlmeter.USER))


def gql_log_buckets(max_bytes=3_000_000):
    """{resetAt iso: (last line time iso, last remaining)} from the tail of the swarm gql.log, without
    the lines of the gh login (tangentswarm #903)."""
    try:
        size = os.path.getsize(GQL_LOG)
        with open(GQL_LOG, "rb") as f:
            f.seek(max(0, size - max_bytes))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        p = line.split("\t")
        if len(p) < 6 or not p[4].isdigit() or gqlmeter.line_who(p) == gqlmeter.USER:
            continue
        out[p[5]] = (p[0], int(p[4]))
    return out


def github_minbot(user_acct):
    name, api = "GitHub: %s" % MINBOT_LABEL, "GitHub REST / GraphQL quota (app installation)"
    if not (MINBOT and MINBOT_USER):
        return account(name, api, "[web] minbot, minbot_user", "unknown", reason="not configured")
    src = "`sudo -n -u <minbot_user> <minbot> api rate_limit` (free)"
    code, out, err = run([SUDO, "-n", "-u", MINBOT_USER, MINBOT, "api", "rate_limit"], timeout=20)
    try:
        return account(name, api, src, "ok", with_counters(gh_windows(json.loads(out)), gqlmeter.MINBOT))
    except ValueError:
        pass
    why = "sudo refused" if ("no new privileges" in err or "password" in err) else "exit %d" % code
    buckets = gql_log_buckets()
    user_resets = set()
    for w in user_acct.get("windows") or []:
        if w.get("key") == "graphql" and w.get("reset_at"):
            user_resets.add(datetime.fromtimestamp(w["reset_at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    now = time.time()
    cands = []
    for reset_iso, (at_iso, rem) in buckets.items():
        r = iso_epoch(reset_iso)
        if r is None or r <= now or reset_iso in user_resets:
            continue
        cands.append((iso_epoch(at_iso) or 0, r, rem))
    if cands:
        at, r, rem = max(cands)
        w = window("GraphQL (last logged)", rem, None, "calls", r, note="points left, from swarm gql.log; limit and REST not logged")
        w["key"] = "graphql"
        a = account(name, api, "swarm gql.log (last GraphQL reading in the reset bucket that is not the gh login's)",
                    "stale", [w], reason="live read unavailable to this service (%s: NoNewPrivileges blocks sudo)" % why)
        a["as_of"] = at
        return a
    return account(name, api, src, "unknown",
                   reason="live read unavailable to this service (%s) and no minbot reading in gql.log" % why)


# ---------------------------------------------------------------- API keys
def anthropic_api_key():
    name, api, src = "Anthropic API key (Talk)", "Anthropic API (pay-as-you-go key)", "key file presence only"
    if not TALK_KEY:
        return account(name, api, "[web] talk_key", "unknown", reason="not configured")
    if not os.path.exists(TALK_KEY):
        return account(name, api, src, "unknown", reason="key file not found")
    if not os.access(TALK_KEY, os.R_OK):
        return account(name, api, src, "unknown",
                       reason="key file is not readable by the user of this service; "
                              "Anthropic usage reports also need an admin key")
    return account(name, api, src, "unknown", reason="no free usage/limit endpoint for a regular Anthropic API key")


# ---------------------------------------------------------------- Codex, Grok, Muse (swarm-usage rows)
USAGE_ROWS = (("Grok", "Grok (Grok Bot account)", "xAI Grok subscription, pushed by a bot routine"),
              ("Muse", "Muse (muse CLI)", "Muse subscription (`muse usage --json`)"))


class CacheUnreadable(Exception):
    """A swarm-usage file exists but cannot be read, or is not the shape the cache writes."""


def check_cache_file(p, key, kind):
    """Raise CacheUnreadable when the file p exists and is not a JSON object whose key is a
    kind (list or dict). A missing file is fine: no cache yet. usage.Cache.read() and
    read_pushed() give "no rows" for both cases, so a broken file would hide a configured
    Grok or Muse account (Codex on #660)."""
    try:
        d = json.loads(p.read_text())
    except FileNotFoundError:
        return
    except OSError as e:
        raise CacheUnreadable("%s: %s" % (p.name, e.__class__.__name__)) from None
    except ValueError:
        raise CacheUnreadable("%s: not JSON" % p.name) from None
    if not isinstance(d, dict) or not isinstance(d.get(key), kind):
        raise CacheUnreadable("%s: no %s %s" % (p.name, key, kind.__name__))


def usage_rows():
    """{provider: row} from the swarm-usage cache and the pushed rows. A file read only.
    CacheUnreadable when one of the two files exists but is broken."""
    c = usage.Cache()
    check_cache_file(c.path, "providers", list)
    check_cache_file(c.pushed_path, "rows", dict)
    return {r.get("provider"): r for r in c.public(c.read()).get("providers") or [] if isinstance(r, dict)}


def from_usage(provider, name, api, rows):
    """One account from a tangentswarm.usage row. No row, or a row with an error: unknown."""
    r = rows.get(provider)
    src = "swarm-usage cache (tangentswarm.usage)"
    if not r:
        why = "no push yet (POST /api/usage/push)" if provider in usage.PUSH_PROVIDERS.values() else "no swarm-usage row yet"
        return account(name, api, src, "unknown", reason=why, short=provider)
    src = "%s (%s)" % (r.get("source") or src, "swarm-usage")
    if r.get("error") or not isinstance(r.get("used"), (int, float)) or not isinstance(r.get("limit"), (int, float)):
        return account(name, api, src, "unknown", reason=r.get("error") or "no number in the row",
                       short=provider, plan=r.get("plan"))
    used, limit = float(r["used"]), float(r["limit"])
    w = window(r.get("window") or "usage", round(limit - used, 1), limit, r.get("unit") or "",
               iso_epoch(r.get("resets_at")), blocked=used >= limit)
    a = account(name, api, src, "ok", [w], short=provider, plan=r.get("plan"))
    a["as_of"] = iso_epoch(r.get("fetched_at"))
    return a


TOKEN_KEYS = ("input", "cached", "output", "total")


def token_totals(t):
    """The token counts of a Muse row for the page, or None. Only known fields pass: numbers,
    window labels, model names and times."""
    if not isinstance(t, dict) or not isinstance(t.get("windows"), list):
        return None

    def nums(x):
        return {k: x[k] for k in TOKEN_KEYS}
    try:
        ws = [dict(nums(w), label=str(w["window"]),
                   models=[dict(nums(m), model=m["model"]) for m in w["models"]]) for w in t["windows"]]
    except (KeyError, TypeError):
        return None
    if not ws:
        return None
    return {"windows": ws, "last_activity_at": iso_epoch(t.get("last_activity_at")),
            "unreadable": t.get("unreadable") or 0, "bad_lines": t.get("bad_lines") or 0}


def muse(name, api, rows):
    """The Muse account (tangentswarm #1077): each window of the subscription when the server
    sent them, and the local token counts. A window that reset after the reading has no number.
    With no percentage and no token count the account is "unknown" with both reasons."""
    a, r = from_usage("Muse", name, api, rows), rows.get("Muse") or {}
    a["as_of"] = iso_epoch(r.get("fetched_at"))
    reasons = [a["reason"]] if a.get("reason") else []
    if a["status"] == "ok":
        now, ws = time.time(), []
        wins = [w for w in r.get("windows") or [] if isinstance(w, dict) and isinstance(w.get("used"), (int, float))]
        for w in wins or [r]:
            label, used, reset = w.get("window") or "usage", w["used"], iso_epoch(w.get("resets_at"))
            if reset is not None and reset <= now:
                reasons.append("the %s window reset after the last reading" % label)
                ws.append(window(label, None, 100, "%", None))
            else:
                ws.append(window(label, round(100 - used, 1), 100, "%", reset, blocked=used >= 100))
        flags = [w["blocked"] for w in ws if w["blocked"] is not None]
        a.update(windows=ws, blocked=any(flags) if flags else None, status="ok" if flags else "unknown")
    tokens = token_totals(r.get("tokens"))
    if tokens:
        a["tokens"] = tokens
        if a["status"] != "ok":
            a.update(status="ok", source="Muse session logs on this host (swarm-usage)")
            reasons.insert(0, "subscription percentage unavailable")
    elif r.get("tokens_error"):
        reasons.append("no local token count: %s" % r["tokens_error"])
    if reasons:
        a["reason"] = "; ".join(reasons)
    return a


def read_usage_rows():
    """(rows, error): the swarm-usage rows, or ({}, the exception) when the cache is unreadable."""
    try:
        return usage_rows(), None
    except Exception as e:  # an unreadable cache: every row unknown, the page still loads
        return {}, e


def cache_error(err):
    return "cannot read: %s" % (err if isinstance(err, CacheUnreadable) else err.__class__.__name__)


CODEX_NAME, CODEX_API = "Codex CLI (local)", "OpenAI ChatGPT login"
CODEX_LABELS = {"7-day": "weekly"}                # the window labels of tangentswarm.usage, as the page says them


def codex(read=None):
    """The Codex account from the swarm-usage row, with every window that the row reports
    (tangentswarm #1076). A file read only: no Codex command, no token.

    A window whose reset time has passed since the reading has no number: the old percentage is
    no longer true. With no window left the account is "unknown"."""
    rows, err = read or read_usage_rows()
    if err is not None:
        return account(CODEX_NAME, CODEX_API, "swarm-usage cache", "unknown", reason=cache_error(err), short="Codex")
    r = rows.get("Codex") or {}
    a = from_usage("Codex", CODEX_NAME, CODEX_API, rows)
    a["as_of"] = iso_epoch(r.get("fetched_at"))
    if r.get("error") == usage.NO_SOURCE:
        a["reason"] = "no source: Codex has no ChatGPT login on this host (codex login)"
    if a["status"] != "ok":
        return a
    now, ws, past = time.time(), [], []
    wins = r.get("windows")
    for w in [x for x in wins if isinstance(x, dict)] if isinstance(wins, list) and wins else [r]:  # no list: the one window of the row
        used, reset = w.get("used"), iso_epoch(w.get("resets_at"))
        if not isinstance(used, (int, float)) or isinstance(used, bool):
            continue
        label = CODEX_LABELS.get(w.get("window"), w.get("window") or "usage")
        if reset is not None and reset <= now:
            past.append(label)
            ws.append(window(label, None, 100, "%", None))
        else:
            ws.append(window(label, round(100 - used, 1), 100, "%", reset, blocked=used >= 100))
    reason = "the %s window reset after the last reading" % " and the ".join(past) if past else None
    out = account(CODEX_NAME, CODEX_API, a["source"], "ok" if len(past) < len(ws) else "unknown", ws,
                  reason=reason or (None if ws else "no number in the row"), short="Codex", plan=r.get("plan"))
    out["as_of"] = a["as_of"]
    return out


def usage_accounts(read=None):
    """The Grok and Muse accounts from read_usage_rows() (read again when read is None)."""
    rows, err = read or read_usage_rows()
    if err is not None:
        return [account(n, api, "swarm-usage cache", "unknown", reason=cache_error(err), short=p)
                for p, n, api in USAGE_ROWS]
    return [muse(n, api, rows) if p == "Muse" else from_usage(p, n, api, rows) for p, n, api in USAGE_ROWS]


# ---------------------------------------------------------------- slow-track queue
SLOW_RE = re.compile(r"^\s*slow[- _]?track\s*$", re.I)


def slow_track():
    q = {"label": "slow-track", "items": []}
    try:
        from tangentswarm import slowtrack
        on, why = slowtrack.status()
        nxt = slowtrack.next_reset()
        reset_text, hours = slowtrack.settings()
        q.update({
            "pickup_on": bool(on),
            "pickup_why": why,
            "reset_rule": reset_text,
            "window_hours": hours,
            "reset_at": nxt.timestamp(),
            "window_opens_at": nxt.timestamp() - hours * 3600,
        })
    except Exception as e:
        q["error"] = "slowtrack unavailable: %s" % e.__class__.__name__
    try:
        with open(BOARD_SNAPSHOT) as f:
            snap = json.load(f)
        q["snapshot_at"] = snap.get("at")
        total = len(snap.get("issues") or []) + len(snap.get("prs") or [])
        if total < 10:  # the real board has 100+ items; a tiny snapshot is a reset/test fixture, not the board
            q["snapshot_error"] = "board snapshot has only %d items (looks reset); slow-track list unknown" % total
            q["count"] = None
            return q
        for kind in ("issues", "prs"):
            for x in snap.get(kind) or []:
                c = x.get("content") or {}
                names = [l.get("name") for l in ((c.get("labels") or {}).get("nodes") or [])]
                if c.get("state") == "OPEN" and any(SLOW_RE.match(str(n or "")) for n in names):
                    q["items"].append({
                        "kind": kind[:-1],
                        "repo": (c.get("repository") or {}).get("nameWithOwner"),
                        "number": c.get("number"),
                        "title": c.get("title"),
                        "column": (x.get("fieldValueByName") or {}).get("name"),
                    })
    except (OSError, ValueError) as e:
        q["snapshot_error"] = "board snapshot unreadable: %s" % e.__class__.__name__
    q["count"] = len(q["items"])
    return q


# ---------------------------------------------------------------- which accounts are shown
# The keys of [web] accounts, in the order of the strip.
# The same keys as [web] bar_labels (webconfig.DEFAULT_BAR_LABELS, #661).
ACCOUNT_KEYS = tuple(webconfig.DEFAULT_BAR_LABELS)


def overrides():
    """{key: bool} from the [web] accounts table: true shows the account, false hides it.

    An unknown key or a value that is not a bool is an error, so a typo is not silently
    ignored."""
    table = webconfig.get("accounts")
    if table is None:
        return {}
    if not isinstance(table, dict):
        raise ValueError("[web] accounts must be a table of true/false values")
    out = {}
    for k, v in table.items():
        if k not in ACCOUNT_KEYS:
            raise ValueError("[web] accounts: unknown key %r (one of: %s)" % (k, ", ".join(ACCOUNT_KEYS)))
        if not isinstance(v, bool):
            raise ValueError("[web] accounts.%s must be true or false" % k)
        out[k] = v
    return out


def usage_row_set(rows, provider):
    """True when the swarm-usage cache has a row for provider with a real source: a pushed row,
    a number, or the error of a source that exists. A "no source" row (no muse CLI) is not set."""
    r = rows.get(provider) if isinstance(rows, dict) else None
    return bool(r) and r.get("error") != usage.NO_SOURCE


def push_key_set():
    """True when the swarm-usage push key file exists: the Grok push is set up, also before
    the first push. The same path as status_api.push_key_path(); the key is not read."""
    v = os.environ.get("TANGENTSWARM_USAGE_PUSH_KEY_FILE")
    p = os.path.expanduser(v) if v else str(paths.config_dir() / usage.PUSH_KEY_FILE)
    return os.path.exists(p)


def configured(rows, rows_err=None):
    """{key: bool}: whether each account is set up on this host, from [web] and the host.

    claude      [web] claude_credentials is set, or ~/.claude/.credentials.json exists
    gh          [web] gh is set, or gh is on PATH
    minbot      [web] minbot and minbot_user are both set
    gemini      [web] agy is set
    codex       [web] codex is set
    talk        [web] talk_key is set
    grok        the swarm-usage cache has a row for it, or the push key file exists
    muse        the swarm-usage cache has a row for it with a source (the muse CLI)

    A set account stays shown when its check fails; only an unset one is left out. When the
    cache is unreadable (rows_err), Grok and Muse are shown as unknown: no one can tell."""
    cache_bad = rows_err is not None
    return {
        "claude": bool(CLAUDE_CREDS_SET) or os.path.exists(CLAUDE_CREDS),
        "grok": cache_bad or usage_row_set(rows, "Grok") or push_key_set(),
        "muse": cache_bad or usage_row_set(rows, "Muse"),
        "gemini": bool(AGY_SET),
        "gh": bool(GH_SET) or shutil.which(GH) is not None,
        "minbot": bool(MINBOT and MINBOT_USER),
        "codex": bool(CODEX_SET),
        "talk": bool(TALK_KEY),
    }


def shown(rows, rows_err=None):
    """{key: bool}: configured(), with [web] accounts on top."""
    out = configured(rows, rows_err)
    out.update(overrides())
    return out


def with_short(a, short):
    """The short label of the bar strip (Claude, GitHub, ...)."""
    a["short"] = short
    return a


def bar_accounts():
    """The shown accounts (shown()), in page order (ACCOUNT_KEYS), each with its short bar
    title. Only their checks run.

    The titles come from webconfig.bar_labels(): the defaults, then [web] bar_labels (#661)."""
    from concurrent.futures import ThreadPoolExecutor
    labels = webconfig.bar_labels()
    read = read_usage_rows()
    on = shown(*read)
    with ThreadPoolExecutor(max_workers=4) as ex:
        f = {}
        if on["claude"]:
            f["claude"] = ex.submit(claude)
        if on["gemini"]:
            f["gemini"] = ex.submit(gemini)
        if on["gh"] or on["minbot"]:
            # the gh chain runs in the pool too, so the slowest source bounds the whole read
            # (Codex P2 on PR #387); the server waits LIMITS_TIMEOUT_MS for it. The minbot
            # reading needs the gh login's reset bucket, so gh runs for it too.
            f["gh"] = ex.submit(lambda: (lambda g: (g, github_minbot(g) if on["minbot"] else None))(github_user()))
        got = {k: v.result() for k, v in f.items()}
    grok, muse = usage_accounts(read)
    g, m = got.get("gh", (None, None))
    keyed = {"claude": got.get("claude"), "grok": grok, "muse": muse, "gemini": got.get("gemini"),
             "gh": g, "minbot": m, "codex": codex(read) if on["codex"] else None,
             "talk": anthropic_api_key() if on["talk"] else None}
    return [with_short(keyed[k], labels[k]) for k in ACCOUNT_KEYS if on[k]]


def main():
    print(json.dumps({
        "ok": True,
        "generated_at": time.time(),
        "accounts": bar_accounts(),
        "waiting": [slow_track()],
    }))


if __name__ == "__main__":
    main()
