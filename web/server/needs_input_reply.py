#!/usr/bin/env python3
"""Post Michal's reply to a Needs Input question from the status page (tangentswarm #832,
docs/needs-input-reply.md).

The Node server (needs-input-api.mts) checks the login, the origin and the shape of the request,
then runs this script with the request as one JSON object on stdin:

  {"repo": "owner/name", "pr": 1081 | "issue": 12, "question_at": "<ISO time>", "text": "...",
   "id": "<uuid>", "to": "<column>"}        "to" only with an issue; none is "leave as-is"

It prints one JSON object. ok false carries an error and a status (the HTTP status).
ok true: {"url", "repo", "number", "kind", "moved": column or null, "move_error": text or null}.

A reply answers one question. The entry keeps the time of that question, and each action (the post,
the move, a retry of the move) first checks that no newer question came (Codex on PR #833).

One path (the GitHub comment): on a PR the script only posts the comment. swarm-webhook relays it
to the worker and moves the card (answer_by_comment). An issue with no PR has no worker, so the
script also moves its card when the request names a column.

Idempotency: status-replies.json in the state directory, keyed owner/repo#n:id, changed under one
lock with atomic writes.
  posted            the comment is there: nothing is posted again. A move that is still open runs.
  posting, young    another run posts it now: 409.
  posting, old      that run died: this run takes the claim.
Before each post the comments are read, and one with the marker of this id counts as posted (a
post that timed out can have reached GitHub). A run that fails before the post gives the claim back.
The Node server kills a run after NIR_TIMEOUT_MS, which is less than CLAIM_S, so an old claim
never has a live run.
"""
import contextlib
import copy
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
import why_card
from tangentswarm import board, boardcache, colsweep, eventdb, ghretry, localcfg, needsinput, paths, webhook

MAX_TEXT = 4000
CLAIM_S = 60          # s a 'posting' claim holds
KEEP_S = 7 * 86400    # s an entry is kept
GH_TIMEOUT = 10       # s for one gh call
FILE = 'status-replies.json'
REPO_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$')
ID_RE = re.compile(r'^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$')

_STATUS = 'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}'
_ITEMS = 'state projectItems(first:20){nodes{id isArchived project{id} %s}}' % _STATUS
CARD_Q = ('query($owner:String!,$name:String!,$n:Int!,$field:ID!){repository(owner:$owner,name:$name){'
          'issueOrPullRequest(number:$n){__typename ...on PullRequest{%s} ...on Issue{%s}}} '
          'field:node(id:$field){...on ProjectV2SingleSelectField{options{id name}}}}' % (_ITEMS, _ITEMS))


class Refused(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status, self.extra = status, extra


def gh(argv):
    """stdout of one gh call; raises on a failure. No retry: a page waits for this."""
    p = subprocess.run(argv, capture_output=True, text=True, timeout=GH_TIMEOUT)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or f"exit {p.returncode}").strip()[:300])
    return p.stdout


# -- the request -----------------------------------------------------------------------------

def _epoch(iso):
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def parse(req):
    """The checked request: {repo, n, kind, question_at, text, id, to, board}."""
    if not isinstance(req, dict):
        raise Refused(400, 'the body must be a JSON object')
    repo = req.get('repo')
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        raise Refused(400, 'repo must be owner/name')
    kinds = [k for k in ('pr', 'issue') if req.get(k) is not None]
    n = req.get(kinds[0]) if len(kinds) == 1 else None
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise Refused(400, 'give one of pr and issue, a number')
    text = req.get('text')
    if not isinstance(text, str) or not text.strip():
        raise Refused(400, 'the text is empty')
    if len(text) > MAX_TEXT:
        raise Refused(400, f'the text is longer than {MAX_TEXT} characters')
    rid = req.get('id')
    if not isinstance(rid, str) or not ID_RE.match(rid):
        raise Refused(400, 'id must be a UUID')
    at = _epoch(req.get('question_at'))
    if at is None:
        raise Refused(400, 'question_at must be an ISO time')
    to = req.get('to') or None
    if to is not None and (not isinstance(to, str) or kinds[0] != 'issue'):
        raise Refused(400, 'only a question on an issue takes a column')
    # GitHub names are not case-sensitive: the config's spelling is the one name of a key
    name = next((r for b in board.BOARDS for r in b.repos if r.lower() == repo.lower()), None)
    if name is None:
        raise Refused(409, f'not a swarm repo: {repo}')
    return dict(repo=name, n=n, kind=kinds[0], question_at=at, text=text.strip(), id=rid, to=to,
                board=board.for_repo(name))


# -- the claim file --------------------------------------------------------------------------

def file_path():
    return paths.state_dir() / FILE


