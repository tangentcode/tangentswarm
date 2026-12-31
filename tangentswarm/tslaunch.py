"""Project 6 launcher: start a Backlog worker with no AI (tangentswarm #98).

Before, the Project 6 Backlog pull (p6merge.pull, tangentswarm #89) sent its picks to MethBot
in one 'pull' POST, and an LLM run started each worker by hand. swarm-start-scoped and
tangentswarm.launcher serve platform only (Project 4, mn- windows, platform worktrees). Now
the pull queues one spool request per pick (op 'tslaunch'); the swarm-promoted daemon serves
each in its own process, outside swarm-workers.slice, and runs these steps:

  1. branch <slug> (launcher.slug of the title; <slug>-<N> when another PR has that name)
     from origin/<base> (the board's base, default main), with one empty "Start work on <repo name> #N" commit, pushed
  2. the worktree ~/ver/<repo name>.<slug> (worktrees.ensure_worktree), then a draft PR
     (base <base>, body "Fixes #N"). tangentswarm #372: the worktree comes first, so a
     worktree that cannot be made (a dirty clone that the sync refuses) leaves no empty draft
     PR in In Progress: the issue stays in Backlog, and a pull launches it again.
     tangentswarm #164: an issue body with a line "Builds on #X", where #X is an open PR of the
     same repo, gets its branch from origin/<X's branch> and a draft PR that targets that
     branch, with "Builds on #X" and a compare link in its body (stacked.py). So the PR shows
     only its own commits and files.
  3. the PR card on Project 6 in In Progress; the issue card Backlog -> Active; Runner (tmux)
     and Worker (agents:<window>) on both cards (runnerfield, tangentswarm #189)
  4. the brief file BRIEF_DIR/<code>-<PR>-<slug>.md
  5. the window <code>-<PR>-<slug> (the board's window_code: swarm for tangentswarm, meth for
     methodology) in the agents session: a bash shell in the worktree, then the worker agent in its own scope in
     swarm-workers.slice, then the brief line when its prompt is ready

The worker agent (tangentswarm #231) is Claude, or the one an agent:<name> label of the issue
picks (workeragent.from_labels). An agent the swarm cannot run yet is refused before anything
is made (workeragent.refuse), with every reason. The agent is in the draft PR body ("Worker
agent: <name>"), its label is copied to the PR, and it is in the launch's event row.

The Agent field and the `cloud` label (tangentswarm #1030, methodology #456): the Agent field of the
card picks the agent, and an agent:<name> label is the fallback. With `cloud`, the worker runs in
the cloud of its vendor (cloudworkers): the same branch, draft PR, cards and brief, but no
worktree, no window, no admission, no worker cap and no load gate. A card whose route is not set
up stays in Backlog with one comment (workeragent.NotSetUp).

An issue and the PR that fixes it are always in the same repo (tangentswarm #114: a closing
link works only within one repo, so tangentswarm #107 stayed open in Active after its PR,
methodology #111, merged). The launch is refused, and says why, when it is asked for a PR in
another repo (pr_repo) or when an open PR of another repo already closes the issue.

An issue with an open blocker (GitHub's native "Blocked by" relationship, blockers.py,
tangentswarm #189) is not launched: run() reads its blockers again right before anything is
made, raises blockers.Blocked, and drops a held record of it. The issue stays in Backlog,
and the pull picks it once its blockers are closed. A plan issue that only groups child issues is
refused the same way (umbrella.py, tangentswarm #982), and so is a card of a tracking-only board
without the `swarm` label (tracking.py, tangentswarm #1017).

Each step is safe to run again: an existing branch, open PR, card, brief, worktree or window
is reused. A window that already runs an agent, or a worktree with a live Claude, starts
nothing. Memory admission (launches.admits) is checked first: when it holds, nothing is
made and the issue stays in Backlog (Deferred). When retry_held queued the launch, it goes back
to the held queue with its first place (tangentswarm #920): the issue of a held first start is
Active, so no pull would launch it again. A launch keyed by a PR (kind PR, a rework start) is
kept there from its first deferral (tangentswarm #942): it has no Backlog issue. A failed or deferred launch that came from
a pull is one MethBot exception (once per merge and issue), so a person can follow it.

The worker cap (tangentswarm #285, p6cap): run() is the one launch function of every path
(the Backlog pull, the idle sweep, swarmbot's and a person's direct launches). Under the cap
lock (p6cap.slot), held across the check and the start, it counts the live Project 6
workers. At the cap (p6cap.LIVE_TARGET), nothing is made: the launch is kept in the held
queue (hold, AtCap), and swarm-promoted queues it again when a slot is free (retry_held).
A held launch counts as in flight, so the pull does not pick its issue again.

A held first start (tangentswarm #388): the gate is read again right before the start, after
the branch, the worktree, the draft PR and the cards are made. When it holds there, the PR is
In Progress with no worker. So the launch marks the PR as held: a local record (held_pr,
tslaunch-held-prs.json, keyed by repo and PR) with the reason, the tslaunch-held label on the
PR, and one PR comment that says why. The sanity check (no-live-claude) and the unpark (a
wake of the PR's parked session) read the record: the PR waits for its start, it is not lost,
and there is no session to wake. The run again (retry_held) starts in the same worktree with
the same PR, then takes the mark off.

A branch checked out by hand (tangentswarm #606, minbot#5): when the branch is checked out in
another worktree of the plain checkout (one made by hand), git cannot make ~/ver/<name>.<slug>.
A clean tree under the agent root, with no pane or process in it, whose HEAD is the PR head or
behind it, is moved to ~/ver/<name>.<slug> and is the worker's worktree there
(worktrees.ensure_worktree adopt=True, read under the repo lock; a tree behind is
fast-forwarded). The move makes it a normal worker tree: the cap, the worker discovery and a
later launch (the existing worktree) find it by its name. Any other one (dirty, ahead, a live process) is not
retried: the card (the PR's, else the issue's) goes to Needs Input with a one-line comment that
names the path, and MethBot gets one exception (key launch:<repo>#<n>). The launch raises
Parked, which execute reports as no fail.

A launch incomplete (tangentswarm #372): when a step fails after the issue has its open PR
(the worktree on a run again, the labels, the cards, the brief or the start), the launch is
kept in the held queue too, with its fail count (fails) and a wait (not_before, now +
INCOMPLETE_WAIT s). retry_held queues it again after the wait, when a slot is free, so the PR
does not stay in In Progress with no worker. After INCOMPLETE_TRIES fails it is not kept: the
idle sweep (sweep.py) finds the PR later, and the MethBot exception of each fail names it.

A rate limit (tangentswarm #409): a GitHub rate limit at any step of run() (gqlmeter.RateLimited,
or an error whose text is a rate-limit error) is not a fail. The launch is kept in the held
queue with the reset time as its not_before (now + RATE_WAIT s when the reset is unknown), and
its fail count does not grow. retry_held queues it again after the reset. A PR that this run
opened gets the held-PR record (no label, no comment: GitHub is limited), so the sanity check
and the unpark do not wake a session that was never started. The run again finds the open PR
(open_pr, #373) and opens no second one.
"""
import json
import os
import re
import subprocess
from pathlib import Path

from . import blockers, board, covered, gqlmeter, localcfg, nocode, p6cap, runnerfield, runners, stacked, startgate, tracking, umbrella, workeragent
from .worktrees import CheckedOutElsewhere

INCOMPLETE_TRIES = int(os.environ.get('SWARM_P6_INCOMPLETE_TRIES', '3'))  # fails of one launch kept again
INCOMPLETE_WAIT = int(os.environ.get('SWARM_P6_INCOMPLETE_WAIT', '600'))  # s before a fail is retried
RATE_WAIT = int(os.environ.get('SWARM_P6_RATE_WAIT', '900'))  # s before a rate-limited launch, reset unknown

OLD_NAME = 'p6launch'  # tangentswarm #905: the name of this module, its state files and its label before


def state_file(name):
    """The state file tslaunch-<name>, beside the watch state (read at call time: tests move
    STATE). tangentswarm #905: a p6launch-<name> of the version before the rename is taken
    over first (adopt_state), so no held launch or record is lost."""
    from . import alerts
    new = Path(alerts.STATE).parent / f'tslaunch-{name}'
    old = new.with_name(f'{OLD_NAME}-{name}')
    if old.exists():
        adopt_state(old, new)
    return new


