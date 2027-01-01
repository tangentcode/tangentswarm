"""Which of two open PRs that share commits is the parent (tangentswarm #1068).

platform #1472 was stacked on an old head of #1334. #1334 then merged main many times, so it had more
commits than its child, and the commit count (advance.land_order, tangentswarm #174) made the parent
wait for the child. This module asks where the shared commits come from.

The line of a PR is its first-parent chain, from the head down, within the commits that are not on
main. A merge keeps the work it brings in on its second parent, so the line holds only what the branch
was built from. The launcher's Start commit ("Start #N", stacked.START_RE) splits it: from the Start
commit up, the commits are the PR's own; below it is the base that the PR was stacked on.

The tips of the shared work are the shared commits with no shared child. Every other shared commit is an
ancestor of a tip. The PR that has the tips on its own part is the parent:
  - a stacked child has them below its Start commit (platform #1334/#1472);
  - a PR that merged the branch of another open PR has them on a second parent (platform #611/#613).
A PR with no Start commit in the read cannot say "own" or "base". Then these facts decide, in order:
the base branch of one is the branch of the other; one holds an earlier or the current head of the other
(the force-push history gives the earlier heads); the tips were made while only one of the PRs was open.
None of them: None, and the caller falls back to land_order.
"""
from . import stacked

CHUNK = 20  # PRs in one aliased read (about one point each)
LINE = """number createdAt headRefOid headRefName baseRefName
 commits(last:100){nodes{commit{oid messageHeadline committedDate parents(first:10){nodes{oid}}}}}
 timelineItems(last:50,itemTypes:[HEAD_REF_FORCE_PUSHED_EVENT]){nodes{...on HeadRefForcePushedEvent{beforeCommit{oid}}}}"""


def line_of(node):
    """The ancestry facts of one PR node (LINE), or None when the node has no commits."""
    nodes = (((node or {}).get('commits') or {}).get('nodes')) or []
    by = {c['commit']['oid']: c['commit'] for c in nodes if c and (c.get('commit') or {}).get('oid')}
    head = (node or {}).get('headRefOid')
    if not by or head not in by:
        return None
    parents = {o: [p['oid'] for p in ((c.get('parents') or {}).get('nodes')) or [] if p] for o, c in by.items()}
    line, own, cur = [], None, head
    while cur in by and cur not in line:
        line.append(cur)
        if own is None and stacked.START_RE.match(by[cur].get('messageHeadline') or ''):
            own = set(line)
        cur = (parents[cur] or [None])[0]
    heads = {head}
    for e in ((node.get('timelineItems') or {}).get('nodes')) or []:
        heads.add(((e or {}).get('beforeCommit') or {}).get('oid'))
    return dict(head=head, branch=node.get('headRefName'), base=node.get('baseRefName'),
                created=node.get('createdAt') or '', line=set(line), own=own, heads=heads - {None},
                parents=parents, dates={o: c.get('committedDate') or '' for o, c in by.items()})


def read(gql, repo, numbers):
    """{n: line_of} of the PRs. A failed read raises: an unknown ancestry never makes a hold go the
    wrong way. A PR that the answer does not hold (gone since) is left out."""
    owner, name = repo.split('/')
    out, numbers = {}, sorted(numbers)
    for i in range(0, len(numbers), CHUNK):
        parts = ' '.join(f'p{int(n)}: pullRequest(number:{int(n)}){{{LINE}}}' for n in numbers[i:i + CHUNK])
        got = (gql(f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}') or {}).get('repository') or {}
        for n in numbers[i:i + CHUNK]:
            line = line_of(got.get(f'p{n}'))
            if line:
                out[n] = line
    return out


def overlapping(prs):
    """The numbers of the PR records that share a commit with another one."""
    seen, out = {}, set()
    for p in prs:
        for c in p['commits']:
            if c in seen:
                out |= {seen[c], p['number']}
            seen.setdefault(c, p['number'])
    return out


def add(gql, repo, prs):
    """Put the line of each PR that shares commits into its record (key 'line'). A head that moved since
    the commit list was read gives no line: the two would not belong together."""
    todo = overlapping(prs)
    lines = read(gql, repo, todo) if todo else {}
    for p in prs:
        line = lines.get(p['number'])
        if line and line['head'] == p.get('head'):
            p['line'] = line
    return prs


def parent(a, b):
    """The number of the parent of the PR records a and b, or None when ancestry cannot tell (also when
    they share nothing, or a record has no line)."""
    shared, x, y = a['commits'] & b['commits'], a.get('line'), b.get('line')
    if not shared or not x or not y:
        return None
    both = {**x['parents'], **y['parents']}
    tips = shared - {p for c in shared for p in both.get(c, ())}

    def owns(z):
        if not tips <= z['line']:
            return False
        return None if z['own'] is None else tips <= z['own']
    mine, theirs = owns(x), owns(y)
    if mine != theirs and (mine or theirs or False in (mine, theirs)):
        # True beats unknown, and unknown (on its line) beats False (another branch's work)
        return a['number'] if mine or (mine is None and theirs is False) else b['number']
    if mine is not None:
        return None  # both own it (one branch, two PRs), or neither does (the work of a third PR)
    for up, down, n in ((x, y, a['number']), (y, x, b['number'])):
        if down['base'] and down['base'] == up['branch']:
            return n
    in_b, in_a = bool(x['heads'] & b['commits']), bool(y['heads'] & a['commits'])
    if in_b != in_a:
        return a['number'] if in_b else b['number']
    made = [x['dates'].get(t) or y['dates'].get(t) or '' for t in tips]
    for up, down, n in ((x, y, a['number']), (y, x, b['number'])):
        if all(made) and up['created'] and down['created'] and all(up['created'] < t < down['created'] for t in made):
            return n
    return None
