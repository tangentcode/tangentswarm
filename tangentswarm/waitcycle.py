"""Find open PRs that wait for each other, and let the parent go first (tangentswarm #1068).

platform #1334 waited for #1472 (a carries hold, tangentswarm #174) and #1472 waited for #1334 (the
`blocked` label). Each hold was made by other code, and nothing looked at both, so neither could land.

run() is one pass over the open PRs of the swarm repos. swarm-promoted runs it right before each full
sweep of the `blocked` holds. It builds the wait graph from every kind of hold:
  carries       advance.carried: the PR has commits of another open PR;
  blocked link  a native "Blocked by" link of a held PR or of an issue it closes. A link to an issue is
                a wait for each open PR that closes the issue;
  merge hold    a `Blocked by:` comment (swarm-blocked hold) of the same items;
  builds on     a "Builds on #N" or "Depends on #N" line in the PR body, or a base branch that is the
                branch of another open PR.
A strongly connected component of two or more PRs is a cycle. Parents come from ancestry
(ancestry.parent, or the base branch). A hold of a PR on its descendant is dropped. The others stay.
With no such hold nothing is dropped, and the incident says so: a person has to choose.

A drop is a record here, and nothing on GitHub is deleted. The code that makes the holds reads it:
advance.carried leaves the PR out, and blocked.py reads the blocker as ended (DROPPED), so its own lift
takes the label off. The record stays while the PRs of the cycle are open and the holds that were not
dropped are there: without it the same hold would come back. Its incident is opened once, keyed by the PRs
and their heads at the first sight; new heads of the same cycle open no second one.

A failed read of the open PRs stops the pass and changes nothing. A PR whose own blockers cannot be
read keeps the cycles it is in.
"""
import fcntl
import json
import os

GRAPH_Q = """query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){
 pullRequests(states:OPEN,first:100,after:$after,orderBy:{field:CREATED_AT,direction:ASC}){
 pageInfo{hasNextPage endCursor} nodes{number headRefOid headRefName baseRefName body labels(first:50){nodes{name}}
 closingIssuesReferences(first:20){nodes{number state repository{nameWithOwner} labels(first:50){nodes{name}}}}}}}}"""
CARRIES, LINK, COMMENT, BUILDS = 'carries', 'blocked link', 'merge hold', 'builds on'


def path():
    from . import paths
    return paths.state_dir() / 'wait-cycles.json'


def load():
    """[cycle record]: {prs, heads, key, url, holds, dropped, rest}."""
    try:
        d = json.loads(path().read_text())
    except (OSError, ValueError):
        return []
    return [r for r in d if isinstance(r, dict)] if isinstance(d, list) else []


def _save(records):
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f'{p.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(records, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _ref(r):
    return f'{r[0]}#{r[1]}'


def _parse(text):
    repo, n = text.rsplit('#', 1)
    return repo, int(n)


def drops():
    """{(carrier, blocker)}: each dropped hold, as ((repo, n), (repo, n)). The carrier is the item that
    has the hold (the PR, or the issue it closes), and the blocker is the item that the hold names."""
    return {(_parse(h['carrier']), _parse(h['blocker'])) for r in load() for h in r.get('dropped') or ()}


def freed(repo, n):
    """True when a hold of the PR repo#n on its descendant is dropped."""
    return any(h['waiter'] == f'{repo}#{int(n)}' for r in load() for h in r.get('dropped') or ())


# -- the graph ----------------------------------------------------------------------------------

def open_prs(gql, repo):
    """The open PR nodes of repo (GRAPH_Q), every page, or a raise."""
    from . import advance
    owner, name = repo.split('/')
    out, after = [], None
    for _ in range(advance.OPEN_PRS_PAGES):
        page = gql(GRAPH_Q, owner=owner, name=name, after=after)['repository']['pullRequests']
        out += [p for p in page.get('nodes') or [] if p]
        info = page.get('pageInfo') or {}
        if not info.get('hasNextPage'):
            return out
        after = info.get('endCursor')
        if not after:
            break
    raise RuntimeError(f'the open PRs of {repo} could not be read to the end')