def adopt_state(old, new):
    """Move the records of the old state file into the new one, then remove the old one. It runs
    under both locks: a process of the old version that still runs takes the old one. Such a
    process can write the old file again after the move, so each call merges what it finds: per
    key the record with the later time (at) stays, the new file's on a tie. A stop between the
    write and the remove is safe: the next call merges again. Do not call it under the new
    file's lock."""
    import fcntl
    with open(new.with_name(new.name + '.lock'), 'a') as a, open(old.with_name(old.name + '.lock'), 'a') as b:
        fcntl.flock(a, fcntl.LOCK_EX)  # released when the files close
        fcntl.flock(b, fcntl.LOCK_EX)
        if not old.exists():
            return  # another process took it over
        if not new.exists():
            os.replace(old, new)  # as it is: a broken file stays broken for its strict reader
            return
        try:
            recs = failed_records(new)
        except ValueError:
            return  # a broken new file: its reader reports it, and the old file waits
        try:
            was = failed_records(old)
        except ValueError:
            os.replace(old, old.with_name(old.name + '.bad'))  # kept for a person to read
            return

        def at(rec):
            return float(rec.get('at') or 0) if isinstance(rec, dict) else 0.0
        for k, rec in was.items():
            if k not in recs or at(rec) > at(recs[k]):
                recs[k] = rec
        tmp = new.with_name(f'.{new.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(recs, sort_keys=True))
        os.replace(tmp, new)
        old.unlink(missing_ok=True)


# tangentswarm #220: the repos, window codes, checks and base branches come from each board's
# [[boards]] entry in config.toml (board.Board). Any board that runs the swarm flow
# (Board.swarm_flow) gets the launch; a "manager" board launches its own workers.

ITEM_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  issueOrPullRequest(number:$n){
   ...on Issue{state title body subIssuesSummary{total} labels(first:30){nodes{name}} milestone{title dueOn} closedByPullRequestsReferences(first:20, includeClosedPrs:false){
     nodes{number state headRefName repository{nameWithOwner}}}
    projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
    agent:fieldValueByName(name:"Agent"){...on ProjectV2ItemFieldSingleSelectValue{name}}}}}
   ...on PullRequest{state title headRefName labels(first:30){nodes{name}} projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}
    agent:fieldValueByName(name:"Agent"){...on ProjectV2ItemFieldSingleSelectValue{name}}}}}}}}"""

# tangentswarm #1030: the Agent field of one card, for a card that projectItems leaves out (#544)
AGENT_Q = """query($id:ID!){node(id:$id){...on ProjectV2Item{
  agent:fieldValueByName(name:"Agent"){...on ProjectV2ItemFieldSingleSelectValue{name}}}}}"""


PR = 'pr'  # tangentswarm #474: the kind of a launch keyed by its open PR, not by an issue


class Parked(Exception):
    """tangentswarm #606: the branch is checked out in a worktree made by hand that the worker
    cannot use. The card is in Needs Input and MethBot has one exception: not a fail to retry."""


class Deferred(Exception):
    """Memory or CPU admission holds the start: nothing was made. The issue stays in Backlog, or
    a launch from the held queue goes back there (tangentswarm #920). A launch keyed by a PR is
    always kept there (tangentswarm #942)."""


class AtCap(Exception):
    """The worker cap is reached: nothing was made, and the launch is in the held queue."""


class RateHeld(AtCap, RuntimeError):
    """tangentswarm #409: a GitHub rate limit stopped the launch. It is in the held queue with
    the reset time as its not_before; retry_held launches it again after the reset."""


def rate_limited(e):
    """True for gqlmeter.RateLimited or an error whose text is a GitHub rate-limit error. No
    GitHub call (gqlmeter.limited may run `gh api rate_limit`)."""
    return isinstance(e, gqlmeter.RateLimited) or gqlmeter.is_rate_limit(str(e))


def rate_reset(e, now):
    """The epoch time after which a launch stopped by rate limit e may run again."""
    reset = getattr(e, 'reset', None)
    if not reset and gqlmeter.TALLY.get('remaining') == 0:
        reset = gqlmeter.TALLY.get('reset')
    try:
        reset = float(reset) if reset else None
    except (TypeError, ValueError):
        reset = None
    return reset if reset and reset > now else now + RATE_WAIT


class CannotReuse(RuntimeError):
    """tangentswarm #711: the issue's open PR is on a branch this launch may not reuse (a
    protected branch, or a PR that is not the issue's own). A run again gives the same answer
    until a person acts, so execute gives up after GIVE_UP_TRIES of it in a row."""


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


# -- tangentswarm #818: a given brief that is message text, not a file -----------------------

def looks_like_path(text):
    """True when text reads as one absolute path (one line, no blanks): a brief file that is
    gone, not message text."""
    t = str(text or '')
    return t.startswith('/') and not any(c.isspace() for c in t)


def restart_brief_path(repo, pr, base=None):
    """The restart brief of repo#pr: keyed by owner, repo and PR, so two repos never share one."""
    owner, name = repo.split('/', 1)
    return Path(base or brief_dir()) / f"restart-{owner}-{name}-{int(pr)}.md"


def restart_brief_text(repo, pr, text, launch):
    return (f"# Restart brief: {repo} PR #{int(pr)}\n\n"
            "The swarm was asked to start you with the message below in place of a brief file.\n\n"
            f"## The message\n\n{str(text).strip()}\n\n"
            f"## Your launch brief\n\nYour launch brief is in {launch}. Read the whole file too, and "
            "follow it, together with the message above. It names your branch, the PR, the tests "
            "and how to report.\n")


def pr_brief_path(repo, pr, base=None):
    """The fallback brief of a PR launch with no launch brief: keyed by owner, repo and PR."""
    owner, name = repo.split('/', 1)
    return Path(base or brief_dir()) / f"pr-{owner}-{name}-{int(pr)}.md"


def pr_brief_text(repo, pr, branch, wt, b=None):
    """tangentswarm #818 (Codex on PR #819): the brief of a worker started on open PR repo#pr
    when no launch brief of the PR is found. The PR is the task: it may close no issue, or name
    its issue in another repo, so no issue number is made up from the PR number."""
    from .gatechecks import AFTER_REPORT_RULE
    from .webhook import NOTE_RULE
    b = b or board.for_repo(repo) or board.DEFAULT
    return (
        f"# {repo} PR #{int(pr)}: a worker start on the PR\n\n"
        f"You are in {wt} on branch {branch}. The PR is #{int(pr)} (https://github.com/{repo}/pull/{int(pr)}). "
        "You own it. No launch brief of this PR was found.\n\n"
        f"1. The spec: read the PR, its commits, reviews and comments: gh pr view {int(pr)} --repo {repo} "
        "--comments. When the PR body names an issue (in this repo or in another one, as OWNER/REPO#N), "
        f"read that issue too. PR #{int(pr)} is a PR number, not an issue number.\n"
        f"2. Checks: {b.checks_for(repo).rstrip('.')}. They must pass. "
        f"{runners.SLOT_RULE} {runners.NO_DECISION_RULE}\n"
        f"3. Commit and push. Rebase on {b.base_for(repo)} when the branch conflicts; never merge it in. "
        f"Run `gh pr ready {int(pr)} -R {repo}`, then comment `@codex review` ONCE per head, then end your "
        "turn: the swarm relays the Codex review to you and resumes you.\n"
        "4. When Codex is clean on the current head, report done through the swarm MCP (handoff).\n\n"
        f"{CLOSING_RULE}\n\n"
        f"{NOTE_RULE}\n\n"
        "Do not ask questions in the pane. Ask only through the swarm MCP needs_input tool. "
        + AFTER_REPORT_RULE + "\n")


def write_atomic(path, text):
    """Write text to path through a temp file and a rename, so a reader never sees half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


# tangentswarm #474 (methodology #350): the swarm merges only a PR that closes an issue, and it
# starts a worker by the issue that a PR closes. Every worker brief says how to name the issue.
CLOSING_RULE = ("Keep a closing link in the PR body, for example `Closes #N`, or the swarm cannot merge it. "
                "When the issue lives in another repo (a docs PR for a code issue), name it with a "
                "cross-repo closing keyword: `Closes OWNER/REPO#N`.")


def brief_text(repo, n, title, branch, pr, wt, spec='', b=None, on=None):
    """on: (PR, branch) that the PR builds on (tangentswarm #164), or None."""
    from . import edgecases, updaterule
    from .gatechecks import AFTER_REPORT_RULE
    from .webhook import NOTE_RULE
    name = repo.split('/')[1]
    b = b or board.for_repo(repo) or board.DEFAULT
    base = on[1] if on else b.base_for(repo)
    built = (f"This PR builds on #{on[0]}: its base is {on[1]}, so it shows only its own commits. "
             f"Keep it on {on[1]}; when #{on[0]} merges, rebase on {b.base_for(repo)}.\n\n") if on else ''
    return (
        f"# {name} PR #{pr} / {name} issue #{n}: {title}\n\n"
        f"You are in {wt} on branch {branch}. The draft PR is #{pr} "
        f"(https://github.com/{repo}/pull/{pr}). You own it.\n\n"
        + built +
        f"1. Read the spec: gh issue view {n} --repo {repo} --comments. Implement exactly what it asks, "
        f"with tests for each rule and no network in tests. First check whether {base} already does it; "
        "if so, report that with evidence through needs_input and stop. Other workers build other "
        f"Project {b.number} issues in parallel PRs; keep your change focused, and rebase on {base} if one "
        "merges first.\n"
        f"2. Checks: {b.checks_for(repo).rstrip('.')}. They must pass. "
        f"{runners.SLOT_RULE} {runners.NO_DECISION_RULE}\n"
        f"3. Commit and push. No force-push of shared history and never merge {base} into the branch: "
        f"rebase instead, which is fine before it is merged. {updaterule.REBASE_RULE} {edgecases.SELF_REVIEW} "
        f"Run `gh pr ready {pr} -R {repo}`, then "
        "comment `@codex review` ONCE per head, then end your turn: the swarm relays the Codex review to "
        "you and resumes you. Loop on Codex findings until it is clean. If Codex goes "
        "past about 3 rounds without converging, call needs_input instead of continuing. Keep token use "
        "low: no polling loops. When you fix a finding, fix every place with the same bug and add a test "
        "where code is involved. Reply on each Codex review thread you address and name the fix commit sha in "
        "the reply; do not resolve it: the swarm resolves it at handoff once Codex is clean on the head.\n"
        "4. When Codex is clean on the current head, report done through the swarm MCP (handoff), and "
        "post a PR comment whose first line is exactly `MERGE-READY <full head sha>`. Print MERGE-READY "
        "as the last line too, with the PR URL, the check result, and a short summary. Do not merge. "
        "Report done also when you changed nothing (a finding you found already fixed).\n\n"
        + CLOSING_RULE + " " + nocode.BRIEF_RULE + "\n\n"
        f"If you find the work is already done on {base} or the PR is irrelevant, say so with evidence "
        "through the swarm MCP needs_input tool and stop.\n\n"
        "Rules: no deploys or restarts, and never kill a process you did not start. Do not edit the live "
        "services or ~/bin. Card moves are done from outside. Do not ask questions in the pane. Ask "
        f"questions only through the swarm MCP needs_input tool. Write plain, short sentences. {NOTE_RULE}\n\n"
        f"{AFTER_REPORT_RULE}\n"
        + edgecases.brief_section()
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
    and maybe brief_error; raises when nothing could start. tangentswarm #404: a window that
    already has its pane in wt is used in place of window (sp.worktree_window): one worktree
    never gets a second window."""
    import uuid
    from . import launches, swarm_parking as sp, workeragent
    host = sp.Host()
    window = sp.worktree_window(host, wt, window)
    with sp.flocked(sp.resume_lock(window), blocking=False) as got:
        if not got:
            raise RuntimeError(f"another start of {window} is running")
        existing = sp.live_pane(host, window)
        if existing and existing.get('agent'):
            return dict(window=window, pane=existing['pane'], already=existing['agent'])
        pane, _ = sp.shell_for(host, window, str(wt), existing)
        # tangentswarm #549: the worktree is trusted before the launch line is typed. Without it
        # a worker in a repo whose root was never trusted (bvm, tanco) sat at the trust prompt.
        trusted = sp.pretrust(wt, agent=agent)
        if agent == workeragent.DEFAULT:
            argv, unit = sp.scoped_command(window, resume=False)
        else:
            argv, unit = workeragent.scoped_argv(agent, window, uuid.uuid4().hex[:10])
        host.type_line(pane, sp.launch_line(argv))
    out = dict(window=window, pane=pane, unit=unit)
    if trusted.get('warning'):
        out['trust_warning'] = trusted['warning']
    try:
        send_first_brief(agent, pane, unit, brief_path)
    except Exception as e:  # the agent may run; only the first message failed
        out['brief_error'] = str(e)
    return out


def send_first_brief(agent, pane, unit, brief_path):
    """The brief line to the worker that runs in pane (Claude: in its scope unit). Raises when it
    was not sent."""
    from . import launches, workeragent
    if agent == workeragent.DEFAULT:
        launches.send_brief(pane, unit, str(brief_path))
    else:
        send_brief_to(agent, pane, str(brief_path))


# -- tangentswarm #549: a brief that was not sent is sent again ------------------------------
# start_claude gives up on the brief line when the prompt never came (a trust prompt, a slow
# start). The agent runs, so every later start was refused ("a Claude already runs") and the
# worker stayed blank. The record below names the pane and scope of that agent: the next run of
# the launch sends only the brief line there.

def brief_pending_file():
    return state_file('brief-pending.json')


def _pending_key(repo, pr):
    return f"{repo}#{int(pr)}"  # qualified by repo: PR numbers repeat across the Project 6 repos


def note_brief_pending(repo, pr, window, pane, unit, agent, path=None, now=None):
    """Keep the pane and scope of the worker of repo#pr that has no brief yet."""
    import time
    rec = dict(window=window, pane=pane, unit=unit, agent=agent, at=int(now if now is not None else time.time()))
    _held_rw(path or brief_pending_file(), lambda d: d.__setitem__(_pending_key(repo, pr), rec))
    return rec


def brief_pending(repo, pr, path=None):
    """The record of repo#pr's worker with no brief, or None."""
    rec = held(path or brief_pending_file()).get(_pending_key(repo, pr))
    return rec if isinstance(rec, dict) else None


def drop_brief_pending(repo, pr, pane=None, path=None):
    """Drop repo#pr's record. With pane, only the record of that pane (a newer start wrote
    another one meanwhile: it stays). Returns True when one was dropped."""
    def drop(d):
        rec = d.get(_pending_key(repo, pr))
        if rec is None or (pane and isinstance(rec, dict) and rec.get('pane') != pane):
            return False
        del d[_pending_key(repo, pr)]
        return True
    return _held_rw(path or brief_pending_file(), drop)


def pending_agent(rec, host=None):
    """The agent that runs now in the record's pane, when that pane is still the live pane of
    the record's window, else None (the pane is gone, or the window has another pane). Read
    right before the brief line is sent."""
    from . import swarm_parking as sp
    live = sp.live_pane(host or sp.Host(), rec.get('window')) if rec.get('window') else None
    if not live or live.get('pane') != rec.get('pane'):
        return None
    return running_agent(rec.get('pane'))


def running_agent(pane):
    """The registered agent in the foreground of pane ('claude', 'muse' ...), or None."""
    from . import agents
    if not pane:
        return None
    try:
        return agents.pane_agent(pane).get('agent')
    except agents.NotAnAgentPane:
        return None


def trust_stuck(window, wt, agent, host=None):
    """tangentswarm #585: {window, pane, unit} when the worker of worktree wt is a Claude that
    shows the trust prompt now (so it has no brief), else None. The run again of a launch finds
    it this way when no record of it was kept (minbot #7, 2026-12-13: started by a swarm from
    before #549, 14 hours on the prompt). Reads only: the window of the worktree, its pane, the
    agent there, its screen and the scope unit of its cgroup. Never raises."""
    import re
    from . import swarm_parking as sp, workeragent
    if agent != workeragent.DEFAULT:
        return None
    try:
        host = host or sp.Host()
        window = sp.worktree_window(host, wt, window)
        live = sp.live_pane(host, window)
        if not live or live.get('agent') != agent or not sp._in_tree(live.get('path'), wt):
            return None
        pane = live['pane']
        text, _ = host.screen(pane)
        if not sp.trust_block(text):
            return None
        _, pid = host.agent(pane)
        m = re.search(r'/([^/]+)\.scope$', (host.cgroup(pid) or '') if pid else '')
        if not m:
            return None
        return dict(window=window, pane=pane, unit=m.group(1))
    except Exception:
        return None


def send_brief_to(agent, pane, path, watch=None, tell=None, alert=None):
    """The brief line to a non-Claude agent once its prompt is blank (agents.watch_startup;
    swarm_parking.wait_ready knows Claude only)."""
    from . import agents, launches
    line = launches.brief_line(path)  # tangentswarm #818: raises on a path that is not a brief file
    st = (watch or agents.watch_startup)(pane, agent, wait=120)
    if st['state'] != 'ready':
        blocked = st.get('blocked')
        if isinstance(blocked, dict) and blocked.get('kind') == 'trust_prompt':  # tangentswarm #549
            launches.trust_alert(pane, f"{agent} is on the trust_prompt screen", f"{agent}:{pane}", alert)
        raise RuntimeError(f"{agent} in {pane} is {st['state']}"
                           + (f" ({st['blocked']})" if st.get('blocked') else '') + ": no brief line sent")
    (tell or agents.tell_agent)(pane, line, agent=agent)


def admit():
    """(ok, why): launches' live memory and CPU admission (swarm-start-scoped's rule)."""
    from . import launches
    m = launches.memory()
    return launches.admits(m), launches.describe(m)


class TSLauncher:
    """One launch of one Project 6 issue. Every side effect is a method or an injected
    callable, so the tests run with no network, no tmux and no real git."""

    kind = None  # tangentswarm #474: PR for a launch keyed by its PR (TSPRLauncher)

    def __init__(self, repo, n, title, gql=None, sh=None, git=None, worktree=None, start=None,
                 admit=None, refuse=None, briefs=None, agent_root=None, wt_branch=None, pr_repo=None,
                 check_agent=None, running=None, brief=None, after=None, cap=None, slot=None, held_at=None,
                 hold=None, fails=0, by=None, allow=None, pending=None, pending_agent=None, send=None,
                 stuck=None, trust_tell=None, cloud_host=None):
        if not board.is_flow_repo(repo):
            raise ValueError(f"{repo} is not a repo of a board that runs the swarm flow (no-AI launch)")
        twins = board.same_name(repo)
        if twins:  # Codex on PR #276: ~/ver/<name> and ~/ver/<name>.<slug> would be another repo's too
            raise ValueError(f"{repo} has the same name as {', '.join(twins)}: its clone and worker trees "
                             f"({localcfg.WORKTREES}/{repo.split('/')[1]}.<slug>) cannot be told apart, so no no-AI launch")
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
        self.cloud = False     # tangentswarm #1030: the card has the `cloud` label
        self.agent_field = None  # its Agent field, copied to the PR card
        self._cloud_host = cloud_host  # tests: the processes of cloudworkers
        self._check_agent = check_agent
        self._running = running  # pane -> the registered agent in its foreground, or None
        # tangentswarm #549: the record of a worker with no brief (its file, the read of its
        # pane, the send of the brief line)
        self.pending_path, self._pending_agent, self._send = pending, pending_agent, send
        # tangentswarm #585: the read of a worker on the trust prompt, and the needs-input tell
        self._stuck, self._trust_tell = stuck, trust_tell
        self.notes = []
        # tangentswarm #250: the sweep's brief. Kept as given (tangentswarm #818: it may be
        # message text, not a path); brief() checks it before it goes into the brief line.
        self.brief_file = brief or None
        self.after = after or {}  # the merge whose pull asked for this launch (kept when it is held)
        self.by = by  # 'pull': the Backlog pull asked for it (tangentswarm #420; kept when it is held)
        # tangentswarm #465: the blockers a person overrode when he removed the `blocked` label
        # (['owner/repo#N']; kept when it is held). Only these: any other open blocker holds it.
        self.allow = sorted(set(allow or ()))
        self.held_at = held_at    # when the launch was first held (its place in the held queue)
        self._cap, self._slot, self._hold = cap, slot, hold  # tangentswarm #285: the worker cap
        self.pick = None  # the issue's pick fields (pick_fields), read at launch: its place in the held queue
        self.on = None  # (PR, branch) the issue builds on (tangentswarm #164), read at launch
        self.made = None  # (PR, branch, worktree) once make() made them: a hold then marks the PR (#388)
        self.fails = int(fails or 0)  # tangentswarm #372: earlier fails of this launch after its PR
        self.pr = None  # the issue's open PR, once known (existing_branch or draft_pr)
        self.linked = set()  # tangentswarm #711: the open PRs GitHub links as closing the issue (linked_prs)
        self.made_pr = False  # draft_pr opened the PR in this run (no person had it yet)
        self.made_branch = self.made_wt = None  # the branch and worktree of this run (#409: a rate hold)
        self._park_tell = None  # tests: the MethBot exception of a parked launch (tell_kept's tell)

    # -- tools ------------------------------------------------------------------------------
    def gql(self, q, /, **v):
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
        r = worktrees.git(list(args), self.plain(), check=check)
        return (r.stdout or '').strip()

    def plain(self):
        """The plain checkout ~/ver/<repo name>. tangentswarm #535: it is cloned first when it
        is missing (a board repo that was never cloned on this machine)."""
        from . import worktrees
        made = worktrees.clone_missing(self.repo)
        if made:
            self.note(f"cloned {self.repo} to {made} (the plain checkout was missing)")
        return worktrees.plain_repo(self.name)

    def note(self, line):
        self.notes.append(line)
        return line

    # -- the steps --------------------------------------------------------------------------
    def node(self, n):
        owner, name = self.repo.split('/')
        d = self.gql(ITEM_Q, owner=owner, name=name, n=int(n))
        return ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}

    def linked_prs(self, node):
        """[(PR number, head branch)] of the open PRs of this repo that close the issue. Their
        numbers are kept in self.linked (tangentswarm #711): owns() takes GitHub's link as proof
        that such a PR is the issue's own, whatever form its closing line has."""
        out = [(p['number'], p.get('headRefName') or '')
               for p in ((node.get('closedByPullRequestsReferences') or {}).get('nodes') or [])
               if p.get('state') == 'OPEN' and (p.get('repository') or {}).get('nameWithOwner') == self.repo]
        self.linked = {int(pr) for pr, _ in out}
        return out

    def own_pr_ok(self, node):
        """tangentswarm #988: False when this launch is new work from the Backlog pull. An open PR
        that closes the issue together with others then holds it. A pull launch that runs again
        on the PR it made (its branch has this issue's name), and a launch that is not from the
        pull (rework of a PR that has no worker), go on."""
        names = self.branch_names()
        return self.by != 'pull' or any(br in names for _, br in self.linked_prs(node))

    def branch_names(self):
        """The branch names of this issue, in the order that pick_branch tries them."""
        from .launcher import slug
        b = slug(self.title, self.n)
        return [b, f"{b}-{self.n}"] + [f"{b}-{self.n}-{k}" for k in range(2, 6)]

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
        from . import boards
        if boards.cross_owner(self.board, self.repo):
            # tangentswarm #544: GitHub leaves the card of a repo of another owner (tangentstorm/b4
            # on a tangentcode board) out of projectItems, so the project's own items are read
            return (node.get('state'), *self.board_item(n))
        return node.get('state'), None, None

    def board_item(self, n):
        """(item id, column) of issue or PR n from the project's own items (tangentswarm #544)."""
        from . import boards
        return boards.content_item(self.gql, self.board, self.repo, n)

    def open_pr(self, branch):
        """(number, body) of the open PR of branch, or (None, ''). A failed read raises
        (tangentswarm #373): on 2026-12-07 a rate-limited `gh pr list` read as "no PR", and the
        launch went on to `gh pr create` for branches that had draft PRs. No answer is not "none":
        the launch stops, and its next run reads again."""
        out = self.sh(['gh', 'pr', 'list', '-R', self.repo, '--head', branch, '--state', 'open',
                       '--json', 'number,body', '--jq', '.[0] // empty'], check=True)
        try:
            d = json.loads(out) if (out or '').strip() else {}
        except ValueError:
            raise RuntimeError(f"the open-PR check of {self.repo} {branch} gave no JSON: {out[:200]!r}; "
                               "the launch stops, so no second PR is opened") from None
        return (int(d['number']), d.get('body') or '') if d.get('number') else (None, '')

    def closes(self, body):
        """True when body closes exactly this issue ("Fixes #98", not "#980"). tangentswarm #711:
        the forms GitHub takes are all matched: "Fixes #98", "Fixes: #98", "Fixes owner/repo#98"
        and "Fixes https://github.com/owner/repo/issues/98"."""
        repo = re.escape(self.repo)
        return re.search(rf'(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+'
                         rf'(?:(?:{repo})?#|https?://(?:www\.)?github\.com/{repo}/issues/){self.n}(?!\d)',
                         body or '') is not None

    def linked_to(self, pr):
        """True when GitHub links open PR pr as closing this issue (tangentswarm #711). The
        issue's closing links are read again now, not taken from the read at the start of the
        launch (Codex on PR #724): a link taken off while the launch runs (the PR now does other
        work) refuses the reuse. A failed read raises: no answer is not "linked"."""
        try:
            pr = int(pr)
        except (TypeError, ValueError):
            return False
        self.linked_prs(self.node(self.n))  # refreshes self.linked
        return pr in self.linked

    def owns(self, pr, body):
        """True when the open PR pr (with body) of a candidate branch is this launch's own: its
        body closes the issue, or GitHub links it as closing the issue (tangentswarm #711: a
        closing line in a form closes() does not know, as GitHub's own link source)."""
        return self.closes(body) or self.linked_to(pr)  # the link is read fresh, only when needed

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
                remote = 'ours' if self.owns(pr, body) else 'other'
            else:
                remote = 'ours' if self.git('log', '-1', '--format=%s', tip, check=False) == self.start_message() \
                    else 'other'
            if remote == 'other':
                return 'other'
        local = self.git('rev-parse', '--verify', '--quiet', f'refs/heads/{branch}', check=False).strip()
        if local and local != tip and tip and self.elsewhere(branch):
            # tangentswarm #606: the local branch is checked out in a worktree made by hand,
            # so its tip is that tree's HEAD. The worktree step decides under the repo lock:
            # it takes a clean tree at or behind the PR head, else it parks the card
            return 'ours'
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

    def elsewhere(self, branch):
        """tangentswarm #606: the path of a worktree of the plain checkout, other than this
        launch's own ~/ver/<name>.<slug>, that has branch checked out; or None."""
        from . import worktrees
        own = os.path.realpath(str(self.worktree_path(branch)))
        out = self.git('worktree', 'list', '--porcelain', check=False)
        for e in worktrees.parse_entries(out):
            if e['branch'] == branch and e['path'] != own:
                return e['path']
        return None

    def pick_branch(self):
        """The first of <slug>, <slug>-<N>, <slug>-<N>-2 ... that is free or this issue's own.
        A branch of other work is never reused (Codex on PR #108: the -<N> name was taken
        without a check). A 'conflict' (this issue's own branch with local work origin does
        not have) refuses the launch: another name would start a second worker for the issue."""
        names = self.branch_names()
        b = names[0]
        protected = board.protected_anywhere()
        for name in names:
            if name in protected:  # tangentswarm #563: never a name that is protected on any repo
                continue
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
        if branch and branch in board.protected_branches(self.repo):
            # tangentswarm #563: the handoff refuses this head on this repo, so a worker on it
            # can never report done. A name that is protected only on another repo is fine here.
            raise CannotReuse(f"{self.repo}#{self.n} already has open PR #{pr} on {branch}, which is a protected "
                              f"branch of {self.repo}: no worker is started on it")
        o = self.owner(branch) if branch else 'other'
        if o == 'ours':
            self.note(f"{self.repo}#{self.n} already has open PR #{pr} on {branch}")
            self.pr = int(pr)
            return branch
        if o == 'conflict':
            raise self.conflict(branch)
        raise CannotReuse(f"{self.repo}#{self.n} already has open PR #{pr} on {branch or 'an unknown branch'}, "
                          "which this launcher cannot reuse: no second PR or worker is started")

    def builds_on(self):
        """(PR, branch) when the issue body says "Builds on #X" and #X is an open PR of this
        repo, else None (tangentswarm #164). Read right before the branch is made."""
        x = stacked.builds_on(self.spec, self.repo)
        if not x:
            return None

        def read(path):
            out = self.sh(['gh', 'api', path], check=False)
            try:
                return json.loads(out) if (out or '').strip() else None
            except ValueError:
                return None
        ref = stacked.parent_branch(read, self.repo, x)
        if not ref:
            self.note(f"the issue builds on #{x}, but it is not an open PR of {self.repo}: "
                      f"the PR targets {self.board.base_for(self.repo)}")
            return None
        self.note(f"builds on #{x}: branch and PR on {ref}")
        return x, ref

    def base(self):
        return self.on[1] if self.on else self.board.base_for(self.repo)

    def branch(self, branch):
        """Push one empty start commit on origin/<base>, unless the branch exists (pick_branch
        has checked that it is this issue's own). The base is the branch of the PR the issue
        builds on, if any (tangentswarm #164)."""
        if self.git('ls-remote', 'origin', f'refs/heads/{branch}', check=False):
            return self.note(f"branch {branch} exists")
        base = self.base()
        self.git('fetch', '-q', 'origin', base)
        sha = self.git('commit-tree', f'origin/{base}^{{tree}}', '-p', f'origin/{base}', '-m', self.start_message())
        self.git('push', '-q', 'origin', f'{sha}:refs/heads/{branch}')
        return self.note(f"pushed branch {branch} ({sha[:8]}: {self.start_message()})")

    def draft_pr(self, branch):
        pr, body = self.open_pr(branch)
        if pr:
            if not self.owns(pr, body):  # never another issue's PR, even if the branch changed hands
                raise RuntimeError(f"the open PR #{pr} of {branch} does not close {self.repo}#{self.n}")
            self.note(f"draft PR #{pr} exists")
            self.pr = int(pr)
            return pr
        body = f'Fixes #{self.n}\n\nWorker agent: {self.agent}' + (' (cloud)' if self.cloud else '')
        if self.on:
            body += '\n\n' + stacked.body_note(self.repo, self.on[0], self.on[1], branch)
        url = self.sh(['gh', 'pr', 'create', '-R', self.repo, '--draft', '--base', self.base(),
                       '--head', branch, '--title', self.title, '--body', body])
        m = re.search(r'/pull/(\d+)', url or '')
        if not m:
            raise RuntimeError(f"gh pr create gave no PR URL: {(url or '')[:200]}")
        self.pr = int(m.group(1))
        self.made_pr = True
        self.note(f"opened draft PR #{self.pr}")
        return self.pr

    def agent_label(self, pr):
        """Copy the issue's agent label to the PR (REST: `gh pr edit` fails on the Projects
        classic deprecation). Claude with no label gets none."""
        from . import workeragent
        labels = [workeragent.label_of(self.agent)] if self.labelled else []
        if self.cloud:  # tangentswarm #1030: a rework start of the PR reads it there
            labels.append(workeragent.CLOUD_LABEL)
        for label in labels:
            self.sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/issues/{pr}/labels', '-f', f'labels[]={label}'])
            self.note(f"label {label} on PR #{pr}")

    def agent_card(self, item, pr):
        """Copy the Agent field of the issue card to the PR card (tangentswarm #1030). A failed copy is
        a note: the field on the issue is the request."""
        if not self.agent_field:
            return
        try:
            self.note(f"PR #{pr}: " + runnerfield.copy_option(self.gql, self.board.id, item, workeragent.AGENT_FIELD,
                                                              self.agent_field))
        except Exception as e:
            self.note(f"PR #{pr}: {workeragent.AGENT_FIELD} not set ({type(e).__name__}: {str(e)[:120]})")

    def runner_name(self):
        return f'{self.agent}-cloud' if self.cloud else runnerfield.TMUX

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
        # tangentswarm #1017: the label of the item that this launch is for, read now. GitHub may not
        # show yet that the new PR closes the issue, so the mover's own check could refuse its card.
        tracking.check(self.gql, self.board, self.repo, self.n)
        board.move_card({}, item, col, lambda argv: self.sh(argv), n=n, b=self.board, repo=self.repo, kind=kind,
                        **({'sync': True} if self.board.tracking_only else {}))

    def cards(self, pr, branch=None):
        """The PR card on Project 6 in In Progress; the issue card Backlog -> Active. Then
        Runner (tmux) and Worker (the window) on both cards (tangentswarm #189)."""
        _, item, col = self.issue_item(pr)
        if not item:
            item, col = self.add_card(pr)
        if col != board.IN_PROGRESS:
            self.move(item, board.IN_PROGRESS, pr, 'pr')
        self.note(f"PR #{pr} card in In Progress")
        items = {pr: item}
        self.agent_card(item, pr)
        _, item, col = self.issue_item(self.n)
        if item and col == board.BACKLOG:
            self.move(item, board.ACTIVE, self.n, 'issue')
            self.note(f"issue #{self.n} card Backlog -> Active")
        elif not item:
            self.note(f"issue #{self.n} has no Project {self.board.number} card")
        if item:
            items[self.n] = item
        worker = runnerfield.tmux_worker(self.window(pr, branch)) if branch and not self.cloud else None
        self.note(runnerfield.set_for(self.gql, self.board.id, self.repo, list(items), self.runner_name(),
                                      worker, items=items))

    def add_card(self, pr):
        """(item id, column) of PR pr after it is added to the board. tangentswarm #315: GitHub's
        "Content already exists in this project" means the webhook (or a bot) added the card
        between the read and the add. That is success: the existing item is read again and the
        launch goes on, so it does not stop after the draft PR with its held record kept."""
        from . import harmless
        try:  # tangentswarm #220: the board's owner, never the repo's (tangentstorm/b4 is on a tangentcode board)
            out = self.sh(['gh', 'project', 'item-add', str(self.board.number), '--owner', self.board.owner,
                           '--url', f'https://github.com/{self.repo}/pull/{pr}', '--format', 'json'])
            return json.loads(out)['id'], None
        except Exception as e:
            if not harmless.is_(e, harmless.ALREADY_ON_BOARD):
                raise
        _, item, col = self.issue_item(pr)
        if not item:  # tangentswarm #544: GitHub has the card, but not in the PR's projectItems
            item, col = self.board_item(pr)
        if not item:  # it is on the board but its item is not found: a real error
            raise RuntimeError(f"PR #{pr}: {harmless.ALREADY_ON_BOARD}, but no item of Project "
                               f"{self.board.number} was found")
        self.note(f"PR #{pr}: {harmless.ALREADY_ON_BOARD} (item {item}, {col or 'no Status'})")
        return item, col

    def window(self, pr, branch):
        from . import worktrees
        return f"{board.window_code(self.repo)}-{pr}-{worktrees.branch_slug(branch)}"

    def worktree_path(self, branch):
        from . import registry, worktrees
        return Path(self.agent_root or registry.agent_root()) / f"{self.name}.{worktrees.branch_slug(branch)}"

    def brief(self, pr, branch):
        if self.brief_file:  # tangentswarm #250: the idle sweep starts the worker with its own brief
            return self.given_brief(pr, branch)
        return self.launch_brief(pr, branch)

    def given_brief(self, pr, branch):
        """tangentswarm #818: the given brief, only when it is an absolute path to an existing
        file. A path that is not there: the PR's launch brief. Message text (methodology #414:
        Michal's answer was given as the brief): it goes into a restart brief file that also
        names the launch brief, and the brief line points to that file. Never types the text."""
        from . import launches
        given = self.brief_file
        ok = launches.brief_file(given)
        if ok:
            self.note(f"brief {ok} (given)")
            return Path(ok)
        text = str(given)
        shown = text if len(text) <= 120 else text[:117] + '...'
        launch = self.launch_brief(pr, branch)
        if looks_like_path(text):
            self.note(f"the given brief {shown!r} is not an existing file: the launch brief {launch} is used")
            return launch
        path = restart_brief_path(self.repo, pr, base=self.briefs)
        write_atomic(path, restart_brief_text(self.repo, pr, text, launch))
        self.note(f"the given brief is text, not a file ({shown!r}): it was written to {path}, "
                  f"which names the launch brief {launch}")
        return path

    def launch_brief(self, pr, branch):
        path = (self.briefs or brief_dir()) / f"{self.window(pr, branch)}.md"
        if path.exists():
            self.note(f"brief {path} exists")
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(brief_text(self.repo, self.n, self.title, branch, pr, self.worktree_path(branch),
                                   spec=self.spec, b=self.board, on=self.on))
        self.note(f"wrote brief {path}")
        return path

    def worktree(self, branch):
        if self._worktree:
            return Path(self._worktree(self.name, branch))
        from . import worktrees
        self.plain()  # tangentswarm #535: a missing plain checkout is cloned first
        # tangentswarm #606: a clean worktree made by hand on the branch, at or behind the PR
        # head, is the worker's worktree; any other one raises CheckedOutElsewhere (a park)
        out = worktrees.ensure_worktree(self.name, branch, adopt=True)
        path = Path(out['path'] if isinstance(out, dict) else out)
        if isinstance(out, dict) and out.get('source') == 'adopted':
            self.note(f"worktree {out.get('moved_from')} was made by hand on {branch}; it is clean and at the "
                      f"PR head: it was moved to {path}, and the worker uses it")
        # tangentswarm #538: the launch starts a worker in this tree, so it is a worker tree
        # from now on, also when the tree was there already (owner() found it ours: a run
        # again of a held launch, or a tree from before the marker). Safe to run again.
        board.mark_tree(path)
        return path

    def start_cloud(self, pr, branch, path):
        """tangentswarm #1030: the start of a cloud worker, in place of start(). A worker of the PR that
        is there already gets a given brief as a follow-up (rework goes back to the same thread)."""
        from . import cloudworkers, workerprocs
        wt = self.worktree_path(branch)
        why = (self._refuse or workerprocs.refuse_second_claude)(str(wt)) if self.wt_branch(wt) is not None else None
        if why:  # never a cloud worker beside a local one on the same branch
            return self.note(f"no cloud start: {why}")
        issue = None if self.kind == PR else self.n
        comments = ''
        if issue:
            try:
                comments = self.sh(['gh', 'issue', 'view', str(issue), '--repo', self.repo, '--comments'])
            except Exception as e:  # the brief has the issue text; the worker can read the rest
                self.note(f"the issue comments were not read for the brief ({type(e).__name__})")
        text = cloudworkers.brief(self.repo, self.n, pr, branch, Path(path).read_text(), self.agent, comments)
        rec = cloudworkers.start(self.repo, pr, branch, issue, self.agent,
                                 self.board.cloud_env_for(self.repo, self.agent), text, host=self._cloud_host)
        if rec.get('already'):
            if not self.brief_file:
                return self.note(f"PR #{pr} has a {rec['agent']} cloud worker already ({rec['status']}): no start")
            ok, said = cloudworkers.tell(self.repo, pr, Path(path).read_text(), host=self._cloud_host)
            if not ok:
                raise RuntimeError(said)
            return self.note(said)
        thread = rec.get('thread')
        if thread:
            self.note(runnerfield.set_for(self.gql, self.board.id, self.repo, [pr], self.runner_name(),
                                          rec.get('url') or thread))
        return self.note(f"started a {self.agent.capitalize()} cloud worker on {branch} ("
                         + (f"thread {thread}" if thread else 'its thread id is not known yet') + ")")

    def start(self, pr, branch, wt, path):
        window = self.window(pr, branch)
        from . import cloudworkers, workerprocs
        why = cloudworkers.release_for_local(self.repo, pr)  # tangentswarm #1030: the `cloud` label was taken off
        if why:
            return self.note(f"no start: {why}")
        if self.resend_brief(pr, path):  # tangentswarm #549: the worker runs and has no brief
            return
        why = (self._refuse or workerprocs.refuse_second_claude)(str(wt))
        if why:
            # tangentswarm #585: the Claude that runs there may sit on the trust prompt with no
            # record (minbot #7). It has no brief: the record is made now, and the brief follows.
            if self.adopt_trust_stuck(pr, window, wt) and self.resend_brief(pr, path):
                return
            return self.note(f"no start: {why}")
        out = (self._start or start_claude)(window, wt, path, agent=self.agent)
        window = out.get('window') or window  # tangentswarm #404: the worktree's own window
        if out.get('trust_warning'):
            self.note(f"trust: {str(out['trust_warning'])[:200]}")
        if out.get('already'):
            return self.note(f"{window} already runs {out['already']} in {out.get('pane')}: no start")
        ran = (self._running or running_agent)(out.get('pane'))
        if ran != self.agent:  # Codex on PR #240: a typed launch line is not a running worker
            raise RuntimeError(f"no {self.agent} runs in {out.get('pane') or window} after the start "
                               f"(it runs {ran or 'nothing'})"
                               + (f"; brief: {out['brief_error'][:200]}" if out.get('brief_error') else ''))
        workeragent.log_start(pr, self.repo, self.agent, source='tslaunch')  # the worker runs from now
        startgate.started(self.start_key())  # tangentswarm #955: it counts until the load shows it
        line = f"started {self.agent.capitalize()} in {window} ({out.get('pane')}, scope {out.get('unit')})"
        if out.get('brief_error'):
            # tangentswarm #549: kept, so the run again of this launch (incomplete, the idle
            # sweep) sends the brief line to this agent and does not stop at "already runs"
            note_brief_pending(self.repo, pr, window, out.get('pane'), out.get('unit'), self.agent,
                               path=self.pending_path)
            self.trust_told(pr, out.get('pane'), out['brief_error'])
            raise RuntimeError(f"{line}, but the brief line was not sent: {out['brief_error'][:200]}")
        return self.note(line + "; brief line sent")

    def adopt_trust_stuck(self, pr, window, wt):
        """tangentswarm #585: True when the worker that runs in wt shows the trust prompt now and
        its record (a worker with no brief) was written, so resend_brief answers the prompt and
        sends the brief line. A record that is there already is not replaced."""
        if brief_pending(self.repo, pr, path=self.pending_path):
            return False  # resend_brief read it just before: its worker is gone, a normal start
        rec = (self._stuck or trust_stuck)(window, wt, self.agent)
        if not rec:
            return False
        note_brief_pending(self.repo, pr, rec['window'], rec['pane'], rec['unit'], self.agent,
                           path=self.pending_path)
        self.note(f"the {self.agent.capitalize()} in {rec['window']} ({rec['pane']}) is on the trust prompt "
                  "and has no brief: the swarm answers it and sends the brief line")
        return True

    def trust_told(self, pr, pane, why):
        """tangentswarm #585: a brief that was not sent because of a trust prompt that the swarm
        did not answer goes to the board's coordinator bot through its needs-input hook. Any
        other reason: nothing. Never raises; the result is a note."""
        from . import launches, swarm_parking as sp
        if not sp.trust_blocked(why):
            return None
        try:
            told = (self._trust_tell or launches.trust_needs_input)(self.repo, pr, pane, why)
        except Exception as e:
            told = f"{type(e).__name__}: {str(e)[:200]}"
        self.note(f"trust prompt of PR #{pr} ({pane}): " + ("the coordinator bot was told (needs-input)"
                  if told is True else f"needs-input not sent: {str(told)[:200]}"))
        return told

    def resend_brief(self, pr, path):
        """tangentswarm #549: True when the PR's worker runs with no brief (a start gave up on
        the brief line) and the brief line is now sent to it. Raises when it is still not
        sent: the record stays and the launch is run again. False (the normal start goes on)
        with no record, or when that agent is gone: its record is dropped."""
        rec = brief_pending(self.repo, pr, path=self.pending_path)
        if not rec:
            return False
        pane, agent = rec.get('pane'), rec.get('agent') or self.agent
        ran = (self._pending_agent or pending_agent)(rec)  # read now, right before the send
        if not pane or ran != agent or agent != self.agent:
            drop_brief_pending(self.repo, pr, pane=pane, path=self.pending_path)
            self.note(f"the {agent} that had no brief is gone from {pane or 'its pane'}"
                      f" (it runs {ran or 'nothing'}): a normal start")
            return False
        try:
            (self._send or send_first_brief)(agent, pane, rec.get('unit'), path)
        except Exception as e:
            self.trust_told(pr, pane, str(e))
            raise RuntimeError(f"{agent.capitalize()} runs in {rec.get('window')} ({pane}), but the brief line "
                               f"was not sent again: {str(e)[:200]}") from e
        drop_brief_pending(self.repo, pr, pane=pane, path=self.pending_path)  # only after the send
        self.note(f"brief line sent to the running {agent.capitalize()} in {rec.get('window')} ({pane}): "
                  "an earlier start did not send it")
        return True

    def pick_agent(self, node):
        """The worker agent of the issue (raises workeragent.UnsupportedAgent: nothing is made)."""
        from . import workeragent
        labels = [x.get('name') for x in ((node.get('labels') or {}).get('nodes') or [])]
        self.agent_field = self.read_agent_field(node)
        self.agent, self.cloud = workeragent.route(labels, self.agent_field)
        # a label that the field overrules is not copied to the PR
        self.labelled = workeragent.label_of(self.agent) in {(x or '').strip().lower() for x in labels}
        if self.cloud:
            why = workeragent.not_set_up(self.agent, True, self.board, self.repo)
            if why:
                raise workeragent.NotSetUp(why)
        else:
            (self._check_agent or workeragent.refuse)(self.agent)
        self.note(f"worker agent {self.agent}{' (cloud)' if self.cloud else ''}")

    def read_agent_field(self, node):
        """The Agent field of the node's card on this board, or None (tangentswarm #1030)."""
        for it in (node.get('projectItems') or {}).get('nodes') or []:
            if ((it.get('project') or {}).get('id')) == self.board.id:
                return (it.get('agent') or {}).get('name')
        from . import boards
        if not boards.cross_owner(self.board, self.repo):
            return None
        item, _ = self.board_item(self.n)
        d = self.gql(AGENT_Q, id=item) if item else None
        return (((d or {}).get('node') or {}).get('agent') or {}).get('name')

    # -- the run ----------------------------------------------------------------------------
    def run(self):
        """Launch the issue. Returns the notes; raises Deferred (nothing made; a launch that
        retry_held queued goes back to the held queue, tangentswarm #920, and a launch keyed by
        a PR is kept there from its first deferral, tangentswarm #942) or the failed
        step's error (the steps before it stay, and a run again goes on from there)."""
        from . import alerts
        if self.pr_repo != self.repo:  # no read needed: refused before anything is made
            raise CrossRepo(cross_repo_why(self.repo, self.n, self.pr_repo))
        with alerts.once_lock(f"tslaunch:{self.repo}#{self.n}"):  # never two launches of one issue at once
            try:
                self.launch()
            except Deferred as e:
                # tangentswarm #920: retry_held took its record off the held queue. #942: a launch
                # keyed by a PR has no Backlog issue, so no pull would launch it again
                if self.held_at or self.kind == PR:
                    self.keep(e)
                    self.mark_held(e)
                    self.note(f"{self.repo}#{self.n} is {'back' if self.held_at else 'kept'} in the held queue ({e})")
                raise
            except (AtCap, Parked, blockers.Blocked, covered.Covered):
                raise
            except Exception as e:
                if rate_limited(e):  # tangentswarm #409: kept, and run again after the reset
                    self.rate_held(e)
                raise
        return self.notes

    def launch(self):
        """The body of run(), under the issue's launch lock."""
        node = self.node(self.n)
        self.spec = node.get('body') or ''
        self.pick = pick_fields(node)
        state, _, _ = self.issue_item(self.n, node)
        if state and state != 'OPEN':
            self.note(f"{self.repo}#{self.n} is {state.lower()}: no launch")
            drop_held(self.repo, self.n)  # a held launch of a closed issue never starts
            for pr in unmark_issue(self.repo, self.n):  # #388: nor does its held PR
                self.note(f"PR #{pr}: held mark taken off ({self.repo}#{self.n} is {state.lower()})")
            return
        self.same_repo(node)
        try:  # tangentswarm #189: a fresh read right before anything is made
            tracking.check(self.gql, self.board, self.repo, self.n)  # tangentswarm #1017: only with the `swarm` label
            umbrella.check(self.repo, self.n, node)  # tangentswarm #982: a plan never gets a worker
            blockers.check(self.repo, self.n, **({'allow': self.allow} if self.allow else {}))
        except blockers.Blocked:
            drop_held(self.repo, self.n)  # the pull picks it again once its blockers close (a plan: never)
            raise
        try:  # tangentswarm #517: a fresh read of the open PRs right before anything is made
            covered.check(self.repo, self.n, own_ok=self.own_pr_ok(node))
        except covered.Covered:
            drop_held(self.repo, self.n)  # #651: its card is in Needs Input; the answer releases it
            raise
        try:
            self.pick_agent(node)
        except workeragent.NotSetUp:
            drop_held(self.repo, self.n)  # tangentswarm #1030: the pull picks it once its route is set up
            raise
        if self.cloud:  # tangentswarm #1030: it uses nothing of this host: no admission, cap or load gate
            self.make(node)
            drop_held(self.repo, self.n)
            return
        ok, why = (self._admit or admit)()
        if not ok:
            raise Deferred(f"memory or CPU admission holds the start ({why}); "
                           f"{self.repo}#{self.n} "
                           + ("goes back to the held queue" if self.held_at else "stays in Backlog"))
        # tangentswarm #285: the cap check and the start under one lock, so two launches
        # (or a launch and a resume) cannot both see a free slot and both start
        with (self._slot or p6cap.slot)() as got:
            try:
                full = self.gate() if got else "another worker start holds the cap lock"
                if full:
                    self.held(full)
                self.make(node)
            finally:  # tangentswarm #955: the claim of gate(), when no worker started
                startgate.release(self.start_key())
        drop_held(self.repo, self.n)  # it ran: an older held record of it must not start it again

    def rate_held(self, err):
        """tangentswarm #409: a rate limit stopped the launch. Keep it in the held queue with the
        reset time as its not_before (the fail count stays: a rate limit is not a fail), and mark
        a PR this run opened as held, so no unpark wakes a session that does not exist. Raises
        RateHeld."""
        import time
        now = time.time()
        nb = rate_reset(err, now)
        text = f"{type(err).__name__}: {str(err)[:160]}"
        why = f"rate limited{f' after PR #{self.pr}' if self.pr else ''}: {text}"
        self.keep(why, not_before=nb)
        if self.pr and self.made_pr:  # the PR has no session yet: sanity and unpark read this record
            branch, wt = self.made_branch, self.made_wt
            mark_held_pr(self.repo, self.pr, self.n, why, branch=branch,
                         window=self.window(self.pr, branch) if branch else None,
                         worktree=str(wt) if wt else None)
        self.note(f"rate limited ({text}); {self.repo}#{self.n} is kept in the held queue and launched "
                  f"again after {gqlmeter.when(nb)}")
        raise RateHeld(f"a GitHub rate limit stopped the launch ({text}); {self.repo}#{self.n} is kept "
                       f"and launched again after {gqlmeter.when(nb)}") from err

    def gate(self):
        """Why the worker must not start now, or None (tangentswarm #317): an injected cap only
        adds a hold; the gate (cap, memory, load: p6cap.full) always runs, so no caller (the force
        launcher too) bypasses it. Call it under the cap lock."""
        return (self._cap and self._cap()) or p6cap.full(claim=self.start_key())

    def start_key(self):
        """tangentswarm #955: the startgate key of this launch, the same as its spool request's."""
        return startgate.key(self.repo, self.n)

    def keep(self, why, **kw):
        """Write this launch's held record: the one place that does it (the cap hold, the rate
        hold, the launch incomplete, a deferred retry), so every field of the launch is kept the
        same way. by is kept too (tangentswarm #420, Codex on PR #433): a held pull launch that
        fails later must still tell MethBot. kw: fails, not_before."""
        kw.setdefault('fails', self.fails)
        if self.by:
            kw['by'] = self.by
        if self.allow:
            kw['allow'] = self.allow  # tangentswarm #465: his override, only for those blockers
        if self.kind:
            kw['kind'] = self.kind  # tangentswarm #474: a held PR launch starts on the PR again
        if self.cloud:
            kw['cloud'] = True  # tangentswarm #1030: it waits for no slot
        (self._hold or hold)(self.repo, self.n, self.title, after=self.after, pr_repo=self.pr_repo
                             if self.pr_repo != self.repo else None, brief=self.brief_file, why=why,
                             at=self.held_at, pick=self.pick, **kw)

    def held(self, why):
        """Keep this launch in the held queue and raise AtCap: no worker is started."""
        self.keep(why)
        self.mark_held(why)
        raise AtCap(f"the worker cap holds the start ({why}); {self.repo}#{self.n} is queued and "
                    "starts when a slot is free")

    def mark_held(self, why):
        """tangentswarm #388: the PR made before a hold is In Progress with no worker. Record it
        as held (the record first: sanity and unpark read it), then put the label and one
        comment on the PR. A failed label or comment is a note: the hold still goes on. A hold
        before make() in a run again only updates the reason of a PR held before."""
        if not self.made:
            reheld(self.repo, self.n, why)
            return
        pr, branch, wt = self.made
        new = mark_held_pr(self.repo, pr, self.n, why, branch=branch, window=self.window(pr, branch),
                           worktree=str(wt))
        if not new:
            return self.note(f"PR #{pr}: held again ({why})")
        try:
            self.sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/issues/{pr}/labels', '-f', f'labels[]={HELD_LABEL}'])
            self.note(f"label {HELD_LABEL} on PR #{pr}")
        except Exception as e:
            self.note(f"PR #{pr}: label {HELD_LABEL} not set ({type(e).__name__}: {str(e)[:160]})")
        try:
            self.sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/issues/{pr}/comments', '-f',
                     f'body={held_comment(self.repo, self.n, why, self.window(pr, branch), wt)}'])
            self.note(f"PR #{pr}: held comment posted")
        except Exception as e:
            self.note(f"PR #{pr}: held comment not posted ({type(e).__name__}: {str(e)[:160]})")

    def unmark_held(self, pr):
        """The worker runs: take the held mark off PR pr (#388). The record goes first, then
        the label; a failed label removal is a note (the worker runs, sanity sees it live)."""
        label = held_label(held(held_prs_file()).get(_held_key(self.repo, pr)) or {})
        if not unmark_held_pr(self.repo, pr):
            return
        try:
            self.sh(['gh', 'api', '-X', 'DELETE', f'repos/{self.repo}/issues/{pr}/labels/{label}'])
            self.note(f"label {label} taken off PR #{pr}")
        except Exception as e:
            self.note(f"PR #{pr}: label {label} not taken off ({type(e).__name__}: {str(e)[:160]})")

    def on_hold(self, pr):
        """Why PR pr is held on purpose, or None (Codex on PR #379): its card is in a hold column
        or it has a hold label (sweep.HOLD_COLS, sweep.HOLD_LABELS: the idle sweep's own test).
        Read now: a person may have set the hold after the launch was queued or kept."""
        from .sweep import HOLD_COLS, HOLD_LABELS
        if tracking.read_alone(self.gql, self.board, self.repo, self.n):  # tangentswarm #1017: opted out meanwhile
            return f"{self.repo}#{self.n} has no `{tracking.LABEL}` label on a tracking-only board"
        node = self.node(pr)
        # Codex on PR #480 (class 1): a PR closed or merged during the worktree or card steps
        # gets no worker; this is the read right before each step and the start
        state = node.get('state')
        if state != 'OPEN':
            return f"it is {(state or 'gone').lower()}"
        moved = self.head_moved(node)
        if moved:
            return moved
        _, _, col = self.issue_item(pr, node)
        if col in HOLD_COLS:
            return f"its card is in {col}"
        labels = {(x.get('name') or '').lower() for x in ((node.get('labels') or {}).get('nodes') or [])}
        hit = sorted(labels & HOLD_LABELS)
        return f"it has the label {', '.join(hit)}" if hit else None

    def head_moved(self, node):
        """Why the PR node's head branch is no longer the one this launch works on, or None."""
        return None

    def stop_if_held(self, pr, step):
        """True (and one note) when PR pr is held on purpose: the launch stops before step, and
        it is not a fail (no held record, no retry). A held-first-start mark of the PR (#388:
        "it waits for its start") comes off too: no start is waiting any more."""
        why = self.on_hold(pr)
        if why:
            self.note(f"PR #{pr} is held on purpose ({why}): no {step}, no worker start")
            self.unmark_held(pr)
        return bool(why)

    def make(self, node):
        self.pr = None
        self.made_pr = False
        try:  # Codex on PR #1034: the admission and the wait for the slot took time: read it again
            tracking.check(self.gql, self.board, self.repo, self.n)
        except tracking.TrackingOnly:
            drop_held(self.repo, self.n)
            raise
        branch = self.existing_branch(node) or self.pick_branch()
        # Codex on PR #379: a run again of an open PR (a launch incomplete, a cap hold, the idle
        # sweep) must not undo a hold that a person set meanwhile: check before each step that
        # acts on the PR (the worktree, the card move, the start), with the hold read again
        if self.pr and self.stop_if_held(self.pr, 'worktree'):
            return
        self.on = self.builds_on()
        self.branch(branch)
        self.made_branch = branch
        try:
            # tangentswarm #372: the worktree before the draft PR. A worktree that cannot be
            # made then leaves no PR in In Progress with no worker: only the pushed branch,
            # which a run again reuses (owner: its tip is the start commit)
            wt = None if self.cloud else self.worktree(branch)  # tangentswarm #1030: a cloud worker has its own clone
            self.made_wt = wt
            if wt:
                self.note(f"worktree {wt}")
            pr = self.draft_pr(branch)
            if not self.made_pr and self.stop_if_held(pr, 'card move'):
                return
            self.agent_label(pr)
            self.fast_track(pr)
            self.cards(pr, branch)
            path = self.brief(pr, branch)
            if self.cloud:
                if not self.stop_if_held(pr, 'start'):
                    self.start_cloud(pr, branch, path)
                    self.unmark_held(pr)
                return
            self.made = (pr, branch, wt)
            # Codex on PR #336: the steps above take seconds (git, GitHub, cards, the worktree), and
            # memory or load can go tight meanwhile. Read the gate again right before the start. A
            # hold keeps the launch in the held queue; its run again reuses the branch, PR and
            # worktree made here and goes on to the start.
            why = self.gate()
            if why:
                self.held(why)
            if self.stop_if_held(pr, 'start'):
                return
            self.start(pr, branch, wt, path)  # it returns only when a worker runs (started or there already)
            self.unmark_held(pr)
        except (AtCap, Deferred):
            raise
        except CheckedOutElsewhere as e:  # tangentswarm #606: one park, never a retry
            self.park_elsewhere(e)
        except Exception as e:
            if self.pr and not rate_limited(e):  # #409: a rate limit is not a fail (run() keeps it)
                self.incomplete(e)
            raise

    def park_elsewhere(self, err):
        """tangentswarm #606: the branch is checked out in a worktree made by hand that the worker
        cannot use (dirty, ahead of the PR head, a live process in it). A retry every few minutes
        changes nothing, so: the card (the PR's, else the issue's) goes to Needs Input with a
        one-line comment that names the path, then one MethBot exception (key
        launch:<repo>#<n>), and the launch raises Parked. A failed card move or comment raises
        the error itself: nothing is recorded as parked, and the normal fail path runs."""
        path, why = err.path or '?', err.reason or 'it is checked out there'
        n, kind = (int(self.pr), 'pr') if self.pr else (self.n, 'issue')
        _, item, col = self.issue_item(n)
        if not item:
            e = RuntimeError(f"{err}; #{n} has no Project {self.board.number} card to park in {board.NEEDS_INPUT}")
            if self.pr:
                self.incomplete(e)
            raise e from err
        from .stophook import QUESTION_MARK
        line = (f"The swarm cannot start a worker: branch `{err.branch}` is checked out by hand at "
                f"`{path}` ({why}). Clean it up or remove that worktree, then move this card back.")
        if col != board.NEEDS_INPUT:
            try:  # the comment first: the Needs Input router reads it as the card's question
                self.sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/issues/{n}/comments', '-f',
                         f'body={QUESTION_MARK}\n{line}'])
                self.move(item, board.NEEDS_INPUT, n, kind)
            except Exception as e:  # not parked: the launch is kept for a run again (#372)
                if self.pr and not rate_limited(e):
                    self.incomplete(e)
                raise
            self.note(f"#{n} card in {board.NEEDS_INPUT}: {line}")
        else:
            self.note(f"#{n} card is in {board.NEEDS_INPUT} already: no second comment")
        drop_held(self.repo, self.n)  # parked: no held run again
        reason = (f"{self.repo}#{self.n}: no worker start. The branch {err.branch} is checked out by hand at "
                  f"{path}, and the worker cannot use it: {why}. #{n} is parked in {board.NEEDS_INPUT}.")
        x = {'repo': self.repo, 'pr': n, 'key': f"launch:{self.repo}#{self.n}", 'reason': reason,
             'head': fingerprint(f"{path}\n{why}")}
        try:
            sent = tell_kept(x, tell=self._park_tell)
        except Exception as e:  # the park is done; tell_kept keeps it for retry_pending
            sent = f"{type(e).__name__}: {str(e)[:160]}"
        self.note(f"owner bot exception launch:{self.repo}#{self.n}: {sent}")
        raise Parked(reason) from err

    def incomplete(self, err):
        """tangentswarm #372: a step failed after the issue has its open PR (self.pr). Keep the
        launch in the held queue with its fail count and a wait, so retry_held launches it again
        and the PR does not stay in In Progress with no worker. After INCOMPLETE_TRIES fails it
        is not kept: the idle sweep finds the PR later."""
        fails = self.fails + 1
        text = f"{type(err).__name__}: {str(err)[:160]}"
        if fails >= INCOMPLETE_TRIES:
            return self.note(f"launch incomplete: PR #{self.pr} has no worker after {fails} fails ({text}); "
                             "not kept again: the idle sweep picks the PR up")
        import time
        self.keep(f"launch incomplete: PR #{self.pr}: {text}", fails=fails,
                  not_before=time.time() + INCOMPLETE_WAIT)
        return self.note(f"launch incomplete: PR #{self.pr} has no worker ({text}); kept in the held queue, "
                         f"fail {fails} of {INCOMPLETE_TRIES}: it is launched again after {INCOMPLETE_WAIT} s")


