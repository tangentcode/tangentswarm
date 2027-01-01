"""Launch a Backlog issue: branch, draft PR, brief, worker Claude (methodology #70).

MethBot 2026-11-15 3:35 AM ET: nothing consumed START_CLAUDE. From 2:56 AM the cascade
printed it seven times with new=0/3, no Claude started, and Platform In Progress stayed
empty; mark_named also hid each named issue for 45 minutes, so the queue drained (19 to 8)
while nothing launched. Now the cascade launches the issues it names, through the spool
(the swarm-promoted daemon runs it outside the serial lock and outside the worker slice):

  1. branch issue-<N>-<slug> from origin/main, with one empty "Start #N" scaffold commit
     (pushed; an existing branch is reused)
  2. a draft PR (base main, body prbody.template(N): "Fixes #N" and the empty PR body
     template, tangentswarm #167), put on Project 4 in In Progress; an open PR
     for the branch is reused. tangentswarm #164: an issue body with a line "Builds on #X",
     where #X is an open PR of the repo, gets its branch from origin/<X's branch> and a
     draft PR that targets that branch, with "Builds on #X" and a compare link in its body
     (stacked.py), so the PR shows only its own commits and files
  3. the issue's milestone is copied to the PR; the issue card moves Backlog -> Active;
     Runner (tmux or cursor-cloud) and Worker on both cards (runnerfield, tangentswarm #189)
  4. the brief file (tangentswarm.brief) and its section in the PR body
  5. launches.launch: swarm-start-scoped (worktree, window <code>-<PR>-<branch>, the Stop
     hook, memory admission; a memory hold queues it for swarm-tick) and the brief line

A cloud launch (tangentswarm #188: a fast-track issue with no tcode slot) makes the same
branch, draft PR, board cards and brief, then starts a Cursor cloud agent
(cursor_workers.start) in place of step 5.

The worker is Claude (swarm-start-scoped starts Claude only), or Cursor for a cloud launch.
An issue whose agent:<name> label picks another agent is refused before anything is made
(tangentswarm #231: the pilot of other agents runs on Project 6, see tslaunch); the
unstarted record names the agent.

An issue with an open blocker (GitHub's native "Blocked by", blockers.py, tangentswarm #189)
makes nothing: launch() reads its blockers right before the first step and raises
blockers.Blocked; the issue stays in Backlog until its blockers close. A plan issue that only
groups child issues makes nothing either (umbrella.py, tangentswarm #982).

Each step is idempotent, so a failed launch can run again. The issue counts as named
(slots.mark_named) only once its draft PR exists; until then it is "launching" (the picker
skips it for LAUNCHING_TTL, so the next pass does not name it twice).
"""
import contextlib
import fcntl
import json
import os
import time
import re
from pathlib import Path

from . import board, fetchretry, gqlmeter, localcfg, prbody, runners, stacked, updaterule, workeragent
from .runners import REPORT_RULE  # tangentswarm #53; it lives in runners (#190)

REPO = localcfg.MAIN_REPO
GIT = localcfg.MAIN_CLONE


STOP = {'a', 'an', 'the', 'on', 'of', 'to', 'in', 'for', 'and', 'or', 'with', 'is', 'are', 'be', 'should',
        'must', 'can', 'it', 'its', 'as', 'at', 'by', 'from', 'into', 'when', 'that', 'this', 'not', 'non', 'show'}


def closes(body, n):
    """True when body has a closing reference to exactly issue n ("Fixes #50", not "#507").
    Codex on PR #26: a substring test let issue #50 reuse the branch of a PR for #507."""
    return re.search(rf'(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+(?:{re.escape(REPO)})?#{int(n)}(?!\d)',
                     body or '') is not None


def slug(title, n=None):
    """A short branch slug like the hand launches (avo-save-icon): three or four words of the
    title, at most 28 characters. The window becomes mn-<PR>-<slug>."""
    words = [w for w in re.sub(r'[^a-z0-9]+', ' ', (title or '').lower()).split() if w not in STOP]
    out = ''
    for w in words[:4]:
        nxt = f"{out}-{w}" if out else w
        if len(nxt) > 28:
            break
        out = nxt
    return out or f"issue-{n}"


