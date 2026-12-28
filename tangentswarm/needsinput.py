"""New Needs Input cards wake swarmbot (tangentswarm #40 item 4c). Since tangentswarm #19 they
never POST to MethBot: MethBot gets only the Project 6 done and needs-input reports.
tangentswarm #187: route() also wakes the repo's owner bot with the question, with priority,
and escalates to Michal once when nobody answers within 15 minutes.

The question itself goes through agent_report (tangentswarm #53): report_status or the
worker tool needs_input posts it on the ticket, moves the card and closes the Claude, and a
pane that asks is routed there by the pane watcher.

tangentswarm #362: a card is pinged (and routed) once per entry into Needs Input. A card the
board cache drops for a while and adds back has not left. A card leaves only on proof:
  - the snapshot shows it in another column (elsewhere),
  - a close webhook for it (closed(), called by boardcache.apply_event: the cache drops a
    closed card, so the snapshot never shows it closed; Codex on PR #363),
  - or it is absent from Needs Input for PRUNE_AFTER seconds (new_cards) or GONE_KEEP (route).
new_cards keeps its seen set in its own file (SEEN_FILE next to the watch state), keyed by
owner/repo#number, with the entry time ('since') and the last time seen ('at'). The read,
the pings and the write run under one lock, and a card is marked seen only after its ping
went out. A close event older than the card's entry is ignored (out of order).
"""
import contextlib
import fcntl
import json
import os
import threading
import time
from pathlib import Path

from . import localcfg

REPO = localcfg.MAIN_REPO
SEEN_FILE = 'needs-input-seen.json'
PRUNE_AFTER = float(os.environ.get('SWARM_NEEDS_INPUT_PRUNE', str(14 * 86400)))


def key(n, repo=REPO):
    return f"{repo}#{int(n)}"


def _path(st):
    p = getattr(st, 'path', None)
    return Path(p).with_name(SEEN_FILE) if p else None


def seen_path():
    """The seen set file of the watcher state (read at call time: tests move STATE)."""
    from . import alerts
    return Path(alerts.STATE).with_name(SEEN_FILE)


@contextlib.contextmanager
def _locked(path):
    if path is None:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _entry(v, t):
    """One seen entry {'since', 'at'}; an older file kept only a number (the last time seen)."""
    if isinstance(v, dict):
        since = v.get('since') if v.get('since') is not None else (v.get('at') or t)
        return {'since': float(since), 'at': float(v.get('at') or t)}
    return {'since': float(v or t), 'at': float(v or t)}


def _legacy(st, t):
    """The seen set of the old format (a list of platform numbers in the watch state), or None."""
    old = st.data.get('needs_input_seen')
    if old is None:
        return None
    # since 0: the entry time is unknown, so any close event ends the entry
    return {key(n): {'since': 0, 'at': t} for n in old if str(n).isdigit()}


_BAD = object()  # the seen file exists but cannot be read


def _read(path):
    """The seen file as a dict, None when it is missing, _BAD when it is unreadable."""
    try:
        seen = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return _BAD
    return seen if isinstance(seen, dict) else _BAD


def _load(st, path, t):
    """{key: {'since', 'at'}}, or None on the first look. A seen file that exists is the
    whole truth, even when it is empty (Codex on PR #363): the old list of the watch state is
    read only while there is no seen file (or it is unreadable), so a close or a departure
    that emptied the file does not bring the old entries back."""
    if path is None:
        seen = st.data.get('needs_input_seen_v2')
        if not isinstance(seen, dict):
            seen = None
    else:
        seen = _read(path)
    if seen is None or seen is _BAD:
        bad = seen is _BAD
        seen = _legacy(st, t) if st is not None else None
        if seen is None and bad:
            seen = {}
    if seen is None:
        return None
    return {k: _entry(v, t) for k, v in seen.items()}


def _write(path, seen):
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(seen, indent=1, sort_keys=True))
    os.replace(tmp, path)


def _save(st, path, seen):
    if path is None:
        st.data['needs_input_seen_v2'] = seen
        st.save()
        return
    _write(path, seen)


