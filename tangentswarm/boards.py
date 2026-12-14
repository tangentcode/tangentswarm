"""Read any project board's open PR cards (tangentswarm #45: Project 6 runs the same flow).

The Project 4 readers (boardcache, promoted.read_board) keep their own snapshot; this light
reader serves the other boards: one paginated GraphQL read of the board's items, keeping
the OPEN pull requests of the board's repos.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import board

STATUS_FIELD = 'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}'
PR_FIELDS = """number state isDraft headRefName headRefOid mergeable
   repository{nameWithOwner} milestone{title dueOn} labels(first:15){pageInfo{hasNextPage} nodes{name}}
   closingIssuesReferences(first:5){pageInfo{hasNextPage} nodes{number repository{nameWithOwner} milestone{title dueOn}
    labels(first:10){pageInfo{hasNextPage} nodes{name}}}}"""
ITEM_FIELDS = """id
  %s
  content{__typename ...on PullRequest{%s}}""" % (STATUS_FIELD, PR_FIELDS)
# tangentswarm #536: the server filters the items. A board holds every card it ever had (Project 6:
# 894 items, 9 pages) and a reader keeps only the open ones (9 PRs, 27 issues: 1 page). Without
# the filter one open_prs read cost 9 pages of 7 points; boards.ITEMS_Q was 4410 of the 6234
# points of one hour. Each reader still checks the state itself: the filter only cuts pages.
OPEN_PRS, OPEN_ISSUES, OPEN_ITEMS = 'is:pr is:open', 'is:issue is:open', 'is:open'
PAGE = 50  # items a page: the points of a page grow with it (labels and closing issues of each item)

ITEMS_Q = (("""query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:%d, after:$c, query:"%s"){pageInfo{hasNextPage endCursor} nodes{""" % (PAGE, OPEN_PRS)) + ITEM_FIELDS + "}}}}}")
# tangentswarm #332: one card, read again right before its move (about 1 point, not a board read)
ITEM_Q = "query($id:ID!){node(id:$id){...on ProjectV2Item{" + ITEM_FIELDS + "}}}"


# tangentswarm #544: one issue or PR's card, found from the project. GitHub leaves a card out of
# the content's own projectItems when the repo's owner is not the board's (tangentstorm/b4 on
# the tangentcode Project 8: the PR is on the board, its projectItems is empty). The server
# filters the items by repo (about 1 point a page); the reader checks repo and number itself.
CONTENT_PAGE = 100
CONTENT_ITEMS_Q = ("""query($id:ID!,$search:String!,$c:String){node(id:$id){...on ProjectV2{
 items(first:%d, after:$c, query:$search){pageInfo{hasNextPage endCursor} nodes{id isArchived
  %s
  content{__typename ...on Issue{number repository{nameWithOwner}}
   ...on PullRequest{number repository{nameWithOwner}}}}}}}}""" % (CONTENT_PAGE, STATUS_FIELD))


def cross_owner(b, repo):
    """True when repo's owner is not board b's owner: the content's projectItems can leave
    b's card out then (tangentswarm #544)."""
    return bool(b and b.owner) and str(repo).split('/', 1)[0].lower() != str(b.owner).lower()


def content_item(gql, b, repo, n):
    """(item id, column) of issue or PR n of repo on board b, read now from the project's own
    items, every page. (None, None) when b has no card of it (an archived card is no card).
    The column is None for a card with no Status."""
    if not (b and b.id):
        return None, None
    cursor = None
    while True:
        d = gql(CONTENT_ITEMS_Q, id=b.id, search=f"repo:{repo}", c=cursor)
        items = (((d or {}).get('node') or {}).get('items') or {})
        for it in items.get('nodes') or []:
            c = (it or {}).get('content') or {}
            if c.get('number') == int(n) and \
                    ((c.get('repository') or {}).get('nameWithOwner') or '').lower() == repo.lower():
                if it.get('isArchived'):
                    return None, None
                return it['id'], board.column(it.get('fieldValueByName'))
        page = items.get('pageInfo') or {}
        if not page.get('hasNextPage') or not page.get('endCursor'):
            return None, None
        cursor = page['endCursor']


def _card(it, b):
    """(column key, card dict) of board item it, or None when it is not an open PR of b's repos."""
    c = (it or {}).get('content') or {}
    repo = (c.get('repository') or {}).get('nameWithOwner')
    if c.get('__typename') != 'PullRequest' or c.get('state') != 'OPEN' or repo not in b.repos:
        return None
    cl = [i for i in (c.get('closingIssuesReferences') or {}).get('nodes') or []
          if (i.get('repository') or {}).get('nameWithOwner') == repo]
    due, ms = board.soonest_due([c.get('milestone') or {}] + [i.get('milestone') or {} for i in cl])
    names = [l['name'] for x in [c] + cl for l in (x.get('labels') or {}).get('nodes') or []]
    return board.column(it.get('fieldValueByName')), dict(
        number=c['number'], repo=repo, head=c['headRefOid'], branch=c.get('headRefName'), item=it['id'], draft=c['isDraft'],
        mergeable=c.get('mergeable'), closes=[i['number'] for i in cl], due=due, milestone=ms,
        labels=names, ft=board.is_fast_track(names),  # this repo's own labels (Codex on PR #47)
        **route_fields(c))  # tangentswarm #242: the route sees every closing issue, in any repo


def item_card(gql, b, item):
    """(column key, card dict) of the one board item item, read now; (None, None) when it is
    gone or not an open PR of b's repos (tangentswarm #332: the board pass reads the board once,
    and each move re-reads only its own card)."""
    got = _card((gql(ITEM_Q, id=item) or {}).get('node'), b)
    return got or (None, None)


def item_cards(gql, b, items):
    """tangentswarm #568: {item id: (column key, card dict)} of the board items `items`, read
    now with ONE query (an alias for each item), not one query for each card. An item that is
    gone or is not an open PR of b's repos is (None, None). When the one query fails (not on a
    rate limit) or is not answered whole, each card is read alone (item_card)."""
    items = list(dict.fromkeys(i for i in items if i))
    if not items:
        return {}
    got = None
    if len(items) > 1:
        from . import gqlmeter
        vars_ = ','.join(f'$i{k}:ID!' for k in range(len(items)))
        parts = ' '.join(f'c{k}: node(id:$i{k}){{...on ProjectV2Item{{{ITEM_FIELDS}}}}}' for k in range(len(items)))
        try:
            got = gql(f'query({vars_}){{{parts}}}', **{f'i{k}': item for k, item in enumerate(items)})
        except Exception as e:
            if gqlmeter.limited(e):
                raise
            got = None
        if not isinstance(got, dict) or any(f'c{k}' not in got for k in range(len(items))):
            got = None
    if got is None:
        return {item: item_card(gql, b, item) for item in items}
    return {item: _card(got.get(f'c{k}'), b) or (None, None) for k, item in enumerate(items)}


# tangentswarm #558: one PR's card, found from the PR itself (about 1 point). The --minbot N
# event read the whole board to find one card; with five boards that was most of the quota.
PR_ITEMS = 20  # project items of one PR in the read: a PR is on one or two boards
PR_ITEM_Q = ("""query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 %s
 projectItems(first:%d){pageInfo{hasNextPage} nodes{id isArchived project{id} %s}}}}}"""
             % (PR_FIELDS, PR_ITEMS, STATUS_FIELD))


def pr_item(gql, b, repo, n):
    """(column key, card dict) of PR n of repo on board b, read now from the PR's own project
    items: no board read. (None, None) when the PR is gone, is not open, or has no card on b
    (an archived card is no card). When the PR has more project items than one page and b's
    is not among them, the board is read (a fresh read, kept as the snapshot)."""
    owner, name = repo.split('/', 1)
    pr = ((gql(PR_ITEM_Q, owner=owner, name=name, n=int(n)) or {}).get('repository') or {}).get('pullRequest')
    if not pr:
        return None, None
    items = pr.get('projectItems') or {}
    for it in items.get('nodes') or []:
        if it and ((it.get('project') or {}).get('id')) == b.id:
            if it.get('isArchived'):
                return None, None
            got = _card({'id': it['id'], 'fieldValueByName': it.get('fieldValueByName'),
                         'content': dict(pr, __typename='PullRequest')}, b)
            return got or (None, None)
    if _cut(items):
        return next(((col, p) for col, rows in snapshot(gql, b, max_age=0).items() for p in rows
                     if p['number'] == int(n) and p['repo'] == repo), (None, None))
    return None, None


def open_prs(gql, b, org=None):
    """{column key: [{number, repo, head, branch, item, draft, mergeable, closes, due, milestone}]} of
    the OPEN pull requests of board b's repos."""
    cols, cursor = {}, None
    while True:
        d = gql(ITEMS_Q, org=org or b.owner, n=b.number, c=cursor)
        items = d['organization']['projectV2']['items']
        for it in items['nodes']:
            got = _card(it, b)
            if got:
                cols.setdefault(got[0], []).append(got[1])
        if not items['pageInfo']['hasNextPage']:
            return cols
        cursor = items['pageInfo']['endCursor']


# -- the shared snapshot of a board (tangentswarm #558) --------------------------------------
#
# Each open_prs call was one board read: every --minbot N event, every board pass, every sanity
# check, in every process. With five boards the reads used the whole GraphQL quota of the
# minbot App (5000 points an hour; the swarm stopped for 40 minutes on 2026-12-13).
#
# snapshot() keeps the answer of open_prs in one file for each board (SNAP_DIR), shared by
# swarm-advance, swarm-promoted and the webhook. A reader takes the file while it is younger
# than SNAP_TTL seconds. invalidate() makes the next reader read the board again: the webhook
# calls it for each projects_v2_item, pull_request and issues delivery of the board
# (note_event), and board.move_card calls it after each move of the swarm. So the file is
# current when the events arrive, and SNAP_TTL only bounds the age when one is lost.
#
# The snapshot gives the LIST of cards. A mover still reads its own card again right before it
# acts (item_card, pr_item: about 1 point), so a stale file never moves a card.
#
#   AGENTS.md class 2  one flock (a .lock file beside the snapshot) across each read-change-write;
#                      the write is a temp file and a rename.
#   AGENTS.md class 4  the file name holds the project owner and number.
#   AGENTS.md class 5  the file holds a generation. invalidate() adds one. A reader that began
#                      its board read before an invalidate does not store its (old) answer.

SNAP_DIR = Path(os.environ.get('SWARM_BOARDS_SNAPSHOT_DIR', str(Path.home() / '.cache' / 'swarm-boards')))
SNAP_TTL = float(os.environ.get('SWARM_BOARDS_TTL', '300'))  # s; 0: no snapshot, every call reads the board


def snap_path(b, org=None):
    """The snapshot file of board b: its name holds the owner and the number, so two owners'
    projects with one number never share a file."""
    owner = re.sub(r'[^A-Za-z0-9_.-]', '_', str(org or b.owner))
    return SNAP_DIR / f'{owner}-{int(b.number)}.json'


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{path}.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _read_snap(path):
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_snap(path, d):
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def _pack(cols):
    """cols ({column key: [card]}) as a JSON list of [key, cards] pairs. A JSON object would
    turn the key None (an open PR with no Status) into the string 'null' (Codex on PR #560)."""
    return [[col, rows] for col, rows in cols.items()]


def _unpack(pairs):
    """The cols dict of a _pack list, with each key as it was (None stays None); None when
    pairs is not such a list (no kept answer, or a file of another form)."""
    if not isinstance(pairs, list):
        return None
    out = {}
    for pair in pairs:
        if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], list)
                and (pair[0] is None or isinstance(pair[0], str))):
            return None
        out[pair[0]] = pair[1]
    return out