def _held_by(gql, sh, me, node):
    """[(kind, carrier, blocker)] of the `blocked` holds of the PR node, with the dropped ones. Only a PR
    with the label, or whose open issue has it, is held."""
    from . import blocked as B, blockers as N
    repo, n = me
    issues = B._open_closes(node, repo)
    if not B.is_blocked(B._names(node)) and not [i for i in B._held_issues(node, repo) if i in issues]:
        return []
    out = []
    for c in [me] + issues:
        if N.enabled():
            out += [(LINK, c, b) for b, st in N.fetch_states(c[0], c[1], sh=sh).items() if st != 'CLOSED']
        item = B.read_item(gql, c[0], c[1])
        if not item:
            raise RuntimeError(f'{_ref(c)} could not be read')
        hold = B._hold_now(item, c[0])
        out += [(COMMENT, c, b) for b in ([] if hold.lifted else hold.names)]
    return [h for h in out if h[2] != me and h[2] not in issues]


def build(gql, sh, repos):
    """(prs, edges, parents, unread) of the open PRs of repos.
      prs      {(repo, n): head}
      edges    {(waiter, blocker PR): [hold]}, a hold {kind, waiter, on, carrier, blocker} in text form
      parents  {PR: {its parents}} by ancestry
      unread   the PRs whose `blocked` holds could not be read"""
    from . import advance, ancestry, stacked
    nodes = {(r, int(p['number'])): p for r in repos for p in open_prs(gql, r)}
    prs = {k: p.get('headRefOid') or '' for k, p in nodes.items()}
    closers, branches, edges, parents, unread = {}, {}, {}, {}, set()
    for k, p in nodes.items():
        branches.setdefault((k[0], p.get('headRefName')), k)
        for i in (p.get('closingIssuesReferences') or {}).get('nodes') or []:
            if i and i.get('number') is not None:
                r = ((i.get('repository') or {}).get('nameWithOwner') or k[0], int(i['number']))
                closers.setdefault(r, []).append(k)

    def edge(kind, me, on, carrier, blocker):
        if me == on or on not in prs:
            return
        h = dict(kind=kind, waiter=_ref(me), on=_ref(on), carrier=_ref(carrier), blocker=_ref(blocker))
        if h not in edges.setdefault((me, on), []):
            edges[(me, on)].append(h)
    for r in repos:
        recs = advance.read_open_prs(r, gql=gql)
        by = {p['number']: p for p in recs}
        for p in recs:
            me = (r, p['number'])
            for o in advance.carried(p['number'], recs, repo=r, dropped=()):
                edge(CARRIES, me, (r, o), me, (r, o))
            if p.get('line'):
                for o in by.values():
                    if o is not p and ancestry.parent(p, o) == o['number']:
                        parents.setdefault(me, set()).add((r, o['number']))
    for k, p in nodes.items():
        base = branches.get((k[0], p.get('baseRefName')))
        if base and base != k:
            edge(BUILDS, k, base, k, base)
            parents.setdefault(k, set()).add(base)
        for m in stacked.BUILDS_ON_RE.finditer(p.get('body') or ''):
            on = (m.group(1) or k[0], int(m.group(2)))
            for x in [on] if on in prs else closers.get(on, []):
                edge(BUILDS, k, x, k, on)
        try:
            held = _held_by(gql, sh, k, p)
        except Exception as e:
            from . import gqlmeter
            if isinstance(e, gqlmeter.RateLimited):
                raise
            unread.add(k)
            continue
        for kind, carrier, b in held:
            for x in [b] if b in prs else closers.get(b, []):
                edge(kind, k, x, carrier, b)
    return prs, edges, parents, unread


def components(edges):
    """The strongly connected components of two or more nodes, each sorted, in a fixed order."""
    out = {}
    for a, b in edges:
        out.setdefault(a, set()).add(b)

    def reach(start):
        seen, todo = set(), [start]
        while todo:
            for x in out.get(todo.pop(), ()):
                if x not in seen:
                    seen.add(x)
                    todo.append(x)
        return seen
    far = {a: reach(a) for a in out}
    return sorted({tuple(sorted({a} | {b for b in far[a] if a in far.get(b, ())})) for a in far if a in far[a]})


def ancestors(parents, k):
    seen, todo = set(), [k]
    while todo:
        for x in parents.get(todo.pop(), ()):
            if x not in seen:
                seen.add(x)
                todo.append(x)
    return seen


