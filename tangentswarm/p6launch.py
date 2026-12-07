"""Project 6 launcher: start a Backlog worker with no AI (tangentswarm #98).

Before, the Project 6 Backlog pull (p6merge.pull, tangentswarm #89) sent its picks to MethBot
in one 'pull' POST, and an LLM run started each worker by hand. swarm-start-scoped and
tangentswarm.launcher serve platform only (Project 4, mn- windows, platform worktrees). Now
the pull queues one spool request per pick (op 'p6launch'); the swarm-promoted daemon serves
each in its own process, outside swarm-workers.slice, and runs these steps:

  1. branch <slug> (launcher.slug of the title; <slug>-<N> when another PR has that name)
     from origin/<base> (the board's base, default main), with one empty "Start work on <repo name> #N" commit, pushed
  2. a draft PR (base <base>, body "Fixes #N")
  3. the PR card on Project 6 in In Progress; the issue card Backlog -> Active
  4. the brief file BRIEF_DIR/<code>-<PR>-<slug>.md
  5. the worktree ~/ver/<repo name>.<slug> (worktrees.ensure_worktree)
  6. the window <code>-<PR>-<slug> (the board's window_code: swarm for tangentswarm, meth for
     methodology) in the agents session: a bash shell in the worktree, then the worker agent in its own scope in
     swarm-workers.slice, then the brief line when its prompt is ready

The worker agent (tangentswarm #231) is Claude, or the one an agent:<name> label of the issue
picks (workeragent.from_labels). An agent the swarm cannot run yet is refused before anything
is made (workeragent.refuse), with every reason. The agent is in the draft PR body ("Worker
agent: <name>"), its label is copied to the PR, and it is in the launch's event row.

An issue and the PR that fixes it are always in the same repo (tangentswarm #114: a closing
link works only within one repo, so tangentswarm #107 stayed open in Active after its PR,
methodology #111, merged). The launch is refused, and says why, when it is asked for a PR in
another repo (pr_repo) or when an open PR of another repo already closes the issue.

Each step is safe to run again: an existing branch, open PR, card, brief, worktree or window
is reused. A window that already runs an agent, or a worktree with a live Claude, starts
nothing. Memory admission (launches.admits) is checked first: when it holds, nothing is
made and the issue stays in Backlog (Deferred). A failed or deferred launch that came from
a pull is one MethBot exception (once per merge and issue), so a person can follow it.
"""
import json
import re
import subprocess
from pathlib import Path

from . import board, workeragent

# tangentswarm #220: the repos, window codes, checks and base branches come from each board's
# [[boards]] entry in config.toml (board.Board). Any board that runs the swarm flow
# (Board.swarm_flow) gets the launch; a "manager" board launches its own workers.

ITEM_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  issueOrPullRequest(number:$n){
   ...on Issue{state body labels(first:30){nodes{name}} closedByPullRequestsReferences(first:20, includeClosedPrs:false){
     nodes{number state headRefName repository{nameWithOwner}}}
    projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}
   ...on PullRequest{state projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}}}}"""


class Deferred(Exception):
    """Memory admission holds the start: nothing was made, and the issue stays in Backlog."""


class CrossRepo(RuntimeError):
    """The issue's PR would be in another repo: the launch is refused and nothing is made."""


def cross_repo_why(repo, n, pr_repo, pr=None):
    """Why a launch of repo#n with its PR in pr_repo is refused (tangentswarm #114)."""
    what = f"its open PR {pr_repo}#{pr} is" if pr else "its PR would be"
    return (f"{repo}#{n} was not launched: {what} in {pr_repo}, not in {repo}. An issue and the PR that fixes "
            "it must be in the same repo: a closing link works only within one repo, so the issue would stay "
            f"open and its card in Active after the merge. Close {repo}#{n} with a link and open a new issue "
            f"in {pr_repo}, then launch that issue (or transfer the issue to {pr_repo}).")


def brief_dir():
    from . import brief
    return brief.BRIEF_DIR


SPEC_MAX = 20000  # characters of the issue text kept in the brief


