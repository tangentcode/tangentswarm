"""GitHub's answers to cloudworkers.cloud_worker (tangentswarm #1054), in memory."""
from tangentswarm import board, boards, cloudworkers as C, tslaunch

CODEX = '6b36f80a-2420-83e9-87b9-6038777410dd'
CLAUDE = 'session_01HandMade'
# the comment that a person wrote on conway-knots #3
BY_HAND = (f"Started on Codex Cloud (Michal, 2026-12-31: all Lean work runs in the cloud). Thread `{CODEX}`; resume with "
           f"`codex exec resume --cloud {CODEX}`. Don't start a local worker on this issue.")
CLAUDE_BY_HAND = f'Started in the Claude cloud: https://claude.ai/code/{CLAUDE}'


class GitHub:
    """item(repo, n): add an issue or a PR. gql: the reads, each one in asked. fail: a text in the query
    that makes the read fail."""

    def __init__(self):
        self.items, self.asked, self.fail = {}, [], None

    def item(self, repo, n, labels=(), field=None, comments=(), closes=(), by='MEMBER'):
        self.items[repo, n] = dict(labels=labels, field=field, closes=closes, comments=[
            dict(createdAt=at, body=body, authorAssociation=by) for at, body in comments])
        return self

    def _node(self, repo, n):
        it, b = self.items.get((repo, n)) or dict(labels=(), field=None), board.for_repo(repo)
        own = not boards.cross_owner(b, repo)  # GitHub leaves out the item of another owner's board
        return dict(number=n, repository={'nameWithOwner': repo}, labels={'nodes': [{'name': x} for x in it['labels']]},
                    projectItems={'nodes': [dict(project={'id': b.id}, agent={'name': it['field']})] if own else []})

    def gql(self, q, **v):
        if self.fail and self.fail in q:
            raise RuntimeError('GitHub said no')
        self.asked.append(q)
        if q == boards.CONTENT_ITEMS_Q:
            return {'node': {'items': {'nodes': [dict(id=f'{r}#{n}', content=dict(number=n, repository={'nameWithOwner': r}))
                                                 for r, n in self.items]}}}
        if q == tslaunch.AGENT_Q:
            repo, n = v['id'].split('#')
            return {'node': {'agent': {'name': self.items[repo, int(n)]['field']}}}
        if q not in (C.MARK_Q, C.COMMENTS_Q):
            return {}
        repo, n = f"{v['owner']}/{v['name']}", v['n']
        it = self.items.get((repo, n))
        if q == C.COMMENTS_Q:  # one comment a page, the newest first
            rows = (it or {}).get('comments') or []
            end = len(rows) if v['before'] is None else int(v['before'])
            node = {'comments': dict(nodes=rows[max(0, end - 1):end],
                                     pageInfo=dict(hasPreviousPage=end > 1, startCursor=str(end - 1)))}
        else:
            node = it and dict(self._node(repo, n), headRefName=f'b{n}', closingIssuesReferences={
                'nodes': [self._node(r, i) for r, i in it['closes']]})
        return {'repository': {'issueOrPullRequest': node}}


def by_hand(repo, pr, mark='label', text=BY_HAND, issue=3):
    """GitHub with a PR that has no mark, and its issue with the mark and the thread of a person."""
    kw = dict(labels=['cloud']) if mark == 'label' else dict(field='codex-cloud')
    return GitHub().item(repo, pr, closes=[(repo, issue)]).item(repo, issue, comments=[('2027-01-01T00:49:15Z', text)], **kw)
