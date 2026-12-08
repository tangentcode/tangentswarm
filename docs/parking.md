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

## The slice memory parker

`tangentswarm/swarm_parking.py` (until #214 the untracked `~/bin/swarm_parking.py`) holds the
tmux, /exit and launch mechanics that `slots`, `parking`, `launches` and `p6launch` use, and
the memory parker of swarm-workers.slice:

    bin/swarm-park-slice --if-pressure [--need MB]   park longest-idle workers until there is room
    bin/swarm-park-slice WINDOW [--dry-run]          park one window
    bin/swarm-resume TARGET [MESSAGE_FILE]           resume a worker (window, PR, repo#N, slug)
    bin/swarm-resume --list                          the rows of ~/var/swarm-parked.tsv

A parked row records the PR from the worktree: the PR in the window name code-PR-branch (when
the code is the worktree's repo code or a legacy product prefix), else gh in the worktree's own
repo for the branch, then the base of a -vN copy branch. It never asks a fixed repo.

## The backup pass

`swarm-park --idle` parks each Claude in the agents session that is idle for 15 minutes or
more (the same conditions as `~/bin/swarm-park-idle`, plus CPU near zero). The unit files are
`deploy/swarm-park-idle.service` and `.timer`. Exclusions: `~/.config/swarm-park-idle/exclude`.

## Claude's /exit menu (tangentswarm #366)

A worker that gets /exit while it holds a background task stops on Claude's menu
"Background work is running" (1. Exit and stop tasks, 2. Move to background and exit,
3. Stay). Nothing reaches it there, so the swarm handles it (`tangentswarm/exitmenu.py`):

- `swarm-tmux-status` and the Agents screen show such a Claude as BLOCKED, not idle. The
  sanity check reports it as `exit-menu`.
- The park step (`swarm-park`, the board-event park and the close after a report) answers
  the menu with "Exit and stop tasks" only when every process that the Claude still runs
  (MCP servers left out) is a watcher: a shell, `sleep`, `gh`, `timeout`, `tail` and the
  like (`exitmenu.WATCHERS`). It reads the menu and the processes again right before the
  key. It records the session first, the same as a park, so `swarm-resume` brings the
  worker back when work comes. A test, a build or a server is real work: then the menu is
  not answered.
- The backup pass answers a menu that stayed `SWARM_EXIT_MENU_WAIT` seconds (default 120).
  When a Claude is on the menu for `SWARM_EXIT_MENU_ALERT` seconds or more (default 300)
  and the pass did not close it, the board owner gets one alert for that spell through the
  stall channel (`stall.send`, kind `exit-menu`). A failed alert is tried again on the next
  pass.
