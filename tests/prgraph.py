"""A small git history of open PRs for the ancestry and wait-cycle tests (tangentswarm #1068). No network."""
import hashlib
import re


class Repo:
    """Commits by name. Names that start with 'm' are on main: GitHub lists them for no PR."""

    def __init__(self):
        self.commits, self.prs, self.clock = {}, {}, 0

    @staticmethod
    def oid(name):
        return hashlib.sha1(name.encode()).hexdigest()

    def commit(self, name, *parents, title=None):
        self.clock += 1
        self.commits[name] = dict(parents=parents, title=title or name, at=f'2026-12-01T{self.clock:06}Z')
        return name

    def chain(self, base, *names):
        for n in names:
            base = self.commit(n, base)
        return base

    def start(self, n, base, name=None):
        return self.commit(name or f'start{n}', base, title=f'Start #{n}')

    def merge_main(self, head, name, times=1):
        for i in range(times):
            head = self.commit(f'{name}{i}', head, self.commit(f'm-{name}{i}'), title='Merge origin/main')
        return head

    def pr(self, n, head, branch=None, base='main', before=()):
        self.clock += 1
        old = self.prs.get(n) or {}
        self.prs[n] = dict(head=head, branch=branch or f'b{n}', base=base, before=list(before),
                           created=old.get('created') or f'2026-12-01T{self.clock:06}Z')

    def listed(self, n):
        seen, todo = [], [self.prs[n]['head']]
        while todo:
            c = todo.pop()
            if c.startswith('m') or c in seen or c not in self.commits:
                continue
            seen.append(c)
            todo += self.commits[c]['parents']
        return sorted(seen, key=lambda c: self.commits[c]['at'])

    def node(self, n):
        p = self.prs[n]
        return {'number': n, 'createdAt': p['created'], 'headRefOid': self.oid(p['head']), 'headRefName': p['branch'],
                'baseRefName': p['base'],
                'commits': {'nodes': [{'commit': {
                    'oid': self.oid(c), 'messageHeadline': self.commits[c]['title'],
                    'committedDate': self.commits[c]['at'],
                    'parents': {'nodes': [{'oid': self.oid(x)} for x in self.commits[c]['parents']]}}}
                    for c in self.listed(n)]},
                'timelineItems': {'nodes': [{'beforeCommit': {'oid': self.oid(c)}} for c in p['before']]}}

    def records(self):
        """advance.open_pr_commits() of the open PRs."""
        return [dict(number=n, head=self.oid(p['head']), base=p['base'], changed=3, total=len(self.listed(n)),
                     commits={self.oid(c) for c in self.listed(n)}) for n, p in self.prs.items()]

    def line_gql(self, q, **v):
        return {'repository': {f'p{n}': self.node(int(n)) if int(n) in self.prs else None
                               for n in re.findall(r'\bp(\d+): pullRequest', q)}}


def stacked_1472(grown=27):
    """platform #1334 and #1472: nine shared commits under df16, then #1334 merged main until it had more
    commits than its child."""
    r = Repo()
    r.commit('m0')
    head = r.start(379, 'm0', 'c107')
    for i, name in enumerate(('4db1', '8b82', 'f0dc', 'b2b2', '68b3', '93a2', '6d99', 'df16')):
        head = r.commit(name, head, *([r.commit(f'm-p{i}')] if name in ('4db1', 'f0dc', '68b3', 'df16') else []))
    r.pr(1334, head)
    child = r.commit('1b3f', 'df16', r.commit('m-c'), title='Merge origin/main into the base')
    child = r.chain(r.start(1469, child), *(f'k{i}' for i in range(8)))
    r.pr(1472, child)
    r.prs[1334]['head'] = r.merge_main('df16', 'up', grown)
    return r


def pulled_611():
    """platform #611 and #613: #613 merged the branch of #611."""
    r = Repo()
    r.commit('m0')
    s2 = r.chain(r.start(11, 'm0'), 's1', 's2')
    r.pr(611, s2)
    own = r.chain(r.start(13, 'm0'), 'c0')
    r.pr(613, r.commit('c1', own, 's2', title="Merge branch 'b611'"))
    return r
