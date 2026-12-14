"""Find the window, worktree and branch that swarm-resume gives a key (tangentswarm #251).

tangentswarm.swarm_parking (until #214 the untracked ~/bin/swarm_parking.py) keeps a thin shim:

    def resolve(host, key):
        return resume_resolve.resolve(host, key, sys.modules[__name__])

The key is a window name, a PR number, `<repo>#<N>` (or `owner/repo#N`), a branch slug or
an alias. The registry (~/var/swarm-parked.tsv) is read first. When it has no row, the
worktree is found by repo: `git worktree list` runs in every managed repo under the top
directory (~/ver), so a tangentswarm, methodology or other worker is found by its real
worktree. There is no ~/ver/platform.<slug> guess.

PR numbers and branch names are not unique across repos. A key that matches worktrees in
more than one repo is refused (name the repo as <repo>#<N>), never guessed. A live window
whose shell is in another repo's worktree is never picked for this one.

`sp` is the swarm_parking module: its registry, aliases, window-name helpers and Refused.
`host` needs panes() and git(path, *args); gh runs through host.run(*argv, check=False).
"""
import json
import os
from dataclasses import dataclass
from pathlib import Path

# Refusal texts that flow.no_worker reads as "no worktree to resume": the not-found cases
# keep these words. An ambiguous key must NOT use them (a fresh worker would be started).
NOT_FOUND = 'not in the registry'


@dataclass(frozen=True)
class Worktree:
    repo: Path      # the main checkout <top>/<repo>
    path: str       # the worktree <top>/<repo>.<slug> (or the main checkout itself)
    branch: str


def managed_repos(top):
    """The main checkouts directly under top: <top>/<name> with a .git directory.
    A linked worktree <repo>.<slug> has a .git file and a dotted name, so it is not one.
    tangentswarm #594: the checkout of a configured repo whose name has a dot (minavo.app) is
    one (board.checkout_name)."""
    from . import board
    top = Path(top)
    try:
        kids = sorted(top.iterdir())
    except OSError:
        return []
    return [d for d in kids if ('.' not in d.name or board.checkout_name(d.name) == d.name) and (d / '.git').is_dir()]


def parse_porcelain(repo, text):
    """[Worktree] from `git worktree list --porcelain`. A bare, detached or prunable
    (directory gone) entry is left out: nothing can be resumed there."""
    out = []
    for block in (text or '').split('\n\n'):
        path, branch, skip = None, None, False
        for line in block.splitlines():
            if line.startswith('worktree '):
                path = line[len('worktree '):]
            elif line.startswith('branch refs/heads/'):
                branch = line[len('branch refs/heads/'):]
            elif line in ('bare', 'detached') or line.startswith('prunable'):
                skip = True
        if path and branch and not skip:
            out.append(Worktree(Path(repo), path, branch))
    return out


def worktree_index(host, top):
    """[Worktree] of every managed repo under top."""
    out = []
    for repo in managed_repos(top):
        r = host.git(repo, 'worktree', 'list', '--porcelain')
        if r.returncode == 0:
            out += parse_porcelain(repo, r.stdout)
    return out


def repo_name(path, top):
    """The repo a path under top belongs to (<top>/<repo>[.<slug>][/...] -> <repo>), or None."""
    try:
        rel = Path(os.path.realpath(path)).relative_to(os.path.realpath(top))
    except (ValueError, OSError):
        return None
    from . import board
    return board.checkout_name(rel.parts[0]) if rel.parts else None  # #594: a repo name can have a dot


def split_repo_key(k):
    """(want, '192'): want is None for '192', 'tangentswarm' for 'tangentswarm#192' and
    'tangentcode/tangentswarm' for 'tangentcode/tangentswarm#192' (the owner is kept).
    (None, None) for anything else."""
    if k.isdigit():
        return None, k
    repo, sep, num = k.rpartition('#')
    if sep and repo and num.isdigit() and repo.count('/') <= 1:
        return repo, num
    return None, None


def repo_matches(host, repo, want, cache):
    """True when the main checkout repo is the repo the key named: by directory name for
    'name', and by the GitHub origin (owner and name) for 'owner/name'."""
    if want is None:
        return True
    if '/' not in want:
        return Path(repo).name == want
    gh = origin(host, Path(repo), cache)
    return bool(gh) and gh.lower() == want.lower()


def origin(host, repo, cache):
    """owner/name of repo's origin on GitHub, or None."""
    if repo not in cache:
        r = host.git(repo, 'remote', 'get-url', 'origin')
        cache[repo] = _github_repo(r.stdout) if r.returncode == 0 else None
    return cache[repo]


def _github_repo(url):
    url = (url or '').strip().removesuffix('.git')
    for prefix in ('https://github.com/', 'git@github.com:', 'ssh://git@github.com/'):
        if url.startswith(prefix):
            return url[len(prefix):]
    return None


def pr_branch(host, gh_repo, n):
    """The head branch of PR n in gh_repo, or None when GitHub says it has no such PR.

    tangentswarm #453 (platform #789): this read `gh pr view` (GraphQL) and gave None for any
    error. While GraphQL was rate-limited, every repo gave None, and a needs_input report was
    refused "no worktree ... has the head branch". It now reads REST with the rate-limit
    backoff (ghretry.pr_branch, as #259 did for Host.pr_branch). A rate limit that holds
    raises RateLimited, and any other error is raised: neither is "no PR"."""
    from . import ghretry

    def sh(argv):
        r = host.run(*argv, check=False)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout or f'rc={r.returncode}').strip())
        return r.stdout
    return ghretry.pr_branch(sh, gh_repo, n, sleep=getattr(host, 'sleep', None) or ghretry.time.sleep)


