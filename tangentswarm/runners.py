"""One rulebook for every worker runner (tangentswarm #190): the lines that differ for a cloud
agent, each kept next to the local line it replaces.

Michal 2026-12-03: cloud agents follow the same rules as the local Claudes. A cloud agent (the
Cursor cloud worker of tangentswarm #188) gets the exact text the swarm builds for a local
Claude: launcher.brief_text() for the brief, and the same follow-up relays (flow, webhook, gate
relays). for_runner() swaps only the lines below, which cannot apply on a cloud VM: the
swarm-agent report_status tool, the tmux window and ~/bin/test-slot. Change a rule in its one
place and both kinds of worker get it. Screenshots need no swap: a cloud agent can push the
swarm-shots branch, so SHOTS_RULE works for it as written.
"""
from . import localcfg

LOCAL, CLOUD = 'local', 'cloud'
RUNNERS = (LOCAL, CLOUD)

# A cloud agent has no swarm MCP server. The swarm reads its state through the Cursor API: a
# finished run with a pushed head is done; a final message whose first line is NEEDS-INPUT is a
# question for Michal.
CLOUD_DONE = ("push your commits and end your run; the swarm sees that your run finished "
              "and hands off the PR")
CLOUD_ASK = ("end your run with the question as your final message, with NEEDS-INPUT as its "
             "first line")

# tangentswarm #53: a local worker tells the swarm its state over MCP HTTP (swarm-agent), not by
# leaving a screen for the watchdog to read. launcher.REPORT_RULE is this text. tangentswarm #475:
# a session that swarm-resume brought back (claude --resume / --continue) may have no swarm-agent
# server; the user-scope tangentswarm server (worker_mcp: handoff, needs_input) loads in every
# Claude, fresh or resumed, so the text names it as the next way.
REPORT_RULE = (
    "Report your state to the swarm with the report_status tool of the swarm-agent MCP server "
    "(HTTP): pr={pr}; window is your tmux window name (tmux display-message -p '#W'). "
    "state='done' when your work is committed and pushed (the swarm hands off the PR and closes you "
    "with /exit; the window stays); report done also when you changed nothing (a finding you found "
    f"already fixed): your pushed head is reviewed again; 'needs-input' with question='...' when only {localcfg.HUMAN} can decide (the "
    "question goes on the ticket and you are closed until he answers), 'blocked' with message='...' "
    "when you cannot go on, 'working' with message='...' for progress. End your turn right after "
    "done or needs-input. If report_status is missing (a session that swarm-resume brought back, "
    "or a worker with only the tangentswarm MCP server), use the tangentswarm MCP server: handoff "
    "for done, needs_input(pr, question) for a question. If both are missing, push and stop: the "
    "Stop hook is the fallback.")

# tangentswarm #746 (Michal 2026-12-20): worker test runs are ultra-targeted. Merging and the
# Merge Queue run the full checks, so the brief and every rework relay say this one line, and no
# relay asks for test counts (a count makes a worker rerun whole groups).
TEST_RULE = ("Run only the exact test files you add or change, through ~/bin/test-slot, never the "
             "whole suite.")

# tangentswarm #909: three workers ended a turn on "I do not need a decision from Michal" while
# their tests waited for the slot, and the cards went to Needs Input.
SLOT_RULE = ("A wait for the test slot is not a reason to stop or to report, and it is not a question: wait until "
             "the run ends, then go on.")
NO_DECISION_RULE = "Do not write about decisions that you do not need."

# (local text, cloud text). {pr} is the PR number. Each local text must appear word for word in
# the text it is for (tests/test_runners.py checks every pair against the real brief and relay).
SWAPS = (
    (REPORT_RULE,
     "Report your state to the swarm through your run (PR #{pr}): you are a cloud agent, with no "
     "swarm MCP server and no tmux window. When your work is committed and pushed, " + CLOUD_DONE + "; "
     "do that also when you changed nothing (a finding you found already fixed): your pushed head is "
     f"reviewed again. When only {localcfg.HUMAN} can decide, " + CLOUD_ASK + " (the question goes on the ticket and "
     "the swarm sends you his answer as a follow-up). When you cannot go on, end your run with BLOCKED "
     "and the reason as the first line of your final message."),
    # launcher.brief_text: a choice only Michal can make
    ("call report_status(state='needs-input', pr={pr}, window=<your window>, question='<the "
     "question>') (or needs_input(pr, question) of the tangentswarm MCP server) and end your turn",
     CLOUD_ASK),
    (f"Never ask {localcfg.HUMAN} in your pane.", f"Never ask {localcfg.HUMAN} any other way."),
    # launcher.brief_text: tests
    (TEST_RULE,
     "Run only the exact test files you add or change, with the repo's own test command on your "
     "VM, never the whole suite."),
    (SLOT_RULE, "Wait until your test run ends, then go on."),
    # launcher.brief_text: the last step
    ("call report_status(state='done', pr={pr}, window=<your window>) and end your turn.",
     CLOUD_DONE + "."),
    # webhook.ROOT_CAUSE (the Codex and CI relays)
    ("still call report_status(state='done') (or handoff of the tangentswarm MCP server).",
     "still " + CLOUD_DONE + "."),
)


def for_runner(text, runner=LOCAL, pr=''):
    """text as the given runner gets it: unchanged for a local worker; for a cloud agent each
    local line of SWAPS is replaced by its cloud line."""
    if runner not in RUNNERS:
        raise ValueError(f"unknown runner {runner!r}: one of {', '.join(RUNNERS)}")
    if runner == LOCAL:
        return text
    for local, cloud in SWAPS:
        text = text.replace(local.format(pr=pr), cloud.format(pr=pr))
    return text
