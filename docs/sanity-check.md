# The sanity check (tangentswarm #43)

The sanity check is a deterministic check, with no LLM. It looks at the swarm boards and
at the live Claude processes. It reports each place where they break a rule. The code is
`tangentswarm/sanity.py`. The command is `swarm-sanity`.

## When it runs

The watchdog thread of `swarm-promoted` runs it (Michal, issue #43: "check on board-change
events, at server startup, and once an hour as a backstop. No 5-minute polling."):

- At startup: the first watchdog pass.
- On a board change:
  - The webhook gets a `projects_v2_item` event and touches the poke file
    (`~/.local/state/swarm-flow/sanity-poke`).
  - Or the Status or draft flag of a card in the shared Project 4 snapshot changes. The
    watchdog reads that snapshot each minute anyway, so this is not a new GitHub read.
- Once an hour (`SANITY_EVERY`, default 3600 s), as a backstop.
- When the grace of a pending finding ends, or when a capped incident ticket can be tried
  again (`SANITY_RETRY`, default 600 s; after a rate limit, at its reset).

## What it checks

Project 4 is read from the shared board snapshot. It has the open pull requests and the
open issues, so every rule runs there. The other boards (Project 6) are read with
`boards.open_prs`. That read has open pull requests only, so the issue rules and the
Active rules do not run there.

| Rule id | Finding | Rule in workflow.md |
|---|---|---|
| `no-status` | An open card has an empty Status | Each card must have a Status. Never leave the Status empty |
| `unknown-column` | A column that the Board columns table does not name. One finding for each column | The Board columns table |
| `pr-in-issue-column` | An open pull request is in Inbox, Discuss, Triage, Backlog, or Active | Issues and pull requests use different columns |
| `issue-in-pr-column` | An open issue is in In Progress, Auto Review, Ready, Merging, Human Review, Done, or Blocked. An issue with the `blocked` label may wait in Blocked (tangentswarm #432). An open issue may stay in Canceled (tangentswarm #753) | An issue never goes in a pull-request column. Done holds closed issues |
| `issue-in-needs-input` | An open issue is in Needs Input. The finding says where it goes: with no open pull request, Triage or Discuss; with one, the pull request goes in Needs Input and the issue in Active | #82: "an issue in Needs Input with no PR belongs in Triage (simple question for him) or Discuss; when the issue has a PR, the PR is what goes in Needs Input" |
| `issue-not-active` | An issue (not `work2`, and not with the `blocked` label: tangentswarm #607) in Inbox, Discuss, Triage, or Backlog has an open pull request in a flow column. A held issue starts no worker; its pull request follows the hold to Blocked (`swarm-blocked` sweep), and `flow-pr-active-count` does not name that pull request | #82: "An issue should move to Active as soon as its PR is created" |
| `open-pr-in-done` | An open pull request is in Done | Done holds pull requests that are merged to main |
| `open-pr-in-canceled` | An open pull request is in Canceled | Canceled holds closed pull requests |
| `not-draft` | A pull request in In Progress, Needs Input, or Blocked is not a draft. The idle sweep fixes it (tangentswarm #266): a draft, or Auto Review when the work is done | These columns hold draft pull requests |
| `draft` | A pull request in Auto Review, Ready, Merging, or Human Review is a draft | Auto Review holds pull requests that are marked ready |
| `no-live-claude` | A pull request in In Progress has no live Claude in a worktree on its head branch (same repo name; the owner is not compared, so a moved repo or a stale origin still counts; a worktree in a rebase counts on the branch it rebases; a Claude parked in `~/var/claude-parked.tsv` counts as live while its worktree is still on that branch). Never on a board with `flow = "manager"` (tangentswarm #220): its bot runs its own workers. Not for a pull request that the check saw in Needs Input in the last `SANITY_NI_GRACE` seconds (default 3600; tangentswarm #286): its resume can take a while. The check keeps these times in `sanity.json` (key `needs_input`, by repo and number). Not for a platform pull request while the start hold `~/.config/tangentswarm/platform-start.hold` (or `$SWARM_START_HOLD`) exists: the hold keeps its Claude from starting. Not for a pull request that has the `cloud` label, or that closes an issue (in any repo) with the `cloud` label (tangentswarm #1046): its worker runs in a cloud and has no Claude, worktree or parked session on this host. Do not start a local worker for it | In Progress: a worker works on each one now |
| `active-work2` | An Active issue has the `work2` label | Active holds issues without `work2` |
| `active-pr-count` | An Active issue does not have exactly one open pull request in a flow column, in Deferred, or in Blocked with the `blocked` label that closes it. A pull request that waits in Blocked with the `blocked` label counts as the pull request of its issue (tangentswarm #478). A pull request in Blocked without the label does not count. The `swarm-blocked` sweep gives it the label when a blocker is open, or else returns it to In Progress, before the grace ends (tangentswarm #847) | Exactly one open linked pull request in a flow column |
| `flow-pr-active-count` | A pull request in a flow column does not belong to exactly one Active issue (no closing link, or zero or two of its non-`work2` issues in Active). A pull request that closes only `work2` issues is correct. A pull request with two or more Active issues is correct when they are linked as parent and child, or when the human or the board owner bot approved the combined scope on the pull request (tangentswarm #988, `tangentswarm.combined`). A Dependabot pull request with no closing link is correct too (tangentswarm #576): it needs no issue. An issue in Deferred owns its pull request. When an issue card of the pull request is in a wrong column, the finding is on that issue card, not here. swarm-tick and swarm-webhook fix it (tangentswarm #264, `tangentswarm.oneactive`): two Active issues send the pull request to Needs Input; a closed issue that was refiled is replaced by its new issue (when another open pull request closes the new issue already, the pull request goes to Needs Input with a comment that says why, tangentswarm #884); a closed issue that was not refiled is reopened and moved to Active; an open issue with no card is added to the board; with no closing link, the issue is taken from the launch record, a `Refs #N` line, the title or the branch name (a closed one is reopened), and when none is named an issue is filed from the title and linked (tangentswarm #407); in the other cases, only when no issue can be found or taken does the pull request go to Needs Input | A pull request in a flow column belongs to exactly one Active issue |
| `duplicate-claudes` | Two or more live Claudes run in one git worktree | One Claude per worktree |
| `exit-menu` | A Claude in the agents tmux session sits on its /exit menu "Background work is running" (tangentswarm #366). One finding for each pane. It is blocked, not idle: no relay reaches it. The park step answers the menu when the Claude runs only watchers (docs/parking.md). When tmux cannot be read, the findings are kept, as for a board that is not read | Nothing of a worker runs after its report (tangentswarm #307) |
| `unit-source` | A swarm user unit that tangentswarm owns (`swarm*.service`, enabled or active; a unit of another tool only warns, tangentswarm #227), or its running process, does not import tangentswarm from `~/ver/tangentswarm.flow-live`. One finding for each unit. When `systemctl --user` cannot be read, the unit findings are kept, as for a board that is not read | Every swarm service runs from flow-live (methodology #84; `swarm-unit-check`) |
| `test-slot` | A test-slot lease that is held longer than its max (`TEST_SLOT_MAX_SECONDS`, recorded in the lease), or held by a job whose owner tmux pane is gone (tangentswarm #405). One finding for each lease. A lease file whose slot no process holds is not a finding. When the leases or the tmux panes cannot be read, the findings are kept, as for a board that is not read | A test-slot job ends when its command ends, and no lease outlives its max or its worker (tangentswarm #405) |
| `blocked-pr-issue` | An open pull request has the `blocked` label, but no issue that it closes has the label, or it closes no issue (tangentswarm #590). One finding for each pull request. Nothing can clear such a hold: the lift follows the "Blocked by" links of the issue. The check reads every open `blocked` item of the swarm repos with one search. When that read fails, the findings are kept, as for a board that is not read | A pull request may have the `blocked` label only when the issue it closes has it |
| `blocked-no-link` | An open issue has the `blocked` label, but no open GitHub "Blocked by" link to another issue (tangentswarm #590). One finding for each issue. An issue whose links or comments cannot be read in this pass is not a finding. An issue that waits on an open pull request is not a finding when no link can name that pull request (tangentswarm #1047): its latest hold comment has a line that starts with `Blocked by #9` (or `owner/repo#9`, or the URL), or a `Blocked by: owner/repo#9` line names a pull request that closes no open issue. It is a finding again when that pull request is approved, merged, or closed and the label is still on. An issue that waits for a condition that is not a GitHub issue or pull request (for example a network policy) is not a finding when its latest comment with a `Blocked by:` line names that condition (tangentswarm #1048). The line must have no `#N` and no issue or pull request URL. The comment does not count after the hold is lifted or the label is removed: a new label needs a new comment | An issue may have the `blocked` label only when it has an open "Blocked by" link, when its comment names an open pull request that no link can name, or when its comment names a condition outside GitHub |

The flow columns are In Progress, Auto Review, Needs Input, Ready, Merging, and Human
Review.

Deferred (#82, #1012) is a valid column on every board. It is a hold column for work that
the team put off on purpose. A card in Deferred never causes a finding. A pull
request in Deferred still counts as the pull request of its issue. Example: platform #471
in Active with pull request #486 in Deferred is not an `active-pr-count` finding.

Live Claudes come from `/proc`: our processes that `registry.classify_process` calls
`claude`, and that are not zombies. A Claude that another Claude started (a descendant) is
part of that Claude. The worktree of a Claude is the nearest directory above its working
directory that has a `.git`. The repo and branch come from the `.git` files (the `origin`
URL and `HEAD`), with no git process.

These do not cause a finding:

- An Active issue with no pull request while its launch is in flight (the watchdog's
  `launching_issues`: launching, unstarted, or named in the last 10 minutes).
- An In Progress pull request whose Claude is starting now (an `unstarted` record).
- An In Progress pull request that waits for a Claude (#101): a conflicting pull request
  goes to In Progress at once, and its feedback waits in the revive queue (`queued`) or in
  an `unstarted` record until a worker slot or memory frees.
- A finding that goes away before its grace ends.

The snapshot has open items only. So the check does not see closed issues in Triage or
Backlog, or merged pull requests outside Done. The watchdog sweep handles Done.

Not checked yet: "assigned to the swarm" for Active issues (the card is on Project 4), the
Ready rules about the Codex review and the MinBot check, and the Merging rules.
Add a rule to `sanity.check`, its row here, and a test.

## What it does with a finding

1. A new finding waits `SANITY_GRACE` (default 600 s). A card move and its draft change,
   or a Claude start, are not one atomic step.
2. One report per pass (#82). If a pass has six new findings, it opens one incident
   ticket that lists all six, on the methodology board, Project 6 (`alerts.incident`: at
   most `SWARM_INCIDENTS_PER_HOUR` an hour). A capped or failed ticket is tried again on
   the next pass (#333):
   - The retry uses the same ticket key. If the issue was already opened, the retry adds
     that issue to the board and opens no second issue. New findings wait for the next pass.
   - The board add is `addProjectV2ItemById` by node id, with no owner lookup.
   - A GitHub rate limit (also gh's `unknown owner type`, a hidden limit on the owner
     lookup) stops every incident gh call until the GraphQL reset
     (`~/.local/state/swarm-flow/incident-backoff`; `SWARM_INCIDENT_BACKOFF`, default 900 s,
     when the reset is not known). The next pass runs after the reset.
3. Then the pass wakes swarmbot once (`alerts.alert`), with one message that lists all the
   new findings and names the ticket.
4. Each finding is reported once (#82). The state in
   `~/.local/state/swarm-flow/sanity.json` is keyed per finding (rule, board, and item).
   A later pass reports only the findings that are new. When a finding goes away, it is
   removed. If it comes back later, it is new again and is reported again.
5. A finding that was already told or filed is not removed at once when it goes away
   (tangentswarm #399). A short or failed board read can drop every finding for one pass.
   The record stays `SANITY_FORGET` seconds (default 21600, 6 h), marked `gone`. If the
   finding comes back in that time, it keeps its first-seen time and its ticket, and it is
   not reported again. After that time it is removed ("resolved"). A finding that was not
   reported yet (still in its grace) is removed at once, as before.

If the read of a board fails (a GitHub limit), the other checks still run. The stored
findings of that board stay as they are (they are not resolved and filed again), and the
check runs again after `SANITY_RETRY`. A pass that fails as a whole also runs again after
`SANITY_RETRY`.

A dry run (`swarm-sanity`, or a dry watchdog) prints what it would do. It does not write
the state, wake swarmbot, or file a ticket.
