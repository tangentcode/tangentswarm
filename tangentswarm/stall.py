"""The stall notice (tangentswarm #146, Michal 2026-11-18 2:17 PM ET: "when something like this
happens, you need to tell me right away, explain what's happening that is preventing the flow").

When the fill cannot keep Human Review at its target, the cascade (Advance.stall) sends one
plain-English notice that names the blocked PR and why, for example "#580 (the top Ready PR)
blocks it: it conflicts with main in web/a.ts" or "Ready is empty". A log line alone is not
enough.

The notice is one JSON POST {source, kind: 'stall', pr, text, at} to the URL in STALL_URL_FILE
(SWARM_STALL_URL_FILE; default ~/.config/tangentswarm/stall-url), with an optional bearer key
in STALL_KEY_FILE (SWARM_STALL_KEY_FILE), and webhook.post_wake's retries. With no URL it
wakes swarmbot instead (wake_now: a POST to swarmbot's wake URL that waits for the answer),
so the notice is never only a log line. It is sent once per stall (key: the PR, its head and
the kind of block); the key is marked only after a delivered POST (to either URL), so a failed one is tried again on the next pass. When Human Review
is full again, clear() forgets the key, so the next stall is told again. Each notice is also
an events DB row (kind 'stall').
"""
import json
import os
import re
import time
from pathlib import Path

CONF = Path.home() / '.config' / 'tangentswarm'
STALL_URL_FILE = Path(os.environ.get('SWARM_STALL_URL_FILE', str(CONF / 'stall-url')))
STALL_KEY_FILE = Path(os.environ.get('SWARM_STALL_KEY_FILE', str(CONF / 'stall-key')))


def state_path():
    from . import alerts
    return Path(alerts.STATE).parent / 'stall.json'  # read at call time: tests move STATE


def _load():
    try:
        d = json.loads(state_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def key(pr, head, why):
    """One key per stall: the PR, its head and the kind of block (the text up to the first
    ';', '(' or ':'), so a changing detail (a CI job name) does not send it again."""
    kind = re.split(r'[;(:]', why or '', maxsplit=1)[0].strip()
    return f"#{pr or '-'}@{(head or '')[:12]}:{kind}"


def clear():
    """Human Review is full again: the next stall is told again."""
    if _load().get('key'):
        _save({})


def _url_set():
    try:
        return bool(STALL_URL_FILE.read_text().strip())
    except OSError:
        return False


def notify(text, k, pr=None, post=None, wake=None, now=time.time):
    """Send the stall notice text once for key k. Returns a short note for the log line."""
    from . import alerts
    if _load().get('key') == k:
        return 'notice already sent'
    t = now()
    ok, note = send(text, k, pr=pr, post=post, wake=wake, now=t)
    if not ok:
        return note
    _save({'key': k, 'at': t, 'text': text})
    return note


def send(text, k, pr=None, post=None, wake=None, now=None, kind='stall', repo=None, bot_post=None):
    """Deliver one notice to Michal: the stall webhook, or a swarmbot wake when no webhook is
    set. No dedupe here (the caller keeps its own). Returns (delivered, note for the log).
    repo (tangentswarm #707): the notice goes to the stall bot of repo's board when it has one
    (alerts.stall_bot: its stall_bot key, else its owner bot, MethBot on Project 6); with
    none it goes the way above (SwarmBot). bot_post(payload, bot): the POST, for tests."""
    from . import alerts
    t = time.time() if now is None else now
    bot = alerts.stall_bot(repo) if repo else None
    if bot is not None:
        # the bots take the 'exception' kind (alerts.tell_methbot); 'event' names the notice
        payload = {'source': 'swarm', 'kind': 'exception', 'event': kind, 'repo': repo, 'pr': pr,
                   'reason': text[:4000], 'text': text[:4000], 'key': k, 'at': alerts.et_stamp(t)}
        if (bot_post or alerts.bot_post)(payload, bot) is False:
            alerts.record(f'{kind}-failed', text, pr=pr, key=k, now=t, repo=repo)
            return False, f"the POST to {bot['name']} failed; the next pass tries again"
        alerts.record(kind, text, pr=pr, key=k, now=t, repo=repo)
        return True, f"sent to {bot['name']}"
    if _url_set():
        from . import webhook
        payload = {'source': 'swarm', 'kind': kind, 'pr': pr, 'text': text, 'at': alerts.et_stamp(t)}
        ok = (post or webhook.post_wake)(payload, url_file=STALL_URL_FILE, key_file=STALL_KEY_FILE,
                                         background=False)
        if ok is False:
            alerts.record(f'{kind}-failed', text, pr=pr, key=k, now=t, repo=repo)
            return False, 'the POST to the stall webhook failed; the next pass tries again'
        alerts.record(kind, text, pr=pr, key=k, now=t, repo=repo)
        return True, 'sent to the stall webhook'
    # the events row names the repo (Codex on PR #715); older wake stand-ins take no repo
    if (wake or wake_now)(text, f"{kind}:{k}", pr=pr, kind=kind, now=t, **({'repo': repo} if repo else {})) is False:
        return False, (f'no stall webhook ({STALL_URL_FILE}) and the swarmbot wake POST failed; '
                       'the next pass tries again')
    return True, f'no stall webhook ({STALL_URL_FILE}): swarmbot woken'


def wake_now(text, key, pr=None, kind='stall', now=None, post=None, repo=None):
    """Wake swarmbot with text and wait for the answer (Codex on PR #194): True after a 2xx,
    False with no wake URL or after the last failed try. alerts.wake_swarmbot only queues
    its POST, so a caller that marks a key as told must use this one. Each try is an events
    DB row (kind, or kind + '-failed')."""
    from . import alerts, webhook
    t = time.time() if now is None else now
    payload = {'source': 'swarm-watch', 'kind': 'exception', 'pr': pr or None, 'why': text,
               'at': alerts.et_stamp(t), 'key': key}
    if post is not None:
        ok = post(payload)
    else:
        ok = webhook.post_wake(payload, url_file=webhook.WAKE_URL_FILE, key_file=webhook.WAKE_KEY_FILE,
                               background=False)
    alerts.record(kind if ok else f'{kind}-failed', text, pr=pr, key=key, now=t, repo=repo)
    return bool(ok)