def brief_text(repo, n, title, branch, pr, wt, spec='', b=None):
    name = repo.split('/')[1]
    b = b or board.for_repo(repo) or board.DEFAULT
    base = b.base_for(repo)
    return (
        f"# {name} PR #{pr} / {name} issue #{n}: {title}\n\n"
        f"You are in {wt} on branch {branch}. The draft PR is #{pr} "
        f"(https://github.com/{repo}/pull/{pr}). You own it.\n\n"
        f"1. Read the spec: gh issue view {n} --repo {repo} --comments. Implement exactly what it asks, "
        f"with tests for each rule and no network in tests. First check whether {base} already does it; "
        "if so, report that with evidence through needs_input and stop. Other workers build other "
        f"Project {b.number} issues in parallel PRs; keep your change focused, and rebase on {base} if one "
        "merges first.\n"
        f"2. Checks: {b.checks_for(repo).rstrip('.')}. They must pass.\n"
        f"3. Commit and push. No force-push of shared history and never merge {base} into the branch: "
        f"rebase instead, which is fine before it is merged. Run `gh pr ready {pr} -R {repo}`, then "
        "comment `@codex review` ONCE per head. Loop on Codex findings until it is clean. If Codex goes "
        "past about 3 rounds without converging, call needs_input instead of continuing. Keep token use "
        "low: no polling loops. When you fix a finding, fix every place with the same bug and add a test "
        "where code is involved. Reply on and resolve each Codex review thread you address.\n"
        "4. When Codex is clean on the current head, report done through the swarm MCP (handoff), and "
        "post a PR comment whose first line is exactly `MERGE-READY <full head sha>`. Print MERGE-READY "
        "as the last line too, with the PR URL, the check result, and a short summary. Do not merge. "
        "Report done also when you changed nothing (a finding you found already fixed).\n\n"
        f"If you find the work is already done on {base} or the PR is irrelevant, say so with evidence "
        "through the swarm MCP needs_input tool and stop.\n\n"
        "Rules: no deploys or restarts, and never kill a process you did not start. Do not edit the live "
        "services or ~/bin. Card moves are done from outside. Do not ask questions in the pane. Ask "
        "questions only through the swarm MCP needs_input tool. Write plain, short sentences.\n"
        + matrix_part(repo, title, spec)
        + spec_section(spec))


def matrix_part(repo, title, spec):
    """The state-matrix section for a tangentswarm issue that touches the board flow
    (tangentswarm #243), else ''. The board-flow files are only in tangentswarm."""
    from . import statematrix
    if repo != statematrix.REPO or not statematrix.touches_board_flow(f"{title}\n{spec}"):
        return ''
    return statematrix.matrix_section()


def spec_section(spec):
    """The issue text as read at launch (Codex on PR #108: the worker has the spec even when
    a GitHub read fails). Comments are not in it: step 1 still reads them."""
    spec = (spec or '').strip()
    if not spec:
        return ''
    if len(spec) > SPEC_MAX:
        spec = spec[:SPEC_MAX] + '\n\n[cut: read the rest on GitHub]'
    return f"\n## The issue text at launch\n\n{spec}\n"


def start_claude(window, wt, brief_path, agent='claude'):
    """Start the worker in window (swarm-start-scoped's way, for any repo): an idle bash shell
    in wt, the agent typed into it in its own scope in swarm-workers.slice (fresh, no
    --continue), then the brief line once its prompt is ready. Returns {window, pane, unit}
    and maybe brief_error; raises when nothing could start."""
    import sys
    import uuid
    from . import launches, workeragent
    sys.path.insert(0, str(launches.BIN))
    import swarm_parking as sp
    host = sp.Host()
    with sp.flocked(sp.resume_lock(window), blocking=False) as got:
        if not got:
            raise RuntimeError(f"another start of {window} is running")
        existing = sp.live_pane(host, window)
        if existing and existing.get('agent'):
            return dict(window=window, pane=existing['pane'], already=existing['agent'])
        pane, _ = sp.shell_for(host, window, str(wt), existing)
        if agent == workeragent.DEFAULT:
            argv, unit = sp.scoped_command(window, resume=False)
        else:
            argv, unit = workeragent.scoped_argv(agent, window, uuid.uuid4().hex[:10])
        host.type_line(pane, sp.launch_line(argv))
    out = dict(window=window, pane=pane, unit=unit)
    try:
        if agent == workeragent.DEFAULT:
            launches.send_brief(pane, unit, str(brief_path))
        else:
            send_brief_to(agent, pane, str(brief_path))
    except Exception as e:  # the agent may run; only the first message failed
        out['brief_error'] = str(e)
    return out