def brief_text(n, title, branch, pr, runner=runners.LOCAL, on=None):
    """The brief of a worker. tangentswarm #190: a cloud agent gets this same text, with only
    the runner lines of runners.SWAPS changed (runner='cloud'). on: (PR, branch) that the PR
    builds on (tangentswarm #164), or None."""
    from . import edgecases
    from .gatechecks import AFTER_REPORT_RULE, DRIVER_RULE, NO_UI_RULE, RM_RULE, SCRATCH_RULE, SHOTS_RULE, STATUS_RULE
    BODY_RULE = prbody.RULE
    base = on[1] if on else 'main'
    cut = (f"cut from origin/{base}, the branch of PR #{on[0]}, which this PR builds on" if on
           else "cut from origin/main")
    stack = (f"This PR targets {base}, so it shows only its own commits; keep it there. When #{on[0]} "
             "merges, GitHub moves its base to main; then merge origin/main. ") if on else ''
    return runners.for_runner((
        f"Task #{n}: {title}\n\n"
        f"Read the issue first, with its comments: gh issue view {n} --comments --repo {REPO}. "
        f"Follow the issue as written. If it leaves a real choice open that only {localcfg.HUMAN} can make, "
        f"call report_status(state='needs-input', pr={pr}, window=<your window>, question='<the "
        "question>') (or needs_input(pr, question) of the tangentswarm MCP server) and end your turn; do "
        f"not guess. Never ask {localcfg.HUMAN} in your pane. The question goes on your PR and must stand on its own: "
        "what the PR is for, the choice in plain English, the options with what each one changes, and your "
        "pick; never only 'see the issue'.\n\n"
        f"{REPORT_RULE.format(pr=pr)}\n\n"
        f"Rules: you are in your own worktree on branch {branch}, {cut}; draft PR #{pr} "
        f"(base {base}, 'Fixes #{n}', with the PR body template) already exists and is in In Progress. {stack}Never "
        f"post on GitHub: no gh comments or reviews, and no PR edits except the PR body text described "
        f"below; just commit and push to {branch}. Do not rebase and do not "
        f"force-push. {updaterule.MERGE_RULE} Keep comments sparse; every new code file starts with a 1-2 line file-purpose "
        f"header. {runners.TEST_RULE} {runners.SLOT_RULE} {runners.NO_DECISION_RULE} Fix the root cause and cover the neighbor cases. A UI change needs screenshots "
        f"from staging or a local run of the real app, never an isolated component page. {SCRATCH_RULE} {RM_RULE} {SHOTS_RULE} {NO_UI_RULE} {DRIVER_RULE} "
        "Before your final push, stop every dev server, watcher and background test run you started "
        "(kill the pids you started): the handoff does not run while one is left in your worktree. "
        "Before your final push, review your own diff against the edge-case checklist below, and fix what "
        "it finds. When you are done, commit and push, then fill in the PR body: write text under each template "
        "heading, and keep the 'Fixes' line and the swarm brief section as they are. Reply with: what "
        f"changed, the tests you ran and their result. {BODY_RULE} {STATUS_RULE} Then call "
        f"report_status(state='done', pr={pr}, window=<your window>) and end your turn.\n\n"
        f"{AFTER_REPORT_RULE}\n" + edgecases.brief_section()), runner, pr)


def names_task(text, n, branch):
    """True when a brief file is the launcher brief of issue n of REPO on branch (tangentswarm
    #158). Brief files are keyed by the bare PR number, so a file of another repo's PR, or of
    another issue or branch, must not pass."""
    first = (text or '').split('\n', 1)[0]
    return (first.startswith(f"Task #{int(n)}:")
            and f"--repo {REPO}." in text
            and re.search(rf"\bon branch {re.escape(branch)},", text) is not None)


def stale_path(path):
    """<PR>.txt.stale-<YYYYmmdd-HHMMSS>, with -2, -3 ... when that name is taken."""
    base = path.with_name(f"{path.name}.stale-{time.strftime('%Y%m%d-%H%M%S')}")
    out, k = base, 1
    while out.exists():
        k += 1
        out = base.with_name(f"{base.name}-{k}")
    return out


@contextlib.contextmanager
def brief_lock(path):
    """An flock on .<PR>.txt.lock next to the brief, for its read-move-write."""
    with open(path.with_name(f".{path.name}.lock"), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


_CARDS = ('projectItems(first:20){nodes{project{id} agent:fieldValueByName(name:"Agent")'
          '{...on ProjectV2ItemFieldSingleSelectValue{name}}}}')
AGENT_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issueOrPullRequest(number:$n)'
           f'{{...on Issue{{{_CARDS}}} ...on PullRequest{{{_CARDS}}}}}}}}}')


