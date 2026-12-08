"""New Needs Input cards wake swarmbot (tangentswarm #40 item 4c). Since tangentswarm #19 they
never POST to MethBot: MethBot gets only the Project 6 done and needs-input reports.
tangentswarm #187: route() also wakes the repo's owner bot with the question, with priority,
and escalates to Michal once when nobody answers within 15 minutes.

The question itself goes through agent_report (tangentswarm #53): report_status or the
worker tool needs_input posts it on the ticket, moves the card and closes the Claude, and a
pane that asks is routed there by the pane watcher.
"""
import contextlib
import fcntl
import json
import os
import time

REPO = 'tangentcode/platform'


def new_cards(st, numbers, ping, titles=None, first_run_quiet=True, now=time.time):
    """Ping (alerts.alert) for each card new in Needs Input (numbers: the PRs and issues there now).
    The first look only records them. Returns the numbers pinged."""
    numbers = sorted(set(numbers))
    if 'needs_input_seen' not in st.data and first_run_quiet:
        st.data['needs_input_seen'] = numbers
        st.save()
        return []
    seen = set(st.data.get('needs_input_seen') or [])
    out = []
    t = now()
    for n in numbers:
        if n in seen:
            continue
        title = (titles or {}).get(n, '')
        ping(f"Needs Input: #{n} {title} https://github.com/{REPO}/issues/{n}".replace('  ', ' '),
             key=f"needs-input-card:{n}:{int(t)}", pr=n, st=st)
        out.append(n)
    st.data['needs_input_seen'] = numbers
    st.save()
    return out


# -- tangentswarm #187: route the question to the owner bot, then escalate -------------------
#
# A card that enters Needs Input (by any path: report_status, the Stop hook, the pane watcher,
# swarm-advance or a hand move) wakes the repo's owner bot with priority, once per question,
# with the PR, its issues and the full question text. The owner map is per repo: the
# [needs_input.owners] table of config.toml, then the repo's board owner_bot (alerts.owner_bot).
# If nobody answers within ESCALATE_AFTER seconds (no comment after the question that the
# swarm did not post) and the card is still in Needs Input, swarmbot gets one alert for
# Michal. The once-keys are marked only after the POST or alert went through.

ESCALATE_AFTER = 15 * 60  # s; config: [needs_input] escalate_after
TEXT_WAIT = 120           # s to wait for the question comment after the card is seen
OLD_QUESTION = 15 * 60    # s: a question this much older than the card's entry is an older stint's

_C = '{nodes{id author{login} body createdAt}}'
QUESTION_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){'
              'issueOrPullRequest(number:$n){__typename ... on PullRequest{title comments(last:40)' + _C
              + ' closingIssuesReferences(first:5){nodes{number comments(last:40)' + _C + '}}}'
              ' ... on Issue{title comments(last:40)' + _C + '}}}}')


def owner(repo):
    """The bot that answers repo's Needs Input questions (alerts.owner_bot shape), or None.
    [needs_input.owners."<repo>"] = {name, url_file, key_file} wins over the board's owner_bot."""
    import os
    from pathlib import Path
    from . import alerts, config
    bot = (config.get('needs_input', 'owners', default={}) or {}).get(repo)
    if isinstance(bot, dict) and bot.get('url_file'):
        return {'name': bot.get('name') or f"the {repo} owner bot", 'board': None,
                'url_file': Path(os.path.expanduser(str(bot['url_file']))),
                'key_file': Path(os.path.expanduser(str(bot['key_file']))) if bot.get('key_file') else None,
                'default': False}
    return alerts.owner_bot(repo)


def escalate_after():
    from . import config
    try:
        return int(config.get('needs_input', 'escalate_after', default=ESCALATE_AFTER))
    except (TypeError, ValueError):
        return ESCALATE_AFTER


def _epoch(iso):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return 0.0


def read_question(gql, repo, n):
    """The newest swarm Needs Input question of card n (on the PR, or the issue it closes, or
    the issue card itself): {'at', 'text', 'issues', 'answered'}, or None with no question.
    answered: a comment after it, on any of those threads, that the swarm did not post."""
    from .stophook import QUESTION_MARK
    from .webhook import ours, worker_status
    owner_, name = repo.split('/')
    node = ((gql(QUESTION_Q, owner=owner_, name=name, n=int(n)) or {}).get('repository') or {}).get('issueOrPullRequest') or {}
    issues = (node.get('closingIssuesReferences') or {}).get('nodes') or []
    threads = [(node.get('comments') or {}).get('nodes') or []] + [(i.get('comments') or {}).get('nodes') or []
                                                                   for i in issues]
    cs = [c for t in threads for c in t]
    asked = [c for c in cs if QUESTION_MARK in (c.get('body') or '')]
    if not asked:
        return None
    q = max(asked, key=lambda c: c.get('createdAt') or '')
    at = q.get('createdAt') or ''
    answered = any((c.get('createdAt') or '') > at and not ours(c.get('body')) and not worker_status(c.get('body'))
                   for c in cs)
    text = (q.get('body') or '').replace(QUESTION_MARK, '').strip()
    return {'id': q.get('id') or '', 'at': _epoch(at), 'text': text, 'issues': [i.get('number') for i in issues if i.get('number')],
            'answered': answered, 'kind': node.get('__typename') or ''}


clock = time.time  # tests replace this
GONE_KEEP = 7 * 24 * 3600  # s a card that left Needs Input keeps its last question id


def route_path():
    """The routing state file, beside the watcher state (read at call time: tests move STATE)."""
    from pathlib import Path
    from . import alerts
    return Path(alerts.STATE).parent / 'needs-input-route.json'