def _gen(d):
    return d.get('gen') if isinstance(d.get('gen'), int) else 0


def snapshot(gql, b, org=None, max_age=None, now=time.time):
    """open_prs(gql, b) from the shared snapshot of board b: the kept answer while it is
    younger than max_age seconds (default SNAP_TTL) and no invalidate() came after it; else
    one board read, which is kept for the next reader. max_age=0 always reads the board. Use
    it for the list of cards; read a card again (item_card) right before a move.

    A failed board read raises and keeps nothing. A snapshot file that cannot be read or
    written is never an error: the call then reads the board, as before tangentswarm #558."""
    ttl = SNAP_TTL if max_age is None else max_age
    # tangentswarm #594: the file is one per project (owner and number), and a project can have
    # two parts with two repo lists (Project 4: the staging board and its flow part). The file
    # holds the cards of every part's repos; each reader gets the cards of its own part.
    whole = _whole(b)
    read = (lambda: open_prs(gql, whole, org)) if org else (lambda: open_prs(gql, whole))
    if SNAP_TTL <= 0:
        return _own(read(), b)
    path = snap_path(b, org)
    d = _read_snap(path)
    at, kept = d.get('at'), _unpack(d.get('cols'))
    if ttl > 0 and isinstance(at, (int, float)) and kept is not None and 0 <= now() - at < ttl \
            and (d.get('repos') == sorted(whole.repos) or (whole is b and d.get('repos') is None)):
        return _own(kept, b)
    gen, t0 = _gen(d), now()
    packed = json.loads(json.dumps(_pack(read())))
    cols = _unpack(packed)  # the same keys and types as a kept answer
    try:
        with _locked(path):
            cur = _read_snap(path)
            newer = isinstance(cur.get('at'), (int, float)) and cur['at'] > t0
            if _gen(cur) == gen and not newer:  # no event came during the read; no later read is kept
                _write_snap(path, {'gen': gen, 'at': t0, 'cols': packed, 'repos': sorted(whole.repos)})
    except OSError:
        pass
    return _own(cols, b)


