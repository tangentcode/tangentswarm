"""Which coding agent works an issue (tangentswarm #231): the agent:<name> label, the launch
line and the refusal per agent, and swarm-agents report (results per agent).

Michal 2026-12-05 9:52 PM ET: every worker is a Claude today; he wants to test Muse and Gemini
as workers, in a controlled way, and compare them with Claude.

  from_labels()  an issue label picks the agent: agent:muse, agent:gemini (agent:claude is
                 allowed). Michal confirmed these three names on 2026-12-07 (PR #240). No label is Claude. Two agent labels, or an agent:<name> the swarm
                 does not know, is an UnsupportedAgent error: the launch makes nothing.
  problems()     why the swarm cannot run that agent as a worker on this host. A worker must
                 launch, take the brief line and tell-agent (a verified prompt detector), ask
                 Michal and report done (the tangentswarm MCP server), and be closed and
                 resumed for a Needs Input answer (agent_report sends /exit, swarm-revive
                 runs claude --resume). refuse() raises with every problem, so the launcher
                 refuses the agent with a clear error and starts nothing.
  scoped_argv()  the launch line of an agent in its own scope in swarm-workers.slice (the same
                 scope as swarm_parking.scoped_command gives Claude).
  report()       per agent: PRs started, merged, Codex rounds to a pass, Needs Input count,
                 hours from the worker start to Auto Review, abandoned and reworked PRs.

    swarm-agents report [--days 30] [--repo R ...] [--json]
    swarm-agents check AGENT                          print why AGENT is refused, if it is
"""
import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime

from . import board, gqlmeter, localcfg

LABEL_PREFIX = 'agent:'
DEFAULT = 'claude'
AGENTS = ('claude', 'muse', 'gemini', 'codex')  # the agents a label may name; registry.REGISTRY knows how to start each
LABELS = {f'{LABEL_PREFIX}{a}': a for a in AGENTS}
CLOUD_LABEL = 'cloud'  # tangentswarm #1030: the worker runs in the cloud of its agent's vendor
AGENT_FIELD = 'Agent'  # the Project field that names the agent; the agent:<name> labels are the fallback
CLOUD_AGENTS = ('codex', 'claude')  # the agents that cloudworkers can start in their cloud
CURSOR = 'cursor'  # the cloud worker of tangentswarm #188: no label picks it, a cloud launch does

REPORT_REPOS = board.REPOS  # tangentswarm #220: every configured board's repos
SLICE = 'swarm-workers.slice'
RUNTIME_DIR = f'/run/user/{os.getuid()}'  # as swarm_parking.RUNTIME_DIR: systemd-run --user needs it in the daemon


class UnsupportedAgent(RuntimeError):
    """The issue asks for an agent the swarm cannot run: the launch makes nothing."""


class NotSetUp(UnsupportedAgent):
    """The card asks for a known agent whose route is not set up here (tangentswarm #1030): it stays in
    Backlog with one comment. It is not a failed launch."""


def _name(label):
    return (label.get('name') if isinstance(label, dict) else label) or ''


def from_labels(labels):
    """The agent the labels pick (default Claude). Raises UnsupportedAgent for two agent labels
    or an unknown agent:<name>."""
    picked = sorted({_name(x).strip().lower()[len(LABEL_PREFIX):] for x in labels or ()
                     if _name(x).strip().lower().startswith(LABEL_PREFIX)})
    if not picked:
        return DEFAULT
    if len(picked) > 1:
        raise UnsupportedAgent(f"the issue has {len(picked)} agent labels ("
                               + ', '.join(LABEL_PREFIX + p for p in picked) + "): keep one")
    agent = picked[0]
    if agent not in AGENTS:
        raise UnsupportedAgent(f"{LABEL_PREFIX}{agent} names no agent the swarm knows; the labels are "
                               + ', '.join(LABELS))
    return agent


def is_cloud(labels):
    """True when one of the labels is the `cloud` label: the work runs in a cloud."""
    return any(_name(x).strip().lower() == CLOUD_LABEL for x in labels or ())