def pr_for_branch(host, gh_repo, branch):
    """The PR number of branch in gh_repo (an open one first, then the newest), or ''."""
    if not gh_repo:
        return ''
    r = host.run('gh', 'pr', 'list', '--repo', gh_repo, '--head', branch,
                 '--state', 'all', '--json', 'number,state', check=False)
    if r.returncode or not r.stdout.strip():
        return ''
    try:
        rows = json.loads(r.stdout)
    except json.JSONDecodeError:
        return ''
    if not rows:
        return ''
    open_prs = [p for p in rows if (p.get('state') or '').upper() == 'OPEN']
    pick = open_prs or rows
    pick.sort(key=lambda p: int(p.get('number') or 0), reverse=True)
    return str(pick[0]['number'])


def pr_for_naming(host, sp, gh_repo, branch):
    """The PR number for a window name: this branch, or the base of a -vN branch."""
    pr = pr_for_branch(host, gh_repo, branch)
    base = sp.base_branch(branch)
    return pr or (pr_for_branch(host, gh_repo, base) if base != branch else '')


def same_repo_panes(panes, wt, top):
    """The panes not in another repo's tree: a window whose shell is in another repo's
    worktree is another worker, even when its name has the same PR number or slug."""
    want = repo_name(wt, top)
    return [p for p in panes if repo_name(p.get('path') or '', top) in (None, want)]


def _refuse_many(sp, key, paths):
    return sp.Refused(f"{key}: matches worktrees in more than one repo ({', '.join(sorted(paths))}); "
                      "name the repo as <repo>#<N> or use the full window name")


def _from_registry(host, sp, key, num, want_repo, panes, top):
    rows, cache = sp.read_registry(), {}
    row = next((r for r in rows if r['window'] == key), None)
    if row is None and num:
        hits = [r for r in rows if r.get('pr') == num and (want_repo is None or (
            repo_name(r['worktree'], top) and
            repo_matches(host, top / repo_name(r['worktree'], top), want_repo, cache)))]
        if len({repo_name(r['worktree'], top) for r in hits}) > 1:
            raise _refuse_many(sp, key, {r['worktree'] for r in hits})
        row = hits[0] if hits else None
    if row is None:
        return None
    live = sp.pick_live_window(same_repo_panes(panes, row['worktree'], top), key=row['window'],
                               pr=row.get('pr') or None, branch=row.get('branch'), wt=row.get('worktree'))
    return (live['window'] if live else row['window']), row['worktree'], row['branch'], row


def _by_pr(host, sp, key, num, want_repo, index, panes, top):
    gh_cache, hits = {}, []
    linked = {w.repo for w in index if os.path.realpath(w.path) != os.path.realpath(w.repo)}
    for repo in sorted(linked):
        if not repo_matches(host, repo, want_repo, gh_cache):
            continue
        gh = origin(host, repo, gh_cache)
        branch = gh and pr_branch(host, gh, num)
        hits += [w for w in index if w.repo == repo and branch and w.branch == branch]
    where = f"{want_repo}#{num}" if want_repo else f"#{num}"
    if not hits:
        raise sp.Refused(f"{where}: {NOT_FOUND} and no worktree under {top} has the head branch of PR {where}")
    if len({w.path for w in hits}) > 1:
        raise _refuse_many(sp, key, {w.path for w in hits})
    w = hits[0]
    live = sp.pick_live_window(same_repo_panes(panes, w.path, top), pr=num, branch=w.branch, wt=w.path)
    name = live['window'] if live else sp.canonical_window_name(w.path, w.branch, num, host)
    return name, w.path, w.branch, None


def _by_slug(host, sp, key, k, index, panes, top):
    parsed = sp.parse_window_name(k)
    slug = sp.window_branch_slug(k) if parsed else k.replace('/', '-')
    hits = {w.path: w for w in index
            if sp.branch_slug(w.branch) == slug or Path(w.path).name == f'{w.repo.name}.{slug}'}
    codes = {sp.code_for_path(r, host) for r in managed_repos(top)} - {None}
    if parsed and parsed[0] in codes:
        # A full window name with a repo code (mn, swarm, meth, ...) names its repo: never
        # resume another repo's worktree, even when it is the only one with this slug. A
        # legacy product prefix (avo, ptw, ...) is not a repo code and does not filter.
        hits = {p: w for p, w in hits.items() if sp.code_for_path(w.repo, host) == parsed[0]}
    if not hits:
        raise sp.Refused(f"{key}: {NOT_FOUND} and no worktree under {top} has branch slug {slug}")
    if len(hits) > 1:
        raise _refuse_many(sp, key, hits)
    w = next(iter(hits.values()))
    pr = str(parsed[1]) if parsed else pr_for_naming(host, sp, origin(host, w.repo, {}), w.branch)
    live = sp.pick_live_window(same_repo_panes(panes, w.path, top), key=k, pr=pr or None,
                               branch=w.branch, wt=w.path)
    if live:
        return live['window'], w.path, w.branch, None
    name = sp.canonical_window_name(w.path, w.branch, pr, host) if pr else slug
    return name, w.path, w.branch, None


def resolve(host, key, sp, top=None):
    """(window, worktree, branch, registry row or None) for key. Raises sp.Refused."""
    top = Path(top or sp.PLATFORM.parent)
    k = key.lstrip('#')
    if k in sp.ALIASES:
        key = k = sp.ALIASES[k]
    want_repo, num = split_repo_key(k)
    panes = host.panes()
    got = _from_registry(host, sp, key, num, want_repo, panes, top)
    if got:
        return got
    index = worktree_index(host, top)
    if num:
        return _by_pr(host, sp, key, num, want_repo, index, panes, top)
    return _by_slug(host, sp, key, k, index, panes, top)
