"""swarm-sitting: flag cards that sit too long in Michal's columns (tangentswarm #182). No AI.

Michal approved on 2026-12-01 6:00 PM ET ("Yes, file it and ship it"). Platform #589 sat in
Needs Input for 11 days after he had answered it, and nothing noticed.

Each run reads every swarm board (Project 4 and Project 6). For each open card in Needs
Input, Triage, Discuss or Human Review (WATCH_COLS), the time it entered that column is the
updatedAt of its Status value. A card that has been there longer than HOURS (one config
value: [sitting] hours in config.toml, default 24) is reported to Michal.

The run also looks for an answer from Michal: a comment by MICHAL on the card, or on an
issue that the PR closes, made after the card entered the column. A swarm comment (a
needs-input card, a MinBot comment, '@codex review') or a worker status line is not an
answer (the same rule as advance.answered_on_pr). A card with an answer is called out first:
"the swarm missed his answer".

One combined report per run (the one-combined-report rule): one notice that lists every new
card. It goes to the stall webhook (stall.STALL_URL_FILE, the "tell me right away" channel
of tangentswarm #146); with no URL there, it wakes swarmbot (stall.wake_now, which waits
for the answer). Each notice is also an events
DB row (kind 'sitting').

No repeats: the state file (sitting.json beside the watchdog state) keeps each reported card
by board, repo, number, column and entry time. A card is reported again only when it moves
and gets stuck again (a new column or a new entry time). The one exception: a card reported
while it waited, which then gets an answer from Michal while it still sits there, is
reported once more, as a missed answer. A card that leaves the watched columns is forgotten.
A board whose read fails keeps its old keys. The keys are marked only after a delivered
POST (to either URL), so a failed POST is tried again on the next run.

On a board with flow = "manager" (tangentswarm #220) an untagged issue in Triage waits for the
board's manager bot, not for Michal: it is not reported. A human-review issue in Triage waits
for Michal and is reported.

The watchdog thread of swarm-promoted runs it at startup and then every EVERY s
(SWARM_SITTING_EVERY, default 3600).

    swarm-sitting            dry run: print the cards past the threshold and the report
    swarm-sitting --apply    send the report and remember the cards
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from . import board, boards, localcfg, tracking
from . import config as _config

WATCH_COLS = (board.NEEDS_INPUT, board.TRIAGE, board.DISCUSS, board.HUMAN_REVIEW)
HOURS = float(_config.get('sitting', 'hours', default=24))
EVERY = int(os.environ.get('SWARM_SITTING_EVERY', '3600'))
WAITING, ANSWERED = 'waiting', 'answered'
LEVEL = {WAITING: 0, ANSWERED: 1}
# The state value of a reported answer. A plain ANSWERED in the state is from before tangentswarm
# #1024, when an unmarked swarm note counted as an answer: only such a record can be wrong.
CHECKED = 'answered-checked'

_COMMENTS = "comments(last:30){nodes{author{login} body createdAt url}}"
ITEMS_Q = """query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c, query:"is:open"){pageInfo{hasNextPage endCursor} nodes{id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId updatedAt}}
  content{__typename
   ...on Issue{number title state url repository{nameWithOwner} labels(first:15){nodes{name}} %(c)s}
   ...on PullRequest{number title state url repository{nameWithOwner} %(c)s
    closingIssuesReferences(first:5){nodes{number repository{nameWithOwner} %(c)s}}}}}}}}}""" % {'c': _COMMENTS}


def ts(iso):
    """Epoch seconds of a GitHub ISO time, or None."""
    try:
        return datetime.fromisoformat((iso or '').replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def is_answer(c, since):
    """True when comment c is Michal's own comment made after the epoch time since: never a
    bot, a swarm comment or a worker status line (as advance.answered_on_pr)."""
    from .webhook import MICHAL, login, ours, worker_status
    t = ts(c.get('createdAt'))
    return (t is not None and t > since and login(c.get('author')) == MICHAL
            and not ours(c.get('body')) and not worker_status(c.get('body')))


def note_first(comments, since):
    """True when the first comment that the rule before tangentswarm #1024 took for Michal's
    answer is an unmarked swarm note: a plain ANSWERED record of this stay is then wrong."""
    from .webhook import MICHAL, login, old_note
    said = [c for c in comments if is_answer(c, since)
            or (login(c.get('author')) == MICHAL and old_note(c.get('body')) and (ts(c.get('createdAt')) or 0) > since)]
    first = min(said, key=lambda c: c.get('createdAt') or '', default=None)
    return first is not None and old_note(first.get('body'))


def recorded(value, c):
    """The level that the state value of card c stands for (-1: not reported)."""
    if value == CHECKED:
        return LEVEL[ANSWERED]
    if value == ANSWERED and note_first(c['comments'], c['since']):
        return LEVEL[WAITING]
    return LEVEL.get(value, -1)


def cards_from_board(gql, b, org=None):
    """[{board, repo, number, title, url, col, since, comments}] of the open issues and PRs of
    board b's repos in WATCH_COLS. since: when the card entered its column (epoch s).
    comments: the card's own comments, and for a PR also those of the issues it closes in
    its repo. A card with no Status time is skipped, and so is a card of a tracking-only board
    that is not opted in (tangentswarm #1017)."""
    out, cursor = [], None
    while True:
        d = gql(ITEMS_Q, org=org or b.owner, n=b.number, c=cursor)
        items = d['organization']['projectV2']['items']
        for it in items['nodes']:
            c = it.get('content') or {}
            repo = (c.get('repository') or {}).get('nameWithOwner')
            st = it.get('fieldValueByName') or {}
            col = board.column(st)
            if (c.get('__typename') not in ('Issue', 'PullRequest') or c.get('state') != 'OPEN'
                    or repo not in b.repos or col not in WATCH_COLS):
                continue
            if b.manager and col == board.TRIAGE and c.get('__typename') == 'Issue' \
                    and not boards.issue_tagged(c):
                continue  # tangentswarm #220: the board manager approves an untagged Triage issue, not Michal
            since = ts(st.get('updatedAt'))
            if since is None or tracking.read_alone(gql, b, repo, c['number']):  # tangentswarm #1017
                continue
            comments = list((c.get('comments') or {}).get('nodes') or [])
            for i in (c.get('closingIssuesReferences') or {}).get('nodes') or []:
                if (i.get('repository') or {}).get('nameWithOwner') == repo:
                    comments += (i.get('comments') or {}).get('nodes') or []
            out.append(dict(board=b.number, repo=repo, number=c['number'], title=c.get('title') or '',
                            url=c.get('url') or f"https://github.com/{repo}/issues/{c['number']}",
                            col=col, since=since, comments=comments))
        if not items['pageInfo']['hasNextPage']:
            return out
        cursor = items['pageInfo']['endCursor']


def stuck(cards, now, hours=None):
    """The cards past the threshold, each with level (WAITING or ANSWERED) and answer (the
    first answer comment from Michal, or None). Missed answers first, then the oldest."""
    limit = (HOURS if hours is None else hours) * 3600
    out = []
    for c in cards:
        if now - c['since'] < limit:
            continue
        ans = sorted((x for x in c['comments'] if is_answer(x, c['since'])), key=lambda x: x.get('createdAt') or '')
        out.append(dict(c, answer=ans[0] if ans else None, level=ANSWERED if ans else WAITING))
    return sorted(out, key=lambda c: (-LEVEL[c['level']], c['since'], c['repo'], c['number']))


def key(c):
    """One key per stay: the card, its column and the time it entered the column. A move and
    a new stay give a new key."""
    return f"{c['board']}:{c['repo']}#{c['number']}:{c['col']}:{int(c['since'])}"


def age(seconds):
    h = int(seconds // 3600)
    return f"{h // 24}d {h % 24}h" if h >= 24 else f"{h}h"


def line(c, now):
    from . import alerts
    where = f"{c['repo']}#{c['number']} {c['title']}".strip()
    head = f"- {where}: in {c['col']} for {age(now - c['since'])}."
    if c['level'] == ANSWERED:
        a = c['answer']
        when = alerts.et_stamp(ts(a.get('createdAt')) or now, '%Y-%m-%d %I:%M %p ET')
        head += f" {localcfg.HUMAN} answered on {when}; the swarm missed his answer. {a.get('url') or ''}".rstrip()
    return f"{head} {c['url']}"


def text(new, now, hours=None):
    """The one combined report of a run."""
    h = HOURS if hours is None else hours
    missed = sum(1 for c in new if c['level'] == ANSWERED)
    top = f"{len(new)} card(s) sit in Needs Input, Triage, Discuss or Human Review longer than {h:g} h"
    top += f"; {missed} with an answer from {localcfg.HUMAN} that the swarm missed" if missed else ''
    return '\n'.join([top + ' (tangentswarm #182):'] + [line(c, now) for c in new])


def state_path():
    from . import alerts
    return Path(alerts.STATE).with_name('sitting.json')  # read at call time: tests move STATE


@contextlib.contextmanager
def _locked(path):
    """The state, under an interprocess lock: the watchdog and swarm-sitting --apply never
    both report a card."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                d = json.loads(path.read_text())
            except (OSError, ValueError):
                d = {}
            if not isinstance(d.get('reported'), dict):
                d['reported'] = {}
            yield d
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _save(path, d):
    tmp = path.with_name(f'.{path.name}.{os.getpid()}')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


def deliver(body, k, now, kind='sitting'):
    """Send the report: a POST to the stall webhook, or with no URL there a swarmbot wake
    (stall.wake_now). Both wait for the answer, so delivered is True only after a 2xx.
    kind: the payload kind and the events DB row kind ('auto-review-sitting' for
    tangentswarm.autosit). Returns (delivered, note)."""
    from . import alerts, stall
    if stall._url_set():
        from . import webhook
        payload = {'source': 'swarm', 'kind': kind, 'text': body, 'at': alerts.et_stamp(now)}
        ok = webhook.post_wake(payload, url_file=stall.STALL_URL_FILE, key_file=stall.STALL_KEY_FILE,
                               background=False)
        if ok is False:
            alerts.record(f'{kind}-failed', body, key=k, now=now)
            return False, 'the POST to the stall webhook failed; the next run tries again'
        alerts.record(kind, body, key=k, now=now)
        return True, 'sent to the stall webhook'
    if not stall.wake_now(body, f"{kind}:{k}", kind=kind, now=now):  # Codex on PR #194
        return False, (f'no stall webhook ({stall.STALL_URL_FILE}) and the swarmbot wake POST failed; '
                       'the next run tries again')
    return True, f'no stall webhook ({stall.STALL_URL_FILE}): swarmbot woken'


def report(found, read, now, apply=False, send=None, path=None, hours=None):
    """found: stuck() of the boards in read (the board numbers whose read worked). Sends one
    report of the new cards and remembers them. Returns the lines to log."""
    path = path or state_path()
    with _locked(path) as d:
        old = d['reported']
        new = [c for c in found if LEVEL[c['level']] > recorded(old.get(key(c)), c)]
        if not new:
            lines = [f"{len(found)} card(s) past {HOURS if hours is None else hours:g} h, nothing new"]
        else:
            body = text(new, now, hours)
            lines = body.splitlines()
            if not apply:
                return lines + ['dry run: not sent']
            k = hashlib.sha1('\n'.join(sorted(f"{key(c)}={c['level']}" for c in new)).encode()).hexdigest()[:12]
            ok, note = (send or deliver)(body, k, now)
            lines.append(note)
            if not ok:
                return lines
        if not apply:
            return lines
        cur = {key(c): c for c in found}
        # forget the cards that left (only on the boards read), keep the rest, mark the new
        keep = {k: v for k, v in old.items() if k in cur or int(k.split(':', 1)[0]) not in read}
        for k, c in cur.items():
            # Only a wrong record from before #1024 goes down. The cards were read before the lock,
            # so a card read as waiting may be older than an answer that another run reported.
            if keep.get(k) == ANSWERED and recorded(ANSWERED, c) == LEVEL[WAITING]:
                keep[k] = WAITING
        keep.update({key(c): CHECKED if c['level'] == ANSWERED else c['level'] for c in new})
        if keep != old:
            d['reported'] = keep
            _save(path, d)
        return lines


def gather(gql, failed=None):
    """(cards of every board in WATCH_COLS, the board numbers read). A board whose read fails
    goes in failed ({board: error}) and keeps its keys."""
    cards, read = [], set()
    for b in board.BOARDS:
        try:
            cards += cards_from_board(gql, b)
            read.add(b.number)
        except Exception as e:
            if failed is None:
                raise
            failed[b.number] = f"{type(e).__name__}: {str(e)[:200]}"
    # tangentswarm #594: a project with two parts is read only when both reads worked: the keys
    # go by the project number, and a part that was not read must keep its keys
    return cards, read - set(failed)


def run(gql, now, apply=False, send=None, hours=None):
    """One run: read, find, report. Returns the lines to log."""
    failed = {}
    cards, read = gather(gql, failed)
    lines = [f"Project {b} not read: {err}" for b, err in sorted(failed.items())]
    return lines + report(stuck(cards, now, hours), read, now, apply=apply, send=send, hours=hours)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-sitting', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--apply', action='store_true', help='send the report and remember the cards')
    a = ap.parse_args(argv)
    from .advance import hr_gate
    for ln in run(hr_gate()['gql'], time.time(), apply=a.apply):
        print(ln)
    return 0


if __name__ == '__main__':
    sys.exit(main())
