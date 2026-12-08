# Park a worker session (tangentswarm #219)

This implements the methodology rule
[Park a worker session](https://github.com/tangentcode/methodology/blob/main/workflow.md#park-a-worker-session).
An idle Claude must not run. The code is `tangentswarm/parking.py`.

## When a card leaves In Progress

On a Project 6 board, swarm-webhook sees the `projects_v2_item` Status move and queues the
spool op `park`. The swarm-promoted daemon runs it outside swarm-workers.slice:

1. It finds the live Claude of the PR (a worktree of the repo on the PR head branch).
2. It waits up to 10 minutes until the Claude is idle: no child process other than MCP
   servers, an empty input box, no dialog, and a screen that stays the same for 10 s.
3. It writes the park row (session, pane, window, worktree, branch, repo, PR) first.
4. It sends `/exit` with tell_agent. Nothing is killed. If Claude was the top process of the
   pane, the pane is kept with `remain-on-exit` and gets a bash again (`respawn-pane`, no `-k`).
5. It types `claude --resume <session>` at the bash prompt without Enter.

A move back to In Progress, or any relay meanwhile, sets the intent to `wake`, and a park
that still waits stops.

Project 4 (platform) keeps its own park step in the cascade (`slots.park_ready`).

## Before work reaches a worker

These paths resume a parked worker first, then send: the Project 6 relay (`slots.tell_p6`:
Codex findings, comment forwarding, reject, answered, sendback), `slots.tell_worker`, the MCP
tool `tell_agent`, `swarm -c tell-agent`, `swarm-revive`, and a card move back to In Progress
(the spool op `park` with mode `wake`).

The wake clears the typed resume line (C-u, only when the line is exactly a resume line),
starts `claude --resume <session>` in its own scope in swarm-workers.slice (the swarm_parking
launch), and waits for the empty prompt.

## The record

`~/.local/state/swarm-flow/parked.tsv` (`SWARM_PARKED_RECORD`). Tab separated, append only,
one row per event: `at event session pane window cwd branch repo pr note`. The event is
`park`, `live` (Claude runs again) or `drop` (the Done cleanup removed the worktree). The last
row of a worktree tells its state. The first record, `~/var/claude-parked.tsv`, is read too.

    swarm-park --list                 the parked worker sessions
    swarm-park PANE [--wait S]        park one pane by hand
    swarm-park --wake PANE [TEXT]     resume one pane, then send TEXT

## Live workers and the cap

- The sanity check counts a parked session that can be resumed (its worktree and its
  transcript exist) as a live worker. An In Progress PR with no live Claude and no parked
  session is still `no-live-claude`.
- `SWARM_MAX_CLAUDES` counts only running Claude processes, so a parked session costs nothing.

## The backup pass

`swarm-park --idle` parks each Claude in the agents session that is idle for 15 minutes or
more (the same conditions as `~/bin/swarm-park-idle`, plus CPU near zero). The unit files are
`deploy/swarm-park-idle.service` and `.timer`. Exclusions: `~/.config/swarm-park-idle/exclude`.