class Launcher:
    def __init__(self, g=None, dry=False, out=print, run=gqlmeter.run, git_dir=None, launch=None, cloud=None,
                 live=None, find_pane=None):
        self.dry, self.out, self.run = dry, out, run
        self._g = g
        self.git_dir = Path(git_dir or GIT)
        self._launch = launch
        self._cloud = cloud  # tests: stands in for cursor_workers.start
        self._live = live  # tests: stands in for launches.claude_live
        self._find_pane = find_pane  # tests: stands in for mainmerge.find_pane

    @property
    def g(self):
        if self._g is None:
            from .advance import hr_gate
            self._g = hr_gate()
        return self._g

    def sh(self, *argv, check=True, input=None):
        def run():
            return self.run([str(a) for a in argv], capture_output=True, text=True, timeout=300, input=input)
        # tangentswarm #916: a fetch that lost a ref-lock race to another worktree runs again
        r = fetchretry.process(run) if argv[0] == 'git' and argv[3:4] == ('fetch',) else run()
        if check and r.returncode:
            raise RuntimeError(f"{' '.join(str(a) for a in argv[:4])}: {(r.stderr or r.stdout).strip()[:300]}")
        return (r.stdout or '').strip()

    def git(self, *args, check=True):
        return self.sh('git', '-C', self.git_dir, *args, check=check)

    # -- the steps --------------------------------------------------------------------
    def pick_branch(self, n, title):
        """The short slug, or slug-<N> when another PR's branch already has that name."""
        # tangentswarm #563: never a name that is protected on any repo (a title "Work"). Codex
        # on PR #570: every candidate is checked, also the -<N> fallback (a list may have both).
        protected = board.protected_anywhere()
        base = slug(title, n)
        free = [c for c in [base, f"{base}-{n}"] + [f"{base}-{n}-{k}" for k in range(2, 6)] if c not in protected]
        if len(free) < 2:
            raise RuntimeError(f"no branch name for #{n}: {base}, {base}-{n} and {base}-{n}-2..5 are protected names")
        b = free[0]
        if not self.git('ls-remote', 'origin', f'refs/heads/{b}', check=False).strip():
            return b
        # tangentswarm #373: a failed read raises. As '' it picked <slug>-<N>, and draft_pr then
        # opened a second PR next to the issue's own PR on <slug>.
        body = self.sh('gh', 'pr', 'list', '-R', REPO, '--head', b, '--state', 'open', '--json', 'body',
                       '--jq', '.[0].body', check=True)
        return b if closes(body, n) else free[1]

    def builds_on(self, n):
        """(PR, branch) when issue n's body says "Builds on #X" and #X is an open PR of REPO,
        else None (tangentswarm #164). Read right before the branch is made."""
        x = stacked.builds_on(self.sh('gh', 'api', f'repos/{REPO}/issues/{int(n)}', '--jq', '.body', check=False),
                              REPO)
        if not x:
            return None

        def read(path):
            out = self.sh('gh', 'api', path, check=False)
            try:
                return json.loads(out) if out.strip() else None
            except ValueError:
                return None
        ref = stacked.parent_branch(read, REPO, x)
        return (x, ref) if ref else None

    def branch(self, n, branch, on=None):
        """Push the scaffold branch (one empty "Start #N" commit on origin/main, or on the
        branch of the PR it builds on: on = (PR, branch)), unless it exists."""
        have = self.git('ls-remote', 'origin', f'refs/heads/{branch}', check=False)
        if have.strip():
            return f"branch {branch} exists"
        base = on[1] if on else 'main'
        self.git('fetch', '-q', 'origin', base)
        if self.dry:
            return f"would push branch {branch}: one empty 'Start #{n}' commit on origin/{base}"
        sha = self.git('commit-tree', f'origin/{base}^{{tree}}', '-p', f'origin/{base}', '-m', f'Start #{n}')
        self.git('push', '-q', 'origin', f'{sha}:refs/heads/{branch}')
        return f"pushed branch {branch} ({sha[:8]}: Start #{n}" + (f", on {base} of #{on[0]})" if on else ")")

    def draft_pr(self, n, title, branch, on=None):
        """(PR number, note): the open PR of the branch, or a new draft PR with the template body.
        on = (PR, branch): the new PR targets that branch and its body says so (tangentswarm #164)."""
        # tangentswarm #373: a failed check (a rate limit) is no answer, not "no PR". It raises,
        # so the launch never runs `gh pr create` for a branch that may have a PR.
        found = (self.sh('gh', 'pr', 'list', '-R', REPO, '--head', branch, '--state', 'open',
                         '--json', 'number', '--jq', '.[0].number', check=True) or '').strip()
        if found.isdigit():
            return int(found), f"draft PR #{found} exists"
        if found not in ('', 'null'):
            raise RuntimeError(f"the open-PR check of {branch} gave {found[:200]!r}, not a PR number: "
                               "the launch stops, so no second PR is opened")
        if self.dry:
            return 0, f"would open a draft PR: {title!r}, Fixes #{n}"
        body = prbody.template(n)
        if on:
            body = body.replace(f'Fixes #{int(n)}\n', f'Fixes #{int(n)}\n\n' + stacked.body_note(REPO, on[0], on[1], branch)
                                + '\n', 1)
        url = self.sh('gh', 'pr', 'create', '-R', REPO, '--draft', '--base', on[1] if on else 'main', '--head', branch,
                      '--title', title, '--body', body)
        m = re.search(r'/pull/(\d+)', url)
        if not m:
            raise RuntimeError(f"gh pr create gave no PR URL: {url[:200]}")
        return int(m.group(1)), f"opened draft PR #{m.group(1)}" + (f" on {on[1]} (builds on #{on[0]})" if on else '')

    def milestone(self, n, pr):
        """Copy the issue's milestone to the PR (REST; swarm-label-sync cannot write
        milestones, and `gh pr edit` fails on the Projects classic deprecation)."""
        ms = self.sh('gh', 'api', f'repos/{REPO}/issues/{n}', '--jq', '.milestone.number // empty', check=False)
        if not ms.strip().isdigit():
            return f"issue #{n} has no milestone"
        if self.dry:
            return f"would set milestone {ms.strip()} on PR #{pr}"
        self.sh('gh', 'api', '-X', 'PATCH', f'repos/{REPO}/issues/{pr}', '-F', f'milestone={ms.strip()}')
        return f"milestone {ms.strip()} set on PR #{pr}"

    def fast_track(self, n, pr):
        """Copy a fast-track label from issue n to its new PR (tangentswarm #155), whoever put
        it on the issue. The issue's labels are read again here, just before the write. Adding
        a label that is there already changes nothing, so a redo is safe."""
        out = self.sh('gh', 'api', f'repos/{REPO}/issues/{n}', '--jq', '[.labels[].name]')
        names = [x for x in (json.loads(out) if out.strip() else []) if board.is_fast_track([x])]
        if not names:
            return f"issue #{n} has no fast-track label"
        if self.dry:
            return f"would put {', '.join(names)} on PR #{pr}"
        self.sh('gh', 'api', '-X', 'POST', f'repos/{REPO}/issues/{pr}/labels',
                *[a for x in names for a in ('-f', f'labels[]={x}')])
        return f"{', '.join(names)} put on PR #{pr}"

    def set_status(self, item, col):
        """tangentswarm #299: a rate-limited move is tried again (cardmove.retry), like every
        board.move_card, and the card's column is read again before the retry."""
        from . import cardmove
        board.need_item(item, col, repo=REPO)  # tangentswarm #573: never item-edit with no item id
        cardmove.retry(lambda: self.sh('gh', 'project', 'item-edit', '--id', item, '--project-id', self.g['project_id'](),
                                       '--field-id', self.g['STATUS_FIELD'], '--single-select-option-id',
                                       board.OPTION[col]),
                       cardmove.DAEMON_WAIT, board.MOVE_SLEEP[0],
                       read=lambda: board.item_column(self.g, item), target=col)

    def board(self, n, pr):
        """The PR card on Project 4 in In Progress; the issue card Backlog -> Active."""
        if self.dry:
            return f"would put PR #{pr} in In Progress and move issue #{n} Backlog -> Active"
        from . import boardcache, harmless
        try:
            item = json.loads(self.sh('gh', 'project', 'item-add', str(board.DEFAULT.number), '--owner', board.DEFAULT.owner,
                                      '--url', f'https://github.com/{REPO}/pull/{pr}', '--format', 'json'))['id']
        except Exception as e:
            # tangentswarm #315: "Content already exists in this project" means the webhook added
            # the card first. That is success: the existing item is read and the launch goes on.
            if not harmless.is_(e, harmless.ALREADY_ON_BOARD):
                raise
            snap = boardcache.snapshot(self.g['gql'], max_age=0)
            found = [it for it, c in boardcache.open_prs(snap) if c['number'] == pr]
            if not found:
                raise RuntimeError(f"PR #{pr}: {harmless.ALREADY_ON_BOARD}, but no item of Project "
                                   f"{board.DEFAULT.number} was found") from e
            item = found[0]['id']
        self.set_status(item, board.IN_PROGRESS)
        snap = boardcache.snapshot(self.g['gql'], max_age=0)
        issue = [it for it, c in boardcache.open_issues(snap) if c['number'] == n]
        note = f"PR #{pr} in In Progress"
        if issue and boardcache.col(issue[0]) == board.BACKLOG:
            self.set_status(issue[0]['id'], board.ACTIVE)
            note += f"; issue #{n} Backlog -> Active"
        boardcache.invalidate()
        return note

    def runner_cards(self, n, pr, cloud=False, worker=None):
        """tangentswarm #189: Runner (tmux or cursor-cloud) and Worker (the tmux window, or the
        cloud agent's page) on the issue card and the PR card. Never raises: the fields only
        show the swarm's record."""
        from . import runnerfield
        if self.dry:
            return f"would set Runner and Worker on #{n} and PR #{pr}"
        try:
            pid = self.g['project_id']()
        except Exception as e:
            return f"runner fields: not set (no project id: {type(e).__name__}: {str(e)[:120]})"
        return runnerfield.set_for(self.g['gql'], pid, REPO, (n, pr),
                                   runnerfield.CLOUD if cloud else runnerfield.TMUX, worker)

    def brief(self, n, title, branch, pr, cloud=False, on=None):
        """The brief file of this launch, and its section in the PR body. tangentswarm #158
        (platform PR #601 got the brief of an older PR #601): a file that does not name this
        issue, repo and branch is moved aside (<PR>.txt.stale-<time>) and a fresh one is
        written; one for this task is kept. The body section is rewritten from the file when
        it differs, so a retry after a failed body edit still fixes it."""
        from . import brief
        path = brief.brief_path(pr)
        if self.dry:
            return path, f"would write the {'cloud ' if cloud else ''}brief {path}"
        path.parent.mkdir(parents=True, exist_ok=True)
        with brief_lock(path):  # read, move aside and write under one lock
            try:
                old = path.read_text()
            except FileNotFoundError:
                old = None
            note = f"brief {path}"
            # tangentswarm #708: a cloud start that Cursor refused for billing falls back to a
            # local Claude, so a cloud brief of this task is written again for a local start
            # (a local brief is kept for a cloud start, as before)
            other = not cloud and old is not None and names_task(old, n, branch) and runners.CLOUD_DONE in old
            if old is None or not names_task(old, n, branch) or other:
                if old is not None:
                    stale = stale_path(path)
                    os.replace(path, stale)
                    note = (f"brief {path} (moved the cloud brief of this task to {stale.name})"
                            if other else f"brief {path} (moved a stale brief of another task to {stale.name})")
                text = brief_text(n, title, branch, pr, runner=runners.CLOUD if cloud else runners.LOCAL,
                                  on=on)
                tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                tmp.write_text(text)
                os.replace(tmp, path)
        try:
            brief.write_brief(pr, replace=True)
        except Exception as e:  # the worker still has the file
            return path, f"{note} (PR body section not written: {str(e)[:120]})"
        return path, note

    def start(self, branch, pr, path, issue=None, cloud=False):
        """Start the worker. Done only when a claude process runs in its pane (MethBot
        2026-11-15 3:55 AM ET: #537-#542 got a window with only a bash prompt) and has the
        brief line; then the unstarted record goes. A memory hold keeps the record (no held
        list, tangentswarm #40). A Claude that runs without the brief line keeps
        the record (slots.brief_pending) for the retry. Raises otherwise. cloud: a Cursor
        cloud agent is the worker (tangentswarm #188); a failed start keeps the record."""
        if cloud:
            if self.dry:
                return f"would start a Cursor cloud agent on {branch}"
            from . import cursor_workers, startfail
            note = (self._cloud or cursor_workers.start)(pr, branch, issue, str(path) if path else None)
            agent = cursor_workers.record(pr) or {}
            url = agent.get('url')
            if url and issue is not None:  # tangentswarm #189: the agent's page in Worker
                note = f"{note}; {self.runner_cards(issue, pr, cloud=True, worker=url)}"
            if agent and agent.get('status') not in cursor_workers.ENDED:  # not a hold or a model question
                startfail.started(REPO, pr)
            return note
        if self.dry:
            return f"would start the worker: swarm-start-scoped {branch}, then send the brief line"
        from . import slots, startgate
        k = startgate.key(REPO, issue or pr)
        # tangentswarm #955: the memory and the load again, right before the start: the setup takes
        # about a minute, and other starts were claimed or ran meanwhile
        with slots.start_slot(k, also=[startgate.key(REPO, pr)]) as hold:
            if hold:  # like a memory hold: the unstarted record stays
                return f"worker held ({hold}): the cascade starts it when capacity frees"
            return self.start_here(branch, pr, path, issue, k)

    def start_here(self, branch, pr, path, issue, k):
        """The local start of start(), with its claim k held (startgate)."""
        from . import launches, slots, startgate
        what, detail = (self._launch or launches.launch)(branch, pr=pr, brief=str(path) if path else None)
        if what == 'held':  # no held list (#40): the unstarted record stays, and the cascade retries it
            return (f"worker held (memory): the cascade starts it when memory frees "
                    f"({detail.get('window') if isinstance(detail, dict) else ''})")
        if what == 'refused':
            e = RuntimeError(f"swarm-start-scoped refused: {str(detail)[-300:]}")
            e.refused = str(detail.get('refused') or detail) if isinstance(detail, dict) else str(detail)
            raise e  # tangentswarm #868: the wake has the whole text (start_failed)
        pane = detail.get('pane') if isinstance(detail, dict) else None
        cmd = self.pane_command(pane) if pane else None
        if cmd not in ('claude', 'node'):
            raise RuntimeError(f"no claude runs in {pane or 'the window'} after the start (it runs {cmd or 'nothing'})")
        from . import startfail, workeragent
        startgate.started(k)  # tangentswarm #955: it counts until the load shows it
        workeragent.log_start(pr, REPO, 'claude', source='launcher')  # the worker runs from now
        startfail.started(REPO, pr)  # tangentswarm #868: the next failure wakes swarmbot again
        if detail.get('brief_error'):
            slots.brief_pending(pr, pane, detail.get('unit'), path, branch=branch, issue=issue)
            return (f"worker launched in {detail.get('window')} ({pane}, claude runs); brief not sent: "
                    f"{detail['brief_error'][:120]}; the start retry sends it")
        slots.unstarted_done(pr)
        return f"worker launched in {detail.get('window')} ({pane}, claude runs)"

    def pane_command(self, pane):
        return self.sh('tmux', 'display-message', '-p', '-t', pane, '#{pane_current_command}', check=False)

    def agent(self, n):
        """The worker agent of issue (or PR) n, its labels and Agent field read now (tangentswarm
        #231, #1029). Raises workeragent.UnsupportedAgent for a card that asks for the cloud or for
        any agent but Claude: swarm-start-scoped starts a local Claude only."""
        out = self.sh('gh', 'issue', 'view', str(n), '-R', REPO, '--json', 'labels', '--jq', '[.labels[].name]')
        agent, cloud = workeragent.route(json.loads(out) if out.strip() else [], self.agent_field(n))
        if (agent, cloud) != (workeragent.DEFAULT, False):
            raise workeragent.NotSetUp(
                f"#{n} asks for a {agent} worker{' in the cloud' if cloud else ''}, but platform launches start "
                "a local Claude only (swarm-start-scoped)")
        return agent

    def agent_field(self, n):
        """The Agent field of the platform board's card of issue or PR n, or None."""
        owner, name = REPO.split('/')
        out = self.sh('gh', 'api', 'graphql', '-f', f'query={AGENT_Q}', '-f', f'owner={owner}', '-f', f'name={name}',
                      '-F', f'n={int(n)}', '--jq', '.data.repository.issueOrPullRequest.projectItems.nodes')
        for it in (json.loads(out) if out.strip() else None) or []:
            if (it.get('project') or {}).get('id') == board.DEFAULT.id:
                return (it.get('agent') or {}).get('name')
        return None

    def launch(self, n, title, cloud=False):
        """Launch issue n. Returns the steps done; raises with the failed step's text, or
        Deferred when there is no live capacity (then nothing is made, and the issue stays in
        Backlog, which is the queue: tangentswarm #40). cloud: the worker is a Cursor cloud
        agent (tangentswarm #188), which needs no tcode capacity."""
        from . import blockers, covered, slots, startgate, umbrella
        if not self.dry:  # tangentswarm #189: a fresh read right before anything is made
            umbrella.check(REPO, n)  # tangentswarm #982: raises umbrella.Plan (a Blocked): no worker, no PR
            blockers.check(REPO, n)  # raises blockers.Blocked: nothing made, it stays in Backlog
            covered.check(REPO, n)  # tangentswarm #517, #651: raises covered.Covered; the card goes to Needs Input
        if not self.dry and not cloud:
            free, why = slots.capacity(mine=1)  # this launch's own spool request is counted
            if free <= 0:
                raise Deferred(f"no capacity for issue #{n}: {why}; it stays in Backlog")
            # tangentswarm #955: claim the start before the setup, so a launch at the same time counts it
            with slots.start_slot(startgate.key(REPO, n)) as hold:
                if hold:
                    raise Deferred(f"no capacity for issue #{n}: {hold}; it stays in Backlog")
                return self.make(n, title)
        return self.make(n, title, cloud=cloud)

    def make(self, n, title, cloud=False):
        """The steps of launch(), after its checks."""
        from . import slots
        agent = self.agent(n)  # an agent label the launcher cannot serve makes nothing
        if cloud:  # tangentswarm #188: the worker of a cloud launch is a Cursor cloud agent
            agent = workeragent.CURSOR
        branch = self.pick_branch(n, title)
        on = self.builds_on(n)  # tangentswarm #164
        steps = [f"worker agent {agent}", self.branch(n, branch, on)]
        pr, note = self.draft_pr(n, title, branch, on)
        steps.append(note)
        if not self.dry:
            # Codex on PR #26: from here the PR exists and the picker skips the issue, so the
            # launch is recorded as unstarted at once (setup pending, a start in flight). A
            # failed setup step is redone by retry_starts -> start_existing; the record also
            # holds the launch's slot, so "launching" can end now.
            slots.mark_named([n])
            with slots.update() as d:
                d['unstarted'][str(pr)] = dict(branch=branch, issue=n, title=title, brief='', setup='pending',
                                               at=time.time(), queued=time.time(), agent=agent,
                                               **({'cloud': True} if cloud else {}),
                                               **({'on': list(on)} if on else {}))  # a setup retry needs it
            slots.launch_done(n)
        try:
            path, notes = self.setup(n, title, branch, pr, cloud=cloud, on=on)
            steps += notes
            steps.append(self.start(branch, pr, path, issue=n, cloud=cloud))
        except Exception as e:
            if not self.dry:
                start_failed(pr, branch, e)
            raise
        return steps

    def setup(self, n, title, branch, pr, cloud=False, on=None):
        """Milestone, fast-track label, board cards and brief of a launched PR (each step is safe to redo).
        Returns (brief path, notes) and marks the unstarted record's setup done. on: (PR,
        branch) that the PR builds on (tangentswarm #164), for the brief."""
        from . import slots
        notes = [self.milestone(n, pr), self.fast_track(n, pr), self.board(n, pr)]
        # tangentswarm #189: a local worker's window is known now (swarm-start-scoped names it
        # <code>-<PR>-<branch>); a cloud agent's page is set when the agent starts (start)
        notes.append(self.runner_cards(n, pr, cloud=cloud, worker=None if cloud else runnerfield_window(pr, branch)))
        path, note = self.brief(n, title, branch, pr, cloud=cloud, on=on)
        notes.append(note)
        if not self.dry:
            with slots.update() as d:
                if str(pr) in d['unstarted']:
                    d['unstarted'][str(pr)].update(brief=str(path), setup='done')
        return path, notes

    def start_existing(self, pr, rec):
        """Retry the worker start of a launched PR with no Claude; an unfinished setup is
        redone first."""
        from . import launches, slots
        cloud = bool(rec.get('cloud'))
        state = self.sh('gh', 'pr', 'view', str(pr), '-R', REPO, '--json', 'state', '--jq', '.state',
                        check=False).strip()
        if state and state != 'OPEN':  # Codex on PR #26: a closed launch must not start again
            slots.unstarted_done(pr)
            return f"PR #{pr} is {state.lower()}: its unstarted record is dropped, no worker start"
        if rec.get('brief_pane'):
            if self.pane_command(rec['brief_pane']) in ('claude', 'node'):
                if rec.get('unit'):  # the Claude this launch started: wait for it in its scope
                    launches.send_brief(rec['brief_pane'], rec.get('unit'), rec['brief'])  # raises: retried later
                else:  # tangentswarm #151: a Claude that a resume or an earlier start made
                    launches.tell_brief(rec['brief_pane'], rec['brief'])  # raises: retried later
                slots.unstarted_done(pr)
                return f"brief line sent to the running Claude in {rec['brief_pane']}"
            with slots.update() as d:  # its Claude is gone: start a worker again
                d['unstarted'].get(str(pr), {}).pop('brief_pane', None)
        path = rec.get('brief') or None
        if rec.get('setup', 'done') != 'done' or not path:
            if rec.get('issue') is None:
                # Codex on PR #46: a row of the retired held list may have no brief and no
                # issue (swarm-launch never needed them); start it with no brief, as before
                if rec.get('setup', 'done') != 'done':
                    raise RuntimeError(f"PR #{pr}: setup is not done and the record names no issue")
            else:
                path, _ = self.setup(int(rec['issue']), rec.get('title') or f"Issue #{rec['issue']}",
                                     rec['branch'], pr, cloud=cloud,
                                     on=tuple(rec['on']) if rec.get('on') else None)
        if not cloud and rec.get('branch'):  # after the setup (Codex on PR #253): board and brief first
            live = (self._live or launches.claude_live)(rec['branch'])
            if live:
                return self.brief_to_live(pr, dict(rec, brief=str(path) if path else ''), live)
            try:  # tangentswarm #1029: the card can name another worker since the launch
                self.agent(rec.get('issue') or pr)
            except workeragent.UnsupportedAgent as e:
                slots.unstarted_retry(pr)  # the record stays: it starts when the card asks for Claude again
                return f"no local worker start: {e}"
        return self.start(rec['branch'], pr, path, issue=rec.get('issue'), cloud=cloud)

    def brief_to_live(self, pr, rec, live):
        """tangentswarm #151 (platform #567, #612): a Claude already runs in the PR's worktree
        (a resume or an earlier start made it), so swarm-start-scoped refuses every start, and
        the record was retried forever. Never start a worker here: send the brief line to the
        live Claude's pane, and the record goes. A busy Claude keeps the record with its pane
        (brief_pane), so the retry sends only the brief line. With no brief or no pane found,
        the record goes, with a notice: no start can succeed while that Claude runs."""
        from . import launches, mainmerge, slots
        path = rec.get('brief') or ''
        pane = (self._find_pane or mainmerge.find_pane)({'number': int(pr), 'branch': rec.get('branch')})
        if not path or not pane:
            slots.unstarted_done(pr)
            return (f"a Claude runs in the worktree ({live[:160]}); no worker start. "
                    + (f"STALE_START: no tmux pane of #{pr} was found, so the brief {path} was not sent; "
                       "the record is dropped" if path else "The record has no brief: it is dropped"))
        with slots.update() as d:  # a failed send below is retried as the brief line only
            if str(pr) in d['unstarted']:
                d['unstarted'][str(pr)].update(brief_pane=pane, unit=None)
        launches.tell_brief(pane, path)  # raises: retried later
        slots.unstarted_done(pr)
        return f"a Claude runs in the worktree ({pane}): brief line sent, no worker start"


