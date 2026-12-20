#!/usr/bin/env python3
"""The Merge Queue modal of the status page (tangentswarm #781): read the Staging place and its
ordered queue, set the manual order, ask for a Cancel. No GitHub call.

    merge_queue.py read
    merge_queue.py order  <owner/repo> <n,n,...> <by>
    merge_queue.py cancel <owner/repo> <pr> <head> <by>

It prints one JSON object. ok false carries an error and a status (the HTTP status that the
Node server answers with: 400 a bad request, 404 no such place, 409 the queue changed).

read: {ok, places: [one per Staging place]}. Today the swarm runs one place, for the repo of
the Staging board (tangentswarm.advance.REPO); the list keeps room for more. Each place:
  board, owner, name (the board's display name), repo, queue_col (Merge Queue or Auto Review),
  current: the PR in Staging {pr, head, step, started, changed, note, title, tests} or null.
           started is the time the PR entered the place (the total time in Staging);
           changed is the time of its last step change. tests (#799) is
           mergequeue.tests_view: {on: 'github'}, {on: 'none'} or {on: 'local', status,
           error, suites, summary, reused}, with one entry per suite of the local run (suiteprogress),
  waiting: the PRs that wait, in merge order {pr, head, since, canceled, fast_track, title,
           manual (in the manual order)},
  manual: the manual order is set, cancel: the open Cancel request or null.
The titles and labels come from the kept board snapshot (tangentswarm.boardcache), not from
GitHub; a PR that is not in it has no title.

order and cancel write tangentswarm.queueorder (its own lock; atomic writes). Both check the
request against the place record as it is now (AGENTS.md class 1): an order may name only PRs
that wait; a Cancel must name the PR in Staging and its head. A Cancel then asks for a cascade
pass (advance.flag_rerun and queue_cascade), so the place acts on it soon; the place reads it
again before it acts.
"""
import json
import sys

import webconfig  # noqa: F401  (puts the tangentswarm checkout on sys.path)


