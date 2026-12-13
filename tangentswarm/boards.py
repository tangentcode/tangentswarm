"""Read any project board's open PR cards (tangentswarm #45: Project 6 runs the same flow).

The Project 4 readers (boardcache, promoted.read_board) keep their own snapshot; this light
reader serves the other boards: one paginated GraphQL read of the board's items, keeping
the OPEN pull requests of the board's repos.
"""
from . import board

ITEM_FIELDS = """id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename ...on PullRequest{number state isDraft headRefName headRefOid mergeable
   repository{nameWithOwner} milestone{title dueOn} labels(first:15){pageInfo{hasNextPage} nodes{name}}
   closingIssuesReferences(first:5){pageInfo{hasNextPage} nodes{number repository{nameWithOwner} milestone{title dueOn}
    labels(first:10){pageInfo{hasNextPage} nodes{name}}}}}}"""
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