def runnerfield_window(pr, branch):
    """The Worker text of a platform worker: swarm-start-scoped's window <code>-<PR>-<branch>
    (/ in the branch becomes -) in the agents session."""
    from . import runnerfield
    return runnerfield.tmux_worker(f"{board.window_code(REPO)}-{int(pr)}-{branch.replace('/', '-')}")


def start_failed(pr, branch, e):
    """tangentswarm #868: a failed worker start of PR pr counts toward one swarmbot wake
    (startfail.failed), with the whole refusal text of swarm-start-scoped. Never raises."""
    from . import startfail
    return startfail.failed(REPO, pr, branch, getattr(e, 'refused', None) or f'{type(e).__name__}: {e}')


def execute_start(req):
    """The spool op 'start' (daemon side): {pr}: start the worker of an unstarted launch."""
    from . import slots
    pr = int(req['pr'])
    rec = slots.load()['unstarted'].get(str(pr))
    if not rec:
        return {'ok': True, 'pr': pr, 'note': 'not in the unstarted list'}
    from . import eventdb
    try:
        note = Launcher().start_existing(pr, rec)
    except Exception as e:
        slots.unstarted_retry(pr)
        eventdb.log_event('start', source='launcher', pr=pr, actor=rec.get('branch'),
                          error=f'{type(e).__name__}: {str(e)[:300]}')
        start_failed(pr, rec.get('branch'), e)
        raise
    eventdb.log_event('start', source='launcher', pr=pr, actor=rec.get('branch'), notes=[note])  # tangentswarm #32
    from .stophook import say
    say(f"start #{pr} (issue #{rec.get('issue')}): {note}")
    return {'ok': True, 'pr': pr, 'note': note}