def new_cards(st, numbers, ping, titles=None, first_run_quiet=True, now=time.time, elsewhere=()):
    """Ping (alerts.alert) for each card new in Needs Input (numbers: the platform PRs and
    issues there now; elsewhere: those the snapshot shows in another column).
    The first look only records them. Returns the numbers pinged."""
    numbers = sorted({int(n) for n in numbers})
    gone = {key(n) for n in elsewhere} - {key(n) for n in numbers}
    path = _path(st)
    out = []
    with _locked(path):
        t = now()
        seen = _load(st, path, t)
        if seen is None:
            seen = {}
            if first_run_quiet:
                _save(st, path, {key(n): {'since': t, 'at': t} for n in numbers})
                return []
        for k in list(seen):
            if k in gone or t - seen[k]['at'] > PRUNE_AFTER:
                del seen[k]
        try:
            for n in numbers:
                k = key(n)
                if k not in seen:
                    title = (titles or {}).get(n, '')
                    ping(f"Needs Input: #{n} {title} https://github.com/{REPO}/issues/{n}".replace('  ', ' '),
                         key=f"needs-input-card:{n}:{int(t)}", pr=n, st=st)
                    out.append(n)
                    seen[k] = {'since': t, 'at': t}
                else:
                    seen[k]['at'] = t
        finally:
            _save(st, path, seen)
    return out


def closed(repo, n, at=None, path=None, rpath=None, now=time.time):
    """A close webhook for repo#n (boardcache.apply_event): the card left Needs Input. Drops it
    from the seen set and marks its routing entry gone, so a reopen into Needs Input is a new
    entry. at: the close time (epoch); a close older than the card's entry is a late delivery
    and is ignored. Never raises. Returns True when something was dropped."""
    try:
        k, t = key(n, repo), now()
        at = t if at is None else float(at)
        hit = False
        path = path or seen_path()
        with _locked(path):
            st = None
            if path == seen_path():
                from . import alerts
                st = alerts.state()
            # the same load as new_cards: before the first seen file, the old list counts, so a
            # close before the migration is kept (the file written here is authoritative)
            seen = _load(st, path, t) if st is not None else _read(path)
            if isinstance(seen, dict) and k in seen and _entry(seen[k], t)['since'] <= at:
                del seen[k]
                _write(path, seen)
                hit = True
        with _route_state(rpath or route_path()) as box:
            e = (box['data'] or {}).get(k)
            if e and not e.get('gone') and float(e.get('since') or 0) <= at:
                box['data'][k] = {'gone': t, 'last_qid': e.get('qid') or e.get('prev_qid')}
                hit = True
        return hit
    except Exception:
        return False


# -- tangentswarm #187: route the question to the owner bot, then escalate -------------------
#
# A card that enters Needs Input (by any path: report_status, the Stop hook, the pane watcher,
# swarm-advance or a hand move) wakes the repo's owner bot with priority, once per question,
# with the PR, its issues and the full question text. The owner map is per repo: the
# [needs_input.owners] table of config.toml, then the repo's board owner_bot, then minbot for
# Project 4 (alerts.coordinator_bot, tangentswarm #519).
# If nobody answers within ESCALATE_AFTER seconds (no comment after the question that the
# swarm did not post) and the card is still in Needs Input, swarmbot gets one alert for
# Michal. The once-keys are marked only after the POST or alert went through.
# A wake that keeps failing (a failed POST, or routing that raises) escalates the same way,
# ESCALATE_AFTER seconds after the first failure (Codex on PR #525).

ESCALATE_AFTER = 15 * 60  # s; config: [needs_input] escalate_after
TEXT_WAIT = 120           # s to wait for the question comment after the card is seen
OLD_QUESTION = 15 * 60    # s: a question this much older than the card's entry is an older stint's

_C = '{nodes{id author{login} body createdAt}}'
QUESTION_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){'
              'issueOrPullRequest(number:$n){__typename ... on PullRequest{title comments(last:40)' + _C
              + ' closingIssuesReferences(first:5){nodes{number repository{nameWithOwner} comments(last:40)' + _C + '}}}'
              ' ... on Issue{title comments(last:40)' + _C + '}}}}')


def owner(repo):
    """The bot that answers repo's Needs Input questions (alerts.owner_bot shape), or None.
    [needs_input.owners."<repo>"] = {name, url_file, key_file} wins over the board's owner_bot.
    tangentswarm #519: a platform repo (Project 4) with neither has the built-in minbot
    (alerts.coordinator_bot), while minbot's wake URL file holds a URL."""
    import os
    from pathlib import Path
    from . import alerts, config
    bot = (config.get('needs_input', 'owners', default={}) or {}).get(repo)
    if isinstance(bot, dict) and bot.get('url_file'):
        return {'name': bot.get('name') or f"the {repo} owner bot", 'board': None,
                'url_file': Path(os.path.expanduser(str(bot['url_file']))),
                'key_file': Path(os.path.expanduser(str(bot['key_file']))) if bot.get('key_file') else None,
                'default': False}
    return alerts.coordinator_bot(repo)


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