def find(prs, edges, parents):
    """[record] of each cycle: its PRs parent-first, each hold in it, the dropped holds (a PR on its
    descendant) and the rest."""
    up = {k: ancestors(parents, k) for k in prs}
    out = []
    for comp in components(edges):
        inside = {e: hs for e, hs in edges.items() if e[0] in comp and e[1] in comp}
        gone = {(a, b) for a, b in inside if a in up[b] and b not in up[a]}
        out.append(dict(
            prs=[_ref(k) for k in sorted(comp, key=lambda k: (len(up[k] & set(comp)), k))],
            heads={_ref(k): prs[k] for k in comp},
            holds=[h for e in sorted(inside) for h in inside[e]],
            dropped=[h for e in sorted(gone) for h in inside[e]],
            rest=sorted([_ref(a), _ref(b)] for a, b in set(inside) - gone),
            open=bool(components(set(inside) - gone))))
    return out


# -- the pass -----------------------------------------------------------------------------------

def _hold_text(h):
    what = {CARRIES: f"it carries commits of {h['on']} (tangentswarm #174)",
            LINK: f"a native \"Blocked by\" link of {h['carrier']} to {h['blocker']}, and the `blocked` label",
            COMMENT: f"a `Blocked by:` comment on {h['carrier']} that names {h['blocker']}, and the `blocked` label",
            BUILDS: f"its base branch, or a \"Builds on\" line that names {h['blocker']}"}[h['kind']]
    return f"{h['waiter']} waits for {h['on']}: {h['kind']}, {what}"


def _tell(rec, incident):
    dropped = '\n'.join(f'- {_hold_text(h)}' for h in rec['dropped'])
    after = ("The PRs still wait for each other after that. A person has to remove one of the other holds."
             if rec['open'] else f"{rec['prs'][0]} can go on, and the others wait for it in order.")
    return incident(
        rec['key'], f"PRs wait for each other: {', '.join(rec['prs'])}"[:200],
        "These open PRs wait for each other, so none of them could land (parent first):\n"
        + '\n'.join(f"- {p} at {rec['heads'][p][:8]}" for p in rec['prs'])
        + '\n\nThe holds:\n' + '\n'.join(f'- {_hold_text(h)}' for h in rec['holds'])
        + '\n\n' + (f"Dropped, because a parent never waits for the PR that is built on it:\n{dropped}\n\n{after}"
                    if dropped else "No hold was dropped: the commits do not show which PR is the parent. A person has "
                                    "to remove one of the holds."),
        fix=('The swarm dropped the holds named above (tangentswarm #1068).' if dropped and not rec['open'] else None))


def run(gql=None, sh=None, repos=None, incident=None, out=None):
    """One pass (the module text). Returns the cycle records. Two passes never run at the same time."""
    from . import alerts, blocked, board
    gql, sh = gql or blocked._gql(), sh or blocked._sh
    repos = list(repos if repos is not None else board.all_repos())
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{p}.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            return _run(gql, sh, repos, incident or alerts.incident, out or (lambda line: None))
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _run(gql, sh, repos, incident, out):
    prs, edges, parents, unread = build(gql, sh, repos)
    old, kept = load(), []
    for r in old:
        ks = [_parse(x) for x in r['prs']]
        if any(k not in prs for k in ks):
            continue  # one of them merged or closed: the cycle is over
        if any(k in unread for k in ks):
            kept.append(r)
        elif all((_parse(a), _parse(b)) in edges for a, b in r['rest']):
            # a dropped hold that blocked.py lifted is not on GitHub any more: it is still a part of the cycle
            for h in r['dropped']:
                hs = edges.setdefault((_parse(h['waiter']), _parse(h['on'])), [])
                if h not in hs:
                    hs.append(h)
    new = [r for r in find(prs, edges, parents)
           if not any(set(r['prs']) <= set(k['prs']) for k in kept)]
    for r in new:
        was = next((o for o in old if set(o['prs']) == set(r['prs'])), {})
        r['key'] = was.get('key') or 'wait-cycle:' + ','.join(f"{x}@{r['heads'][x][:12]}" for x in sorted(r['prs']))
        r['url'] = was.get('url')
    _save(kept + new)  # the drops count from here on, also when the incident fails
    for r in new:
        if r['url']:
            continue
        got = str(_tell(r, incident))
        if got == 'dup' or got.startswith('http'):
            r['url'] = got
        out(f"wait cycle {', '.join(r['prs'])}: {len(r['dropped'])} hold(s) dropped; incident {got}")
    _save(kept + new)
    return kept + new
