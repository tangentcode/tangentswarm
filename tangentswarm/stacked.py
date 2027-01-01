"""A PR built on top of unmerged work shows only its own changes (tangentswarm #164).

Platform PR #614 was built on the work branch but targeted main, so GitHub showed 636
commits and 779 changed files, of which only 27 commits were its own. Codex reviewed the
whole work branch seven times, and no reader could tell what the PR changed.

Two parts:

1. The launchers (launcher.Launcher, tslaunch.TSLauncher). An issue whose body has a line
   "Builds on #X" (or "Depends on #X"), where #X is an open PR of the same repo, is launched
   on X's branch: the start commit goes on origin/<X's branch>, the draft PR targets that
   branch, and the PR body says "Builds on #X" with a link that compares against that branch.
   So the new PR shows only its own commits and files. When X merges and GitHub deletes its
   branch, GitHub moves the PR's base to main. The merge checks still refuse a PR whose base
   is not main, so a stacked PR never merges into the wrong branch.

2. The merge check (advance.minbot_check, which hr-gate condition 4 also runs, and
   p6merge.problems). Its own commits are the first-parent chain from the head back to the
   launcher's start commit ("Start #N" or "Start work on <repo> #N"). A PR with at least
   MIN_FOREIGN commits that are not its own, and at least RATIO times as many commits as its
   own, fails with kind 'stacked'. A PR with no start commit in its last 100 commits is not
   judged (no flag): its own commits are not known.
"""
import os
import re
from .runners import TEST_RULE  # tangentswarm #746

RATIO = float(os.environ.get('SWARM_STACKED_RATIO', '3'))
MIN_FOREIGN = int(os.environ.get('SWARM_STACKED_MIN', '10'))

# The GraphQL fields the check reads (an alias: CODEX_FIELDS already reads commits(last:1)).
FIELDS = ("stackCommits: commits(last:100){totalCount nodes{commit{oid messageHeadline "
          "parents(first:1){totalCount nodes{oid}}}}} changedFiles")

# launcher.Launcher.branch: "Start #N"; tslaunch.TSLauncher.start_message: "Start work on <name> #N"
START_RE = re.compile(r'^Start (?:work on \S+ )?#\d+\s*$')
# "Builds on #12", "Depends on tangentcode/platform#12", at the start of a line of the issue body
BUILDS_ON_RE = re.compile(r'(?im)^[\s>*-]*(?:builds|built|depends)\s+on\s+(?:([\w.-]+/[\w.-]+))?#(\d+)\b')


# -- 1. the launchers -------------------------------------------------------------------------

def builds_on(spec, repo):
    """The PR number that the issue body spec says it builds on, or None. A reference to
    another repo is ignored: a PR can only target a branch of its own repo."""
    for m in BUILDS_ON_RE.finditer(spec or ''):
        if m.group(1) and m.group(1).lower() != repo.lower():
            continue
        return int(m.group(2))
    return None


def parent_branch(read, repo, pr):
    """The head branch of PR pr of repo when it is open and its branch is in repo, else None.
    read(path) -> the parsed JSON of `gh api <path>`, or None."""
    d = read(f'repos/{repo}/pulls/{int(pr)}') or {}
    head = d.get('head') or {}
    if d.get('state') != 'open' or ((head.get('repo') or {}).get('full_name') or '').lower() != repo.lower():
        return None
    return head.get('ref') or None


def body_note(repo, pr, branch, own_branch):
    """The PR body lines of a PR launched on PR #pr's branch."""
    return (f"Builds on #{pr} (`{branch}`). This PR targets that branch, so it shows only its own "
            f"commits and files. Its own changes: https://github.com/{repo}/compare/{branch}...{own_branch}")


# -- 2. the merge check -----------------------------------------------------------------------

def own_commits(d):
    """The number of PR d's own commits (the start commit and each commit after it on the
    first-parent chain from the head), or None when the start commit is not in the read."""
    nodes = ((d.get('stackCommits') or {}).get('nodes')) or []
    by = {}
    for x in nodes:
        c = x.get('commit') or {}
        parents = ((c.get('parents') or {}).get('nodes')) or []
        by[c.get('oid')] = (c.get('messageHeadline') or '', parents[0].get('oid') if parents else None)
    cur, n, seen = d.get('headRefOid'), 0, set()
    while cur in by and cur not in seen:
        seen.add(cur)
        n += 1
        headline, cur_parent = by[cur]
        if START_RE.match(headline):
            return n
        cur = cur_parent
    return None


def problem(d, base='main', ratio=None, min_foreign=None):
    """Why PR d is stacked on unmerged work, or None. d: a read with FIELDS and baseRefName.
    Only a PR that targets base is judged: a PR that targets its parent's branch shows only
    its own commits already."""
    ratio = RATIO if ratio is None else ratio
    min_foreign = MIN_FOREIGN if min_foreign is None else min_foreign
    if (d.get('baseRefName') or base) != base:
        return None
    total = int((d.get('stackCommits') or {}).get('totalCount') or 0)
    own = own_commits(d)
    if not own or total - own < min_foreign or total < ratio * own:
        return None
    files = d.get('changedFiles')
    return (f"stacked on unmerged work: {total} commits"
            + (f" and {files} changed files" if files is not None else '')
            + f" against {base}, but only {own} are its own")


def rework_text(repo, n, head, why, base='main'):
    """The feedback for a PR that problem() flags."""
    return (f"Coordinator: #{n} cannot leave Auto Review: your head {head[:8]} is {why}. Reviewers and "
            f"Codex see all of those commits. Make the PR show only its own changes. Either put only your "
            f"own commits on origin/{base} (a new local branch from origin/{base}, then git cherry-pick each "
            f"commit you wrote, oldest first). {TEST_RULE} Then push it to this branch with "
            "--force-with-lease. Or, when the PR really needs "
            f"that unmerged work, set its base to the branch of the PR it builds on "
            f"(gh api -X PATCH repos/{repo}/pulls/{n} -f base=<that branch>) and write 'Builds on #<that PR>' "
            "in the PR body. Then report the new head.")