def running_agent(pane):
    """The registered agent in the foreground of pane ('claude', 'muse' ...), or None."""
    from . import agents
    if not pane:
        return None
    try:
        return agents.pane_agent(pane).get('agent')
    except agents.NotAnAgentPane:
        return None


def send_brief_to(agent, pane, path, watch=None, tell=None):
    """The brief line to a non-Claude agent once its prompt is blank (agents.watch_startup;
    swarm_parking.wait_ready knows Claude only)."""
    from . import agents, launches
    st = (watch or agents.watch_startup)(pane, agent, wait=120)
    if st['state'] != 'ready':
        raise RuntimeError(f"{agent} in {pane} is {st['state']}"
                           + (f" ({st['blocked']})" if st.get('blocked') else '') + ": no brief line sent")
    (tell or agents.tell_agent)(pane, launches.brief_line(path), agent=agent)


def admit():
    """(ok, why): launches' live memory and CPU admission (swarm-start-scoped's rule)."""
    from . import launches
    m = launches.memory()
    return launches.admits(m), launches.describe(m)


class P6Launcher:
    """One launch of one Project 6 issue. Every side effect is a method or an injected
    callable, so the tests run with no network, no tmux and no real git."""

    def __init__(self, repo, n, title, gql=None, sh=None, git=None, worktree=None, start=None,
                 admit=None, refuse=None, briefs=None, agent_root=None, wt_branch=None, pr_repo=None,
                 check_agent=None, running=None, brief=None):
        if not board.is_flow_repo(repo):
            raise ValueError(f"{repo} is not a repo of a board that runs the swarm flow (no-AI launch)")
        twins = board.same_name(repo)
        if twins:  # Codex on PR #276: ~/ver/<name> and ~/ver/<name>.<slug> would be another repo's too
            raise ValueError(f"{repo} has the same name as {', '.join(twins)}: its clone and worker trees "
                             f"(~/ver/{repo.split('/')[1]}.<slug>) cannot be told apart, so no no-AI launch")
        self.pr_repo = pr_repo or repo  # where the PR is asked for; run() refuses another repo
        self.repo, self.n, self.title = repo, int(n), (title or '').strip() or f"Issue #{n}"
        self.name = repo.split('/')[1]
        self.board = board.for_repo(repo)
        self._gql, self._sh, self._git = gql, sh, git
        self._worktree, self._start, self._admit, self._refuse = worktree, start, admit, refuse
        self.briefs = Path(briefs) if briefs else None
        self.agent_root = agent_root
        self._wt_branch = wt_branch
        self.why = ''  # why owner() found a conflict
        self.spec = ''  # the issue body, read at launch
        self.agent = None  # the worker agent, from the issue's agent:<name> label (tangentswarm #231)
        self.labelled = False  # the issue has an agent label (it is copied to the PR)
        self._check_agent = check_agent
        self._running = running  # pane -> the registered agent in its foreground, or None
        self.notes = []
        self.brief_file = Path(brief) if brief else None  # tangentswarm #250: the sweep's brief

    # -- tools ------------------------------------------------------------------------------
    def gql(self, q, **v):
        if self._gql is None:
            from .advance import hr_gate
            self._gql = hr_gate()['gql']
        return self._gql(q, **v)

    def sh(self, argv, check=True):
        """stdout of argv; raises on a failed command when check."""
        if self._sh:
            return self._sh(argv, check=check)
        from . import tick
        return (tick.sh(argv, check=check).stdout or '').strip()

    def git(self, *args, check=True):
        if self._git:
            return self._git(list(args), check=check)
        from . import worktrees
        r = worktrees.git(list(args), worktrees.plain_repo(self.name), check=check)
        return (r.stdout or '').strip()

    def note(self, line):
        self.notes.append(line)
        return line

    # -- the steps --------------------------------------------------------------------------
    def node(self, n):
        owner, name = self.repo.split('/')
        d = self.gql(ITEM_Q, owner=owner, name=name, n=int(n))
        return ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}

    def linked_prs(self, node):
        """[(PR number, head branch)] of the open PRs of this repo that close the issue."""
        return [(p['number'], p.get('headRefName') or '')
                for p in ((node.get('closedByPullRequestsReferences') or {}).get('nodes') or [])
                if p.get('state') == 'OPEN' and (p.get('repository') or {}).get('nameWithOwner') == self.repo]

    def other_repo_prs(self, node):
        """[(repo, PR number)] of the open PRs of another repo that close the issue."""
        return [((p.get('repository') or {}).get('nameWithOwner') or 'another repo', p['number'])
                for p in ((node.get('closedByPullRequestsReferences') or {}).get('nodes') or [])
                if p.get('state') == 'OPEN' and (p.get('repository') or {}).get('nameWithOwner') != self.repo]

    def same_repo(self, node):
        """Raise CrossRepo when an open PR of another repo already closes the issue
        (tangentswarm #114): a second PR here would leave two PRs for one issue."""
        for repo, pr in self.other_repo_prs(node)[:1]:
            raise CrossRepo(cross_repo_why(self.repo, self.n, repo, pr=pr))

    def issue_item(self, n, node=None):
        """(state, item id, column) of issue or PR n on this board; item is None with no card."""
        node = self.node(n) if node is None else node
        for it in (node.get('projectItems') or {}).get('nodes') or []:
            if ((it.get('project') or {}).get('id')) == self.board.id:
                return node.get('state'), it['id'], board.column(it.get('fieldValueByName'))
        return node.get('state'), None, None

    def open_pr(self, branch):
        """(number, body) of the open PR of branch, or (None, '')."""
        out = self.sh(['gh', 'pr', 'list', '-R', self.repo, '--head', branch, '--state', 'open',
                       '--json', 'number,body', '--jq', '.[0] // empty'], check=False)
        try:
            d = json.loads(out) if out.strip() else {}
        except ValueError:
            d = {}
        return (int(d['number']), d.get('body') or '') if d.get('number') else (None, '')

    def closes(self, body):
        """True when body closes exactly this issue ("Fixes #98", not "#980")."""
        return re.search(rf'(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+(?:{re.escape(self.repo)})?'
                         rf'#{self.n}(?!\d)', body or '') is not None

    def start_message(self):
        return f'Start work on {self.name} #{self.n}'

    def wt_branch(self, path):
        """The branch checked out in path, '' for a detached or unreadable one, None with no dir."""
        if self._wt_branch:
            return self._wt_branch(path)
        if not Path(path).is_dir():
            return None
        r = subprocess.run(['git', '-C', str(path), 'branch', '--show-current'], capture_output=True, text=True,
                           timeout=60)
        return r.stdout.strip() if r.returncode == 0 else ''

    def owner(self, branch):
        """'free', 'ours', 'other' (never reused) or 'conflict' for a candidate name (Codex on PR #108).
        On origin: 'ours' when its open PR closes this issue, or it has no open PR and its tip
        is this issue's start commit (a launch that stopped before the PR); else 'other'; no
        such branch is 'free'. Local state must agree, because ensure_worktree reuses a local
        branch and worktree first and never fast-forwards them: a local branch counts only when
        origin's branch is ours and the local tip is exactly origin's tip (not behind, not
        ahead: Codex on PR #108); the worktree <root>/<name>.<slug> counts only when origin's
        branch is ours and the worktree is on that branch (so its HEAD is that same local tip).
        Any other local branch or worktree is 'other', or 'conflict' when origin's branch is
        this issue's (the launch is then refused, and nothing is made)."""
        tip = self.git('ls-remote', 'origin', f'refs/heads/{branch}', check=False).split('\t')[0].strip()
        if tip:
            pr, body = self.open_pr(branch)
            self.git('fetch', '-q', 'origin', f'refs/heads/{branch}', check=False)
            if pr:
                remote = 'ours' if self.closes(body) else 'other'
            else:
                remote = 'ours' if self.git('log', '-1', '--format=%s', tip, check=False) == self.start_message() \
                    else 'other'
            if remote == 'other':
                return 'other'
        local = self.git('rev-parse', '--verify', '--quiet', f'refs/heads/{branch}', check=False).strip()
        if local and local != tip:
            # on this issue's own branch: an earlier worker's unpushed work, or a local branch
            # behind its PR (the worker would start on stale code). Never a new name, never a
            # fast-forward: the launch is refused (Codex on PR #108)
            if tip:
                self.why = f"its local branch is at {local[:8]}, not at origin's tip {tip[:8]}"
                return 'conflict'
            return 'other'
        on = self.wt_branch(self.worktree_path(branch))
        if on is not None and (not tip or on != branch):
            if tip:
                self.why = f"the worktree {self.worktree_path(branch)} is on {on or 'no branch'}, not {branch}"
                return 'conflict'
            return 'other'  # a worktree at this path on another branch
        return 'ours' if tip else 'free'

    def pick_branch(self):
        """The first of <slug>, <slug>-<N>, <slug>-<N>-2 ... that is free or this issue's own.
        A branch of other work is never reused (Codex on PR #108: the -<N> name was taken
        without a check). A 'conflict' (this issue's own branch with local work origin does
        not have) refuses the launch: another name would start a second worker for the issue."""
        from .launcher import slug
        b = slug(self.title, self.n)
        for name in [b, f"{b}-{self.n}"] + [f"{b}-{self.n}-{k}" for k in range(2, 6)]:
            o = self.owner(name)
            if o == 'conflict':
                raise self.conflict(name)
            if o != 'other':
                return name
        raise RuntimeError(f"no free branch name for {self.repo}#{self.n}: {b}, {b}-{self.n} and "
                           f"{b}-{self.n}-2..5 belong to other work")

    def conflict(self, branch):
        return RuntimeError(f"{self.repo}#{self.n} already has its branch {branch}, but "
                            f"{self.why or 'local state differs from origin'}: the launch is refused, "
                            "no second worker is started and nothing is made (sync or remove the local branch "
                            "and worktree by hand, then launch again)")

    def existing_branch(self, node):
        """The head branch of the issue's open PR, or None. An open PR on a branch of local
        work origin does not have refuses the launch (Codex on PR #108)."""
        linked = self.linked_prs(node)
        if not linked:
            return None
        pr, branch = linked[0]
        o = self.owner(branch) if branch else 'other'
        if o == 'ours':
            self.note(f"{self.repo}#{self.n} already has open PR #{pr} on {branch}")
            return branch
        if o == 'conflict':
            raise self.conflict(branch)
        raise RuntimeError(f"{self.repo}#{self.n} already has open PR #{pr} on {branch or 'an unknown branch'}, "
                           "which this launcher cannot reuse: no second PR or worker is started")

    def branch(self, branch):
        """Push one empty start commit on origin/main, unless the branch exists (pick_branch
        has checked that it is this issue's own)."""
        if self.git('ls-remote', 'origin', f'refs/heads/{branch}', check=False):
            return self.note(f"branch {branch} exists")
        base = self.board.base_for(self.repo)
        self.git('fetch', '-q', 'origin', base)
        sha = self.git('commit-tree', f'origin/{base}^{{tree}}', '-p', f'origin/{base}', '-m', self.start_message())
        self.git('push', '-q', 'origin', f'{sha}:refs/heads/{branch}')
        return self.note(f"pushed branch {branch} ({sha[:8]}: {self.start_message()})")

    def draft_pr(self, branch):
        pr, body = self.open_pr(branch)
        if pr:
            if not self.closes(body):  # never another issue's PR, even if the branch changed hands
                raise RuntimeError(f"the open PR #{pr} of {branch} does not close {self.repo}#{self.n}")
            self.note(f"draft PR #{pr} exists")
            return pr
        url = self.sh(['gh', 'pr', 'create', '-R', self.repo, '--draft', '--base', self.board.base_for(self.repo),
                       '--head', branch,
                       '--title', self.title, '--body', f'Fixes #{self.n}\n\nWorker agent: {self.agent}'])
        m = re.search(r'/pull/(\d+)', url or '')
        if not m:
            raise RuntimeError(f"gh pr create gave no PR URL: {(url or '')[:200]}")
        self.note(f"opened draft PR #{m.group(1)}")
        return int(m.group(1))

    def agent_label(self, pr):
        """Copy the issue's agent label to the PR (REST: `gh pr edit` fails on the Projects
        classic deprecation). Claude with no label gets none."""
        from . import workeragent
        if self.agent == workeragent.DEFAULT and not self.labelled:
            return
        label = workeragent.label_of(self.agent)
        self.sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/issues/{pr}/labels', '-f', f'labels[]={label}'])
        self.note(f"label {label} on PR #{pr}")

    def fast_track(self, pr):
        """Copy a fast-track label from the issue to its PR (tangentswarm #155), whoever put
        it on the issue. The issue's labels are read again here, just before the write; adding
        a label that is there already changes nothing, so a run again is safe."""
        out = self.sh(['gh', 'api', f'repos/{self.repo}/issues/{self.n}', '--jq', '[.labels[].name]'])
        names = [x for x in (json.loads(out) if (out or '').strip() else []) if board.is_fast_track([x])]
        if not names:
            return
        self.sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/issues/{pr}/labels',
                 *[a for x in names for a in ('-f', f'labels[]={x}')]])
        self.note(f"label {', '.join(names)} on PR #{pr}")

    def move(self, item, col, n, kind):
        board.move_card({}, item, col, lambda argv: self.sh(argv), n=n, b=self.board, repo=self.repo, kind=kind)

    def cards(self, pr):
        """The PR card on Project 6 in In Progress; the issue card Backlog -> Active."""
        _, item, col = self.issue_item(pr)
        if not item:
            # tangentswarm #220: the board's owner, never the repo's (tangentstorm/b4 is on a tangentcode board)
            out = self.sh(['gh', 'project', 'item-add', str(self.board.number), '--owner', self.board.owner,
                           '--url', f'https://github.com/{self.repo}/pull/{pr}', '--format', 'json'])
            item = json.loads(out)['id']
        if col != board.IN_PROGRESS:
            self.move(item, board.IN_PROGRESS, pr, 'pr')
        self.note(f"PR #{pr} card in In Progress")
        _, item, col = self.issue_item(self.n)
        if item and col == board.BACKLOG:
            self.move(item, board.ACTIVE, self.n, 'issue')
            self.note(f"issue #{self.n} card Backlog -> Active")
        elif not item:
            self.note(f"issue #{self.n} has no Project {self.board.number} card")

    def window(self, pr, branch):
        from . import worktrees
        return f"{board.window_code(self.repo)}-{pr}-{worktrees.branch_slug(branch)}"

    def worktree_path(self, branch):
        from . import registry, worktrees
        return Path(self.agent_root or registry.agent_root()) / f"{self.name}.{worktrees.branch_slug(branch)}"

    def brief(self, pr, branch):
        if self.brief_file:  # tangentswarm #250: the idle sweep starts the worker with its own brief
            self.note(f"brief {self.brief_file} (given)")
            return self.brief_file
        path = (self.briefs or brief_dir()) / f"{self.window(pr, branch)}.md"
        if path.exists():
            self.note(f"brief {path} exists")
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(brief_text(self.repo, self.n, self.title, branch, pr, self.worktree_path(branch),
                                   spec=self.spec, b=self.board))
        self.note(f"wrote brief {path}")
        return path

    def worktree(self, branch):
        if self._worktree:
            return Path(self._worktree(self.name, branch))
        from . import worktrees
        out = worktrees.ensure_worktree(self.name, branch)
        return Path(out['path'] if isinstance(out, dict) else out)

    def start(self, pr, branch, wt, path):
        window = self.window(pr, branch)
        from . import workerprocs
        why = (self._refuse or workerprocs.refuse_second_claude)(str(wt))
        if why:
            return self.note(f"no start: {why}")
        out = (self._start or start_claude)(window, wt, path, agent=self.agent)
        if out.get('already'):
            return self.note(f"{window} already runs {out['already']} in {out.get('pane')}: no start")
        ran = (self._running or running_agent)(out.get('pane'))
        if ran != self.agent:  # Codex on PR #240: a typed launch line is not a running worker
            raise RuntimeError(f"no {self.agent} runs in {out.get('pane') or window} after the start "
                               f"(it runs {ran or 'nothing'})"
                               + (f"; brief: {out['brief_error'][:200]}" if out.get('brief_error') else ''))
        workeragent.log_start(pr, self.repo, self.agent, source='p6launch')  # the worker runs from now
        line = f"started {self.agent.capitalize()} in {window} ({out.get('pane')}, scope {out.get('unit')})"
        if out.get('brief_error'):
            raise RuntimeError(f"{line}, but the brief line was not sent: {out['brief_error'][:200]}")
        return self.note(line + "; brief line sent")

    def pick_agent(self, node):
        """The worker agent of the issue (raises workeragent.UnsupportedAgent: nothing is made)."""
        from . import workeragent
        labels = [x.get('name') for x in ((node.get('labels') or {}).get('nodes') or [])]
        self.agent = workeragent.from_labels(labels)
        self.labelled = any((x or '').lower().startswith(workeragent.LABEL_PREFIX) for x in labels)
        (self._check_agent or workeragent.refuse)(self.agent)
        self.note(f"worker agent {self.agent}")

    # -- the run ----------------------------------------------------------------------------
    def run(self):
        """Launch the issue. Returns the notes; raises Deferred (nothing made) or the failed
        step's error (the steps before it stay, and a run again goes on from there)."""
        from . import alerts
        if self.pr_repo != self.repo:  # no read needed: refused before anything is made
            raise CrossRepo(cross_repo_why(self.repo, self.n, self.pr_repo))
        with alerts.once_lock(f"p6launch:{self.repo}#{self.n}"):  # never two launches of one issue at once
            node = self.node(self.n)
            self.spec = node.get('body') or ''
            state, _, _ = self.issue_item(self.n, node)
            if state and state != 'OPEN':
                self.note(f"{self.repo}#{self.n} is {state.lower()}: no launch")
                return self.notes
            self.same_repo(node)
            self.pick_agent(node)
            ok, why = (self._admit or admit)()
            if not ok:
                raise Deferred(f"memory or CPU admission holds the start ({why}); "
                               f"{self.repo}#{self.n} stays in Backlog")
            branch = self.existing_branch(node) or self.pick_branch()
            self.branch(branch)
            pr = self.draft_pr(branch)
            self.agent_label(pr)
            self.fast_track(pr)
            self.cards(pr)
            path = self.brief(pr, branch)
            wt = self.worktree(branch)
            self.note(f"worktree {wt}")
            self.start(pr, branch, wt, path)
        return self.notes


