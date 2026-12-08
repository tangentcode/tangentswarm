"""Read any project board's open PR cards (tangentswarm #45: Project 6 runs the same flow).

The Project 4 readers (boardcache, promoted.read_board) keep their own snapshot; this light
reader serves the other boards: one paginated GraphQL read of the board's items, keeping
the OPEN pull requests of the board's repos.
"""
from . import board

ITEM_FIELDS = """id
  fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
  content{__typename ...on PullRequest{number state isDraft headRefName headRefOid mergeable
   repository{nameWithOwner} milestone{title dueOn} labels(first:15){nodes{name}}
   closingIssuesReferences(first:5){nodes{number repository{nameWithOwner} milestone{title dueOn}
    labels(first:10){nodes{name}}}}}}"""
ITEMS_Q = ("""query($org:String!,$n:Int!,$c:String){organization(login:$org){projectV2(number:$n){
 items(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{""" + ITEM_FIELDS + "}}}}}")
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
        labels=names, ft=board.is_fast_track(names))  # this repo's own labels (Codex on PR #47)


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
