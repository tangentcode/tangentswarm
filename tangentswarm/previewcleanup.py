"""swarm-preview-cleanup: the one-time cleanup of the old <branch>-vN preview branches
(tangentswarm #172, Michal 2026-12-01 2:04-2:05 PM ET: "we don't need to keep old versions of
those different branches around").

Before #172 the pre-merge step pushed a new <branch>-v1, -v2, ... on every rebuild and never
deleted one (platform #643 had v1..v148). Now each PR has one preview branch,
<branch>-premerge (flow.preview_branch). This script deletes the old ones on the remote:

  - every -vN (and -premerge) branch whose PR is merged or closed;
  - every -vN of an open PR except the one its pre-merge record (premerge.json) points at.

It never deletes a branch that is the head of any PR (open or closed; the open PR heads are
read again just before the deletes), a protected name, or a -vN with no PR of that branch
(it reports those). It reports the counts once.

    swarm-preview-cleanup              dry run: the counts and the names, no delete
    swarm-preview-cleanup --apply      delete them (run once, after #172 is merged and deployed)
"""
import argparse
import json
import re
import sys

from . import flow, proc

VN_RE = re.compile(r'^(?P<parent>.+)-v\d+$')


def parent_of(name):
    """The PR branch that name is a preview of, or None (<parent>-vN or <parent>-premerge)."""
    m = VN_RE.match(name)
    if m:
        return m.group('parent')
    if name.endswith(flow.PREVIEW_SUFFIX) and len(name) > len(flow.PREVIEW_SUFFIX):
        return name[:-len(flow.PREVIEW_SUFFIX)]
    return None


def plan(names, prs, recs):
    """Pure. names: every branch on the remote. prs: [{number, state ('open' | 'closed'),
    branch}] of this repo's own PRs (merged ones are closed). recs: premerge.json.
    Returns {kind: sorted names}: 'closed' and 'stale' are deleted; 'current' (the record of
    an open PR names it), 'head' (it heads a PR), 'unknown' (no PR has its parent branch)
    and 'protected' are kept."""
    by_branch, heads = {}, set()
    for p in prs:
        if p.get('branch'):
            by_branch.setdefault(p['branch'], []).append(p)
            heads.add(p['branch'])
    out = {k: [] for k in ('closed', 'stale', 'current', 'head', 'unknown', 'protected')}
    for name in sorted(set(names)):
        parent = parent_of(name)
        if parent is None:
            continue
        if name in flow.PROTECTED_BRANCHES:
            out['protected'].append(name)
            continue
        if name in heads:
            out['head'].append(name)
            continue
        owners = by_branch.get(parent) or []
        if not owners:
            out['unknown'].append(name)
            continue
        live = [p for p in owners if p.get('state') == 'open']
        if not live:
            out['closed'].append(name)
            continue
        # the flow owns an open PR's one <branch>-premerge: this script never deletes it
        keep = {(recs.get(str(p['number'])) or {}).get('vbranch') for p in live} | {flow.preview_branch(parent)}
        out['current' if name in keep else 'stale'].append(name)
    return out


def remote_names(repo=flow.REPO, sh=proc.sh):
    r = sh('gh', 'api', '--paginate', f'repos/{repo}/git/matching-refs/heads/', '--jq', '.[].ref',
           check=False, who='swarm-preview-cleanup')
    if r.returncode:
        raise RuntimeError(f"branches of {repo}: {(r.stderr or r.stdout or '').strip()[:160]}")
    return [x[len('refs/heads/'):] for x in (r.stdout or '').split() if x.startswith('refs/heads/')]


def all_prs(repo=flow.REPO, sh=proc.sh):
    """Every PR of repo whose head branch is in repo itself (a fork's branch name says nothing)."""
    r = sh('gh', 'api', '--paginate', f'repos/{repo}/pulls?state=all&per_page=100', '--jq',
           '.[] | {number, state, branch: .head.ref, repo: (.head.repo.full_name // "")} | @json',
           check=False, who='swarm-preview-cleanup')
    if r.returncode:
        raise RuntimeError(f"PRs of {repo}: {(r.stderr or r.stdout or '').strip()[:160]}")
    out = []
    for line in (r.stdout or '').splitlines():
        if line.strip():
            p = json.loads(line)
            if p.get('repo') in ('', repo):
                out.append(p)
    return out


def run(apply=False, repo=flow.REPO, sh=proc.sh, out=print, recs=None, open_heads=None):
    """Plan, report, and with apply delete. Returns the plan (with 'deleted' and 'failed')."""
    names, prs = remote_names(repo, sh), all_prs(repo, sh)
    recs = flow.load_premerge() if recs is None else recs
    res = plan(names, prs, recs)
    drop = res['closed'] + res['stale']
    res['deleted'], res['failed'] = [], []
    if apply and drop:
        live = (open_heads or (lambda: flow.open_pr_heads(repo)))()  # read again: never an open PR head
        for b in drop:
            if b in live or b in flow.PROTECTED_BRANCHES:
                res['head'].append(b)
                continue
            r = sh('gh', 'api', '-X', 'DELETE', f'repos/{repo}/git/refs/heads/{b}', check=False,
                   who='swarm-preview-cleanup')
            (res['failed'] if r.returncode else res['deleted']).append(b)
    verb = 'deleted' if apply else 'would delete'
    n_del = len(res['deleted']) if apply else len(drop)
    out(f"preview cleanup of {repo}: {verb} {n_del} branch(es): {len(res['closed'])} of merged or closed PRs, "
        f"{len(res['stale'])} older ones of open PRs; kept {len(res['current'])} current (premerge.json), "
        f"{len(res['head'])} PR heads, {len(res['unknown'])} with no PR, {len(res['protected'])} protected"
        + (f"; {len(res['failed'])} failed" if res['failed'] else ''))
    for kind in ('closed', 'stale', 'current', 'head', 'unknown', 'failed'):
        if res[kind]:
            out(f"  {kind}: {' '.join(res[kind])}")
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-preview-cleanup', description=__doc__.split('\n\n')[0])
    ap.add_argument('--apply', action='store_true', help='delete the branches (default: dry run)')
    ap.add_argument('--repo', default=flow.REPO)
    a = ap.parse_args(argv)
    try:
        res = run(apply=a.apply, repo=a.repo)
    except RuntimeError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    return 1 if res['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