def queue(repo, n, title, after=None, submit=None, pr_repo=None, brief=None):
    """Queue one launch for the swarm-promoted daemon (spool op 'p6launch'). after: the
    {repo, pr, head} of the merge whose pull asked for it. pr_repo: the repo the PR is asked
    for (default: the issue's; another one is refused). brief: the brief file the worker
    starts with, in place of the launch brief (the idle sweep, tangentswarm #250). Returns
    the request id."""
    from . import spool
    extra = {'pr_repo': pr_repo} if pr_repo else {}
    if brief:
        extra['brief'] = str(brief)
    res = (submit or spool.submit)('p6launch', str(Path.home()), repo=repo, issue=int(n), title=title or '',
                                   after=after or {}, **extra)
    return res.get('queued')


def in_flight(spool_dir=None):
    """{(repo, issue)} of the queued or running p6launch requests."""
    from . import spool
    return {(d.get('repo'), int(d.get('issue') or 0)) for d in spool.in_flight(ops=('p6launch',), spool=spool_dir)}


def pending_dir():
    from . import alerts
    return Path(alerts.STATE).parent / 'p6launch-pending'  # read at call time: tests move STATE


def _delivered(sent):
    return sent is True or sent == 'already sent'


def _send(x, tell=None):
    from . import alerts
    return (tell or alerts.tell_methbot)('exception', x['repo'], int(x['pr']), head=x['head'], key=x['key'],
                                         reason=x['reason'])


