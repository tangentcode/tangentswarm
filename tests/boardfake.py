"""A fake gql for tangentswarm.boardcache: answers the batched snapshot query."""


def answer(nodes):
    """The boardcache.query answer for these item nodes (split into the prs and issues parts)."""
    def part(kind):
        return {'nodes': [n for n in nodes if (n.get('content') or {}).get('__typename') == kind],
                'pageInfo': {'hasNextPage': False, 'endCursor': None}}
    return {'organization': {'projectV2': {'prs': part('PullRequest'), 'issues': part('Issue')}}}


def gql(nodes, calls=None):
    def f(q, **v):
        if calls is not None:
            calls.append(q)
        return answer(nodes)
    return f


def pr_item_answer(nodes, v, b, more=False):
    """The boards.PR_ITEM_Q answer (tangentswarm #558: one PR's card, read from the PR itself)
    for board item nodes: the PR v names (owner, name, n) with its card on board b, or no pull
    request when no node is that PR. An item node may carry 'isArchived'. more: the PR has
    more project items than this page."""
    repo = f"{v['owner']}/{v['name']}"
    mine = [x for x in nodes if x and (x.get('content') or {}).get('number') == int(v['n'])
            and ((x['content'].get('repository') or {}).get('nameWithOwner')) == repo
            and x['content'].get('__typename') == 'PullRequest']
    if not mine:
        return {'repository': {'pullRequest': None}}
    items = [{'id': x['id'], 'isArchived': bool(x.get('isArchived')), 'project': {'id': b.id},
              'fieldValueByName': x.get('fieldValueByName')} for x in mine]
    return {'repository': {'pullRequest': dict(mine[0]['content'], projectItems={
        'pageInfo': {'hasNextPage': more}, 'nodes': items})}}


def item_batch_answer(q, v, lookup):
    """The boards.item_cards answer (tangentswarm #568: the cards of a board pass in ONE query),
    or None when q is not that query. lookup(item id): the item node now, or None."""
    if not q.startswith('query($i0:ID!'):
        return None
    return {f'c{k}': lookup(v[f'i{k}']) for k in range(len(v))}
