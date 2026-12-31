"""swarm-label-sync: labels and milestones on the swarm boards' PRs (Michal 2026-11-14 7:21-7:23 PM ET).

tangentswarm #220: any board's repo (--repo OWNER/NAME, default tangentcode/platform). The
card rules use that repo's board: its project number and its own option ids.

Rules:
  - Bots never invent labels. The bot labels MinBot-passed and swarm are retired (RETIRED):
    no tool writes them, and no gate needs them.
      hr-gate condition 4 runs the MinBot check on the head (advance.minbot_check,
      tangentswarm #154); no label and no comment.
      "Assigned to the swarm" (active-gate) is the board's card in Active or a later column
      (assigned_by_card), matched by that board's option ids.
  - A PR inherits the labels (fast-track, priority, ...) and the milestone of every issue it
    fixes (closingIssuesReferences). Only labels that a HUMAN put on the issue are copied:
    the last LabeledEvent for the label must come from a User that is not a bot account.
    The exception is fast-track (board.is_fast_track, tangentswarm #155): it is copied no matter
    who put it on the issue, because the pick order and the fast-track gates read it from the
    PR. A bot (minbot, MethBot) often adds it, for example when Michal opens an issue through
    minbot. Sync only adds. It never removes a label and never replaces a milestone.

    swarm-label-sync N [N...] [--repo R] [--apply]   sync these PRs (dry run without --apply)
    swarm-label-sync --sweep [--repo R] [--apply]    every open PR in the repo
    swarm-label-sync event NAME [--apply] < JSON
                                            webhook: a pull_request opened, reopened,
                                            ready_for_review or edited (body changed: the
                                            closing links may have changed) syncs that PR
Writes go through minbot (the MinBot app token). minbot has no milestone command, so a
milestone is reported ("milestone: needs ...") and not written.
Exit 0 = done, 2 = error.
"""
import argparse
import json
import os
import sys

from . import board, localcfg, proc

REPO = localcfg.MAIN_REPO
MINBOT = os.environ.get('SWARM_MINBOT', 'minbot')
RETIRED = {'minbot-passed', 'swarm'}  # bot-made labels: never copied, never written
# `swarm` on an issue of a tracking-only board opts it in (tracking.py, #1017). Its PR follows the issue: no copy.
BOT_LOGINS = {localcfg.MINBOT_LOGIN, 'github-actions', 'chatgpt-codex-connector'}
# Active, In Progress and every later column: the swarm owns the issue (option ids only).
ASSIGNED_COLS = (board.ACTIVE, board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.NEEDS_INPUT, board.READY,
                 board.STAGING, board.HUMAN_REVIEW)


def assigned_options(b=None):
    """The option ids of the assigned columns of board b (default: Project 4)."""
    b = b or board.DEFAULT
    return {b.option[c] for c in ASSIGNED_COLS if b.option.get(c)}


ASSIGNED_OPTIONS = assigned_options()
PROJECT_NUMBER = board.DEFAULT.number

ISSUE_FIELDS = """number labels(first:50){nodes{name}} milestone{number title}
 timelineItems(last:100, itemTypes:[LABELED_EVENT]){nodes{...on LabeledEvent{actor{__typename login} label{name}}}}"""
PR_FIELDS = f"""number state labels(first:50){{nodes{{name}}}} milestone{{number title}}
 closingIssuesReferences(first:10){{nodes{{{ISSUE_FIELDS}}}}}"""


def assigned_by_card(project_items, b=None):
    """(ok, why): the issue's card on board b (default Project 4) is in Active or a later
    column (b's option ids)."""
    b = b or board.DEFAULT
    opts = assigned_options(b)
    for it in (project_items or {}).get('nodes') or []:
        if ((it.get('project') or {}).get('number')) != b.number:
            continue
        val = it.get('fieldValueByName') or {}
        col = board.column(val)
        if val.get('optionId') in opts:
            return True, f"Project {b.number} card in {col}"
        return False, f"Project {b.number} card in {col or 'no column'} (needs Active or later)"
    return False, f'no Project {b.number} card'


def is_bot(actor):
    login = (actor or {}).get('login') or ''
    return ((actor or {}).get('__typename') != 'User' or login.endswith('[bot]')
            or login.lower() in BOT_LOGINS)


def human_labels(issue):
    """Labels on the issue now whose last LabeledEvent came from a human (not RETIRED)."""
    now = {l['name'] for l in (issue.get('labels') or {}).get('nodes') or []}
    last = {}
    for e in (issue.get('timelineItems') or {}).get('nodes') or []:
        name = (e.get('label') or {}).get('name')
        if name:
            last[name] = e.get('actor')
    return sorted(n for n in now if n in last and not is_bot(last[n]) and n.lower() not in RETIRED)


def fast_track_labels(issue):
    """The fast-track labels on the issue now, whoever added them (tangentswarm #155)."""
    return sorted(l['name'] for l in (issue.get('labels') or {}).get('nodes') or []
                  if board.is_fast_track([l.get('name') or '']))


def copy_labels(issue):
    """The labels a PR that fixes this issue inherits: human labels and fast-track."""
    return sorted(set(human_labels(issue)) | set(fast_track_labels(issue)))


def missing_fast_track(own, closing):
    """The fast-track label names on the closing issues (closing: [label names]) that the PR
    (own: its label names) lacks. Empty when the PR has any fast-track label already, so a
    variant spelling on the PR is never doubled. A pure check on a board snapshot."""
    if board.is_fast_track(own or ()):
        return []
    return sorted({n for n in closing or () if board.is_fast_track([n])})