def tell_kept(x, tell=None):
    """One MethBot exception {repo, pr, head, key, reason}. It is written to pending_dir first
    and leaves it only once delivered, so a POST that fails is not lost when the spool request
    ends (Codex on PR #108); retry_pending sends it again. Returns tell's answer."""
    import hashlib
    path = pending_dir() / (hashlib.sha1(f"{x['repo']}#{x['pr']}@{x['head']}:{x['key']}".encode())
                            .hexdigest()[:20] + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(json.dumps(x))
    tmp.replace(path)
    sent = _send(x, tell)
    if _delivered(sent):
        path.unlink(missing_ok=True)
    return sent


def retry_pending(tell=None):
    """Send each kept exception again (the daemon calls this every RETRY_EVERY s). A delivered
    one leaves the dir; an unreadable file is dropped. Returns (sent, left)."""
    d = pending_dir()
    sent = left = 0
    for path in sorted(d.glob('*.json')) if d.is_dir() else []:
        try:
            x = json.loads(path.read_text())
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            continue
        if _delivered(_send(x, tell)):
            path.unlink(missing_ok=True)
            sent += 1
        else:
            left += 1
    return sent, left


RETRY_EVERY = 300  # s between retries of the kept MethBot exceptions


def execute(req, launcher=None, tell=None):
    """The spool op 'p6launch' (daemon side): {repo, issue, title, after, pr_repo?, brief?}. A failed,
    refused (CrossRepo) or deferred launch asked for by a pull is one MethBot exception on the
    merged PR and head (key launch:<repo>#<issue>)."""
    from . import eventdb
    repo, n, title = req.get('repo'), int(req['issue']), req.get('title') or ''
    after = req.get('after') or {}
    try:
        kw = {'pr_repo': req['pr_repo']} if req.get('pr_repo') else {}
        if req.get('brief'):
            kw['brief'] = req['brief']
        lz = (launcher or P6Launcher)(repo, n, title, **kw)
        notes = lz.run()
    except Exception as e:
        deferred = isinstance(e, Deferred)
        text = str(e) if deferred else f"{type(e).__name__}: {str(e)[:300]}"
        eventdb.log_event('p6-launch', source='p6launch', action='deferred' if deferred else 'failed', pr=n,
                          repo=repo, error=None if deferred else text, notes=[text] if deferred else ())
        sent = None
        if after.get('repo') and after.get('pr') and after.get('head'):
            sent = tell_kept({'repo': after['repo'], 'pr': int(after['pr']), 'head': after['head'],
                              'key': f"launch:{repo}#{n}",
                              'reason': f"Backlog pull after {after['repo']}#{after['pr']} merged: {repo}#{n} "
                                        f"was not started: {text}"}, tell=tell)
        return {'ok': deferred, 'issue': n, 'repo': repo, 'error' if not deferred else 'deferred': text,
                'methbot': str(sent)}
    eventdb.log_event('p6-launch', source='p6launch', action='launched', pr=n, repo=repo, notes=notes,
                      detail={'agent': getattr(lz, 'agent', None), 'issue': n})
    return {'ok': True, 'issue': n, 'repo': repo, 'notes': notes}


def main(argv=None):
    """swarm-p6-launch REPO ISSUE [TITLE]: launch one Project 6 issue by hand (prints the notes)."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog='swarm-p6-launch', description=__doc__.split('\n', 1)[0])
    ap.add_argument('repo', choices=board.flow_repos())
    ap.add_argument('issue', type=int)
    ap.add_argument('title', nargs='?', default='')
    ap.add_argument('--pr-repo', help="the repo of the PR (default: the issue's; another repo is refused)")
    a = ap.parse_args(argv)
    title = a.title or subprocess.run(['gh', 'issue', 'view', str(a.issue), '-R', a.repo, '--json', 'title',
                                       '--jq', '.title'], capture_output=True, text=True, timeout=60).stdout.strip()
    try:
        for line in P6Launcher(a.repo, a.issue, title, pr_repo=a.pr_repo).run():
            print(line)
    except Deferred as e:
        print(f"deferred: {e}", file=sys.stderr)
        return 3
    except Exception as e:
        print(f"swarm-p6-launch: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