def pick_question(threads):
    """The newest swarm Needs Input question of threads ([(ref, [comment])], each comment with
    body and createdAt): (comment, ref of its thread, answered), or None with no question.
    answered: a comment after it, on any of the threads, that the swarm did not post.
    Shared by read_question and the status page (web/server/why_card.py, tangentswarm #788)."""
    from .stophook import QUESTION_MARK
    from .webhook import ours, worker_status
    cs = [c for _, t in threads for c in t]
    asked = [(c, ref) for ref, t in threads for c in t if QUESTION_MARK in (c.get('body') or '')]
    if not asked:
        return None
    q, on = max(asked, key=lambda x: x[0].get('createdAt') or '')
    at = q.get('createdAt') or ''
    answered = any((c.get('createdAt') or '') > at and not ours(c.get('body')) and not worker_status(c.get('body'))
                   for c in cs)
    return q, on, answered


def read_question(gql, repo, n):
    """The newest swarm Needs Input question of card n (on the PR, or the issue it closes, or
    the issue card itself): {'at', 'text', 'issues', 'answered'}, or None with no question.
    answered: a comment after it, on any of those threads, that the swarm did not post."""
    from .stophook import QUESTION_MARK
    owner_, name = repo.split('/')
    node = ((gql(QUESTION_Q, owner=owner_, name=name, n=int(n)) or {}).get('repository') or {}).get('issueOrPullRequest') or {}
    issues = [i for i in (node.get('closingIssuesReferences') or {}).get('nodes') or [] if i.get('number')]
    # tangentswarm #647 (Codex on PR #648): each thread with its repo-qualified name; a closing
    # issue may live in another repo of the board, so its number alone names the wrong issue
    refs = [f"{(i.get('repository') or {}).get('nameWithOwner') or repo}#{i['number']}" for i in issues]
    threads = [(f"{repo}#{int(n)}", (node.get('comments') or {}).get('nodes') or [])] + \
        [(ref, (i.get('comments') or {}).get('nodes') or []) for ref, i in zip(refs, issues)]
    got = pick_question(threads)
    if not got:
        return None
    q, on, answered = got
    at = q.get('createdAt') or ''
    text = (q.get('body') or '').replace(QUESTION_MARK, '').strip()
    return {'id': q.get('id') or '', 'at': _epoch(at), 'text': text, 'issues': [i['number'] for i in issues],
            'issue_refs': refs, 'on': on, 'answered': answered, 'kind': node.get('__typename') or ''}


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
          path=None, elsewhere=None, held=None):
    """One pass over repo's Needs Input cards ({n: title}). read(n): read_question for card n.
    post(payload, bot): the owner bot POST (False when it failed). escalate(text, key=, pr=,
    st=): the alert for Michal (alerts.alert). st: the watcher state (once-keys). The whole
    pass holds the routing state lock. Returns the lines to log.
    elsewhere: the numbers the snapshot shows in another column (tangentswarm #362). When it is
    given, only those have left; a card absent from both (a cache gap) keeps its entry, and
    is dropped after GONE_KEEP absent. None: every absent card has left.
    held: the platform start hold is on (default: read the hold file). While it is on, a card
    of a held repo with no owner bot is not escalated (tangentswarm #410): no bot runs, so the
    page is noise. It is escalated after the hold is lifted."""
    from . import alerts, sanity
    post = post or alerts.bot_post
    owner_of = owner_of or owner
    now = now or clock
    out = []
    def quiet_hold():  # read right before each escalation (Codex on PR #425): the hold can change mid-pass
        return repo in sanity.HOLD_REPOS and (sanity.start_held() if held is None else held)
    with _route_state(path or route_path()) as box:
        t = now()
        first = box['data'] is None
        track = box['data'] = dict(box['data'] or {})
        now_in = {f"{repo}#{n}" for n in cards}
        left = None if elsewhere is None else {f"{repo}#{int(n)}" for n in elsewhere}
        for k, e in list(track.items()):
            if not k.startswith(repo + '#'):
                continue
            if k not in now_in and not e.get('gone'):
                if left is not None and k not in left:
                    if t - float(e.get('seen') or e.get('since') or t) > GONE_KEEP:
                        del track[k]  # absent too long: the cache will not bring it back
                    continue          # a cache gap: it has not left (tangentswarm #362)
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
            track[k]['seen'] = t
        for n in sorted(cards):
            k = f"{repo}#{n}"
            e = track[k]
            if e.get('quiet') or e.get('escalated'):
                continue
            try:
                if not e.get('woken'):
                    out += _wake(st, e, repo, n, cards[n], read, post, owner_of, t)
                elif t - e['woken'] >= escalate_after():
                    if not e.get('owner') and quiet_hold():
                        continue  # tangentswarm #410: the start hold is on and no owner bot runs
                    out += _escalate(st, e, repo, n, read, escalate or alerts.alert, owner_of, t)
            except Exception as ex:  # one card never stops the rest; it is tried again next pass
                out.append(f"{k}: needs-input routing failed: {type(ex).__name__}: {str(ex)[:160]}")
                if not e.get('woken'):
                    _failed(e, t, f"the routing failed ({type(ex).__name__})")
            # Codex on PR #525: a wake that keeps failing (the bot's hook is down or refuses the
            # key, or the routing raises) must still reach Michal. The wake is tried on each
            # pass; escalate_after after the first failure Michal gets the one alert.
            if not e.get('woken') and not e.get('escalated') and e.get('failed') is not None \
                    and t - e['failed'] >= escalate_after():
                try:
                    if _no_owner(owner_of, repo) and quiet_hold():
                        continue  # tangentswarm #410, as above: the start hold is on and no owner bot runs
                    out += _escalate(st, e, repo, n, read, escalate or alerts.alert, owner_of, t)
                except Exception as ex:
                    out.append(f"{k}: needs-input escalation failed: {type(ex).__name__}: {str(ex)[:160]}")
    return out