class _Whole:
    """Board b with the repos of every part of its project (tangentswarm #594), for the read."""

    def __init__(self, b, repos):
        self.owner, self.number, self.repos = b.owner, b.number, tuple(repos)


def _whole(b):
    repos = board.project_repos(b)
    return b if set(repos) == set(b.repos) else _Whole(b, repos)


def _own(cols, b):
    """The cards of board b's own repos in cols. The file's repo list is checked by the reader
    (a config that got a repo since the file was written reads the board again)."""
    if all(p.get('repo') in b.repos for rows in cols.values() for p in rows):
        return cols
    out = {}
    for col, rows in cols.items():
        mine = [p for p in rows if p.get('repo') in b.repos]
        if mine:
            out[col] = mine
    return out


def invalidate(b, org=None):
    """The next snapshot() of board b reads the board again: an event or a move changed it. A
    board read that runs now does not keep its answer (the generation). Returns True when the
    file was marked; False when it could not be written (the snapshot is then at most SNAP_TTL
    s old, and the caller's own work goes on)."""
    if b is None:
        return False
    path = snap_path(b, org)
    try:
        with _locked(path):
            _write_snap(path, {'gen': _gen(_read_snap(path)) + 1, 'at': None, 'cols': None})
        return True
    except OSError:
        return False