@contextlib.contextmanager
def _entries(now):
    """The entries, read and written under one lock. Old ones are dropped."""
    p = file_path()
    paths.ensure_private_dir(p.parent)
    with open(p.with_name(p.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            d = {}
        d = {k: v for k, v in (d.items() if isinstance(d, dict) else ())
             if isinstance(v, dict) and now - float(v.get('at') or 0) < KEEP_S}
        yield d
        tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
        os.replace(tmp, p)


def key_of(r):
    return f"{r['repo']}#{r['n']}:{r['id']}"


def keep_question(r, at):
    """A retry can name a newer question than the one its text answers: the older time counts."""
    if isinstance(at, (int, float)):
        r['question_at'] = min(r['question_at'], at)


def claim(r, now):
    """(token, None) when this run may post, or (None, entry) when the reply is posted already."""
    token = uuid.uuid4().hex
    with _entries(now) as d:
        e = d.get(key_of(r))
        if e and e.get('state') == 'posted':
            keep_question(r, e.get('question_at'))
            return None, dict(e)
        if e and now - float(e.get('at') or 0) < CLAIM_S:
            raise Refused(409, 'in progress: this reply is being posted now', code='in-progress')
        if e:
            keep_question(r, e.get('question_at'))
        d[key_of(r)] = {'state': 'posting', 'at': now, 'token': token, 'question_at': r['question_at']}
    return token, None


def release(r, token, now):
    """Give the claim back, only when it is still this run's."""
    with _entries(now) as d:
        if (d.get(key_of(r)) or {}).get('token') == token:
            del d[key_of(r)]


def record(r, url, now, moved=None):
    with _entries(now) as d:
        d[key_of(r)] = {'state': 'posted', 'at': now, 'url': url, 'moved': moved, 'question_at': r['question_at']}


# -- GitHub ----------------------------------------------------------------------------------

def read_card(sh, r):
    """{state, kind, item, col, name, options} of the card, read now. options: the live Status
    options of its board [(name, id)]."""
    b = r['board']
    owner, name = r['repo'].split('/')
    d = json.loads(sh(['gh', 'api', 'graphql', '-f', f'query={CARD_Q}', '-f', f'owner={owner}', '-f', f'name={name}',
                       '-F', f"n={r['n']}", '-f', f'field={b.status_field}']) or '{}')
    d = d.get('data') or {}
    node = (d.get('repository') or {}).get('issueOrPullRequest')
    if not node:
        raise Refused(404, f"{r['repo']}#{r['n']} was not found")
    item, value = None, {}
    for it in (node.get('projectItems') or {}).get('nodes') or []:
        if (it.get('project') or {}).get('id') == b.id and not it.get('isArchived'):
            item, value = it['id'], it.get('fieldValueByName') or {}
            break
    return dict(state=node.get('state'), kind='pr' if node.get('__typename') == 'PullRequest' else 'issue', item=item,
                col=board.column(value) if value else None, name=value.get('name'),
                options=[(o['name'], o['id']) for o in (d.get('field') or {}).get('options') or []])


def option_of(card, to):
    """The live option id of column `to`, or Refused when the board has no such ticket column."""
    oid = dict(card['options']).get(to)
    key = board.column({'name': to, 'optionId': oid})   # a renamed column keeps its key
    if not oid or not colsweep.takes_tickets(to) or not colsweep.takes_tickets(key):
        raise Refused(409, f'{to} is not a column for tickets on this board', code='column')
    return oid


def check_question(r, comments):
    """Refuse when a question newer than the answered one is there. GitHub's times and the page's
    question_at both have whole seconds, so there is no tolerance."""
    got = needsinput.pick_question([(f"{r['repo']}#{r['n']}", comments)])
    asked = _epoch(got[0].get('createdAt')) if got else None
    if asked is not None and asked > r['question_at']:
        raise Refused(409, 'A new question came in. Read it first.', code='new-question')


def check(r, card, comments):
    """Refuse the post when the question does not wait for this answer any more."""
    if card['kind'] != r['kind']:
        raise Refused(400, f"#{r['n']} is not {'a pull request' if r['kind'] == 'pr' else 'an issue'}")
    if card['state'] != 'OPEN' or card['col'] != board.NEEDS_INPUT:
        where = f"in {card['name'] or 'no column'}" if card['state'] == 'OPEN' else str(card['state']).lower()
        raise Refused(409, f'Already answered: the card is {where}.', code='answered', column=card['name'])
    check_question(r, comments)
    if r['to']:
        option_of(card, r['to'])


def marker(rid):
    return f'<!-- status-reply id={rid} -->'


def compose(sh, r, now):
    """The comment body in the form that swarm-webhook reads as Michal's answer. As Michal's own
    account: his text. As the minbot app: the relay form (webhook.minbot_relay)."""
    try:
        login = sh(['gh', 'api', 'user', '--jq', '.login']).strip()
    except Exception as e:
        if 'not accessible by integration' not in str(e):
            raise
        login = webhook.MINBOT_APP + '[bot]'   # an app token has no user
    text = r['text']
    if login.lower() != webhook.MICHAL:
        stamp = datetime.fromtimestamp(now, eventdb.ET).strftime('%Y-%m-%d %-I:%M %p ET')
        text = f'{localcfg.HUMAN} ({stamp}, status page): {text}'
    body = f"{text}\n\n{marker(r['id'])}"
    user = {'login': login}
    if login.lower() != webhook.MICHAL and not webhook.is_minbot_app(user):
        raise Refused(500, f"the server's GitHub login {login} cannot answer for {localcfg.HUMAN}")
    if not webhook.michal_said({'user': user, 'body': body}) or webhook.worker_status(text) \
            or webhook.is_codex(user, body):
        raise Refused(400, 'The swarm reads this text as its own status text, not as your answer. Change the '
                           'first words, or remove the swarm marker.', code='text')
    return body


def log(r, action, now, **kw):
    detail = {'id': r['id'], 'question_at': r['question_at'], 'chars': len(r['text']), **kw.pop('detail', {})}
    eventdb.log_event('status-reply', source='status-page', action=action, pr=r['n'], actor='site', repo=r['repo'],
                      detail=detail, **kw)


def post(sh, r, now):
    """The URL of the reply comment: the one that is there already, or a new one."""
    try:
        comments = why_card.comments(sh, r['repo'], r['n'])
        hit = next((c for c in comments if marker(r['id']) in c['body']), None)
        if hit:
            keep_question(r, _epoch(hit['createdAt']))   # a question after the reply is not answered
            return hit['url']
        body = compose(sh, r, now)
        card = read_card(sh, r)
        check(r, card, why_card.comments(sh, r['repo'], r['n']))   # the last read before the post
    except Refused:
        raise
    except Exception as e:
        raise Refused(502, f'Not posted: GitHub could not be read ({str(e)[:200]})') from e
    try:
        return sh(ghretry.comment_argv(r['repo'], r['n'], body)).strip()
    except Exception as e:
        error = f'{type(e).__name__}: {str(e)[:200]}'
        log(r, 'failed', now, error=error)
        raise Refused(502, f'Not posted: {error}') from e


def move(sh, r):
    """Move the issue card out of Needs Input to r['to']. The question and the card are read
    again first: a newer question keeps the card in Needs Input."""
    comments = why_card.comments(sh, r['repo'], r['n'])
    card = read_card(sh, r)
    if card['name'] == r['to']:
        return
    if card['col'] != board.NEEDS_INPUT:
        raise RuntimeError(f"the card is in {card['name'] or 'no column'} now")
    check_question(r, comments)
    oid, b = option_of(card, r['to']), r['board']
    col = board.column({'name': r['to'], 'optionId': oid})
    live = copy.copy(b)    # the config can have no id for a column of the board (Deferred)
    live.option = {**b.option, col: oid}
    board.move_card({}, card['item'], col, sh=sh, n=r['n'], b=live, repo=r['repo'], kind='issue',
                    frm=board.NEEDS_INPUT, sleep=lambda s: None, expect=(board.NEEDS_INPUT,))
    if board.same_project(b, board.DEFAULT):
        with contextlib.suppress(Exception):   # the move is done; the webhook patches the cache too
            boardcache.moved(card['item'], col)


def reply(req, sh=gh, now=time.time):
    r = parse(req)
    token, done = claim(r, now())
    if done:
        url, moved = done.get('url') or '', done.get('moved')
    else:
        try:
            url, moved = post(sh, r, now()), None
        except BaseException:
            release(r, token, now())
            raise
        record(r, url, now())
        log(r, 'posted', now(), detail={'comment_url': url, 'to': r['to']})
    error = None
    if r['to'] and not moved:
        try:
            move(sh, r)
            moved = r['to']
            record(r, url, now(), moved)
        except Exception as e:
            error = str(e)[:300]
    return {'ok': True, 'url': url, 'repo': r['repo'], 'number': r['n'], 'kind': r['kind'], 'moved': moved,
            'move_error': error}


def main(stdin=None, sh=gh, out=None):
    try:
        try:
            req = json.loads((stdin or sys.stdin).read())
        except ValueError:
            raise Refused(400, 'the body is not JSON') from None
        got = reply(req, sh=sh)
    except Refused as e:
        got = {'ok': False, 'status': e.status, 'error': str(e), **e.extra}
    except Exception as e:  # the answer never carries a traceback
        got = {'ok': False, 'status': 500, 'error': f'{type(e).__name__}: {str(e)[:300]}'}
    print(json.dumps(got), file=out or sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