def _no_owner(owner_of, repo):
    """True when repo has no owner bot now. The entry of a failed wake cannot say: the wake can
    fail before the owner is read (Codex on PR #525). A lookup that raises is not "no owner":
    the alert for Michal is then not held back."""
    try:
        return owner_of(repo) is None
    except Exception:
        return False


def _failed(e, t, why):
    """Note in entry e that its wake failed at t: the time of the first failure in a row is
    kept (the clock of the escalation), with the newest reason."""
    if e.get('failed') is None:
        e['failed'] = t
    e['failed_why'] = why


def _qid(q):
    return str(q.get('id') or int(q['at']))


def _url(repo, n):
    return f"https://github.com/{repo}/issues/{n}"


def answer_how(repo, n, kind, refs, on=None):
    """tangentswarm #647 (platform #996): how the owner bot answers card repo#n, a line in its
    wake payload. MinBot answered a PR's question on the closing issue and moved the issue
    card to In Progress, a pull-request column. Only the card in Needs Input moves; the
    issue a PR closes stays in Active. refs: the closing issues, each as owner/repo#number
    (Codex on PR #648: one may live in another repo); on: the thread with the question."""
    if kind != 'pr':
        return (f"Answer on {on or f'{repo}#{n}'}, then move its card from Needs Input to Backlog or "
                "Active. Or use the swarm API answer route, which posts and moves for you.")
    where = on or (', '.join(refs) if refs else f"{repo}#{n}")
    keep = (f" Never move the card of {', '.join(refs)}: an issue a PR closes stays in Active."
            if refs else '')
    return (f"Answer on {where}, where the question is. Then move only the PR card {repo}#{n} from "
            f"Needs Input to In Progress.{keep} Or use the swarm API answer route, which posts "
            "the answer and moves only the PR card.")