SNAP_EVENTS = ('pull_request', 'issues')  # a head, a label, a draft state, a milestone, a close: card data


def event_boards(event, p):
    """The boards whose snapshot delivery (event, p) makes old: the board of a
    projects_v2_item (by its project node id), and the board of the repo of a pull_request or
    issues delivery."""
    if event == 'projects_v2_item':  # one file a project: its first part names it (tangentswarm #594)
        b = board.for_project((p.get('projects_v2_item') or {}).get('project_node_id'))
    elif event in SNAP_EVENTS:
        b = board.for_repo((p.get('repository') or {}).get('full_name') or '')
    else:
        b = None
    return [b] if b is not None else []


def note_event(event, p):
    """The webhook's arrival step: invalidate the snapshot of each board the delivery touches.
    Returns the boards that were marked. Never raises."""
    return [b for b in event_boards(event, p) if invalidate(b)]


# -- the review route (tangentswarm #242) ----------------------------------------------------
#
# The ONE place that decides "is this PR human-review?" from GitHub data. The rule itself is
# board.after_staging (tangentswarm #210: the label on the PR or on an issue it closes). This
# part makes sure the rule sees ALL of that data: the PR's labels and the labels of EVERY issue
# it closes, in any repo (not only the PR's own repo), with no page cap. A card builder folds
# what its read saw (route_fields); when a connection of that read was cut (more closing issues
# or labels than one page) or cannot be trusted, review_route reads the PR again, every page.
# Every fill, promotion, merge-route and Final Review path calls review_route or card_route;
# tests/test_review_route_matrix.py fails when other code reads the label itself.

