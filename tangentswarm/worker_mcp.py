"""swarm-worker-mcp: the MCP server of a swarm worker Claude (tangentswarm #29).

The swarm Claudes on the host reached git and gh only through Bash (two days: 45 sessions,
9,524 Bash calls, 0 tangentswarm MCP calls). This server gives a worker three tools about
ITS OWN worktree and pull request, and nothing else: no tmux, no other pane, no shell, no
arbitrary command. (swarm-mcp, the operator's server on the host, drives tmux and types
into agents; a worker must not get that power.)

Transport: stdio, one process per Claude, started by Claude Code from its MCP config, so
there is no port and no key. The tools run their GitHub calls through the spool
(tangentswarm.spool): inside swarm-workers.slice sudo, and so the minbot gh shim, fails, so
the swarm-promoted daemon runs them outside the slice and writes the answer back. The worktree is the git top level of the server's working
directory (Claude Code starts it in the project directory), or $SWARM_WORKER_CWD.

Tools:
  worker_status    branch, local and pushed head, the open PR, its card column, draft or
                   not, the Codex state on the head, and the CI checks.
  handoff          "I am done and pushed": the Stop-hook handoff now (tangentswarm #28):
                   mark ready, "@codex review" once per head, card to Auto Review; a
                   Codex-clean head gets the MinBot check.
  request_review   post "@codex review" for the current head (once per head, through
                   codexrounds.ask(), the one guarded poster: tangentswarm #63).
  needs_input      a question only Michal can answer (tangentswarm #40): it goes on the
                   ticket, the card moves to Needs Input, and this Claude is closed with
                   /exit; it is resumed with his answer. Never ask Michal in the pane.
                   Text with no question in it (a status report or a handoff note) is
                   refused and the board's owner bot gets an exception (tangentswarm #442).

Project 6 worktrees (tangentswarm #19): a worker in ~/ver/tangentswarm.<slug> or
~/ver/methodology.<slug> works on a tangentcode/tangentswarm or tangentcode/methodology PR
(tangentswarm #220: ~/ver/<repo name>.<slug> of any board that runs the swarm flow).
For it, handoff ("done") verifies, merges and cleans up on the server with no AI (p6merge,
tangentswarm #89; a failed check is one MethBot exception per PR and head), and needs_input
wakes MethBot (alerts.tell_methbot, once per question), posts the question on the PR
(tangentswarm #832) and logs an events DB row. worker_status and request_review serve platform worktrees only.

Install (user scope, every Claude on the host):
    claude mcp add --scope user tangentswarm -- ~/bin/swarm-worker-mcp
Outside a worker worktree ~/ver/platform.<slug> every tool answers "not a worker
worktree" and changes nothing.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import anyio

from . import __version__, gqlmeter, localcfg

from mcp.server.mcpserver import MCPServer as _Server
from mcp.server.mcpserver.exceptions import ToolError

INSTRUCTIONS = f"""Tools about your own swarm worktree and its pull request. Call worker_status
to see your PR, card, Codex and CI state. When your work is committed and pushed, call
handoff: it marks the PR ready, asks Codex for a review and moves the card to Auto Review
(the same as the Stop hook). request_review only posts "@codex review" for your head.
In a worktree of a board without staging, handoff reports done (the swarm
verifies and merges the PR) and needs_input sends the question to the board's owner bot; worker_status and
request_review work only for {localcfg.MAIN_REPO}.
Never ask {localcfg.HUMAN} a question in your pane: call needs_input(pr, question), then end your turn.
Never start background tasks, polling loops or watchers to wait for a Codex review or CI: the
swarm tells you and resumes you. Nothing of yours may run after handoff or needs_input.
While your card is in Needs Input or Blocked, never mark the PR ready (gh pr ready): the swarm
made it a draft on purpose. Leave it a draft until the swarm resumes you."""

REPO = localcfg.MAIN_REPO
_G = {}


def worktree():
    """The worker worktree of this server, or raise ToolError."""
    from . import slots
    start = os.environ.get('SWARM_WORKER_CWD') or os.getcwd()
    r = subprocess.run(['git', '-C', start, 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    top = Path((r.stdout or '').strip() or start)
    if r.returncode or not (slots.is_platform_worktree(top) or project6_repo(top)):
        raise ToolError(f"not a worker worktree: {top} (only {localcfg.MAIN_CLONE}.<slug> and "
                        f"{localcfg.WORKTREES}/<repo>.<slug> worktrees of a swarm-flow board's repos have a PR here)")
    return top


def project6_repo(wt):
    """The Project 6 repo of a worker worktree ~/ver/tangentswarm.<slug> or
    ~/ver/methodology.<slug> (tangentswarm #19), else None (slots.project6_repo: the webhook
    relay finds the same worktrees, tangentswarm #99)."""
    from . import slots
    return slots.project6_repo(wt)


def p6_pr(repo, branch, sh=None):
    """(number, head sha) of the open PR of repo whose head branch is branch, or None."""
    if sh is None:
        from . import tick
        sh = lambda argv: tick.sh(argv, check=True).stdout  # noqa: E731
    out = sh(['gh', 'pr', 'list', '-R', repo, '--head', branch, '--state', 'open',
              '--json', 'number,headRefOid,headRefName'])
    for p in json.loads(out or '[]'):
        if p.get('headRefName') == branch:
            return int(p['number']), p.get('headRefOid') or ''
    return None


def p6_pr_of(repo, wt, branch, sh=None):
    """(number, head sha, head branch) of the open PR of the Project 6 worktree wt, or None
    (tangentswarm #168): the branch its folder is named after first (it never changes), then
    the checked-out branch. A worker on a speculative -vN copy still finds its PR."""
    from . import stophook
    tried = []
    for b in (stophook.folder_slug(wt), branch):
        if b and b not in tried:
            tried.append(b)
            found = p6_pr(repo, b, sh)
            if found:
                return found[0], found[1], b
    return None


def p6_only(wt, tool):
    """Refuse a platform-only tool in a Project 6 worktree."""
    repo = project6_repo(wt)
    if repo:
        raise ToolError(f"{tool} serves platform worktrees only; {repo} PRs use handoff (done) and needs_input")


def p6_done(wt, repo, sh=None, merge=None):
    """handoff in a Project 6 worktree: the worker is done. The worktree must be clean and
    pushed and GitHub must show that head on the open PR; then the swarm verifies, merges and
    cleans up with no AI (p6merge, tangentswarm #89). A check that fails is one exception to
    MethBot (once per PR and head), and the answer says why. A PR that only waits for review
    (a draft, no Codex result yet) is made ready and the worker parked instead (tangentswarm #270)."""
    from . import p6merge, stophook
    branch, head = stophook.pushed_head(wt)
    if not branch or len(head or '') != 40:
        return {'done': False, 'why': f"not finished: {head}"}
    found = p6_pr_of(repo, wt, branch, sh)
    if not found:
        return {'done': False, 'why': f"no open {repo} PR has branch {branch} or this worktree ({Path(wt).name})"}
    n, pr_head, pr_branch = found
    if pr_branch != branch:
        return {'done': False, 'pr': n, 'why': f"the worktree is on {branch}, not the PR branch {pr_branch}: "
                                               f"check out {pr_branch}, push, and call handoff again"}
    if pr_head != head:
        return {'done': False, 'pr': n, 'why': f"GitHub does not show head {head[:8]} on #{n} yet; try again in a minute"}
    res = (merge or p6merge.run)(repo, n, head, 'done', wt=wt)
    out = {'done': bool(res.get('merged')), 'pr': n, 'repo': repo, 'head': head}
    if res.get('merged'):
        return dict(out, log=f"{repo}#{n} merged at {head[:8]}" + ''.join(f"; {x}" for x in res.get('notes') or []))
    if res.get('ready'):  # tangentswarm #270: it only waits for review
        return dict(out, ready=True, log=f"{repo}#{n} at {head[:8]}: {res.get('why')}",
                    next='The PR is ready and Codex is asked. End your turn now and run nothing after it: the '
                         'swarm parks you, and Codex findings wake you with the text.')
    if res.get('waiting'):  # tangentswarm #977: only the deploy's test suite is left
        return dict(out, waiting=True, log=f"{repo}#{n} at {head[:8]} is in Ready: {res.get('why')}",
                    next='End your turn now and run nothing after it: the swarm merges the PR when the suite '
                         'passes. If the suite fails, the PR comes back to you with the log.')
    return dict(out, why=f"{repo}#{n} not merged at {head[:8]}: {res.get('why')}"
                + ('; the owner bot has the exception' if res.get('methbot') else ''))


def p6_log_question(repo, n, question, sh=None, st=None):
    """tangentswarm #832: log a Project 6 worker's question as a comment on its PR, once per
    repo, PR and question. None when the comment is there, else why it is not. Never raises:
    the owner bot must get the question also when GitHub refuses the comment. The once-key is
    marked only after the post, so the worker's next call tries a failed post again."""
    from . import alerts, ghretry, questioncard, stophook
    try:
        if sh is None:
            from . import tick
            sh = lambda argv: tick.sh(argv, check=True)  # noqa: E731
        st = st or alerts.state()
        once = f"p6-question:{repo}#{int(n)}:{hash_of(question)}"
        with alerts.once_lock(once):
            if alerts.done_now(st, once):
                return None
            bot = (alerts.coordinator_bot(repo) or {}).get('name') or 'The board bot'
            ghretry.comment(sh, repo, n, questioncard.bot_body(stophook.QUESTION_MARK, repo, n, question, bot))
            st.mark(once)
        return None
    except Exception as e:
        return f"{type(e).__name__}: {str(e)[:200]}"


def p6_needs_input(wt, repo, pr, question, sh=None, tell=None, log=None):
    """needs_input in a Project 6 worktree: the PR must be the worktree's own open PR; then
    MethBot is woken with the question (tangentswarm #19). Text with no question in it is
    refused, and MethBot gets an exception for it instead (tangentswarm #442). The question is
    also a comment on the PR (tangentswarm #832, p6_log_question), so Michal can see it."""
    from . import alerts, questioncard, stophook
    question = (question or '').strip()
    if not question:
        return {'posted': False, 'why': 'needs_input needs the question'}
    branch, _ = stophook.pushed_head(wt)
    found = p6_pr_of(repo, wt, branch, sh)  # tangentswarm #168: by the worktree, also on a -vN copy
    if not found:
        return {'posted': False, 'why': f"no open {repo} PR has this branch or this worktree ({Path(wt).name})"}
    if int(pr) != found[0]:
        return {'posted': False, 'why': f"#{pr} is not your PR; yours is {repo}#{found[0]}"}
    if questioncard.asks_nothing(question):
        sent = (tell or alerts.tell_owner_bot)(
            'exception', repo, found[0], head=found[1], key=f"no-question:{hash_of(question)}",
            reason=f"the worker called needs_input with no question (refused; nothing parked): {question}")
        return no_question(sent is True or sent == 'already sent')
    failed = (log or p6_log_question)(repo, found[0], question, sh)
    note = {'comment_failed': failed} if failed else {}
    sent = (tell or alerts.tell_owner_bot)('needs-input', repo, found[0], question=question)
    if sent is True or sent == 'already sent':
        return {'posted': True, 'pr': found[0], 'repo': repo, **note,
                'next': 'The owner bot has the question; end your turn now and run nothing after it (no background '
                        'task, polling loop or watcher): the answer resumes you'}
    return {'posted': False, 'pr': found[0], 'repo': repo, **note, 'why': f"owner bot not woken: {sent}"}


def gate():
    if 'g' not in _G:
        from .advance import hr_gate
        _G['g'] = hr_gate()
    return _G['g']


def checks(n, run=gqlmeter.run):
    """[(name, bucket)] of the PR's CI checks (gh pr checks; bucket: pass, fail, pending,
    skipping, cancel)."""
    r = run(['gh', 'pr', 'checks', str(n), '-R', REPO, '--json', 'name,bucket'],
            capture_output=True, text=True, timeout=60)
    try:
        return [(c.get('name'), c.get('bucket')) for c in json.loads(r.stdout or '[]')]
    except ValueError:
        return []


def status(wt=None, g=None, checks_of=checks):
    from . import stophook, tick
    wt = wt or worktree()
    p6_only(wt, 'worker_status')
    branch, head = stophook.pushed_head(wt)
    _, local = stophook.git(wt, 'rev-parse', 'HEAD')
    out = {'worktree': str(wt), 'branch': branch, 'head': local,
           'pushed': bool(branch) and head == local, 'not_pushed_why': None if head == local else head}
    g = g or gate()
    found = stophook.find_pr(g, branch, cwd=wt)  # tangentswarm #168: by the worktree, also on a -vN copy
    if not found:
        return dict(out, pr=None, note='no open PR on the board has this branch')
    n, _, col, draft = found
    full = g['fetch'](n, refresh=True)
    codex, detail = tick.codex_status(full)
    cis = checks_of(n)
    return dict(out, pr=n, card=col, draft=bool(full.get('isDraft', draft)), pr_head=full.get('headRefOid'),
                codex=codex, codex_detail=detail,
                ci={'failed': [c for c, b in cis if b in ('fail', 'cancel')],
                    'pending': [c for c, b in cis if b == 'pending'],
                    'passed': len([1 for _, b in cis if b == 'pass'])})


def do_handoff(wt=None, transcript=None, g=None, run=None):
    """The worker says it is done (the handoff tool, the pane watcher). With transcript (the
    pane watcher's recovered Stop hook), the hook's question check runs first: a question,
    partial scope or a pending decision goes to Needs Input, never ready. The handoff is
    forced (tangentswarm #120): a head handed off before, sent back by a Codex finding the
    worker found already fixed, is marked ready, moved to Auto Review and reviewed again.
    'done' is True only when that happened (or the question went to Needs Input)."""
    from . import stophook
    wt = wt or worktree()
    repo = project6_repo(wt)
    if repo:
        return p6_done(wt, repo)
    branch, head = stophook.pushed_head(wt)
    if not branch or len(head) != 40:
        return {'done': False, 'why': f"not finished: {head}"}
    outcome = {}
    line = (run or stophook.run)(wt, g=g or gate(), transcript=transcript, force=True, outcome=outcome)
    return {'done': bool(outcome.get('state')), 'state': outcome.get('state'), 'head': head, 'log': line}


def do_request_review(wt=None, sh=None, sleep=None):
    """sleep: ghretry's backoff wait (tangentswarm #284; None: time.sleep)."""
    from . import stophook
    wt = wt or worktree()
    p6_only(wt, 'request_review')
    branch, head = stophook.pushed_head(wt)
    if not branch or len(head) != 40:
        return {'posted': False, 'why': f"push first: {head}"}
    found = stophook.find_pr(gate(), branch, cwd=wt)
    if not found:
        return {'posted': False, 'why': 'no open PR on the board has this branch or this worktree'}
    n, item, col = found[0], found[1], found[2]
    full = gate()['fetch'](n, refresh=True)
    if full.get('headRefOid') != head:
        return {'posted': False, 'why': f"GitHub does not show head {head[:8]} yet; try again in a minute"}
    from . import board, codexrounds  # tangentswarm #63: the one guarded poster
    # Codex on PR #329: a rate-limited ask is retried only while the card has not moved
    res = codexrounds.ask(n, head, 'worker request_review', full, sh=sh, sleep=sleep or time.sleep,
                          still=board.still_in(gate(), item, (col, board.AUTO_REVIEW)))
    if not res['posted']:
        return {'posted': False, 'why': f"#{n} head {head[:8]}: {res['why']}"}
    return {'posted': True, 'pr': n, 'head': head, 'kind': res['kind']}


def do_needs_input(wt, pr, question, accept=None, window_of=None, g=None, ask_anyway=None, owner=None):
    """The needs_input tool, daemon side: the PR must be this worktree's own open PR. It is
    the report_status needs-input of swarm-agent (tangentswarm #53), for a worker that has
    only this stdio server: queued, so the worker's turn can end and the close can run.

    tangentswarm #168: the PR is found from the worktree (stophook.find_pr with cwd: the PR
    the swarm assigned to it, then its folder name, then the branch), so a worker on a
    speculative -vN copy still reaches its PR. When the report cannot be queued (no window
    for the PR, the spool refused it), the question is posted directly and the card still
    moves to Needs Input (agent_report.ask_anyway); every failure is reported once to
    swarmbot. A failed ask never leaves the card where it was."""
    from . import agent_report, questioncard, stophook
    repo = project6_repo(wt)
    if repo:
        return p6_needs_input(wt, repo, pr, question)
    g = g or gate()
    branch, _ = stophook.pushed_head(wt)
    found = stophook.find_pr(g, branch, issues=True, cwd=wt)
    if not found:
        why = f"no open PR on the board has branch {branch} or worktree {Path(wt).name}"
        sent = (owner or agent_report.owner_alert)(
            f"#{pr} needs_input from {Path(wt).name}: {why}; the question was not posted: {question}",
            f"ask-failed:{Path(wt).name}:{hash_of(question)}", int(pr))
        return {'posted': False, 'why': why + ('; swarmbot has the question' if sent else '')}
    n, item, _, _, issues = found
    if int(pr) != n:
        return {'posted': False, 'why': f"#{pr} is not your PR; yours is #{n}"}
    if questioncard.asks_nothing(question):  # tangentswarm #442: never a silent park in Needs Input
        sent = (owner or agent_report.owner_alert)(
            f"#{n} needs_input from {Path(wt).name} asks no question (refused; the card was not moved): "
            f"{' '.join(question.split())[:600]}", f"no-question:{REPO}#{n}:{hash_of(question)}", n)
        return no_question(sent)
    try:
        # tangentswarm #453: the worker's own worktree goes with the lookup and the report, so a
        # PR with no registry row (or a GitHub read that failed) still finds its window
        window = (window_of or (lambda n: agent_report.Reporter().resolve(n, str(wt))[0]))(n)
        out = (accept or agent_report.accept)('needs-input', n, window, question=question, agent='needs_input tool',
                                              worktree=str(wt))
    except agent_report.ReportError as e:  # the question itself was refused: the worker fixes it
        return {'posted': False, 'ok': False, 'error': str(e)}
    except Exception as e:
        out = {'ok': False, 'error': f'{type(e).__name__}: {str(e)[:300]}'}
    if out.get('ok'):
        return dict(out, posted=True)
    ok, lines = (ask_anyway or agent_report.ask_anyway)(g, wt, n, issues, item, question, out.get('error'))
    return dict(out, posted=bool(ok), pr=n, fallback=lines,
                next='the question is on the ticket and the card is in Needs Input; end your turn' if ok else
                f'this question was asked before and {localcfg.HUMAN} has answered it (the card left Needs Input): '
                'read the answer on the PR or the issue and go on' if ok is None else
                'the question could not be posted; swarmbot has it; end your turn')


def no_question(told):
    """The needs_input answer for text with no question in it (tangentswarm #442): refused,
    nothing posted, the card not moved; the worker reports done with handoff instead."""
    from . import questioncard
    return {'posted': False, 'ok': False, 'error': questioncard.NO_QUESTION,
            'owner_told': bool(told),
            'next': 'call handoff when your work is done, or call needs_input again with a real question'}


def hash_of(text):
    import hashlib
    return hashlib.sha1((text or '').encode()).hexdigest()[:12]


def via_daemon(op, **extra):
    """Run op for this worktree through the spool: the GitHub calls need sudo (the minbot gh
    shim), which fails inside swarm-workers.slice, so the swarm-promoted daemon runs them.
    Never raises: an error comes back as {'ok': False, 'error': '<the real text>'}."""
    from . import eventdb, spool
    try:
        wt = worktree()
    except ToolError as e:
        eventdb.log_event('mcp', source='mcp', action=op, error=str(e)[:300])
        return {'ok': False, 'error': str(e)}
    try:
        res = spool.submit(op, wt, wait=spool.WAIT, **extra)
    except Exception as e:
        res = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
    # tangentswarm #32: every worker MCP call is one events DB row (a Claude reporting done, ...)
    pr = res.get('pr') if isinstance(res, dict) else None
    eventdb.log_event('mcp', source='mcp', action=op, actor=Path(wt).name, pr=pr if isinstance(pr, int) else None,
                      error=(res or {}).get('error') if isinstance(res, dict) and not res.get('ok', True) else None,
                      detail=res if isinstance(res, dict) else {'result': str(res)[:500]})
    return res


async def worker_status() -> dict:
    """Your worktree, branch and head (pushed or not), your open PR, its card column, draft
    state, the Codex state on the head and the CI checks (failed, pending, passed). On a
    problem: {'ok': false, 'error': '...'} with the real error text."""
    return await anyio.to_thread.run_sync(via_daemon, 'status')


async def handoff() -> dict:
    """Call this when your work is committed and pushed: mark the PR ready, ask Codex for a
    review (once per head) and move the card to Auto Review. A head that is already
    Codex-clean gets the MinBot check instead. Nothing happens for a dirty or unpushed
    worktree. In a tangentswarm or methodology worktree (Project 6) it reports done: the swarm
    verifies the pushed head and merges it (or says why not). On a problem: {'ok': false, 'error': '...'}."""
    return await anyio.to_thread.run_sync(via_daemon, 'handoff')


async def request_review() -> dict:
    """Post "@codex review" on your PR for the pushed head (once per head). On a problem:
    {'ok': false, 'error': '...'}."""
    return await anyio.to_thread.run_sync(via_daemon, 'request_review')


async def needs_input(pr: int, question: str) -> dict:
    """Ask Michal a question only he can answer, instead of asking in your pane. The
    question goes on your PR and its issue, the card moves to Needs Input and Michal is
    pinged. Write it so it stands on its own: what the PR is for, the choice in plain
    English, the options with what each one changes, and your pick. Never only "see the
    issue". Never a status report or a handoff note with no question: that is refused (use
    handoff when your work is done). Then end your turn: the server closes this session with /exit (the window stays) and resumes it
    with his answer. On a problem: {'ok': false, 'error': '...'}."""
    return await anyio.to_thread.run_sync(lambda: via_daemon('needs_input', pr=int(pr), question=question))


TOOLS = [worker_status, handoff, request_review, needs_input]


def build_server(**kwargs):
    kwargs.setdefault('version', __version__)
    server = _Server(name='tangentswarm', instructions=INSTRUCTIONS, **kwargs)
    for fn in TOOLS:
        server.add_tool(fn, name=fn.__name__)
    return server


def main(argv=None):
    import logging
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    if (argv if argv is not None else sys.argv[1:]) in (['--version'],):
        print(f'tangentswarm {__version__}')
        return
    build_server().run('stdio')


if __name__ == '__main__':
    main()
