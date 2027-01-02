<img width="2300" height="1362" alt="image" src="https://github.com/user-attachments/assets/8bdd8260-9f16-4a8c-9805-76ea03e7884c" />

# TangentSwarm

TangentSwarm checks out each branch of a Git repository into its own directory and opens a tmux session for it, with the programs and pane layout you configure.

The idea is to give each branch its own AI agent, such as Claude Code or OpenAI Codex.

## Features

- Clones repositories and checks out branches
- Opens a tmux session per branch with the same layout each time
- Manages branches across several repositories
- Runs the programs you configure in windows and panes
- Assigns each branch its own port
- Runs initialization commands for new repositories
- Substitutes the branch's port into commands
- Saves the configuration between runs
- Names each session port/branch

## Installation

tangentswarm is a Python package (Python 3.10+, tmux required):

```sh
pip install .                     # or: pip install 'git+https://github.com/tangentstorm/tangentswarm'
pip install '.[cloud]'            # optional: Claude Code cloud sessions (Playwright + websockets)
playwright install chromium       # ...plus a browser for the cloud extra
```

This installs four commands:

- `swarm`, the branch and tmux launcher described below, plus the agent tools ported
  from scialect (see [Agents and the swarm state machine](#agents-and-the-swarm-state-machine)).
- `swarm-mcp`, an MCP server for tmux, agents and cloud sessions (see [MCP server](#mcp-server)).
- `swarm-hub`, the message queue agents report to, and `swarm-agent`, the MCP server agents
  use to reach it (see [swarm-agent](#swarm-agent-the-agents-own-mcp-server)).
- `swarm-api`, the Swarm status API for the control panel (see
  [swarm-api](#swarm-api-the-swarm-status-api-tangentswarm-24)).

## Usage

```bash
# Simple usage with default repository
swarm <branch-name>

# Specify repository and branch
swarm <repo-name> <branch-name>

# View status of all branches
swarm -c status
```

## Configuration

TangentSwarm keeps its configuration in `~/.swarm.yaml` in your home directory. The file holds the repositories, the port for each branch, the programs to run, initialization commands and environment variables. Because it lives in your home directory, the status command works from any directory.

Example configuration:

```yaml
# Global swarm configuration
.swarm:
  root: ~/projects  # Root directory for all branch directories

git@github.com:username/repo:
  branches:
    main: 5000
    feature1: 5010
    feature2: 5020
    # Branch with custom environment variables
    custom-branch:
      port: 5030
      env:
        APP: custom
        DEBUG: 1
  # Repository-level environment variables (applied to all branches)
  env:
    APP: default
    NODE_ENV: development
  programs:
    - 'codex'
    - '| npm run dev --port=${PORT}'
    - '~ python api/server.py --port=${PORT+1}'
  init:
    - 'npm install'
    - 'pip install -r requirements.txt'
```

### Configuration fields

- `.swarm` holds global options.
  - `root` is the directory where swarm creates the branch directories, such as `~/projects`.
- `branches` maps each branch name to a port number or a dictionary.
  - The short form is `branch_name: port_number`.
  - The long form adds environment variables: `branch_name: { port: port_number, env: { KEY: VALUE } }`.
- `env` sets repository-level environment variables for all programs and initialization commands.
- `programs` lists the commands to run.
  - The first command always runs in the initial window.
  - Each later command's sigil decides whether it gets a new window or a split.
- `init` lists the commands to run when swarm sets up a new repository.

### Environment variables

You can set environment variables for a repository and for a branch:

1. Repository-level variables apply to all branches.
2. A branch-level variable overrides a repository-level one with the same name.
3. All commands in `programs` and `init` see these variables.

Example:

```yaml
git@github.com:username/repo:
  branches:
    # Simple branch with just a port
    main: 5000
    # Branch with custom environment
    dev:
      port: 5010
      env:
        APP: developer
        DEBUG: 1
  # Repository-level environment
  env:
    APP: default
    NODE_ENV: development
  programs:
    - 'codex'
    - '| APP=${APP} npm run dev --port=${PORT}'
```

In this example:
- The `main` branch gets `APP=default` and `NODE_ENV=development`.
- The `dev` branch gets `APP=developer` (overriding the repository value), `DEBUG=1` and `NODE_ENV=development`.

### Session naming

Each tmux session name has the port number and the branch name:
```
PORT/branch_name
```

For example:
- `5000/main`
- `5010/feature-branch`

The `main` branch uses the repository name in place of `main`. The tmux session list then shows each branch's port.

### Command sigils

Each command in the `programs` list can start with a sigil, a one-character prefix:

- `*` creates a new window. This is the default when there is no sigil.
- `|` creates a horizontal split (side by side).
- `~` creates a vertical split (one above the other).
- `@` runs a tmux command against this session, such as `@ next-window`.
- `!` runs the command directly, outside tmux. Use it for one-off commands such as setting the status.

Examples:
```yaml
programs:
  - 'codex'                                  # First pane of initial window
  - '| vite --port=${PORT}'                  # Horizontal split (side by side)
  - '~ python api/server.py --port=${PORT+1}' # Vertical split in the second pane
  - '* npm test'                             # New window
  - '@ next-window'                          # Run tmux command against session
  - '! echo "Working on feature X" > .swarm-status'  # Set status (runs directly)
  - '! make build'                           # Run command outside of tmux
```

To switch to the next window after setup, add `@ next-window` to the list.

### Port variables

Commands can use these variables:
- `${PORT}` becomes the branch's port number.
- `${PORT+n}` becomes the branch's port plus n, where n is a digit from 0 to 9.

Example:
```yaml
programs:
  - 'codex'
  - '| vite --port=${PORT}'
  - '~ flask run --port=${PORT+1}'
```

If the branch's port is 5000, this runs:
- `codex` in the first pane
- `vite --port=5000` in a horizontal split
- `flask run --port=5001` in a vertical split of the second pane

## How it works

1. TangentSwarm checks whether the branch is in the configuration file.
2. If it is not, swarm assigns it a new port and adds it to the configuration.
3. It creates the branch's worktree `<root>/<repo>.<branch>` if there is none, cloning the
   plain checkout `<root>/<repo>` first if it is missing (see [One worktree per agent](#one-worktree-per-agent)).
4. It fast-forwards the plain checkout and checks out the branch in the worktree.
5. For a new repository, it runs the initialization commands, and asks whether to continue if one fails.
6. It creates a tmux session with the layout the sigils describe.
7. It starts the configured programs, with the port variables filled in.
8. It attaches to the tmux session.

## Default setup

When the commands have no sigils, TangentSwarm creates a new window for each one:

1. The initial pane runs the first command (`codex` by default).
2. Window 1 runs the second command.
3. Window 2 runs the third command.

## Branch status

The status command lists your branches and their sessions:

```bash
swarm -c status
```

It works as an interactive session picker:

1. It lists inactive repositories and branches, which have no local directory.
2. It lists active branches that have a directory but no tmux session.
3. It numbers every tmux session, including ones swarm did not create.
4. You press a session's number to switch to it.

Each session shows its full name, which includes the port for sessions swarm created, and the text of its `.swarm-status` file if there is one.

### Status files

Put a `.swarm-status` file with one line of text in the root of a branch directory:

```
Working on feature X
```

`swarm -c status` shows that line next to the branch, so you can note what you are working on in each branch.

## Tips

- Each repository in the config file can have its own programs and layout.
- Put setup steps such as `npm install` in `init`.
- Use port variables so each branch's services listen on that branch's ports.
- Inside tmux, TangentSwarm switches to the new session instead of nesting one.
- `tmux ls` lists all running sessions with their port numbers.
- `set -g status-left-length 50` gives the session name more room in the status bar.
- Add `bind s choose-tree -s -O name` to your `~/.tmux.conf` to sort sessions by name when you press `<prefix> s`. Swarm names start with the port, so this sorts them by port.
- To use swarm's status command as the tmux session chooser, add this to your `~/.tmux.conf`:
  ```
  bind-key s run-shell "tmux split-window -p 70 'swarm -c status'"
  ```
  Use the full path to `swarm` if tmux can't find it. The config is in `~/.swarm.yaml`, so this works from any directory.
- To put a session at the top of the sorted list, rename it with `<prefix> : rename-session *important-session`. `*` sorts before digits. Most other characters that sort before digits are not allowed in tmux session names.


## Requirements

- Python 3.10+
- tmux
- Git
- PyYAML, `mcp` (>=2.3), PyJWT, uvicorn (installed by pip)
- For the optional `[cloud]` extra, Playwright (plus `playwright install chromium`) and websockets

## Tests

Run the suite with `~/.venvs/swarm-tmux/bin/python -m pytest`. Tests use no network: they use the
fakes in `tests/`.

**No test may hardcode a configuration value** (Michal, 2026-12-07, tangentswarm #321). The
Project 6 worker cap, the Claude caps, the memory floors, the slot counts, the Merging target and
the timeouts are config (`SWARM_*` settings, read at import). A test reads the configured value
(for example `p6cap.LIVE_TARGET - 2` for "two free slots"), or sets it with
`monkeypatch.setattr(...)` and asserts on what it set. A config change on the host must never
break an unrelated test.

`tests/conftest.py` drops every `SWARM_*` and `TANGENTSWARM_*` setting of the caller before any
import (#360). `TANGENTSWARM_TEST_KNOBS` sets chosen knobs to other values for one run:

```bash
TANGENTSWARM_TEST_KNOBS='SWARM_P6_LIVE_TARGET=10,SWARM_MAX_CLAUDES=13' ~/.venvs/swarm-tmux/bin/python -m pytest
```

The deploy's test run (`tangentswarm.deploy`) always sets `TANGENTSWARM_TEST_KNOBS` to
`deploy.TEST_KNOBS`: values that are neither the defaults nor the live ones
(`SWARM_DEPLOY_TEST_KNOBS` overrides the list). A local run keeps the defaults, so both sides
run, and a test that assumes a default fails at review time, not at the next deploy.

**No test may reach the real `gh`, `minbot` or `sudo`** (tangentswarm #470). `tests/realcalls.py`
puts shims for the three first on `PATH` (a child process gets them too) and makes `Popen`
refuse the real programs by path. A refused call fails the test that made it; a fake `gh` that
a test writes in its `tmp_path` still runs. **No test may leave a thread running**: a leftover
thread makes every later `os.fork()` a fork of a threaded process, which can deadlock the child.
A test that starts a hub or a server stops it in its teardown (`tests/hubthread.py`).

**No test may write the live swarm state** (tangentswarm #530). The autouse fixture
`isolated_state` in `tests/conftest.py` points every state path (board snapshot, events DB,
slots, locks ...) at `tmp_path`. `tests/liveguard.py` refuses each write under the real home
directory of the run while a test runs (outside the checkout, the Python prefix and the temp
dir), and fails the test that made it. Never call `monkeypatch.undo()`: it undoes that
isolation too. Use `monkeypatch.context()` for a scoped patch, or set the attribute back.

**No test may read the real `config.toml`** (tangentswarm #952). The suite runs with
`config.example.toml`; a test that needs other values writes its own config with the `cfg` fixture.
`tests/liveguard.py` refuses each open of the real file, also while the test modules are imported,
and the run fails.

The deploy's test run has a hard timeout (`SWARM_DEPLOY_TEST_TIMEOUT`, 900 s) and a per-test
timeout (`SWARM_DEPLOY_PER_TEST_TIMEOUT`, 300 s): `tests/testwatch.py` writes the running test to
a file, and the deploy dumps the stacks, kills every process of the run, and names the test.
A timeout is retried by the next deploy pass until `SWARM_DEPLOY_TIMEOUT_TRIES` (2) runs of the
sha timed out. A run that a signal ended has its own count, `SWARM_DEPLOY_SIGNAL_TRIES` (5): the signal
comes from outside the suite, so it does not use up the tries of a hang (#1025).

**A deploy by hand with no test run (#1025).** When a sha must go live now, or has no automatic try left:

```sh
swarm-deploy start --sha FULL_SHA --skip-tests   # in its own unit; `run` instead of `start`: in this shell
```

The sha must be the current `origin/main`. The unit check and the rollback stay. It does not wait for a
deploy that waits for the test lock; that deploy then finds the sha live and changes nothing. The log row
has `tests=skipped`. The hourly full run still tests `main`.

## Package layout

```
tangentswarm/
  cli.py           swarm CLI + subcommand dispatch
  tmux.py          tmux wrappers (argv lists only; structured list_sessions/list_panes)
  git.py           git helpers
  worktrees.py     one worktree per agent: layout, sync, .swarm.yaml, spawn/list/remove
  mcp_server.py    swarm-mcp (stdio, or Streamable HTTP with OAuth or an API key)
  status_client.py read-only client of the status page API (board and status tools of swarm-mcp)
  agent_mcp_server.py  swarm-agent: agents' message tools (stdio, or one shared HTTP server)
  falsequestion.py releases a card whose Needs Input question is only a status report (#909)
  settledq.py      finds and records the answer to a question that holds a PR in Auto Review (#976, #1053)
  agent_report.py  report_status: agent done / needs-input / blocked reports and the swarm's actions
  http_app.py      Streamable HTTP app + auth wiring shared by swarm-mcp and swarm-agent
  queue/           swarm-hub: SQLite message queue, its HTTP server and client
  auth.py          OAuth resource server + optional built-in authorization server
  auth_cli.py      swarm auth ...
  agents.py        agent detection, prompt-empty detection, space probe, tell/wait
  workers.py       workers.jsonl / known-agents.jsonl
  local_status.py  swarm status table          (scialect local-status)
  tell_worker.py   state-machine handoffs      (scialect tell-worker)
  local_step.py    propose/run next handoff    (scialect local-step)
  for_all.py       run a command in every worker dir (scialect for-all)
  rule_deps.py     `uses:` closure of prompt guides (scialect rule-deps)
  swarm_state.py   swarm-status deltas         (scialect swarm.mts)
  methlab.py       Meth Lab: fake GitHub, delivery replay, live sandbox guard
  testslot.py      test-slot: the host's test/browser slot, its leases and their sweep (bin/test-slot)
  mergesuite.py    the deploy's test suite on a PR head merged onto main, before the merge (#977)
  suiteparts.py    the unit set and the full set of that suite, its parallel parts and its passes (#1003, #1026)
  hourlyci.py      every test of tangentswarm main, once an hour, and its report (#1026)
  fetchretry.py    run a git fetch again after a ref-lock race with another worktree's fetch (#916)
  selfparked.py    act on an In Progress card whose worker stopped by itself, and tell SwarmBot (#928)
  tmuxrecover.py   make a lost tmux server and agents session again, and wake their workers (#1013)
  scopereap.py     kill the processes a dead worker left in its scope in swarm-workers.slice (#552)
  ghhelper.py      the persistent minbot read helper: one process as minbot, on a Unix socket (docs/gh-helper.md, #969)
  ghclient.py      the gh shim: read-only `gh api` calls to that helper, everything else to the real gh (#969)
  cirunner.py      swarm-ci-runner: the self-hosted CI runner rules, run check and job hook
  localtests.py    swarm-staging-tests: local or GitHub Merging tests, per repo
  scheduledci.py   swarm-scheduled-ci: the nightly and weekly dictation runs of platform main (#839)
  dictationci.py   the steps of the dictation run: mna, Piper, an STT service, the drive (#839)
  testpg.py        run one command against a throwaway Postgres server (the auth-postgres group, #838)
  mergequeue.py    the merge-queue tmux window: the Merging place and its local test run, live, and the header status (#779)
  fullci.py        the last hourly full CI run of main and the one that goes on now, for the status page (#918, #1071)
  launchstatus.py  the launcher status at the top of the status page: start headroom, held launches (#904)
  cloud/           Claude Code cloud sessions  (scialect browser/sessions/server/client/...)
```

## Agents and the swarm state machine

These commands are Python ports of [scialect](https://github.com/tangentstorm/scialect)'s
agent tools. Like scialect, they run in a control directory, which is the current
directory. It holds `workers.jsonl` (one `{"id","dir","session","window"}` per line), an
optional `known-agents.jsonl` (the built-in defaults are claude, codex, gemini/agy and
opencode), and a git-tracked `rules/` directory of prompt guides.

```sh
swarm -c local-status                       # id | agent | state | health | status
swarm -c tell-worker jc3 accept             # assigned|accept|plan-approved|adjust|unblocked|reject|rebase [branch]
swarm -c tell-worker mgr review jc3         # review|approve-task|unblock <worker>
swarm -c step                               # propose the next transition, confirm, run it
swarm -c for-all 'git status -s'
swarm -c agent-status agents:1              # which agent, is its prompt blank?
swarm -c tell-agent agents:1 'please run the tests'
```

Sending to an agent always follows scialect's tell-worker sequence.

1. Reach an empty prompt with the space probe. It types a space, checks the prompt and
   deletes the space. This sees past placeholder text but refuses when someone is typing.
2. Optionally send `/new`, submit it as in step 3 and wait 10s.
3. Type the text literally (long text goes in 2048-character `send-keys` pieces, a CR
   becomes a newline so it can't submit part-way, and leading blank lines are dropped).
   Wait at least 0.5s, and until the text shows in the input box and stops changing,
   then press Enter in a separate `send-keys`: TUIs drop an Enter that arrives with the
   text.
4. Check that the text left the input box. Under load the Enter can still be lost, so
   while the text is still sitting there, press Enter again (checking after 0.5s, 1s, 2s
   and 4s). Grey ghost text (Claude Code's suggested prompt, Muse's placeholder) does
   not count as input. Enter is never pressed into anything but our own unsent text, so
   a dialog that opens mid-send can't have an option picked. If the text never showed
   up, is still there after the retries, or the box never comes back blank, the send
   fails with the screen's last lines (`SubmitError`; MCP and the CLI report it).
   A send that fails leaves no text of its own in the input box (tangentswarm #743, #818):
   the box is cleared when it still holds the text, and, after a text that never showed up,
   when step 1 saw a blank prompt and the box is the last thing on screen (no dialog).

The brief line of a new worker ("Your brief is in PATH") takes only an absolute path to an
existing file (`launches.brief_line` raises on anything else, tangentswarm #818). A Project 6
launch that is given message text as its brief writes that text to
`restart-<owner>-<repo>-<PR>.md` in the brief folder, with the PR's launch brief named in it.

Handoffs are atomic. Swarm writes the worker state (`.sci/status-line` and the guides)
only after it delivers the message.

`swarm cloud` and `swarm auth` are reserved words. The other new commands live behind
`-c`, so `swarm [<repo>] <branch>` keeps its old meaning.

## One worktree per agent

Agents never share a working tree, and no agent ever starts in the plain checkout.
`swarm -c start-agent`, the `start_agent` MCP tool and `swarm <repo> <branch>` all go
through `tangentswarm/worktrees.py`, so they behave the same.

```
~/ver/platform                       plain checkout: always on the default branch, kept current
~/ver/platform.minavo-auth-fix       worktree for branch minavo/auth-fix
~/ver/platform.render-freeze         worktree for branch render-freeze
```

- **Layout.** The top directory is `$TANGENTSWARM_AGENT_ROOT` (default `~/ver`), or
  `.swarm.root` for `swarm <repo> <branch>`. A worktree lives at
  `<top>/<repo>.<slug>`, where the slug is the branch name with every `/` turned into
  `-`. Branch names may only use `[A-Za-z0-9._/-]`, so the slug is one safe path
  component. `a/b` and `a-b` share a slug. If the directory already holds the other
  branch, the spawn is refused.
- **The plain checkout stays on the default branch.** Every spawn runs `git fetch origin`
  and fast-forwards `<repo>` to `origin/<default>` (from `origin/HEAD`). It refuses loudly
  if `<repo>` is on another branch, has uncommitted or untracked files, or has diverged.
- **Branches.** The worktree checks out the local branch if there is one, else tracks
  `origin/<branch>` if that exists, else creates a new branch (no upstream) from the
  up-to-date default branch. The default branch itself is refused.
- **Retrying is safe.** An existing worktree for the branch is reused. If a live agent of
  the same kind is already in it, `start_agent` returns that pane (`reused: true`, with
  `trust.status: reused` and its current trust state) instead of starting another. A different agent there is refused. Operations on one repo are
  serialised by a lock file in its git dir.
- **Removal.** `remove_worktree` refuses if a tmux pane or any process has its cwd in the
  worktree, or if the worktree has uncommitted or untracked changes. There is no force
  option. A worktree with submodules is removed too (git needs `--force` for it), but only
  when no submodule has uncommitted changes or a commit that is on no remote. That is read
  in every submodule repository of the worktree, also one whose checkout is gone
  (`git submodule deinit`). A local tag counts as pushed only when a remote has the same tag. `delete_branch` deletes the branch only if it is merged into `origin/<default>`.
  The plain checkout is never removed.

- **Pre-trusted, then watched.** Before the agent starts, its worktree is marked trusted
  so no "do you trust this folder?" screen stalls it (see below). After the launch,
  `start_agent` watches the pane for a few seconds and reports `startup.state`: `ready`,
  `starting`, `exited` or `blocked`, with `startup.blocked.kind` naming the screen.

```sh
swarm -c start-agent claude platform minavo/auth-fix [--session agents] [--window NAME]
swarm -c worktrees [platform] [--json]       # repos, worktrees, dirty?, panes working in each
swarm -c remove-worktree platform minavo/auth-fix [--delete-branch]
```

### Trust and first-run screens

`tangentswarm/trust.py` records trust for the worktree's real path before the agent
starts. The `start_agent` result's `trust` says what it did (`trusted`,
`already_trusted`, `skipped` with a `warning`, or `unsupported`). A failure never blocks
the launch.

| agent | how | where |
| --- | --- | --- |
| `claude` | `projects[<worktree>].hasTrustDialogAccepted = true` | `$CLAUDE_CONFIG_DIR/.claude.json`, else `~/.claude.json` |
| `codex` | `[projects."<worktree>"] trust_level = "trusted"` | `$CODEX_HOME/config.toml`, else `~/.codex/config.toml` |
| `muse` | `--trust-workspace` flag | |
| `grok` | `--trust` flag (trusts the main repo root; `trust.scope: repo`) | `$GROK_HOME/trusted_folders.toml`, else `~/.grok/trusted_folders.toml` |
| `gemini` | not pre-trusted (screens are still detected) | |

Grok (checked against 1.0.62) asks only when the repo has something trust gates, such as
project hooks, and keys trust by the main repo root. It ignores an entry for the
worktree path, so there is no way to trust just the worktree; `--trust` trusts the
repo, its plain checkout and all its worktrees.

Claude Code (checked against 2.1.302 and 2.1.346) has no flag or env var that trusts a folder for an
interactive session. For a linked worktree it accepts trust recorded for the main repo
root (the key it writes when you accept the dialog there) or for any directory from the
cwd up to the worktree root. It never looks above the git root, so trusting `~/ver` does
not cover `~/ver/<repo>.<branch>`. swarm trusts only the worktree, not the plain
checkout. Claude rewrites its config itself, so the update takes the same lock Claude
uses (a `<config>.lock` directory, refreshed every 5s while held and stale after 10s; a lock taken over meanwhile means no write), re-reads the file, sets only that
key, and replaces the file atomically (temp file in the same directory, same mode, fsync,
`os.replace`). A file that is missing, unparsable or the wrong shape is never written.
For Codex, an existing entry for the path (for example an explicit `"untrusted"`) is left
alone. The config written is the one for swarm's own `HOME` (or `CLAUDE_CONFIG_DIR` /
`CODEX_HOME`), while the agent inherits the tmux server's environment. If those differ,
the agent still asks, and `trust.warning` says so.

**A trust prompt that shows anyway is answered** (tangentswarm #585, `tangentswarm/trustprompt.py`).
The swarm says Yes only for a swarm worker tree: a linked git worktree `~/ver/<repo>.<slug>`,
when the folder and the repository that the prompt names are that tree and a folder in `~/ver`.
The cursor of Claude's prompt starts on `No, exit`, so the answer is Down, a new read of the
screen, then Enter only with the cursor on the Yes line. One answer at a time per pane. Three
places answer it: the launch while it waits for the prompt (`swarm_parking.wait_ready`; the
brief line follows), the run again of a Project 6 launch that finds the live worker on the
prompt, and the pane watcher. An answer that fails is a failed launch: the board's coordinator
bot is told through its needs-input hook (`launches.trust_needs_input`), and the next run of
the launch tries again. Each answer is a `trust-prompt` row in the events DB.

The swarm's own launch paths do the same (#549): `swarm_parking.pretrust(worktree)` runs
before the launch line is typed by `swarm-launch` (`launches.start_scoped`), the Project 6
launch (`tslaunch.start_claude`), `swarm-resume`, `swarm-revive` and a wake of a parked
worker. A worker that still stops on the trust prompt is a failed launch:
`swarm_parking.wait_ready` fails at once with "agent is on the trust_prompt screen", and
`launches.send_brief` sends one alert for that launch. The brief is kept for a retry. The
platform launcher keeps it in the unstarted record (`slots.brief_pending`). The Project 6
launch keeps the worker's pane and scope in `tslaunch-brief-pending.json` (keyed by
`owner/repo#PR`), and the next run of that launch sends only the brief line to that worker.

Any remaining first-run or blocking screen is reported by name as `blocked: {kind, lines,
hint}` in `start_agent` (under `startup`), `agent_status`, `pane_ready` and
`wait_for_idle`. `tell_agent` refuses with "agent is on the <kind> screen" before typing
anything, even with `require_empty_prompt=false`, because typed text would answer the
dialog. The kinds are `trust_prompt`, `theme_picker`, `login`, `api_key_prompt`,
`bypass_permissions_confirm` and `update_prompt`. The screen text comes from captures of
Claude Code 2.1.302 and Codex 0.157.0 in `tests/fixtures`.

### `.swarm.yaml`: sharing big directories

A repo can commit a `.swarm.yaml` at its root, read from the plain checkout on the
default branch. It lists paths to share with every worktree, so each one does not need
its own `node_modules` or a Lean/mathlib download of several GB.

```yaml
worktree:
  symlink:              # linked from the plain checkout into each worktree
    - node_modules
    - auth/node_modules
    - .lake/packages    # Lean: mathlib and other dependencies (not .lake/build)
  copy:                 # copied once; an existing file is never overwritten
    - .claude/settings.local.json
```

- Nothing in the file is ever run. There is no hook or command key, and unknown keys are
  an error.
- Paths are relative to the repo root and use only `[A-Za-z0-9._@+-]` and `/`. They may
  not contain `..` or touch `.git`. A source that resolves outside the repo is skipped,
  and so is one that is missing (for example before the first `npm ci`). A spawn retry
  fills in links that were skipped before.
- A destination that already exists in the worktree, such as a tracked file, is left
  alone and reported under `skipped`.
- The listed paths go into a managed block in the repo's shared `.git/info/exclude`. A
  `node_modules/` gitignore rule does not match a symlink, so without this every
  worktree would look dirty.
- Symlinked directories are shared. Two agents running `npm install` at the same time
  write into the same `node_modules`.

## Claude Code cloud sessions (optional)

Requires `pip install 'tangentswarm[cloud]'` and `playwright install chromium`.

```sh
swarm cloud login          # headed browser at claude.ai/code -- sign in by hand once
swarm cloud serve          # browser + websocket hub on ws://127.0.0.1:5002/ws
swarm cloud client         # REPL: /list /use <name> /status [name] /latest /help /quit
swarm cloud list | status "<name>" | open "<name>" | wait     # one-shot browser
swarm cloud serve --port 5003 & swarm cloud orchestrator      # scialect's split setup:
                           # thin :5002 hub polls the swarm, pushes swarm-status, relays to :5003
```

The login cookie lives in a persistent Chromium profile outside the repo, at
`~/.local/share/tangentswarm/playwright-profile`. `TANGENTSWARM_PROFILE_DIR` or
`--profile-dir` overrides the path. `TANGENTSWARM_STORAGE_STATE` can point at a
Playwright storage-state JSON file, also outside the repo, whose cookies the browser
loads at launch. The first login needs a display. Run `swarm cloud login` on a desktop
or over `ssh -X`, and copy the profile directory if needed. After that, `--headless`
works. Stop the server with Ctrl-C, not SIGKILL, so Chromium writes the cookie to disk.

The websocket protocol is the same as scialect's. Each frame is JSON, a reply carries
its request's `id`, and pushed events have `kind: "event"`. See scialect's
`docs/websocket-agent.md`. The hub binds 127.0.0.1 and has no authentication, so never
expose port 5002 or 5003.

## MCP server

`swarm-mcp` speaks MCP over stdio (the default) or Streamable HTTP (`--http`).

| tool | scope (HTTP) | what it does |
| --- | --- | --- |
| `list_sessions` | read | tmux sessions: name, id, windows, attached, created |
| `list_panes(target?, all?)` | read | panes: session, window index/name, pane index/id, active, command, path, size |
| `capture_pane(target, history_lines?, escapes?)` | read | raw pane text (`-S -N` scrollback, `-e` escapes); diagnostic, not evidence of typed input |
| `send_keys(target, text, enter=true, literal=true, allow_ctrl_b=false)` | shell | agent panes only: literal text, 0.5s, separate Enter; `literal=false` for key names; the tmux prefix and a lone C-b are refused (see below) |
| `tmux_action(target, action, arg?)` | shell | named tmux command on an agent's own pane or window: `show_window`, `select_pane`, `zoom`, `unzoom`, `rename_window`, `move_window`, `set_pane_title` (see below) |
| `list_agents` | read | the registered agents: installed?, binary, exact argv, adapter level; the agent root |
| `start_agent(agent, repo, branch, session="agents", window_name?)` | shell | start a registered agent (enum) in its own pre-trusted worktree `<root>/<repo>.<branch>` (see [One worktree per agent](#one-worktree-per-agent)); reports `trust` and `startup` (any [blocking screen](#trust-and-first-run-screens)) |
| `list_worktrees(repo?)` | read | repos under the agent root and their worktrees: branch, dirty, on-layout, panes working in each |
| `remove_worktree(repo, branch, delete_branch=false)` | shell | remove a clean, unused worktree; delete the branch only if merged |
| `agent_status(target)` | read | registered agent in the pane's foreground, typeable?, blocked (named screen)?, prompt blank?, `prompt` (typed `input` vs ghost `suggestion`), last lines |
| `pane_ready(target, probe=false)` | read (probe: shell) | is the agent's prompt empty; `blocked` names a first-run screen (never probed) |
| `wait_for_idle(target, timeout_sec=120, poll_ms, settle_sec)` | read | screen stable + prompt blank |
| `tell_agent(target, text, new_conversation?, require_empty_prompt=true)` | shell | agent panes only: tell-worker send sequence; refuses on a blocking screen |
| `swarm_status(control_dir)` | read | local-status rows |
| `tell_worker(control_dir, worker, verb, arg?)` | shell | state-machine handoff (agent panes only) |
| `cloud_list_sessions` | read | claude.ai/code sidebar sessions (needs `swarm cloud serve`) |
| `cloud_send_message(session_id, text)` | shell | send to a cloud session |
| `cloud_get_latest_response(session_id)` | read | last transcript message |
| `cloud_wait_for_response(session_id, text?, timeout_sec=120, poll_ms=1500)` | shell | send, then poll until settled (max 600s) |
| `status_page_health` | read | does the status page service answer (the tools below need it) |
| `list_boards` | read | the project boards, with the card count of each column |
| `board_cards(board?, column?, label?, repo?, number?, include_closed=false, limit=100)` | read | cards grouped by board and column |
| `merge_queue` | read | the PR in Merging, the queue in merge order, and the Ready, Pre-Merge, Merge Queue and Merging cards |
| `why_card_waits(repo, number)` | read | the Needs Input question and the open blockers of a card |
| `swarm_windows(repo?, number?, state?, parked_limit=20)` | read | live and parked workers with their ticket, PR and column; the start capacity |
| `usage_limits` | read | AI account usage, and the GitHub REST and GraphQL limits |
| `worker_transcript(pane? or parked?, before?, limit=30, max_chars=2000)` | read | one page of a worker's Claude transcript |
| `parked_screen(key, lines=100)` | read | the saved screen of a parked worker, as text |
| `recently_touched(repo?, board?, limit=30)` | read | issues and PRs by last real activity |
| `merged_prs(repo?, hours=24, limit=50)` | read | PRs merged to a default branch |
| `issue_events(repo, number, include_linked=true, include_noise=false, limit=50)` | read | the event timeline of an issue or PR |

The last twelve tools (tangentswarm #900, `tangentswarm/status_client.py`) send only `GET` requests to
the loopback API of the [status page](web/README.md), which caches its data. They make no GitHub
GraphQL call of their own. When the service is down, the tool error says so. The address is `[web]` `host`
and `port` of the config; `SWARM_STATUS_URL` (for example `http://127.0.0.1:8781`) overrides it.

[docs/mcp-gaps.md](docs/mcp-gaps.md) lists what MethBot still does by shell and which
operations no tool covers yet.

There are no kill-pane, kill-window or kill-session tools, and no tool that runs an
arbitrary command. `shell_exec` and the free `command` argument of `new_session` and
`new_window` are gone. You start agents with `start_agent` and drive them through their
panes with `tell_agent` and `send_keys`. stdout carries only MCP protocol traffic, and
logs go to stderr.

### Agent registry and the typing guard

`tangentswarm/registry.py` holds a fixed allowlist. Nothing else can be launched, and
the caller cannot add arguments.

| agent | binary (first that exists) | fixed flags | adapter |
| --- | --- | --- | --- |
| `claude` | `~/.npm-global/bin/claude`, `~/workspace/.npm-global/bin/claude`, ... | | full (❯ box between ─ bars; dim suggestions ignored) |
| `muse` | `~/.local/bin/muse` (launcher; execs `muse-bin-<version>`) | `--trust-workspace` | full (❯ box between ─ bars; grey placeholder ignored; `/new`) |
| `codex` | `~/.npm-global/bin/codex`, ... | | basic (› prompt, ported from scialect) |
| `gemini` | `~/.npm-global/bin/gemini`, `/usr/local/bin/gemini`, ... | | basic (> prompt, ported from scialect) |
| `grok` | `~/.grok/bin/grok` | `--trust` | basic (❯ line inside a rounded `│ … │` box) |

`list_agents` still lists an agent that is not installed, with `installed: false`, and
starting it fails with "not installed". The operator can point an agent at another binary
with `TANGENTSWARM_AGENT_<NAME>=/abs/path`.

- `start_agent` opens the window as a persistent `/bin/bash -l` in the worktree, waits
  for an idle prompt there, then types one fixed launch line into it with `send-keys -l`
  and a separate Enter: the shlex-quoted `[binary, *flags]` (flag-less agents through
  `/usr/bin/env --`) wrapped in its own `systemd-run --user --scope` unit in
  `swarm-workers.slice`. Nothing from the caller is in that line. When the agent exits,
  the shell and directory survive, with the launch line in history. A later `start_agent`
  finds the window by session and name (wherever its shell is, whatever it runs). It
  reuses the shell only if the input buffer is positively empty: bash in the foreground,
  in the same worktree, and the cursor line is exactly the prompt that start_agent
  recorded for that shell (or exactly `$ ` or `# `), with the cursor at its end, and
  nothing below it. The launcher reads the whole logical line at the cursor, so a prompt
  wider than the pane still counts, but the wrapped end of earlier input does not. It does
  not use the history size as a scroll counter, so a full `history-limit` does not matter.
  Anything else is refused and never typed into, and no second window is made. Enter is
  pressed only after the typed line reads back exactly after the prompt. The typing tools
  below still refuse the bare shell. `repo` must resolve, after symlinks, to a git main
  worktree directly inside `$TANGENTSWARM_AGENT_ROOT` (default `~/ver`). The agent runs
  in that repo's worktree for `branch`, never in the repo itself. `session` must match
  `[A-Za-z0-9_-]{1,40}`, and swarm creates it if it is missing. `window_name` is
  kebab-case, with a default of `<agent>-<branch>`.
- `send_keys`, `tell_agent`, `pane_ready(probe=true)` and `tell_worker` resolve the target
  to the exact pane with `display-message -t`, which is the pane send-keys would hit. They
  list the processes on its tty and go ahead only if a process in the terminal's
  foreground process group (`+` in the `ps` stat) is a registered agent. They refuse a
  bash prompt, a dead pane, or a shell whose agent was suspended with C-z. They then send
  keys to that pane id.
- Clients never press tmux's prefix. `send_keys` writes straight to the pane, so tmux's
  key bindings never fire and a prefix key would only reach the agent as a stray control
  character. `send_keys` refuses the prefix keys in effect for the target's session
  (`prefix` and `prefix2`: the session's own setting, else the global one), both as key
  names and as the raw control character they type (0x12 for C-r, even in literal text),
  and points the caller to `tmux_action`.
- `tmux_action(target, action, arg)` runs one command from a fixed table against the
  agent's own pane, window or session. It resolves `target` to the exact pane and needs
  a registered agent there, like the typing tools. It then uses ids (`%pane`, and
  `$session:@window` for window commands), so renaming a session or window can't
  redirect the command. The session comes from the caller's target, so for a window
  linked into several sessions, `other:shared` acts in `other`. A bare `%pane` target
  leaves the session choice to tmux:

  | action | arg | tmux command |
  | --- | --- | --- |
  | `show_window` | | `select-window` on the agent's window |
  | `select_pane` | | `select-pane` on the agent's pane |
  | `zoom` / `unzoom` | | `resize-pane -Z`, only when the zoom state needs to change |
  | `rename_window` | kebab-case name, max 40 | `rename-window` |
  | `move_window` | index 0–9999 | `move-window` within the agent's session; a taken index gets `-b` (insert there, later windows move up) |
  | `set_pane_title` | 1–64 printable characters | `select-pane -T`. Agents such as Claude Code may retitle their own pane later (tmux's `allow-set-title`) |

  There are no kill, respawn, run-shell, split, new-window, source-file, set-option or
  detach actions.
- The `ctrl+b ctrl+b to run in background` hint on Claude Code's screen is a Claude Code
  shortcut, not tmux. Agents that copy it off the screen would background the target's
  running command, so `send_keys` refuses C-b (as a key name, or a raw 0x02 byte) unless
  `allow_ctrl_b=true`.
- Agent recognition looks at the process's comm, its argv[0] and, for node, bun and deno,
  the script name. It never looks at the rest of the command line, because prompts often
  mention other agents.
- Prompt detection uses an escape-coded capture. Text drawn dim or in grey (Claude's
  prompt suggestions, Muse's placeholder) counts as an empty prompt, and text in the
  normal colour counts as real input.
- Screen text is not prompt state. Plain text (`capture_pane`, `last_lines`) loses the
  styling, so Claude's dim autocomplete suggestion after an empty `❯` looks like typed
  input. For claude and muse, `agent_status.prompt` separates `input` from `suggestion`
  (the trailing dim/grey run of an input line). `input` drops only Claude's padding (the
  separator after `❯`, the continuation indent) and keeps typed spaces and line breaks;
  tmux trims blanks at a line end. A dim run next to a dim prompt glyph or box character
  stays in `input`, because `input_view` keeps those glyphs and the prompt is then not
  blank. `last_lines` wraps that run as `[ghost suggestion, not typed: ...]`. Nothing
  outside the input box is relabelled or erased, and text in unfamiliar styles counts as
  input. `tell_agent` still refuses to type over real input.

The guard does not stop the agents themselves from running commands. You can use
Claude's `!` bash mode or ask an agent to run something, and `send_keys` can answer
approval prompts. So a key that can talk to agents can still run commands as the
server's user. It cannot type into a shell or launch an arbitrary program directly.

### stdio over SSH (recommended)

Give the server its own SSH key with a forced command in the target user's
`~/.ssh/authorized_keys`:

```
command="/home/swarm/.venvs/tangentswarm/bin/swarm-mcp",no-port-forwarding,no-X11-forwarding,no-agent-forwarding,no-pty ssh-ed25519 AAAA... swarm-mcp-client
```

Then point the MCP client at ssh:

```json
{
  "mcpServers": {
    "tangentswarm": {
      "command": "ssh",
      "args": ["-i", "~/.ssh/swarm_mcp", "-o", "IdentitiesOnly=yes", "-T",
               "swarm@host.example", "swarm-mcp"]
    }
  }
}
```

The forced command runs whatever the trailing `swarm-mcp` argument says.

### Streamable HTTP with OAuth 2.0

```sh
swarm-mcp --http --host 127.0.0.1 --port 8765        # endpoint: http://127.0.0.1:8765/mcp
```

The server is an OAuth 2.0 resource server built on the MCP SDK's auth support.

- `GET /.well-known/oauth-protected-resource/mcp` returns the Protected Resource Metadata
  (RFC 9728), which names the authorization server.
- A request without a valid bearer token gets `401` with
  `WWW-Authenticate: Bearer ... resource_metadata="..."`. A token without
  `tangentswarm:read` gets `403 insufficient_scope`.
- Every request needs `tangentswarm:read`. Tools that type into panes or start agents
  also need `tangentswarm:shell` (see the table).

There are two authorization-server modes, set by `TANGENTSWARM_AUTH_MODE` (default `builtin`).

**External mode.** An outside OAuth or OIDC issuer signs the tokens. The server checks a
JWT access token against the issuer's JWKS, which it finds through
`/.well-known/openid-configuration` or `/.well-known/oauth-authorization-server` unless
`jwks_url` is set. It checks the signature, `iss` and `exp`. The `aud` claim, or a
`resource` claim, must equal this server's resource URL or audience. Scopes come from
`scope` or `scp`. For opaque tokens the server falls back to RFC 7662 introspection when
`introspection_url` is set. It also accepts tokens from `swarm auth token issue`
(`accept_local_tokens`).

An issuer where anyone can sign up needs an allowlist. `allowed_subjects` names the accounts
that may connect, as values of the token's `subject_claim`. A token of any other account gets
`401`, and the log names the account. When the issuer cannot mint `tangentswarm:*` scopes,
`granted_scopes` gives them to every allowed account, and the token's own scopes are not
used. `granted_scopes` without `allowed_subjects`, or an empty allowlist, stops the start.
Clients ask the issuer for the scopes in `scopes_supported` of the metadata, so
`advertised_scopes` must be scopes that the issuer knows. The allowlist does not apply to
tokens from `swarm auth token issue`; `accept_local_tokens: false` refuses those.

`deploy/swarm-mcp-oauth.service` uses this with `https://auth.minavo.app`, so that a connector
signs in with a Minavo login and no approval code. The issuer must list the resource URL
(`https://swarm.tangentcode.com/mcp/tmux`) in its `OAUTH_AUDIENCES`, or it answers
`invalid_target`. Set that first. Its access tokens last one hour, and this server does not
ask the issuer about revocation: after a logout, a token can work until it expires.

**Builtin mode.** A small authorization server runs in the same process (the SDK's
`OAuthAuthorizationServerProvider`) and keeps its state in
`~/.local/state/tangentswarm/auth.db` (mode 0600). It supports:

- Authorization code with PKCE and dynamic client registration (`/register`, `/authorize`,
  `/token`, `/revoke`, `/.well-known/oauth-authorization-server`) for interactive MCP
  clients. The authorize step shows `/login`, where you approve with the admin password
  (`swarm auth set-password`, stored as a scrypt hash in `admin.json`, mode 0600) or a
  one-time code from `swarm auth approve`. A successful sign-in sets a signed admin session
  cookie (`HttpOnly`, `SameSite=Lax`, `Secure` on an https issuer, path `/login`, 90 days).
  With that cookie, `/login` shows only the client, its scopes and one **Approve** button
  (with a CSRF token). `swarm auth approve --link` prints a one-time URL for the newest
  pending request, with the code filled in; `swarm auth login-link` prints a one-time
  `/login/session` URL that signs a browser in. Opening a link never approves and never uses
  up the code: only the button does. `swarm auth logout-all` signs every browser out.
- `client_credentials` for confidential clients from `swarm auth client add`. The CLI
  shows the secret once and stores a hash.
- Pre-issued bearer tokens from `swarm auth token issue`, managed with
  `swarm auth token list` and `swarm auth token revoke`.
- Refresh-token rotation and RFC 7009 revocation.

The config keys live in `~/.config/tangentswarm/mcp-auth.yaml`. Environment variables
override the file, and CLI flags override both.

| key | env | default |
| --- | --- | --- |
| `mode` | `TANGENTSWARM_AUTH_MODE` | `builtin` |
| `resource_url` | `TANGENTSWARM_AUTH_RESOURCE_URL` / `--public-url` | `http://<host>:<port>/mcp` |
| `issuer_url` | `TANGENTSWARM_AUTH_ISSUER` / `--issuer` | builtin: origin of resource_url |
| `audience` | `TANGENTSWARM_AUTH_AUDIENCE` / `--audience` | resource_url |
| `jwks_url`, `jwks_file` | `TANGENTSWARM_AUTH_JWKS_URL`, `..._JWKS_FILE` | discovered |
| `required_scopes` | `TANGENTSWARM_AUTH_REQUIRED_SCOPES` | `tangentswarm:read` |
| `allowed_subjects` | `TANGENTSWARM_AUTH_ALLOWED_SUBJECTS` | unset: any account of the issuer |
| `subject_claim` | `TANGENTSWARM_AUTH_SUBJECT_CLAIM` | `sub` |
| `granted_scopes` | `TANGENTSWARM_AUTH_GRANTED_SCOPES` | unset: the token's scopes |
| `advertised_scopes` | `TANGENTSWARM_AUTH_ADVERTISED_SCOPES` | `required_scopes`; none with `granted_scopes` |
| `introspection_url` | `TANGENTSWARM_AUTH_INTROSPECTION_URL` | unset |
| `introspection_client_id` / `_secret` | `..._INTROSPECTION_CLIENT_ID` / `..._CLIENT_SECRET` (or `..._CLIENT_SECRET_FILE`) | unset |
| `accept_local_tokens` | `TANGENTSWARM_AUTH_ACCEPT_LOCAL_TOKENS` | true |
| `access_token_ttl`, `refresh_token_ttl` | none | 3600, 30 days |

No secrets go into the repo. The server stores tokens, client secrets and approval codes
only as SHA-256 hashes, and the admin password as a scrypt hash, all in 0600 files under
`~/.local/state/tangentswarm`.

#### Connecting a headless client (e.g. a script)

The HTTP endpoint listens on loopback, optionally behind a TLS reverse proxy. From
another machine, open a tunnel first with `ssh -N -L 8765:127.0.0.1:8765 user@host`.

**(a) Pre-issued token.** On the server, run `swarm auth token issue --client my-client --scopes
tangentswarm:read tangentswarm:shell --ttl 30d`. Then:

```sh
TOKEN=tsw_...    # shown once
curl -sS http://127.0.0.1:8765/mcp -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"my-client","version":"1"}}}' -D -
# reuse the Mcp-Session-Id response header on later requests, send notifications/initialized,
# then tools/list and tools/call
```

**(b) client_credentials.** On the server, run `swarm auth client add --name my-client --scopes
tangentswarm:read tangentswarm:shell`, which prints the client_id and secret once. Then:

```sh
curl -sS -u "$CLIENT_ID:$CLIENT_SECRET" -d grant_type=client_credentials \
  http://127.0.0.1:8765/token          # -> {"access_token": "...", "expires_in": 3600, ...}
```

Use the access token as in (a), and fetch a new one when it expires.

**(c) Interactive clients** (authorization code with PKCE). Point the client at
`http://127.0.0.1:8765/mcp`. It reads the metadata, registers itself and opens `/login`,
where you enter the admin password or a `swarm auth approve` code, or tap **Approve** in a
browser that is already signed in. The device-code flow
is not implemented, so use (a) or (b) for headless clients.

The MCP SDK client for Python works with a static token:

```python
import asyncio, os
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

async def main():
    url, token = os.environ["SWARM_MCP_URL"], os.environ["SWARM_MCP_TOKEN"]
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http:
        async with streamable_http_client(url, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                print(await session.call_tool("list_sessions", {}))

asyncio.run(main())
```

### Streamable HTTP with a static API key

For a single trusted client, `--auth-mode apikey` replaces OAuth with one random key.

```sh
swarm-mcp --gen-api-key            # writes ~/.config/tangentswarm/api_key (0600), prints only a fingerprint
swarm-mcp --http --auth-mode apikey --host 127.0.0.1 --port 8766 \
          --public-url https://host.example/swarm-mcp/mcp
```

- Every request must send `Authorization: Bearer <key>` or `X-API-Key: <key>`. Any other
  request, on any path, gets `401` from an ASGI middleware around the whole app, before
  any MCP handling. The comparison takes constant time (`ApiKeyMiddleware` in
  `tangentswarm/apikey.py`).
- The server reads the key from the first of these that is set: `--api-key-file`,
  `$TANGENTSWARM_API_KEY`, `$TANGENTSWARM_API_KEY_FILE`, `~/.config/tangentswarm/api_key`.
  Key files must be mode 0600. Setting a key selects apikey mode unless `--auth-mode` or
  `TANGENTSWARM_AUTH_MODE` says otherwise. In apikey mode the server refuses to start
  without a key, or with a key shorter than 32 characters.
- A valid key grants every scope, including typing into agent panes with `send_keys` and
  `tell_agent` and starting registered agents. Treat it like an SSH private key. To
  rotate it, delete the file, run `--gen-api-key` again and restart.
- This mode serves no OAuth routes (`/register`, `/token`, `/login` or metadata).
- Behind a reverse proxy, `--public-url` must name the public URL, so the DNS-rebinding
  Host check accepts the proxied Host header.

Run it under systemd or any process manager. Behind nginx, proxy a location to the
loopback port with `proxy_http_version 1.1`, `proxy_buffering off` and a long
`proxy_read_timeout`, because responses stream over SSE.

#### Exposing it publicly

By default the server listens only on loopback. To expose it:

1. Put it behind TLS, with an nginx or Caddy vhost that proxies `https://swarm.example.com/`
   to `http://127.0.0.1:8765/`. Keep `--host 127.0.0.1`.
2. Start it with the public resource URL, so the metadata, audience checks and
   DNS-rebinding protection use the public host:
   `swarm-mcp --http --host 127.0.0.1 --port 8765 --public-url https://swarm.example.com/mcp`
   The `issuer_url` must use https. In builtin mode it defaults to `https://swarm.example.com`.
3. Set an admin password with `swarm auth set-password`, or switch to an external issuer.
4. Give clients that don't need to type into panes only `tangentswarm:read`.

## swarm-agent: the agents' own MCP server

`swarm-mcp` controls agents. `swarm-agent` lets them talk back: it puts status, blocker,
question and done messages on the `swarm-hub` queue, and lets an agent read messages
addressed to it. It has no tmux, filesystem or shell tools.

Run it once, as a shared Streamable HTTP server that every agent (local, cloud, other
machines) connects to:

```sh
swarm-hub                                  # queue on http://127.0.0.1:8777 (no auth: loopback only)
swarm-agent --gen-api-key                  # ~/.config/tangentswarm/agent_api_key (0600)
swarm-agent --http --host 127.0.0.1 --port 8768 --path /mcp/agent \
            --public-url https://swarm.example.com/mcp/agent
```

`swarm-agent` with no `--http` still serves stdio, one process per agent.

### Tools and agent identity

| tool | what it does |
|------|--------------|
| `register_agent(name)` | binds this MCP session to an agent name |
| `whoami()` | the bound name and the credential it authenticated with |
| `send_message(recipient, type, body, context?)` | posts to the hub, signed with the bound name |
| `read_messages(since?, limit?)` | new messages addressed to you; moves your read cursor |
| `report_status(state, pr, window, message?, question?)` | tells the swarm you are done, need input, are blocked or are working; the swarm acts on it (below) |

One server serves many agents, so each MCP session (`Mcp-Session-Id`) is bound to an
agent name, taken from the first of: `register_agent(name)`, an `X-Swarm-Agent: <name>`
request header, or `send_message`'s legacy `sender` argument. Once bound, a session
cannot change its name. The header is the most robust choice, because the binding lives
in memory and a re-initialized session (after a server restart, say) re-binds from it:

```sh
claude mcp add --transport http swarm-agent https://swarm.example.com/mcp/agent \
  --header "Authorization: Bearer $(cat ~/.config/tangentswarm/agent_api_key)" \
  --header "X-Swarm-Agent: myrepo/my-branch"
```

Clients that cannot set headers (claude.ai connectors) call `register_agent` first; the
server instructions tell them to. Names are self-declared: anyone with a valid
credential is trusted to say who they are. Every send is logged to stderr with the name
and the credential (`apikey` or `oauth:<client_id>`).

### Agent status reports (report_status)

A swarm worker (any agent, here or in the cloud) tells the swarm its state over this HTTP
server, so the swarm does not have to guess from an unchanged tmux screen (tangentswarm #53).
Each report is one `agent-report` row in the swarm events DB (`swarm-events` shows it), and
the swarm-promoted daemon acts on it through the spool op `report`
(`tangentswarm/agent_report.py`):

| state | what the swarm does |
|-------|---------------------|
| `done` | the worktree must be clean and pushed (else the worker is told why); the Stop-hook handoff advances the card; then the Claude is closed with `/exit` once idle. The window stays and the session is kept for `swarm-revive`. |
| `needs-input` (with `question`) | posts the question on the ticket, moves the card to Needs Input, and closes the Claude. Michal's comment on the PR resumes it with that comment and moves the card to In Progress (tangentswarm #176). His comment on the issue the PR closes does the same, and so does a minbot comment that relays his words (its first line starts with "Michal"); the same answer on the issue and the PR resumes it once (tangentswarm #249). So does his move of the card to Active or In Progress. The worker is resumed once per question. Until the report is handled, the Stop-hook handoff does not run. |
| `blocked` (with `message`) | posts the blocker on the ticket and moves the card to Needs Input; the Claude keeps running. |
| `working` | the events DB row only. |

Identity: `pr` is the agent's PR and `window` its tmux window name. The daemon refuses a
report whose window is not the one the swarm gives that PR, and one MCP session can report
for only one `PR@window`. The worker brief tells every worker to call this. The #40
watchdog's pane capture is the fallback only: `agent_report.last_report(pr)` says whether
the agent reported recently.

### Auth

The same modes as swarm-mcp, with credentials that are separate in both directions:

- `apikey` (selected automatically when a key is configured): the key comes from
  `--api-key-file`, `$TANGENTSWARM_AGENT_API_KEY`, `$TANGENTSWARM_AGENT_API_KEY_FILE` or
  `~/.config/tangentswarm/agent_api_key`. swarm-mcp's key is never read, and the agent
  key opens nothing on swarm-mcp, so agents never hold a key that can type into panes.
- `external`: swarm-agent is a resource server only. With no `--issuer`, the issuer is
  the origin of `--public-url`, which is where a swarm-mcp in builtin mode on the same
  host already runs its authorization server; their tokens share the store in
  `~/.local/state/tangentswarm/auth.db`. Tokens must carry the `tangentswarm:agent`
  scope and be issued for swarm-agent's exact resource URL, so swarm-mcp tokens are
  refused here and agent tokens are refused there. MCP clients find all this through
  `/.well-known/oauth-protected-resource/mcp/agent`. For headless agents, use
  `swarm auth token issue --client <agent> --scopes tangentswarm:agent`, or a
  client_credentials client with `resource=<swarm-agent URL>` in the token request.
- `builtin`: swarm-agent runs its own authorization server, issuing only
  `tangentswarm:agent`. Use this only when it has an origin to itself, because the
  authorization server routes live at the origin root.

## swarm-tick: one pass of the platform PR loop

`swarm-tick` moves the tangentcode/platform swarm forward with no LLM in the loop. A
routine runs it every 15 minutes. The goal is that every Project 4 card is in Human
Review or Needs Input when Michal sits down.

```sh
swarm-tick --dry-run     # change nothing; print "would: ..." lines and judgment items
swarm-tick               # do the mechanical moves; print "did: ..." lines and judgment items
swarm-tick --verbose     # also print every pane's class and each tool's output
```

Each pass classifies every pane in the tmux session `agents` (working, finished,
idle-dirty, asking, input, menu, exited). It then does the safe mechanical moves:

- An open In Progress or Auto Review PR whose body has no brief section gets the
  coordinator's brief file (`$SWARM_BRIEF_DIR/<PR>.txt`) added at the end of its body.
  A PR with no brief file is reported for judgment.
- There is no held-launch list (tangentswarm #40): the Backlog column is the queue. An
  idle shell whose head is still the `Start #N` scaffold commit, with a brief file, is
  reported, not queued. Memory pressure that lasts 10 minutes or more is reported with
  the live slice numbers.
- A draft In Progress PR whose Claude is finished (idle, clean worktree, local HEAD is
  the pushed PR head, no open Codex findings, head merges cleanly onto origin/main) is
  marked ready and moved to Auto Review, with one `@codex review` per head.
- `active-gate --sweep --demote --promote-missing` runs as it is: the demotions, then the
  promotions, from one board read (tangentswarm #968). The two passes also still run alone:
  `active-gate --sweep --demote` and `active-gate --promote-missing`. When the installed copy
  is older than #968 and refuses the combined run, the webhook and the tick run the two apart.
  The source of `active-gate` is `bin/active-gate` in this repo (tangentswarm #140). An
  Active issue whose linked open PRs are all in Deferred, with no open sub-issue, moves to
  Deferred; an issue with no linked PR stays needs-launch. No ticket
  number and no `parked` label holds a card (tangentswarm #870, #873). The live copy is
  `~/bin/active-gate`.
  A human installs a new version with `cp bin/active-gate ~/bin/active-gate` (or
  `ln -sf "$PWD/bin/active-gate" ~/bin/active-gate` from the live checkout).
- Ready PRs are never gated by the tick. The Merging place (see below) moves the cards.

Candidates in a priority milestone (`[project] priority_milestones`; override with
`SWARM_PRIORITY_MILESTONES`) go first, then FIFO.

Everything else is printed as one line per item that needs judgment, in the form
`#PR %pane window: reason`. Examples are Codex findings to relay, a menu, idle work
that is not pushed, a missing MinBot pass, a staging redeploy and a Claude that exited
mid-work. A pass with nothing to do prints nothing.

swarm-tick never merges, deploys, types into a pane, or kills or closes anything. It
reuses the tools in `~/bin` (hr-gate, active-gate, pending-promote) and mn-workflow's
state file; it does not replace them. Its log is `~/.local/state/swarm-tick/tick.log`.

### The PR body template (tangentswarm #167)

Every platform worker PR has one fixed body template, `tangentswarm.prbody.TEMPLATE`. The
launcher opens the draft PR with it, so the worker never picks a heading name:

```markdown
Fixes #N

## Before

## After

## Steps to reproduce
```

The worker writes text under each heading. Screenshots go under `## After`. `## Steps to
reproduce` is a short list (`1. ...` or `- ...`): the steps to reproduce the problem, then
the steps to see the fix. It is not a where-to-see line: that is almost always staging.

Gate check 7b is `gatechecks.template_problem()` (it calls `prbody.problem()`). It needs
each heading by its exact name (no other spelling, level or case) and at least one step
under `## Steps to reproduce`. A failure names each missing heading. Headings and steps
in a fenced code block, an HTML comment or the brief section do not count. There is no
phrase list. The worker brief gets the rule as `prbody.RULE`.

### No visible UI changes: no screenshots (tangentswarm #834)

Standing rule (Michal, 2026-12-22): a PR with no visible UI changes never needs screenshots.
Gate check 7a gets this from `gatechecks.needs_screenshots()`, which reads only the file paths.
Only files under `web/` and UI source files under `app/` can count. Of those, these classes
(`gatechecks.is_no_ui()`) never count:

- test-only files: tests, test runner config, fixtures, fakes and golden files;
- docs, scripts, build files and type declarations (`.md`, `.sql`, `.py`, `.d.ts`, ...);
- data files (`.json`, `.csv`, ...), but not data that sets what a page shows (a site profile,
  a theme, a menu, text);
- protocol, server client and cache modules (`*-protocol.mts`, `*-api.mts`, `*-cache.mts`);
- the file system client modules of `web/js/fs/` with no DOM and no rendering (`WebDavFs.mts`,
  `direct-upload.mts`, ...), each named in `gatechecks.NO_UI_FS_PATHS` (tangentswarm #938). The
  folder also holds UI, so any other file there counts;
- compile modules (`*-compile.mts`, for example `web/tc/scene-compile.mts`), or the files that the
  config names for the repo (tangentswarm #1063, below).

`[screenshots] no_ui` in `config.toml` maps `owner/repo` to a list of path globs (`*` also matches
`/`). The list replaces the default `["*-compile.mts"]` for that repo, so keep that glob in it. An
empty list turns the default off, and a value of the wrong shape waives nothing. No glob waives a
`.css`, `.html`, `.tsx`, `.jsx` or `.svg` file.

Every other file there counts, and one such file is enough to need screenshots. The PR body never
waives 7a. A comment does (tangentswarm #938): when Michal or the board's owner bot says on the PR,
or in the answer on the issue it closes, that the screenshots are waived, 7a passes on that head and
on every later head of the PR (`tangentswarm/shotswaiver.py`). The newest decision wins, so "do not
waive the screenshots" or "please add screenshots" ends the waiver. A waiver never passes an image on
an outside host. A path cannot show that a change to a general module (for example
`web/tc/Xoxo.mts`) is not visible. Then the worker asks for the waiver as a question and does
not make a screenshot only for the gate. Workers get this as `gatechecks.NO_UI_RULE`, in the brief
and in the screenshot relay. Reviewers get it from the review guidelines in `AGENTS.md`.

### swarm-brief: the brief in the PR body

The coordinator writes one brief per worker PR to `$SWARM_BRIEF_DIR/<PR>.txt`. A draft
PR scaffolded with only `Fixes #N` hides that brief from reviewers. `swarm-brief` puts
the brief in a marked section at the end of the PR body:

```sh
swarm-brief 472 --file brief.md   # save the brief for #472, then write it into the body
swarm-brief 472 473               # write the saved briefs into the bodies (no-op if present)
swarm-brief --check 472 473       # report only
```

The section starts with `<!-- swarm-brief:start -->` and ends with
`<!-- swarm-brief:end -->`. A gate check that reads the body (screenshots, the
PR body template headings, the served commit, code-only) must skip this section, because a
brief names those things before they exist. `tangentswarm.brief.strip_brief()` does that.

### The PR body never says where the PR stands (tangentswarm #130)

A PR body must not say whether the PR is merged into work, whether it is on staging, or
which commit a site serves. That text goes stale and contradicts the board column. The
`## Steps to reproduce` section lists only the steps to reproduce the problem and see the
fix. Every worker gets this as `gatechecks.STATUS_RULE`.

The swarm never edits a PR body (option A, Michal via MethBot on PR #133). Before
swarm-flow or swarm-tick runs `hr-gate --apply`, `gatechecks.check_status()` reads the body.
If a sentence states where the PR stands, the PR is held (a pull waits, as for
screenshots, and like screenshots it never times out), its worker gets one relay per head
that names the sentences, and one incident is opened per head. When a job is new for the
head, every open job (screenshots and status text) goes in one relay, `relay-<N>-jobs.md`,
because the revive queue keeps one entry per PR. The relay goes through `to_worker`: a Claude that cannot take the relay now gets a queued revive, and a gone
worktree gets a worker start with the relay as its brief. The detector has no wording exemptions: a false match costs
the worker one rewording. It reads whole sentences over soft line breaks and skips code
fences (also inside blockquotes) and the brief section.

### swarm-launch: start a worker

`swarm-start-scoped` exits 3 when the worker slice is short of memory and leaves an
idle shell. `swarm-launch` runs it and returns `held`. There is no held-launch list
(tangentswarm #40). The launcher checks live capacity (`slots.capacity()`: `MAX_CLAUDES`
minus the Claudes running now and the launch and start requests in the spool, and no more
than the memory and the CPU load admit) before it makes a branch or a PR. A start that memory
or load holds after the PR exists keeps the PR's unstarted record, and the cascade retries it. At
daemon start, swarm-promoted moves each row of an old held list (`$SWARM_HELD`, or
`~/var/swarm-held.json`) into an
unstarted record. A row with no PR gets the open PR of its branch. A row it cannot
move, or an unreadable file, stays and is reported at each daemon start; the file goes
only when it is empty.

The load is a count, not yes or no (tangentswarm #955, `launches.start_room`): each start needs
`SWARM_P6_LOAD_PER_START` (default 1.0) of the room between the 1-minute load and
`SWARM_LOAD_PER_CPU` (default 1.5) per CPU. The 5-minute load must be under that limit too. A
start that the load does not show yet also takes its part. `tangentswarm.startgate` keeps those
starts in `start-claims.json`, for the platform and Project 6 together:

- a start is claimed in the same step as its check, under one lock, before the setup. The claim
  ends when the start fails or is held, or when its process is gone.
- a worker that started less than `SWARM_START_SETTLE` s ago (default 120) still counts.
- the cascade, the Backlog pull and the status page also count the launch requests in the spool.

The launcher checks the memory and the load again right before `swarm-start-scoped`. A hold
names the rule that failed, for example `CPU load 7.10 over 6.0 (4 CPUs, 5-minute load)`.

A worker start that fails wakes swarmbot (`kind: "exception"`, tangentswarm #868,
`tangentswarm/startfail.py`). The wake names the repo, the PRs and the whole error. A
`WorktreeError` (for example uncommitted files in `~/ver/platform`) wakes at the first
failure. Any other error wakes after `SWARM_START_FAIL_N` (3) failed starts of one PR in a
row. One error that stops many PRs is one wake, and it is sent again only after
`SWARM_START_FAIL_REMIND` (6 hours) while it lasts. When a worker of one of those PRs
starts, the alert is cleared, so the next failure wakes again. The state is
`~/.local/state/swarm-flow/start-fail.json`. A wake that was not delivered is tried again at
the next failed start.

```sh
swarm-launch BRANCH [WINDOW] --pr N --brief FILE   # start now; exit 3 on a memory hold
swarm-launch --memory                              # print the live worker memory
```

Memory is read live each time: the slice's MemoryCurrent, MemoryHigh and MemoryMax,
its `memory.stat`, and the host's MemAvailable. The slice's use is MemoryCurrent less the
memory that the kernel can free: the file cache (`active_file` and `inactive_file`) and
`slab_reclaimable` (#550). The parking headroom uses the same number. A launch needs 700 MB under MemoryHigh and more than
1.5 GB available, the same rule as `swarm-start-scoped`. A slice that does not run (MemoryCurrent
`[not set]`, not active) uses 0 bytes: the first launch starts it (#1013). A read that fails, or an
active slice with no number, is still an error.

### Cloud workers: the Agent field and the cloud label (tangentswarm #1030)

A card picks its worker with two things (methodology #456): the Project field `Agent` (claude,
codex, gemini or muse; empty is claude), and the label `cloud`. An old `agent:<name>` label counts
when the field is empty. With `cloud`, the worker runs in the cloud of its vendor (`cloudworkers.py`):

| Agent | with `cloud` | the command |
|---|---|---|
| codex | Codex cloud | `codex exec --cloud --env <ID> --json -` |
| claude, or empty | Claude cloud | `claude -p --environment <ID> --ref <branch> --output-format json` |
| gemini, muse | no route | the card stays in Backlog |

The ids come from the config: `cloud_env` of the `[[boards]]` entry, per repo and agent. A repo
with no id starts no cloud worker. `claude --cloud "<brief>"` is not used: it needs a terminal
and a person, and it refuses `-p`.

- The launch makes the same branch, draft PR, cards and brief as for a local worker. It makes no
  worktree and no window, and it takes no worker slot and no memory or load gate. So the timed
  Backlog pull queues a cloud card also when every slot is in use (`p6merge.cloud_pull`).
- A card whose route is not set up stays in Backlog with one comment. The local pull skips it.
- The platform launcher starts a local Claude only (#1029). Its picker leaves a card in Backlog when the
  card has the `cloud` label or asks for another agent. The launch and a held worker start read the
  card again.
- The thread or session id goes on the issue in one comment, with the resume command. The PR gets
  the `cloud` label and its card gets the Agent value. The `Runner` field is `codex-cloud` or
  `claude-cloud`; a board needs these two options in that field.
- A relay (Codex findings, red CI, an answer) goes to the same thread. While a Codex turn runs, the
  text waits in the record and goes out when the turn ends.
- swarm-promoted polls the workers every `SWARM_CLOUD_POLL` s (60). When a Codex turn ends, its
  question goes to the owner bot, or its head is reported done. A lost stream is resumed on the
  same thread, at most `SWARM_CLOUD_TRIES` times. No command reads the state of a Claude session, so
  its PR is read: a PR that is ready is a finished turn, a `NEEDS-INPUT` comment is a question, and
  a draft PR with no change for `SWARM_CLOUD_QUIET` s (6 h) is told to the owner bot.
- A done report or a question that was not handled is tried again, each time after a longer wait. After
  `SWARM_CLOUD_TRIES` tries the owner bot is told.
- A Claude start with no answer (`UNSURE`) or a quiet session (`QUIET`) may still run. No local worker
  starts or resumes on its branch until a person looks at it and runs `swarm-cloud-workers drop`.
- The PR is read right before each start and each follow-up. A closed PR gets neither.
- No parked local session is resumed when its PR has a cloud worker, or when the PR or an issue it closes has
  the `cloud` label (#1062). So the label alone protects a run that was started by hand. This holds for each
  wake, retry and relay, for `swarm-revive` and for `swarm-resume`. The labels are read right before the
  resume. A label that was seen is not read again for `SWARM_CLOUD_LABEL_TTL` s (600). When the labels
  cannot be read, nothing is resumed, and a later try reads them again.
- `swarm-cloud-workers adopt` registers a run that was started by hand, as if the swarm had launched it. Then
  the relays go to its thread, also the ones that were kept before. The same command again changes nothing. A
  PR that has another live worker is refused: drop that one first. No command can send to a Gemini
  session, so its relays go to the owner bot, who sends them by hand.
- The sanity check, the idle sweep and the parking code count a cloud run as a live worker. The sanity
  check also skips `no-live-claude` for each PR that has the `cloud` label or closes an issue with it,
  so a cloud run that the swarm did not start is no false finding (#1046).
- At Done, the `cloud` and `agent:<name>` labels come off. The Agent field stays.

```sh
swarm-cloud-workers                      # the cloud workers and their state
swarm-cloud-workers tell OWNER/REPO#PR "text"
swarm-cloud-workers drop OWNER/REPO#PR   # forget one; its cloud run is not stopped
swarm-cloud-workers adopt OWNER/REPO#PR --agent codex --thread ID   # register a run that was started by hand
```

### Worker agents: agent:muse, agent:gemini, agent:claude, agent:codex (tangentswarm #231)

A worker is Claude unless an issue label picks another agent. The labels are exactly `agent:muse`,
`agent:gemini` and `agent:claude` (Michal confirmed them on 2026-12-07), and `agent:codex` (#1030); `agent:claude` is allowed
and picks the default. Two agent labels, or an `agent:<name>` the swarm does not know, refuse
the launch. The Project 6 launcher (`tslaunch`) starts the picked agent in its own scope with the
same brief; the platform launcher starts Claude only and refuses any other agent label. A cloud
launch (tangentswarm #188) records its worker as `cursor`, and `cursor_workers.start` writes its
`worker-start` row once the Cursor agent is launched. Before it
makes anything, the launcher checks that the agent can live a whole worker life on this host and
refuses it with every reason when it cannot: it is installed, its prompt detector is verified (the
brief line and tell-agent), it has the tangentswarm MCP server (needs_input and handoff), and it can
be resumed after a Needs Input answer (today `claude --resume` only, so every other agent is refused
until that step serves it). The agent is in the draft PR body (`Worker agent: <name>`), its label is
copied to the PR, and it is in the launch's event row and the unstarted record. Each launcher writes a
`worker-start` row when the worker runs. The report counts only PRs with such a row, under the
agent that row names: a PR opened by hand, a draft whose start is still held, and a PR from
before this change are in no agent's totals. The time to Auto Review starts at that row.

Each head that got a Codex review is a round (tangentswarm #273). When a worker posts its own
`@codex review`, the swarm logs no round at the ask. So when the Codex result of a head comes in
and no round row names that head, `codexrounds.result` logs the round first, with the actor
`unlogged ask`. These rounds also count toward the round limit. A clean result carried from
another head with the same patch (#162) is not a Codex review, so it logs no round. A `codex-result` row names its
repo, so a methodology PR and a tangentswarm PR with the same number do not mix.

```sh
swarm-agents check muse          # why the swarm refuses muse as a worker, if it does
swarm-agents report --days 30    # per agent: PRs started, merged, Codex rounds to a pass,
                                 # Needs Input count, hours from the worker start to Auto
                                 # Review, abandoned, reworked
```

### Where a ticket runs, and tickets that wait for a blocker (tangentswarm #189)

Two fields on a Project board show where each ticket is worked: `Runner` (single select:
`tmux` for a local worker in a tmux window, `cursor-cloud` for a Cursor cloud agent; empty
means `tmux`) and `Worker` (text: `agents:<window>`, or the cloud agent's page). Both launchers
set them on the issue card and the PR card (`tangentswarm/runnerfield.py`). The swarm's own
records (`slots.json`) stay the source that its steps read; the fields only show them. A board
without the fields is skipped with a note. To make the fields on a board:

```sh
swarm-runner-fields ensure --board 6   # make Runner and Worker if the board lacks them
swarm-runner-fields show --board 6     # the field ids the swarm reads
```

A ticket with an open blocker is not launched (`tangentswarm/blockers.py`). The source is
GitHub's native issue dependencies ("Blocked by"), read through REST
(`/repos/{owner}/{repo}/issues/{n}/dependencies/blocked_by`). No "Depends on #N" text is read
for this. Both Backlog pickers skip a blocked issue, through a cache (`SWARM_BLOCKED_BY_TTL`,
default 600 s, keyed by `owner/repo#n`). They read only when a slot is free, and no further than
the last pick. Each launcher reads again right before it makes anything, so a blocker added
after the pick still holds the launch. When the blocker closes, the next pick launches the
ticket from main as usual. A failed read (not a 404) holds the ticket for that pass.
`SWARM_BLOCKED_BY=0` turns the hold off.

A Backlog issue that an open PR may already do is not launched (`tangentswarm/covered.py`,
tangentswarm #517, #651). Only a closing link counts: an open PR in another swarm repo whose
closing references (`Fixes`/`Closes owner/repo#N`) name the issue. A mention in a PR body or in
another issue's body is no link. A PR in the issue's own repo that closes it is the issue's own
PR and is no doubt from this check.

When the swarm has such a doubt, it does not hold the card in Backlog. It posts one question on
the issue (a Needs Input question, `<!-- swarm-needs-input -->`) that names the PRs, and moves
the card from Backlog to Needs Input. The board owner answers like any other Needs Input
question: leave the card there (or move it to Blocked) when the PR does the issue, or move it to
Backlog to start a worker. A card that the owner moved from Needs Input to Backlog or Active
starts, unless a new open PR closes the issue since the question; then the swarm asks again.
Any other column (Blocked, Triage, no card) is no start. The card is read again right before
the move to Needs Input: a card that a person moved meanwhile is not moved. There is no
override label.

Both Backlog pickers read the open PRs of each swarm repo through a cache (`SWARM_COVERED_TTL`,
default 600 s, keyed by `owner/repo`), only when a slot is free. Each launcher reads again right
before it makes anything. A failed read holds the issue for that pass. `SWARM_COVERED=0` turns
the check off.

A PR that is closed as a duplicate holds its issue (`tangentswarm/kept.py`, tangentswarm #981).
When a PR is closed without a merge, its open issue goes from Active to Backlog, and a new worker
can start. But when an answer on the closed PR (the human's words, or the board owner bot's
answer) says that another open PR of the same repo keeps the work ("keep the work in #1441", "a
duplicate of #1441", "#1441 is the PR for #1416"), the issue stays in Active. The launcher starts
only Backlog issues, so it opens no new PR before the kept PR has its closing link. The hold is
one record in `kept.json` in the state directory. It ends when the kept PR merges or closes: an
issue that no PR closes then goes to Backlog. When another closed PR of the issue has no such
answer, the hold stays. The hourly sweep ends a hold whose event was lost. No other swarm move
(the sweeps, an approval, an unblock) puts a held issue in Backlog.
To start a worker during a hold, move the card to Backlog.

An answer "close without merging" is carried out (`tangentswarm/closeanswer.py`, tangentswarm #987).
A platform worker can stop with only the Start commit in its PR and no done report. When the newest
answer of the human or of the board owner bot says to close that PR without merging, the Stop hook
closes it. It does not mark the PR ready, and it does not move the card to Auto Review. A question
that is newer than the answer stops this. But a question that asks only who does the close, or says
that the worker cannot do it, does not stop it (tangentswarm #991). A question that also has another
choice, or that doubts the answer, does. A parked worker does not stop again, so the hourly sweep of
the watchdog also closes such a PR when it has no live worker and no worker on its way. When the same answer keeps the issue open ("keep #1408
open", "hold #1408"), the issue goes from Active to Discuss, never to Backlog, so the launcher opens
no new PR. When the answer names an open blocker ("blocked by #1415", "until #1415 is merged"), the
issue gets the "Blocked by" link and the `blocked` label, and goes to Blocked. An answer that asks
for a new worker or PR holds nothing. To end the hold in Discuss, move the card to Backlog.

A comment that the swarm posts carries a `<!-- swarm-...` marker. The webhook and the
sitting-cards check read such a comment as the swarm's own: never as a Michal comment, an answer
or a triage wake. A bot or a worker that writes a status note by hand with Michal's login ends it
with `<!-- swarm-note -->`; the triage wake and the worker briefs say so (`webhook.NOTE_RULE`,
tangentswarm #1024). `webhook.NOTE_OPENINGS` matches the known notes from before the marker by their
first words. Two kinds of comment have no marker on purpose: "Sent back from Ready", because the
relay to the worker skips a marked comment, and an answer that the swarm API posts for an owner bot,
because it is an answer.

### Cloud worker model: model:<name> (tangentswarm #256)

A label on the issue picks the model of its Cursor cloud worker, in the same form as the agent
labels above: `model:<name>`, for example `model:grok-4.7`. With no model label, the launch uses
`SWARM_CURSOR_MODEL` (or Cursor's default when that is not set). The label only changes a cloud
launch; a local worker ignores it. `cursor_workers.start` reads the issue's labels again just
before the launch, so a label changed since the last try counts, and no restart is needed. The
name must be one that the Cursor API lists (`GET /v0/models`); case is ignored, and the API's
spelling is sent. When the name is not listed, the label has no name, or the issue has two model
labels, nothing launches (never on the default instead): the PR card goes to Needs Input with a
plain-English question that lists the models Cursor knows. The unstarted record stays, so the
start retry launches once the label is fixed; then move the card back to In Progress. The same
question is asked once. A failed read of the labels or of the model list launches nothing, and
the start is retried.

### Cloud worker billing refusal (tangentswarm #708)

When Cursor refuses a cloud start for billing (HTTP 402, or 400/403 with words such as "prepaid
balance", "billing" or "quota": `cursor_api.BillingError`), the swarm does not retry it in the
cloud. The PR's unstarted record becomes a local Claude start: its setup is redone with the
local brief and Runner tmux, and the start retry starts it on tcode within the Claude cap. The
refusal sets a hold in `slots.json` (`cursor_hold`): no new issue is picked for a cloud worker
for `SWARM_CURSOR_BILLING_HOLD` s (default 21600, 6 h). One alert (a swarmbot wake) goes out
per hold, not one per PR or retry; a failed alert is sent by the next refusal. A temporary error
(5xx, 429, a timeout) is still retried in the cloud. To end the hold early after adding funds,
remove `cursor_hold` from `slots.json`.

### Where finished work goes: the human-review label (tangentswarm #210)

Michal decided this on 2026-12-05. After the Merging step, the `human-review` label alone
picks the next column (`board.after_staging`):

- The PR, or an issue it closes, has `human-review`: **Human Review**. There is no cap and
  no slot count. Michal tests the PR on staging and approves it by moving the card to
  Ready. No tool makes that move: `board.move_card` refuses Human Review -> Ready
  (`HumanApprovalOnly`), and every tool move into Ready names its source column.
  Any move of the card from Human Review to Ready is the approval, whoever made it: Michal,
  or a bot such as minbot that moves the card outside the swarm tools (tangentswarm #487).
  The webhook does not check the sender. The approval removes the label (tangentswarm #472): on a move from Human Review to Ready,
  swarm-webhook takes `human-review` off the PR and off every issue it closes, in any
  repo (`boards.drop_review_label`), and logs it in its `done` list. A later head (a merge
  from main, a Codex fix) then routes Merging -> Ready like any unlabeled PR, with no second
  Human Review stop. A swarm move into Ready removes nothing. A removal that did not take is
  an error of the delivery; the label stays and the PR comes back to Human Review.
- No label: **Ready**. The card's entry wakes the board owner bot (tangentswarm #208),
  which merges it to main or sends it back.

A board without a staging site (Project 6 and the boards in `[[boards]]` with no `staging`)
skips the Merging step: the MinBot pass routes the card from Auto Review by the same rule.
There is no automatic Ready -> Human Review move on any board.

Every PR in Human Review must merge cleanly with every other one (tangentswarm #178, now
for all of them), except a PR with the `blocked` label (tangentswarm #1032). On Project 4 the Merging place builds pre-staging from main, every Human
Review and Ready head and the PR in the place; a conflict of that PR sends it to In Progress.

A Ready -> In Progress move is the board owner bot sending the PR back. It comments first,
then moves. swarm-webhook relays the comments since the head and before the move to the
worker. A reject from Human Review relays only the comments before the move too.

A revision request on a PR in Human Review also sends it back (tangentswarm #844). It is a
comment or review by Michal, or by the board owner bot for him, whose first line asks for
revisions ("revisions requested", "please revise", "not approved"), that says "this PR is not
approved", or a review with the state "changes requested" (`webhook.revision_request`).
swarm-webhook moves the card to In Progress. That move is then a reject, so the worker gets the
comments and is resumed or started. Any other comment leaves the card in Human Review. A
request older than the head moves nothing. A request older than the card's entry into Human
Review moves nothing and wakes swarmbot. This works on every board that runs the swarm flow.

A Ready PR that already passed Merging at its head is on staging and waits for its merge
(`fill.staged`); a merge to main rechecks it against the new main. The live `~/bin/hr-gate`
and `~/bin/pending-promote` are not in this repo; the swarm runs neither for a card move.

### More repos on Project 4 (tangentswarm #594)

The `[project]` entry can list more than one repo. The staging cascade serves
`tangentcode/platform` only. Every other repo of the entry runs the flow of a board without
staging, on the same project:

```toml
[project]
number = 4
repos = ["tangentcode/platform", "tangentcode/minavo.app"]
staging = true          # or the list of the staged repos: ["tangentcode/platform"]
window_code = { "tangentcode/platform" = "mn", "tangentcode/minavo.app" = "mnv" }
```

- `staging = true` stages `tangentcode/platform` when the entry has it next to other repos.
  A list names the staged repos. A repo in the list that is not in `repos` is refused at load.
- With no `repos` key the entry has `tangentcode/platform` only, as before.
- The swarm makes two boards from the entry: the staging board (the staged repos) and its
  flow part (the other repos). They have the same project number, ids, columns and bots.
  `board.for_repo` gives the part of a repo. A command that takes a board number
  (`--promote-board 4`, `--ready-sweep 4`) runs on each part that it serves.
- A repo of the flow part gets what a `[[boards]]` repo gets: the Backlog pull and the no-AI
  launch (`tslaunch`), the MinBot pass from Auto Review, the CI gate and the plain Ready merge
  (`swarm-ready-merge`). Its coordinator and exception bot is minbot, as for platform.
- The layout is per repo: the plain checkout is `~/ver/<repo name>` and each worker tree is
  `~/ver/<repo name>.<slug>` (`~/ver/minavo.app.<slug>`). The first launch clones a missing
  checkout (tangentswarm #535) and trusts the new worktree before the agent starts (#549).
- A window code has no dot. The default code of `minavo.app` is `minavoapp`; one `window_code`
  string in `[project]` (the default `mn`) names the staged repos only.
- A card move on the project names no repo. The webhook reads the card's repo, then takes the
  part. The platform readers (the board cache, `active-gate`) keep platform cards only.

### Dependabot PRs need no closing link (tangentswarm #576)

The closing-link rule: a PR must close at least one issue, or the swarm does not merge it. The
MinBot check sends such a PR back to its worker, the Merging place does not let it in, and the
plain Ready merge sends it back (tangentswarm #467).

A Dependabot bump is the one exemption (`tangentswarm/noissue.py`). It has no issue, and
Dependabot writes the PR body again on each rebase, so a closing line that somebody adds does
not stay. tangentstorm/b4#81 and nine older bumps were held for ever.

- The author decides: `dependabot[bot]` (REST), `app/dependabot` (the gh CLI), or the login
  `dependabot` with the type Bot (GraphQL). The title, the branch name and the labels do not
  count: anybody can set those. A PR by a person, or by another bot, with no closing link
  is still held.
- Only the closing-link check is passed. Every other step is the normal flow: CI, the Codex
  round, the MinBot review, the Merging place, the route by the `human-review` label and the
  merge script. A Dependabot PR with a conflict, red CI or an open review thread is handled
  as any other PR.
- The readers of the closing issues take "no closing issue" as "nothing to block and nothing
  to unblock" for it: the blocked-by check reads only the PR itself, the merge closes and
  moves no issue, and the Backlog pick counts no issue as taken.
- The one-Active-issue check (`tangentswarm.oneactive`) files no issue for it and does not
  edit its body. The sanity check has no `flow-pr-active-count` finding for it.
- A worker brief for such a PR (the idle sweep, a lifted hold, a rework start) does not ask
  for a closing line. It says that the PR needs none.
- The Merging place reads the PR with hr-gate, and that read has no author. So for a PR with
  no closing link the place reads the author with one REST call before it refuses the PR.
  When that read fails, no PR is refused: the next read decides.

### The Merging place: one PR at a time (tangentswarm #211, #381)

The Merging place (`tangentswarm/stagingplace.py`) is the only Merging behavior. There is no
flag (tangentswarm #381, Michal 2026-12-07: "I don't even want it to be a flag. I want this to
be the behavior."). The old fill is gone: no pull from Ready into Merging, no
`hr-gate --apply` of a pulled PR, no fast path from Merging to Human Review, no re-gate of a
leftover Merging head, and no Merging floor (`fill.plan`, `SWARM_PROMOTE_PULL`,
`SWARM_STAGING_FLOOR`, `--floor`).

- A PR that passes its MinBot check in Auto Review waits for the place on that head. It does
  not move to Ready. tangentswarm #741: on a board with a `Merge Queue` option id in its
  `options` table, the card moves to the Merge Queue column and waits there. Without the id it
  stays in Auto Review, as before. Rollout: deploy the code first, then add the `Merge Queue`
  Status option on the board, then put its id in the config. Each cascade pass also moves a
  waiting Auto Review card to Merge Queue (a failed move, or a PR that waited before the
  column existed), and moves a Merge Queue card that does not wait on its head back to Auto
  Review. A new head in Merge Queue goes back to Auto Review (the webhook, and the place).
- Pre-Merge (tangentswarm #795). The pipeline is Auto Review -> Pre-Merge -> Merge Queue ->
  Merging -> Human Review or Ready. On a board with option ids for `Merge Queue` and
  `Pre-Merge`, a PR that passes its MinBot check goes to Pre-Merge, not to Merge Queue. Each
  cascade pass checks every Pre-Merge PR, many at once (`Place.premerge`): hr-gate's rows on the
  head without row 6 (served) and row 9 (stack-clean), which need the staging deploy and the
  PRs ahead, and the body status text (#130). A PR is checked again at most every
  `SWARM_PREMERGE_EVERY` s (60). A pass moves the card to Merge Queue; its waiting record
  starts there, so the queue order counts from that time. A hard failure goes to In Progress
  with one comment and one relay. A wait on worker jobs (7a screenshots from a local run of the
  real app, 7b body, status text) relays the jobs and keeps the worker running, with the same
  clocks as the place: resume at 5 and 20 min, In Progress after 60 min with no progress. Any
  other wait goes to In Progress after `SWARM_PLACE_TIMEOUT` (90 min). A new head goes back to
  Auto Review. A Pre-Merge card with no record (a hand move) gets one: its checks include the
  MinBot rows. Rollout: deploy the code first, then add the `Pre-Merge` Status option on the
  board, then put its id in the config. Without the id, nothing changes.
- Merging (tangentswarm #795). The column with the internal key and option name `Pending` was
  shown as Staging. It is shown as Merging now; its option ids stay the same (as Parked ->
  Blocked kept its id, #432). The swarm reads `Staging` and `Merging` as the same column, so
  the GitHub option can be renamed at any time. Merging does only the work that depends on
  main or on other PRs: the local tests on the head merged onto the current `origin/main`
  (`localtests.merge_main`; a conflict sends the PR back), the pre-staging deploy and its
  served check, and the full gate again (row 8, row 9, a new head, a draft and the closing
  link can change while a PR waits).
- When the Merging column is empty, `swarm-advance --cascade` takes the next waiting PR in
  pick order. A PR without the `human-review` label enters only when no other unlabeled PR
  is in Merging or Ready.
- The manual order (tangentswarm #781). The Merge Queue modal of the status page
  (`web/README.md`) can reorder the waiting PRs and cancel the PR in Merging. Both are kept in
  `place-order.json` next to `place.json` (`tangentswarm/queueorder.py`, keyed by repo, with
  its own lock, so a write of the page is never lost to a place pass). A PR in the manual order
  goes before every PR that is not in it, also before a fast-track PR. A PR that waits no more
  leaves the order at the next pass, so when it comes back it goes to the back. Cancel names
  the PR and its head; the place acts only when that PR holds the place on that head, and
  drops the request otherwise. It moves the card back to the queue column, stops the local
  test run (`localtests.cancel`), marks the PR `canceled` at the back of the queue, and starts
  the next waiting PR in the same pass. A failed move keeps the request for the next pass.
- In Merging: the tests on the head (local tests: merged onto main), the
  pre-staging deploy, the served check and hr-gate's rows. A pass moves the card by its label: Human Review or Ready. A new head goes back to
  Auto Review; a red test or a conflict goes to In Progress.
- CI runs once per head, here (tangentswarm #531). A push to a PR branch starts no test run:
  the test workflows (`SWARM_STAGING_TESTS`) have no `pull_request` trigger, and the place
  starts each one by hand (`workflow_dispatch`) on the head branch, once per head. Auto Review
  and the MinBot check do not wait for them. The place starts only the workflows that the
  PR's files need: a workflow with no `pull_request` trigger is judged by its `push` path
  filters, as hr-gate row 5 does. A file list that is empty or may be cut (100 files or more)
  skips no workflow.
- A red test run leaves with one PR comment and one relay to the worker. Both name the
  workflow, the failed job and the run URL. The comment ends with the last
  `SWARM_CI_LOG_LINES` (40) lines of the failing log (`gh run view --log-failed`; each line
  cut at `SWARM_CI_LOG_WIDTH`, 300). The relay is one line, so it has only the last
  `SWARM_CI_LOG_RELAY` (1500) chars of that log. A log that cannot be read never stops the
  send-back.
- `swarm-promoted` queues the cascade when main moves, and as a backstop while the place
  holds a PR or a PR waits for it (every `SWARM_PLACE_EVERY` s).
- `swarm-promoted` also queues the cascade every `SWARM_WAITERS_EVERY` s (300) while the
  revive queue or the held worker starts in `slots.json` are not empty (#709). Only the cascade
  runs them, so with no webhook event they waited for hours. The check reads local files
  only. The request goes through the gate queue and the rerun flag, like every other cascade.
- The same timer retries a new-work start that a capacity gate (CPU load, worker memory or the
  Claude cap) refused while a slot was free and Backlog had work (#994). The signal step, or the
  launch that was refused, writes a `refused` record in `slots.json`, keyed by owner/repo. The
  cascade is queued once the capacity admits a start again, and the next signal step with no
  refusal drops the record. The boards without staging that the swarm runs need no record: their
  Backlog pull runs every `SWARM_P6_PULL_EVERY` s (300) in any case.
- A cascade request waits for a fixed window of `SWARM_CASCADE_DEBOUNCE` s (20, always 10 to
  30), so a burst of events makes one cascade (#967). A later event never moves the end of the
  window. An event during a cascade makes one more cascade, after its own window.
- The place backstop and a `.deploy-sha` look are skipped, with no process, while nothing
  changed since the last complete cascade: no new row in the events DB, the same board cache
  and the same `.deploy-sha` values (`tangentswarm/cascadegate.py`, #967). After
  `SWARM_CASCADE_FALLBACK` s (540) the cascade runs again without a change. The record is
  `SWARM_CASCADE_DONE` (`~/.local/state/swarm-flow/cascade-done.json`). A cascade that failed,
  met a rate limit or skipped a step leaves no record. All other requests always run.
- A GitHub rate limit does not stop the place until the reset (#520, platform #913). GraphQL
  and REST have separate quotas, so the place reads the entry (head, branch) and the files of
  the tests step by REST when GraphQL is limited: the tests of a PR that enters during the
  limit start at once. The gate step needs GraphQL. A pass that the limit stops saves its
  progress, and its PR is kept in the skipped-promote queue (`tangentswarm.limitq`,
  `~/.local/state/swarm-flow/limit-queue.json`, keyed by repo and PR), which survives a
  restart. `swarm-promoted` looks at the queue every `SWARM_LIMITQ_CHECK` s. It asks
  `gh api rate_limit` (free of quota) when an entry is due (the reset + `SWARM_LIMITQ_SLACK` s)
  and, while a long wait is ahead, every `SWARM_LIMITQ_PROBE` s. When GraphQL has points
  again it queues the cascade at once and ends its own rate-limit pause. While the limit is
  on, it queues `swarm-advance --place` (one pass of the place and nothing else) every
  `SWARM_PLACE_EVERY` s, and its pause still drains the gate queue. At its start it queues
  every kept pass again. A pass that ran to its end clears the queue; an entry is given up
  after `SWARM_LIMITQ_MAX_AGE` s (the backstop above still runs the pass).

### swarm-staging-tests: local or GitHub Merging tests, per repo (PR #677)

The tests step of the Merging place and the Ready merge of a staged repo need the Linux tests
to pass on the PR head. Each repo has one of two modes:

- `github` (the default): the place dispatches the GitHub test workflows, as above.
- `local`: the place runs the repo's `scripts/affected-tests` on this host
  (`tangentswarm/localtests.py`). The groups run in `~/bin/test-slot` (up to 2 at once, below), in
  a detached worktree of the repo's own (`~/.local/state/swarm-flow/local-ci/<owner>__<repo>`),
  with `node_modules` installed by `npm ci` from the head's own lockfile (cached by its
  digest). Python tests use the runner's own venv, built from the repo's
  `python_requirements` (for tangentcode/platform: what its GitHub Merging jobs install) and
  cached by their digest; it never borrows a worker tree's venv (tangentswarm #712). A red
  vitest file gets one serial retry. One local run at a time on the host, for every repo. A
  pass satisfies hr-gate row 5. A runner setup error (a venv that cannot be built, or a test
  package that the venv lacks: `No module named X` for an X that is not a module of the repo)
  is status `error`: the PR holds, nobody sends it back, and the run starts again after
  `setup_retry_minutes`. A runner that died, was interrupted or did not start is also `error`,
  but its run starts again after `runner_retry_minutes` (default 2), at most `runner_retry_max`
  (default 3) times in a row for one head; then it waits `setup_retry_minutes`. The runner
  runs in a transient systemd user scope of its own (`swarm-localtests-*`), so a restart of
  `swarm-promoted` does not kill an in-flight run (tangentswarm #772). A run record is kept per repo and head
  (`~/.local/state/swarm-flow/local-tests/<owner>__<repo>/<head>.json`). Its `suites` list
  (tangentswarm #799, `tangentswarm/suiteprogress.py`) has one entry per suite of the repo
  (the `suites` setting, or every group of `scripts/affected-tests`), saved when the plan is
  made: `skipped` (with why: not affected, not in `suites`, or only in the full CI of `main`), `queued`, `running`, `passed`,
  `failed`, `error` or `canceled`, its own start, end and elapsed time, and the test counts
  (`completed`, `total` when the output gives it, `failed`, and the `compiling` phase). The
  runner reads a running group's new output every 2 seconds for its counts (vitest files and
  summary, cargo `running N tests` and result lines, unittest `-v` result lines and `Ran N`).

**Watch it: the merge-queue window (tangentswarm #779).** After each pass `swarm-promoted` makes
the tmux window `agents:merge-queue` when it is gone (`tangentswarm/mergequeue.py`;
`SWARM_MERGE_QUEUE_WINDOW` names it, `''` makes none). The window runs
`python -m tangentswarm.mergequeue follow`: it prints the `place: ...` lines of the cascade log
and follows the log of the local run of the PR in the place, switching to the next run log when
a new head starts. It stays open between runs and prints an idle line. The runner itself still
runs detached in its own scope. The window runs no Claude, its name has no ticket and its
directory is `~/.local/state/swarm-flow`, so it counts in no slot and no park, stall, pane
watch or merge cleanup treats it as a worker. On the status page, the **Merge Queue** button
after **Events** opens the window in the live pane popup, and the indicator next to it shows
what the runner does (`#1163 tests 2/4 suites`, `2 waiting`, or a green check mark and `empty`)
and a time in the heat colors of the Table stopwatch. For a PR in Merging the time is the total
time since it entered Merging, which no step change resets; the color is the age of its last
progress, so a run that stopped moving shows red (tangentswarm #799). The tooltip has the suites
and the step age. The Merge Queue modal's pinned Merging card shows the same total time and one
bar per suite of the local run: skipped grayed out, queued empty, running filled from
`completed/total` (striped when the total is not known), passed green, failed red with the
failing count. On the GitHub path it shows the time and the step, and no bars.

The switch changes no GitHub workflow file, so it is reversible at any time. A GitHub run
that was already dispatched for a head finishes as a GitHub run.

```sh
swarm-staging-tests                                  # the mode of each repo, and why
swarm-staging-tests tangentcode/platform local       # switch one repo to local
swarm-staging-tests tangentcode/platform github      # switch it back
swarm-staging-tests tangentcode/platform config      # clear the switch: config.toml decides
swarm-staging-tests tangentcode/platform status --head SHA   # the local run record of a head
```

The mode of a repo is the first of: the switch above (the file
`~/.local/state/swarm-flow/staging-tests.json`, read on every pass, so no restart), the
`[staging_tests] mode` table in config.toml, the prototype file
`~/.local/state/swarm-flow/test-mode` (tangentcode/platform only), and `github`. A repo whose
checkout has no `scripts/affected-tests` stays on `github`. The other `[staging_tests]` keys
(checkout, venv, python_requirements, python, suites, full_only, postgres_bin, timeout_minutes, wait_timeout_minutes,
setup_retry_minutes, runner_retry_minutes, runner_retry_max) are in `config.example.toml`.

`timeout_minutes` (default 30) counts only test execution (#737). The time a run waits for
`runner.lock` (another local run) or for a test slot (`test-slot`) does not count. That wait has
its own cap, `wait_timeout_minutes` (default 180). The run record keeps `wait_s` and `exec_s`,
and each group keeps `duration_s`, `wait_s` and `exec_s`; the runner log prints both. A run
that hits either limit fails with "local tests timed out ..." (the error names the limit). That is
a local failure like any other: the PR goes back with this reason and the end of the log, and no
GitHub Actions run starts (#837). When the PR enters Merging again, its tests run here again.

Nothing a run starts may outlive it (#763). Each group carries `SWARM_LOCALTESTS_RUN=<run tag>`
in its environment (the tag is in the run record). When a group ends, on pass, fail or error,
the runner kills every process with that tag, also a detached mna driver or a browser in its
own systemd scope, and checks that none is left. A timed-out or dead runner has its tagged
processes killed by the next verdict. Before each group, the runner also ends every mna
session in the test homes under its `CARGO_TARGET_DIR/tmp` (found by the `TMPDIR` of the
driver and browser): one run at a time holds `runner.lock`, so such a session is a leftover.
A process that will not die, or a group that fails on `session "..." is already running`
for a session older than the group, is status `error` (run again later), not a PR failure.

**The auth suites (tangentswarm #838).** For tangentcode/platform the runner runs the `auth` group
of `scripts/affected-tests` two times, as the two jobs of `auth.yml` do: `auth` on SQLite, and
`auth-postgres` on Postgres 17. A `suites` setting names each of them on its own.
`auth-postgres` runs under `tangentswarm/testpg.py`: it makes a new cluster in
`~/.local/state/swarm-flow/local-pg`, starts it on a free port of 127.0.0.1 with a random
password, sets `AUTH_TEST_DB`, runs `npm test`, stops the server and removes the cluster. It never
uses the host's own Postgres on port 5432. The host needs the Postgres 17 server programs
(`postgres_bin`, default `/usr/lib/postgresql/17/bin`) and the `en_US.UTF-8` locale. A server that
does not start, or that dies during the tests, is status `error` (run again later), not a PR
failure. `auth` has no tracked lockfile, so its packages come from `npm install`, kept per
`package.json` and Node version in `local-test-deps`; remove `auth-unlocked-*` there to get newer
packages. The runner tests PR heads merged onto main; it does not run on a push to main. The nightly run of
main (swarm-scheduled-ci) has both groups too.

**Unit tests only (tangentswarm #918).** The Merging run of a PR runs unit tests. The full suite runs
on `main`, in the hourly full CI of the host and in the nightly run (swarm-scheduled-ci).

- The groups in `[staging_tests] full_only` (default `mna-app` and `mna-diagram`) never run for a PR,
  also when `suites` names them. The nightly run has them, also when `suites` does not.
- A plan that is the whole Vitest suite (`npm run test:run` with no file) becomes the `unit-core`
  files of the repo's `scripts/test-suites` and the changed test files. A repo without them skips
  the group. Both cases write a note to the run log and the run record.
- A dropped suite is `skipped` in the run record, with the reason `only in the full CI of main`.
- The status page shows the last hourly full CI run (web/README.md, "The full CI").

**Speed (tangentswarm #803).** The Merging groups run in test-slot's Merging slice, not in the
workers' slice (test-slot, item "Merging jobs" below), and up to 2 groups of a run run at once.
The `[staging_tests]` keys (one value for every repo; `config.example.toml`):

- `vitest_workers` (default 2): the runner rewrites the `--maxWorkers=1 --no-file-parallelism`
  that `scripts/affected-tests` puts on its vitest commands (the `vitest` and `api-docs` groups
  and the flaky-file retry) to `--maxWorkers=2`, without `--no-file-parallelism`, and sets
  `VITEST_MAX_WORKERS`/`VITEST_MAX_THREADS`. Worker vitest runs keep 1 worker.
- `memmax` (default `3G`): the memory cap of each Merging test-slot job (`TEST_SLOT_MEMMAX`).
- `parallel_groups` (default 2): the groups of one run at once; 1 runs them one after the
  other, as before. The run's priority hold wants that many slots, and test-slot has a
  Merging-only slot (`TEST_SLOT_STAGING_SLOTS`), so two worker jobs still never run together.
- `parallel_mem_floor` (default `3G`): a second group starts only when `MemAvailable` is at
  least this; else it waits for the running group. `mna` and `mna-diagram` never run at the
  same time (they share `CARGO_TARGET_DIR` and its mna test homes).

Each group has its own run tag, `<run tag>-<group>` (`group_tags` in the run record), and its
own output file, which the runner adds to the run log when the group ends. The end of a group
kills only the processes with its own tag, and the mna session cleanup before a group skips the
sessions of a sibling group that runs. A dead or timed-out runner and a cancel end the run tag
and every group tag. A failed group stops new groups from starting; a group that runs is let
finish, and its result is recorded too (`parallel_with` names the groups it ran with). The log
says which groups ran together, with `MemAvailable` at the start of each, and when a group
waited for the memory floor.

### swarm-flow: the just-in-time flow

### swarm-flow: the just-in-time flow

`swarm-flow` enforces methodology#56. Columns are matched by option id
(`tangentswarm.board`).

```sh
swarm-flow step [--dry-run]   # says that the Merging place moves the cards; nothing else
swarm-flow event NAME < JSON  # from the GitHub hook: steps only on a Status change or a merge
swarm-flow status             # Human Review, Merging, Ready
swarm-flow merge-work N SHA   # merge one tip into work under the lock (clean merges only)
```

`swarm-flow step` does no pull, no `hr-gate --apply` and no promote (tangentswarm #381): the
Merging place does that work, one PR at a time.

Pre-staging (`tangentswarm/prestaging.py`, tangentswarm #209) still builds each PR's
pre-merge on its ONE preview branch, `<branch>-premerge` (tangentswarm #172, Michal
2026-12-01 2:04-2:05 PM ET: "delete and reuse the branches"). A real conflict leaves future
main on that branch, and the PR's worker resolves it there only; nothing is ever merged
into the PR's own branch. A merge or a close of the PR deletes its preview branches and its
record. A branch that heads an open PR is never deleted. `swarm-preview-cleanup` (a dry run
with the counts) and `swarm-preview-cleanup --apply` delete the old `-vN` branches.

**One MinBot check (tangentswarm #154, Michal 2026-12-01).** `advance.minbot_check` is the
one check of a PR at a head: the head is the one Codex reviewed, the PR is not a draft, no
open question for Michal on the PR or its linked issue, no conflict with main, not stacked on
unmerged work (tangentswarm #164, below), no open Codex thread on the head, Codex clean on the head, and every CI job on the head green. Three
places run it: the MinBot step (`swarm-advance --minbot N`, for a card in Auto Review or in
Ready) and hr-gate condition 4 (`gatechecks.minbot_pass` on the current head), which the
Merging place runs. No "MinBot pass" comment is posted, and nothing waits on one. In Auto
Review a pass leaves the card there, waiting for the Merging place on that head, and
resolves the addressed Codex threads; a conflict, a stacked PR or an open thread on the head sends it back to rework. In Ready a pass
only resolves the addressed threads and queues the cascade. Green CI on a Ready head queues
the check. Every run writes one `minbot-check` event row.

**Empty diff and shared commits (tangentswarm #174, Michal 2026-12-01).** `minbot_check`
has two more plain facts, with no AI and no comment needed. So they run on every card move:
the MinBot step and hr-gate condition 4.

- **Empty diff.** GitHub says the PR changes no file against its base (`changedFiles` is 0).
  The card goes to Needs Input, and the PR gets the question once per head: "This PR has no
  changes left, probably because another PR already merged them. Close it as superseded?"
  (platform #611: #613 had pulled in its branch, #613 merged, then #611 merged main).
  A PR whose only commit is the empty Start commit gets no such question: it was never built, and
  it is held (tangentswarm #432). The exception is a finished no-code PR (tangentswarm #946,
  `tangentswarm/nocode.py`): the work was done outside the repo, for example a board setting. It
  is finished when its worker says so in the PR body ("There is no code change in this PR."), when
  a Project 6 worker reported done on that head, or when Michal or the owner bot posted a
  comment with only "No-code waiver" on its first line (the reason goes below it; a condition makes
  it no waiver, and "No-code waiver revoked" ends one). Then the other
  facts of the check decide, and the PR advances and closes its issue like any other.
- **Commits from another open PR.** The PR has a commit (not on main yet) that another open PR
  also has (`advance.carried`, a GraphQL read of ALL the open PRs, page by page, and their
  last 100 commits; a page that fails is a failed read, never a part of the list). Of two PRs
  that share work, the parent owns it (`tangentswarm/ancestry.py`, tangentswarm #1068). The parent is
  the PR that has the shared commits on its own first-parent line, above its `Start #N` commit. A PR
  stacked on it has them below its own Start commit, and a PR that merged its branch has them on a
  second parent. So a parent never waits for its child, also when it merged main so often that it
  has more commits (platform #1334 waited for #1472, the PR stacked on it). With no Start commit, the
  base branch, the force-push history and the times decide. Only when ancestry cannot tell does
  `advance.land_order` decide: fewer commits first, then the lower number. The PR that does not own the
  work is held back from Ready, Merging and Human Review. The reason names the PR that has to land first; in
  Auto Review and Ready it is also a "MinBot check" comment, once per head. The failed-check
  record of a held Auto Review PR names the PRs it waits on, so the cascade retries it when
  one of them merges or closes (a close without a merge wakes the cascade for it).

**PRs that wait for each other (tangentswarm #1068, `tangentswarm/waitcycle.py`).** Right before each
full sweep of the `blocked` holds (`blocked.SWEEP_EVERY` s), swarm-promoted builds the wait graph of
the open PRs of all swarm repos. It has every kind of hold: shared commits, native "Blocked by" links
and `Blocked by:` comments of a held PR and of the issues it closes, "Builds on" and "Depends on" lines,
and base branches. In a cycle, each hold of a PR on a PR that is built on it is dropped, so the parent
can land and the others wait for it in order.

- Nothing is deleted on GitHub. The drop is a record in `wait-cycles.json` in the state directory. The
  check of shared commits leaves the dropped PR out, and the `blocked` check reads the blocker as ended, so
  the label comes off in the same sweep. A parent in Blocked that Codex already reviewed goes to Auto
  Review and is marked ready, with no new round for its worker.
- One link or comment can stand for more than one wait, for example when two open PRs close the blocking
  issue. It is dropped only when each of those waits is one of a PR on a PR that is built on it.
- A new cycle counts only when a second read shows the same one.
- The record ends when a PR of the cycle closes, or when the other holds of the cycle are gone.
- One Methodology incident per cycle names the PRs, each hold and where it comes from, and the dropped
  holds. New heads of the same cycle open no second one. When the commits do not show a parent, nothing is
  dropped, and the incident says that a person has to choose.

**The same review round again and again (tangentswarm #1068, `tangentswarm/samerounds.py`).** A round ends
when a check in Auto Review fails on a head. Rounds count together while the reason is the same and the
PR's own commits are the same. A merge of main is not a change of its own; a rebase is. At
`SWARM_SAME_ROUNDS` (3) such rounds, the card stays in Auto Review: no relay, no move and no "MinBot check"
comment. One Methodology incident names the PR, the reason and the count. The check still runs, so the PR goes on
when the reason is gone. A pass or a new commit of its own starts the count again.

**A PR built on unmerged work shows only its own changes (tangentswarm #164).** Platform
PR #614 was built on the work branch but targeted main: GitHub showed 636 commits and 779
changed files, of which 27 commits were its own, and Codex reviewed the whole work branch.
Two rules (`tangentswarm/stacked.py`):

- The launchers. An issue body with a line `Builds on #X` (or `Depends on #X`), where #X is an
  open PR of the same repo, gets its start commit on origin/<X's branch> and a draft PR that
  targets that branch. The PR body says `Builds on #X` and gives a link that compares against
  that branch. So the new PR shows only its own commits and files. A reference to another
  repo, or a PR that is closed, merged or from a fork, gives the usual PR on main. The merge
  checks still refuse a base other than main, so the PR merges only after #X does. An issue
  with an open native "Blocked by" issue is never launched (tangentswarm #189, above), so it
  never gets a stacked PR: it starts from main once its blocker closes.
- The merge check. A PR's own commits are the first-parent chain from its head back to its
  start commit (`Start #N` or `Start work on <repo> #N`). `minbot_check` (fact `stacked`) and
  the Project 6 merge check fail a PR that has at least `SWARM_STACKED_MIN` (10) commits that
  are not its own and at least `SWARM_STACKED_RATIO` (3) times as many commits as its own. In
  Auto Review it goes back to rework with the two fixes: put only its own commits on main, or
  set its base to the branch it builds on. A PR with no start commit in its last 100 commits
  is not judged.

**Stall notices.** The notice channel is a JSON POST `{source, kind: "stall", pr, text, at}`
to the URL in `~/.config/tangentswarm/stall-url` (`SWARM_STALL_URL_FILE`; optional bearer
key in `stall-key`, `SWARM_STALL_KEY_FILE`). With no URL, swarmbot is woken instead.
(tangentswarm #381: the old fill's "the top Ready PR blocks the flow into Merging" notice is
gone with the fill.)

- **Checks that GitHub could not start** (tangentswarm #163). When the newest run of a
  workflow on a PR's head ended in `startup_failure`, no test ran: the cause is usually a
  broken workflow file, an Actions spending or minutes limit, or a GitHub outage, and a
  worker cannot fix it. Such a head is never "CI green": the MinBot check fails it, and
  swarm-webhook gives no worker relay. Michal gets one plain-English notice (the PR, since
  when, the run link) per repo, PR and head, through the stall notice's URL (or a swarmbot
  wake). It is marked as sent only after a delivered POST. Every cascade pass checks such a
  PR again, so a re-run that starts lets it move on.
- **Failed workflow runs: one alert per run** (tangentswarm #322, Michal 2026-12-07). A
  failed run (failure, timed_out, startup_failure) with no PR on a swarm-flow repo is
  alerted once, through the stall notice's URL (or a swarmbot wake), and never again. Every
  path uses the same check (`tangentswarm/runalerts.py`): the webhook's `workflow_run`
  event, the swarm-watch pass every `SWARM_RUNS_EVERY` s (900), and bots and hooks through
  `python -m tangentswarm.runalerts check REPO` (exit 1 when it alerted a new failure;
  `status REPO` lists the open ones). The record of alerted run ids, keyed by repo, is
  `~/.local/state/swarm-flow/run-alerts.json` (`SWARM_RUN_ALERTS`); a run is marked only
  after a delivered notice. The failed runs of a gone workflow (deleted, or its file is no
  longer on the default branch) are reported once per workflow, with "the workflow is
  gone". A later success of the same workflow on the same branch resolves a failure, and a
  failure older than that success is not alerted. A new failure is still alerted on the
  first pass that sees it.

There is no parking (tangentswarm #101, Michal 2026-11-17: this replaces the Nov 15 rule
never to move a card into a column with no worker). A conflicting PR out of Ready (the
Merging main recheck, or an Auto Review rework) always goes to In Progress. Its
Claude gets the relay now, or the relay waits for a Claude: a queued revive (`queued` in
slots.json) or, with no worktree, a worker start with the relay as its brief (`unstarted`).
The cascade runs both in the shared pick order when a worker slot or memory frees. Nothing
is held in Ready. swarm-tick and the sanity check
accept such an In Progress card with no live Claude. At start, swarm-promoted deletes the
old `held.json`; the next passes find each conflict again.

The GitHub hook runs `swarm-flow event` on `projects_v2_item` and merge events.

### The blocked label: a hold on purpose (tangentswarm #245, #431)

A bot that holds the merge of a PR (or an issue) until another item lands puts the `blocked`
label on it. The blockers are GitHub's native "Blocked by" relationships (the source of truth
since 2026-12-07) of the item and, for a PR, of each issue it closes. A comment that names the
blocker and the reason is the fallback.

The label follows the links (tangentswarm #590). A PR may have the label only when the issue
it closes has it. An issue may have the label only when it has an open "Blocked by" link to
another issue. So `swarm-blocked hold` never makes a comment-only hold: it gives the issue
(the item, or each issue that the PR closes) a "Blocked by" link to each blocker and the
label, then it posts the comment and puts the label on the item. A blocker that is a PR
counts as the issues it closes, because a link names an issue. The hold is refused when the
PR closes no issue, or when a blocker PR closes none. The sanity check reports a label that
breaks these rules (`blocked-pr-issue`, `blocked-no-link`; docs/sanity-check.md).

An issue can also wait for a condition that is not a GitHub issue or pull request, for example a
network policy (tangentswarm #1048). No link is possible then. Add the label, and name the
condition in a comment line with no `#N` and no issue or pull request URL:
`Blocked by: internet access for the cloud environment`. The sanity check accepts this hold.
Remove the label by hand when the condition is met.

```sh
swarm-blocked hold tangentcode/platform 748 --by tangentcode/tangentswarm#203 \
    --reason "Merging first leaves PRs with manual-dispatch CI only."
swarm-blocked check OWNER/REPO N             # lift one hold if its blockers closed
swarm-blocked sweep [--blocker OWNER/REPO#N] # the same for every open blocked item
swarm-blocked recheck OWNER/REPO#N           # check only what that item blocks (native)
swarm-blocked labels                         # create or update the label on every swarm repo
```

The comment has one `Blocked by: owner/repo#N` line per blocker. A later comment adds its
blockers to the hold; it does not replace an earlier one (tangentswarm #1052). The label description points readers to that comment.
The board card shows the label, as it shows every label of the PR.

- `swarm-ready-merge` and the Project 6 MERGE-READY merge refuse a `blocked` PR.
- The flow leaves a `blocked` PR out of its columns.
- The Merging place leaves a `blocked` PR in Human Review or Ready out of pre-staging and out of
  the conflict check of the gate (row 9), and logs its number and why (tangentswarm #1032). So a
  held PR cannot refuse the PR it waits on. It is built into staging again after the label comes
  off. Row 9 still counts a `blocked` PR whose commits are in the checked head.
- The PR of a held issue waits with it (tangentswarm #607). Each sweep gives an open PR in a
  flow column (not Needs Input) whose issue has the label a follow comment and the label, and
  moves it to Blocked, on a board with a Blocked column. When no issue that PR closes has the
  label any more, the PR loses it and goes back to In Progress with its worker resumed. The
  sanity rule `issue-not-active` skips an issue with the label.
- No PR stays in Blocked without the label (tangentswarm #847). Each sweep also reads the open
  PRs in Blocked of every board (not a board with `flow = "manager"`). A PR without the label
  that came there at least `blocked.UNHELD_GRACE` seconds ago is held or returned. When it has
  an open blocker (a native link of the PR or of an open issue it closes, or its own hold
  comment), the issue gets the link and the label, and the PR gets the follow comment and the
  label. When it has none, the PR goes to In Progress and its worker is resumed. A blocker that
  cannot be read changes nothing: the next sweep tries again. So a Needs Input PR that someone
  moves to Blocked by hand comes back to the flow before the sanity check reports its issue.
- A hold made by hand gets its native link (tangentswarm #1039). When an item has the `blocked`
  label and a `Blocked by: owner/repo#N` comment, but no open native link, the swarm makes the
  link from the comments of the current hold. swarm-webhook does this when the label is added and when the
  comment is posted or edited, so either order works. The 5-minute sweep is the backstop. For a
  PR, the link goes on each issue that it closes. A blocker that is closed gets no link. With no
  such comment nothing is made, and the sanity check reports the item.
- An issue can wait on a pull request that no native link can name (tangentswarm #1047). Write a
  comment on the issue with a line that starts with `Blocked by #9` (or `owner/repo#9`, or the URL of
  the pull request), and add the label. The swarm makes no link from this form, also when the pull
  request closes an issue. A `Blocked by: owner/repo#9` line works the same way only when that pull
  request closes no open issue. The sanity check does not report the issue while the pull request is
  open and not approved. The 5-minute sweep lifts the hold when the pull request is merged, or when
  a person who can write approves its current head in a GitHub review. Then the issue goes from
  Blocked to Backlog as after any lift. GitHub does not let an author approve their own pull
  request: in that case remove the label by hand, and the issue goes to Backlog too. When the pull
  request is closed without a merge, the text hold stays and the sanity check reports the issue.
  Every hold comment of an issue counts, in either form. Each item that they
  name must end, an issue too. A name that cannot be read or does not exist keeps the hold.
- A blocked item never sits in Backlog (tangentswarm #898). An issue or PR in Backlog with the
  `blocked` label, or with an open native blocker, goes to Blocked. An issue with an open
  blocker and no label gets the label first. For a PR, a hold or an open blocker of the issue it
  closes counts too. swarm-webhook does this at once when the label is added and when anyone
  moves a card into Backlog. The 5-minute sweep reads the Backlog of every board (not a board
  with `flow = "manager"`, and not a board without a Blocked column) as the backstop. The sweep
  also finds a "Blocked by" link that was added to a card already in Backlog: the webhook gets
  no event for that. An item with no label and no open blocker stays in Backlog. A person who
  removes the label while a native blocker is still open sees the issue go back to Blocked
  with the label: remove the link to release it.
- A card that waits only on unlanded tickets goes to Blocked, with native blocked-by links and
  the `blocked` label. The sanity check and swarm-colsweep leave an open `blocked` issue in
  Blocked (tangentswarm #432).
- The label comes off only when the full set of blockers has ended (tangentswarm #1052). The set is
  every native link and every `Blocked by:` comment of the item and, for a PR, of each issue it
  closes, in any repo and on every comment page. An open blocker, or one that cannot be read,
  leaves the label and the card, and the log names each blocker that is left. The set is read
  again right before the label removal and right before the card move. The sweep, the recheck after
  a close, the lift of a PR with its issue, and the retry of a move that failed use the same set.
  A blocker leaves the hold when a lift comment names it and the label then comes off, or when a
  person takes the label off. A `Blocked by:` line that names no item holds until a person takes the
  label off.
- Record each order on the item that waits, as a native link or a `Blocked by: owner/repo#N` comment
  (tangentswarm #1052). The swarm does not read an order that is written only in words. When the
  label is put on after every recorded blocker closed, the swarm leaves it on and logs that nothing
  names the blocker.
- When every blocker (native and named) is closed or merged, the check posts one comment
  that the hold is lifted and takes the label off. Then, from a fresh read of the card: an
  issue in Blocked goes to Backlog, and an issue in Backlog stays there, so the pull picks it
  like any other unblocked Backlog card. An issue in Blocked or Backlog that an open PR on its
  board already closes (the PR in a flow column or in Blocked) goes to Active instead
  (tangentswarm #623); a PR in Blocked goes to In Progress, and a PR in In
  Progress stays there, and either way its worker gets the work back at once (tangentswarm
  #465): its live or parked Claude gets one line, and a PR with no worker gets a new one
  (platform: the relay start; Project 6: a tslaunch of the issue it closes). This runs once
  per lift. A PR in Needs Input stays with its worker; a PR in a merge column (or with no
  card) wakes the board's owner bot (or swarmbot) to final-check and merge.
- A person who removes the `blocked` label by hand lifts the hold too (tangentswarm #465):
  swarm-webhook runs the same next step for the `unlabeled` event, on a fresh read (a label
  that came back holds it). The removal that the lift makes itself is recorded first, so its
  event is not a second lift.
- swarm-webhook queues each close or merge in a swarm repo. swarm-promoted then reads at
  once what the closed item blocks (the reverse relationship
  `issues/N/dependencies/blocking`, also for the issues a merged PR closes) and checks only
  those, and the open PRs that close them (tangentswarm #590): an issue with no other open
  blocker loses the label, and so do its PRs, in the same pass. The full sweep of every `blocked` item runs every 5 minutes as the backstop. A failed
  step leaves the hold or keeps the next step on disk, and the next pass finishes it without
  a second comment.
- The pickers (Project 4 signal, Project 6 pull) and the launchers skip an issue with an open
  native blocker, with or without the label (tangentswarm #189, above).

### The plain Ready merge: no AI (tangentswarm #414)

The swarm merges the Ready column of Project 4 and Project 6 with a plain script. No bot
reviews it and no AI tokens are spent. A board whose own owner bot merges (an `owner_bot`
key and no `merge = "script"`, for example a manager board) keeps its bot's Ready wake.

**Who gets the alerts and who merges are two keys (tangentswarm #539).** `owner_bot` names
the bot that gets every alert of the board: the exceptions, a worker's question and the
Ready sweep's judgment exceptions. `merge` says who merges the Ready column:

| `owner_bot` | `merge` | Who merges Ready | Who gets the alerts |
|---|---|---|---|
| not set | not set or `"script"` | the plain script | the default (MethBot on a "swarm" flow board; `exception_bot` for the sweep) |
| set | not set or `"bot"` | the owner bot (one `ready` POST per PR and head) | the owner bot |
| set | `"script"` | the plain script (no `ready` POST) | the owner bot |

So a board can have tangentbot, ImplishBot or bexbot as its owner for every alert, and the
script still merges:

```toml
[[boards]]
number = 8
owner_bot = { name = "tangentbot", url_file = "~/.config/tangentbot/alert.url", key_file = "~/.config/tangentbot/alert.key" }
merge = "script"
```

An `exception_bot` key still wins for the sweep's judgment exceptions. The config is refused
at load for a `merge` value that is not `"script"` or `"bot"`, for `"bot"` with no
`owner_bot`, and for `"script"` on a "manager" flow board with no staging (the script does
not run there, so nobody would merge).

**Tracking-only boards (tangentswarm #1017).** `tracking_only = true` on a `[[boards]]` entry is
for a board that only tracks tickets. The work is done outside the swarm, for example live with
Claude in Minavo. Active means that somebody works on the card there. The rule is in
`tangentswarm/tracking.py`:

- A card without the `swarm` label is left alone: no launch, no worktree, no branch, no PR, no
  move by a gate or a sweep, no merge, no stall or sitting report, and no bot wake.
- An issue with the `swarm` label is opted in. The Backlog pull can start a worker for it, and its
  PR uses the PR columns and the gates. A PR is opted in when it, or an issue that it closes,
  has the label. The swarm reads the label each time it acts. Remove the label to go back. A
  worker that runs already is not stopped.
- The board sync still runs: a new issue goes to Triage, and a closed issue goes to Done or
  Canceled. The hourly column sweep keeps only these two rules.
- Put the label on an issue in Backlog to ask for a pull at once. An issue that is in Active is not
  pulled: move it to Backlog.
- The status page shows a triangle for a ticket that is not opted in (`card_icon` can pick
  `"square"`, `"triangle"` or `"play"`).
- The flag is refused at load when it is not true or false, or with `staging`. Do not set
  `flow = "manager"` with it: then the label does nothing.

**The deploy's test suite runs before the merge (tangentswarm #977).** A tangentswarm PR merges
only when the unit set of the test suite passed on its head merged onto the `main` of now
(`tangentswarm.mergesuite`). It is the tree that the merge makes, so it is the tree that the deploy
tests. The run uses the deploy's own code: the same command, knobs, timeouts and scratch worktree,
with no service setting and no live config. Both merge paths need it: the Ready merge, and a done
report or `MERGE-READY`.

- The run starts when a PR passes every other check. The PR waits in Ready. A done report moves
  the card there. One suite runs at a time, in its own user unit. At its end it queues a Ready sweep.
- Pass: the sweep merges. The merge holds a lock and reads `main` again. When `main` moved, the
  suite runs again. Then it reads the card and every merge blocker again, right before the merge.
- Fail: the PR goes back to In Progress with the end of the log. When the deploy says that `main`
  itself fails, the PR only waits.
- The suite runs with a Python that has pytest, whichever process asks for it (#985):
  `$TANGENTSWARM_PYTHON`, else `[swarm] python` in `config.toml` (default
  `~/.venvs/swarm-tmux/bin/python`), else the Python of the caller. When none has pytest, or the
  suite cannot start, the result is `error` (the host), not `fail` (the PR).
- A run that hangs, breaks or dies is started again, `SWARM_MERGE_SUITE_TRIES` (2) times. Then the
  board's bot gets one exception, and a new run starts every `SWARM_MERGE_SUITE_RETRY` s (1800).
- The run has the fixed unit set, not every test (#1026, below).
- A merge by hand on GitHub does not go through this check.

`python -m tangentswarm.mergesuite status` prints the last run of each PR. The log of a failed run
is in `~/.local/state/swarm-flow/merge-suite/`. A suite that a signal ended has no result:
it runs again, and the PR is not sent back. The log names the signal and the test that ran (#1013).

**The unit set at a merge and a deploy, every test once an hour (tangentswarm #1026).** The rules are
those of the platform:

| Run | Tests | Code |
|---|---|---|
| a worker | the test files that it adds or changes, through `~/bin/test-slot` | `runners.TEST_RULE` |
| the check before a merge | the unit set | `tangentswarm.mergesuite` |
| the deploy | the unit set, or none when this git tree passed before the merge | `tangentswarm.deploy` |
| each hour, when `main` has new merges | every test | `tangentswarm.hourlyci` |

- The unit set is every test file that is not in `tests/full-only.txt`. It is the same for each change.
  A new test file is in the unit set. Put a file in the list only when it is slow or heavy.
- The test files run in up to `SWARM_DEPLOY_SHARDS` (3) pytest processes at once, balanced by their last
  times (`suite-times.json`). Each part needs 1 GB of available memory. In the unit set, the first
  failure stops the other parts (#1003).
- One test suite runs at a time on the host (#1025). Each of the three runs takes
  `~/.cache/test-slot/serial.lock` and then each `slot-N.lock`, as `~/bin/test-slot` does. It waits up to
  `TEST_SLOT_SERIAL_WAIT` s (14400), and no test timeout has that wait. With the file
  `~/.config/test-slot-serial.off` it takes no lock. `tangentswarm.testslot` (`bin/test-slot`) takes
  `serial.lock` for each job too.
- The passes are in `~/.local/state/swarm-flow/suite-pass/`. Delete them to run the tests of a tree again.
- `swarm-deploy log` shows the set and the seconds of each test run, and `swarm-deploy log --slow` also
  the 50 slowest tests. The row in `deploy.log` has them in `suite`.

**The hourly full run.** `deploy/swarm-hourly-tests.timer` starts it at half past each hour, because the
hourly run of the platform starts on the hour. It tests `main` in a scratch worktree and never in the
live checkout.

- A result is `pass` or `fail`. A setup error, a timeout or a killed run is `error`: no result. Then the
  next hour runs the same `main` again.
- Each run that has tests posts a commit status (`[hourly_tests] status_context`, default `swarm/hourly-full-ci`), one comment on the results
  issue (`[hourly_tests] report_issue`), and one POST to the owner bot of the board (`kind`
  `hourly-full-ci`). A red run opens a `bug` ticket on the board, while no earlier one is open.
- A part of a report that fails is sent again by the next hourly check, for one day.
- The status page shows the last result (web/README.md). The records are in
  `~/.local/state/tangentswarm-full-ci/`.

```
python -m tangentswarm.hourlyci run --force --no-report   # now, with only the local record
python -m tangentswarm.hourlyci status                    # the last result
```

To install it (needs Michal's OK): set `[hourly_tests] report_issue`, then

```
cp deploy/swarm-hourly-tests.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now swarm-hourly-tests.timer
```

**Protected branch names are per repo (tangentswarm #563).** A protected name is never the
head of a PR: the handoff (the Stop hook, the MCP `handoff` tool, a done report) refuses a
worktree on it. On `tangentcode/platform` the list is `main`, `work`, `deploy`, `pages-site`,
`pr-screenshots`, `parked` and `swarm-shots`. On every other repo the default is `main`, so
a branch named `work` is an ordinary branch there. A board's `protected` key sets another
list: one list for every repo, or `{repo: list}`. The repo's base branch and its default
branch (origin/HEAD of the worktree) are always added. The launch never names a new worker
branch after a name that is protected on any repo: it takes `<slug>-<N>`. It starts no
worker for an open PR whose head is a protected branch of its own repo.

```toml
[[boards]]
number = 9
protected = { "tangentcode/tanco" = ["main", "gh-pages"] }
```

```sh
swarm-advance --ready-sweep N             # one sweep of board N's Ready column, under the gate lock
swarm-advance --ready-sweep N --dry-run   # say what it would do; change nothing
```

A card's move to Ready (the webhook, the Merging place, the MinBot pass) queues one sweep of
its board in the gate queue. swarm-promoted also queues one for each board every
`SWARM_READY_SWEEP_EVERY` seconds (default 300). The sweep takes the Ready PRs one at a
time, top first, and reads each card and PR again. It merges a PR only when all of these
are true on one fresh read:

1. The head is the reviewed head (the MinBot pass or Merging record). A PR routed to Human
   Review needs a move from Human Review to Ready at that head.
2. GitHub says MERGEABLE against main. On a board without staging (Project 6 and the other
   swarm boards), a head that GitHub says CONFLICTING is rework, not a judgment (tangentswarm
   #586): the card and the PR are read again, the PR's worker gets one relay per head (rebase
   on main, resolve the conflicts, push), and the card goes back to In Progress. A parked
   worker is resumed; a relay that no Claude takes now is kept; a PR with no worker gets one.
   No PR comment is posted and no bot is asked. The conflict is read before rules 3 to 5. On
   the platform board the merge-to-main pass sends such a PR back.
3. CI passed on the head. Project 4: real Linux `rs.yml`, `mna.yml` and `web.yml` runs concluded
   success (`SWARM_STAGING_TESTS`); a skipped or cancelled run is no pass. A workflow whose
   path filters skip every changed file does not apply, as in the Merging place. An
   applicable workflow with no run on the head is started once per head. Project 6: every
   required check passed; a path-filtered workflow that made no check is not applicable.
   A test run that failed (`failure` or `timed_out`; on Project 6 a required check that
   failed) is rework, not a judgment (tangentswarm #531): the sweep reads the card and the PR
   again, and when the run is still red on the same head it sends the PR back to In Progress.
   The send-back comment goes out as minbot. It has the reason, the URL of the failed run
   and the end of the failing log. swarm-webhook relays its start to the worker and says
   where the whole comment is; that relay has no "Codex passed" rule. No bot is asked. A cancelled or skipped run is no
   pass and no test failure: such a PR stays in Ready as before.
4. No unresolved review thread.
5. The PR closes at least one issue. A Dependabot PR needs none (see "Dependabot PRs need
   no closing link" below).
6. No `blocked` label, and no `hold_merge` on the repo.

The merge is `gh pr merge --merge --match-head-commit <head>`. After it the column is read
again, so each PR left is checked against the new main. On Project 6 the p6merge cleanup
moves the PR and issue cards to Done and cleans up the worker window and worktree.

A PR that fails a check stays in Ready. The sweep writes one events DB row and one
`Ready check: ...` PR comment per PR, head and reason. The comment goes out as minbot
(tangentcode-minbot[bot]) and ends with the `<!-- swarm-ready-check -->` marker. The Merging
gate's row 8 ("no later human request") and the relays skip it, and also skip a one-line
`Ready check: ` note that tangentstorm posted before the marker (tangentswarm #441). The
Merging place corrects a row 8 that the live hr-gate failed only on such notes
(`gatechecks.row8`). Row 8 also skips every comment that carries a swarm marker
(`<!-- swarm-... -->`), for example the Codex carry-forward note and the needs-input
question, also when it is posted as tangentstorm (tangentswarm #500). A reason that needs judgment (not CI
still running, GitHub's UNKNOWN, Michal's approval or a `blocked` hold) also goes to the
board's exception bot as one exception, once per PR, head and reason (tangentswarm #439).
The exception bot is the board's `exception_bot` key (minbot on Project 4), else its owner
bot. An `exception_bot` key does not turn the sweep off (an `owner_bot` key without
`merge = "script"` does), so the script still merges. With no bot, or a failed POST, the exception goes to swarmbot through
the exception wake. The swarm sends no `ready` or `done` event to MethBot.

Project 4 has minbot as its exception bot with no config (tangentswarm #504): the URL of
minbot's wake hook is read from `~/.config/minbot/exception-wake.url` and the bearer key from
`~/.config/minbot/exception-wake.key` (`SWARM_MINBOT_WAKE_URL_FILE` and
`SWARM_MINBOT_WAKE_KEY_FILE` name other files). While `exception-wake.key` is missing, the older
`~/.config/minbot/final-review-webhook.secret` is the key file (tangentswarm #1008). When a bot
answers a wake with HTTP 401, the `wake-failed` line of the webhook log names the URL file and the
key file by path (`wake_url_file`, `wake_key_file`), never their values. With no URL in the file the POST fails, and
the exception goes to swarmbot. To use other files or another bot, add this to `[project]` in
config.toml:

```toml
exception_bot = { name = "minbot", url_file = "~/.config/minbot/exception-wake.url", key_file = "~/.config/minbot/exception-wake.key" }
```

Project 4 also has minbot for its Needs Input questions and its coordinator tells
(tangentswarm #519, `alerts.coordinator_bot`): a platform card that enters Needs Input wakes
minbot through the same two files, and Michal gets the question only when minbot has not
answered after `escalate_after`. A `[needs_input.owners."<repo>"]` entry or the board's
`owner_bot` key wins. This applies only while the wake URL file holds a URL. With no URL
minbot cannot be woken: after the wait, swarmbot gets the question with the text "For minbot"
and the name of the empty file (tangentswarm #909), and a coordinator tell is told to nobody.
A board with no bot at all still says "no owner bot", and its question goes to Michal. minbot is not an owner bot here, so the plain Ready merge
stays on.

A status report that the Stop hook took for a question is released (tangentswarm #909,
`tangentswarm/falsequestion.py`). Before the routing, the watchdog runs the current question
detector on the posted question of each platform PR in Needs Input, once per detector version,
so a deploy that fixes the detector also frees the cards that are there already. When the text
asks nothing, the worker is told to go on (or its done report runs again) and the card goes back
to In Progress. Only a question that the Stop hook made is released, never one that was asked on
purpose. A failed release is tried again after `SWARM_FALSE_QUESTION_RETRY` s (300).

A wake that keeps failing still reaches Michal (Codex on PR #525). The POST to the owner bot
is tried again on each pass. When no wake went through for `escalate_after` after the first
failure (the bot's hook is down or refuses the key, or the question cannot be read), swarmbot
gets the one alert for Michal with the reason ("nobody was woken: the POST to minbot
failed"), and the tries stop. This holds for every owner bot, not only minbot.

**Every review thread is read, and a wake that fails is named (tangentswarm #516).** Platform
#116 had 105 review threads. The sweep read only the last 100, refused the PR on every pass
and woke nobody. Now the Ready merge and the Project 6 merge read every thread: a read that
has an earlier page follows the pages back, 100 threads per read (`p6merge.all_threads`). It
fails closed only when a page cannot be read (the read raises, has no page info or no new
cursor, shows another head, or needs more than 50 older pages). The reason then starts with
`the review threads cannot all be read:`.

A check that cannot finish (such a page, or a check that raised) is not a judgment of the
PR. The board's exception bot still gets it as one exception, and the text says "could not
finish its check". For the Merging place it counts as a wait. The swarmbot fallback is
posted at once, so its result is known. When neither the bot nor swarmbot can be woken, the
sweep writes one line to its log (`cascade.log`):

```
ready sweep: WAKE FAILED: OWNER/REPO#N stays in Ready at <head> and NOBODY WAS WOKEN for its judgment: the board owner bot: <why>; swarmbot: <why>. Put the bot's wake URL in <file>.
```

It also writes one `ready-wake-failed` events DB row, and marks nothing as sent. The next
sweep sends the bot's wake again. The swarmbot wake goes again after 30 minutes
(`webhook.WAKE_DEDUPE`). On Project 4 the fix for that line is to put the URL of minbot's
wake hook in `~/.config/minbot/exception-wake.url`.

**A refused PR does not hold the Merging place (tangentswarm #504).** Platform #458 sat in
Ready for 10 hours over one outdated Codex thread, and two PRs waited in Auto Review behind
it. Now each sweep writes the refusal of each Ready PR to
`~/.local/state/swarm-flow/ready-refused.json` (`SWARM_READY_REFUSED`), by repo and PR, with
the head. The Merging place takes the next PR when the refusal of the Ready PR names its
current head, the sweep wrote it in the last 3 sweep periods (at least 15 minutes), and it is
a judgment, or a wait (CI still running, GitHub's UNKNOWN, a `blocked` hold, a check that
raised) that lasted `SWARM_READY_HOLD_WAIT` s (default 1800). The refused PR stays in Ready
until it merges or goes back. A PR that the sweep merges, sends back or no longer finds in
Ready loses its record.

An outdated Codex thread also passes when the head has no Codex receipt of its own and its
clean result was carried from a head with the same patch (the swarm's carry comment,
`codexcarry.carried`): the receipt of that head counts, and the sweep resolves the thread
with a note that names both heads.

**The backfill of legacy Ready PRs (tangentswarm #439).** A PR that reached Ready under the
old flow has no staged head, so the sweep never merges it. One command fixes the column:

```sh
swarm-advance --ready-backfill N --dry-run   # say what it would do; change nothing
swarm-advance --ready-backfill N             # once, under the gate lock; then it queues a sweep
```

It reads each Ready PR of board N that has no staged record, and it reads the card and the
PR again right before each step. A head that is already in the staging branch (`work` is at
the head or ahead of it, by GitHub's compare) gets its staged record, so the next sweep can
merge it. A `human-review` PR that Michal did not approve at that head goes to Human Review
for his move to Ready. Any other PR goes back to Auto Review: the MinBot pass queues it for
the Merging place, which takes one PR at a time. A compare that fails changes nothing, and
the next run tries again. A board without staging (Project 6) has nothing to backfill.

### Fast-track (methodology#60)

First keep the flow moving (the Merging place takes one PR at a time, tangentswarm #381;
Human Review has no target since tangentswarm #210). Within that, a PR
labeled `fast-track` or `high priority` (on the PR or on an issue it closes) jumps the
queue at every step: pane order in swarm-tick, the Ready head, and the next free Merging
place (the place's pick order puts it first; it never stops a run that is going). The serial lock
and every gate still apply. `tangentswarm.board.priority_rank()` is the rule; the live
hr-gate's queue order uses the same one.

Only ONE fast-track ticket is active at a time (`board.update_active`, kept by
swarm-promoted). A stalled active ticket does not hold the place with no end
(tangentswarm #201). From In Progress on, if no card that carries it moves and no head
is pushed for `SWARM_FASTTRACK_STALL` seconds (default 7200), the place goes to the next
fast-track candidate, and Michal gets a notice (the stall webhook, or a swarmbot wake).
The notice is queued in the state file and sent by its own thread after the pass, never
inside a refill or the serial lock; an undelivered notice is tried again.
The stalled ticket can take the place again after a card move or a push. With no other
candidate it keeps the place, and Michal is told once. No label changes.

### Cross-board order (tangentswarm #355, methodology #274)

The boards that run the swarm flow share one worker cap (`p6cap`). A free worker slot goes
to, in this order:

1. a ticket of the methodology board (Project 6),
2. a fast-track ticket of another board,
3. a regular ticket of another board.

A methodology ticket is not labeled fast-track: it is first because of its board.
`board.cross_board_key` is the rule (`board.pick_key` inside each step). The Backlog pull
(`p6merge.pull_all`) reads every swarm-flow board and fills the free slots in this order in
ONE pull; before, the board listed first in config.toml took every free slot. The held
launches (`tslaunch.retry_held`) start in the same order. When the methodology board
cannot be read, nothing is pulled in that pass; another board that cannot be read is
skipped with one line. Slow-track tickets still come after all others. The board number is
`methodology_board` in config.toml, a number or `"owner/number"` (not set: no board goes first).

### Plan issues (tangentswarm #982)

A plan (umbrella) issue only groups child issues, so it never gets a worker or a PR.
`umbrella.is_plan` takes an issue for a plan when its body has a `Child issues` section
(or `Child tickets`, `Sub-issues`, `Sub-tickets`) with a list item that starts with an issue
reference, or when it has native sub-issues and its body has no text of its own.

- Both Backlog pickers leave a plan out, and both launchers read the issue again and refuse it.
- The hourly sweep and the move of an approved issue from Active to Backlog leave a plan where
  it is. The sweep prints one line for it.
- To let the swarm start such an issue, take the child list out of its body, or rename the section.

### One PR for several issues (tangentswarm #988)

A PR in a flow column belongs to one Active issue. It may close more than one
(`tangentswarm/combined.py`) when:

- the issues are linked as parent and child, and the PR closes both. A native sub-issue counts,
  and so does an item in the `Child issues` section of the parent. Siblings count only when the
  PR closes their parent too; or
- the human or the board owner bot writes a line on the PR that names every issue:
  `Combined scope approved: #1415, #1416`. An issue that is added later needs a new line.
  `Combined scope not approved` ends the approval. The newest line wins.

Any other PR with two Active issues goes to Needs Input, and the question shows the line to write.
A closing link closes the issue at the merge. So close a parent only when the PR completes it, and
write `Part of #N` when other child issues stay open.

Each issue that an open PR closes is taken by that PR:

- The pickers and the launchers start no second worker for it. It waits with no question.
- The sanity check accepts all of the issues in Active.
- The hourly sweep reads the open PRs again before it moves an issue from Active to Backlog.

### Slow-track (tangentswarm #218)

The `slow-track` label is the opposite of `fast-track`. It keeps low-priority work in
reserve, so the swarm does not spend tokens on it during the week. Both Backlog pickers
(`slots.backlog_issues` for Project 4 and `p6merge.backlog_issues` for Project 6) use
`slowtrack.order`:

- While slow-track pickup is off, the fill does not start a Backlog issue with the label.
  It stays in Backlog.
- While it is on, slow-track issues come after every other Backlog issue.
- Pickup turns on by itself in the last `window_hours` (24) before the token reset. The
  reset is one config value, `[slow_track] reset = "Fri 23:00 America/New_York"`, so the
  window is Thursday 23:00 to Friday 23:00 ET.
- `swarm-slow-track on` ("burn them") and `swarm-slow-track off` override the window at
  any time. `swarm-slow-track auto` clears the override. `swarm-slow-track` shows the state.
- The label only affects the start of new work. A slow-track PR in flight keeps its place:
  `board.pick_key` does not read the label.
- swarm-label-sync copies the label from the issue to its PR, like `fast-track`.

### swarm-promoted: the refill daemon

A systemd user service with no LLM in the path. It moves no card (tangentswarm #381: the
Merging place does that). Every 30 seconds (or at once on `SIGUSR1`, for example from a
webhook receiver after a merge) it reads the Status of every open PR from the board cache.
When main moved or a gate request is queued, it takes the serial lock (retrying every 5
seconds while busy) and:

1. **Main moved:** rechecks "merges cleanly with main" for the Merging PR, the Ready PRs
   already on staging and every Human Review PR (`tangentswarm.mainmerge`), then starts a
   pre-staging run (tangentswarm #209).
2. **Queued gate requests:** runs each command that a busy caller queued. The board passes
   and Ready sweeps that follow each other in the queue run in one process
   (`swarm-advance --batch DIR`, tangentswarm #967). Each keeps its own exit code and retry, and
   a retry runs alone, so one board that fails never stops another. While the start hold file
   (`SWARM_START_HOLD`) exists, each one runs in its own process: the wrapper reads its
   arguments for the hold.

It queues `swarm-advance --cascade` when main moves, and as a backstop while the Merging
place holds a PR or a PR waits for it.

Every second it also reads the new lines of the relay's GitHub event log
(`~/relay/github-events.jsonl`, `tangentswarm/events.py`, tangentswarm #31). A submitted
review or a Codex comment on a PR in a repo that mn-workflow runs for (the `repos` of
`SWARM_MN_CONFIG`, default `~/ver/mn-workflow/config.json`) starts `mn-workflow.service`
at once. When a pass is already running, it starts the next pass when that one ends. The
wanted pass is kept in `SWARM_MN_PENDING` (default `~/.local/state/swarm-flow/mn-pending`),
so a daemon restart does not lose it. A Codex result on a platform PR also queues
`swarm-advance --minbot N`. `mn-workflow.timer` is only a slow backstop.

**Board cache (tangentswarm #116).** `swarm-webhook` patches the board snapshot
(`~/.cache/swarm-board-snapshot.json`) from every delivery: a Status move, a merge or a
close, a new head, labels, draft state. Every swarm card move patches it too. So nothing
reads the board before a move. An event the cache cannot follow (a new card, a new
milestone, hr-gate's own move) marks it dirty, and the next read takes the board. The
sync reads the board every `SWARM_BOARD_SYNC` seconds (default 1800) and writes each
difference it finds to `~/.local/state/swarm-flow/board-sync.log`: those are the events
the cache missed. The merge clock writes one line per platform merge to
`~/.local/state/swarm-flow/merge-to-move.log`: the seconds from the merge event (and from
GitHub's merge time) to the card move, or "no move".

**Shared snapshot of the other boards (tangentswarm #558).** The boards without a staging
site (Project 6 and the boards after it) have one snapshot file each:
`~/.cache/swarm-boards/<owner>-<number>.json` (`SWARM_BOARDS_SNAPSHOT_DIR`). It holds the
open PR cards of the board (`boards.snapshot`). The board pass and the sanity check of
`swarm-advance` and `swarm-promoted` read that file, not the board, while it is younger than
`SWARM_BOARDS_TTL` seconds (default 1800; 0 turns the snapshot off). The events keep it current
(tangentswarm #902): `swarm-webhook` adds each `projects_v2_item`, `pull_request` and `issues`
delivery of the board to the journal in the file, and each swarm card move is added too. The
next reader folds them into the cards (`tangentswarm/boardfold.py`), in the order of GitHub's
own times. An event that only names a card (a new card, an edited PR body) makes the reader
read that one card. The whole board is read only after `SWARM_BOARDS_TTL`, after a gap (the
journal keeps 500 operations), after a failed swarm move, or for an event that cannot be
placed (no time, a reorder after a card that is not kept). The Backlog pull follows the same
journal: it reads a board's open issues again only after `SWARM_P6_BACKLOG_TTL` seconds
(default 1800) or a gap. The snapshot gives the list of cards only: each move reads its own card again first
(about 1 point). The `--minbot N` event reads the one card of its PR from the PR itself
(`boards.pr_item`), never the board. The Ready sweep takes its list from the same snapshot
(tangentswarm #568); each merge reads its own PR and card again, and after a merge the sweep
reads the board. The platform board (Project 4) has this file too, for its Ready sweep. One
board read fills it and the cache of the cascade (`boardcache`), whoever reads first, and each
swarm move changes both (tangentswarm #1056). Check the points with `python -m tangentswarm.gqlmeter --since 60`: the
`organization.projectV2.items` lines are the board reads. For a past hour, add `--until MINUTES`: `--since 180 --until 120` is
the hour that ended 2 hours ago.

**The event-built board store (tangentswarm #217, #902).** `swarm-promoted` keeps
`~/.local/state/swarm-flow/swarm-board.sqlite` (`tangentswarm/boardstore.py`,
[docs/board-store.md](docs/board-store.md)): it seeds each board once from GitHub, folds the
new events every `SWARM_BOARD_STORE_EVERY` seconds (default 60; 0 turns it off), and compares
each board with GitHub once a day.

**One pause after a rate limit (tangentswarm #551).** When a GraphQL read fails on a rate limit
and the reset time is known, the swarm stops its GraphQL reads until the reset
(`tangentswarm.ghpause`). The pause is one file, `~/.local/state/swarm-flow/github-pause.json`
(`SWARM_GH_PAUSE`), keyed by the identity that GitHub names in the error (for example
`installation ID 170076168`). Every swarm process reads it before each GraphQL read
(`gqlmeter.call`): during the pause the read fails at once with the reset time, and no call
goes to GitHub. The process that meets the limit prints one line. `swarm-promoted` prints one
line too, and its loops that read GitHub (the Backlog pull, the held wakes, the Codex ask
retries, the draft retries, the blocked sweep, the watchdog pass) do not run until the pause
ends. The pause ends `SWARM_GH_PAUSE_SLACK` s (default 5) after the reset, and never later than
`SWARM_GH_PAUSE_MAX` s (default 3900) after its start. It ends earlier when `swarm-promoted`
sees GraphQL points in `gh api rate_limit` for a skipped promote, and `gql.log` shows no used-up
counter. REST calls are not paused:
REST has its own quota. Show the pause with `python -m tangentswarm.ghpause`, and end it by hand
with `python -m tangentswarm.ghpause --clear`.

**Batched and shared per-PR reads (tangentswarm #568).** `tangentswarm/prcache.py` keeps the
answer of a per-PR GraphQL read in one file for each repo:
`~/.cache/swarm-prs/<owner>--<repo>.json` (`SWARM_PR_CACHE_DIR`), shared by `swarm-advance`,
`swarm-promoted` and `swarm-webhook`. A reader that allows a kept answer (the MinBot check of
a board without staging: `advance.codex_cached`) takes it while it is younger than
`SWARM_PR_CACHE_TTL` seconds (default 60; 0 turns the cache off). The PRs it still needs are
read with one aliased query for each repo, not one query for each PR, and a board pass reads
its cards with one query (`boards.item_cards`). `swarm-webhook` marks a PR old at the arrival
of each delivery about it; a push or an issue delivery marks the whole repo. A check or
status delivery marks only reads that hold check state, and the Codex read holds none. A
kept answer can only say "nothing to do": before a move, a relay or a Codex ask the check
reads its card and its PR again. An answer with `mergeable` UNKNOWN is never kept.

The watchdog's slow passes (the sweep with the column sweep, `sitting`, `autosit`) keep the
time of their last good run in `~/.local/state/swarm-flow/watch-schedule.json`
(`SWARM_WATCH_SCHEDULE`). A start of `swarm-promoted` (each deploy) runs a slow pass only when
it is due, not all of them at once. The parking gate of a kept relay reads the PR state and
the card column with one small query.

`python -m tangentswarm.gqlmeter --since 60 --budget` prints the GraphQL points an hour of
the window and exits 1 when the rate is over `SWARM_GQL_BUDGET` (default 1500, the
steady-state target; `--budget N` sets another limit).

**Who spends the gh login's points (tangentswarm #903).** `gql.log` also holds the GraphQL calls
that the swarm makes with the gh login of the user (tangentstorm), not with the App. The last
field of a line is the credential: `minbot` or `user`. A line with no such field is older and
counts as `minbot`. `python -m tangentswarm.gqlmeter --since 60 --who user` gives the points per
program. The budget check counts the `minbot` lines only, or the `user` lines with `--who user`.
No GitHub call is added: each `gh api graphql` query of the swarm also asks for its own
`rateLimit`, and the web server logs its board queries as `swarm-web`. GitHub gives no cost for a
mutation or for `gh pr`, `gh issue` and `gh project`: these calls are counted, with
"(cost unknown)" in the name. Calls that a worker or a person types in a shell are not in the log.

GitHub can keep more than one GraphQL counter for one credential, each with its own reset time.
`gh api rate_limit` shows only one of them. The swarm reads each counter from the `rateLimit` of
the answers in `gql.log`, and the `gqlmeter` report and the limits on the status page list them.
A counter with no points counts as used up until its own reset, also when
`gh api rate_limit` shows points: the pause, the retry of a skipped promote and the incident
backoff wait for that reset.

**Priority staging site (tangentswarm #116).** Each PR has one priority staging site. A
milestone word picks it (`[staging] priority = { PTW = "ptw" }` in the config, the
default), else `[staging] priority_default` (default `ptw`). hr-gate condition 6 and the
cascade's served check wait only for that site. The other sites roll out in the
background; their lag is named as "rolling out (not blocking)" and never holds a card.

**Frozen staging sites (tangentswarm #1055).** `[staging] frozen_sites = ["ceo"]` names the
sites that stay up at an old build on purpose. The deploy-lag alert, the served check and
hr-gate condition 6 skip them. When the priority site of a PR is frozen, the PR waits for every
active site, and condition 6 names the config conflict. When every site is frozen, no alert is
sent, but a PR with served files does not pass as deployed unless they serve its head.

```sh
swarm-promoted --once --dry-run      # one check; print what it would do
systemctl --user kill -s USR1 swarm-promoted   # wake it now
```

### swarm-watch: the pane watcher and watchdog (tangentswarm #40)

A thread of swarm-promoted (`SWARM_WATCH=0` turns it off), with no LLM. Once a minute it
runs `tmux capture-pane` on every pane of session `agents`, keeps the latest capture, and
compares it with the last one. A working Claude shows a running timer, so a screen that
did not change for a minute has finished or stopped. It then acts on a worker pane:

- unsent text in the prompt: Enter
- idle with the work handed off, or the card in Needs Input: `/exit`; the window stays
- idle, clean and pushed, but the card is still In Progress or the PR is a draft: the
  watcher runs the handoff itself, right then (tangentswarm #120): it marks the PR ready,
  moves the card to Auto Review and asks Codex, also for a head that was handed off before
  (a finding the worker found already fixed). A handoff that does not finish in
  `SWARM_HANDOFF_WAIT` s goes to swarmbot once, with an incident
- idle with uncommitted files or unpushed commits: while the worker's own processes still
  run in its worktree (a test run that waits for a test slot), the watcher waits, up to
  `SWARM_BUSY_WAIT` s (1800) of an unchanged screen. While a test-slot job of its own waits or
  runs, the wait has no limit (tangentswarm #909). Then one nudge. swarmbot is told once,
  with an incident, only when the worker is still idle in the same state `SWARM_NUDGE_WAIT` s
  (600) after the nudge: a nudge that works wakes no one (tangentswarm #479). The card is not
  moved
- a question in the pane: queued as a needs-input report (a worker never asks in its pane)
- Claude's permission prompt "Dangerous rm operation on ..." (tangentswarm #1066,
  `tangentswarm/rmprompt.py`), for a worker of any swarm board: the watcher answers No, never
  Yes, and tells the worker to remove the literal path in a command of its own. Each answer is
  an `rm-prompt` row in the events DB. The board's bot is told when the prompt stays, when the
  worker comes back to it after `SWARM_RM_MAX_NOES` (3) answers in `SWARM_RM_WINDOW` s (3600),
  or when the message does not arrive in `SWARM_RM_TELL_WAIT` s (300). Every brief tells the
  worker not to write such a command (`gatechecks.RM_RULE`)
- another menu, a frozen busy screen, or a trust dialog that stays: swarmbot diagnoses

It also wakes swarmbot (an `alert` row in the events DB) for a new Needs Input card on any
board, a Codex outage (one alert per outage) and Merging PRs that do not move on to Human Review or Ready
(with the reason and a suggested fix). These never go to MethBot (tangentswarm #19). It kills hung test runs in
worker worktrees and wakes swarmbot with the process and the pane capture. Every hour it
sweeps issue cards with no PR back to Backlog and moves Done PRs whose head is not on main
out of Done. Each failure opens an incident ticket on Project 6 (methodology #81).

### test-slot: the test and browser slot (tangentswarm #405)

Workers run targeted tests and every headless, browser or screenshot command through
`test-slot COMMAND ...` (`bin/test-slot`, `tangentswarm.testslot`; it lived only in
`~/bin/test-slot` until #405). A human installs it from the live checkout with
`ln -sf "$PWD/bin/test-slot" ~/bin/test-slot`. `TEST_SLOTS` (default 1) jobs run at a time,
each in its own systemd scope with a memory cap (`TEST_SLOT_MEMMAX`, default 2G).

- When the command exits, the whole job is killed: `systemctl --user stop` of its scope, then
  every process with its `TEST_SLOT_LEASE` tag in the environment (this catches dev servers
  that daemonized). Then the slot is released.
- A lease has a hard max runtime, `TEST_SLOT_MAX_SECONDS` (default 1800). At the max the job is
  killed, the slot is released, and test-slot tells the worker on stderr and exits 124.
- In the serial mode (#1025, on unless `~/.config/test-slot-serial.off` exists) one job runs on the
  host, whatever `TEST_SLOTS` and `TEST_SLOT_STAGING_SLOTS` are: a job takes `serial.lock` first, and then
  its slot when every slot is free. A worker job still lets a waiting Merging job go first.
- Each lease is recorded in `~/.cache/test-slot/slot-N.lease` (pid, scope, tmux pane, start,
  max). Once a minute the watchdog releases a lease that is past its max and whose owner pane
  is gone, wakes swarmbot and files one incident. A lease file whose slot no process holds is
  removed. When tmux cannot be read, no lease with a pane is released.
- The sanity rule `test-slot` reports a lease held past its max, or held by a job whose owner
  pane is gone.
- When `TEST_SLOT_STATE_FILE` names a file, test-slot appends one JSON line when it starts to
  wait for a slot (`{"ev": "wait", "id", "pid", "t"}`) and one when it holds the slot
  (`"ev": "acquired"`). The local Merging runner reads its wait time from it (#737).
- Merging jobs (tangentswarm #803). A job with `TEST_SLOT_PRIORITY=high` (the local Merging
  runner) runs in `swarm-staging.slice` (`deploy/swarm-staging.slice`: no CPU
  quota, CPU and IO weight 200, 4.5G for all Merging jobs together) at normal priority: no
  `nice 10`, no idle IO, no low weight. Its cap is the `TEST_SLOT_MEMMAX` that the runner sets
  (3G), and a direct `vitest` command gets `--maxWorkers=$VITEST_MAX_WORKERS` (2) with file
  parallelism on. A worker job stays in `swarm-workers.slice` with 2G, `nice 10`, idle IO and
  `--maxWorkers=1 --no-file-parallelism`. `TEST_SLOT_STAGING_SLOTS` (default 1) more slots are
  for Merging jobs only, so two Merging groups can run at once. A Merging job takes the shared
  slot first, so while Merging runs one group no worker job runs. A Merging priority hold can
  want more than one slot (`want` in its file): a worker yields one slot for each slot that a
  live hold wants and has no held lease for.
- Worker tests outside test-slot (a full `pytest` in a worker pane) run in
  `swarm-workers.slice`, CPU weight 100, against the Merging slice's 200: while Merging runs,
  the kernel gives Merging twice the CPU and IO share. (`swarm-staging.slice` and
  `swarm-workers.slice` are siblings under `swarm.slice`.) The deploy's full `pytest`
  (`tangentswarm.deploy`, in `app.slice`) is left as is: it competes with all of `swarm.slice`
  at equal weight, it runs only at a deploy, and it has its own timeout.

Install, once per host (a human does it at deploy):

```sh
ln -sf "$PWD/bin/test-slot" ~/bin/test-slot   # the current wrapper (priority, leases, sweep)
cp deploy/swarm-staging.slice ~/.config/systemd/user/ && systemctl --user daemon-reload
```

Without the slice file, systemd makes the slice with no limits on the first Merging job.

### A worker that stopped by itself (tangentswarm #928)

A card never sits in In Progress or Active with no live worker and no alert. Once a minute the
watchdog (`tangentswarm.selfparked`) takes each open PR in In Progress, on every swarm board, that
has no live Claude and no worker on its way for `SWARM_SELFPARK_GRACE` s (default 60). It reads the
last turn of the parked session and does one thing:

| The worker stopped | The swarm |
| --- | --- |
| after a blocked or denied action (auto mode, a permission rule) | posts the question on the PR, moves the card to Needs Input |
| after `needs_input`, and its card did not move (Project 6) | moves the card to Needs Input |
| with a question in its last text | posts the question, moves the card to Needs Input |
| with a wait for an open issue or PR ("I wait for #12") | puts the `blocked` hold on it (`swarm-blocked hold`), the card goes to Blocked |
| for any other reason, or its question was answered | resumes it, as the idle sweep does |

SwarmBot gets one ping for each action. A ping that fails is sent again by the next pass. A PR head
gets at most `SWARM_SELFPARK_MAX_TRIES` (2) resumes, `SWARM_SELFPARK_RETRY` s (600) apart. Then
SwarmBot is told that a person must look, again every `SWARM_SELFPARK_REALERT` s (14400). An action
that fails is tried again after `SWARM_SELFPARK_ERROR_WAIT` s (300), and SwarmBot is told after
`SWARM_SELFPARK_MAX_FAILS` (3) failures.

A PR with no parked session gets no worker from this pass: a person, or an agent that is not a
Claude, can work on it. After `SWARM_SELFPARK_START_GRACE` s (600) SwarmBot is told, and the idle
sweep starts a worker when the PR is idle for its longer time.

The question names the tool, its description or file, and the reason. It never has the command,
which can hold a secret. SwarmBot also gets the path of the saved screen.

An issue in Active with no open PR and no launch in flight is told to SwarmBot too, on the boards
whose issues the sanity check does not read. The state is `selfparked.json`, beside the watch state.

A card where a look found nothing to do is not read from GitHub again each minute (tangentswarm
#1056). The pass reads it again when its card, head, labels, worker or transcript changes, when a
resume or an alert is due, and `SWARM_SELFPARK_RECHECK` s (1800) after the last read, for a lost
event. All cards that need a look are read with batched queries. Right before an action the card is
read alone again.

### A lost tmux server (tangentswarm #1013)

Every `SWARM_TMUX_RECOVER_EVERY` seconds (default 15) swarm-promoted checks the tmux server and its
`agents` session (`tangentswarm.tmuxrecover`; `SWARM_TMUX_RECOVER=0` turns it off):

- No server or no session: it makes the session again. A new server runs in its own scope
  `swarm-tmux-server-*.scope`, so a restart of the daemon does not end it.
- A new server counts pane ids from `%0` again. Each older park row gets a pane id `%gone-<session>`,
  so a wake never types into the pane of another worker, and opens a new window.
- The workers that ran are in `tmux-workers.json`. The ones that ended with the server get a park row
  and a kept wake (platform: a queued revive), and resume under the normal caps. A worker that was
  parked before stays parked until its next work.

It works the same when a person made the new server.

#### The tmux server at boot (tangentswarm #1023)

`deploy/swarm-tmux.service` starts with the user manager, before swarm-promoted. It starts
`swarm-workers.slice` and makes the tmux server and the `agents` session with the same step
(`python -m tangentswarm.tmuxrecover`). The first check of swarm-promoted then keeps the wakes of
the workers that ended with the machine. `SWARM_TMUX_RECOVER=0` does not turn this unit off:
disable the unit. After a failure it tries again, up to 4 starts in 5 minutes.

Install, once per host (a human does it, after the live checkout has this code):

```sh
# a host that has swarm-workers.slice keeps its own file and limits (cp -n)
cp -n deploy/swarm-workers.slice ~/.config/systemd/user/
cp deploy/swarm-tmux.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now swarm-tmux.service
loginctl enable-linger "$USER"   # the user manager starts at boot, with no login
```

Check after a reboot, before any launch:

```sh
systemctl --user is-active swarm-workers.slice   # active
tmux list-windows -t agents                      # the window "shell"
journalctl --user -b -u swarm-tmux               # made the agents session in a new tmux server
```

No code of the package signals process group 1 or lower (`proc.signal_group`): that reaches every
process of the user, also systemd and tmux. The tests refuse it too (`tests/liveguard.py`), and they
refuse `systemctl --user exit` and `kill` (`tests/realcalls.py`).

### Processes of a dead worker (tangentswarm #552)

Every worker process runs in a scope `swarm-*.scope` in `swarm-workers.slice`: the shell of the
pane, the agent, and each test-slot job. A scope stays up while one process is left in it, so
a driver or a dev server that outlives its worker holds memory in the slice with no owner.
Once a minute the watchdog (`tangentswarm.scopereap`) kills what a dead worker left:

- A scope is attached while one of its processes has a parent outside the scope that is not
  systemd (the shell under the tmux server, Claude under that shell, a test-slot job under
  its wrapper), or is an agent or a tmux process. A parent in another worker scope counts only
  when that scope is attached.
- A scope with no attached process is orphaned: its launcher is gone, and its processes
  belong to systemd. The watchdog sends TERM to each of its processes, waits
  `SWARM_REAP_GRACE` seconds (default 5), then sends KILL to what is left.
- The process table is read again right before the kill, and a scope that is attached by
  then is left alone. An agent, tmux and the shell of a live pane are never killed.
- The log line and the `reap` row in the events DB are written only when no process is left
  in the scope. A scope that still holds a process is tried again on the next pass.
- `SWARM_REAP=0` turns the pass off. `swarm-watch --once --dry-run` prints what it would reap.

A worker must also limit its own drivers: every brief carries `gatechecks.DRIVER_RULE` (start
a driver as `timeout -k 10 SECONDS COMMAND`). A test-slot job has its own hard max.

Agents report their own state with `report_status` (below); the pane capture is the
fallback, and a PR whose agent reported in the last 10 minutes is left to that report.
The worker MCP tool `needs_input(pr, question)` queues the same needs-input report (the
question goes on the ticket, the card to Needs Input, the Claude closes); Michal's comment on
the PR or on its issue (#249), or his move to Active or In Progress, resumes it once with his answer (#176). Every `@codex review` round is logged to
the events DB.

The round limit is 10 Codex rounds per PR (tangentswarm #183; methodology `review.md`,
"Round limit"). It is a plain count of the logged rounds, with no AI. When a PR has 10
rounds and Codex is not clean, `codexrounds.ask()` does not ask Codex again and the PR is
not marked ready. It sends the PR to Needs Input once per head, with a plain question that
says it has had 10 rounds without a clean pass and lists the open Codex findings. The
worker stops as for any Needs Input (a Project 6 PR wakes MethBot instead). A retry of the
same head after a Codex error or a timeout is not a new round. `SWARM_CODEX_ROUND_LIMIT`
changes the limit. A carried clean result (same patch, tangentswarm #162) is not a round.

Fewer rounds (tangentswarm #583, `edgecases.py`). The weekly Codex-rounds review found that most
rounds came from four cases that the brief did not name. So:

- Every worker brief (`tslaunch.brief_text`, `launcher.brief_text`) has a required
  "Edge-case checklist" section: failure and rollback, stale or out-of-order events, existing
  or legacy state, and concurrent callers. The worker adds a test for each item that applies.
- The brief tells the worker to review its own diff against the checklist before the first
  `@codex review` (a platform worker: before its final push).
- Each relay of Codex findings to a worker (the webhook's `codex` action and the Auto Review
  rework of open Codex threads) adds a "CLASS RULE" line: the P0/P1 titles of all Codex
  findings on the PR so far (open, resolved or outdated), so the worker fixes the whole class.
- The swarm page API (`GET /api/swarms/N/places`) gives each PR card `codex_rounds` (its logged
  rounds plus its `codex-retry` re-asks, tangentswarm #823) and `codex_flag`. The flag is true at `SWARM_CODEX_ROUND_FLAG` rounds (5) or more:
  the PR needs a brief review. The page shows the count on the card and lists the flagged PRs.

One code path posts `@codex review`: `codexrounds.ask()` (tangentswarm #63). The tick, the
Stop hook, the worker MCP and the webhook all call it. It holds an interprocess lock and
posts at most one ask per (repo, PR, head SHA). It skips a head that Codex already answered
or is reviewing, and a head with a pending ask younger than `SWARM_CODEX_ASK_WAIT` (1800 s).
It asks again only after a Codex "Something went wrong" reply or that timeout. A re-ask is
a `codex-retry` row in the events DB, not a new round. When a worker posts its own
`@codex review`, the round row is logged only when the result comes in (tangentswarm #273).
That row is not a pending ask: the re-ask of an answered head after a draft is marked ready
(tangentswarm #486) goes out right after `gh pr ready`, not `SWARM_CODEX_ASK_WAIT` s later
(tangentswarm #823).

A review that Codex could not complete ("We couldn't complete this review") is an edit of its
review-state summary comment to `"status":"failed"` (tangentswarm #490). When the summary of
the head says so after the last ask, `ask()` asks again. It does this at most
`SWARM_CODEX_FAIL_RETRIES` (3) times per head. Before retry k (from 0) it waits
`SWARM_CODEX_FAIL_BACKOFF` * 2**k s (120 s) from the failure. When the retries are used up,
it does not ask again and sends the PR to Needs Input once per head (the board's owner bot,
or the worker's Needs Input). Right before that Needs Input, it reads the PR head and the
caller's card check again; a PR or card that changed gets none. Two paths see a failure: the
webhook takes the edited Codex comment as a Codex event, and the Auto Review check of a board
without staging (`boardflow.minbot_repo`) asks again for a PR that stays there. A failure that
`ask()` sees but cannot retry yet (the backoff) is noted in `codexfail`, and the
swarm-promoted daemon tries it again every minute on every board (`codexfail.retry`). It drops
the note when the PR closed or has a new head, when Codex reviewed the head after all, when
the card is in Done, Canceled, Blocked or Needs Input, or when the Needs Input was sent. The
time of a failure is the comment's `updatedAt` (the edit), never its `createdAt`.

A PR can be in Auto Review with no Codex round on its head: a Dependabot bump, or a PR that a
person opened ready (tangentswarm #534). No handoff asked Codex for it, so it stayed "not
Codex-clean" on every pass. The Auto Review check of a board without staging
(`boardflow.minbot_repo`) now makes the first ask for such a head. The rule
(`boardflow.needs_first_ask`): the gate stops the PR only on Codex, the PR is open and not a
draft, and its head has no Codex result, no running review and no failed review. The ask goes
through `ask()`, so it is one `@codex review` per repo, PR and head, posted by the same
account as every other ask, and logged as a round. A Dependabot PR gets the same ask; it is
not routed to the board owner. Right before the post the check reads its card again (`boardflow.card_still`,
`ask(guard_first=True)`): a card that left Auto Review or has a new head gets no ask and no
round. This check does not ask again when Codex stays silent
(`no_silent_retry`): a repo where Codex never answers gets one ask per head, and the
Auto Review sitting report (`autosit`) names the PR.

A rebase or a merge of main gives a new head but often the same change (tangentswarm #162,
`tangentswarm.codexcarry`). Before a first ask for a head, `ask()` takes the last head that
was asked or carried. When Codex is clean on that head, no Codex thread is open, and the
PR's patch is the same on both heads, it posts no `@codex review`. It posts a marker comment
(`<!-- swarm-codex-carry ... -->`) and logs a `codex-carry` row "skipped: same patch". The
patch is GitHub's compare of each head against its merge-base with the base branch: the
file names and the added, removed and context lines, without the hunk line numbers. A
conflict fix in the PR's lines, a change of main next to them, or a patch GitHub does not
give in full gets a Codex review. The Codex readers (`advance.codex_decision`,
`tick.codex_status`, `p6merge`, the watchdog) take the marker as clean only from the swarm,
and only when Codex is clean on its "from" head in the same read. Codex findings on the head
still win. When a read does not show the marker, the ask comes as a retry after the wait.

A commit that changes only the test selection also carries (tangentswarm #888). When the PR's own
change differs from the last Codex-clean head only in `scripts/affected-tests` and
`test/ci/test_affected_tests.py` (`codexcarry.SELECTION_FILES`), the row is "skipped: only
affected-tests". Any other file that differs, or whose lines moved to another place, gets a
Codex review.

Codex also reviews a PR by itself when a draft is marked ready, with no `@codex review`
(tangentswarm #889, `tangentswarm.readyreview`). The review comes about 1 to 4 minutes later. So
a clean result that is older than the last ready event of the PR (a carried one, or one of
the same head) is not final yet. The MinBot check (`advance.minbot_check`, all boards), hr-gate
condition 4 and `p6merge` wait until Codex posts a result for the head after that event, or
until `SWARM_READY_REVIEW_WAIT` s (300; 0: no wait) passed. While Codex's summary says a review of
the head is running, they wait at most `SWARM_READY_REVIEW_RUN_WAIT` s (1800). The PR stays in
Auto Review. When only time ends the wait, swarm-promoted queues a cascade that checks the
platform PR again; the Project 6 board pass does it for its PRs. Each `codex-result` row, and
the round row of an `unlogged ask`, says in `trigger` what started the review: `comment` (an
`@codex review`), `marked-ready` or `unknown`. `swarm-codex-rounds` prints the count of each.

MethBot gets POSTs only for the Project 6 repos (`tangentcode/tangentswarm`,
`tangentcode/methodology`, `tangentcode/minbot`; tangentswarm #19, #89, #356): one POST to the URL in
`~/.config/tangentswarm/methbot-alert-url` with the bearer key in `methbot-alert-key`.
`needs_input` from a worker in `~/ver/<repo name>.<slug>` (for example `~/ver/minbot.<slug>`) sends
`{"source":"swarm","kind":"needs-input","repo":...,"pr":N,"question":...,"at":ET time}`.
The question is also a comment on the PR, once per question (tangentswarm #832).

An answer to a Needs Input question works on every board without staging whose flow the swarm runs, as on
the staging board (tangentswarm #1033). An answer is a comment by Michal, minbot's relay of his words, or an
answer of the board's owner bot, also when the bot posts it as tangentstorm. swarm-webhook gives it to the
worker once and moves the PR card to In Progress; the issue stays in Active. The comment can be on the PR or
on an issue that the PR closes. When the PR has no live worker and no parked session, a worker is started on
the PR with the answer. An issue in Needs Input that no open PR closes goes to Active, and a worker is started
on it. A comment with a `<!-- swarm-` marker, a worker status line and a question are no answer. A status
note that a bot posts as tangentstorm needs the line `<!-- swarm-note -->`: without it, the note reads as
Michal's words. A comment on a card in another column is only logged. A board with `flow = "manager"` is not
changed: its comments are only logged, and the swarm starts no worker there.

That worker's `handoff` (done, clean and pushed, the head shown on its open PR) has no AI
on the success path (`tangentswarm.p6merge`, tangentswarm #89). The worker's
`MERGE-READY <full sha>` PR comment does the same, through swarm-webhook. The swarm checks
the exact head: the PR is open, not a draft and on main; Codex is clean on the head (a
completed review-state summary with both findings flags false); no unresolved review
thread (an outdated one counts unless the worker replied); required CI is green; GitHub
says MERGEABLE. A tangentswarm PR also needs the deploy's test suite to pass on the head merged
onto `main` (tangentswarm #977, "The plain Ready merge"); without a result the PR goes to Ready,
and the Ready sweep merges it. Then it runs `gh pr merge --merge --match-head-commit <sha>`, moves the PR
card and the closed issue cards to Done, runs the merge cleanup (below: the worker ends with
`/exit`, its windows close, a clean worktree and its local branch are removed), writes a `p6-merge` events row,
tells swarmbot that a tangentswarm deploy is needed (only a note), and sends MethBot one
`pull` POST with the next Project 6 Backlog issues for about 4 live workers, in pick order.
A check that fails sends one `exception` POST with the reasons, once per PR and head, and
there is no merge. Each POST is also a `methbot-<kind>` row in the events DB.

A done report that only waits for review is no exception (tangentswarm #270). When every
failing check is a wait (the PR is a draft, Codex has no result on the head yet, required CI
still runs), p6merge makes the PR ready, posts `@codex review` once for the head, moves the
card to Auto Review and queues the park of the worker (the `park` spool op of #219). Then the
normal flow goes on: Codex clean leads to the MinBot check and Ready, and Codex findings move
the card back to In Progress, which wakes the parked worker with them. Any other failing
check is still one `exception`.

A repo in the board's `hold_merge` list (tangentswarm #356: `tangentcode/minbot`) is never
merged by a tool: a done report or `MERGE-READY` gets the same `exception` POST with the
reason "hold_merge", and `swarm-ready-merge` refuses it (a send-back still works). Michal
merges it by hand. His merge event runs p6merge with the `merged` trigger, which does the
card moves and the worker cleanup with no second merge. A launch needs a plain
main checkout at `~/ver/<repo name>`. When it is missing, the launch clones it first
(tangentswarm #535, `worktrees.clone_missing`: `https://github.com/<owner>/<name>.git`, with the
gh credential helper of the git config) and goes on. A path that exists is never changed. The
long-running services read the config only at start.

The worker cap (tangentswarm #285, `tangentswarm.p6cap`) holds on every start of a Project 6
worker, not only on the pull. `SWARM_P6_LIVE_TARGET` (default 10) is its one source.

The rule (tangentswarm #317, Michal 2026-12-07): the cap is fixed at 10, and the memory and the
load of the host are the dynamic gate. With headroom, up to 10 workers run in parallel. When
memory or load is tight, fewer start. The cap is never removed. `p6cap.headroom()` is the one
gate: the minimum of (cap - live workers - queued launches) and what the host admits:

- memory: host MemAvailable over 1.5 GB, and the `swarm-workers.slice` headroom over 700 MB
  (the `launches.admits` floors), with `SWARM_P6_WORKER_MB` (default 1500) for each start.
- load: the 1-minute load under `SWARM_P6_LOAD_PER_CPU` (default 1.5) per core, with
  `SWARM_P6_LOAD_PER_START` (default 1.0) for each start, also for each start that the load does
  not show yet (tangentswarm #955, `startgate`, see "swarm-launch").

A held start logs the reason in plain words, for example `MemAvailable 1400 MB (needs 3036 MB:
1536 MB floor + 1500 MB for a worker)` or `load 6.1 on 4 cores (holds at 6.0)`. An injected cap
(the force launcher's `cap=lambda: None`) can only add a hold; it never bypasses the gate.
Under one lock, held across the check and the start:

- a launch (`TSLauncher.run`: the pull, the idle sweep, `swarm-tslaunch` and any spool
  `tslaunch` request) at the cap makes nothing. It goes to the held queue
  (`tslaunch-held.json`), and swarm-promoted queues it again when a slot is free. The held
  queue drains in the shared pick order (`board.pick_key`: fast-track first), with the hold
  time only as the tiebreak (tangentswarm #311). A main-red fix (a title that starts with
  "Main red:", `board.is_main_red`) counts as fast-track here and in the Backlog pull, also with no
  label. The held launches and the pull share the free starts in this one order, so the pull
  does not take the start of a held fast-track launch (tangentswarm #958). Both read the labels
  and titles of the held launches again first, also of a launch keyed by a PR. The labels and milestone are read again just
  before the order is used. A held launch counts as in flight for the pull. A held launch that
  is queued again and then deferred by memory or CPU admission goes back to the held queue in
  its first place (tangentswarm #920). A launch keyed by a PR (a rework start) goes to the held
  queue from its first deferral, because no Backlog pull would launch it again (tangentswarm #942).
  `tslaunch` was named `p6launch` before tangentswarm #905. The first read takes over the old
  `p6launch-*` state files (`tslaunch.state_file`), and a spool request with the old op still runs.
  The top of the status page shows the headroom and the held launches (`launchstatus`,
  tangentswarm #904).
- a resume of a parked Project 6 worker at the cap is held, and the held wakes retry it.
- `start_agent` (swarm-mcp, `swarm -c start-agent`) in a Project 6 repo at the cap is refused.

```sh
swarm-watch --panes              # the latest capture class of every pane
swarm-watch --once --dry-run     # one pass of every check; print what it would do
swarm-codex-rounds --days 7      # the PRs with the most Codex rounds, round by round
```

### swarm-merge-cleanup: end the worker and remove the worktree after a merge (tangentswarm #118)

After a PR merges, on every board (`tangentswarm.mergecleanup`): an idle Claude in the PR's
worktree is ended with `/exit`, the PR's windows (`<code>-<PR>-*`) and every window with a pane
in the worktree close, the worktree is removed when it is clean, and the local branch is deleted.
The merge event starts it (swarm-webhook `cleanup` for platform, p6merge for Project 6).

- A busy Claude, or a window that runs a program, is never killed. The cleanup stays pending in
  `~/.local/state/swarm-flow/merge-cleanup.json`, and swarm-promoted tries it again every minute.
  A cleanup still busy after 6 hours is reported once.
- A worktree with uncommitted or untracked changes is kept, with its worker, and reported once
  (MethBot exception for Project 6, swarmbot alert for platform). A local branch with commits
  that the PR head does not have is kept and reported once too.
- Such a dirty or kept cleanup is tried again with backoff (tangentswarm #714): 1 minute after
  the first try, then twice as long each time, up to 4 hours (`SWARM_CLEANUP_BACKOFF_MAX`). A
  pass logs nothing for a cleanup that waits. After 24 hours dirty or kept
  (`SWARM_CLEANUP_GIVE_UP`) it is stuck: it is reported once more, as needing a person, and no
  pass tries it again. Commit and push the work, or remove the tree, then run
  `swarm-merge-cleanup --retry owner/repo#N`. A stuck cleanup whose tree is gone, or whose PR
  is open again, is tried once more by itself.
- An untracked generated file (`SWARM_CLEANUP_DROPPABLE`, default `.browsers-installed`) does not
  keep a tree: it is deleted right before the remove. A changed tracked file or any other
  untracked file is never deleted.
- Every 15 minutes swarm-promoted also sweeps `~/ver`: a worktree whose latest PR merged or
  closed, and that no open PR uses, gets the same cleanup. A worktree with no PR is left.
- Never removed: the live checkout, the directories of `[cleanup] keep` (`SWARM_CLEANUP_KEEP`)
  and the names that start with one of `[cleanup] skip_prefixes` in config.toml.
- Never removed on a swarm-flow board (tangentswarm #538): a tree that the swarm did not make,
  such as a tree made by hand with `git worktree add` (`~/ver/implish.rtl-eval`). The swarm
  marks each tree it makes (`worktrees.ensure_worktree`), and each tree it starts a worker in
  (the launch and `start_agent`, also for a tree that was there), with the file `swarm-worker` in the tree's own git directory
  (`<clone>/.git/worktrees/<id>/`). `board.worktree_repo` reads the marker: a tree with no
  marker is no worker tree, so the worker cap does not count a Claude in it, the worker tools
  do not act on it, and no cleanup removes it. A tree from before the marker counts when the
  swarm wrote a worker brief for it (`~/var/briefs/<window code>-<PR>-<slug>.md`, or the idle
  sweep's `sweep-<repo>-<PR>.md`, which names the repo and the branch in its text).

```sh
swarm-merge-cleanup              # one full sweep now
swarm-merge-cleanup --pending    # the pending cleanups and what they wait for
swarm-merge-cleanup --retry tangentcode/platform#686   # try one now, also a stuck one
```

### swarm-sanity: the sanity check (tangentswarm #43)

A deterministic check (no LLM) of the board column rules of methodology `workflow.md` and of
one Claude per worktree. The watchdog runs it at startup, on a board change (a webhook
`projects_v2_item` event, or a changed Project 4 snapshot), and once an hour as a backstop.
There is no polling of its own. A finding must still be there after 10 minutes. Then each
pass makes one report for all its new findings (#82): one incident ticket on Project 6 and
one swarmbot wake. The same finding is not reported again while it stays. Cards in the
Deferred column of any board are not checked. [docs/sanity-check.md](docs/sanity-check.md) lists every check.

```sh
swarm-sanity            # dry run: every finding, and what --apply would do now
swarm-sanity --apply    # file the incident ticket and tell swarmbot
swarm-sanity --json     # the findings as JSON
```

### swarm-sweep: the idle sweep (tangentswarm #250)

A scripted catch-up (no LLM) for PRs that fell out of the loop. The cascade runs it on every
board, at most once every 30 minutes (`SWARM_SWEEP_EVERY`). It picks a draft PR open more
than 2 hours (`SWARM_SWEEP_IDLE_HOURS`) with no review and not marked ready, and an In
Progress card (a conflict bounce-back included). It picks a PR only when it has no live
Claude on its branch, no parked session, no worker on its way, no activity for 2 hours, and
no hold (Needs Input, Blocked, or a `blocked` label). A relay kept for a Project 6 PR counts as
a worker on its way only while the PR has a Claude or a parked session that can take it
(tangentswarm #942). Each pick gets a worker with
the brief `~/var/briefs/sweep-<repo>-<PR>.md`: finish the work, or pre-check the PR and mark
it ready. Platform starts go through the cascade's start retry; Project 6 starts go through
`tslaunch`. A PR is tried once per head, again after 2 idle hours, and at most 3 times; then
one `GAVE_UP` line names it. At most 2 starts per sweep.

A parked session is not a live worker (tangentswarm #547). A card that the rules above pick
but for its parked session (an idle draft with no review, or an idle In Progress card) is
picked by the rule `parked`. It gets no second worker: its parked
session is resumed with one line that names the same brief. A platform resume goes in the
revive queue (`slots.queue_revive`; the cascade runs `claude --resume` when a rework slot is
free). A Project 6 resume goes through `slots.revive_p6` under the Project 6 worker cap; with
no session that can be resumed, the card gets a worker start instead. The same once per
head, 2 hours and 3 tries rules hold. Right before a resume the sweep reads the live Claudes
and the waiting workers again, and skips a worker that runs again.

**A stuck or Blocked rework worker holds no rework slot** (tangentswarm #707). On Dec 18-19,
three stuck rework workers held all 3 rework slots for 19 to 37 hours, and the revive queue
never drained. `slots.rework_holders` counts a rework Claude only when it is not stuck (its
pane is in the `stuck` records of `slots.json`, the rule of `kinds()`, #168) and its card is not
in Blocked. The cascade's park step sets the `blocked` flag of a rework record whose card is in
Blocked, and clears it when the card leaves Blocked. A stuck worker is told again each
`SWARM_STUCK_REALERT` seconds (default 4 hours) while its Claude still sits in the same pane
(`slots.stuck_followup`, and `stuck.check` for the relay timer). The stuck alerts go to the
board's stall bot (`alerts.stall_bot`): a `stall_bot` key of the board, else its owner bot
(MethBot on Project 6), else SwarmBot (the stall webhook or the swarmbot wake). For example:

```toml
stall_bot = { name = "swarmbot", url_file = "~/.config/tangentswarm/swarmbot-wake-url", key_file = "~/.config/tangentswarm/swarmbot-wake-key" }
```

The sweep records its waits in `sweep.json` (tangentswarm #610): a pick that waits for a free
worker slot (the `waits:` line in the cascade log), and a pick whose worker start it queued.
The sanity check reads them: such a PR is a queue, not a fault, so it gets no `no-live-claude`
incident. A slot wait counts while the last sweeps saw it; a queued start counts while its
`tslaunch` request is in flight. A wait older than `SWARM_SWEEP_WAIT_MAX_HOURS` (24) counts no
more, and the sanity check reports the PR again. The `waits:` lines stay in the cascade log.

Before the picks, the sweep records a park for each worker window whose Claude exited by
itself (`parking.exited_pass`, also `swarm-park --exited [--dry-run]`): a pane of the
`agents` session that runs a plain shell in a worker worktree, with no Claude in that
worktree and no parked record. It saves the last screen and the newest session id of the
worktree, as every park does, so that the session can be resumed. It sends nothing to the
pane. No screen or no saved session: no park record.

Before it picks, the sweep fixes each PR that is ready for review (not a draft) in In
Progress, Needs Input or Blocked (tangentswarm #266, the sanity rule `not-draft`). It reads the
PR and its card again first, and leaves a PR alone when either changed. A ready PR in In
Progress whose head no Codex result names is done work: the card goes to Auto Review and
Codex is asked for the head. Every other one becomes a draft. A draft in In Progress with no
worker is then picked as above. A move into one of these columns makes the PR a draft too:
`board.move_card` for the swarm's own moves, and the webhook `draft` action for a move by
anyone else. A PR that is marked ready, or gets a push while it is ready, when its card is in
Needs Input or Blocked becomes a draft again at once (tangentswarm #878, the webhook `handoff`
action). The worker briefs say not to mark it ready there.

```sh
swarm-sweep             # dry run: what the sweep would start now
swarm-sweep --apply     # start the workers now
```

### swarm-colsweep: cards in a wrong column (tangentswarm #265)

A scripted sweep (no LLM) of every swarm board (never a board with `flow = "manager"`). The
watchdog runs it with its hourly sweep (`SWARM_SWEEP_EVERY`). It puts each card that sits in
a column it does not belong in into a valid column:

- An open issue with an empty Status goes to Triage, the column a new issue gets
  (tangentswarm #1018). A card that came on the board less than `SWARM_NEW_ISSUE_GRACE`
  seconds ago waits for the next pass. On Project 4, `swarm-promoted` also does this after
  each board sync. A card that has a Status is never moved by this rule.
- An open issue in Blocked without the `blocked` label goes to Triage. An open issue in Blocked
  with the label waits there for its blockers (tangentswarm #432). An open issue in Canceled
  stays there: Michal can cancel an issue and leave it open (tangentswarm #753).
- An open issue in another pull-request column goes to Active when an open PR closes it,
  else to Backlog.
- An open issue in Done is closed as completed when a PR merged into the repo's base
  branch closes it. A PR merged only into another branch leaves it for a person. With no
  merged PR it goes to Active or Backlog, as above.
- A closed issue in Done stays. A closed issue in another column follows tangentswarm #122:
  Done when completed, Canceled when not planned or a duplicate.
- A pull request in an issue column goes to its PR column: a draft to In Progress, a ready PR
  to Auto Review, a PR merged into the base branch to Done, a PR merged into another branch
  to In Progress, a closed PR to Canceled.

When an issue has more closing PRs than one read shows, a rule that needs them leaves the
card alone.

An issue with a launch in flight is left alone. Each card is read again just before the
action, and the action runs only when the card has not changed. There is no state file: a
failed action is tried again on the next pass.

The pull-request column rule also runs at once, without the hourly wait (tangentswarm #647).
When anyone moves an issue card into a pull-request column, swarm-webhook reads that card
again and moves it to Active or Backlog in the delivery of the move. So the sanity check
(`issue-in-pr-column`) never sees it past its grace. On platform #996, MinBot answered a
Needs Input question on the closing issue and moved the issue card to In Progress. The wake
that the owner bot gets for a question now says which card to move (`answer_how`): only the
PR card, never the issue that the PR closes.

The issue column rule for a pull request also runs at once (tangentswarm #700). When anyone
moves a pull request card into an issue column (Inbox, Triage, Discuss, Backlog, Active),
swarm-webhook reads that card again and moves it to its PR column in the delivery of the move,
by the same rule as the sweep. On platform PR #1144, a draft PR was moved from In Progress to
Active. It stayed there until the hourly sweep, and the sanity check reported it first.

```sh
swarm-colsweep           # dry run: what the sweep would move or close now
swarm-colsweep --apply   # move the cards and close the issues now
```

### The fast-track, blocked and slow-track labels end at Done (tangentswarm #787)

When an item is done, the swarm removes its `fast-track`, `blocked` and `slow-track` labels
(any case; "fast track" and other spellings too). Done means a merged PR, or an issue closed
as completed. An open item, a closed PR that was not merged and an issue closed as not
planned or as a duplicate keep their labels. A card that is moved into Done while its item
is open keeps them too.

- swarm-webhook removes them at the merge (the PR and each issue it closes), at the close of
  an issue, and at each move of a card into Done, by anyone.
- swarm-colsweep removes them from each done item in Done that still has one, for an event
  that was lost.

`tangentswarm/donelabels.py` reads the item again (one GraphQL query) right before it
removes a label, so a late event for an item that was reopened removes nothing. The removal
is a REST `DELETE`. A label that is already gone is a 404, and the read after the removal
decides. In the webhook, a rate limit or a transient error holds the delivery for a replay.

### swarm-unit-check: every swarm unit runs from flow-live (methodology #84)

In methodology #84, two MCP units ran from `~/srv/swarm-tmux` while the other swarm units
ran from `~/ver/tangentswarm.flow-live`, so a deploy did not reach them. `swarm-unit-check`
reads each swarm user unit (`swarm*.service`) that is enabled or active, with `systemctl
--user show`: WorkingDirectory, PYTHONPATH and ExecStart. It finds where Python imports
tangentswarm from: the first sys.path entry (the working directory for `python -m`, or the
script directory), then PYTHONPATH. That must be flow-live. A WorkingDirectory or an
ExecStart path in another tangentswarm checkout also fails. When the unit runs, its process
is checked the same way, with the cwd and environment from `/proc`. A disabled unit that is
not active is skipped. A running template instance (`swarm@x.service`) or transient unit
has no unit file of its own; it is found with `systemctl --user list-units` and checked while
it runs. It exits 1 and names each bad unit; it exits 2 when it cannot read
systemd.

Only the units tangentswarm owns can fail it (tangentswarm #227). The `swarm*` glob also finds
units of other tools: swarmbot's old `~/bin/swarm-park-idle` failed a deploy and its rollback.
A unit is owned when its name is in `unitcheck.OWNED` (the deploy's UNITS, the units in
`deploy/`, `swarm-mcp-http` and `swarm-cascade-after-ratelimit`), when its unit file or a
drop-in has the line `X-Tangentswarm=yes`, or when its WorkingDirectory, PYTHONPATH or
ExecStart (or its process) is in flow-live or another tangentswarm checkout. Any other unit
gets a `warn` line and never fails. A unit named on the command line is checked as owned.

```sh
swarm-unit-check                 # one line per unit; exit 1 if any unit fails
swarm-unit-check --json          # the results as JSON
swarm-unit-check swarm-webhook.service   # only these units
```

The flow-live path is `$SWARM_FLOW_LIVE` (default `~/ver/tangentswarm.flow-live`).

Where it runs:

- The sanity check runs it as the rule `unit-source`. swarm-promoted runs the sanity check
  at startup, so each flow-live deploy (it restarts swarm-promoted) runs it, and so does the
  hourly pass. A bad unit wakes swarmbot and opens an incident ticket.
- A deploy script on the host calls it after its restarts, so the deploy fails loudly:

  ```sh
  ~/ver/tangentswarm.flow-live/bin/swarm-unit-check || exit 1
  ```

  The host script (`~/bin/swarm-flow-live-deploy`) is host config outside this repo,
  so this line is added there by hand.

### swarm-ci-runner: CI on the self-hosted runner on tcode (tangentswarm #532)

The CI runs use a self-hosted GitHub Actions runner on tcode, so they cost no Actions minutes.
The runners are org-level runners of tangentcode. They run under the memnar user as systemd
user units: `deploy/gh-runner@.service` (one instance for each runner) in `deploy/gh-runner.slice`
(the CPU and memory cap of all runners together). One runner runs one job at a time, so the
number of instances (`SWARM_CI_RUNNERS`, default 2) is the concurrency cap. The job hook
`bin/gh-runner-clean.sh` empties the workspace before and after each job. See
[docs/ci-runner.md](docs/ci-runner.md) for the rules and the host setup.

```bash
swarm-ci-runner check                        # name each workflow job that breaks a runner rule
swarm-ci-runner check --dir . owner/repo     # the workflows of a checkout
swarm-ci-runner verify-run owner/repo RUN    # did the run use tcode, with no billed minutes?
swarm-ci-runner plan                         # the setup commands
```

`check` exits 1 when a Linux job of a moved workflow is GitHub-hosted, when a self-hosted job
does not name every label (`SWARM_CI_RUNNER_LABELS`, default `self-hosted linux tcode`), when a
`pull_request_target` workflow uses a self-hosted runner, when a Windows job is not nightly
only, or when a `runs-on` cannot be read. `verify-run` exits 0 only when every job is read
and finished: a run that is not finished, or a read that fails, is exit 2.

### The web/ step of the deploy: the swarm status page (tangentswarm #401)

After `tangentswarm.deploy` moved flow-live to a new main (result `deployed`) and that main
has `web/package.json`, `tangentswarm.webdeploy` publishes the status page. It is plain
git, npm and systemctl: no GitHub Actions and no model calls.

1. A build worktree (`$SWARM_WEB_BUILD`, default `<deploy state>/web-build`) goes to the
   target. `npm ci` runs only when `web/package-lock.json` changed or `node_modules` is
   missing. Then `npm run build:root` and `npm run build:server` run, with `VITE_WEB_SHA`
   set to the target sha. A main whose web/ tree is the one that is served builds nothing.
2. `web/dist-root` is copied to a new release dir in `$SWARM_WEB_RELEASES` (default
   `web-releases` next to the root), with `version.json` (sha, web tree, time) and
   `<meta name="swarm-web-sha">` in `index.html`. Then the nginx root `$SWARM_WEB_ROOT`
   (default `~/ver/swarm-status-page/dist-root`) becomes a symlink to it: a new symlink
   is renamed over the old one. The release before it stays for a rollback by hand
   (`$SWARM_WEB_KEEP` releases in all, default 3). On the first run a root that is a real
   directory is moved to `pre-deploy-<time>` in the release dir. Directories the deploy creates are
   0755 whatever the umask, so nginx can pass through them.
3. `web/dist-server/server.mjs` is copied into flow-live's `web/dist-server/`. The status
   server is restarted (`$SWARM_WEB_RESTART`, default `sudo -n systemctl restart
   swarm-status-page`) only when that bundle differs from the one the last good restart
   loaded. A failed copy or restart is tried again on the next deploy, with no new build
   while the build still holds that bundle.
4. A failed build keeps the previous build served. It is reported once per web tree, and a
   failed restart once per bundle, through the deploy's report to swarmbot.
5. The served web sha is in the deploy log (`web` in the row; `swarm-deploy log` prints
   `web=<result>@<sha>`), in `<deploy state>/web.json` and at `/version.json` on the site.

`SWARM_WEB_ROOT=off` turns the step off; `SWARM_WEB_RESTART=off` never restarts. A web/
failure never rolls back the swarm deploy, and no web/ step runs when the swarm deploy did
not deploy.

Host setup (CornerBot owns root and systemd): the restart needs a sudoers rule for exactly
`systemctl restart swarm-status-page` for the deploy user, or a user unit and a
`SWARM_WEB_RESTART` that restarts it. For the cut-over, the unit runs
`node ~/ver/tangentswarm.flow-live/web/dist-server/server.mjs` with
`TANGENTSWARM_SRC=~/ver/tangentswarm.flow-live`, so its Python readers are the live code.
The unit is `deploy/swarm-status-page.service`, a system unit. It sets `PATH` with
`/home/memnar/bin` first, because a system unit gets no login `PATH` and then finds the older
`/usr/bin/gh` (tangentswarm #893). The deploy does not install it: copy it by hand (the steps
are in the file).

### swarm-repo-deploy: an optional deploy unit per repo (tangentswarm #689)

A repo can deploy on its own host after each merge into main, with no GitHub Actions and no
model call. Name its systemd unit in `config.toml`:

```toml
[deploy_on_merge]
"tangentcode/implish" = { unit = "deploy-hook-reconcile.service", scope = "system" }
```

- `scope = "user"` (the default) runs `systemctl --user start --no-block UNIT`;
  `scope = "system"` runs `sudo -n /usr/bin/systemctl start --no-block UNIT` (a narrow
  sudoers line for exactly that command).
- `branch` (default `main`) is the branch whose merges deploy. Merges into other branches are
  ignored. A repo with no entry starts nothing (the default). The repo need not be on a
  board, but its webhook must reach swarm-webhook.
- swarm-webhook starts the unit for a merged PR. A sha that was started for the repo is not
  started again, and a merge event that is older (`merged_at`) than the newest started merge
  of the repo is ignored. A failed start records no success, so the next event or pass tries
  again.
- A start is only queued (`--no-block`), so it stays pending until its outcome is confirmed:
  the host serves the sha (`deploy_sha`), or with no `deploy_sha`, `systemctl show` says the
  unit's last run began after the start and has `Result=success`. A failed run, or a run that
  began before the start, is started again, at most `SWARM_REPO_DEPLOY_TRIES` (default 3)
  times for one head. Then one `gave-up` row is logged and the repo waits for a new head.
- swarm-promoted runs a reconcile pass every `SWARM_DEPLOY_PASS_EVERY` s: `git ls-remote` of
  the branch (`remote`, default `https://github.com/OWNER/REPO.git`). A head that was never
  started is started. With `deploy_sha` (a path to the host's `.deploy-sha`), the pass starts
  the unit while that file is not the head.
- The host unit must be idempotent: it compares its `.deploy-sha` with `origin/<branch>`,
  builds, and swaps an atomic symlink.
- State (`repo-deploy.json`) and the log (`repo-deploy.log`, one JSON row per attempt with
  repo, sha, source and result) are in the deploy state dir, keyed by owner/repo.
  `swarm-repo-deploy config` shows the parsed entries, `swarm-repo-deploy log` the last rows.

### swarm-platform-main: deploy platform main with no GitHub Actions (tangentswarm #830)

After each merge into `tangentcode/platform` `main`, `swarm-platform-main.service` deploys the
head of `main` on tcode. It replaces the `main` jobs of platform's `redeploy.yml`. The order is
`main`, `auth-minneron`, `ceo-main`, `auth-ceomatic`, `avo-main`. A failed target does not stop
the later ones. After `main`, `ceo-main` and `avo-main` it runs `check-live-sha.sh` against the
live `/build-sha.txt`, and for `avo-main` also `check-site-auth.sh`. Both scripts come from the
deployed commit.

- `[deploy_on_merge]` starts the unit (see swarm-repo-deploy): at the merge webhook, and in the
  reconcile pass when a webhook was missed. A failed run is started again, at most
  `SWARM_REPO_DEPLOY_TRIES` times. It does only the targets that are not ok yet.
- A failure wakes swarmbot once, with the target and the cause.
- `config check fail: ...` (platform #1228, for example `cannot run
  api/ts/public-url-check.mts with the node of web-avo-api.service`) is reported as a HOST SETUP
  FAULT. The same commit is not built again for it. Fix the host, then run
  `swarm-platform-main run --force`.
- `swarm-platform-main status` shows the last commit and the result of each target. The state is
  `platform-main.json` in the deploy state dir. The full output is in
  `journalctl --user -u swarm-platform-main`.

Host setup, once, in this order (CornerBot owns root):

1. Install `deploy/redeploy-entry.sh` from platform `main` as
   `/usr/local/lib/platform-deploy/redeploy-entry.sh` (root:root, 0755).
2. Add this sudoers line. It allows only the five main targets and a full sha:

   ```text
   memnar ALL=(michal) NOPASSWD: /usr/local/lib/platform-deploy/redeploy-entry.sh ^(main|ceo-main|avo-main|auth-minneron|auth-ceomatic) [0-9a-f]{40}$
   ```

3. Copy `deploy/swarm-platform-main.service` to `~/.config/systemd/user/` and run
   `systemctl --user daemon-reload`.
4. Add `"tangentcode/platform" = { unit = "swarm-platform-main.service" }` to
   `[deploy_on_merge]` in `config.toml`. The next pass deploys the current head of `main`.
5. After the first good run, set the repository variable `DEPLOY_VIA_WEBHOOK=true` on
   `tangentcode/platform`. It makes every deploy job of `redeploy.yml` skip, so nothing deploys
   twice if the workflow is enabled again. Do not set it before: with it, a manual run of the
   workflow deploys nothing, and that run is the fallback until tcode deploys `main`.

### swarm-scheduled-ci: the nightly and weekly runs of platform main (tangentswarm #839)

Two systemd user timers on tcode replace the `schedule:` runs of the GitHub workflows of
`tangentcode/platform`. They use no GitHub Actions minutes and no model calls.

| Timer | When (ET) | What | Replaces |
| --- | --- | --- | --- |
| `swarm-nightly-main.timer` | each night, 2:17 AM | every suite of `main` | `web.yml`, `rs.yml`, `mna.yml` |
| `swarm-weekly-dictation.timer` | Monday, 4:43 AM | the long dictated take drive | `dictation.yml` |

Both run the head of `origin/main` with the local Merging runner (see swarm-staging-tests): the
same worktree, packages, test-slot jobs and `runner.lock`. A Merging run that starts during a
scheduled run waits for it, and a scheduled run waits for a Merging run.

- **Nightly.** It runs every suite in the `suites` and `full_only` settings, not only the affected ones, and a red
  suite does not stop the others. It adds what the workflows do beyond the Merging suites: the
  API docs build, `dist/gs` for the render tests of `rs`, the release build of `mna`, and the
  start of the front door from a production install (`front-door`). A skipped test in `rs` or
  `ptw-ref` fails the suite. The manual Windows job of `mna.yml` stays on GitHub.
- **Dictation** (`tangentswarm/dictationci.py`). It builds `mna`, starts an STT service from the
  tested commit on a free port, and runs `tools/mna/drives/dictation_long_take.py`. It does not
  use the `minavo-stt` service of the host. Piper, the STT packages and the models are kept in
  `~/.local/state/swarm-flow/local-test-deps`. The evidence of the last run is in
  `~/.local/state/swarm-flow/scheduled-ci/dictation-mna`.
- **Alerts.** A run that does not pass sends one alert, on the channel of failed workflow runs
  (`runalerts.send_notice`: the stall webhook, else a swarmbot wake). It names the red suites, the
  commit and the log. This includes a setup error, a timeout, a stopped run and a `main` that
  cannot be fetched. An alert that is not delivered is kept in `scheduled-ci/alerts.json`, and the
  next run of either job sends it. A run that a reboot cut off is reported by the next run.
- **Limits.** `[scheduled_ci] nightly_minutes` (120) and `dictation_minutes` (75) count test
  execution. The wait for the lock and the slots has `[staging_tests] wait_timeout_minutes`.

```sh
swarm-scheduled-ci status                    # the last result of each job
swarm-scheduled-ci run nightly               # run it now, and wait for the result
systemctl --user start --no-block swarm-nightly-main.service   # the same, from the unit
```

Host setup, once:

```sh
cp deploy/swarm-nightly-main.* deploy/swarm-weekly-dictation.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now swarm-nightly-main.timer swarm-weekly-dictation.timer
```

After the first good run of each job, remove the `schedule:` triggers from the four workflows of
`tangentcode/platform`. `workflow_dispatch` stays.

### swarm-card-move: a card move that waits out a rate limit

Every swarm card move goes through `tangentswarm.cardmove.retry` (tangentswarm #299):
`board.move_card` (p6merge, the hooks, the sweeps, the webhook, swarm-api) and the
Project 4 launcher. A GitHub rate-limit error (primary, secondary or abuse limit, from a
user token or an App installation) is tried again after 30 s, then 60, 120 and 240 s (the
cap). Any other error fails at once. Before each retry the card's column is read again:
a card already in the target is not moved again, and a card that left its start column
during the wait (a hand move) is not moved back (exit 3 in the CLI). If the start column
cannot be read after the first limit, there is no retry. A daemon waits at most `SWARM_CARD_MOVE_DAEMON_WAIT`
seconds (default 30); the webhook then holds the delivery and runs it again after the reset.

`bin/swarm-card-move` moves one card with `minbot --apply project status` and waits up to
`SWARM_CARD_MOVE_MAX_WAIT` seconds (default 900, or `--max-wait`):

```sh
~/ver/tangentswarm.flow-live/bin/swarm-card-move tangentcode/tangentswarm 299 Done [--project 6]
```

Exit 0: moved (or in that column already). Exit 1: not a rate limit; the raw error is printed. Exit 2: still
rate-limited; the raw error, the account that hit the limit and the reset time (when the
error names them) are printed. Each try is one line in
`~/.local/state/swarm-flow/card-move.log` (`SWARM_CARD_MOVE_LOG`). It replaces the
stopgap `~/bin/p6-card-move`: the MethBot merge hook calls this path instead.

### swarm-lock: one gate operation at a time

Only one merge or gate operation may run at a time: `hr-gate --apply`, `hr-gate
--sweep`, `pending-promote` and the work merge. Each takes one global lock with a
non-blocking flock. A second caller prints `busy: <holder>` and exits 75 at once, with
no API call; the next event or pass tries again. swarm-tick reports a busy lock as a
note, not as an error.

```sh
swarm-lock -n work-merge -- git push origin HEAD:work   # run a command under the lock
swarm-lock --status                                      # free, or busy and the holder
```

The lock file is `$SWARM_GATE_LOCK` (default `~/.cache/swarm-serial.lock`); the holder
note is next to it. `SWARM_SERIAL_HELD=1` (or the older `HR_GATE_LOCK_HELD=1`) marks a
run whose parent already holds the lock. `hr-gate --apply` also skips draft PRs before it takes the lock.

### swarm-hookgate: the CI-completion hook's front gate

A CI-completion hook runs `ci-last-check SHA` first and stops when it exits 1. A storm
of CI events on new draft PRs once used up the whole REST quota. `swarm-hookgate`
decides before any REST call:

```sh
swarm-hookgate ci-last-check SHA   # gate, then the REST check; 0 = go on, 1 = stop, 2 = error
swarm-hookgate check SHA           # gate only (no REST call)
swarm-hookgate wait                # return once the REST quota has a reserve; sleep through the reset
```

- It maps the SHA to a PR with a cached board snapshot (GraphQL only; refreshed when it
  is older than 2 minutes or the SHA is not a known head).
- It skips closed and draft PRs, and every card outside Auto Review and Pending.
- It debounces per head: a head with complete CI is skipped for 30 minutes, and repeated
  events while CI runs reach the REST check at most once a minute.
- Below 300 REST calls left it waits for the reset time instead of failing mid-run.

The `SWARM_HOOK_*` variables override these limits. The state is in `~/.cache/swarm-hook`.

## The swarm page client (tangentswarm #246)

The page at swarm.tangentcode.com is a static Vite build of `app/swarm` and `web/js/swarm`.
It needs a platform checkout for GameSketchLib and the VFS at build and test time
(`PLATFORM_DIR`, default `../platform`). `npm test` runs its tests, `npm run build` writes
`dist/swarm`, and `swarm-page publish --docroot DIR` copies the build to the docroot and
writes `.deploy-sha`. See [docs/swarm-page.md](docs/swarm-page.md).

A usage strip above the board shows one tile per AI account (plan, used/limit bar, reset time
in ET, fetch age). It reads `GET /api/usage` and its button calls `POST /api/usage/refresh`
(#232); the button stays off until the next real refresh is allowed. A row with an error or
no numbers shows "unknown" and the reason. Data older than 30 minutes is marked stale. Until
`/api/usage` answers, the strip shows labelled demo data (#248).

## swarm-api: the Swarm status API (tangentswarm #24)

`swarm-api` is a loopback HTTP service (default `127.0.0.1:8779`) for the swarm
page client (the Petri-net control panel in `app/swarm`, see [docs/swarm-page.md](docs/swarm-page.md)) and, later, a coordinator. The front proxy on the swarm
host routes `/api/` to it. It answers only `/api/*`; the app (`/`) and the MCP routes
(`/mcp/*`, `/login`, `/token`, `/authorize`, `/register`, `/revoke`, `/.well-known/`) are not
its routes. It refuses to bind a non-loopback address.

Read (per swarm; `{b}` is the board number): `GET /api/swarms` (each board with its number,
display `name`, `owner`, `repos`, `staging`, `flow` and `path`; the name is the `name` key of
its `[[boards]]` entry, else its repo names; next to the boards, `display_timezone` is the
`[web] display_timezone` of the config, #855), `/api/swarms/{b}/places`
(each column with its open cards and a count), `/transitions` (the steps, who fires each,
the rules and the limits; Human Review has none), `/events` (the events DB, each row
handled, unhandled, pending, dropped or error; `?since=&limit=&source=&pr=`), `/messages`
(the swarm-hub messages; read = handled) and `/lease` (the coordinator lease: none until
#23 adds one; and the serial gate lock's holder note and queue). `GET /api/health` needs
no auth; `GET /api/whoami` shows the caller.

Human actions (JSON bodies): `POST /api/swarms/{b}/cards/{n}/triage {"action": "approve" |
"backlog" | "active" | "discuss"}` (approve = Backlog, where the launcher takes work),
`POST /api/swarms/{b}/cards/{n}/answer {"body"}` (a comment where the question is: each linked issue whose latest comment is
the question, else the card itself; then Needs Input
-> In Progress, which swarm-webhook relays to the worker) and `POST
/api/swarms/{b}/messages/{id}/answer {"body"}` (a hub reply to a question or blocker). Each
one uses the swarm's own tools (`board.move_card`, `tick.sh` for the gh write, the hub
client) and logs a `human-action` row with the human as actor.

Owner bot answer (tangentswarm #450): `POST /api/swarms/{b}/cards/{n}/bot-answer {"body"}`
is the answer route for the owner bot of board b (minbot on Project 4, MethBot on Project 6,
or the board's `owner_bot` entry). It needs no human login: the bot sends `Authorization:
Bearer <key>` with the key in its answer key file (`minbot-answer-key` or
`methbot-answer-key` in `~/.config/tangentswarm/`, or the entry's `answer_key_file`; mode
600, 32+ characters; no file: 503). It works in read-only mode. The comment's first line
names the bot, then the card moves Needs Input -> In Progress and swarm-webhook relays the
answer to the worker.

The owner bot's own answer on the PR or on the linked issue counts as Michal's (the MinBot
check's open question, the answer relay, the Stop hook): a comment by the bot's login (an app
login only as an app; the entry's `login` key for another board) whose first line starts with
"Answer" ("Answer from minbot: A. ..."), or with the bot's name for itself and then "answer"
("Board-owner answer: option 2.", "MinBot's answer: A."; tangentswarm #521). The minbot app is
also the swarm's identity: a comment with a swarm marker is the swarm's own, and one with no
marker is the owner bot's. Its other comments are no answer. A worker that
reports done on a Needs Input card whose question has such an answer (or Michal's) is not held:
the Stop hook moves the card to In Progress and runs the handoff.

Auth:

- Work login (browser): the front proxy does the work login and forwards `X-Swarm-User:
  <login>` and `X-Swarm-Proxy-Secret: <secret>`. The secret is in
  `~/.config/tangentswarm/api-proxy-secret` (`$TANGENTSWARM_API_PROXY_SECRET_FILE`; mode
  0600, 32+ characters). Without the right secret the user header is ignored. Proxy users
  read and write; `$TANGENTSWARM_API_HUMANS=a,b` limits writes to those logins.
- Machine credential: `Authorization: Bearer <token>` from `swarm auth token issue --client
  NAME --scopes tangentswarm:status` (read). A write also needs `tangentswarm:act`, which
  the CLI issues only with `--subject LOGIN` (the human the token acts for). A token with
  another resource (an MCP token) does not count.
- A write must be `Content-Type: application/json` and, when the browser sends `Origin`,
  same-origin (`Host` or `X-Forwarded-Host`). There is no CORS.

Read-only mode: `swarm-api --read-only` (or `TANGENTSWARM_API_READ_ONLY=1`) refuses every
human action with 403, and `/api/whoami` shows `can_write: false`. The site unit
`deploy/swarm-api.service` runs this way behind swarm.tangentcode.com's basic auth; see
[docs/swarm-api-site.md](docs/swarm-api-site.md) for the unit, the nginx block and the
steps (tangentswarm #215).

### swarm-usage: AI account usage (tangentswarm #232)

`swarm-usage` (`tangentswarm/usage.py`, stdlib, no LLM) reads the usage of each AI account
and writes the rows to `~/.local/state/tangentswarm/usage.json`. Each row is `{provider, plan,
used, limit, unit, resets_at, fetched_at, source, error}`. The sources: Claude from the OAuth
usage endpoint that Claude Code reads (token from `~/.claude/.credentials.json`), Codex from
the ChatGPT usage endpoint that the Codex CLI reads (`~/.codex/auth.json`), Muse from `muse
usage --json`, with the local token counts of the Muse session logs next to it
(`tangentswarm/muselogs.py`, #1077), and Gemini from `agy usage --json` (the Antigravity CLI's account quota command,
"Gemini Models" group; tangentswarm #377). The module docstring records each source. Credential files must be mode 0600, and no token is logged.

A refresh is a no-op while the cache is younger than `$SWARM_USAGE_MIN_AGE_MIN` minutes
(default 3). `deploy/swarm-usage.timer` runs one every 15 minutes. `GET /api/usage` serves
the cache with `next_refresh_at`. `POST /api/usage/refresh` runs a debounced refresh: any
signed-in identity may call it (also in read-only mode), from the same origin.

## swarm-webhook, the events DB and swarm-events

`swarm-webhook` (`tangentswarm/webhook.py`) is the GitHub org webhook receiver. It runs the
board rules with no LLM.

**A new issue in Triage wakes the board manager (tangentswarm #616).** A new issue without
the `human-review` label is the board manager's to approve into Backlog. Before, only a
comment on an issue woke anyone, so platform #930 and #903 sat in Triage for one or two days.
Now an issue that is opened into Triage (`issues` `opened`), or added to the board in Triage
(a Status edit from no value), wakes the board's manager bot once per repo and issue
(`Executor.triage_wake`, payload kind `triage`). The bot is `alerts.exception_bot`: minbot on
Project 4, else the board's `exception_bot` or `owner_bot` (MethBot by default on a "swarm"
flow board). The issue and its card are read again first: a closed issue, a `human-review`
issue (Michal's to move) or a card that left Triage wakes nobody. With no bot, or a failed
POST, swarmbot gets a `TRIAGE handoff` wake, and nothing is marked sent.

Everything the swarm does is one row in one append-only SQLite table,
`~/.local/state/swarm-flow/events.sqlite` (`tangentswarm/eventdb.py`, `$SWARM_EVENTS_DB`).
The old `webhook-events.sqlite` is renamed to it once. Each row has a `source` and an
`actor`:

| source | what |
| --- | --- |
| webhook | every GitHub delivery (received, handled, replay) |
| mcp | every worker MCP call (worker_status, handoff, request_review) |
| stop-hook | each Stop hook run and its decision |
| launcher | a launch (branch, draft PR, brief, worker) and a worker start |
| slots | park (/exit), resume, feedback to a running Claude, tell |
| relay | a merge-main relay to a Claude pane |
| minbot, gh | every `minbot --apply` call and every gh call that writes |
| board | every card move, with its PR and column |
| cascade | each cascade pass (its lines) and each MinBot check |
| hr-gate | hr-gate's own card moves |

Rows are written with `eventdb.log_event()`, which never raises.

Two indexes serve the reads by time (#965, `eventdb.TIME_INDEXES`): `ev_received` for the
touched map of the status page, and the partial index `ev_recovery` for the recovery pass of
swarm-webhook. A new or small DB gets them when it is opened. In a big DB only swarm-webhook
builds them, in its first recovery pass after a start (`webhook.index_events`): one index per
transaction, stopped and rolled back after `INDEX_MAX_LOCK` s, and not with less than
`INDEX_MIN_FREE` bytes of free disk. A failed build is logged and tried again after an hour. All
reads work without the indexes; they are only slower.

`swarm-events` is the console viewer of that log. `--source mcp,stop-hook` shows only those
sources. It opens the DB read-only and shows today's events (ET), one row per event: time,
status (handled, queued, failed), event (an action row starts with its source), PR, actor and the outcome in plain words ("moved #513 to Done; cascade"). Skipped events, log-only
events, redeliveries and cascade passes that did nothing are hidden. A signature shows only
when it failed (white on red); a failed event is red. In a terminal the screen is redrawn
every 10 s (`--redraw`): rows from the last 2 minutes are bright, and each older minute is a
darker gray. `-v` prints the rows as JSON. `--since all|YYYY-MM-DD` and `--once` are also
available.

The Agents screen (press `a` in a terminal, `e` to go back, `q` to quit; or start with
`--agents`) shows one line per pane of the `agents` tmux session, read live from tmux, `/proc`
and `~/.claude/sessions` (`tangentswarm/livestate.py`, `tangentswarm/agents_view.py`). When
the panes do not fit, `j`/`k` (or the arrows) scroll a row and space/`b` (or PgDn/PgUp) a
page; the header and the summary stay. No line is wider than the terminal. Each line shows:

- the Claude pid, or "no claude" when no `claude` process runs in the pane;
- active or idle: the Claude session status, and a screen capture once a minute (a screen
  that changed in the last minute is active);
- tests (pytest, jest, vitest, ...) and other processes in the pane;
- the memory and CPU of the pane's process tree;
- the PR and card, from the board snapshot file (never fetched by the viewer).

The header shows the load average, the worker slice memory, the running Claudes against their cap
`SWARM_MAX_CLAUDES` (default 9; every running Claude counts, idle or not, on a ticket or not),
and the start capacity. Starts are held while the worker memory is short
or the 5-minute load average is over `SWARM_LOAD_PER_CPU` (default 1.5) per CPU
(`launches.admits`), and the capacity is never more than the 1-minute load admits
(`launches.start_room`). With `--once` or a pipe the screen prints once.
`python -m tangentswarm.livestate --json` prints one sample as JSON (for the sanity check, #43).

Install it, in one of these ways:

    pip install .                                          # the swarm-events entry point
    ln -sf "$PWD/bin/swarm-events" ~/bin/swarm-events      # or: this checkout, no install

The `bin/swarm-events` wrapper uses `$TANGENTSWARM_PYTHON` (default `python3`). To keep it
open in tmux:

    tmux new-session -d -s events -n webhook ~/bin/swarm-events
    tmux attach -t events

Private ids, hosts and secret paths are in `~/.config/tangentswarm/config.toml`, never in
the repo. `tangentswarm/config.example.toml` shows the shape.

**The code names no repo, login, host, bot account or local path of one installation
(tangentswarm #874).** They are in config.toml, and `tangentswarm/localcfg.py` reads them once, at
the start of a process. `config.example.toml` documents each key. A key that is not set gives an
empty list or a neutral word. swarm-webhook and swarm-promoted do not start (exit status 2) when
`[project] number`, `[project] repos`, `[human] name` or `[human] login` is not set.
`tests/test_localcfg.py` fails when a string in the code names a detail of this installation: add a
key to the config instead.

**swarm-webhook reads a changed config.toml again (tangentswarm #851).** Before each delivery,
and every 5 seconds, it checks the file. When the file changed, it takes the new `[project]`
and `[[boards]]` entries and logs `config reloaded; new repos: ...`. So a repo that you add to
a board needs no restart of swarm-webhook. It waits until the file is 2 seconds old
(`config.SETTLE`), because a newer file can be half written. The deliveries stay in the inbox
until then. It refuses a file that it cannot read, a bad board entry, or a `[project]` with no
`id`: the old boards stay, and the log says why. A missing file is the same. While the file is
refused, a delivery of a repo or project that is on no board waits in the inbox for up to one
day (`webhook.REFUSED_HOLD`), and it runs when you correct the file. A value that another module reads at import still needs a restart. The MCP servers
also need a restart to see a new repo.

**swarm-promoted also reads a changed config.toml again (tangentswarm #1022).** It checks the file
every second, with the same rules. So a board flag such as `flow = "manager"` reaches the Backlog
pull, the self-parked check, the sanity check and the sitting check with no restart. The Backlog
pull does not start while a new file is less than 2 seconds old.

**Active on a board with `flow = "manager"` (tangentswarm #1022).** An issue that is moved from
Inbox, Triage or Discuss to Active stays in Active. On the other boards, an open issue with no open
PR goes on to Backlog for the launcher (tangentswarm #682).

**A card of another owner's repo (tangentswarm #544, #851).** GitHub can leave the card out of
the `projectItems` of a PR when the repo's owner is not the board's owner. `board.pr_card` and
`p6merge.card` then look the card up in the project's own items (`boards.content_item`).

**The pre-merge labels on a board without staging (tangentswarm #851).** When a PR becomes a
draft, the swarm reads its labels and removes `merge-ready` and `pre-merging` only when they
are on it. So a repo where minbot cannot manage labels gives no error when there is nothing to
remove. A label that is on the PR and cannot be removed is still an error.

## swarm-methlab: Meth Lab, the test environment for the swarm flow

`swarm-methlab` (`tangentswarm/methlab.py`, tangentswarm #115) tests the swarm flow with no
GitHub and no network. `methlab.FakeGitHub` is an in-memory GitHub (PRs, issues, board cards,
Codex reviews, CI). The real webhook rules run against it in `tests/test_methlab.py`.
`swarm-methlab replay --hours H` runs the recorded deliveries of the event DB (read-only)
through the current rules and lists each decision that changed. `swarm-methlab live-check`
and `live-env` guard the settings of the on-demand live sandbox (a separate test org). See
[docs/meth-lab.md](docs/meth-lab.md).

## swarm-tmux-status: which swarm windows are working

`swarm-tmux-status` is a standalone console table of the windows in the swarm tmux session
(default `agents`, or `--session` / `$SWARM_TMUX_SESSION`). It reads tmux only. Each window
gets one class from its foreground command and its screen:

- `WORKING`: Claude runs and is busy ("esc to interrupt" under its input box)
- `idle`: Claude runs but does no work
- `shell`: no Claude, a shell prompt
- a program name (such as `python`): no Claude, another program in the foreground

A row also shows the window index, the ticket from the window name (`mn-458-...` is
`mn #458`) and the last activity line (Claude's last transcript entry, or the shell's last
line that is not a prompt). The default view lists only the working windows. Keys: `a`
toggles all windows, up/down or `j`/`k` select, Enter or `z` zooms into the window's recent
output, Esc or `q` goes back, `r` refreshes now. It refreshes every `--interval` s (default 2).

    swarm-tmux-status                    # the interactive table
    swarm-tmux-status --once [--all]     # print the table once
    swarm-tmux-status --zoom 41          # print the recent output of window 41
    ln -sf "$PWD/bin/swarm-tmux-status" ~/bin/swarm-tmux-status   # this checkout, no install

## License

MIT
