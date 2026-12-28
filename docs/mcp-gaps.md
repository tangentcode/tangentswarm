# MCP gaps: what MethBot does by hand

MethBot (the Project 6 board manager) does its swarm work over SSH and shell. This page lists
each operation and says if an MCP tool of this repo covers it (tangentswarm #435).

The MCP servers of this repo:

- `swarm-mcp` (`tangentswarm/mcp_server.py`): the operator server. It reads and drives tmux
  panes, agents, worktrees and cloud sessions, and it reads the boards and the swarm status from
  the status page's cache (tangentswarm #900). It has no kill tool and no arbitrary command,
  by design.
- `swarm-agent` (`tangentswarm/agent_mcp_server.py`): the message tools of the agents.
- `swarm-worker-mcp` (`tangentswarm/worker_mcp.py`): a worker's tools about its OWN worktree
  and PR only. MethBot cannot use them on other PRs.

The **MCP?** column has one of: covered (with the tool), partly covered (with the tool and
the gap), or missing. `tests/test_mcp_gaps_doc.py` checks that each tool named here exists.

## Board (Projects 4 and 6)
| Operation | How it's done now | MCP? |
|---|---|---|
| List cards by column, with counts | `gh project item-list` / GraphQL `projectItems` | covered: `list_boards` (counts), `board_cards` (cards by column, with filters), `merge_queue` |
| Move a Project 6 card | `P6_MOVE_MAX_WAIT=120 ~/bin/p6-card-move <repo> N '<Status>'` | missing. `handoff` and `needs_input` move only the caller's own card, to fixed columns. |
| Move a Project 4 card | `gh project item-edit` with project, field, option and item ids | missing |
| Add an issue or PR to a board | `gh project item-add 6 --owner tangentcode --url ...` | missing |
| Read a card's history and webhook outcome | journal and webhook logs on tcode | partly covered: `issue_events` gives the events of an issue or PR with the outcome of each webhook, from the events DB. It does not read the journal. |

## Tickets
| Operation | How it's done now | MCP? |
|---|---|---|
| Create, edit, retitle, close (with reason) | `gh issue create/edit/close`, REST `gh api` when GraphQL is rate limited | missing |
| Comment, including machine hold comments (`<!-- swarm-blocked-label -->` with `Blocked by:` lines) | `gh issue comment` | missing. `needs_input` and `report_status` post only a worker's question on its own PR and issue. |
| Labels: fast-track, slow-track, blocked, human-review | `gh issue/pr edit --add-label/--remove-label` | missing |
| Native blocked-by links | `gh api -X POST repos/R/issues/N/dependencies/blocked_by -F issue_id=...` | missing |
| Dedupe and close incidents against their cause ticket | search, comment and close by hand | missing |

## PRs and merges
| Operation | How it's done now | MCP? |
|---|---|---|
| Check that the head is the reviewed sha, the Codex receipt and findings, open threads, mergeability, CI on the head | `gh pr view --json`, `gh api` for threads, checks and receipts | partly covered: `worker_status` gives head, Codex state on the head and CI checks, but only for the caller's own PR. No open threads or mergeability. |
| Merge (queue order, fast-track first) | `gh pr merge --merge --match-head-commit SHA`, REST merge endpoint as a fallback | missing. `handoff` in a Project 6 worktree reports done and the swarm merges, but MethBot has no merge tool. |
| Rerun a cancelled or failed CI run | `gh run rerun` | missing |
| Find which open PRs belong to which worktree or branch | `gh pr list --json headRefName` | partly covered: `list_worktrees` gives the branch of each worktree, but not its PR. `swarm_windows` gives the PR of each worker window. |

## Workers (tmux and Claude sessions)
| Operation | How it's done now | MCP? |
|---|---|---|
| List worker windows and what each is doing | `tmux list-windows`, `tmux capture-pane` | covered: `list_sessions`, `list_panes`, `capture_pane`, `agent_status`, `swarm_status`, `swarm_windows` |
| Send a worker an instruction | `tmux send-keys` | covered: `tell_agent`, `send_keys` |
| Park an idle worker (save the last screen and session id, close the window) and resume it with `claude --resume` | by hand / swarm scripts | partly covered: `tell_agent` resumes a parked worker before it types. There is no park tool. |
| Kill a hung window or test process | `tmux kill-window`, `kill PID` | missing, by design: `swarm-mcp` has no kill tools. |
| Launch a worker on a ticket | swarm launcher (tslaunch) and manual retries | partly covered: `start_agent` starts an agent in its own worktree, with no brief, card or PR. |

## Git and worktrees
| Operation | How it's done now | MCP? |
|---|---|---|
| List worktrees and branches, and find unmerged or unpushed work | `git worktree list`, `git log origin/main..`, `for-each-ref` | partly covered: `list_worktrees` gives path, branch, head, dirty and panes. It does not fetch and does not show unmerged or unpushed commits. |
| Remove clean worktrees and merged branches | `git worktree remove`, `git branch -d`, `gh api` to delete remote branches | partly covered: `remove_worktree` removes a clean, unused worktree and deletes the local branch if merged. It does not delete remote branches. |
| Repair a checkout (for example the detached HEAD on `~/ver/tangentswarm` that broke launches) | `git switch main && git pull --ff-only` | partly covered: `start_agent` repairs a clean detached HEAD as a side effect: it switches back to the default branch when HEAD and the local default branch are both ancestors of `origin/<default>`, then fast-forwards (`worktrees.sync_default`, #420). It refuses a dirty, diverged or other-branch checkout, and there is no repair tool that does not also start an agent. |

## Deploys, services and config
| Operation | How it's done now | MCP? |
|---|---|---|
| Check a deploy unit and its log (`deploy-tangentswarm-<sha>`) | `systemctl --user status`, `journalctl --user -u` | missing |
| Check swarm service and timer health (webhook, fill, blocked sweep, usage timer) | `systemctl --user`, journalctl | missing |
| Change swarm config (for example `SWARM_P6_LIVE_TARGET` drop-ins, environment.d) | edit files and run daemon-reload | missing |
| Check the live status page | curl swarm.tangentcode.com | partly covered: `status_page_health` checks the status page service on loopback. It does not check nginx, the login or the public site. |

## Limits and usage
| Operation | How it's done now | MCP? |
|---|---|---|
| GitHub REST and GraphQL rate limits | `gh api rate_limit` | covered: `usage_limits` |
| Agent usage cache (Claude, Codex, Muse, Gemini) | read `usage.py` output | covered: `usage_limits` |

## Summary

- Covered: 5 of 28 (reading and telling workers, board reads, limits and usage).
- Partly covered: 9 of 28.
- Missing: 14 of 28. All board writes and all ticket, deploy, service and config operations are
  missing, and so are merge and CI rerun.
- A verdict comes from the code, not from a docstring: a tool can cover an operation as a
  side effect (the repair row).