def field_is_cloud(field):
    """True when the Agent field itself names the cloud, for example "codex-cloud" (tangentswarm #1054)."""
    return bool(re.search(r'\bcloud\b', str(field or '').replace('_', ' '), re.I))


def route(labels, field=None):
    """(agent, cloud) that a card asks for (tangentswarm #1030, methodology #456): the Agent field when
    it is set, else the agent:<name> label, else Claude; cloud is the `cloud` label. Raises
    UnsupportedAgent for a name the swarm does not know."""
    labels = list(labels or ())
    cloud = is_cloud(labels)
    f = str(field or '').strip().lower()
    if f and f not in AGENTS:
        raise UnsupportedAgent(f"the {AGENT_FIELD} field is {field!r}, which names no agent the swarm knows; "
                               f"the agents are {', '.join(AGENTS)}")
    return (f or from_labels(labels)), cloud


def is_local_default(labels, field=None):
    """True for a card of the board's default worker, a local Claude: the only cards that the local
    pickup takes (tangentswarm #1029). A name that the swarm does not know, or two agent labels, is
    not a local Claude."""
    try:
        return route(labels, field) == (DEFAULT, False)
    except UnsupportedAgent:
        return False


def not_set_up(agent, cloud, b, repo, local=None):
    """Why the worker that a card of board b asks for cannot start, or None (tangentswarm #1030).
    local(agent): the problems of a local worker (tests)."""
    if not cloud:
        why = [] if agent == DEFAULT else (local or problems)(agent)
        return f"the local route of {agent} is not set up yet: {'; '.join(why)}" if why else None
    if agent == 'gemini':
        return "the cloud agent of Gemini (Jules) shuts down on 2026-12-31, so there is no cloud route for gemini"
    if agent not in CLOUD_AGENTS:
        return f"there is no cloud route for {agent}"
    if not (b and b.cloud_env_for(repo, agent)):
        return f"the swarm config names no {agent} cloud environment for {repo} (cloud_env of its board)"
    return None


def label_of(agent):
    return f'{LABEL_PREFIX}{agent}'


def _installed(agent):
    from . import registry
    return registry.resolve_binary(agent) is not None


def _verified(agent):
    from . import registry
    return registry.REGISTRY[agent].adapter == 'full'