@contextlib.contextmanager
def _route_state(path):
    """The routing state {repo#n: entry}, read and written under one lock (Codex on PR #345:
    two watchers must agree on each card's entry; the shared watch.json keeps only the
    once-keys of the last writer's copy). Written atomically on the way out."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                d = json.loads(path.read_text())
            except (OSError, ValueError):
                d = None
            box = {'data': d}
            try:
                yield box
            finally:
                if box['data'] is not None:
                    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
                    tmp.write_text(json.dumps(box['data'], indent=1, sort_keys=True))
                    os.replace(tmp, path)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def route(st, cards, repo, read, post=None, escalate=None, now=None, first_run_quiet=True, owner_of=None,
          path=None):
    """One pass over repo's Needs Input cards ({n: title}). read(n): read_question for card n.
    post(payload, bot): the owner bot POST (False when it failed). escalate(text, key=, pr=,
    st=): the alert for Michal (alerts.alert). st: the watcher state (once-keys). The whole
    pass holds the routing state lock. Returns the lines to log."""
    from . import alerts
    post = post or alerts.bot_post
    owner_of = owner_of or owner
    now = now or clock
    out = []
    with _route_state(path or route_path()) as box:
        t = now()
        first = box['data'] is None
        track = box['data'] = dict(box['data'] or {})
        now_in = {f"{repo}#{n}" for n in cards}
        for k, e in list(track.items()):
            if not k.startswith(repo + '#'):
                continue
            if k not in now_in and not e.get('gone'):
                # it left Needs Input: keep only its last question, so a quick return waits for a new one
                track[k] = {'gone': t, 'last_qid': e.get('qid') or e.get('prev_qid')}
            elif e.get('gone') and k not in now_in and t - e['gone'] > GONE_KEEP:
                del track[k]
        for n in cards:
            k = f"{repo}#{n}"
            e = track.get(k)
            if e is None or e.get('gone'):
                track[k] = {'since': t, 'quiet': bool(first and first_run_quiet),
                            'prev_qid': (e or {}).get('last_qid')}
        for n in sorted(cards):
            k = f"{repo}#{n}"
            e = track[k]
            if e.get('quiet') or e.get('escalated'):
                continue
            try:
                if not e.get('woken'):
                    out += _wake(st, e, repo, n, cards[n], read, post, owner_of, t)
                elif t - e['woken'] >= escalate_after():
                    out += _escalate(st, e, repo, n, read, escalate or alerts.alert, owner_of, t)
            except Exception as ex:  # one card never stops the rest; it is tried again next pass
                out.append(f"{k}: needs-input routing failed: {type(ex).__name__}: {str(ex)[:160]}")
    return out


def _qid(q):
    return str(q.get('id') or int(q['at']))


def _url(repo, n):
    return f"https://github.com/{repo}/issues/{n}"


def _wake(st, e, repo, n, title, read, post, owner_of, t):
    from . import alerts
    q = read(n)
    if q and ((q['at'] and q['at'] < e['since'] - OLD_QUESTION) or _qid(q) == e.get('prev_qid')):
        q = None  # the question of an earlier Needs Input stint (Codex on PR #345): wait for the new one
    if q is None and t - e['since'] < TEXT_WAIT:
        return []  # the card moves before the question is posted: wait for it
    bot = owner_of(repo)
    qid = _qid(q) if q else f"since-{int(e['since'])}"
    if bot is None:
        e.update(woken=e['since'], qid=qid, owner=None)
        return [f"{repo}#{n} is in Needs Input: {repo} has no owner bot; Michal gets it after "
                f"{escalate_after() // 60} min"]
    once = f"needs-input-owner:{repo}#{n}:{qid}"
    with alerts.once_lock(once):
        if not alerts.done_now(st, once):
            payload = {'source': 'swarm', 'kind': 'needs-input', 'priority': 'high', 'repo': repo, 'number': int(n),
                       'type': 'issue' if q and q.get('kind') == 'Issue' else 'pr', 'title': title,
                       'url': _url(repo, n), 'issues': (q or {}).get('issues') or [],
                       'question': (q or {}).get('text') or '(no swarm question comment: read the card)',
                       'at': alerts.et_stamp(t)}
            if payload['type'] == 'pr':
                payload['pr'] = int(n)
            if post(payload, bot) is False:
                alerts.record('needs-input-owner-failed', f"{repo}#{n}: the POST to {bot['name']} failed",
                              pr=n, key=once, now=t, repo=repo)
                return [f"{repo}#{n}: the POST to {bot['name']} failed; tried again next pass"]
            st.mark(once)
            alerts.record('needs-input-owner', f"{repo}#{n} woke {bot['name']}", pr=n, key=once, now=t, repo=repo)
    e.update(woken=t, qid=qid, owner=bot['name'])
    return [f"woke {bot['name']} with priority: {repo}#{n} is in Needs Input"
            + ('' if q else ' (no question comment found)')]


def _escalate(st, e, repo, n, read, escalate, owner_of, t):
    q = read(n)
    if q and q.get('answered'):
        e['escalated'] = 'answered'
        return [f"{repo}#{n}: the Needs Input question has an answer: no escalation"]
    mins = int((t - e['woken']) // 60)
    who = e.get('owner')
    text = (f"For Michal: {repo}#{n} has been in Needs Input {mins} min"
            + (f" and {who} has not answered" if who else f" ({repo} has no owner bot)")
            + f": {_url(repo, n)}" + (f"\n{q['text'][:1500]}" if q and q.get('text') else ''))
    escalate(text, key=f"needs-input-escalate:{repo}#{n}:{e.get('qid')}", pr=n, st=st)
    e['escalated'] = t  # alert() marks its own once-key; a repeat is a no-op there
    return [f"escalated to Michal: {repo}#{n} unanswered in Needs Input for {mins} min"]
