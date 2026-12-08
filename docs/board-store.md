# The swarm board store (tangentswarm #217, stage 2)

GitHub Projects is the board of record. It stays the board of record until a later,
explicit decision (stage 3, its own ticket). The swarm does not stop writing to GitHub, and
no part of the swarm takes its decisions from this store.

The board store is a check that runs in parallel with GitHub. It is a board (places, cards,
moves) that the panel can read. Only the swarm's events change it. Each day a check reads
the GitHub board and says one of two things:

- `board 4: the store matches the GitHub board (N open cards)`, or
- `board 4: K differences; first: tangentcode/platform#812 is in Ready on GitHub, in Auto Review in the store`.

Until the match holds day after day, GitHub is authoritative and the store is only a check.

The code is `tangentswarm/boardstore.py`. The tests are `tests/test_boardstore.py`.

## Where it lives

- The store: `~/.local/state/swarm-flow/swarm-board.sqlite` (`$SWARM_BOARD_STORE`).
- The input: the events DB, `~/.local/state/swarm-flow/events.sqlite` (tangentswarm #32).
- Each check also writes one `store-check` row (source `board-store`) to the events DB.

Tables: `places` (the Status columns of each board), `cards` (one row per project item,
keyed by its item node id), `content` (the open state, repo and number of each PR or issue,
by content node id), `moves` (append-only: each place change), `checks` (append-only: each
comparison and its result) and `meta` (the events cursor and the seed time of each board).

## What changes a card

| Event | Change |
|---|---|
| webhook `projects_v2_item` created, converted | a new card with no place |
| webhook `projects_v2_item` edited (Status field) | the card moves to the new place |
| webhook `projects_v2_item` deleted, archived / restored | the card leaves / comes back |
| webhook `pull_request`, `issues` closed / reopened | the card is closed / open |
| swarm `move` rows (`board.move_card`, hr-gate) | the card moves (a `board.move_card` row makes a card the store does not have yet; an hr-gate row names no board, so its webhook brings the card) |

Rules:

- Each field has its own stamp (`place_at`, `state_at`, `gone_at`). A change older than the
  stamp is ignored: an out-of-order or late delivery never undoes a newer change.
- A delivery that GitHub sent twice (reason `duplicate`) is not read. A repeated move to the
  same place writes no `moves` row.
- An event for a card the store does not have yet is never dropped. A delete or archive
  makes a tombstone (gone, with its stamp). A close or reopen is kept by content node id
  (the `content` table) and a card that arrives later takes it.
- A failed swarm move (a row with an error) changes nothing.
- Cards are keyed by item node id. Open and closed states are matched by content node id,
  never by number, so `tangentswarm#5` and `methodology#5` never collide.
- The cursor and the cards change in one write transaction. Two runs never fold one row twice.

## Commands

```
swarm-board-store update                 # fold the new events (no GitHub read)
swarm-board-store seed  [--board 4,6]    # start a board from one GitHub read (once)
swarm-board-store check [--board 4,6]    # the daily check; exit 1 when a board differs
swarm-board-store show  [--board 4] [--json]   # the board as the store has it
swarm-board-store status                 # the last check of each board
```

`check` refuses a board that was never seeded (exit 2). The seed reads every item of the
board (closed ones too) and is the start state; after it, only events change the store. The
seed writes a field only when the store holds it with a stamp older than the start of the
read, so a change that another `update` or `check` folded while the read ran is kept. A card
that GitHub does not have at all becomes a tombstone, unless an event put it on the board at
or after the start of the read (an event that makes a card stamps when it joined the board). The check never copies GitHub's places
into the store: a difference stays until someone reseeds, so the record of each check is honest.

A card that changed within `SKEW` seconds (default 10, `$SWARM_BOARD_STORE_SKEW`) of the
start of the GitHub read is not counted as a difference: the read may have seen either side.
The check lists such cards as `during`.

The daily timer is `deploy/swarm-board-store-check.service` and `.timer` (06:30 ET). It is
not installed by this change.