def has_swarm_mcp(agent, run=subprocess.run):
    """True when `<agent> mcp list` names the tangentswarm MCP server."""
    from . import registry
    path = registry.resolve_binary(agent)
    if not path:
        return False
    try:
        r = run([path, 'mcp', 'list'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and 'tangentswarm' in (r.stdout or '')


# Claude-only steps of a worker's life, kept in one place. Each one is a problem for every
# other agent until its step can serve that agent.
CLAUDE_ONLY = (
    ("revive: a Needs Input answer closes the worker with /exit and resumes it with "
     "`claude --resume` (agent_report, swarm-revive); there is no resume for {agent}"),
)


def problems(agent, installed=_installed, verified=_verified, mcp=has_swarm_mcp):
    """[why] the swarm cannot run agent as a worker on this host; [] when it can."""
    if agent not in AGENTS:
        return [f"{agent!r} is not a worker agent; the agents are {', '.join(AGENTS)}"]
    if agent == DEFAULT:
        return []
    out = []
    if not installed(agent):
        out.append(f"launch: {agent} is not installed on this host")
    if not verified(agent):
        out.append(f"tell: the prompt detector of {agent} is not verified (registry adapter is not 'full'), "
                   "so the brief line and tell-agent cannot know when its prompt is empty")
    if installed(agent) and not mcp(agent):
        out.append(f"needs_input and handoff: {agent} has no tangentswarm MCP server (`{agent} mcp list`), "
                   f"so it cannot ask {localcfg.HUMAN} or report done")
    out += [c.format(agent=agent) for c in CLAUDE_ONLY]
    return out


def refuse(agent, **kw):
    """Raise UnsupportedAgent with every problem of agent; return None when the swarm can run it."""
    why = problems(agent, **kw)
    if why:
        raise NotSetUp(f"the swarm cannot run {agent} as a worker yet: " + '; '.join(why))


def scoped_argv(agent, window, unique):
    """(argv, unit): agent's launch line in its own scope in SLICE, with the registry's fixed
    binary and flags. Claude keeps swarm_parking.scoped_command (its own line)."""
    from . import registry
    unit = f"swarm-{window}-{unique}"
    return ([f'XDG_RUNTIME_DIR={RUNTIME_DIR}', 'systemd-run', '--user', f'--slice={SLICE}', '--scope',
             f'--unit={unit}', '--', *registry.launch_argv(agent)], unit)


# ---------------------------------------------------------------------------
# swarm-agents report

SENDBACK = 'sendback'  # tangentswarm #275: webhook do_reject/do_sendback saw a PR sent back to In Progress
START = 'worker-start'  # one row each time a launcher sees the worker agent run in its pane


def log_start(pr, repo, agent, source, now=None):
    """The worker of PR pr runs from now (Codex on PR #240: the report measures the time to
    Auto Review from here, not from the draft PR, which may wait on a memory hold)."""
    from . import eventdb
    try:
        eventdb.store().add_event(source, START, action=agent, pr=int(pr), repo=repo, detail={'agent': agent},
                                  now=now)
    except Exception:
        pass

def _rows_of(pr, repo, rows):
    """The event rows of PR pr of repo. A row with no repo is platform's (codexrounds keeps
    platform's old form) or, for a card move, the board's only repo."""
    b = board.for_repo(repo)
    out = []
    for r in rows:
        if r.get('pr') != pr:
            continue
        rrepo = r.get('repo')
        if rrepo is None and r.get('event') == 'move':
            d = json.loads(r.get('body') or '{}')
            ok = d.get('board') == b.number and len(b.repos) == 1
        else:
            ok = (rrepo or board.PLATFORM_REPO) == repo
        if ok:
            out.append(r)
    return out


def pr_stats(pr, repo, rows):
    """{agent, merged, abandoned, reworked, needs_input, rounds_to_pass, hours_to_auto} of one PR,
    or None when no worker started for it (a PR opened by hand, or a draft whose start is still
    held: Codex on PR #240, a PR alone does not show that an agent ran). The agent is the one its
    first worker-start row names, not its labels. rounds_to_pass is None while Codex has not passed
    a head; hours_to_auto is None before the card reached Auto Review after the start."""
    from .codexrounds import RESULT, ROUND
    mine = _rows_of(pr['number'], repo, rows)
    first = next((r for r in mine if r.get('event') == START), None)
    if first is None:
        return None
    rounds = [r for r in mine if r.get('event') == ROUND]
    heads = {json.loads(r.get('body') or '{}').get('head'): i + 1 for i, r in enumerate(rounds)}
    # A result row names its repo (tangentswarm #273); an older row with no repo belongs to this PR
    # when its head is one of its rounds. codexrounds.result logs a round for a head that Codex
    # reviewed with no round row (a worker's own "@codex review"), so that head is in heads too.
    clean = [heads[d.get('head')] for r in rows if r.get('event') == RESULT and r.get('pr') == pr['number']
             and r.get('repo') in (None, repo)
             for d in [json.loads(r.get('body') or '{}')] if d.get('status') == 'clean' and d.get('head') in heads]
    moves = [r for r in mine if r.get('event') == 'move' and not r.get('error')]
    auto = [r['received'] for r in moves if r.get('action') == board.AUTO_REVIEW]
    start = first['received']
    auto_after = [t for t in auto if t >= start]
    reworked = any(r.get('action') == board.IN_PROGRESS and r['received'] > auto[0] for r in moves) if auto else False
    # tangentswarm #275: a send-back from Human Review or Ready (webhook do_reject, do_sendback)
    # writes no move row: the card had moved already. Its own row counts as rework.
    reworked = reworked or any(r.get('event') == SENDBACK and not r.get('error') for r in mine)
    return dict(agent=first.get('action') or 'unknown', merged=bool(pr.get('mergedAt')),
                abandoned=pr.get('state') == 'CLOSED' and not pr.get('mergedAt'), reworked=reworked,
                needs_input=sum(1 for r in moves if r.get('action') == board.NEEDS_INPUT),
                rounds_to_pass=min(clean) if clean else None,
                hours_to_auto=round((auto_after[0] - start) / 3600, 1) if auto_after else None)


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.mean(xs), 1) if xs else None


def _median(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def report(prs, rows):
    """[{agent, started, merged, rounds_to_pass, needs_input, hours_to_auto, abandoned, reworked}],
    one per agent, Claude first, over the PRs a worker started for. prs: [(repo, PR dict from gh
    pr list)]; rows: event DB rows.
    rounds_to_pass is the mean over the PRs Codex passed; hours_to_auto the median."""
    by = {}
    for repo, pr in prs:
        s = pr_stats(pr, repo, rows)
        if s is None:
            continue
        by.setdefault(s['agent'], []).append(s)
    order = [a for a in AGENTS if a in by] + sorted(a for a in by if a not in AGENTS)
    return [dict(agent=a, started=len(by[a]), merged=sum(s['merged'] for s in by[a]),
                 rounds_to_pass=_avg(s['rounds_to_pass'] for s in by[a]),
                 needs_input=sum(s['needs_input'] for s in by[a]),
                 hours_to_auto=_median(s['hours_to_auto'] for s in by[a]),
                 abandoned=sum(s['abandoned'] for s in by[a]), reworked=sum(s['reworked'] for s in by[a]))
            for a in order]


def fetch_prs(repos, days, now=None, run=gqlmeter.run):
    """[(repo, PR dict)] of the PRs created in the last days days (gh pr list)."""
    now = time.time() if now is None else now
    since = datetime.fromtimestamp(now - days * 86400).strftime('%Y-%m-%d')
    out = []
    for repo in repos:
        r = run(['gh', 'pr', 'list', '-R', repo, '--state', 'all', '--limit', '500', '--search',
                 f'created:>={since}', '--json', 'number,state,createdAt,mergedAt'],
                capture_output=True, text=True, timeout=120)
        if r.returncode:
            raise RuntimeError(f"gh pr list -R {repo}: {(r.stderr or r.stdout).strip()[:200]}")
        out += [(repo, pr) for pr in json.loads(r.stdout or '[]')]
    return out


def event_rows(store=None):
    from . import eventdb
    from .codexrounds import RESULT, ROUND
    return (store or eventdb.store()).rows("stage='event' AND event IN ('move', ?, ?, ?, ?)",
                                           (ROUND, RESULT, START, SENDBACK))


COLUMNS = (('agent', 'agent'), ('started', 'started'), ('merged', 'merged'),
           ('rounds_to_pass', 'codex rounds to pass'), ('needs_input', 'needs input'),
           ('hours_to_auto', 'h to auto review'), ('abandoned', 'abandoned'), ('reworked', 'reworked'))


def format_report(lines):
    if not lines:
        return 'no PRs in the window'
    table = [[h for _, h in COLUMNS]] + [['-' if x[k] is None else str(x[k]) for k, _ in COLUMNS] for x in lines]
    widths = [max(len(r[i]) for r in table) for i in range(len(COLUMNS))]
    return '\n'.join('  '.join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in table)


def main(argv=None, fetch=fetch_prs, rows=event_rows, out=print):
    ap = argparse.ArgumentParser(prog='swarm-agents', description=__doc__.split('\n', 1)[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    rp = sub.add_parser('report', help='results per agent')
    rp.add_argument('--days', type=float, default=30)
    rp.add_argument('--repo', action='append', help=f"repo (repeatable; default {', '.join(REPORT_REPOS)})")
    rp.add_argument('--json', action='store_true')
    cp = sub.add_parser('check', help='why the swarm refuses an agent, if it does')
    cp.add_argument('agent')
    a = ap.parse_args(argv)
    if a.cmd == 'check':
        why = problems(a.agent)
        out('\n'.join(why) if why else f"{a.agent}: the swarm can run it as a worker")
        return 1 if why else 0
    lines = report(fetch(a.repo or REPORT_REPOS, a.days), rows())
    out(json.dumps(lines, indent=2) if a.json else format_report(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
