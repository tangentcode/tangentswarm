"""swarm-sanity: the sanity check (tangentswarm #43). Deterministic, no LLM.

Michal (issue #43): "check on board-change events, at server startup, and once an hour as a
backstop. No 5-minute polling." and "name this the sanity check and document exactly what it
checks each hour (the board column rules from workflow.md, plus no two Claudes in one
worktree, plus any later additions). On each finding: tell swarmbot, and open an incident
ticket on the methodology board (Project 6)."

The checks (each one has a rule id; docs/sanity-check.md is the full list):

  no-status              an open card with an empty Status
  unknown-column         a column that workflow.md does not name (one finding per column)
  pr-in-issue-column     an open PR in Inbox, Discuss, Triage, Backlog or Active
  issue-in-pr-column     an open issue in a PR column (In Progress .. Blocked, Done;
                         an issue with the `blocked` label may wait in Blocked: #432),
                         except Needs Input and Canceled (an open issue may stay in
                         Canceled: #753)
  issue-in-needs-input   an open issue in Needs Input (#82: with no PR it goes in Triage or
                         Discuss; with a PR, the PR goes in Needs Input and the issue in Active)
  issue-not-active       an issue in Inbox, Discuss, Triage or Backlog that an open flow-column
                         PR closes (#82: an issue moves to Active as soon as its PR is made;
                         not an issue with the work2 or the `blocked` label: #607)
  open-pr-in-done        an open PR in Done (Done holds merged PRs)
  open-pr-in-canceled    an open PR in Canceled (Canceled holds closed PRs)
  not-draft              a ready PR in In Progress, Needs Input or Blocked (draft PRs only)
  draft                  a draft PR in Auto Review, Ready, Merging or Human Review
  no-live-claude         an In Progress PR with no live Claude in a worktree on its branch
                         (not one that waits for a Claude: unstarted or a queued revive, #101;
                         a Claude parked in ~/var/claude-parked.tsv counts as live, #261; so
                         does a parked session that can be resumed, #219; never on a board with
                         flow = "manager": its bot runs its own workers, #220; not a PR that this
                         check saw in Needs Input in the last SANITY_NI_GRACE s, and not a
                         platform PR while the platform start hold is on, #286; not a PR
                         that the idle sweep records as waiting for a worker slot or whose
                         launch it queued, until the wait passes SWARM_SWEEP_WAIT_MAX_HOURS, #610;
                         nor a PR whose own launch (a rework start) waits in the tslaunch held
                         queue or the spool, within that limit, #688; nor a PR that has the
                         `cloud` label, or that closes an issue with it: a cloud run has no
                         Claude, worktree or parked session on this host, #1046)
  active-work2           an Active issue with the work2 label
  active-pr-count        an Active issue without exactly one open PR in a flow column
  flow-pr-active-count   a flow-column PR that does not belong to exactly one Active issue
                         (not when an issue rule above already reports its issue card)
  duplicate-claudes      two or more live Claudes in one git worktree
  exit-menu              a Claude in the agents tmux session that sits on its /exit menu
                         'Background work is running' (tangentswarm #366): it is blocked, not
                         idle, and nothing reaches it
  unit-source            a swarm user unit (or its process) that does not import tangentswarm
                         from flow-live (methodology #84; tangentswarm.unitcheck)
  test-slot              a test-slot lease held longer than its max (TEST_SLOT_MAX_SECONDS), or
                         held by a job whose owner tmux pane is gone (tangentswarm #405;
                         tangentswarm.testslot.findings)
  blocked-pr-issue       an open PR with the `blocked` label when no issue it closes has the label
                         (tangentswarm #590; tangentswarm.blocked.label_findings)
  blocked-no-link        an open issue with the `blocked` label and no open native "Blocked by"
                         link (tangentswarm #590), unless its comment holds it on an open PR that
                         no link can name (tangentswarm #1047) or on a condition outside GitHub
                         (tangentswarm #1048)

Deferred (#82, #1012) is a valid hold column on every board: work that the team put off on
purpose. A card in Deferred is never a finding. A PR in Deferred still counts as
the PR of its Active issue (active-pr-count), and an issue in Deferred still owns its PR
(flow-pr-active-count).

Project 4 is read from the shared board snapshot (boardcache), with issues and PRs, so every
rule runs there. The other boards (Project 6) are read with boards.open_prs: open PRs only,
so the issue rules do not run there. The units are read with systemctl --user; when that read
fails, it goes in failed as 'units', like a board that is not read.

A finding is reported only when it is still there SANITY_GRACE s after it was first seen
(a card move and its draft flip, or a Claude start, are not one atomic step). Then one
swarmbot alert per pass for the new findings, and one incident ticket per
pass that lists all its new findings (#82: one report per run, not one per finding;
alerts.incident: methodology, Project 6, at most INCIDENTS_PER_HOUR an hour; a capped or
failed ticket is tried again on the next pass, with the same key so that it reuses an issue it
already opened, and after a GitHub rate limit not before the reset, tangentswarm #333). A finding is told and filed once only. A
finding that goes away is forgotten; if it comes back later, it is new again. A told or filed
finding is kept SANITY_FORGET s after it goes away (tangentswarm #399): a short board read can
drop it for one pass, and when it comes back it is not reported again.

    swarm-sanity            dry run: print every finding and what --apply would do now
    swarm-sanity --apply    file the incident ticket and tell swarmbot
    swarm-sanity --json     the findings as JSON
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from . import board, localcfg

GRACE = int(os.environ.get('SANITY_GRACE', '600'))
# tangentswarm #286: a PR that left Needs Input waits for its resume; this long it is not stuck
NI_GRACE = int(os.environ.get('SANITY_NI_GRACE', '3600'))
EVERY = int(os.environ.get('SANITY_EVERY', '3600'))
# tangentswarm #568: s between two runs for a board change (findings have a 600 s grace anyway)
CHANGE_GAP = int(os.environ.get('SANITY_CHANGE_GAP', '300'))
RETRY = int(os.environ.get('SANITY_RETRY', '600'))
# tangentswarm #399: a told or filed finding that goes away is kept this long. A short or
# failed board read can drop every finding for one pass; when they come back, they are the
# same findings, not new ones (methodology #286 and #288).
FORGET = int(os.environ.get('SANITY_FORGET', '21600'))
WORK2 = 'work2'

ISSUE_COLS = (board.INBOX, board.DISCUSS, board.TRIAGE, board.BACKLOG, board.ACTIVE)
FLOW_COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.NEEDS_INPUT, board.READY, board.STAGING,
             board.HUMAN_REVIEW)
PR_COLS = FLOW_COLS + (board.DONE, board.CANCELED, board.BLOCKED)
DRAFT_COLS = board.DRAFT_COLS
READY_COLS = (board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.READY, board.STAGING, board.HUMAN_REVIEW)
BLOCKED_LABEL = 'blocked'  # tangentswarm #432: an issue with it may wait in Blocked
DEFERRED = board.DEFERRED  # #82, #1012: a valid hold column of every board (no option id in the config)

RULES = {
    'no-status': 'Each card must have a Status. Never leave the Status empty.',
    'unknown-column': 'The board columns are the ones in the Board columns table of workflow.md.',
    'pr-in-issue-column': 'Issues go in Inbox, Discuss, Triage, Backlog and Active; pull requests go in the '
                          'columns from In Progress to Blocked.',
    'issue-in-pr-column': 'An issue never goes in a pull-request column. An open issue never goes in Done. '
                          'An issue with the blocked label may wait in Blocked. An open issue may stay in Canceled.',
    'issue-in-needs-input': 'An issue in Needs Input with no PR goes in Triage (a simple question) or Discuss. '
                            'When the issue has a PR, the PR goes in Needs Input and the issue in Active.',
    'issue-not-active': 'An issue moves to Active as soon as its PR is made.',
    'open-pr-in-done': 'Done holds pull requests that are merged to main.',
    'open-pr-in-canceled': 'Canceled holds closed pull requests that will not merge.',
    'not-draft': 'In Progress, Needs Input and Blocked hold draft pull requests.',
    'draft': 'Auto Review holds pull requests that are marked ready; a draft does not go past In Progress.',
    'no-live-claude': 'In Progress holds draft pull requests that a worker works on now.',
    'active-work2': 'Active holds only issues without the work2 label.',
    'active-pr-count': 'An Active issue has exactly one open linked pull request in a flow column. '
                       'A pull request with the blocked label may wait in Blocked.',
    'flow-pr-active-count': 'A pull request in a flow column belongs to exactly one Active issue, or to several '
                            'that are linked as parent and child or have an approved combined scope.',
    'duplicate-claudes': 'One Claude per worktree.',
    'exit-menu': 'Nothing of a worker runs after its report (tangentswarm #307), so no Claude stays on '
                 "its /exit menu 'Background work is running'.",
    'unit-source': 'Every swarm service imports tangentswarm from the flow-live checkout '
                   '(methodology #84; swarm-unit-check).',
    'test-slot': 'A test-slot job ends when its command ends, and no lease outlives its max or its '
                 'worker (tangentswarm #405).',
    'blocked-pr-issue': 'A pull request may have the blocked label only when the issue it closes has it '
                        '(tangentswarm #590).',
    'blocked-no-link': 'An issue may have the blocked label only when it has an open "Blocked by" link to '
                       'another issue (tangentswarm #590), when its comment names an open pull request that '
                       'no link can name (tangentswarm #1047), or when a comment line "Blocked by: the condition" '
                       'names a condition that is not a GitHub issue or pull request (tangentswarm #1048).',
}
UNITS = 'units'  # the failed/unread key of the unit read (the boards use their project number)
MENUS = 'exit-menu'  # the failed/unread key of the tmux read of the /exit menus (#366)
SLOTS = 'test-slot'  # the failed/unread key of the test-slot lease read (#405)
LABELS = 'blocked-label'  # the failed/unread key of the read of the `blocked` items (#590)


def finding(rule, text, repo=None, n=None, scope=None, board_no=None):
    where = scope or (f"{repo}#{n}" if n is not None else f"project {board_no}")
    return dict(key=f"{rule}:{where}", rule=rule, repo=repo, n=n, board=board_no, text=text)


# -- cards ------------------------------------------------------------------------------------

def _labels(node):
    return {l['name'] for l in ((node or {}).get('labels') or {}).get('nodes') or []}


def cards_from_snap(snap, board_no=None):
    """Project 4 cards from the boardcache snapshot: [{kind, repo, n, col, draft, branch,
    labels, closes: [(n, labels)], route_labels}] for the open PRs and issues. route_labels (PRs):
    the labels of the PR and of every issue it closes, in any repo (boards.route_fields)."""
    from . import boardcache, boards, noissue
    board_no = board.DEFAULT.number if board_no is None else board_no
    out = []
    for it, c in boardcache.open_prs(snap):
        out.append(dict(board=board_no, kind='pr', repo=boardcache.REPO, n=c['number'], col=boardcache.col(it),
                        draft=bool(c.get('isDraft')), branch=c.get('headRefName'), labels=_labels(c),
                        closes=[(i['number'], _labels(i)) for i in boardcache.closes(c)],
                        route_labels=set(boards.route_fields(c)['review_labels']),
                        no_issue=noissue.exempt(c)))  # tangentswarm #576: a Dependabot PR
    for it, c in boardcache.open_issues(snap):
        out.append(dict(board=board_no, kind='issue', repo=boardcache.REPO, n=c['number'], col=boardcache.col(it),
                        draft=False, branch=None, labels=_labels(c), closes=[]))
    return out


def cards_from_board(gql, b):
    """Open PR cards of another board (boards.snapshot: the shared snapshot of boards.open_prs,
    tangentswarm #558; PRs only, no issue cards)."""
    from . import boards
    return [dict(board=b.number, kind='pr', repo=p['repo'], n=p['number'], col=col, draft=bool(p['draft']),
                 branch=p.get('branch'), labels=set(p.get('labels') or ()), closes=None,
                 route_labels=set(p.get('review_labels') or ()))
            for col, rows in boards.snapshot(gql, b).items() for p in rows]


# -- live Claudes -----------------------------------------------------------------------------

def worktree_root(cwd):
    """The git worktree (or checkout) that holds cwd: the nearest directory with a .git, or None."""
    p = Path((cwd or '').removesuffix(' (deleted)'))
    if not p.is_absolute():
        return None
    for q in (p, *p.parents):
        if (q / '.git').exists():
            return str(q)
    return None


def _text(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''


GH_RE = re.compile(r'github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$')


def _branch(ref):
    """The branch of a 'ref: refs/heads/x' (HEAD) or 'refs/heads/x' (head-name) line, or None."""
    ref = ref.removeprefix('ref:').strip()
    return ref[len('refs/heads/'):] or None if ref.startswith('refs/heads/') else None


def git_info(root):
    """(repo 'owner/name' of origin or None, branch or None) of a worktree, from its files
    (no git process). During a rebase the branch is the one that is rebased (#94)."""
    dot = Path(root) / '.git'
    gitdir = dot
    if dot.is_file():
        m = re.match(r'gitdir:\s*(.+)', _text(dot))
        if not m:
            return None, None
        gitdir = (Path(root) / m.group(1)).resolve()
    common = gitdir
    cd = _text(gitdir / 'commondir')
    if cd:
        common = (gitdir / cd).resolve()
    branch = _branch(_text(gitdir / 'HEAD'))
    if branch is None:  # #94: HEAD is detached during a rebase; head-name names the branch
        branch = _branch(_text(gitdir / 'rebase-merge' / 'head-name')) or \
            _branch(_text(gitdir / 'rebase-apply' / 'head-name'))
    repo, in_origin = None, False
    for line in _text(common / 'config').splitlines():
        s = line.strip()
        if s.startswith('['):
            in_origin = s.replace(' ', '') in ('[remote"origin"]',)
        elif in_origin and s.startswith('url'):
            m = GH_RE.search(s.split('=', 1)[-1].strip())
            repo = m.group(1) if m else None
    return repo, branch


def claude_pids(proc=Path('/proc'), uid=None):
    """The sorted pids of our live Claude processes, in any directory, idle or not. A Claude
    started by another Claude (a descendant) is part of that one, not a second Claude. The
    Claude cap counts these too (slots.claude_counts, tangentswarm #956)."""
    from . import livestate, registry
    table = livestate.procs(Path(proc), uid)
    ids = {pid for pid, p in table.items() if registry.classify_process(p['comm'], p['cmd']) == 'claude'}

    def nested(pid):
        seen, q = set(), table[pid]['ppid']
        while q in table and q not in seen:
            if q in ids:
                return True
            seen.add(q)
            q = table[q]['ppid']
        return False
    return [pid for pid in sorted(ids) if not nested(pid)]


def live_claudes(proc=Path('/proc'), uid=None, info=git_info):
    """[{pid, cwd, root, repo, branch}] of our live Claude processes (claude_pids)."""
    out = []
    for pid in claude_pids(proc, uid):
        try:
            cwd = os.readlink(Path(proc) / str(pid) / 'cwd')
        except OSError:
            continue
        root = worktree_root(cwd)
        repo, branch = info(root) if root else (None, None)
        out.append(dict(pid=pid, cwd=cwd, root=root, repo=repo, branch=branch))
    return out


PARKED_TSV = Path.home() / 'var' / 'claude-parked.tsv'


def parked_claudes(path=None, info=git_info):
    """[{pid: None, cwd, root, repo, branch, parked: True}] of the Claudes that swarm-park-idle
    parked in path (~/var/claude-parked.tsv; tangentswarm #261). A parked Claude is resumed with
    swarm-wake, so it counts as live for no-live-claude. The file is a log: a row is never
    removed. So a row counts only while its worktree still exists and is still on the branch
    of the row; the repo comes from that worktree, not from the bare PR number of the row."""
    try:
        lines = Path(path or PARKED_TSV).read_text().splitlines()
    except OSError:
        return []
    out, seen = [], set()
    for line in lines[1:]:
        cols = line.split('\t')
        if len(cols) < 6 or not cols[4] or not cols[5]:
            continue
        cwd, branch = cols[4], cols[5]
        root = worktree_root(cwd)
        if not root:
            continue
        repo, now = info(root)
        if now != branch or (root, branch) in seen:
            continue
        seen.add((root, branch))
        out.append(dict(pid=None, cwd=cwd, root=root, repo=repo, branch=branch, parked=True))
    return out


# -- Needs Input exits and the start hold (tangentswarm #286) ---------------------------------

# The start hold holds the starts of these repos only ([start_hold] repos; default: the staged repo).
HOLD_REPOS = localcfg.words('start_hold', 'repos', default=(board.PLATFORM_REPO,))


def start_hold_path():
    """The platform start hold file (~/.config/tangentswarm/platform-start.hold, or
    $SWARM_START_HOLD). Read at call time: tests move HOME."""
    return Path(os.environ.get('SWARM_START_HOLD') or
                Path.home() / '.config' / 'tangentswarm' / 'platform-start.hold')


def start_held():
    """True while the platform start hold is on (swarm-advance and swarm-phaser-queue start no
    platform Claude then): an In Progress platform PR with no Claude waits, it is not stuck."""
    try:
        return start_hold_path().exists()
    except OSError:
        return False


def _ni_key(repo, n):
    return f"{repo}#{n}"  # keyed by repo: platform #79 is not tangentswarm #79


def needs_input_seen(cards, now, record=False, path=None, grace=None):
    """{(repo, n)} of the PRs that this check saw in Needs Input in the last grace seconds
    (NI_GRACE), this pass included. A PR that just left Needs Input waits for its resume, so
    no-live-claude does not flag it yet. record: save this pass's Needs Input PRs in the state
    file (sanity.json, key needs_input), under its lock; a dry run reads it and writes nothing.
    A PR keeps its latest time, so a late or repeated pass never moves a time back."""
    grace = NI_GRACE if grace is None else grace
    path = path or state_path()
    with _locked(path) as d:
        seen = {k: float(t) for k, t in (d.get('needs_input') or {}).items()}
        for c in cards:
            if c['kind'] == 'pr' and c['col'] == board.NEEDS_INPUT:
                k = _ni_key(c['repo'], c['n'])
                seen[k] = max(now, seen.get(k, now))
        seen = {k: t for k, t in seen.items() if now - t < grace}
        if record:
            d['needs_input'] = seen
            _save(path, d)
    out = set()
    for k in seen:
        repo, _, n = k.rpartition('#')
        if n.isdigit():
            out.add((repo, int(n)))
    return out


# -- the rules --------------------------------------------------------------------------------

def menu_findings(menus):
    """exit-menu findings (tangentswarm #366) from exitmenu.on_menu_panes rows."""
    out = []
    for m in menus or ():
        where = ' '.join(x for x in (m.get('repo') or '', m.get('branch') or m.get('cwd') or '') if x)
        out.append(finding('exit-menu', f"the Claude in tmux pane {m['pane']} (window {m['window']}"
                                        f"{', ' + where if where else ''}) sits on its /exit menu "
                                        "'Background work is running': it is blocked, not idle; the park "
                                        "step answers it when only watchers run or the worktree is clean and "
                                        "pushed, else answer it by hand",
                           m.get('repo') or None, scope=f"{m['pane']}:{m['window']}:{m.get('cwd') or ''}",
                           board_no=MENUS))
    return out


def slot_findings(rows, now):
    """test-slot findings (tangentswarm #405) from testslot.findings rows: one per lease."""
    from . import testslot
    return [finding('test-slot', f"{testslot.describe(lease, now)}: {' '.join(why)}; the watchdog releases "
                                 "it when it is past its max and its owner pane is gone",
                    scope=f"slot-{lease['slot']}:{lease.get('unit')}", board_no=SLOTS)
            for lease, why in rows or ()]


def label_findings(rows):
    """blocked-pr-issue and blocked-no-link findings (tangentswarm #590) from
    blocked.label_findings rows: one per item, keyed by owner/repo#n."""
    return [finding(r['rule'], r['text'], r['repo'], r['n'], board_no=LABELS) for r in rows or ()]


def read_labels(g):
    """The blocked.label_findings rows, read now (GitHub: one search, and the blockers of each
    `blocked` issue through the blockers cache)."""
    from . import blocked
    return blocked.label_findings((g or {}).get('gql'))


def check(cards, claudes, hold_issues=(), hold_prs=(), parked=(), left_ni=(), held=False, combined=(),
          cloud=None):
    """[finding] for the cards and the live Claudes. hold_issues: {(repo, n)} of issues with
    a launch in flight (Active before its draft PR); hold_prs: {(repo, n)} of PRs whose Claude
    is starting now. Keyed by repo (Codex on PR #79: platform #79 must not hold tangentswarm #79).
    parked: {(repo name, branch)} of the parked sessions that can be resumed (tangentswarm #219,
    methodology workflow.md "Park a worker session"): each counts as a live worker. None: the
    parked record was not read, so no-live-claude is not checked in this pass.
    left_ni: {(repo, n)} of PRs seen in Needs Input in the last NI_GRACE s (#286). held: the
    platform start hold is on (#286): a platform PR waits for its start, it is not stuck.
    combined: {(repo, n)} of the PRs that may close several Active issues (combined_prs, #988).
    cloud(card): True when the PR has a cloud worker (cloud_test, #1054); asked only before a finding."""
    out, unknown = [], {}
    for c in cards:
        what = f"{'PR' if c['kind'] == 'pr' else 'issue'} {c['repo']}#{c['n']}"
        col = c['col']

        def add(rule, text):
            out.append(finding(rule, f"{what} {text}", c['repo'], c['n'], board_no=c['board']))
        if not col:
            add('no-status', 'has an empty Status')
            continue
        if col == DEFERRED:
            continue  # #82, #1012: never flag a card in Deferred
        if col not in board.COLUMNS:
            unknown.setdefault((c['board'], col), []).append(f"{c['repo']}#{c['n']}")
            continue
        if c['kind'] == 'issue':
            if col == board.NEEDS_INPUT:
                continue  # issue-in-needs-input, in _active_rules (it needs the PRs)
            if _waits_blocked(c):
                continue  # tangentswarm #432: it waits in Blocked for its blockers
            if col == board.CANCELED:
                continue  # tangentswarm #753: canceled on purpose and left open
            if col not in ISSUE_COLS:
                add('issue-in-pr-column', f"is an open issue in {col}")
            continue
        if col in ISSUE_COLS:
            add('pr-in-issue-column', f"is in {col}, an issue column")
        elif col == board.DONE:
            add('open-pr-in-done', 'is open but in Done')
        elif col == board.CANCELED:
            add('open-pr-in-canceled', 'is open but in Canceled')
        elif col in DRAFT_COLS and not c['draft']:
            add('not-draft', f"is in {col} but is not a draft")
        elif col in READY_COLS and c['draft']:
            add('draft', f"is in {col} but is a draft")
    for (b, col), names in sorted(unknown.items()):
        out.append(finding('unknown-column', f"column {col} of project {b} is not in workflow.md; it holds "
                                             f"{len(names)} open card(s): {', '.join(sorted(names)[:10])}"
                                             f"{' ...' if len(names) > 10 else ''}", scope=f"project {b}:{col}",
                           board_no=b))
    out += _claude_rules(cards, claudes, hold_prs, parked, left_ni, held, cloud)
    out += _active_rules(cards, hold_issues, combined)
    return sorted(out, key=lambda f: f['key'])


def _repo_name(repo):
    """The name part of 'owner/name', lower case (GitHub names are not case sensitive), or None."""
    return repo.rsplit('/', 1)[-1].lower() if repo else None


def _cloud(card):
    """True when the PR card, or an issue it closes, has the `cloud` label (tangentswarm #1046)."""
    from . import workeragent
    return workeragent.is_cloud(set(card.get('labels') or ()) | set(card.get('route_labels') or ()))


def cloud_test(gql, failed=None):
    """cloud(card) for check: the shared check of cloudworkers (tangentswarm #1054). It also sees an
    Agent field that names the cloud, which the card does not hold. A read that fails is no finding in
    this pass, and the error goes in failed['cloud']: the pass runs again."""
    from . import cloudworkers

    def cloud(c):
        try:
            return bool(cloudworkers.cloud_worker(c['repo'], c['n'], gql))
        except Exception as e:
            if failed is None:
                raise
            failed['cloud'] = f"{c['repo']}#{c['n']}: {type(e).__name__}: {str(e)[:200]}"
            return True
    return cloud


def _claude_rules(cards, claudes, hold_prs, parked=(), left_ni=(), held=False, cloud=None):
    out = []
    by_root = {}
    for c in claudes:
        if c.get('root') and not c.get('parked'):  # #261: a parked Claude is not a second one
            by_root.setdefault(c['root'], []).append(c)
    for root, cs in sorted(by_root.items()):
        if len(cs) > 1:
            pids = ', '.join(str(c['pid']) for c in cs)
            out.append(finding('duplicate-claudes', f"{len(cs)} live Claudes in the worktree {root}: pids {pids}",
                               scope=root))
    # #94: compare by repo name, not owner/name: a moved repo or a stale origin (tangentstorm/x
    # for tangentcode/x) must not hide a live Claude
    live = {(_repo_name(c.get('repo')), c.get('branch')) for c in claudes if c.get('branch')}
    if parked is None:  # #219: the parked record was not read: no orphan can be told apart
        return out
    live |= {(_repo_name(r), b) for r, b in parked if b}  # #219: a parked session is a live worker
    # tangentswarm #168: a Claude on a speculative copy <branch>-v38 runs in the worktree named after
    # its PR's branch (~/ver/<repo>.<branch slug>, it never changes): it is that PR's live worker
    from .stophook import branch_slug, folder_slug
    live |= {(_repo_name(c.get('repo')), folder_slug(c.get('root') or c.get('cwd'))) for c in claudes
             if folder_slug(c.get('root') or c.get('cwd'))}
    for c in cards:
        if c['kind'] != 'pr' or c['col'] != board.IN_PROGRESS or (c['repo'], c['n']) in hold_prs:
            continue
        b = board.by_number(c.get('board'))
        if b is not None and b.manager:  # tangentswarm #220: the manager bot's workers are not swarm workers
            continue
        if (c['repo'], c['n']) in left_ni:  # #286: it just left Needs Input; its resume can take a while
            continue
        if held and c['repo'] in HOLD_REPOS:  # #286: the start hold keeps its Claude from starting
            continue
        if _cloud(c):  # #1046: its worker runs in a cloud, also one that the swarm did not start
            continue
        keys = {c['branch'], branch_slug(c['branch'])}
        if not any((_repo_name(c['repo']), k) in live or (None, k) in live for k in keys) \
                and not (cloud and cloud(c)):
            out.append(finding('no-live-claude', f"PR {c['repo']}#{c['n']} is in In Progress but no live Claude "
                                                 f"runs in a worktree on its branch {c['branch']}, and it has "
                                                 "no parked session to resume",
                               c['repo'], c['n'], board_no=c['board']))
    return out


def _waits_blocked(card):
    """True when the card waits in Blocked with the blocked label (tangentswarm #432, #478)."""
    return card['col'] == board.BLOCKED and BLOCKED_LABEL in (card.get('labels') or ())


def _owners(cards):
    """The issue keys (board, repo, n) in Active, or in a column that still owns its PR (#82)."""
    return {(c['board'], c['repo'], c['n']) for c in cards if c['kind'] == 'issue'
            and c['col'] in (board.ACTIVE, DEFERRED)}


def combined_prs(cards, gql, failed=None):
    """{(repo, n)} of the flow PRs with two or more Active issues that may keep them all
    (tangentswarm #988, combined.py). Each such PR is read now and judged by oneactive.judge, so
    this check and the fixer always agree. A PR whose read fails is in the set too (not known, so
    no finding in this pass), and the error goes in failed['combined']: the pass runs again."""
    from . import oneactive
    owners, out = _owners(cards), set()
    for p in cards:
        if p['kind'] != 'pr' or not p['closes'] or p['col'] not in FLOW_COLS:
            continue
        if sum((p['board'], p['repo'], i) in owners for i, labels in p['closes'] if WORK2 not in labels) < 2:
            continue
        try:
            pr = oneactive.read_pr(gql, p['repo'], p['n'])
            v = oneactive.judge(pr, board.by_number(p['board']), p['repo'],
                                approval=oneactive.approval_of(gql, pr, p['repo']))
            ok = v['kind'] == 'ok'
        except Exception as e:
            if failed is None:
                raise
            failed['combined'] = f"{p['repo']}#{p['n']}: {type(e).__name__}: {str(e)[:200]}"
            ok = True
        if ok:
            out.add((p['repo'], p['n']))
    return out


def _active_rules(cards, hold_issues, combined=()):
    """The Active rules, on boards with issue data (closes is not None). combined: combined_prs."""
    out = []
    prs = [c for c in cards if c['kind'] == 'pr' and c['closes'] is not None]
    issues = {(c['board'], c['repo'], c['n']): c for c in cards if c['kind'] == 'issue'}
    active = {k for k, c in issues.items() if c['col'] == board.ACTIVE}
    owners = _owners(cards)
    # issue key -> PR numbers: open (any column), counted (flow, Deferred: #82 addendum, or Blocked with
    # the blocked label: tangentswarm #478), flow
    open_by_issue, counted_by_issue, flow_by_issue = {}, {}, {}
    for p in prs:
        for i, _ in p['closes']:
            k = (p['board'], p['repo'], i)
            open_by_issue.setdefault(k, []).append(p['n'])
            if p['col'] in FLOW_COLS + (DEFERRED,) or _waits_blocked(p):
                counted_by_issue.setdefault(k, []).append(p['n'])
            if p['col'] in FLOW_COLS:
                flow_by_issue.setdefault(k, []).append(p['n'])
        if p['col'] not in FLOW_COLS:
            continue  # a Deferred or Blocked PR counts for its issue but is never a finding
        mine = [i for i, labels in p['closes'] if WORK2 not in labels]
        if p['closes'] and not mine:
            continue  # the PR of a work2 issue: no Active card
        if not p['closes'] and p.get('no_issue'):
            continue  # tangentswarm #576: a Dependabot PR needs no closing issue
        n_active = sum((p['board'], p['repo'], i) in owners for i in mine)
        if n_active == 0 and any((p['board'], p['repo'], i) in issues for i in mine):
            # its open issue card is in the wrong column: that card's finding says so; or the issue
            # has the blocked label (tangentswarm #607): its PR follows the hold to Blocked
            # (blocked.follow), and on a board without Blocked it waits where it is
            continue
        if n_active != 1 and not (n_active > 1 and (p['repo'], p['n']) in combined):
            which = ', '.join(f"#{i}" for i in mine) or 'no issue (no closing link)'
            out.append(finding('flow-pr-active-count', f"PR {p['repo']}#{p['n']} in {p['col']} closes {which}; "
                                                       f"{n_active} of them in Active (must be exactly 1)",
                               p['repo'], p['n'], board_no=p['board']))
    for k, c in sorted(issues.items()):
        if c['col'] == board.NEEDS_INPUT:
            got = sorted(open_by_issue.get(k, []))
            fix = (f"its PR ({', '.join(f'#{n}' for n in got)}) goes in Needs Input and the issue in Active" if got
                   else f'with no PR it goes in Triage (a simple question for {localcfg.HUMAN}) or Discuss')
            out.append(finding('issue-in-needs-input', f"issue {c['repo']}#{c['n']} is in Needs Input; {fix}",
                               c['repo'], c['n'], board_no=c['board']))
        elif (c['col'] in ISSUE_COLS and c['col'] != board.ACTIVE and WORK2 not in c['labels']
              and BLOCKED_LABEL not in c['labels']):  # tangentswarm #607: a held issue starts no worker
            got = sorted(flow_by_issue.get(k, []))
            if got:
                out.append(finding('issue-not-active', f"issue {c['repo']}#{c['n']} is in {c['col']} but has an open "
                                                       f"PR ({', '.join(f'#{n}' for n in got)}); it goes in Active",
                                   c['repo'], c['n'], board_no=c['board']))
    for k in sorted(active):
        c = issues[k]
        if WORK2 in c['labels']:
            out.append(finding('active-work2', f"issue {c['repo']}#{c['n']} is in Active with the work2 label",
                               c['repo'], c['n'], board_no=c['board']))
        got = counted_by_issue.get(k, [])
        if len(got) == 1 or (not got and (c['repo'], c['n']) in hold_issues):
            continue
        which = ', '.join(f"#{n}" for n in sorted(got)) or 'none'
        out.append(finding('active-pr-count', f"issue {c['repo']}#{c['n']} is in Active with {len(got)} open PRs "
                                              f"in a flow column, Deferred or Blocked ({which}; must be exactly 1)",
                           c['repo'], c['n'], board_no=c['board']))
    return out


# -- report: grace, swarmbot, incidents, dedupe -----------------------------------------------

def state_path():
    from . import alerts
    return Path(alerts.STATE).with_name('sanity.json')  # read at call time: tests move STATE


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                d = json.loads(path.read_text())
            except (OSError, ValueError):
                d = {}
            d.setdefault('open', {})
            yield d
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _save(path, d):
    tmp = path.with_name(f'.{path.name}.{os.getpid()}')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


def incident_what(fs, firsts):
    """The body of the one incident ticket of a pass (#82): every new finding, with its rule."""
    def stamp(t):
        return time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(t))
    rows = '\n'.join(f"{n}. {f['text']}.\n   Rule `{f['rule']}`: {RULES.get(f['rule'], '')} First seen "
                     f"{stamp(firsts[f['key']])}; finding key `{f['key']}`." for n, f in enumerate(fs, 1))
    return (f"The sanity check (tangentswarm #43) found {len(fs)} new finding(s) in one pass:\n\n{rows}\n\n"
            f"The rules are in methodology workflow.md and tangentswarm docs/sanity-check.md.")


def incident_title(fs):
    head = fs[0]['text'] + (f" (+{len(fs) - 1} more)" if len(fs) > 1 else '')
    return f"sanity: {len(fs)} finding(s): {head}"[:120]


def where(b):
    """How a failed/unread key reads in a line: 'project 6', or 'units'."""
    return f"project {b}" if isinstance(b, int) else str(b)


def _reported(r):
    """A finding record that was told, filed, or tried as a ticket (tangentswarm #399)."""
    return bool(r.get('told') or r.get('filed') or r.get('ikey'))


def report(findings, now, apply=False, alert=None, incident=None, path=None, grace=None, unread=(),
           forget=None):
    """Act on the findings of one pass. Returns (lines, next_due): next_due is when a pass
    must run again (a finding inside its grace, or a capped ticket), else None. A dry run
    (apply False) reads the state and never writes it, wakes no one and files nothing.
    unread: boards this pass could not read; their kept findings stay as they are (not
    resolved), and the pass runs again after RETRY.
    forget: how long a told or filed finding that went away is kept (default FORGET,
    tangentswarm #399). If it comes back in that time, it keeps its record (first seen, told,
    filed) and is not reported again. A finding that was not reported yet is dropped at once."""
    from . import alerts
    grace = GRACE if grace is None else grace
    forget = FORGET if forget is None else forget
    path = path or state_path()
    alert = alert or (lambda text, key, pr=None: alerts.alert(text, key=key, pr=pr))
    incident = incident or alerts.incident
    lines, due = [], []
    with _locked(path) as d:
        seen = d['open']
        now_keys = {f['key'] for f in findings}
        kept = {k: r for k, r in seen.items() if k not in now_keys and r.get('board') in unread}
        for k in sorted(set(seen) - now_keys - set(kept)):
            r = seen[k]
            gone = float(r.get('gone', now))
            if _reported(r) and now - gone < forget:  # tangentswarm #399: maybe a short read
                kept[k] = dict(r, gone=gone)
                if 'gone' not in r:
                    lines.append(f"gone (kept {forget} s in case it comes back): {r.get('text', k)}")
            else:
                lines.append(f"resolved: {r.get('text', k)}")
        for b in sorted(unread, key=str):
            due.append(now + RETRY)
            lines.append(f"{where(b)} not read; its findings are kept and the check runs again")
        def held(k):
            """The stored record of a finding seen now, without its gone mark; None (a new
            finding) when it was gone FORGET s or more (Codex on PR #400: a pass that did not
            run while it was gone, such as a stopped watchdog, must not keep it alive)."""
            r = seen.get(k)
            if r is None or ('gone' in r and now - float(r['gone']) >= forget):
                return None
            return {x: v for x, v in r.items() if x != 'gone'}
        recs = {f['key']: dict(held(f['key']) or {'first': now, 'told': False, 'filed': None}, text=f['text'],
                               board=f.get('board'))
                for f in findings}
        ready = []
        for f in findings:
            r = recs[f['key']]
            if now - r['first'] < grace:
                due.append(r['first'] + grace)
                lines.append(f"pending ({int(grace - (now - r['first']))} s grace): {f['text']}")
            else:
                ready.append(f)
        # #82: one ticket and one message per pass for all its new findings; each finding once
        unfiled = [f for f in ready if not recs[f['key']]['filed']]
        tell = [f for f in ready if not recs[f['key']]['told']]
        got = None
        # tangentswarm #333: a ticket that was tried and not filed keeps its key, so a retry
        # reuses the issue it may already have opened. Its findings go first, on their own;
        # new findings wait for the next pass.
        tried = next((recs[f['key']]['ikey'] for f in unfiled if recs[f['key']].get('ikey')), None)
        if tried:
            rest = [f for f in unfiled if recs[f['key']].get('ikey') != tried]
            unfiled = [f for f in unfiled if recs[f['key']].get('ikey') == tried]
            if rest:
                due.append(now + RETRY)
                lines.append(f"waits for the retry of an earlier ticket: {len(rest)} finding(s)")
        if unfiled:
            ikey = tried or 'sanity:' + hashlib.sha1('|'.join(f"{f['key']}@{recs[f['key']]['first']}" for f in unfiled)
                                                     .encode()).hexdigest()[:16]
            if not apply:
                lines.append(f"would file one incident for {len(unfiled)} finding(s): "
                             + ' | '.join(f['text'] for f in unfiled))
            else:
                got = incident(ikey, incident_title(unfiled),
                               incident_what(unfiled, {f['key']: recs[f['key']]['first'] for f in unfiled}),
                               prevent='Pending: swarmbot diagnoses which step broke each rule and proposes a guard.')
                if got and (got == 'dup' or str(got).startswith('http')):
                    for f in unfiled:
                        recs[f['key']]['filed'] = got
                    lines.append(f"incident {got}: {len(unfiled)} finding(s)")
                else:
                    for f in unfiled:
                        recs[f['key']]['ikey'] = ikey
                    # tangentswarm #333: a rate limit waits until its reset, not RETRY
                    due.append(max(now + RETRY, alerts.incident_backoff(now) or 0))
                    lines.append(f"incident not filed ({got}); retry: {len(unfiled)} finding(s)")
        if tell:
            filed = f" Incident ticket: {got}." if got and str(got).startswith('http') else ''
            text = (f"Sanity check (tangentswarm #43): {len(tell)} new finding(s): "
                    + ' | '.join(f['text'] for f in tell) + f'. One incident ticket for this pass.{filed}')
            key = 'sanity:' + hashlib.sha1('|'.join(f"{f['key']}@{recs[f['key']]['first']}" for f in tell)
                                           .encode()).hexdigest()[:16]
            if not apply:
                lines.append(f"would tell swarmbot: {text}")
            else:
                alert(text, key, pr=next((f['n'] for f in tell if f['repo'] == board.PLATFORM_REPO), None))
                for f in tell:
                    recs[f['key']]['told'] = True
                lines.append(f"told swarmbot: {text}")
        if apply:
            d['open'] = {**kept, **recs}
            d['last'] = now
            _save(path, d)
    return lines, (min(due) if due else None)


# -- triggers ---------------------------------------------------------------------------------

def poke_path():
    from . import alerts
    return Path(alerts.STATE).with_name('sanity-poke')


def poke():
    """A board-change event (the webhook's projects_v2_item): the watchdog runs the sanity
    check on its next minute. Never raises."""
    try:
        p = poke_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.touch()
    except OSError:
        pass


def poked_at():
    try:
        return poke_path().stat().st_mtime
    except OSError:
        return 0.0


def fingerprint(snap):
    """A hash of every open card's Status and draft flag in the Project 4 snapshot: a change
    is a board change (a move made by hand shows here without a webhook)."""
    rows = sorted((it.get('id') or '', board.column(it.get('fieldValueByName')) or '',
                   bool((it.get('content') or {}).get('isDraft')))
                  for it in (snap.get('prs') or []) + (snap.get('issues') or []))
    return hashlib.sha1(json.dumps(rows).encode()).hexdigest()


def unit_findings(results):
    """unit-source findings from unitcheck.check results."""
    return [finding('unit-source', f"{r['unit']} does not run from flow-live: " + '; '.join(r['problems']),
                    scope=r['unit'], board_no=UNITS)
            for r in results if not r['ok']]


def sweep_waits(now, failed=None):
    """sweep.waiting_prs(now), or an empty set when it cannot be read (the PRs are then checked
    as usual; the error goes in failed['sweep'])."""
    from . import sweep
    try:
        return sweep.waiting_prs(now)
    except Exception as e:
        if failed is None:
            raise
        failed['sweep'] = f"{type(e).__name__}: {str(e)[:200]}"
        return set()


def pr_launch_waits(now, failed=None):
    """tslaunch.pr_launches(now), or an empty set when it cannot be read (the PRs are then
    checked as usual; the error goes in failed['tslaunch'])."""
    from . import tslaunch
    try:
        return tslaunch.pr_launches(now)
    except Exception as e:
        if failed is None:
            raise
        failed['tslaunch'] = f"{type(e).__name__}: {str(e)[:200]}"
        return set()


def gather(g, snap, now, claudes=None, failed=None, units=None, parked=None, record=False, menus=None,
           testslots=None, labels=None):
    """Every card (Project 4 from the snapshot, the other boards read now), the live Claudes,
    and the holds; then the findings. A board whose read fails is skipped, and its number and
    error go in failed ({board: error}), so the other checks still run (Codex on PR #79).
    units: unitcheck.check results; None reads them now (a failed read goes in failed[UNITS]).
    record: save the PRs seen in Needs Input now (#286); False in a dry run.
    menus: exitmenu.on_menu_panes rows (#366); None reads tmux now (a failed read goes in
    failed[MENUS]).
    testslots: testslot.findings rows (#405); None reads the leases now (a failed read, or a
    failed tmux read of their owner panes, goes in failed[SLOTS]).
    labels: blocked.label_findings rows (#590); None reads the `blocked` items of the swarm repos
    now (a failed read goes in failed[LABELS])."""
    from . import boardcache, slots, watchdog
    cards = cards_from_snap(snap)
    for b in board.BOARDS[1:]:
        try:
            cards += cards_from_board(g['gql'], b)
        except Exception as e:
            if failed is None:
                raise
            failed[b.number] = f"{type(e).__name__}: {str(e)[:200]}"
    st = slots.load()
    # the launch records hold platform numbers only (slots, webhook.Executor.do_closed)
    hold_issues = {(boardcache.REPO, n) for n in watchdog.launching_issues(st, now)}
    from . import kept  # tangentswarm #981: Active with no PR of its own until the kept PR closes it
    hold_issues |= kept.held()
    # an In Progress PR that waits for a Claude (unstarted, or a queued revive: tangentswarm #101)
    hold_prs = {(boardcache.REPO, n) for n in slots.waiting(st=st)}
    # tangentswarm #388: a Project 6 PR whose first start the worker gate held waits for its start
    from . import tslaunch
    hold_prs |= tslaunch.held_prs()
    # tangentswarm #610: a PR that the sweep queues for a free worker slot, or whose launch it
    # queued, is a queue, not a fault (sweep.waiting_prs; a wait past the sweep's limit counts again)
    hold_prs |= sweep_waits(now, failed)
    # tangentswarm #688: a PR whose rework launch (keyed by the PR) waits in the held queue or
    # the spool is a queue too, within the same wait limit
    hold_prs |= pr_launch_waits(now, failed)
    if units is None:
        from . import unitcheck
        try:
            units = unitcheck.check()
        except Exception as e:
            if failed is None:
                raise
            failed[UNITS] = f"{type(e).__name__}: {str(e)[:200]}"
            units = []
    if parked is None:  # tangentswarm #219: a parked session that can be resumed is a live worker
        from . import parking
        try:
            parked = parking.parked_branches(slots_state=st)
        except Exception as e:
            if failed is None:
                raise
            failed['parked'] = f"{type(e).__name__}: {str(e)[:200]}"
            parked = None  # unknown: no-live-claude is not checked (it would flag parked workers)
    # #261: a Claude parked in claude-parked.tsv counts as live too
    # #286: a PR that just left Needs Input, or a platform PR behind the start hold, waits for a Claude
    left_ni = needs_input_seen(cards, now, record=record)
    found = check(cards, live_claudes() + parked_claudes() if claudes is None else claudes, hold_issues, hold_prs,
                  parked, left_ni, start_held(), combined_prs(cards, g.get('gql'), failed),
                  cloud_test(g.get('gql'), failed))
    if menus is None:  # tangentswarm #366: a Claude on its /exit menu is blocked, not idle
        from . import exitmenu
        try:
            menus = exitmenu.on_menu_panes()
        except Exception as e:
            if failed is None:
                raise
            failed[MENUS] = f"{type(e).__name__}: {str(e)[:200]}"
            menus = []
    if testslots is None:  # tangentswarm #405: a lease past its max, or of a gone worker
        from . import testslot
        try:
            testslots = testslot.findings(now)
        except Exception as e:
            if failed is None:
                raise
            failed[SLOTS] = f"{type(e).__name__}: {str(e)[:200]}"
            testslots = []
    if labels is None:  # tangentswarm #590: a `blocked` label that nothing can clear
        try:
            labels = read_labels(g)
        except Exception as e:
            if failed is None:
                raise
            failed[LABELS] = f"{type(e).__name__}: {str(e)[:200]}"
            labels = []
    return (found + unit_findings(units) + menu_findings(menus) + slot_findings(testslots, now)
            + label_findings(labels))


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-sanity', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--apply', action='store_true', help='file the incident ticket and tell swarmbot')
    ap.add_argument('--json', action='store_true', help='print the findings as JSON')
    a = ap.parse_args(argv)
    from . import boardcache
    from .advance import hr_gate
    g = hr_gate()
    now = time.time()
    failed = {}
    found = gather(g, boardcache.snapshot(g['gql']), now, failed=failed, record=a.apply)
    for b, err in sorted(failed.items(), key=str):
        print(f"{where(b)} not read: {err}", file=sys.stderr)
    if a.json:
        print(json.dumps(found, indent=1))
        return 0
    for f in found:
        print(f"{f['rule']}: {f['text']}")
    print(f"{len(found)} finding(s)")
    lines, due = report(found, now, apply=a.apply, unread=set(failed))
    for line in lines:
        print(line)
    if a.apply:
        from . import webhook
        webhook.drain_posts()  # the wake POST threads die with this process
    return 0


if __name__ == '__main__':
    sys.exit(main())
