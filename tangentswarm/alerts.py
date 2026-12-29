"""Alerts of the pane watcher and watchdog (tangentswarm #40): swarmbot wakes for a
diagnosis, incident tickets (methodology #81) and event-log rows; and the two MethBot wakes
of Project 6 (tangentswarm #19).

MethBot (Michal 2026-11-16: "The webhook should only receive those two specific things")
gets one POST to the URL in ALERT_URL_FILE (with an optional bearer key in ALERT_KEY_FILE)
for these events, and only for the repos of a board that has an owner bot (owner_bot below,
tangentswarm #220: each board's own bot; MethBot is the default of a "swarm" flow board):
  needs-input  a worker asks a question through the worker MCP needs_input tool
  exception    a done report or MERGE-READY comment that the swarm could not merge, with the
               reasons (tangentswarm #89: the merge itself has no AI; once per PR and head,
               and once more per PR and head for a cleanup step that failed after the merge)
  pull         kept for pending POSTs of older runs; the pull now queues the launches itself
               (tslaunch, tangentswarm #98), and a launch that fails is an exception
  done         kept for callers of #19; the worker MCP no longer sends it (p6merge merges)
  triage       tangentswarm #616: a new issue in Triage without human-review, for the board's
               manager bot to approve (or not) into Backlog; once per repo and issue
Everything else the watchdog finds (a Codex outage, a stalled promote, a new Needs Input
card on any board) is an alert(): it wakes swarmbot and never POSTs to the MethBot URL.
Every alert, wake, MethBot POST and incident is also a row in the events DB (source 'watch').
"""
import contextlib
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from . import localcfg

HOME = Path.home()
CONF = HOME / '.config' / 'tangentswarm'
ALERT_URL_FILE = Path(os.environ.get('SWARM_ALERT_URL_FILE', str(
    localcfg.path('default_owner_bot', 'url_file', default=CONF / 'methbot-alert-url'))))
ALERT_KEY_FILE = Path(os.environ.get('SWARM_ALERT_KEY_FILE', str(
    localcfg.path('default_owner_bot', 'key_file', default=CONF / 'methbot-alert-key'))))
STATE = Path(os.environ.get('SWARM_WATCH_STATE', str(HOME / '.local' / 'state' / 'swarm-flow' / 'watch.json')))
# [incidents] repo: where the incident tickets go. Not set: the swarm's own repo.
INCIDENT_REPO = localcfg.text('incidents', 'repo') or localcfg.SWARM_REPO


def incident_project():
    """The project of the incident tickets as "owner/number": [incidents] project, else the board
    of INCIDENT_REPO, or '' when that repo is on no board. Never a bare number: two owners can
    have the same one (Codex on PR #876)."""
    from . import board
    ref = localcfg.text('incidents', 'project') or board.for_repo(INCIDENT_REPO)
    if not ref:
        return ''
    owner, n = board.split_ref(ref, INCIDENT_REPO)
    return f'{owner}/{n}'


# [default_owner_bot] name: the bot of a "swarm" flow board that names no owner_bot. '': no bot.
DEFAULT_BOT = localcfg.text('default_owner_bot', 'name')
INCIDENTS_PER_HOUR = int(os.environ.get('SWARM_INCIDENTS_PER_HOUR', '6'))
METHBOT_KINDS = ('done', 'needs-input', 'exception', 'pull', 'triage')


def state():
    """The watcher's state file (tick.State: once-keys merged under a lock)."""
    from . import tick
    return tick.State(STATE)


def record(kind, text, pr=None, key=None, now=None, repo=None):
    """One events DB row (source 'watch', event kind). Never raises."""
    from . import eventdb
    try:
        eventdb.store().add_event('watch', kind, action=kind, pr=pr, notes=[text],
                                  detail={'key': key} if key else None, repo=repo, now=now)
    except Exception:
        pass