ROUTE_PAGE = 50
ROUTE_Q = """query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){pullRequest(number:$n){
 labels(first:100){pageInfo{hasNextPage endCursor} nodes{name}}
 closingIssuesReferences(first:%d, after:$c){pageInfo{hasNextPage endCursor} nodes{number repository{nameWithOwner}
  labels(first:100){pageInfo{hasNextPage endCursor} nodes{name}}}}}}}""" % ROUTE_PAGE
LABELS_Q = """query($o:String!,$r:String!,$n:Int!,$c:String){repository(owner:$o,name:$r){issueOrPullRequest(number:$n){
 ...on Issue{labels(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{name}}}
 ...on PullRequest{labels(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{name}}}}}}"""


def _cut(conn):
    """True when a GraphQL connection has more pages than this read holds."""
    return bool(((conn or {}).get('pageInfo') or {}).get('hasNextPage'))


def _label_names(node):
    return [l.get('name') for l in ((node or {}).get('labels') or {}).get('nodes') or [] if l and l.get('name')]


def route_fields(c, trust_cross_repo=True):
    """{review_labels, route_complete} of a PR node c (GraphQL: labels, closingIssuesReferences
    with each issue's labels). review_labels: the PR's labels plus the labels of every issue it
    closes, in ANY repo. route_complete: False when one of those connections was cut (a next
    page), so review_route must read the PR again. trust_cross_repo=False (a cache that events
    keep current only for its own repo's issues) also marks a PR with a closing issue in another
    repo as not complete."""
    refs = c.get('closingIssuesReferences') or {}
    nodes = [i for i in refs.get('nodes') or [] if i]
    repo = (c.get('repository') or {}).get('nameWithOwner')
    names = _label_names(c) + [l for i in nodes for l in _label_names(i)]
    complete = not (_cut(c.get('labels')) or _cut(refs) or any(_cut(i.get('labels')) for i in nodes))
    if not trust_cross_repo and repo:
        complete = complete and all((i.get('repository') or {}).get('nameWithOwner', repo) == repo for i in nodes)
    return {'review_labels': names, 'route_complete': complete}


def _all_labels(gql, repo, n, conn):
    """Every label name of issue or PR n in repo: conn (the first page, already read), then
    the next pages."""
    names = _label_names({'labels': conn})
    owner, name = repo.split('/', 1)
    while _cut(conn):
        got = (gql(LABELS_Q, o=owner, r=name, n=int(n), c=conn['pageInfo'].get('endCursor')) or {})
        conn = ((got.get('repository') or {}).get('issueOrPullRequest') or {}).get('labels') or {}
        names += _label_names({'labels': conn})
    return names


def read_review_labels(gql, repo, n):
    """Every label that routes PR n of repo, read now: the PR's own labels and the labels of
    every issue it closes, in any repo, every page of each. Raises when a read fails, so the
    caller leaves the card where it is and the next pass tries again."""
    return [l for _r, _n, names in route_items(gql, repo, n) for l in names]


def route_items(gql, repo, n):
    """(repo, number, label names) of PR n of repo and of every issue it closes, in any repo,
    every page of each, read now. Raises when a read fails."""
    owner, name = repo.split('/', 1)
    out, cursor, first = [], None, True
    while True:
        pr = ((gql(ROUTE_Q, o=owner, r=name, n=int(n), c=cursor) or {}).get('repository') or {}).get('pullRequest')
        if pr is None:
            raise LookupError(f"{repo}#{n}: no pull request to read its review route")
        if first:
            out.append((repo, int(n), _all_labels(gql, repo, n, pr.get('labels'))))
            first = False
        refs = pr.get('closingIssuesReferences') or {}
        for i in refs.get('nodes') or []:
            if i:
                irepo = (i.get('repository') or {}).get('nameWithOwner') or repo
                out.append((irepo, int(i['number']), _all_labels(gql, irepo, i['number'], i.get('labels'))))
        if not _cut(refs):
            return out
        cursor = refs['pageInfo'].get('endCursor')