def _wake(st, e, repo, n, title, read, post, owner_of, t):
    from . import alerts
    q = raw = read(n)
    if q and ((q['at'] and q['at'] < e['since'] - OLD_QUESTION) or _qid(q) == e.get('prev_qid')):
        q = None  # the question of an earlier Needs Input stint (Codex on PR #345): wait for the new one
    if q is None and t - e['since'] < TEXT_WAIT:
        return []  # the card moves before the question is posted: wait for it
    bot = owner_of(repo)
    # tangentswarm #410: the once-keys are the card plus the newest question id, never the
    # stint clock: a reset of the clock (a new entry, and the same question now looks like an
    # older stint's) must not wake or page again for that question
    qid = _qid(raw) if raw else 'no-question'
    if bot is None:
        e.update(woken=e['since'], qid=qid, owner=None)
        mute = alerts.unreachable_bot(repo)
        if mute:
            return [f"{repo}#{n} is in Needs Input: {_no_url(mute)}; swarmbot gets the question for it after "
                    f"{escalate_after() // 60} min"]
        return [f"{repo}#{n} is in Needs Input: {repo} has no owner bot; {localcfg.HUMAN} gets it after "
                f"{escalate_after() // 60} min"]
    once = f"needs-input-owner:{repo}#{n}:{qid}"
    sent = False
    with alerts.once_lock(once):
        if not alerts.done_now(st, once):
            sent = True
            payload = {'source': 'swarm', 'kind': 'needs-input', 'priority': 'high', 'repo': repo, 'number': int(n),
                       'type': 'issue' if q and q.get('kind') == 'Issue' else 'pr', 'title': title,
                       'url': _url(repo, n), 'issues': (q or {}).get('issues') or [],
                       'question': (q or {}).get('text') or '(no swarm question comment: read the card)',
                       'at': alerts.et_stamp(t)}
            if payload['type'] == 'pr':
                payload['pr'] = int(n)
            payload['issue_refs'] = (q or {}).get('issue_refs') or []
            if (q or {}).get('on'):
                payload['question_on'] = q['on']
            payload['answer_how'] = answer_how(repo, n, payload['type'], payload['issue_refs'], payload.get('question_on'))
            if post(payload, bot) is False:
                alerts.record('needs-input-owner-failed', f"{repo}#{n}: the POST to {bot['name']} failed",
                              pr=n, key=once, now=t, repo=repo)
                _failed(e, t, f"the POST to {bot['name']} failed")
                e['qid'] = qid
                return [f"{repo}#{n}: the POST to {bot['name']} failed; tried again next pass"]
            st.mark(once)
            alerts.record('needs-input-owner', f"{repo}#{n} woke {bot['name']}", pr=n, key=once, now=t, repo=repo)
    e.update(woken=t, qid=qid, owner=bot['name'])
    e.pop('failed', None)
    e.pop('failed_why', None)
    if not sent:
        return [f"{repo}#{n} is in Needs Input: {bot['name']} was woken for this question before"]
    return [f"woke {bot['name']} with priority: {repo}#{n} is in Needs Input"
            + ('' if q else ' (no question comment found)')]


def _no_url(bot):
    return f"{bot['name']} answers for this board, but it was not woken (no wake URL in {bot['url_file']})"


def _escalate(st, e, repo, n, read, escalate, owner_of, t):
    failed = not e.get('woken')  # Codex on PR #525: no wake went through since e['failed']
    try:
        q = read(n)
    except Exception:
        if not failed:
            raise
        q = None  # the read is what fails: Michal still gets the card, without the question text
    if q and q.get('answered'):
        e['escalated'] = 'answered'
        return [f"{repo}#{n}: the Needs Input question has an answer: no escalation"]
    mins = int((t - (e['failed'] if failed else e['woken'])) // 60)
    who = e.get('owner')
    from . import alerts
    mute = None if failed or who else alerts.unreachable_bot(repo)
    if mute:  # tangentswarm #909: the board has an owner bot: the question is for it, not for Michal
        escalate(f"For {mute['name']}: {repo}#{n} has been in Needs Input {mins} min. {_no_url(mute)}. Pass this "
                 f"question to {mute['name']}. It answers in a comment on the PR whose first line starts with "
                 f"\"Answer from {mute['name']}:\". Only what it cannot decide goes to {localcfg.HUMAN}: {_url(repo, n)}"
                 + (f"\n{q['text'][:1500]}" if q and q.get('text') else ''),
                 key=f"needs-input-escalate:{repo}#{n}:{e.get('qid')}", pr=n, st=st)
        e['escalated'] = t
        return [f"escalated to {mute['name']} through swarmbot: {repo}#{n} unanswered in Needs Input for {mins} min"]
    text = (f"For {localcfg.HUMAN}: {repo}#{n} has been in Needs Input {mins} min"
            + (f" and nobody was woken: {e.get('failed_why') or 'the wake failed'}" if failed
               else f" and {who} has not answered" if who else f" ({repo} has no owner bot)")
            + f": {_url(repo, n)}" + (f"\n{q['text'][:1500]}" if q and q.get('text') else ''))
    escalate(text, key=f"needs-input-escalate:{repo}#{n}:{e.get('qid')}", pr=n, st=st)
    e['escalated'] = t  # alert() marks its own once-key; a repeat is a no-op there
    return [f"escalated to {localcfg.HUMAN}: {repo}#{n} unanswered in Needs Input for {mins} min"]