@contextlib.contextmanager
def once_lock(once):
    """An interprocess lock of one once-key (Codex on PR #71): the check, the action and the
    mark of a once-key run under it, so two processes (two spool serves of the same report,
    or swarm-watch --once beside the daemon) cannot both act before either marks it."""
    locks = Path(STATE).parent / 'watch-locks'  # read at call time: tests move STATE
    locks.mkdir(parents=True, exist_ok=True)
    with open(locks / (hashlib.sha1(once.encode()).hexdigest()[:20] + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def done_now(st, once):
    """st.done(once), with the state file read again: another process may have marked it
    after st was loaded. Call it under once_lock."""
    if st.done(once):
        return True
    path = getattr(st, 'path', None)
    if path is None:
        return False
    try:
        disk = (json.loads(Path(path).read_text()).get('done') or {})
    except (OSError, ValueError, AttributeError):
        return False
    if once in disk:
        st.data['done'][once] = disk[once]
        return True
    return False


def et_stamp(t, fmt=None):
    """Epoch seconds t as an ISO time in US Eastern (the 'at' of a MethBot POST or a
    swarmbot wake), or in strftime fmt. The host clock is UTC: localtime is not ET
    (tangentswarm #105)."""
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        d = datetime.fromtimestamp(t, ZoneInfo('America/New_York'))
        return d.strftime(fmt) if fmt else d.isoformat(timespec='seconds')
    except Exception:
        return time.strftime(fmt or '%Y-%m-%dT%H:%M:%S', time.localtime(t))


def owner_bot(repo):
    """The owner bot of repo's board (tangentswarm #220), or None: {name, url_file, key_file}
    with the files as Paths, read at call time. A board's owner_bot key wins; a board with no
    such key that runs the swarm flow (Board.swarm_flow: Project 6) wakes MethBot at
    ALERT_URL_FILE and ALERT_KEY_FILE ('default': True); any other board has no bot."""
    from . import board
    b = board.for_repo(repo) if repo else None
    if b is None:
        return None
    if b.owner_bot:
        bot = b.owner_bot
        return {'name': bot.get('name') or f"the board {b.number} owner bot", 'board': b.number,
                'url_file': Path(os.path.expanduser(str(bot['url_file']))),
                'key_file': Path(os.path.expanduser(str(bot['key_file']))) if bot.get('key_file') else None,
                'default': False}
    # tangentswarm #594: the flow part of the platform project (minavo.app on Project 4) has the
    # bots of the platform board, never MethBot: no owner bot here, and minbot as its
    # coordinator and exception bot (_builtin_minbot goes by the project number)
    if b.swarm_flow and not (b is not board.DEFAULT and board.same_project(b, board.DEFAULT)) \
            and DEFAULT_BOT:
        return {'name': DEFAULT_BOT, 'board': b.number, 'url_file': ALERT_URL_FILE, 'key_file': ALERT_KEY_FILE,
                'default': True}
    return None


def stall_bot(repo):
    """tangentswarm #707 (Michal 2026-12-19 1:56 PM ET): the bot told when a worker of repo's
    board is stuck (owner_bot's shape), or None. A board's stall_bot key wins; else the board's
    owner bot (MethBot on Project 6). None: SwarmBot, by the stall webhook or the swarmbot wake
    (stall.send, slots.clear_and_retry), as on the platform board (Project 4)."""
    from . import board
    b = board.for_repo(repo) if repo else None
    if b is not None and getattr(b, 'stall_bot', None):
        bot = b.stall_bot
        return {'name': bot.get('name') or f"the board {b.number} stall bot", 'board': b.number,
                'url_file': Path(os.path.expanduser(str(bot['url_file']))),
                'key_file': Path(os.path.expanduser(str(bot['key_file']))) if bot.get('key_file') else None,
                'default': False}
    return owner_bot(repo)


def minbot_wake_files():
    """tangentswarm #504: (URL file, key file) of minbot's exception wake hook, read at call
    time. The defaults are the files the README names for Project 4's exception_bot.
    tangentswarm #1008: the default key is exception-wake.key, which minbot writes together with
    exception-wake.url. The older final-review-webhook.secret is used only while that file is
    missing. A key file that the environment or the config names is used as it is."""
    conf = Path.home() / '.config' / 'minbot'
    key, old = conf / 'exception-wake.key', conf / 'final-review-webhook.secret'
    if not key.exists() and old.exists():
        key = old
    return (Path(os.environ.get('SWARM_MINBOT_WAKE_URL_FILE') or
                 localcfg.path('minbot', 'wake_url_file', default=conf / 'exception-wake.url')),
            Path(os.environ.get('SWARM_MINBOT_WAKE_KEY_FILE') or
                 localcfg.path('minbot', 'wake_key_file', default=key)))


def exception_bot(repo):
    """tangentswarm #439: the bot that gets the plain Ready sweep's judgment exceptions for
    repo's board, or None (owner_bot's shape). A board's exception_bot key wins (minbot on
    Project 4: it is told, and the script still merges); else the board's owner bot
    (owner_bot). tangentswarm #539: a board with an owner_bot key and merge = "script" is
    swept too, so its owner bot gets these exceptions with every other alert.
    tangentswarm #504 (platform #458: "no board owner bot: no bot is woken"): the platform
    board (Project 4) with neither key has minbot at minbot_wake_files ('builtin': True). With
    no URL in that file the POST fails, and the caller falls back to swarmbot as before."""
    from . import board
    b = board.for_repo(repo) if repo else None
    if b is not None and b.exception_bot:
        bot = b.exception_bot
        return {'name': bot.get('name') or f"the board {b.number} exception bot", 'board': b.number,
                'url_file': Path(os.path.expanduser(str(bot['url_file']))),
                'key_file': Path(os.path.expanduser(str(bot['key_file']))) if bot.get('key_file') else None,
                'default': False}
    return owner_bot(repo) or _builtin_minbot(b)


def _builtin_minbot(b):
    """minbot at minbot_wake_files ('builtin': True) for the platform board (Project 4) that no
    manager bot runs, else None. The caller checks first that the board has no owner bot."""
    from . import board
    if not board.is_project(b, board.DEFAULT) or b.manager:
        return None
    url, key = minbot_wake_files()
    return {'name': 'minbot', 'board': b.number, 'url_file': url, 'key_file': key, 'default': False,
            'builtin': True}


def _has_url(path):
    try:
        return bool(Path(path).read_text().strip())
    except (OSError, ValueError):
        return False


def coordinator_bot(repo):
    """tangentswarm #519: the bot that gets repo's Needs Input questions and coordinator tells
    (owner_bot's shape), or None. The board's owner bot (owner_bot) wins. Else the platform
    board (Project 4) has the built-in minbot of exception_bot, but only while its wake URL
    file holds a URL (read at call time). With no URL there is no bot, as before: the question
    goes to Michal after the wait and a tell is not kept for a POST that cannot work.
    This is not owner_bot: an owner bot turns the plain Ready merge off and changes where a
    Codex round limit and a merge cleanup report go."""
    from . import board
    bot = owner_bot(repo)
    if bot is not None:
        return bot
    bot = _builtin_minbot(board.for_repo(repo) if repo else None)
    return bot if bot is not None and _has_url(bot['url_file']) else None


def unreachable_bot(repo):
    """tangentswarm #909: the bot that answers repo's Needs Input questions but cannot be woken
    (coordinator_bot is None only because its wake URL file holds no URL), or None."""
    from . import board
    if not repo or coordinator_bot(repo) is not None:
        return None
    return _builtin_minbot(board.for_repo(repo))


# tangentswarm #450: the GitHub logins of the default owner bots. Both are GitHub Apps, so
# only an author of type Bot (GraphQL) or with the "[bot]" suffix (REST) is the bot.
MINBOT_LOGIN = localcfg.MINBOT_LOGIN   # the platform board's owner bot (webhook.MINBOT_APP)
# the default owner bot of a "swarm" flow board
METHBOT_LOGIN = localcfg.text('default_owner_bot', 'login', default=localcfg.NO_LOGIN).lower()
MINBOT_ANSWER_KEY_FILE = Path(os.environ.get('SWARM_MINBOT_ANSWER_KEY_FILE', str(
    localcfg.path('minbot', 'answer_key_file', default=CONF / 'minbot-answer-key'))))
METHBOT_ANSWER_KEY_FILE = Path(os.environ.get('SWARM_METHBOT_ANSWER_KEY_FILE', str(
    localcfg.path('default_owner_bot', 'answer_key_file', default=CONF / 'methbot-answer-key'))))


def owner_bot_logins(repo):
    """tangentswarm #450: {bare lowercase login: app only} of the owner bot of repo's board,
    whose answer to a Needs Input question counts as Michal's. A board's owner_bot "login"
    key (one login or a list) wins, and matches any author type (the config is trusted).
    Else: the platform board (Project 4) has minbot, a board with the default MethBot
    (owner_bot() 'default') has MethBot; both only as an app. Any other board: {}."""
    from . import board
    b = board.for_repo(repo) if repo else None
    if b is None:
        return {}
    v = (b.owner_bot or {}).get('login')
    if v:
        names = [v] if isinstance(v, str) else list(v)
        out = {}
        for x in names:
            x = str(x).strip().lower()
            x = x[:-len('[bot]')] if x.endswith('[bot]') else x
            if x:
                out[x] = False
        return out
    if board.is_project(b, board.DEFAULT):
        return {MINBOT_LOGIN: True}
    bot = owner_bot(repo)
    if bot and bot.get('default'):
        return {METHBOT_LOGIN: True}
    return {}


def owner_bot_answer_key_file(number):
    """tangentswarm #450: the key file of board number's owner bot for the swarm-api answer
    route (status_api.bot_answer), or None when the board has no owner bot. The owner_bot
    "answer_key_file" key wins; else minbot's (Project 4) or MethBot's default file. It is
    never the wake key (key_file): the bot proves itself with a key only it and the API hold."""
    from . import board
    b = board.by_number(number)
    if b is None:
        return None
    f = (b.owner_bot or {}).get('answer_key_file')
    if f:
        return Path(os.path.expanduser(str(f)))
    if board.is_project(b, board.DEFAULT):
        return MINBOT_ANSWER_KEY_FILE
    if b.swarm_flow and not b.owner_bot:
        return METHBOT_ANSWER_KEY_FILE
    return None


def bot_post(payload, bot):
    """The POST to bot's URL with its bearer key (owner_bot). MethBot's goes through
    methbot_post. True on a 2xx; False with no URL or after the last failed try."""
    if bot.get('default'):
        return methbot_post(payload)
    from . import webhook
    return webhook.post_wake(payload, url_file=bot['url_file'], key_file=bot.get('key_file') or Path('/nonexistent'),
                             background=False)


def methbot_post(payload):
    """The real POST to MethBot's URL with its bearer key: synchronous, with webhook.post_wake's
    retries. A worker MCP report runs in a short-lived spool serve process, so a POST in a
    daemon thread died with it (Codex on PR #71). True on a 2xx; False with no URL or after
    the last failed try."""
    from . import webhook
    return webhook.post_wake(payload, url_file=ALERT_URL_FILE, key_file=ALERT_KEY_FILE, background=False)


def tell_methbot(kind, repo, pr, head=None, question=None, st=None, post=None, now=time.time, reason=None,
                 key='', bot=None):
    """Wake the owner bot of repo's board (owner_bot: MethBot on Project 6) for one of its
    events (tangentswarm #19, #89, #220), only for a repo whose board has one.
    kind 'done' needs the full head sha and is sent once per repo, PR and head; kind
    'needs-input' needs the question and is sent once per repo, PR and question; kinds
    'exception' and 'pull' need the full head sha and the reason text, and are sent once per
    repo, PR, head and key (key '' for the merge exception and the pull); kind 'triage'
    (tangentswarm #616) needs the reason text, pr is the issue number, and it is sent once per
    repo and issue. Returns
    True when MethBot took it, else the reason it was not sent. The once-key is marked only
    after a delivered POST, so a report repeated after a failed POST tries again (Codex on
    PR #71). post answers False for a failed POST (anything else is delivered). bot: the bot
    to wake (owner_bot's shape; tangentswarm #439: readysweep passes exception_bot(repo));
    default the board's coordinator bot (coordinator_bot, tangentswarm #519: the owner bot,
    else minbot on Project 4 with a wake URL)."""
    if kind not in METHBOT_KINDS:
        return f"not an owner bot event: {kind!r}"
    bot = bot or coordinator_bot(repo)
    if bot is None:
        return f"{repo or 'no repo'} has no board owner bot: no bot is woken"
    pr = int(pr)
    payload = {'source': 'swarm', 'kind': kind, 'repo': repo, 'pr': pr}
    if kind == 'done':
        if len(head or '') != 40:
            return f"done needs the full head sha (got {head!r})"
        once = f"methbot:done:{repo}#{pr}@{head}"
        payload['head'] = head
        text = f"{repo}#{pr} done at {head[:8]}"
    elif kind in ('exception', 'pull'):
        if len(head or '') != 40:
            return f"{kind} needs the full head sha (got {head!r})"
        reason = (reason or '').strip()
        if not reason:
            return f"{kind} needs the reason"
        once = f"methbot:{kind}:{repo}#{pr}@{head}" + (f":{key}" if key else '')
        payload.update(head=head, reason=reason[:4000])
        text = f"{repo}#{pr} {kind} at {head[:8]}: {reason}"[:2000]
    elif kind == 'triage':  # tangentswarm #616: pr is the issue number; there is no head
        reason = (reason or '').strip()
        if not reason:
            return 'triage needs the reason'
        once = f"methbot:triage:{repo}#{pr}"
        payload.update(issue=pr, reason=reason[:4000])
        text = f"{repo}#{pr} triage: {reason}"[:2000]
    else:
        question = (question or '').strip()
        if not question:
            return 'needs-input needs the question'
        once = f"methbot:needs-input:{repo}#{pr}:{hashlib.sha1(question.encode()).hexdigest()[:12]}"
        payload['question'] = question
        text = f"{repo}#{pr} needs input: {question}"[:2000]
    st = st or state()
    with once_lock(once):  # a second report waits here, then finds the key marked
        if done_now(st, once):
            return 'already sent'
        t = now()
        payload['at'] = et_stamp(t)
        if (post or (lambda x: bot_post(x, bot)))(payload) is False:
            record(f'methbot-{kind}-failed', text, pr=pr, key=once, now=t, repo=repo)
            return f"the POST to {bot['name']} failed (no URL, or every try failed; see the webhook log)"
        st.mark(once)
    record(f'methbot-{kind}', text, pr=pr, key=once, now=t, repo=repo)
    return True


def alert(text, key, pr=None, st=None, post=None, now=time.time):
    """A watchdog alert (a Codex outage, a stalled promote, a new Needs Input card): a
    swarmbot wake, once per key, logged as an 'alert' row. It never POSTs to the MethBot URL
    (tangentswarm #19). Returns True when sent (or queued), False when the key was sent
    before."""
    st = st or state()
    once = f"alert:{key}"
    with once_lock(once):
        if done_now(st, once):
            return False
        st.mark(once)
    wake_swarmbot(text, once, pr=pr, post=post, kind='alert', now=now())
    return True


def wake_swarmbot(why, key, pr=None, detail=None, post=None, dry=False, kind='wake', now=None):
    """Wake swarmbot to diagnose (the webhook's deduped, rate-limited wake), with detail
    (process facts, a pane capture) in the payload. Logged as one events DB row of kind
    kind. Returns the wake's note line."""
    from . import webhook
    record(kind, why, pr=pr, key=key, now=now)
    return webhook.wake_exception(pr or 0, why, key=key, dry=dry, post=post, source='swarm-watch',
                                  extra={'detail': detail} if detail else None)


def incident_body(what, why, fix, prevent=None):
    """The incident ticket (methodology #81): what happened, why, how it was fixed, how to
    prevent it. The watcher fills what it knows; swarmbot fills the diagnosis."""
    return (f"Incident report (methodology #81), opened by the pane watcher (tangentswarm #40).\n\n"
            f"## What happened\n{what}\n\n## Why\n{why or 'Pending: swarmbot diagnoses.'}\n\n"
            f"## Fix\n{fix or 'Pending.'}\n\n## Prevention\n{prevent or 'Pending: swarmbot proposes it.'}\n")


BACKOFF = int(os.environ.get('SWARM_INCIDENT_BACKOFF', '900'))  # a limit with no known reset


def backoff_path():
    return Path(STATE).parent / 'incident-backoff'  # read at call time: tests move STATE


def incident_backoff(now=None):
    """The epoch time until which incident filing waits for a GitHub rate limit
    (tangentswarm #333), or None when there is no wait."""
    now = time.time() if now is None else now
    try:
        until = float(json.loads(backoff_path().read_text()).get('until') or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return until if until > now else None


def back_off(until, why=''):
    """Wait until epoch until before the next incident gh call (tangentswarm #333). The
    read, the max and the write run under one lock; the write is atomic. A later time wins."""
    p = backoff_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                old = float(json.loads(p.read_text()).get('until') or 0)
            except (OSError, ValueError, AttributeError, TypeError):
                old = 0
            if until > old:
                tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
                tmp.write_text(json.dumps({'until': until, 'why': why[:300]}))
                os.replace(tmp, p)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _reset(sh, now=None):
    """Epoch seconds of the GraphQL quota reset, or None: of the gh login's used-up counter when the
    log shows one (tangentswarm #903: the incident writes use the gh login, and `gh api
    rate_limit` can show another counter), else from `gh api rate_limit` (a REST read)."""
    from . import gqlmeter
    out = gqlmeter.used_up(gqlmeter.USER, now)
    if out:
        return out
    try:
        return float(json.loads(sh(['gh', 'api', 'rate_limit']))['resources']['graphql']['reset'])
    except Exception:
        return None


def incident(key, title, what, why=None, fix=None, prevent=None, st=None, sh=None, now=time.time):
    """Open one incident ticket on the methodology board (Project 6), once per key and at
    most INCIDENTS_PER_HOUR an hour. Returns the issue URL, 'dup', 'capped', 'limited: ...'
    or 'failed: ...'. The check, the gh calls and the mark run under once_lock (Codex on PR #71).

    tangentswarm #333: a rate limit (gqlmeter.limited: 'unknown owner type' too) stops every
    incident gh call until the reset (incident_backoff). The issue URL is kept as soon as the
    issue exists, so a retry after a failed project add reuses it and never opens a second
    issue. The add is addProjectV2ItemById by node id: no owner lookup."""
    st = st or state()
    once = f"incident:{key}"
    with once_lock(once):
        return _incident(once, key, title, what, why, fix, prevent, st, sh, now)


def _created(st, once):
    """The URL of the issue this once-key already opened (a retry reuses it), or None."""
    k = f"incident-issue:{once}"
    url = st.data['done'].get(k)
    if not url:
        try:
            url = (json.loads(Path(st.path).read_text()).get('done') or {}).get(k)
        except (OSError, ValueError, AttributeError, TypeError):
            url = None
    return url if isinstance(url, str) and url.startswith('http') else None


def project_add(url, sh, project=None):
    """Add the issue at url to the project by node ids (addProjectV2ItemById): no owner-type
    lookup, which GitHub rate-limits as 'unknown owner type' (tangentswarm #333). Adding an
    item that is already there is a no-op. project: a Board, "owner/number", or the number of a
    project of the issue's repo (board.split_ref); not set: incident_project()."""
    from . import board
    project = project or incident_project()
    if not project:  # [incidents] repo is on no board: the ticket is filed, on no project
        return
    m = url.rstrip('/').split('/')
    repo, n = f"{m[-4]}/{m[-3]}", m[-1]
    content = sh(['gh', 'api', f'repos/{repo}/issues/{n}', '--jq', '.node_id']).strip()
    owner, number = board.split_ref(project, repo)
    b = project if isinstance(project, board.Board) else board.by_ref(f'{owner}/{number}')
    pid = b.id if b and b.id else None
    if not pid:
        q = ('query($o:String!,$n:Int!){repositoryOwner(login:$o){'
             '... on Organization{projectV2(number:$n){id}} ... on User{projectV2(number:$n){id}}}}')
        pid = sh(['gh', 'api', 'graphql', '-f', f'query={q}', '-f', f'o={owner}',
                  '-F', f'n={number}', '--jq', '.data.repositoryOwner.projectV2.id']).strip()
    if not content or not pid:
        raise RuntimeError(f"no node id for {url} or project {owner}/{number}")
    m = 'mutation($p:ID!,$c:ID!){addProjectV2ItemById(input:{projectId:$p,contentId:$c}){item{id}}}'
    try:
        sh(['gh', 'api', 'graphql', '-f', f'query={m}', '-f', f'p={pid}', '-f', f'c={content}'])
    except Exception as e:  # tangentswarm #177: GitHub can refuse an add of an item it has: done
        from . import harmless
        if not harmless.is_(e, harmless.ALREADY_ON_BOARD):
            raise


def _incident(once, key, title, what, why, fix, prevent, st, sh, now):
    from . import gqlmeter
    if done_now(st, once):
        return 'dup'
    t = now()
    until = incident_backoff(t)
    if until:
        record('incident-limited', f"{title}: waits for the rate limit until {gqlmeter.when(until)}"[:500],
               key=key, now=t)
        return f"limited: until {gqlmeter.when(until)}"
    url = _created(st, once)
    recent = [x for x in st.data.get('incident_times', []) if t - x < 3600]
    if not url and len(recent) >= INCIDENTS_PER_HOUR:  # a retry of an issue it opened is no new ticket
        record('incident-capped', f"{title}: {what}"[:500], key=key, now=t)
        return 'capped'
    if sh is None:
        from . import tick
        sh = lambda argv: tick.sh(argv, check=True).stdout  # noqa: E731
    stamp = et_stamp(t, '%Y-%m-%d %-I:%M %p ET')  # #105: the host clock is UTC
    try:
        if not url:
            url = sh(['gh', 'issue', 'create', '--repo', INCIDENT_REPO, '--title', f"Incident {stamp}: {title}",
                      '--body', incident_body(what, why, fix, prevent)]).strip().splitlines()[-1]
            st.data['done'][f"incident-issue:{once}"] = url  # the issue exists: a retry reuses it
            st.data['incident_times'] = recent + [t]
            st.save()
        project_add(url, sh)
    except Exception as e:
        if gqlmeter.is_rate_limit(str(e)):
            reset = _reset(sh, t)
            until = reset if reset and reset > t else t + BACKOFF
            back_off(until, f"{type(e).__name__}: {e}")
            record('incident-limited', f"{title}: {type(e).__name__}: {e}; waits until {gqlmeter.when(until)}"[:500],
                   key=key, now=t)
            return f"limited: until {gqlmeter.when(until)}: {str(e)[:160]}"
        record('incident-failed', f"{title}: {type(e).__name__}: {e}"[:500], key=key, now=t)
        return f"failed: {type(e).__name__}: {str(e)[:160]}"
    st.mark(once)
    record('incident', f"{title}: {url}", key=key, now=t)
    return url


tell_owner_bot = tell_methbot  # tangentswarm #220: the same call for every board's owner bot