LABELED_Q = """query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){issueOrPullRequest(number:$n){
 ...on Issue{timelineItems(itemTypes:[LABELED_EVENT], last:50){nodes{...on LabeledEvent{createdAt label{name}}}}}
 ...on PullRequest{timelineItems(itemTypes:[LABELED_EVENT], last:50){nodes{...on LabeledEvent{createdAt label{name}}}}}}}}"""


def labeled_after(gql, repo, n, since):
    """True when the human-review label was added to issue or PR n of repo after the ISO time
    since (a person put it back after the approval). A failed read raises."""
    owner, name = repo.split('/', 1)
    node = ((gql(LABELED_Q, o=owner, r=name, n=int(n)) or {}).get('repository') or {}).get('issueOrPullRequest') or {}
    return any(board.item_human_review({'labels': [((e or {}).get('label') or {}).get('name')]})
               and ((e or {}).get('createdAt') or '') > since
               for e in (node.get('timelineItems') or {}).get('nodes') or [])


def drop_review_label(gql, sh, repo, n, since=None):
    """tangentswarm #472: PR n of repo was approved (a move from Human Review to Ready, by
    anyone, tangentswarm #487): remove the human-review label from the PR and from every issue it closes, in any
    repo, so a later head routes to Ready with no second Human Review stop. Reads the labels
    now, removes each one, then reads again: (removed, failed, kept, errors). removed, failed
    and kept are lists of "repo#n". Only an item whose label is gone on the read after the
    removal counts as removed. since (the ISO time of the move): an item whose label was
    added after it is kept (Codex on PR #473: a late approval never takes off a label he put
    back). errors: the removal error of each failed item, so the caller can raise a
    rate limit or a transient one for the replay (Codex on PR #473). A failed read raises."""
    tried, kept, errs = [], [], {}
    for irepo, i, names in route_items(gql, repo, n):
        if not board.item_human_review({'labels': names}):
            continue
        key = f'{irepo}#{i}'
        if since and labeled_after(gql, irepo, i, since):
            kept.append(key)
            continue
        try:
            sh(['gh', 'api', '-X', 'DELETE', f'repos/{irepo}/issues/{int(i)}/labels/{board.HUMAN_REVIEW_LABEL}'])
        except Exception as e:
            errs[key] = e  # a 404 (gone meanwhile) or a real failure: the read below decides
        tried.append(key)
    if not tried:
        return [], [], kept, []
    still = {f'{r}#{i}' for r, i, names in route_items(gql, repo, n) if board.item_human_review({'labels': names})}
    failed = [k for k in tried if k in still]
    return [k for k in tried if k not in still], failed, kept, [errs[k] for k in failed if k in errs]


def issue_tagged(node):
    """True when issue node (GraphQL: labels{nodes{name}}) has the human-review label: the
    Triage hold of tangentswarm #220 (board.triage_hold)."""
    return board.item_human_review({'labels': _label_names(node)})


def card_route(card):
    """The route (board.HUMAN_REVIEW or board.READY) of a card from what it already holds. Use
    review_route when a GraphQL client is at hand: it reads again when the card is not complete."""
    return board.after_staging(card)


def review_route(gql, card, repo=None):
    """tangentswarm #242: the route of PR card (board.HUMAN_REVIEW or board.READY): the
    human-review rule of board.after_staging over the PR's labels and the labels of EVERY issue
    it closes, in any repo, with no page cap. A card whose builder saw every page
    (route_complete) is routed from what it holds; else the PR is read again now. A card with
    no route_complete key (a hand-made card) is taken as complete."""
    if gql is None or card.get('route_complete', True):
        return card_route(card)
    repo = card.get('repo') or repo
    return board.after_staging({'labels': read_review_labels(gql, repo, card['number'])})