class Deferred(Exception):
    """No live capacity: the launch made nothing, and the issue stays in Backlog."""


def execute(req):
    """The spool op 'launch' (daemon side): {issue, title, cloud}."""
    from . import blockers, covered, slots
    n, title = int(req['issue']), req.get('title') or f'Issue #{req["issue"]}'
    from . import eventdb
    try:
        steps = Launcher().launch(n, title, **({'cloud': True} if req.get('cloud') else {}))
    except covered.Covered as e:  # tangentswarm #517, #651: an open PR may already do it; the owner decides
        slots.launch_done(n)
        eventdb.log_event('launch', source='launcher', action='covered', pr=None, actor=title[:80], notes=[str(e)])
        from .stophook import say
        say(f"launch #{n}: {e}")
        return {'ok': True, 'issue': n, 'covered': str(e)}
    except blockers.Blocked as e:  # tangentswarm #189: it launches once its blockers close
        slots.launch_done(n)
        eventdb.log_event('launch', source='launcher', action='blocked', pr=None, actor=title[:80], notes=[str(e)])
        from .stophook import say
        say(f"launch #{n}: {e}; it stays in Backlog")
        return {'ok': True, 'issue': n, 'blocked': str(e)}
    except workeragent.UnsupportedAgent as e:  # tangentswarm #1029: the card changed since the pick
        slots.launch_done(n)
        eventdb.log_event('launch', source='launcher', action='not-local', pr=None, actor=title[:80], notes=[str(e)])
        from .stophook import say
        say(f"launch #{n}: {e}; it stays in Backlog")
        return {'ok': True, 'issue': n, 'not_local': str(e)}
    except Deferred as e:
        # the picker may name it again when capacity is free; #994: the daemon looks for that
        slots.launch_done(n, refused=str(e))
        from .stophook import say
        say(f"launch #{n}: {e}")
        return {'ok': True, 'issue': n, 'deferred': str(e)}
    except Exception as e:
        slots.launch_done(n)  # free it for the picker: a later pass may try again
        eventdb.log_event('launch', source='launcher', action=f'issue #{n}', actor=title[:80],
                          error=f'{type(e).__name__}: {str(e)[:300]}')
        raise
    m = next((re.search(r'PR #(\d+)', s) for s in steps if re.search(r'PR #(\d+)', s)), None)
    eventdb.log_event('launch', source='launcher', action=f'issue #{n}', pr=int(m.group(1)) if m else None,
                      actor=title[:80], notes=steps)  # tangentswarm #32
    from .stophook import say
    say(f"launch #{n}: " + '; '.join(steps))
    return {'ok': True, 'issue': n, 'steps': steps}