class TSPRLauncher(TSLauncher):
    """tangentswarm #474 (methodology #350): start a worker on open PR repo#n, keyed by the PR.
    The PR closes no issue in its repo (it was opened by hand, or it names its issue in another
    repo), so there is no issue to launch: the worker starts on the PR's own head branch, with
    the given brief (it says what to fix). Nothing new is made on GitHub: no branch, no PR, no
    card move, no label. The same gates as an issue launch hold the start: admission, the
    worker cap (a held launch keeps kind PR), a hold column or label on the PR, and a live
    Claude in the worktree. Each is read right before the start."""

    kind = PR

    def __init__(self, repo, n, title, brief=None, **kw):
        if not brief:
            raise ValueError(f"a launch of PR {repo}#{n} needs a brief: the PR has no issue to read the spec from")
        super().__init__(repo, n, title or f"PR #{n}", brief=brief, **kw)

    def owns(self, pr, body):
        return int(pr) == self.n  # the branch's open PR is this PR, not another one

    def launch_brief(self, pr, branch):
        """tangentswarm #818 (Codex on PR #819): the PR's own launch brief when there is one (the
        brief of its first start, maybe on another branch name), else a PR brief. Never the issue
        brief: that would take the PR number for an issue and point at a spec that is not there."""
        base = self.briefs or brief_dir()
        own = Path(base) / f"{self.window(pr, branch)}.md"
        found = [own] if own.is_file() else sorted(
            p for p in Path(base).glob(f"{board.window_code(self.repo)}-{int(pr)}-*.md") if p.is_file())
        if found:
            self.note(f"brief {found[0]} exists")
            return found[0]
        path = pr_brief_path(self.repo, pr, base=base)
        write_atomic(path, pr_brief_text(self.repo, pr, branch, self.worktree_path(branch), b=self.board))
        self.note(f"wrote PR brief {path}")
        return path

    def head_moved(self, node):
        branch = self.on_branch
        now = node.get('headRefName')
        return f"its head branch is {now or 'gone'} now, not {branch}" if now != branch else None

    def launch(self):
        """The body of run(), under the PR's launch lock: read the PR now, then start."""
        node = self.node(self.n)
        self.pick = pick_fields(node)
        state = node.get('state')
        if state != 'OPEN':
            self.note(f"PR {self.repo}#{self.n} is {(state or 'gone').lower()}: no worker start")
            drop_held(self.repo, self.n)
            return
        branch = node.get('headRefName')
        if not branch:
            raise RuntimeError(f"{self.repo}#{self.n} is not an open PR with a head branch: no worker start")
        try:
            tracking.check(self.gql, self.board, self.repo, self.n)  # tangentswarm #1017
        except blockers.Blocked:
            drop_held(self.repo, self.n)
            raise
        self.pick_agent(node)
        if self.cloud:  # tangentswarm #1030: as in TSLauncher.launch
            self.make_on(branch)
            drop_held(self.repo, self.n)
            return
        ok, why = (self._admit or admit)()
        if not ok:
            raise Deferred(f"memory or CPU admission holds the start ({why}); PR {self.repo}#{self.n} "
                           "stays in In Progress, and its start waits in the held queue")
        with (self._slot or p6cap.slot)() as got:
            try:
                full = self.gate() if got else "another worker start holds the cap lock"
                if full:
                    self.held(full)
                self.make_on(branch)
            finally:  # tangentswarm #955: the claim of gate(), when no worker started
                startgate.release(self.start_key())
        drop_held(self.repo, self.n)

    def make_on(self, branch):
        self.pr, self.made_pr = self.n, False
        self.on_branch = branch
        o = self.owner(branch)
        if o == 'conflict':
            raise self.conflict(branch)
        if o != 'ours':
            raise RuntimeError(f"the branch {branch} of {self.repo}#{self.n} is not this PR's head on origin "
                               "(the PR's branch changed hands or is gone): no worker start")
        if self.stop_if_held(self.n, 'worktree'):
            return
        try:
            if self.cloud:
                self.made_branch = branch
                self.runner(branch)
                self.start_cloud(self.n, branch, self.brief(self.n, branch))
                self.unmark_held(self.n)
                return
            wt = self.worktree(branch)
            self.made_branch, self.made_wt = branch, wt
            self.note(f"worktree {wt}")
            why = self.gate()  # read again right before the start (Codex on PR #336)
            if why:
                self.held(why)
            if self.stop_if_held(self.n, 'start'):
                return
            self.runner(branch)
            # tangentswarm #818: the given brief is checked; message text is never typed as its path
            self.start(self.n, branch, wt, self.brief(self.n, branch))
            self.unmark_held(self.n)
        except (AtCap, Deferred):
            raise
        except CheckedOutElsewhere as e:  # tangentswarm #606: one park, never a retry
            self.park_elsewhere(e)
        except Exception as e:
            if not rate_limited(e):
                self.incomplete(e)
            raise

    def runner(self, branch):
        """Runner and Worker on the PR card (tangentswarm #189); the card is not moved."""
        _, item, _ = self.issue_item(self.n)
        if not item:
            return self.note(f"PR #{self.n} has no Project {self.board.number} card")
        worker = None if self.cloud else runnerfield.tmux_worker(self.window(self.n, branch))
        self.note(runnerfield.set_for(self.gql, self.board.id, self.repo, [self.n], self.runner_name(), worker,
                                      items={self.n: item}))