class Refused(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _cards(repo):
    """{number: PR node} of repo from the kept board snapshot (no GitHub read). Each entry of
    the snapshot's prs is a project item ({id, fieldValueByName, content}); the PR is its
    content (boardcache.fetch). A bare PR node is read as it is."""
    from tangentswarm import boardcache
    snap = boardcache._load(boardcache.PATH) or {}
    out = {}
    for it in snap.get('prs') or []:
        if not isinstance(it, dict):
            continue
        p = it.get('content') if 'content' in it else it
        if not isinstance(p, dict) or not isinstance(p.get('number'), int):
            continue
        if ((p.get('repository') or {}).get('nameWithOwner') or repo) == repo:
            out[p['number']] = p
    return out


def _labels(node):
    names = [x.get('name') for x in ((node or {}).get('labels') or {}).get('nodes') or [] if isinstance(x, dict)]
    for i in ((node or {}).get('closingIssuesReferences') or {}).get('nodes') or []:
        names += [x.get('name') for x in ((i or {}).get('labels') or {}).get('nodes') or [] if isinstance(x, dict)]
    return [n for n in names if n]


def _tests(repo, cur):
    """tangentswarm #799: the tests of the PR in the place (mergequeue.tests_view), from the
    local run record of its head. A record that cannot be read counts as none."""
    from tangentswarm import localtests, mergequeue
    head = cur.get('head') or ''
    run = None
    if localtests.HEAD_RE.match(head):
        try:
            run = localtests.read_state(repo, head)
        except (OSError, ValueError):
            run = None
    return mergequeue.tests_view(cur, run)


def place_repos():
    """[(board, repo)] of each Staging place the swarm runs."""
    from tangentswarm import board
    from tangentswarm.advance import REPO
    return [(board.for_repo(REPO) or board.DEFAULT, REPO)]


def board_name(b):
    from tangentswarm import board
    return ' + '.join(dict.fromkeys(x.name for x in board.parts(b)))


def read_place(b, repo):
    from tangentswarm import board, queueorder, stagingplace
    d = stagingplace.load()
    cards = _cards(repo)
    q = queueorder.state(repo)
    order = q['order']
    cur = d.get('current') if isinstance(d.get('current'), dict) else None
    out_cur = None
    if cur and cur.get('pr'):
        node = cards.get(cur['pr']) or {}
        out_cur = {k: cur.get(k) for k in ('pr', 'head', 'step', 'started', 'changed', 'note')}
        out_cur['title'] = node.get('title') or ''
        out_cur['tests'] = _tests(repo, cur)
    waiting = []
    for k, rec in (d.get('waiting') or {}).items():
        try:
            n = int(k)
        except ValueError:
            continue
        rec = rec if isinstance(rec, dict) else {}
        node = cards.get(n) or {}
        labels = _labels(node)
        waiting.append({'pr': n, 'head': rec.get('head'), 'since': rec.get('since'),
                        'canceled': rec.get('canceled'), 'fast_track': board.is_fast_track(labels),
                        'human_review': stagingplace.LABEL in labels,
                        'title': node.get('title') or '', 'manual': n in order})
    # the merge order of the place (stagingplace.queue_key), with the fast-track mark of the
    # snapshot's labels: what the place will take next, first
    recs = {str(w['pr']): {'since': w['since']} for w in waiting}
    waiting.sort(key=lambda w: stagingplace.queue_key({'number': w['pr'], 'ft': w['fast_track']}, recs, None, order))
    return {'board': b.number, 'owner': b.owner, 'name': board_name(b), 'repo': repo,
            'queue_col': b.queue_col, 'current': out_cur, 'waiting': waiting,
            'manual': bool(order), 'cancel': q['cancel']}


def read():
    return {'ok': True, 'places': [read_place(b, r) for b, r in place_repos()]}


def _place_of(repo):
    for b, r in place_repos():
        if r == repo:
            return b
    raise Refused(404, f'no Staging place runs for {repo}')


def order(repo, numbers, by):
    from tangentswarm import queueorder, stagingplace
    _place_of(repo)
    try:
        want = queueorder.clean_order([int(x) for x in numbers.split(',') if x.strip()])
    except ValueError as e:
        raise Refused(400, str(e)) from None
    waits = {int(k) for k in (stagingplace.load().get('waiting') or {}) if str(k).isdigit()}
    stale = [n for n in want if n not in waits]
    if stale:
        raise Refused(409, 'the queue changed: ' + ', '.join(f'#{n}' for n in stale)
                      + ' do(es) not wait any more; reload and try again')
    stored = queueorder.set_order(repo, want, by=by)
    return {'ok': True, 'repo': repo, 'order': stored}


def cancel(repo, pr, head, by):
    from tangentswarm import queueorder, stagingplace
    _place_of(repo)
    try:
        n = int(pr)
    except ValueError:
        raise Refused(400, f'not a PR number: {pr!r}') from None
    cur = stagingplace.load().get('current') or {}
    if cur.get('pr') != n or cur.get('head') != head:
        raise Refused(409, f'#{n} does not hold the Staging place on {head[:8]} any more; reload')
    try:
        req = queueorder.request_cancel(repo, n, head, by=by)
    except ValueError as e:
        raise Refused(400, str(e)) from None
    from tangentswarm import advance
    try:
        advance.flag_rerun(by=f'merge-queue cancel #{n}')
        queued = advance.queue_cascade()
    except OSError as e:
        queued = f'NOT queued ({e})'
    return {'ok': True, 'repo': repo, 'cancel': req, 'cascade': queued}


def main(argv):
    try:
        if argv[:1] == ['read'] and len(argv) == 1:
            out = read()
        elif argv[:1] == ['order'] and len(argv) == 4:
            out = order(argv[1], argv[2], argv[3])
        elif argv[:1] == ['cancel'] and len(argv) == 5:
            out = cancel(argv[1], argv[2], argv[3], argv[4])
        else:
            raise Refused(400, 'usage: merge_queue.py read | order REPO N,N BY | cancel REPO PR HEAD BY')
    except Refused as e:
        out = {'ok': False, 'status': e.status, 'error': str(e)}
    except Exception as e:  # the answer never carries a traceback
        out = {'ok': False, 'status': 500, 'error': f'{type(e).__name__}: {str(e)[:300]}'}
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
