# Cards that sit too long (tangentswarm #182)

A plain check with no AI. The code is `tangentswarm/sitting.py`. The command is
`swarm-sitting` (a dry run) and `swarm-sitting --apply` (send and remember).

## When it runs

The watchdog thread of `swarm-promoted` runs it at startup, then every hour
(`SWARM_SITTING_EVERY`, default 3600 s).

## What it checks

It reads Project 4 and Project 6. For each open issue or pull request in Needs Input,
Triage, Discuss, or Human Review, the time it entered the column is the `updatedAt` time of
its Status value. A card that is there longer than the threshold is reported.

The threshold is one config value, in `~/.config/tangentswarm/config.toml`:

```toml
[sitting]
hours = 24
```

The check also looks for an answer from Michal. An answer is a comment by Michal on the card,
or on an issue that the pull request closes, made after the card entered the column. A swarm
comment (the needs-input question, a MinBot comment, `@codex review`) and a worker status line
(`MERGE-READY`, `NEEDS-INPUT`, ...) are not answers. A card with an answer is called out
first: "the swarm missed his answer".

## The report

One combined report per run lists every new card. It goes to the stall webhook (the URL in
`~/.config/tangentswarm/stall-url`). With no URL there, it wakes swarmbot and waits for the
answer. Each report is also an events DB row of kind `sitting`.

## No repeats

The state file `sitting.json` (beside the watchdog state `watch.json`) keeps each reported
card by board, repo, number, column, and entry time. A card is reported again only when it
moves and gets stuck again. One exception: a card reported while it waited, which then gets an
answer from Michal while it still sits there, is reported once more, as a missed answer.

- A card that leaves the watched columns is forgotten.
- A board whose read fails keeps its old keys.
- The keys are marked only after a delivered POST, to either URL. A failed POST is tried
  again on the next run.

# Pull requests that sit in Auto Review (tangentswarm #200)

A plain check with no AI. The code is `tangentswarm/autosit.py`. The command is
`swarm-autosit` (a dry run) and `swarm-autosit --apply` (re-check, send and remember).
The watchdog thread of `swarm-promoted` runs it at startup, then every 30 minutes
(`SWARM_AUTOSIT_EVERY`, default 1800 s).

For each open pull request in Auto Review on Project 4 and Project 6, the stay starts at the
latest of three times: when the card entered Auto Review, the date of its last commit, and
the run that first saw its current head. A new push is movement, also a push of old commits. A stay longer than the threshold is a stall:

```toml
[sitting]
auto_review_hours = 4
```

For each stalled pull request, the check does three things:

1. It queues `swarm-advance --minbot N` (with `--repo R` off the platform repo) for the
   daemon, on every run while the pull request sits there. A pass moves the card to Ready.
   On the platform board, an open Codex thread on the head or a conflict with main sends
   the pull request back to rework.
2. It runs the same MinBot check now, so the report says why the pull request is still there.
3. It sends one combined report of the new stalls to Michal right away, through the stall
   webhook (or a swarmbot wake when there is no URL). Each report is also an events DB row
   of kind `auto-review-sitting`.

The state file `autosit.json` keeps each reported stay by board, repo, number, head and start
time. A stay is reported again only after the pull request moves or gets a new push and then
stalls again. The keys are marked only after a delivered report. The same file keeps the
head of each pull request in Auto Review and when a run first saw it.