# tangentswarm #465: by of a launch that blocked.resume_worker asks for after a lift. A failed
# or deferred one is one swarmbot exception, so it is never silent. After a removal of the label
# by hand, allow names the blockers he overrode (Codex on PR #468: only those; the launch-time
# check still holds it for any other open blocker, a new one too).
UNBLOCKED = 'unblocked'


def queue(repo, n, title, after=None, submit=None, pr_repo=None, brief=None, held_at=None, fails=0, by=None,
          allow=None, kind=None, cloud=False):
    """Queue one launch for the swarm-promoted daemon (spool op 'tslaunch'). after: the
    {repo, pr, head} of the merge whose pull asked for it. pr_repo: the repo the PR is asked
    for (default: the issue's; another one is refused). brief: the brief file the worker
    starts with, in place of the launch brief (the idle sweep, tangentswarm #250). by: 'pull'
    when the Backlog pull asked for it (tangentswarm #420: a failed one then tells MethBot even
    with no merge). kind PR (tangentswarm #474): n is an open PR with no closing issue, and its
    worker starts on the PR's own branch (TSPRLauncher); brief is then required. cloud: the card
    asks for a worker that is not on this host (tangentswarm #1030), so the request counts as no
    start here (startgate, cloud_flying); the launch reads the card again. Returns the request id."""
    from . import spool
    if kind == PR and not brief:
        raise ValueError(f"a launch of PR {repo}#{n} needs a brief: the PR has no issue to read the spec from")
    extra = {'pr_repo': pr_repo} if pr_repo else {}
    if kind:
        extra['kind'] = kind
    if brief:
        extra['brief'] = str(brief)
    if held_at:
        extra['held_at'] = held_at
    if fails:
        extra['fails'] = int(fails)  # tangentswarm #372: the fails of a launch incomplete
    if by:
        extra['by'] = by
    if allow:
        extra['allow'] = sorted(set(allow))
    if cloud:
        extra['cloud'] = True
    res = (submit or spool.submit)('tslaunch', str(Path.home()), repo=repo, issue=int(n), title=title or '',
                                   after=after or {}, **extra)
    return res.get('queued')