def plan(pr):
    """(labels to add, milestone to set or None, notes) for one PR. Only adds."""
    have = {l['name'] for l in (pr.get('labels') or {}).get('nodes') or []}
    add, notes, miles = [], [], []
    for issue in (pr.get('closingIssuesReferences') or {}).get('nodes') or []:
        for name in copy_labels(issue):
            if board.is_fast_track([name]) and board.is_fast_track(list(have) + add):
                continue  # the PR has a fast-track label already: no second spelling
            if name not in have and name not in add:
                add.append(name)
        m = issue.get('milestone')
        if m and m['number'] not in [x['number'] for x in miles]:
            miles.append(m)
    milestone = None
    if miles and not pr.get('milestone'):
        milestone = miles[0]
        if len(miles) > 1:
            notes.append('issues have milestones ' + ', '.join(m['title'] for m in miles)
                         + f"; using {milestone['title']}")
    elif miles and pr['milestone']['number'] not in [m['number'] for m in miles]:
        notes.append(f"keeps its milestone {pr['milestone']['title']} (never replaced)")
    return add, milestone, notes


def event_pr(name, payload):
    """The PR number a webhook event should sync, or None."""
    if name != 'pull_request':
        return None
    act = payload.get('action')
    if act in ('opened', 'reopened', 'ready_for_review') or (
            act == 'edited' and 'body' in (payload.get('changes') or {})):
        return (payload.get('pull_request') or {}).get('number')
    return None


class Sync:
    def __init__(self, apply=False, out=print, gql=None, run=None, repo=None, only=None):
        """only: a test on a list of label names; when given, only the labels it passes are
        written, and no milestone is reported (the cascade's fast-track pass, #155)."""
        self.apply, self.out, self.only = apply, out, only
        self.repo = repo or REPO
        self.gql = gql or self._gql
        self.run = run or self._run

    @staticmethod
    def _gql(q):
        r = proc.sh('gh', 'api', 'graphql', '-f', f'query={q}', who='swarm-label-sync')
        return json.loads(r.stdout)['data']

    def _run(self, *args):
        argv = [MINBOT, *(['--apply'] if self.apply else []), *map(str, args)]
        r = proc.sh(*argv, check=False, who='swarm-label-sync')
        if r.returncode:
            raise RuntimeError(f"minbot {' '.join(map(str, args[:3]))} failed: {(r.stderr or r.stdout).strip()[:200]}")

    def prs(self, numbers):
        owner, name = self.repo.split('/')
        parts = ' '.join(f'p{int(n)}: pullRequest(number:{int(n)}){{{PR_FIELDS}}}' for n in numbers)
        data = self.gql(f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}')['repository']
        return [v for v in data.values() if v]

    def open_prs(self):
        owner, name = self.repo.split('/')
        out, cursor = [], None
        while True:
            after = f', after:"{cursor}"' if cursor else ''
            q = (f'query{{repository(owner:"{owner}",name:"{name}"){{pullRequests(states:OPEN, first:25{after})'
                 f'{{pageInfo{{hasNextPage endCursor}} nodes{{{PR_FIELDS}}}}}}}}}')
            page = self.gql(q)['repository']['pullRequests']
            out += page['nodes']
            if not page['pageInfo']['hasNextPage']:
                return out
            cursor = page['pageInfo']['endCursor']

    def sync(self, pr):
        n = pr['number']
        add, milestone, notes = plan(pr)
        if self.only:
            add, milestone, notes = [x for x in add if self.only([x])], None, []
        verb = 'added' if self.apply else 'would add'
        if add:
            self.run('label', 'add', n, *add, '--repo', self.repo)
            self.out(f"#{n}: {verb} {', '.join(add)}")
        if milestone:
            self.out(f"#{n}: milestone: needs {milestone['title']} (minbot has no milestone command; not written)")
        for note in notes:
            self.out(f"#{n}: {note}")
        return bool(add or milestone)

    def main(self, numbers=None, sweep=False):
        prs = self.open_prs() if sweep else self.prs(numbers)
        changed = sum(self.sync(p) for p in prs if p.get('state', 'OPEN') == 'OPEN')
        self.out(f"label-sync: {len(prs)} PR(s) read, {changed} need a change"
                 + ('' if self.apply else ' (dry run)'))
        return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-label-sync', description=__doc__.split('\n', 1)[0])
    ap.add_argument('args', nargs='*', help="PR numbers, or: event NAME")
    ap.add_argument('--sweep', action='store_true', help='every open PR in the repo')
    ap.add_argument('--repo', default=REPO, help=f'the PR repo, on any swarm board (default {REPO})')
    ap.add_argument('--apply', action='store_true', help='write (default: dry run)')
    a = ap.parse_args(argv)
    try:
        if a.args[:1] == ['event']:
            payload = json.load(sys.stdin)
            n = event_pr(a.args[1] if len(a.args) > 1 else '', payload)
            if not n:
                print('skip: this event does not change the closing links')
                return 0
            repo = ((payload.get('repository') or {}).get('full_name')) or a.repo  # #220: the event's repo
            if board.for_repo(repo) is None:
                print(f'skip: {repo} is not on a swarm board')
                return 0
            return Sync(apply=a.apply, repo=repo).main([n])
        nums = [int(x) for x in a.args if x.isdigit()]
        if not nums and not a.sweep:
            ap.error('give PR numbers or --sweep')
        if board.for_repo(a.repo) is None:
            ap.error(f'{a.repo} is not on a swarm board')
        return Sync(apply=a.apply, repo=a.repo).main(nums, sweep=a.sweep)
    except (RuntimeError, OSError, ValueError, KeyError) as e:
        print(f"swarm-label-sync error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
