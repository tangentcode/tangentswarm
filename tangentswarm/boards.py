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

from . import board, boardfold, tracking

STATUS_FIELD = 'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}'
PR_FIELDS = """number state isDraft headRefName headRefOid mergeable updatedAt
   repository{nameWithOwner} milestone{title dueOn} labels(first:15){pageInfo{hasNextPage} nodes{name}}
   closingIssuesReferences(first:5){pageInfo{hasNextPage} nodes{number updatedAt repository{nameWithOwner} milestone{title dueOn}
    labels(first:10){pageInfo{hasNextPage} nodes{name}}}}"""
ITEM_FIELDS = """id updatedAt isArchived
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
CONTENT_FIELDS = """pageInfo{hasNextPage endCursor} nodes{id isArchived
  %s
  content{__typename ...on Issue{number repository{nameWithOwner}}
   ...on PullRequest{number repository{nameWithOwner}}}}""" % STATUS_FIELD
CONTENT_ITEMS_Q = ("""query($id:ID!,$search:String!,$c:String){node(id:$id){...on ProjectV2{
 items(first:%d, after:$c, query:$search){%s}}}}""" % (CONTENT_PAGE, CONTENT_FIELDS))
CONTENT_REPOS = 10  # repos in one aliased query of content_maps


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


def content_maps(gql, pairs):
    """tangentswarm #1056: {(board id, repo in lower case): {n: (item id, column)}} of pairs
    [(board, repo)]: content_item for every card of a repo, from one lookup. The first pages of
    all repos are aliases of one query; the next pages are read one by one. (None, None): an
    archived card. A read that fails, or an answer that is not whole, raises."""
    want = list({(b.id, repo.lower()): repo for b, repo in pairs}.items())
    out = {}
    for i in range(0, len(want), CONTENT_REPOS):
        part = want[i:i + CONTENT_REPOS]
        q = ' '.join('r%d: node(id:%s){...on ProjectV2{items(first:%d, query:%s){%s}}}'
                     % (k, json.dumps(pid), CONTENT_PAGE, json.dumps(f'repo:{repo}'), CONTENT_FIELDS)
                     for k, ((pid, _), repo) in enumerate(part))
        d = gql(f'query{{{q}}}') or {}
        for k, ((pid, low), repo) in enumerate(part):
            items, found = (d.get(f'r{k}') or {}).get('items'), {}
            while True:
                if not isinstance(items, dict) or not isinstance(items.get('nodes'), list):
                    raise LookupError(f'{repo}: no answer for its cards in the board lookup')
                for it in items['nodes']:
                    c = (it or {}).get('content') or {}
                    if c.get('number') and ((c.get('repository') or {}).get('nameWithOwner') or '').lower() == low:
                        found.setdefault(c['number'], (None, None) if it.get('isArchived') else
                                         (it['id'], board.column(it.get('fieldValueByName'))))
                if not _cut(items) or not items['pageInfo'].get('endCursor'):
                    break
                d2 = gql(CONTENT_ITEMS_Q, id=pid, search=f'repo:{repo}', c=items['pageInfo']['endCursor'])
                items = ((d2 or {}).get('node') or {}).get('items')
            out[pid, low] = found
    return out


def _card(it, b):
    """(column key, card dict) of board item it, or None when it is not an open PR of b's repos.
    An archived item is no card: it is not on the board, but a read of the item still gives it."""
    if (it or {}).get('isArchived'):
        return None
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
        moved=(it.get('st') or {}).get('col') or it.get('updatedAt'),  # tangentswarm #1056: GitHub's time
        **route_fields(c))  # tangentswarm #242: the route sees every closing issue, in any repo


def item_card(gql, b, item):
    """(column key, card dict) of the one board item item, read now; (None, None) when it is
    gone or not an open PR of b's repos (tangentswarm #332: the board pass reads the board once,
    and each move re-reads only its own card)."""
    return _seen(_card((gql(ITEM_Q, id=item) or {}).get('node'), b), b, gql)


def _seen(got, b, gql):
    """got (a _card answer) for a caller that acts on it: (None, None) for no card, and for a PR of a
    tracking-only board that is not opted in (tangentswarm #1017): the swarm has no such card."""
    return (None, None) if not got or _alone(gql, b, got[1]) else got


def _alone(gql, b, p):
    """True when the swarm leaves PR card p of board b alone (tangentswarm #1017). A card whose labels
    were cut (route_complete False) is read again first (Codex on PR #1034). A failed read raises."""
    return tracking.seen_alone(gql, b, p['repo'], p['number'], p.get('review_labels'), p.get('route_complete'))


def item_cards(gql, b, items):
    """tangentswarm #568: {item id: (column key, card dict)} of the board items `items`, read
    now with ONE query (an alias for each item), not one query for each card. An item that is
    gone or is not an open PR of b's repos is (None, None). When the one query fails (not on a
    rate limit) or is not answered whole, each card is read alone (item_card)."""
    items = list(dict.fromkeys(i for i in items if i))
    if not items:
        return {}
    got = _aliased(gql, items, ITEM_FIELDS)
    if got is None:
        return {item: item_card(gql, b, item) for item in items}
    return {item: _seen(_card(got[item], b), b, gql) for item in items}


def _aliased(gql, items, fields):
    """{item id: its node or None} of the board items, read now with ONE query (an alias for
    each item). None when there is only one item, or when the query fails (not on a rate limit,
    which is raised) or is not answered whole: the caller reads each item alone."""
    got = None
    if len(items) > 1:
        from . import gqlmeter
        vars_ = ','.join(f'$i{k}:ID!' for k in range(len(items)))
        parts = ' '.join(f'c{k}: node(id:$i{k}){{...on ProjectV2Item{{{fields}}}}}' for k in range(len(items)))
        try:
            got = gql(f'query({vars_}){{{parts}}}', **{f'i{k}': item for k, item in enumerate(items)})
        except Exception as e:
            if gqlmeter.limited(e):
                raise
            got = None
        if not isinstance(got, dict) or any(f'c{k}' not in got for k in range(len(items))):
            got = None
    return None if got is None else {item: got[f'c{k}'] for k, item in enumerate(items)}


def item_nodes(gql, items, fields=None):
    """{item id: its node or None}: the board items read now, as the board read gives them
    (tangentswarm #902: the cards that an event named, in place of a board read)."""
    items = list(dict.fromkeys(items))
    fields = fields or ITEM_FIELDS
    got = _aliased(gql, items, fields)
    if got is None:
        q = "query($id:ID!){node(id:$id){...on ProjectV2Item{" + fields + "}}}"
        got = {item: (gql(q, id=item) or {}).get('node') for item in items}
    return got


# tangentswarm #558: one PR's card, found from the PR itself (about 1 point). The --minbot N
# event read the whole board to find one card; with five boards that was most of the quota.
PR_ITEMS = 20  # project items of one PR in the read: a PR is on one or two boards
PR_ITEM_Q = ("""query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 %s
 projectItems(first:%d){pageInfo{hasNextPage} nodes{id updatedAt isArchived project{id} %s}}}}}"""
             % (PR_FIELDS, PR_ITEMS, STATUS_FIELD))


def pr_item(gql, b, repo, n):
    """(column key, card dict) of PR n of repo on board b, read now from the PR's own project
    items: no board read. (None, None) when the PR is gone, is not open, or has no card on b
    (an archived card is no card). When the PR has more project items than one page and b's
    is not among them, the board is read (a fresh read, kept as the snapshot)."""
    node, cut = _pr_node(gql, b, repo, n)
    if cut:
        return next(((col, p) for col, rows in snapshot(gql, b, max_age=0).items() for p in rows
                     if p['number'] == int(n) and p['repo'] == repo), (None, None))
    return _seen(_card(node, b), b, gql)


def _pr_node(gql, b, repo, n):
    """(the board item node of PR n of repo on board b or None, True when b's item may be on a
    page that was not read)."""
    owner, name = repo.split('/', 1)
    pr = ((gql(PR_ITEM_Q, owner=owner, name=name, n=int(n)) or {}).get('repository') or {}).get('pullRequest')
    if not pr:
        return None, False
    items = pr.get('projectItems') or {}
    for it in items.get('nodes') or []:
        if it and ((it.get('project') or {}).get('id')) == b.id:
            if it.get('isArchived'):
                return None, False
            content = {k: v for k, v in pr.items() if k != 'projectItems'}
            return {'id': it['id'], 'updatedAt': it.get('updatedAt'), 'fieldValueByName': it.get('fieldValueByName'),
                    'content': dict(content, __typename='PullRequest')}, False
    return None, _cut(items)


class Cols(dict):
    """The answer of open_prs: {column key: [card]}. recs has the item node of each card, in
    board order ({item id: node}): the events are folded into it (tangentswarm #902)."""
    recs = None


def open_prs(gql, b, org=None):
    """{column key: [{number, repo, head, branch, item, draft, mergeable, closes, due, milestone}]} of
    the OPEN pull requests of board b's repos."""
    recs, cursor = {}, None
    while True:
        d = gql(ITEMS_Q, org=org or b.owner, n=b.number, c=cursor)
        items = d['organization']['projectV2']['items']
        for it in items['nodes']:
            if _card(it, b):
                recs[it['id']] = it
        if not items['pageInfo']['hasNextPage']:
            return _cols(recs, b)
        cursor = items['pageInfo']['endCursor']


def _cols(recs, b):
    cols = Cols()
    for it in recs.values():
        col, card = _card(it, b)
        cols.setdefault(col, []).append(card)
    cols.recs = recs
    return cols


# -- the shared snapshot of a board (tangentswarm #558) --------------------------------------
#
# Each open_prs call was one board read: every --minbot N event, every board pass, every sanity
# check, in every process. With five boards the reads used the whole GraphQL quota of the
# minbot App (5000 points an hour; the swarm stopped for 40 minutes on 2026-12-13).
#
# snapshot() keeps the answer of open_prs in one file for each board (SNAP_DIR), shared by
# swarm-advance, swarm-promoted and the webhook. A reader takes the file while it is younger
# than SNAP_TTL seconds.
#
# tangentswarm #902: the events keep the file current. The webhook adds each projects_v2_item,
# pull_request and issues delivery of the board to the journal of the file (note_event), and
# board.move_card adds each move of the swarm (moved). A reader folds the operations after the
# place of the kept cards (base) into them (boardfold), and reads alone each card that an
# event only names. The whole board is read again only when:
#   - the kept answer is older than SNAP_TTL (the periodic reconciliation), or there is none;
#   - an operation cannot be placed (boardfold DIRTY), or the journal lost some (a gap);
#   - invalidate() was called: a move of the swarm failed, so its result is not known.
#
# The snapshot gives the LIST of cards. A mover still reads its own card again right before it
# acts (item_card, pr_item: about 1 point), so a stale file never moves a card.
#
#   AGENTS.md class 2  one flock (a .lock file beside the snapshot) across each read-change-write;
#                      the write is a temp file and a rename.
#   AGENTS.md class 4  the file name holds the project owner and number.
#   AGENTS.md class 5  the file holds a generation: each operation adds one and carries it.
#                      An answer is kept with the generation from before its read, so the
#                      operations that came during the read are folded into it. The order of
#                      two events is GitHub's time, per field (boardfold).

SNAP_DIR = Path(os.environ.get('SWARM_BOARDS_SNAPSHOT_DIR', str(Path.home() / '.cache' / 'swarm-boards')))
SNAP_TTL = float(os.environ.get('SWARM_BOARDS_TTL', '1800'))  # s; 0: no snapshot, every call reads the board
JOURNAL = 500    # operations kept in a board's file; a reader further behind reads the board
READ_ALONE = 50  # more cards to read alone than this: one board read costs less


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
    younger than max_age seconds (default SNAP_TTL), with the events after it folded in
    (tangentswarm #902); else one board read, which is kept for the next reader. max_age=0 always reads the board. Use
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
        return _own(read(), b, gql)
    path = snap_path(b, org)
    d = _read_snap(path)
    at, kept = d.get('at'), _unpack(d.get('cols'))
    if ttl > 0 and isinstance(at, (int, float)) and kept is not None and 0 <= now() - at < ttl \
            and (d.get('repos') == sorted(whole.repos) or (whole is b and d.get('repos') is None)):
        got = _follow(gql, b, whole, path, d, kept)
        if got is not None:
            return _own(got, b, gql)
        d = _read_snap(path)
    if org is None and board.same_project(b, board.DEFAULT):
        got = _shared_read(gql, b, whole, path, now)
        if got is not None:
            return _own(got, b, gql)
        d = _read_snap(path)
    gen, t0 = _gen(d), now()
    got = read()
    packed = _keep(path, whole, got, gen, t0)
    return _own(_unpack(packed), b, gql)  # the same keys and types as a kept answer


def _shared_read(gql, b, whole, path, now):
    """tangentswarm #1056: the platform board, read now through boardcache, so that the cascade
    uses this read too (keep_read fills the file here). None when the file did not take the
    answer: the caller reads the board itself. A rate limit is raised."""
    from . import boardcache, gqlmeter
    if boardcache._load(boardcache.PATH) is None:
        return None  # nobody uses that cache here
    t0 = now()
    try:
        boardcache.snapshot(gql, max_age=0, now=now)
    except Exception as e:
        if gqlmeter.limited(e):
            raise
        return None
    d = _read_snap(path)
    at, kept = d.get('at'), _unpack(d.get('cols'))
    if not isinstance(at, (int, float)) or at < t0 or kept is None or d.get('repos') != sorted(whole.repos):
        return None
    return _follow(gql, b, whole, path, d, kept)


def _keep(path, whole, got, gen, t0):
    """Keep got (an open_prs answer) in the file of board whole for the next reader. gen: the
    generation of the file before the read; t0: when the read began. Returns the packed cols."""
    packed, recs = json.loads(json.dumps([_pack(got), getattr(got, 'recs', None)]))
    try:
        with _locked(path):
            cur = _read_snap(path)
            newer = isinstance(cur.get('at'), (int, float)) and cur['at'] > t0
            late = since(cur, gen)  # what came during the read: the next reader folds it in
            if late is not None and boardfold.DIRTY['op'] not in [o['op'] for o in late] and not newer:
                _write_snap(path, {'gen': _gen(cur), 'base': gen, 'at': t0, 'cols': packed, 'recs': recs,
                                   'repos': sorted(whole.repos), 'journal': cur.get('journal') or []})
    except OSError:
        pass
    return packed


def keep_read(b, nodes, gen, t0):
    """tangentswarm #1056: boardcache read the whole board b (nodes: its open PR items). Keep the
    answer here too, so the Ready sweep and the board passes do not read the same board again in
    their own process. gen: generation(b) from before the read: later operations are folded in.
    Never raises: the next reader of this file then reads the board."""
    if SNAP_TTL <= 0:
        return
    try:
        whole = _whole(b)
        if any('mergeable' not in it['content'] or 'updatedAt' not in it for it in nodes if _card(it, whole)):
            return  # not the fields of a card here
        _keep(snap_path(b), whole, _cols({it['id']: it for it in nodes if _card(it, whole)}, whole), gen, t0)
    except (KeyError, TypeError, AttributeError, ValueError):
        pass


def since(d, gen):
    """The operations of file d after generation gen, oldest first; None when some are lost."""
    ops = [o for o in d.get('journal') or [] if isinstance(o, dict) and o.get('g', 0) > gen]
    return ops if len(ops) == _gen(d) - gen else None


def _base(d):
    """The generation the kept cards of d hold. A file from before #902 has no base: its cards
    were valid at its generation, less the operations that were added since."""
    return d['base'] if isinstance(d.get('base'), int) else _gen(d) - len(d.get('journal') or [])


def follow(gql, b, recs, ops, kind, fields=None):
    """Fold ops into recs (boardfold.fold), and read alone what the events only name. Returns
    recs, or None when the board must be read. A rate limit is raised."""
    ok, items, prs = boardfold.fold(recs, ops, kind)
    if not ok or len(items) + len(prs) > READ_ALONE:
        return None
    from . import gqlmeter
    try:
        nodes = item_nodes(gql, items, fields) if items else {}
        for repo, n in prs:
            node, cut = _pr_node(gql, b, repo, n)
            if cut:
                return None
            if node:
                nodes[node['id']] = node
    except Exception as e:
        if gqlmeter.limited(e):
            raise
        return None  # e.g. GitHub does not know the item now: the board read says what is there
    for item, node in nodes.items():
        c = (node or {}).get('content') or {}
        if c.get('__typename') == kind and c.get('state') == 'OPEN' and not node.get('isArchived'):
            recs[item] = boardfold.placed(node, recs.get(item))
        else:
            recs.pop(item, None)
    return recs


def _follow(gql, b, whole, path, d, kept):
    """The cards of file d with the operations after them folded in, kept for the next reader
    (cols, or None: read the board)."""
    ops = since(d, _base(d))
    if ops is None:
        return None
    if not ops:
        return kept
    recs = d.get('recs')
    if not isinstance(recs, dict):
        return None
    recs = follow(gql, b, recs, ops, boardfold.PR)
    if recs is None:
        return None
    recs = {item: rec for item, rec in recs.items() if _card(rec, whole)}
    packed = json.loads(json.dumps(_pack(_cols(recs, whole))))
    try:
        with _locked(path):
            cur = _read_snap(path)
            # another reader kept a newer answer, or an invalidate() came: leave the file
            if cur.get('at') == d.get('at') and _base(cur) < _gen(d) <= _gen(cur):
                _write_snap(path, dict(cur, cols=packed, recs=recs, base=_gen(d)))
    except OSError:
        pass
    return _unpack(packed)


class _Whole:
    """Board b with the repos of every part of its project (tangentswarm #594), for the read."""

    def __init__(self, b, repos):
        self.owner, self.number, self.repos = b.owner, b.number, tuple(repos)


def _whole(b):
    repos = board.project_repos(b)
    return b if set(repos) == set(b.repos) else _Whole(b, repos)


def _own(cols, b, gql):
    """The cards of board b's own repos in cols. The file's repo list is checked by the reader
    (a config that got a repo since the file was written reads the board again). A PR of a
    tracking-only board that is not opted in is left out (tangentswarm #1017). It stays in the
    file, so a label event can bring it back."""
    def own(p):
        return p.get('repo') in b.repos and not _alone(gql, b, p)
    kept = {col: [p for p in rows if own(p)] for col, rows in cols.items()}  # one look at each card
    if all(len(kept[col]) == len(rows) for col, rows in cols.items()):
        return cols
    out = {}
    for col, mine in kept.items():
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
            d = _add(_read_snap(path), [boardfold.DIRTY])
            _write_snap(path, {'gen': d['gen'], 'at': None, 'cols': None, 'journal': d['journal']})
        return True
    except OSError:
        return False


def _add(d, ops):
    """File d with ops at the end of its journal, each with its own generation."""
    gen, base = _gen(d), _base(d)
    new = [dict(op, g=gen + i) for i, op in enumerate(ops, 1)]
    return dict(d, gen=gen + len(new), base=base, journal=((d.get('journal') or []) + new)[-JOURNAL:])


def record(b, ops, only=None):
    """Add ops to the journal of board b's file: the next reader folds them in. only(recs):
    False skips the board. Returns True when they were written (as invalidate())."""
    path = snap_path(b)
    try:
        with _locked(path):
            d = _read_snap(path)
            if only and not only(d.get('recs') or {}):
                return False
            _write_snap(path, _add(d, ops))
        return True
    except OSError:
        return False


def generation(b):
    """The generation of board b's file: read it before a move, for moved()."""
    return _gen(_read_snap(snap_path(b)))


def moved(b, item, col, since):
    """tangentswarm #902: the swarm moved card item to col, and GitHub took the move. The next
    reader sees it with no read. since: generation(b) from before the move was sent."""
    return record(b, [boardfold.own_move(item, {'name': col, 'optionId': b.option.get(col)}, since)])


SNAP_EVENTS = ('pull_request', 'issues')  # a head, a label, a draft state, a milestone, a close: card data


def event_boards(event, p):
    """The boards whose snapshot delivery (event, p) changes: the board of a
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
    """The webhook's arrival step (tangentswarm #902): add the delivery to the journal of each
    board it touches, so the next reader folds it in with no board read. A label or milestone
    of an issue also goes to each other board with a PR that closes the issue. Returns the
    boards whose file changed. Never raises."""
    out = []
    for b in event_boards(event, p):
        try:
            ops = boardfold.ops_for(event, p, b)
        except Exception:  # a delivery of a form we do not know
            ops = [boardfold.DIRTY]
        if boardfold.DIRTY in ops:
            if invalidate(b):
                out.append(b)
            continue
        if ops and record(b, ops):
            out.append(b)
        for op in ops:
            if op['op'] == 'issue' and 'title' not in op['set']:
                out += [x for x in board.projects() if not board.same_project(x, b) and snap_path(x).exists()
                        and record(x, [op], only=lambda recs: boardfold.closes(recs, op))]
    return out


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