def queue_pr(repo, pr, title, brief, by=None, submit=None):
    """tangentswarm #474: queue the start of a worker on open PR repo#pr, keyed by the PR (it
    closes no issue in its repo). In spooled() and in_flight() it is (repo, pr): issue and PR
    numbers of one repo never collide."""
    return queue(repo, pr, title, brief=brief, by=by, submit=submit, kind=PR)


def spooled(spool_dir=None):
    """{(repo, issue)} of the tslaunch requests in the spool (waiting or running). For a launch
    keyed by a PR (kind PR), issue is the PR number."""
    from . import spool
    return {(d.get('repo'), int(d.get('issue') or 0)) for d in spool.in_flight(ops=('tslaunch',), spool=spool_dir)}


def in_flight(spool_dir=None, held_path=None):
    """{(repo, issue)} of the queued or running tslaunch requests, and of the launches the
    worker cap holds (tangentswarm #285: each one waits for a slot)."""
    return spooled(spool_dir) | {(r['repo'], int(r['issue'])) for r in held(held_path).values()}


def cloud_flying(spool_dir=None, held_path=None):
    """{(repo, issue)} of the launches in flight that take no worker slot (tangentswarm #1030)."""
    from . import spool
    recs = [d for d in spool.in_flight(ops=('tslaunch',), spool=spool_dir)] + list(held(held_path).values())
    return {(d.get('repo'), int(d.get('issue') or 0)) for d in recs if d.get('cloud')}


