# Park a worker session (tangentswarm #219)

This implements the methodology rule
[Park a worker session](https://github.com/tangentcode/methodology/blob/main/workflow.md#park-a-worker-session).
An idle Claude must not run. The code is `tangentswarm/parking.py`.

## The rule: idle workers are shut down at once (tangentswarm #367)

A worker Claude never sits idle for more than a few seconds (Michal, 2026-12-07). When it is
idle at its prompt (it handed off, or it waits on Codex or a review), the swarm shuts it down
at once and resumes it on demand: when Codex, a review or an answer has something for it.
An idle session held about 300 MB on tcode.

- swarm-promoted runs the fast pass (`parking.fast_pass`) every 5 s (`SWARM_PARK_FAST_EVERY`).
  It looks only at Claudes in a worker worktree of a swarm repo (`~/ver/<repo>.<slug>`).
- A worker at its prompt is parked when all of these are true: no child process other than MCP servers,
  CPU near zero, no spinner ('esc to interrupt'), no background task in Claude's footer, an
  empty input box, no dialog, it started 60 s ago or more, and its screen stayed the same for
  10 s (`SWARM_PARK_FAST_IDLE`). Then the park checks the screen again for 3 s. So an idle
  worker is parked about 15 to 25 s after its last output.
- A worker that works (a spinner, a tool, a test, a background task) is never parked.
- `SWARM_PARK_FAST=0` turns the fast pass off. `swarm-park --fast [--dry-run]` runs one pass.

### The last screen

Before the `/exit`, every close of a worker saves its whole pane with colors
(`tmux capture-pane -e -p -S -`) in `~/srv/parked-screens/` (`SWARM_PARK_SCREENS`), where
the status page reads it (#368): `<window>-<YYYYmmdd>-<HHMMSS>.ansi`, and `<same key>.meta`
next to it, one `key=value` per line: `window`, `pane`, `worktree`, `session` (the Claude
session id), `parked` (ISO time), `ticket`, `pr`, `repo`, `branch`, `note`, `resume`. The park row names the screen file (the `ticket` and `screen` columns). A close that
cannot save the screen does not send `/exit`. This holds for the park step below, the
needs-input close and the merge cleanup (`agent_report.exit_idle`), and the platform park
(`slots._park`).

### Claude's exit menu (#366)

A Claude on Claude's 'Background work is running' menu is handled by the #366 rules below:
it is parked (the menu answered 'Exit and stop tasks') only when it runs nothing but
watchers, and its last screen is saved first, the same as for any park. The fast pass never
sends the menu alert; the backup pass does.

## When a card leaves In Progress

On a Project 6 board, swarm-webhook sees the `projects_v2_item` Status move and queues the
spool op `park`. The swarm-promoted daemon runs it outside swarm-workers.slice:

1. It finds the live Claude of the PR (a worktree of the repo on the PR head branch).
2. It waits up to 10 minutes until the Claude is idle: no child process other than MCP
   servers, an empty input box, no dialog, and a screen that stays the same for 10 s.
3. It writes the park row (session, pane, window, worktree, branch, repo, PR) first.
4. It saves the last screen (see above), then sends `/exit` with tell_agent. Nothing is killed. If Claude was the top process of the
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

`swarm-revive` feedback is free text (minbot or a human writes it). It gets the update method of
the PR's brief first (`updaterule.guard`, tangentswarm #774): for a platform PR an ask to
rebase on main becomes "merge origin/main", and for a Project 6 PR an ask to merge main becomes
"rebase on origin/main". A short note says not to stop and ask which one. A "do not rebase" or
"do not merge main" is left as it is. The swarm's own relays are not changed: they already name
the right method. Both briefs also say to follow their method when a later prompt says the other.

### A session with no park row (tangentswarm #592)

`claude --resume` works in a worktree where Claude ran, also when the swarm recorded no session.
So a park row is the first source of a session, and the transcripts of the worktree are the
second: `~/.claude/projects/<worktree path, each non-alphanumeric character as "-">/*.jsonl`.

- The Project 6 relay (`slots.tell_p6`), `swarm-revive <repo>#<N>`, the wake of a card that
  goes back to In Progress, and the idle sweep look for the worker window of the PR when no
  park row names it (`parking.adopt_of_pr`): a window of the agents session that runs a plain
  shell in the worktree of the PR, with no Claude, quiet for `SWARM_PARK_EXITED_QUIET` seconds.
  The newest transcript gives the session. The park row is written with the last screen, the
  same as a planned park, and the wake resumes that session. No fresh worker starts.
- A parked record in slots.json comes first too: such a worktree is not looked up this way.
- A platform PR: `swarm-revive <N>` takes the newest transcript when slots.json has no
  session (`slots.latest_session`). `swarm-resume` starts `claude --continue` in the worktree,
  which resumes the newest session there.
- The board (web/): a card whose window has no Claude and no park row shows `parked (found)`
  when the worktree has a transcript, with the session id in the tooltip. It shows `dead` only
  when there is no transcript.

### A park row of an older tmux server (tangentswarm #1013)

A new tmux server counts its pane ids from `%0` again. `tangentswarm/tmuxrecover.py` writes each
park row from before the start of the server again, with the same time and the pane id
`%gone-<session>`. No tmux has that id, so the wake opens a new window (as for a gone pane, #408).

## The record

`~/.local/state/swarm-flow/parked.tsv` (`SWARM_PARKED_RECORD`). Tab separated, append only,
one row per event: `at event session pane window cwd branch repo pr note ticket screen`
(an older row has no `ticket` and `screen`). The event is
`park`, `live` (Claude runs again) or `drop` (the Done cleanup removed the worktree). The last
row of a worktree tells its state. The first record, `~/var/claude-parked.tsv`, is read too.

    swarm-park --list                 the parked worker sessions (with the screen file)
    swarm-park --fast [--dry-run]     one fast pass: park every idle worker now
    swarm-park PANE [--wait S]        park one pane by hand
    swarm-park --wake PANE [TEXT]     resume one pane, then send TEXT

## Live workers and the cap

- The sanity check counts a parked session that can be resumed (its worktree and its
  transcript exist) as a live worker. An In Progress PR with no live Claude and no parked
  session is still `no-live-claude`.
- `SWARM_MAX_CLAUDES` counts every running Claude process of the user, busy or idle, on a ticket
  or not (the live slot too). A parked session has no process, so it costs nothing.

## The slice memory parker

`tangentswarm/swarm_parking.py` (until #214 the untracked `~/bin/swarm_parking.py`) holds the
tmux, /exit and launch mechanics that `slots`, `parking`, `launches` and `tslaunch` use, and
the memory parker of swarm-workers.slice:

    bin/swarm-park-slice --if-pressure [--need MB]   park longest-idle workers until there is room
    bin/swarm-park-slice WINDOW [--dry-run]          park one window
    bin/swarm-resume TARGET [MESSAGE_FILE]           resume a worker (window, PR, repo#N, slug)
    bin/swarm-resume --list                          the rows of ~/var/swarm-parked.tsv

A new shell window sorts the windows of the agents session (`sort_session_windows`). The sort
runs also while a client is attached. It then puts each attached client back on the pane it
showed, with `tmux switch-client -c <client tty> -t <pane id>`, and it logs a restore that
fails to stderr (#518). An untracked `~/bin/swarm_parking.py` is an old copy: a script that puts
`~/bin` first on `sys.path` runs that copy, not this module.

A parked row records the PR from the worktree: the PR in the window name code-PR-branch (when
the code is the worktree's repo code or a legacy product prefix), else gh in the worktree's own
repo for the branch, then the base of a -vN copy branch. It never asks a fixed repo.

## The backup pass

The fast pass is the main path for workers. `swarm-park --idle` parks each Claude in the agents session that is idle for 15 minutes or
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

## Claude's resume dialog (tangentswarm #476)

A resumed session can stop on Claude's dialog "This session is ... old and ... tokens"
(1. Resume from summary, 2. Resume full session as-is, 3. Don't ask again). Nothing
reaches it there, so the swarm answers it (`tangentswarm/resumedialog.py`):

- It is a blocking screen (`resume_dialog`), so the status views show the Claude as BLOCKED.
- `swarm-resume` and the wake answer it while they wait for the prompt. The relay
  (`tell_agent`) answers it before it types, then waits up to 30 s for the empty prompt.
  The pane watcher answers it on its next pass (class `resume`); a dialog that stays goes
  to swarmbot like a menu.
- The choice: "Resume full session as-is", so the worker keeps its own context, unless the
  session has more than `SWARM_RESUME_FULL_MAX_TOKENS` tokens (default 500000): then
  "Resume from summary". One answer at a time per pane: every caller holds the pane's lock
  file (`resumedialog.pane_lock`) across the read and the keys, so a second caller never types
  a stray digit into the resumed Claude. The screen is read again before each key. Each answer is an event
  `resume-dialog` in the event log, with the choice and why.
- The dialog does not show when `~/.claude.json` has `"resumeReturnDismissed": true` (what
  "Don't ask again" sets). That file is the user's global Claude config, which every Claude
  of the user writes, so the swarm does not change it. Set it by hand to turn the dialog off.

When a relay cannot reach a worker because of another menu, the not-ready note and the
stuck-worker alert name the menu, its options and the key it needs.