# -- the held queue: launches the worker cap held (tangentswarm #285) ------------------------

def held_file():
    return state_file('held.json')


def _held_key(repo, n):
    return f"{repo}#{int(n)}"  # qualified by repo: issue numbers repeat across the Project 6 repos


def _held_rw(path, fn, read=None):
    """Run fn on the held queue under its lock, then write it atomically. Returns fn's answer.
    read: a strict reader of the file (failed_records): it raises on a broken file, and then
    nothing is written over it."""
    import fcntl
    import os
    path = Path(path or held_file())
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            if read:
                d = read(path)
            else:
                try:
                    d = json.loads(path.read_text())
                except (OSError, ValueError):
                    d = {}
            out = fn(d)
            tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(d, sort_keys=True))
            os.replace(tmp, path)
            return out
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def held(path=None):
    """{key: record} of the held launches."""
    try:
        d = json.loads(Path(path or held_file()).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


PICK_FIELDS = ('labels', 'ft', 'due', 'milestone')


def pick_fields(node):
    """{labels, ft, due, milestone} of an issue node (title, labels{nodes{name}}, milestone{title
    dueOn}): the fields board.pick_key reads, so the held queue drains in the pick order
    (tangentswarm #311). ft is also true for a main-red fix (board.starts_first, #958)."""
    names = [x.get('name') for x in ((node.get('labels') or {}).get('nodes') or []) if x.get('name')]
    due, ms = board.soonest_due([node.get('milestone') or {}])
    return dict(labels=names, ft=board.starts_first(names, node.get('title')), due=due, milestone=ms)


def held_pick_key(rec, fields=None):
    """The pick order key of one held record (board.cross_board_key). fields: its pick fields read
    now; None: the ones kept at hold time. A record held before tangentswarm #958 has ft false for
    a main-red fix, so its kept title counts too."""
    f = fields or dict({x: rec.get(x) for x in PICK_FIELDS},
                       ft=rec.get('ft') or board.is_main_red(rec.get('title')))
    return board.cross_board_key(dict(f, number=int(rec.get('issue') or 0), repo=rec.get('repo')), None)


def held_waiting(path=None, now=None, spool_now=None):
    """The held records that start as soon as a slot is free: not in the spool already, and past
    their not_before."""
    import time
    now = time.time() if now is None else now
    spool_now = spooled() if spool_now is None else spool_now
    return [r for r in held(path).values() if (r.get('repo'), int(r.get('issue') or 0)) not in spool_now
            and float(r.get('not_before') or 0) <= now]


def held_order(recs, fresh=None):
    """The held records [(key, rec)] in the order they start (tangentswarm #311): the cross-board
    order (board.cross_board_key, tangentswarm #355: the methodology board first, then a
    fast-track issue of another board, then a regular one; a main-red fix counts as
    fast-track, #958; inside each, board.pick_key: fast-track by the lowest number, then the
    milestone due date, then the number), and the hold time (at) only as the tiebreak. fresh: {key: pick fields}
    read just before (read_pick); a key not in it uses the fields kept at hold time. A record
    without fields sorts as a plain issue."""
    fresh = fresh or {}

    def key(kv):
        k, rec = kv
        return held_pick_key(rec, fresh.get(k)), float(rec.get('at') or 0), k
    return sorted(recs, key=key)


PICK_Q = """i{i}: repository(owner:{owner},name:{name}){{issue:{field}(number:{n}){{
 title labels(first:30){{nodes{{name}}}} milestone{{title dueOn}}}}}}"""


def read_pick(recs, gql=None):
    """{key: pick fields} of the held records [(key, rec)], read now, so a label or a title changed
    after the hold counts (a fast-track label added later). One GraphQL query for the issues, and
    one for the PR launches (kind PR). Raises on a failed read of the issues: the caller then uses
    the fields kept at hold time."""
    # tangentswarm #474: a PR launch is not an issue: issue(number:) of a PR fails the whole query
    recs = [(k, r) for k, r in recs if '/' in str(r.get('repo') or '')]
    if not recs:
        return {}
    if gql is None:
        from .advance import hr_gate
        gql = hr_gate()['gql']
    out = _read_pick([x for x in recs if x[1].get('kind') != PR], 'issue', gql)
    try:  # Codex on PR #963: the labels of a PR launch go stale too
        out.update(_read_pick([x for x in recs if x[1].get('kind') == PR], 'pullRequest', gql))
    except Exception:
        pass  # the PR launches use their kept fields; the read of the issues still counts
    return out


def _read_pick(recs, field, gql):
    if not recs:
        return {}
    parts = []
    for i, (_, r) in enumerate(recs):
        owner, name = r['repo'].split('/', 1)
        parts.append(PICK_Q.format(i=i, field=field, owner=json.dumps(owner), name=json.dumps(name), n=int(r['issue'])))
    d = gql('query{' + '\n'.join(parts) + '}')
    out = {}
    for i, (k, _) in enumerate(recs):
        node = ((d or {}).get(f'i{i}') or {}).get('issue')
        if node:
            out[k] = pick_fields(node)
    return out


def hold(repo, n, title, after=None, pr_repo=None, brief=None, why='', at=None, path=None, now=None, pick=None,
         fails=0, not_before=None, by=None, allow=None, kind=None, cloud=False):
    """Keep one launch that the worker cap held. A launch held again keeps its first place
    (at). Idempotent: one record per repo and issue. pick: the issue's pick fields
    (pick_fields), read at this launch; a launch held again keeps the newest ones.
    fails, not_before: a launch incomplete (tangentswarm #372): its fail count, and the time
    before which retry_held does not queue it again."""
    import time
    now = time.time() if now is None else now

    def add(d):
        k = _held_key(repo, n)
        old = d.get(k) or {}
        rec = dict(repo=repo, issue=int(n), title=title or old.get('title') or '', after=after or old.get('after') or {},
                   at=old.get('at') or at or now, why=str(why)[:200])
        if pr_repo or old.get('pr_repo'):
            rec['pr_repo'] = pr_repo or old.get('pr_repo')
        if brief or old.get('brief'):
            rec['brief'] = str(brief or old.get('brief'))
        if by or old.get('by'):
            rec['by'] = by or old.get('by')
        if kind or old.get('kind'):
            rec['kind'] = kind or old.get('kind')  # tangentswarm #474: a PR launch stays one
        if allow or old.get('allow'):
            rec['allow'] = sorted(set(allow or old.get('allow')))
        if cloud:
            rec['cloud'] = True  # tangentswarm #1030: retry_held starts it with no free slot
        f = max(int(fails or 0), int(old.get('fails') or 0))
        if f:
            rec['fails'] = f
        if not_before:
            rec['not_before'] = float(not_before)
        for x in PICK_FIELDS:
            if pick and x in pick:
                rec[x] = pick[x]
            elif x in old:
                rec[x] = old[x]
        d[k] = rec
    _held_rw(path, add)


def drop_held(repo, n, path=None):
    """Take the held record of repo#n off the queue (its launch ran)."""
    if _held_key(repo, n) in held(path):
        _held_rw(path, lambda d: d.pop(_held_key(repo, n), None))


# -- failed launches: a backoff for the pull, and one MethBot exception (tangentswarm #420) -----
#
# A failed launch was silent when no merge asked for it (the timed pull), and the next pull
# picked the same issue again: a retry every PULL_EVERY s with no alert. Now each failed launch
# leaves a record (tslaunch-failed.json, keyed by repo and issue) with a fingerprint of its
# error. The pull skips the issue until the backoff passes (it doubles while the same error
# comes back, up to FAIL_BACKOFF_MAX); a launch that runs takes the record off.

FAIL_BACKOFF = int(os.environ.get('SWARM_P6_FAIL_BACKOFF', '1800'))  # s the pull skips an issue after a failed launch
FAIL_BACKOFF_MAX = int(os.environ.get('SWARM_P6_FAIL_BACKOFF_MAX', '21600'))  # s, the longest backoff
FAIL_WINDOW = int(os.environ.get('SWARM_P6_FAIL_WINDOW', '900'))  # s of failed launches the pull note counts
# tangentswarm #711: a launch that cannot reuse the issue's open PR (CannotReuse) gives up after
# GIVE_UP_TRIES fails in a row with the same error: one MethBot exception, and no launch of it
# by any caller (the pull, the idle sweep, a held retry) for GIVE_UP_HOLD s. A hand launch
# (swarm-tslaunch) that runs takes the record off.
GIVE_UP_TRIES = int(os.environ.get('SWARM_P6_GIVE_UP_TRIES', '3'))
GIVE_UP_HOLD = int(os.environ.get('SWARM_P6_GIVE_UP_HOLD', str(7 * 86400)))


def failed_file():
    return state_file('failed.json')


def fingerprint(text):
    """A 40-hex id of an error text, the same for the same error: numbers and shas in it (a
    count of commits, a pid, a head) are left out, so a repeat of one cause has one id."""
    import hashlib
    import re
    norm = re.sub(r'\b[0-9a-f]{7,40}\b', '<sha>', str(text))
    norm = re.sub(r'\d+', '#', norm)
    return hashlib.sha1(norm.encode()).hexdigest()


def backoff_for(count):
    """The backoff after count failed launches in a row with the same error."""
    return min(FAIL_BACKOFF * 2 ** max(int(count) - 1, 0), max(FAIL_BACKOFF_MAX, FAIL_BACKOFF))


def note_failed(repo, n, text, path=None, now=None, final=False):
    """Record one failed launch of repo#n (under the lock). The same error again doubles the
    backoff; another error starts it again. Returns the record.

    final (tangentswarm #711): the error does not go away by itself (CannotReuse). After
    GIVE_UP_TRIES of it in a row the record gets gave_up, and its until is GIVE_UP_HOLD s on:
    execute launches it no more until then. The returned record has new_give_up True only on
    the fail that gave up (read and written under the lock), so one caller reports it."""
    import time
    now = time.time() if now is None else now
    fp = fingerprint(text)

    def add(d):
        k = _held_key(repo, n)
        old = d.get(k) or {}
        same = old.get('fp') == fp
        count = int(old.get('count') or 0) + 1 if same else 1
        rec = dict(repo=repo, issue=int(n), error=str(text)[:400], fp=fp, count=count, at=now,
                   first_at=old.get('first_at') if same else now,
                   until=now + backoff_for(count))
        if final and count >= GIVE_UP_TRIES:
            rec.update(gave_up=True, until=now + max(GIVE_UP_HOLD, backoff_for(count)))
        d[k] = rec
        out = dict(rec)
        out['new_give_up'] = bool(rec.get('gave_up')) and not (same and old.get('gave_up'))
        return out
    return _held_rw(path or failed_file(), add, read=failed_records)


def clear_failed(repo, n, path=None):
    """Take the failed record of repo#n off (its launch ran). Returns True when it was there."""
    path = path or failed_file()
    if _held_key(repo, n) not in failed_records(path):
        return False
    return _held_rw(path, lambda d: d.pop(_held_key(repo, n), None) is not None, read=failed_records)


def failed_records(path=None):
    """{key: record} of the failed launches. Strict (Codex on PR #433): a missing file is no
    record, but a file that cannot be read or is not a JSON object raises, so the pull fails
    closed and does not take a broken file for "no backoff"."""
    path = Path(path or failed_file())
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    d = json.loads(text)  # ValueError on a malformed file
    if not isinstance(d, dict):
        raise ValueError(f"{path} is not a JSON object")
    return d


def backing_off(path=None, now=None):
    """{(repo, issue)} of the failed launches whose backoff has not passed: the pull skips them."""
    import time
    now = time.time() if now is None else now
    return {(r.get('repo'), int(r.get('issue') or 0)) for r in failed_records(path).values()
            if float(r.get('until') or 0) > now}


def gave_up(repo, n, path=None, now=None):
    """The failed record of repo#n when its launch gave up (tangentswarm #711) and its hold has
    not passed, else None. An unreadable file reads as None: the launch then runs, and its
    own fail is recorded as usual."""
    import time
    now = time.time() if now is None else now
    try:
        rec = failed_records(path).get(_held_key(repo, n)) or {}
    except (OSError, ValueError):
        return None
    return rec if rec.get('gave_up') and float(rec.get('until') or 0) > now else None


def failed_since(window=None, path=None, now=None):
    """The number of issues whose launch failed in the last window s (default FAIL_WINDOW)."""
    import time
    now = time.time() if now is None else now
    window = FAIL_WINDOW if window is None else window
    return sum(1 for r in failed_records(path).values() if float(r.get('at') or 0) >= now - window)


# -- held PRs: a hold after the draft PR was made (tangentswarm #388) ---------------------------

HELD_LABEL = 'tslaunch-held'
OLD_HELD_LABEL = f'{OLD_NAME}-held'  # on the PRs held before tangentswarm #905


def held_prs_file():
    return state_file('held-prs.json')


def held_comment(repo, n, why, window, wt):
    from .webhook import NOTE_MARK  # tangentswarm #1024: posted as tangentstorm, not Michal's words
    return (f"Held first start: tslaunch made this PR, its card and the worktree `{wt}`, then the "
            f"worker gate held the start ({why}). No worker runs yet. {repo}#{n} is in the held "
            f"queue; when a slot is free it starts in the window `{window}` in the same worktree, "
            f"with this PR. The `{HELD_LABEL}` label comes off then.\n\n{NOTE_MARK}")


def held_label(rec):
    """The label that the hold of this held-PR record put on the PR. A record with no label
    field was made before the rename (tangentswarm #905)."""
    return rec.get('label') or OLD_HELD_LABEL


def mark_held_pr(repo, pr, issue, why, branch=None, window=None, worktree=None, path=None, now=None):
    """Record PR repo#pr as held (its launch made it, then the gate held the start). Keeps
    the first time (at) and updates the reason. Returns True when the PR was not marked before."""
    import time
    now = time.time() if now is None else now

    def add(d):
        k = _held_key(repo, pr)
        old = d.get(k) or {}
        d[k] = dict(repo=repo, pr=int(pr), issue=int(issue), why=str(why)[:200], at=old.get('at') or now,
                    branch=branch or old.get('branch'), window=window or old.get('window'),
                    worktree=worktree or old.get('worktree'), label=held_label(old) if old else HELD_LABEL)
        return not old
    return _held_rw(path or held_prs_file(), add)


def reheld(repo, issue, why, path=None):
    """A run again that the gate held before make(): update the reason of the issue's held PRs."""
    path = path or held_prs_file()
    if not any(r.get('repo') == repo and int(r.get('issue') or 0) == int(issue) for r in held(path).values()):
        return

    def upd(d):
        for r in d.values():
            if r.get('repo') == repo and int(r.get('issue') or 0) == int(issue):
                r['why'] = str(why)[:200]
    _held_rw(path, upd)


def unmark_held_pr(repo, pr, path=None):
    """Take the held mark off repo#pr. Returns True when it was there."""
    path = path or held_prs_file()
    if _held_key(repo, pr) not in held(path):
        return False
    return _held_rw(path, lambda d: d.pop(_held_key(repo, pr), None)) is not None


def unmark_issue(repo, issue, path=None):
    """Take the held mark off every PR of repo#issue (the issue closed). Returns the PR numbers."""
    path = path or held_prs_file()

    def drop(d):
        ks = [k for k, r in d.items() if r.get('repo') == repo and int(r.get('issue') or 0) == int(issue)]
        return [int(d.pop(k).get('pr') or 0) for k in ks]
    if not any(r.get('repo') == repo and int(r.get('issue') or 0) == int(issue) for r in held(path).values()):
        return []
    return _held_rw(path, drop)


def held_pr(repo, pr, path=None, flying=None):
    """The held record of PR repo#pr while its launch still waits to run again, or None: a PR
    whose first start is held waits for its worker (sanity, unpark). Codex on PR #398: the
    mark alone does not say a retry is pending. A run again that failed after retry_held took
    it off the held queue (no worker after the last try of the start, a failed step)
    leaves the mark with no retry. So a mark counts only while its issue is in the held queue
    or in the spool (in_flight); else sanity flags the PR and the unpark wakes it as before.
    flying: the in-flight {(repo, issue)} (tests; None reads it now)."""
    rec = held(path or held_prs_file()).get(_held_key(repo, pr))
    if not rec:
        return None
    flying = in_flight() if flying is None else flying
    return rec if (rec.get('repo'), int(rec.get('issue') or 0)) in flying else None


def held_prs(path=None, flying=None):
    """{(repo, pr)} of the held PRs whose launch still waits to run again (held_pr)."""
    recs = [r for r in held(path or held_prs_file()).values() if r.get('repo') and r.get('pr')]
    if not recs:
        return set()
    flying = in_flight() if flying is None else flying
    return {(r['repo'], int(r['pr'])) for r in recs if (r['repo'], int(r.get('issue') or 0)) in flying}


def pr_launches(now=None, held_path=None, spool_dir=None, wait_max=None):
    """{(repo, pr)} of the launches keyed by a PR (kind PR: a rework start, tangentswarm #474)
    that wait in the held queue (tslaunch-held.json) or in the spool (tangentswarm #688). Such a
    PR is a queue, not a fault: the sanity check does not report it as no-live-claude. A launch
    counts only while its wait is not past the sweep's limit (sweep.WAIT_MAX_HOURS, tangentswarm #610); past it, it is a fault again.
    The wait starts at the first hold: held_at of a spool request that retry_held queued again
    (its at is the requeue time), else at (the hold, or the spool request of a launch never
    held). So a requeue does not start a new wait (Codex on PR #693).
    A launch keyed by an issue does not name a PR here (a held first start: held_prs)."""
    import time
    from . import spool, sweep
    now = time.time() if now is None else now
    wait_max = sweep.WAIT_MAX_HOURS * 3600 if wait_max is None else wait_max
    recs = list(held(held_path).values()) + spool.in_flight(ops=('tslaunch',), spool=spool_dir)
    out = set()
    for r in recs:
        if not isinstance(r, dict) or r.get('kind') != PR or not r.get('repo') \
                or not str(r.get('issue') or '').isdigit():
            continue
        if now - float(r.get('held_at') or r.get('at') or 0) >= wait_max:
            continue
        out.add((r['repo'], int(r['issue'])))
    return out


def retry_held(path=None, live=None, flying=None, submit=None, out=print, fresh=None, host=None, now=None):
    """Queue the held launches again, in the pick order (held_order: board.cross_board_key, the hold
    time only as the tiebreak; tangentswarm #311), while the worker cap has a free slot
    (swarm-promoted, every p6cap retry). free = p6cap.headroom (tangentswarm #317): the cap
    minus live workers minus tslaunch requests in the spool, and no more than the memory and the
    load admit; the reason is logged when the gate holds them. host: the host state function
    (tests). fresh: read_pick, or another reader of the issues' pick fields; it
    runs outside the lock, only when a slot is free and two or more launches wait, and a read
    that fails falls back to the fields kept at hold time. None: the kept fields only. A record leaves the queue only after its spool request is
    written, or when its launch ran (drop_held); one whose launch is in the spool is kept
    and skipped. The launch checks the cap
    again under the lock, so a slot taken meanwhile holds it again. A launch incomplete waits until
    its not_before (tangentswarm #372). Returns (queued, left)."""
    import time
    now = time.time() if now is None else now
    picks = {}
    if fresh is not None:
        try:
            first = held(path)
            spool0 = (flying or spooled)()
            waiting = [(k, r) for k, r in first.items() if (r.get('repo'), int(r.get('issue') or 0)) not in spool0
                       and float(r.get('not_before') or 0) <= now]
            if len(waiting) > 1 and p6cap.headroom(live=live, queued=len(spool0), host=host)[0] > 0:
                picks = fresh(waiting) or {}
        except Exception as e:  # the kept fields still give the pick order
            out(f"held launches: cannot read the issues' labels ({type(e).__name__}: {str(e)[:160]}); "
                "the fields kept at hold time give the order")
            picks = {}

    def run(d):
        if not d:
            return []
        spool_now = (flying or spooled)()
        free, why = p6cap.headroom(live=live, queued=len(spool_now - cloud_flying(held_path=os.devnull)), host=host)
        if free <= 0 and any((r.get('repo'), int(r.get('issue') or 0)) not in spool_now and not r.get('cloud')
                             for r in d.values()):
            out(f"held launches: none queued: {why}")
        done = []
        for k, rec in held_order(d.items(), picks):
            if (rec.get('repo'), int(rec.get('issue') or 0)) in spool_now:
                # kept, never dropped here (Codex on PR #292): the request in the spool may be
                # the one that was just held and is ending; its record must outlive it
                continue
            if float(rec.get('not_before') or 0) > now:
                continue  # a launch incomplete waits for its retry time (tangentswarm #372)
            if free <= 0 and not rec.get('cloud'):  # tangentswarm #1030: a cloud launch needs no slot
                continue
            try:
                queue(rec['repo'], rec['issue'], rec.get('title') or '', after=rec.get('after'), submit=submit,
                      pr_repo=rec.get('pr_repo'), brief=rec.get('brief'), held_at=rec.get('at'),
                      fails=rec.get('fails'), by=rec.get('by'), allow=rec.get('allow'), kind=rec.get('kind'),
                      **({'cloud': True} if rec.get('cloud') else {}))
            except Exception as e:  # kept: the next pass tries again
                out(f"held launch {k}: not queued ({type(e).__name__}: {str(e)[:160]}); kept")
                continue
            d.pop(k)
            done.append(k)
            free -= 0 if rec.get('cloud') else 1
        return done
    done = _held_rw(path, run) if held(path) else []
    for k in done:
        out(f"held launch {k}: queued (a worker slot is free)")
    return done, len(held(path))


def pending_dir():
    """The dir of the kept MethBot exceptions, one file each (read at call time: tests move
    STATE). tangentswarm #905: the files of the old p6launch-pending are moved into it. The name
    of a file is the id of its exception, so one kept in both dirs is one file."""
    from . import alerts
    new = Path(alerts.STATE).parent / 'tslaunch-pending'
    old = new.with_name(f'{OLD_NAME}-pending')
    if old.is_dir():
        new.mkdir(parents=True, exist_ok=True)
        for f in old.glob('*.json'):
            try:
                os.replace(f, new / f.name)
            except FileNotFoundError:
                pass  # another process moved it, or it was delivered
        try:
            old.rmdir()
        except OSError:
            pass  # an old process writes there now: the next call moves it
    return new


def _delivered(sent):
    return sent is True or sent == 'already sent'


def _send(x, tell=None, head_fn=None):
    from . import alerts
    if not x.get('head') and x.get('resolve_head'):  # Codex on PR #392: the head is read at send time
        from . import parking
        head = (head_fn or parking.pr_head)(x['repo'], int(x['pr']))
        if not head:
            return f"the head sha of {x['repo']}#{x['pr']} could not be read: kept for the next try"
        x = dict(x, head=head)
    return (tell or alerts.tell_methbot)('exception', x['repo'], int(x['pr']), head=x['head'], key=x['key'],
                                         reason=x['reason'])


def tell_kept(x, tell=None, head_fn=None):
    """One MethBot exception {repo, pr, head, key, reason}. It is written to pending_dir first
    and leaves it only once delivered, so a POST that fails is not lost when the spool request
    ends (Codex on PR #108); retry_pending sends it again. x with resolve_head and no head:
    the head sha is read when it is sent (head_fn, for tests). Returns tell's answer."""
    import hashlib
    path = pending_dir() / (hashlib.sha1(f"{x['repo']}#{x['pr']}@{x['head']}:{x['key']}".encode())
                            .hexdigest()[:20] + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(json.dumps(x))
    tmp.replace(path)
    sent = _send(x, tell, head_fn)
    if _delivered(sent):
        path.unlink(missing_ok=True)
    return sent


def retry_pending(tell=None, head_fn=None):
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
        if _delivered(_send(x, tell, head_fn)):
            path.unlink(missing_ok=True)
            sent += 1
        else:
            left += 1
    return sent, left


RETRY_EVERY = 300  # s between retries of the kept MethBot exceptions


def execute(req, launcher=None, tell=None, alert=None):
    """The spool op 'tslaunch' (daemon side): {repo, issue, title, after, by?, pr_repo?, brief?}. A
    failed, refused (CrossRepo) or deferred launch asked for by a pull is one MethBot exception on
    the merged PR and head (key launch:<repo>#<issue>).

    tangentswarm #420: a failed launch (not a deferred one) also leaves a failed record, so the
    pull does not pick the issue again until its backoff passes. One that the timed pull asked
    for (by 'pull', no merge) is one MethBot exception on the issue, once per error
    (fingerprint: the same error again is not sent again). A plain checkout off its default
    branch is one alert (alert, default alerts.alert) per checkout and place."""
    from . import eventdb
    repo, n, title = req.get('repo'), int(req['issue']), req.get('title') or ''
    after = req.get('after') or {}
    by = req.get('by')
    stop = gave_up(repo, n)
    if stop:  # tangentswarm #711: it gave up; reported once when it did, so no new report
        text = (f"the launch of {repo}#{n} gave up after {stop.get('count')} fails in a row: "
                f"{stop.get('error')}")
        eventdb.log_event('tslaunch', source='tslaunch', action='gave-up', pr=n, repo=repo, notes=[text])
        return {'ok': False, 'issue': n, 'repo': repo, 'gave_up': text, 'methbot': 'None'}
    try:
        kw = {'pr_repo': req['pr_repo']} if req.get('pr_repo') else {}
        if req.get('brief'):
            kw['brief'] = req['brief']
        if req.get('held_at'):
            kw['held_at'] = req['held_at']
        if req.get('fails'):
            kw['fails'] = int(req['fails'])
        if after:
            kw['after'] = after  # kept with the launch when the worker cap holds it
        if by:
            kw['by'] = by  # kept with the launch when the worker cap holds it
        if req.get('allow'):
            kw['allow'] = list(req['allow'])  # tangentswarm #465: his override, kept when held
        cls = TSPRLauncher if req.get('kind') == PR else TSLauncher  # tangentswarm #474
        lz = (launcher or cls)(repo, n, title, **kw)
        notes = lz.run()
    except covered.Covered as e:  # tangentswarm #517, #651: an open PR may already do it; Needs Input
        eventdb.log_event('tslaunch', source='tslaunch', action='covered', pr=n, repo=repo, notes=[str(e)])
        return {'ok': True, 'issue': n, 'repo': repo, 'covered': str(e)}
    except blockers.Blocked as e:  # tangentswarm #189: it stays in Backlog; the pull picks it when unblocked
        eventdb.log_event('tslaunch', source='tslaunch', action='blocked', pr=n, repo=repo, notes=[str(e)])
        return {'ok': True, 'issue': n, 'repo': repo, 'blocked': str(e)}
    except Parked as e:  # tangentswarm #606: parked in Needs Input, MethBot told once: no retry
        eventdb.log_event('tslaunch', source='tslaunch', action='parked', pr=n, repo=repo, notes=[str(e)])
        return {'ok': True, 'issue': n, 'repo': repo, 'parked': str(e)}
    except workeragent.NotSetUp as e:  # tangentswarm #1030: it stays in Backlog, with one comment
        if req.get('kind') == PR:
            why = f"{type(e).__name__}: {str(e)[:300]}"
            eventdb.log_event('tslaunch', source='tslaunch', action='failed', pr=n, repo=repo, error=why)
            return {'ok': False, 'issue': n, 'repo': repo, 'error': why, 'methbot': 'None'}
        eventdb.log_event('tslaunch', source='tslaunch', action='no-route', pr=n, repo=repo, notes=[str(e)])
        from . import cloudworkers
        out = {'ok': True, 'issue': n, 'repo': repo, 'no_route': str(e)}
        try:
            cloudworkers.tell_waiting(repo, n, lz.agent, lz.cloud, str(e), sh=getattr(lz, '_sh', None))
        except Exception as e2:  # not marked: the next pull asks again, and the comment goes then
            out['comment_failed'] = f"{type(e2).__name__}: {str(e2)[:200]}"
        return out
    except AtCap as e:  # tangentswarm #285: kept in the held queue; no MethBot exception
        eventdb.log_event('tslaunch', source='tslaunch', action='held', pr=n, repo=repo, notes=[str(e)])
        return {'ok': True, 'issue': n, 'repo': repo, 'held': str(e)}
    except Exception as e:
        deferred = isinstance(e, Deferred)
        text = str(e) if deferred else f"{type(e).__name__}: {str(e)[:300]}"
        eventdb.log_event('tslaunch', source='tslaunch', action='deferred' if deferred else 'failed', pr=n,
                          repo=repo, error=None if deferred else text, notes=[text] if deferred else ())
        rec = None
        if not deferred:
            try:  # the record first: the next pull reads it
                rec = note_failed(repo, n, text, final=isinstance(e, CannotReuse))
            except Exception as e2:
                eventdb.log_event('tslaunch', source='tslaunch', action='failed', pr=n, repo=repo,
                                  notes=[f"failed record not written: {type(e2).__name__}: {str(e2)[:160]}"])
            off_main(e, alert)
        sent = None
        if rec and rec.get('new_give_up'):
            # tangentswarm #711: it gave up now. One MethBot exception on the issue, whoever asked
            # for the launch (its own key: a pull's report of the first fail does not hide it)
            sent = tell_kept({'repo': repo, 'pr': n, 'head': fingerprint(text), 'key': f"launch-gave-up:{repo}#{n}",
                              'reason': f"launch of issue {repo}#{n} gave up after {rec['count']} fails in a row "
                                        f"with the same error; no launch of it for "
                                        f"{int(GIVE_UP_HOLD // 3600)} h or until a hand launch "
                                        f"(swarm-tslaunch) runs: {text} (#{n} is the issue, and the head "
                                        f"is the id of this error, not a commit)"}, tell=tell)
        elif after.get('repo') and after.get('pr') and after.get('head'):
            sent = tell_kept({'repo': after['repo'], 'pr': int(after['pr']), 'head': after['head'],
                              'key': f"launch:{repo}#{n}",
                              'reason': f"Backlog pull after {after['repo']}#{after['pr']} merged: {repo}#{n} "
                                        f"was not started: {text}"}, tell=tell)
        elif by == UNBLOCKED:
            from . import webhook
            sent = webhook.wake_exception(n, f"{repo}#{n}: the launch after its hold was lifted did not start "
                                             f"a worker: {text}", key=f"launch:{repo}#{n}", source='tslaunch')
        elif by == 'pull' and not deferred:
            wait = f"; the pull skips it for {int(backoff_for(rec['count']) // 60)} min" if rec else ''
            sent = tell_kept({'repo': repo, 'pr': n, 'head': fingerprint(text), 'key': f"launch:{repo}#{n}",
                              'reason': f"Backlog pull: launch of issue {repo}#{n} failed{wait}: {text} "
                                        f"(#{n} is the issue, and the head is the id of this error, not a commit)"},
                             tell=tell)
        return {'ok': deferred, 'issue': n, 'repo': repo, 'error' if not deferred else 'deferred': text,
                'methbot': str(sent)}
    eventdb.log_event('tslaunch', source='tslaunch', action='launched', pr=n, repo=repo, notes=notes,
                      detail={'agent': getattr(lz, 'agent', None), 'issue': n})
    try:
        clear_failed(repo, n)  # it ran: the pull may pick it again (only after the outcome)
    except Exception:
        pass
    return {'ok': True, 'issue': n, 'repo': repo, 'notes': notes}


def off_main(err, alert=None):
    """tangentswarm #420: one alert (once per plain checkout and place) when a launch failed
    because the plain checkout is off its default branch and could not be put back by itself.
    Never raises. Returns True when it alerted now."""
    from . import worktrees
    if not isinstance(err, worktrees.PlainOffMain):
        return False
    try:
        from . import alerts
        return bool((alert or alerts.alert)(
            f"The plain checkout {err.path} is off its default branch ({err.where}). Every Project 6 "
            f"launch in it fails until it is back on main: {str(err)[:300]}",
            key=f"plain-off-main:{err.path}:{err.where}"))
    except Exception:
        return False


def main(argv=None):
    """swarm-tslaunch REPO ISSUE [TITLE]: launch one Project 6 issue by hand (prints the notes)."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog='swarm-tslaunch', description=__doc__.split('\n', 1)[0])
    ap.add_argument('repo', choices=board.flow_repos())
    ap.add_argument('issue', type=int)
    ap.add_argument('title', nargs='?', default='')
    ap.add_argument('--pr-repo', help="the repo of the PR (default: the issue's; another repo is refused)")
    a = ap.parse_args(argv)
    title = a.title or gqlmeter.run(['gh', 'issue', 'view', str(a.issue), '-R', a.repo, '--json', 'title',
                                     '--jq', '.title'], capture_output=True, text=True, timeout=60).stdout.strip()
    try:
        for line in TSLauncher(a.repo, a.issue, title, pr_repo=a.pr_repo).run():
            print(line)
        try:
            clear_failed(a.repo, a.issue)  # tangentswarm #711: it ran, so a give-up ends
        except Exception:
            pass
    except Deferred as e:
        print(f"deferred: {e}", file=sys.stderr)
        return 3
    except AtCap as e:
        print(f"held: {e}", file=sys.stderr)
        return 3
    except Exception as e:
        print(f"swarm-tslaunch: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
