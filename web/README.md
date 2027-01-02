# web/

Web pages of the swarm. Today web/ holds the swarm status page. Michal wants web/ to grow beyond it.
`web/js/` holds the modules of the Petri-net swarm page, which the root `vite.config.mjs`
builds. That page is separate and is not described here.

Stack: TypeScript and Vite, with no framework. Where the UI needs a component, it is a plain
web component (`customElements`), for example `src/server-clock.ts`. The Node server is TypeScript too.
esbuild bundles it to `dist-server/server.mjs`, because Node 20 does not run `.mts` files.

## Status page

The status page shows the swarm's tmux windows, parked workers, account limits (as small bars
at the top) and the project boards. It never sends keys. It has two
writes: the order and the Cancel of the Merge Queue modal (below, tangentswarm #781), and the
reply to a Needs Input question (below, tangentswarm #832), which posts a GitHub comment and can
move an issue card.

- `server/server.mts` is the Node 20 API. It listens on `127.0.0.1:8781`. It also serves the
  login of the site (`/site-login`, `/site-logout` and `/site-auth/gate`, see "Login" below);
  those, the two Merge Queue writes and the Needs Input reply (below) are the only paths that take
  a `POST`. Under
  `/status/api/` it serves `GET`/`HEAD`:
  - `windows`, `limits`, `uptime`, `health`
  - `pane?id=%NNN`
  - `parked-screen?key=...`
  - `transcript?...`
  - `boards[?board=N|owner/N|all]`
  - `events` (the events panel, below)
  - `merged` (the merged-PRs chart, below) and `merged/history` (the list of the merged PRs, below)
  - `merge-queue` (the Merge Queue modal, below)
  - `why?refs=owner/repo#n,...` (why a Table row waits, below)
- The top of the page has three rows (tangentswarm #962, `src/shell.ts`), the same in every view:
  - The app bar: the title, the account limits, the server time and Log out at the far right.
  - The header, on one row: the display dropdown (`src/view-menu.ts`: Table, Boards or Windows), the
    Events toggle, the Merge Queue button and its status, the search box (Table view only), the
    load, the RAM and disk bars, and the two CI buttons. With no hash in the URL the page opens on Windows; each view has its own hash
    (`#table`, `#boards`, `#windows`). On a phone the header wraps.
  - The status line: the held launches at the left; the active workers and, in the
    Table view, the number of shown tickets at the right.
- The load is one number (the 1-minute load average) and a sparkline of the past hour next to it
  (tangentswarm #854, `src/server-load.ts`, `src/load-spark.ts`). The dashed
  line is the load that holds worker starts: `SWARM_P6_LOAD_PER_CPU` (default 1.5) per CPU.
  The number is red at or over it. The tooltip gives the range of the hour and the limit.
  `server/load-history.mts` takes one sample a minute, also with no page open, and keeps one
  hour. The samples are in `load-history.json` in the state directory (`[web] load_history`,
  `STATUS_LOAD_HISTORY`), so a restart keeps them.
- The RAM and disk bars are after the load (tangentswarm #1044, `src/host-bars.ts`). Each bar fills
  from the bottom. It is green under 60%, gold from 60%, orange from 75% and red above 90%
  (`LEVELS` in `src/host-bars.ts`). Hover or tap a bar for the exact numbers and a sparkline of the
  past 6 hours, on a scale of 0 to 100% with a dashed line at the red limit.
  - RAM used is `MemTotal - MemAvailable` of `/proc/meminfo`. Disk is the filesystem of the home
    directory; its share is used / (used + free), as `df` shows it.
  - `server/host-history.mts` reads them and takes one sample a minute, also with no page open. The
    samples of 6 hours are in `host-history.json` in the state directory (`[web] host_history`,
    `STATUS_HOST_HISTORY`), so a restart keeps them. They are `host` and `host_history` of
    `/status/api/uptime`.
- `/status/api/ws` is a WebSocket. While the page is open, the server pushes these, each only
  when it changed:
  - windows
  - limits
  - uptime
  - the open pane's screen
  - the boards, only while the Boards or Table view is open, and at once after a board change
    (below)
  - the events, only while the events panel is open
  - version: the sha of the served build (below)
  
  One long-running `dump_status.py --serve` process reads the tmux windows (tangentswarm #966,
  `server/snapshotter.mts`). It makes a snapshot only when the server asks for one, so with no
  viewer no pane is captured, and it stops after 60 s with no read. It captures only the panes
  that can have changed (`tmux_status.ScreenCache`). It starts itself again when the Python code
  or the config file changed.

  If the socket drops, the page falls back to polling the HTTP endpoints and reconnects with
  a growing delay. The protocol is described at the top of `server/ws.mts`.
- The page reloads itself when a new build is served (tangentswarm #528,
  `src/build-watch.ts`, `server/version.mts`).
  - The deploy writes the served sha to `version.json` in the web root and to
    `<meta name="swarm-web-sha">` in `index.html`. The server reads `version.json` every 5 s
    and pushes its sha as the `version` topic.
  - The page also reads `version.json` itself when the socket opens, when it drops, and
    every 60 s while it polls.
  - A sha that is not the sha of the page starts one reload.
  - The page shows the same things after the reload. The Boards view, the swimlane toggle and
    the events dock are in the URL and in `localStorage`, and so is the Auto-scroll choice of
    the events panel. The rest is only in memory, so the
    page saves it to `sessionStorage` right before the reload and restores it one time
    (`src/page-state.ts`): the picked board, the open pane, parked screen or transcript,
    "Claude windows only", the opened and closed board columns, and the "Show bot noise"
    toggle and the height of the events panel. Scroll positions are not kept.
  - Before the reload, the page writes the sha to `sessionStorage`. If the reload gives the
    old page again (a cached `index.html`), the page does not reload a second time for that sha.
  - The web root is `$STATUS_WEB_ROOT`, else `$SWARM_WEB_ROOT`, else `web_root` in `[web]`,
    else the default root of the deploy (`webdeploy.DEFAULT_ROOT`). With no `version.json`
    there, nothing reloads.
- The Boards view (tangentswarm #512) shows every open project of the owners of the swarm's
  boards, not only the boards in `config.toml`. `server/board-list.mts` reads the project list
  of each owner from GitHub (one query per owner, kept for the board cache time), so a new
  project shows up with no code change. When that read fails, the last list stays; with no
  list, the page shows the configured boards.
  - Each board has a short label on the grid (`mn`, `meth`, `imp`, `tcode`, `bex`). The full
    name is the tooltip. The labels are `[web] board_labels`
    in the config, keyed `"owner/number"`. A board with no label shows a slug of its GitHub title.
  - A board that the swarm does not run is marked "read-only". The whole page is read-only.
  - The board tabs (tangentswarm #637, `src/board-pick.ts`). A plain click shows only that
    board, or All boards. A Ctrl-click (Cmd-click on macOS) adds the board to the selection
    or removes it. Any set of boards can be on, also none (an empty view). The lit tabs show
    the selection; when every board is on, only All boards is lit. Ctrl-click on All boards
    turns every board on, or off when all are on. The Boards and Table views share the
    selection. The URL keeps it (`?boards=owner/number,...`; no parameter is all boards,
    `?boards=` is none), so a reload keeps it.
  - "All boards", and a selection of more than one board, has a Swimlanes toggle (`src/board-lanes.ts`). On: each board is one lane
    across shared status columns. Off: all cards share one set of columns, and each card
    shows the label of its board. The browser keeps the toggle state (`localStorage`).
  - The Boards and Table views show the columns in the order of the PR lifecycle (`columnOrder` in
    `src/board-lanes.ts`, tangentswarm #892): Human Review, Pre-Merge, Merge Queue, Merging, Ready,
    Done. The order of the GitHub Status options does not matter for Pre-Merge, Merge Queue and
    Ready. The other columns keep the order of the board. On a board with no Merging and no queue
    column, Ready also keeps its place.
  - The dark gray background of each column leans a little toward the color of its cards
    (tangentswarm #999), in the Boards and Table views: the tone of `src/status-tone.ts`, mixed in
    at `--tint-pct` of `src/style.css`. The stripes of the Table stay. A column with gray cards
    (Backlog, Inbox, Done) stays gray.
- Live board changes (tangentswarm #642, `server/board-events.mts`, `server/board_events.py`).
  The board cache does not wait for its TTL to show a change:
  - `board_events.py` follows the swarm events DB, the same DB as the events list. It runs
    while a page reads the boards, and stops 5 minutes after the last read.
  - A swarm card move (a `move` row) sets the column of the cached card at once, with no
    GitHub call. A `projects_v2_item` webhook that changes Status does the same. The order of
    a change is its source time (the item's `updated_at`, or the time of the move row), not
    when it came: an older change than the card has changes nothing, and when its column
    differs the server reads the item. A newer move to the column that the card already has
    still counts: an item read asked for before it, of an older item time, does not undo it. A card removed after an item read was asked for
    stays removed when that read comes back.
  - Other webhooks ask for the changed items only: a new or restored project item, and an
    issue or PR that was closed, reopened, edited, labeled or made a draft. The server reads
    them with one GraphQL `nodes(ids:)` query per batch (about 1 point), 1.5 s after the last
    ask (at most 5 s), at least 4 s apart, and at most 600 points an hour. It never reads a
    whole board for an event. A deleted or archived item leaves its board.
  - After each change the server pushes the boards over the WebSocket at once.
  - A boards read over HTTP (also a reload) waits for the events that came in, at most 8 s, so
    it shows the newest cache. The WebSocket push does not wait: each change pushes again. The server saves its place in the events DB with the board cache. After
    a restart it applies the events of the time it did not run. When it cannot (no place, or
    more than 20000 rows), it reads every board again, and the next boards read waits for it.
  - The TTL read (`STATUS_BOARDS_TTL_MS`, 6 h) stays as the fallback for missed events. A
    failed item read makes its board old, so the next boards read refreshes it.
  - The board reads use the GraphQL quota of the `gh` login, which other tools share, so they
    are few (tangentswarm #901). The service cannot use the minbot App: `minbot` needs sudo,
    and the unit sets `NoNewPrivileges`.
    - The board of the swarm's snapshot (`boardcache.PATH`, Project 4) is not read on the TTL
      while the last sync of the snapshot is less than 2 h old
      (`STATUS_BOARD_SNAPSHOT_MAX_AGE_MS`, `server/board-local.mts`). The first read, a lost
      event and the Reload button still read it.
    - After a failed read, a board is not read again by itself for 15 min
      (`STATUS_BOARDS_RETRY_MS`), or until the rate-limit reset when that is later. The old
      cards and the error show in that time.
    - The Reload button (`?refresh=1`) reads the boards from GitHub in the background, each at
      most once in 5 min (`STATUS_BOARDS_REFRESH_GAP_MS`), and not during a rate-limit pause.
      The new cards come with the WebSocket push.
  - A card that the last push moved or added flashes for a short time: the card slides in
    on the Boards view, and its square or diamond glows on the Table view (`src/move-cue.ts`).
    The tooltip says the move ("moved Backlog -> Active").
  - Settings: `STATUS_BOARD_EVENTS_DEBOUNCE_MS`, `STATUS_BOARD_EVENTS_GAP_MS`,
    `STATUS_BOARD_ITEMS_BUDGET` (points an hour) and `STATUS_BOARD_EVENTS_IDLE_MS`.
- The worker badge of a board card (tangentswarm #547, `server/worker-index.mts`,
  `src/worker-badge.ts`) says `working`, `idle` or `live` only while Claude runs in the
  window of the card. A window that runs a plain shell or another program is never live: the
  badge says `parked` when a parked session is recorded for the card. With no parked session,
  the badge says `parked (found)` when the worktree of the window has a Claude transcript
  (tangentswarm #592): `claude --resume` works there, and the tooltip gives the session id
  (the newest `*.jsonl` of the worktree under `[web] claude_projects`). The badge says `dead`
  only when there is no Claude, no parked session and no transcript.
- The Table view (tangentswarm #629, `src/table-view.ts`, URL `#table`) shows the board data
  of the Boards view as a table, with the same board tabs, All boards button, Swimlanes toggle
  and Reload button. It uses the same data and the same WebSocket push as the Boards view.
  - One row per open issue. Canceled items and PRs closed without a merge are left out. Done,
    closed and merged items are left out too, except the ones closed or merged in the Done
    window (the "Done in last" menu, 7 days by default; tangentswarm #631). Those show in a
    Done column at the right end. The time is the close or merge time, else the last move of
    the card.
  - On the left of each row is a matrix of narrow columns, one per board column, with the
    labels at an angle. The background of a label is a band with the same angle (#962). The columns are the shared columns of the loaded boards
    (`board-lanes.ts`), for every pick (#1070, see "The layout" below). A column that
    the board of a row does not have is hatched on that row.
  - The issue has a square in its column. Each PR that closes the issue has a
    diamond in the PR's own column (a hollow diamond for a draft). The link comes from the
    `closes` list of a PR card (`closingIssuesReferences`, `server/card-closes.mts`), by
    `owner/repo#n`, on any loaded board. The issue side links too (#631): each issue card has
    the open PRs that close it (`closedByPullRequestsReferences`, the `closedBy` list). A PR
    of that list that is on no loaded board is a dashed diamond in the issue's own column.
    A PR that closes no shown issue has its own row. It says "no linked issue" when it closes
    no issue, and "issue not shown" when its issues are not in the table.
  - A ticket of a tracking-only board has a triangle in place of the square (tangentswarm #1017):
    it never gets a PR. A ticket with the `swarm` label there has the square. The board's
    `card_icon` in config.toml can pick another shape (`square`, `triangle` or `play`).
  - The color of a square or diamond comes from its column (tangentswarm #782, #843): gold for
    Triage, Discuss, Needs Input and Human Review. The legend lists every color.
  - Right of the matrix are the ID, the hourglass, the stopwatch and the worker icon, each in a
    column of its own with a fixed width and a sort head (tangentswarm #962, #1070), then the title.
  - The ID (tangentswarm #638) names each row by the short tag of its board and its
    number, for example `meth-634`, `imp-2` or `mn-913`. The tooltip names the board and the
    repository. The row has no issue or PR badge; the "N PRs" count is at the end.
    A repo can have its own prefix (tangentswarm #770): `tangentcode/minbot` rows are `mb-5`,
    `mb-8`, while the other repos of Project 6 keep `meth-`. The prefixes are `[web] repo_prefixes`
    in the config, keyed `"owner/repo"`. The sort, the search and the
    row popover use the same ID. The board label on the Boards grid does not change.
  - The stopwatch (tangentswarm #664) is after the ID and the hourglass. It shows the time
    since the last real touch of the issue or of a linked PR, at most 3 characters (`<1m`,
    `12m`, `5h`, `3d`), in a flow heat color: green up to 5m, yellow up to 30m, orange under
    2h, red from 2h. A done row shows a muted check mark, and a row with no known touch shows
    `-`. The touch times come from `/status/api/touched` (`server/issue_events.py touched`,
    the events DB of the last 14 days, cached 30 s, no GitHub call). A column move counts: a
    swarm move, or a move by hand: the `issues/status_changed` webhook with a status change,
    or the `projects_v2_item/edited` webhook of the Status field. That one has no repo and no
    number, so it is keyed by `item:<node id>`; each row knows the item ids of its card and its
    linked PR cards. The card times of
    the board do not count: they are the item's `updatedAt`, which any field edit changes. All
    rows of a delivery are read together, so a failure row with no repo still marks it failed. Noise does not reset the clock: skipped events (log-only, a `skip`
    decision, a cascade pass that did nothing), redeliveries, bad signatures, failed actions
    and bot progress (check runs, workflow runs, statuses). An event row is given to an issue
    or PR only by its repo and its number; a row with no repo counts for none. The page reads
    the times again every 30 s and updates the age cells in place. The reader keeps its map
    in `<events DB>.touched.sqlite` and reads only the new rows (#965). That file is a cache: it
    can be deleted at any time, and the next read builds it again.
  - The hourglass (tangentswarm #812) is directly left of the stopwatch. It shows the
    age of the ticket: the time since its card was created (`created`, the GitHub
    `createdAt`), in the same format and heat colors as the stopwatch. A done row shows a
    muted check mark, and a row with no known creation time shows `-`. The tooltip gives the
    age and the creation time. A click on its head sorts by Created (newest first), and a
    second click reverses the order. The cells update in place with the stopwatch cells.
  - Both ages show `old` from 99 days (#932). The tooltip still gives the real number of
    days. The sorts use the real times, not the text, so two `old` rows sort by their true age.
  - A click on a stopwatch cell opens the event history of the row: the events of the issue
    and its linked PRs (and the Status moves of their board items), newest first, from
    `/status/api/issue-events?refs=owner/repo#n,item:<node id>,...`
    (`server/issue_events.py history`, at most 300 events). The events that do not reset the
    clock are muted. Escape, the close button or a click outside closes it.
  - The history also lists two kinds of rows with no repo (#675). A swarm row with a number
    but no repo (cascade MinBot checks, `gh` and `minbot` commands, the launcher, slots, the
    stop hook) goes to `owner/repo#n` when its notes name that repo (`-R`, `--repo`,
    `owner/repo#n`), or else when the number has rows of only one repo in the last 14 days.
    The same number in two repos: the row goes nowhere. The Merging place lines of the global
    cascade rows (`place: #N tests started ...`) go to each PR of the place repo that they name;
    a run of `tests still running` shows once. These rows never reset the stopwatch.
  - At the top of the history is a stacked bar of where the time went (#675,
    `src/hist-timeline.ts`): from the first event to the merge or Done, or to now for an open
    item, in seven phases, in the colors of the board (#845): Active dev (green), Review, Tests and CI
    (the purple of Merging), Waiting on input (gold: Needs Input, Human Review, Triage, Discuss),
    Blocked (red) and Waiting on anything else (gray). `issue_events.py` gives each event a phase signal (`phase`): a worker start
    (the `worker-start` row of any launcher, or a launch row) or resume is dev, a Codex round is review, the place tests are tests, tests green to the gate
    is CI, and Codex results, a held resume, Ready and the waiting columns are waiting. A card in an input column or in Blocked stays gold or red until a column move (`moved` on the event): ready for review, a test run, a Codex result, a stop, a held resume or a closed PR moves no card. Column
    moves are the fallback, by the swarm or by hand (the Status edit of the board item); an event with no signal is a tick only. Clock labels (in the display time zone) are above
    the bar, a tick and a dot mark each event, a block's tooltip gives its phase, times,
    duration, reason and event count, and the legend gives each phase's total and percent.
    A click on a block or a legend pill limits the list to that span or phase, and a filter line
    says what it shows. A second click, "All phases", "clear filter" or Escape (before Escape
    closes the popup) clears it. Each event line has a square in the color of its phase.
  - Sort (#631): the "Sort by" menu on the top line of the toolbar. Created (newest first) is
    the default, a fixed order, so a row does not jump on an update. Furthest along puts the
    rightmost mark first (a tie: the most recently moved). Recently moved or updated uses the
    item and content times of the row card and its linked PRs. ID is a natural sort: by board
    tag, then by number as a number, so `imp-2` comes before `imp-10`. A click on the ID head
    sorts by it, and a second click reverses the order. A stored Number or Board sort reads as
    ID. The worker icon head (a green dot) and the stopwatch head sort too (#717), and a second
    click reverses them. Worker state uses the order of the Windows view: working, usage limit,
    idle, blocked or needs input, parked, no Claude, no worker yet, not loaded; a tie goes by
    ID. The stopwatch puts the shortest time since the last real touch first, and a second
    click puts the longest first. Rows with no icon or no known touch, and done rows, are last
    in both directions. A new windows snapshot or new touch times draw the table again only
    when they change the order. Swimlanes on: one group per
    board, each sorted on its own.
  - A click on a column label hides the rows whose marks are all in that column, and a second
    click shows them. A hidden column has a struck-out label, and a line under the rows says
    how many are hidden. Deferred and Discuss are hidden by default.
  - A Ctrl-click or Cmd-click on a column label (a long press on a phone) puts the column in
    focus: only the rows with a mark in it show (tangentswarm #666). The same on more labels adds
    their columns, and the table shows the union (tangentswarm #882). The same on a label in
    focus takes it out. Escape or the "End focus" button clears all of them. The rows that the
    filters normally hide show dimmed. The column focus is not stored.
  - The layout is the same for every board (tangentswarm #1070). The grid has the shared columns
    of all loaded boards, also when one board is picked; a column that a picked board lacks has a
    muted label and hatched cells. The column widths are fixed, and the title goes to the right
    edge. So a click on another board tab moves no head, button or menu.
  - The head always shows: the column labels, the ID, hourglass, stopwatch and worker heads,
    Ticket and the toolbar. On an empty board, or when a search finds nothing, the message is a
    row under the head. The error of a board that could not be read is a row there too.
  - The toolbar starts at the left edge of the hourglass column. Top line: the Done and Sort by
    menus, then the icons. Then the board tabs, then the label pills. The space above ID is for
    the slanted column labels. The pill box is two lines high for any number of labels, and more
    lines scroll in it. With one board picked, the Swimlanes icon is not visible, but its place stays.
  - A column with no item on any loaded board is left out by default (tangentswarm #665, #1070).
    The pick and the search do not count. The columns of a loaded board that has no row at all
    always show, so an empty board has its full head. The "Show empty columns" toggle, next to
    Swimlanes and shown only in the Table view, shows all columns.
    "Show interactive windows", "Show empty columns" and Swimlanes are small icons (#962); the
    tooltip of each says what it does.
  - Interactive windows have no row by default (tangentswarm #919). The "Show interactive
    windows" toggle, next to "Show empty columns", shows them as rows (see "Interactive
    sessions" below).
  - Labels (tangentswarm #871): a row shows every GitHub label of its issue and of the PRs on
    the row. The cards of the Boards view show every label too, and a Petri net chip lists them
    in its tooltip. There is no allowlist. `fast-track`, `human-review`, `slow-track` and
    `blocked` have their own color; any other label is a plain pill (`web/src/label-pill.ts`).
    `fast-track` is green, `human-review` gold, `slow-track` a very light cyan and `blocked` red
    (tangentswarm #993). On the grid of the Boards view, a `slow-track` card in Backlog has a
    light cyan tint, so it reads as frozen.
  - Label filter (tangentswarm #719): the head above Ticket has one pill for each label of the
    rows of the picked boards, under the board tabs. A click on a pill hides the rows with that
    label (also when they have other labels), and a second click shows them. A hidden label is
    a hollow outline. A Ctrl-click or Cmd-click (a long press on a phone) puts the label in focus: only
    its rows show, and the other pills are outlines. A row with no label always shows, except
    during a focus. A Ctrl-click on the pill in focus, or a plain click on any pill, ends the focus.
    A search finds the rows that the label filter hides, dimmed.
  - The sort, the hidden columns, the Done window, "Show empty columns", "Show interactive
    windows" and the label filter (hidden labels and the label focus) are kept in localStorage (`swarm-status:table-view`). The sticky head is opaque, so no square shows through it.
  - A click on a row opens a small popover (tangentswarm #638). It lists the issue and each of
    its PRs, with the column, the draft state, the ID and the title, each a link to GitHub. A
    second click on the row, Escape, or a click outside closes it. A click on the ID opens the
    ticket at once. The table fits the page width: the title wraps.
  - Why a card waits (tangentswarm #788, `src/why-cache.ts`, `server/why.mts`,
    `server/why_card.py`). When the card of a row, or one of its PRs, is in Needs Input or
    Blocked, its popover also shows why, under the list:
    - Needs Input: the newest swarm question (`<!-- swarm-needs-input -->`) on those cards or
      on the row's issue, the text under "The question:", when it was asked and a link to the
      comment. "answered since" when a later comment that the swarm did not post came in.
    - Blocked: the open GitHub "Blocked by" links of those cards and of the row's issue, each a
      link with its title. With none: the newest `Blocked by: owner/repo#N` hold that no lift
      on the same card followed, with its reason. With none: a worker blocker report, else
      "no blocker recorded".
    - The page reads it from `/status/api/why?refs=owner/repo#n,...` when the popover opens,
      and, one row at a time, for the other waiting rows of the table. The server reads GitHub
      REST only (comments and dependencies: no GraphQL quota) and keeps a good answer for
      2 min per refs (`STATUS_WHY_TTL_MS`). The page keeps it 2 min too; a failed read keeps
      the last good answer and is tried again after 30 s.
    - Once the answer is loaded, the tooltip of a mark in Needs Input or Blocked adds a
      one-line preview (the first 120 characters of the question, or "blocked by
      platform#806"). A hover never waits for a read. Other rows and marks do not change.
  - The reply box (tangentswarm #832, `docs/needs-input-reply.md`, `src/needs-input-reply.ts`,
    `server/needs-input-api.mts`, `server/needs_input_reply.py`): a text box and one Send button
    under the question of a row in Needs Input. A Blocked row has none.
    - Send posts the text as a comment on the PR that waits. swarm-webhook then gives it to the
      worker and moves the card to In Progress.
    - A question on an issue with no PR also has a menu: "Leave as-is", or a column of that board
      that accepts tickets (its live columns without those of `colsweep.NO_TICKET_COLS`). The
      server posts first, then moves the card. A failed move can be tried again alone.
    - `POST /status/api/needs-input/reply` `{"repo", "pr" or "issue", "question_at", "text", "id",
      "to"}` has the same checks as the Merge Queue writes. The script reads the card and the
      question again, and answers 409 when the card left Needs Input or a new question came.
    - One reply is posted once: `status-replies.json` in the state directory keeps each `id`, and
      the comment ends with `<!-- status-reply id=... -->`. The text stays in the box (and in
      `sessionStorage`) until it is posted.
    - Each result is a `status-reply` row of the events DB (source `status-page`).
  - Search (#634): the search box in the top nav line (shown with the Table view) filters the
    rows on each key. It matches the ID (board label and number, as `imp-2`), the number
    (`#2`, `repo#2`), the title, the labels, and the number and title of each linked PR. Every
    word must match. It also finds the rows that the filters hide: rows only in hidden
    columns, rows of the boards that are not picked, and canceled or closed cards (every Done
    item, at any age). A hidden PR has its own row there, also when the issue it closes is
    shown. Those rows are dimmed, and their tooltip says why they are normally
    hidden. Escape or an empty box gives back the prior view. The search text is not stored.
  - The worker icon (tangentswarm #639, `src/worker-icon.ts`): each row that is not done has
    a small icon after its ID. The shape is the life of the agent of the
    ticket (#894). A disk is a live agent: working, idle, blocked on a menu, or waiting for its
    usage limit (dashed edge). A ring is an agent that ran before and does not run now: parked, in
    Needs Input, or a window with no Claude. A small, thin gray X is a ticket that never had an
    agent. A dashed gray ring shows until the windows snapshot is loaded. The tooltip says the
    exact state.
    The color of a disk or a ring is the workflow status of the ticket (#917), in the colors of
    the squares (`src/status-tone.ts`): green for In Progress and Active, blue for Auto Review,
    gold for Needs Input, Human Review, Triage and Discuss, red for Blocked, purple for Pre-Merge,
    Merge Queue, Merging and Ready (#999), and gray for the others. It is the status of the PR when the ticket
    has an open PR on a loaded board, else the status of the ticket. With more than one such PR,
    the first of this order counts: waits for a person, blocked, active, in review, merge stages, Ready,
    others. The worker of a row is the best one of the issue and its linked PRs, from the windows
    snapshot, through the same index as the worker badge of the board cards
    (`server/worker-index.mts`). The icons are painted again on each windows push. Done rows and
    the canceled or closed rows that only the search shows have no icon. Each open board card has
    the same icon.
  - Interactive sessions (tangentswarm #895): a tmux window where Michal works with a Claude himself
    has its own icon: a disk while the agent runs, a ring when the window is open and no agent runs.
    It is blue when the window has no ticket.
    `dump_status.py` marks such a window (`interactive`): its name is not a worker name
    (`code-nnn-branch`) or a ticket name, it is not in `[web] utility_windows` and is not the
    Merge Queue window, and a Claude runs in it or ran in its worktree. The Table view is an outer
    join of the tickets and these windows. When the PR of the window's branch is on a ticket row,
    the icon of that row shows the session, in the status color of the ticket (#917), unless the row
    has a swarm worker of the same or a higher rank.
    With "Show interactive windows" on (#919), each other interactive window has its own row (ID
    `-`), for each board pick, and in its own lane with Swimlanes on. A click on its icon opens
    the popup. The hourglass is the time since its Claude started, and the stopwatch is the time
    since its last activity. The rows sort by these times like the other rows; with no Claude
    running, the last activity is used for both sorts. With the toggle off these windows are only
    in the Windows view. The toggle does not change the ticket rows or their icons.
  - A click on the icon opens the worker popup of the Windows view: the same modal, the same
    `pane` and `parked-screen` endpoints and the same WebSocket pane push. It shows the live tmux
    screen of a running worker, or the saved screen of a parked one. A ticket with no worker shows
    "No worker yet". The popup changes to the live screen as soon as a worker starts, and to the
    saved screen when the worker parks. Like the whole page, the popup is read-only: it sends no
    keys. The popup stays open across a reload for a new build.
  - The Live / Transcript toggle (tangentswarm #896, `src/view-tabs.ts`) is in the head of the
    popup, from every view, when the worker has a Claude transcript. It switches between the
    screen and the paged transcript (`/status/api/transcript`). The screen side is named "Live"
    while Claude runs in the pane, else "Screen". With no choice, the popup opens on the
    transcript for a parked worker and for a window at a shell prompt, and on the screen for all
    others, and it follows the window when that changes. A click on the toggle, or on "Load
    older", keeps that side. `dump_status.py` gives the transcript of each row
    (`transcript_cwd`, `transcript_session`): the recorded session when its file exists, else the
    newest transcript of the worktree.
  - The transcript shows the text of user and assistant messages as Markdown (tangentswarm #949,
    `src/markdown.ts`, with `markdown-it`). Raw HTML is off, so it shows as text. Only absolute
    `http`, `https` and `mailto` links are links, and they open in a new tab. An image shows as a
    link, so no message makes the browser load a URL. Tool calls and tool output stay
    preformatted. `markdown-it` is in `web/package.json` for the build and in the root
    `package.json` for the tests: keep the two versions the same.
- `server/dump_*.py` are fixed, read-only Python readers that the server runs with no
  arguments. They import `tangentswarm` from `$TANGENTSWARM_SRC`, or else from this checkout.
- The usage strip (`src/usage-strip.ts`, bar math in `src/usage-bars.ts`) is a row of tiny
  0-100% bars at the very top, one per account of `/status/api/limits`. GitHub shows its REST
  core and GraphQL limits as two lines in one bar, each normalized to its own limit, the
  smaller one in front. An account with no number is an empty dashed outline marked
  "unknown". A click on a bar opens its detail. When the server of Muse sends no percentage,
  the Muse entry has no bar: it shows the tokens of the Muse sessions on this host, for example
  "0 tokens / 7d", and its detail shows 5 hours, 7 days and 30 days by model (tangentswarm
  #1077). The strip is the only place that shows the
  limits: the page has no limits side panel (tangentswarm #548). When the limits do not load
  and there are no bars yet, the strip shows the error.
- The display time zone (tangentswarm #855, `src/display-tz.ts`). Every time on the page is in
  one zone, with its label (`ET`): the header clock, the events panel, the tooltips and popovers,
  the time bar of the history and the bins of the merged-PRs chart. The zone is
  `[web] display_timezone` in the config, an IANA name. The default is `America/New_York`. A
  name that is not a time zone gives the default, and `dump_config.py` writes a warning. The
  server reads the config once at start, so restart it after a change. The uptime answer gives
  the zone to the page (`display_timezone`), and the page draws its times again when it changes.
  `swarm-api` gives the same value in `GET /api/swarms`.
- The merged-PRs chart (tangentswarm #723, `src/merged-chart.ts`) is a thin row under the usage
  strip: a stacked bar chart of the PRs merged to the default branch, one color per repo, and
  the total of the shown window ("545 in 14d").
  - Day and Hour pick the bar size. The bars are days and hours of the display time zone. The default window is
    the last 14 days (Day) or the last 48 hours (Hour).
    On the fall-back day the two 01:00 hours are two bars (the second says "(2nd)"), and the
    day bar is 25 hours long. The spring-forward day has no 02:00 bar.
  - Zoom: the mouse wheel (or `+` and `-`) zooms around the pointer, a drag pans, a
    double-click (or Reset) goes back to the default window. A click on a day bar shows the
    hours of that day. The narrowest window is 3 days (Day) or 6 hours (Hour); the widest is
    90 days (Day) or 7 days (Hour), and never wider than the data. A window that ends now
    follows the clock; a window moved back stays where it is.
  - Hover a bar for its time, its total and the count of each repo. Expand makes the chart
    taller, with time labels, the y scale and a legend of each repo's total in the window.
    The bar size and Expand are kept in `localStorage` (`swarm-status:merged-chart`).
  - The data is `/status/api/merged` (`server/merged_prs.py`): the stored `pull_request`
    webhooks of the events DB with action `closed`, a good signature, `merged` true, and a base
    branch that is the default branch of the repo, in the last 90 days. The time is
    `merged_at`. A PR counts one time (by repo and number), also when GitHub sent the webhook
    again. The server caches the answer for 60 s (`STATUS_MERGED_CACHE_MS`) and the page reads
    it each 60 s. There is no GitHub call, so a page load spends no API quota. There is no
    backfill: a merge from before the events DB had webhooks does not show.
- The list of the merged PRs (tangentswarm #1074, `src/merged-history.ts`): a click on the total of
  the chart ("46 in 2d") opens it, and a second click, its close button or Escape closes it. It
  lies over the page under the status line, so nothing moves. In the Table view it starts under the
  head of the table, so the Done dropdown stays in reach.
  - Each PR has its title, a link, its merge time in the display time zone and a link to each
    ticket it closed, or "closed no ticket". The newest is first in each board.
  - The range is the Done window of the Table view (`#table-done`), in every view. The list says
    its own range, because the chart can show another window. It changes at once with the dropdown.
  - The groups are boards, in the order of the board tabs, never repos. A PR is in one group: the
    first board that has its card, else the first board that has the card of a ticket it closed,
    else "No board", the last group.
  - The data is `/status/api/merged/history` (`server/merged-history.mts`): the merges of
    `merged_prs.py`, joined with the board cache and the swarm's snapshot as they are. It starts
    no board read, so it spends no GitHub quota. The tickets are the ones on the PR's card; a PR
    with no card uses the closing keywords of its body ("Fixes #3") from the stored webhook.
- Each bar has a short title: Claude, Codex, Grok, Muse, Gemini, GitHub, minbot (the minbot GitHub
  App) and Talk (the Anthropic API key). `[web] bar_labels` in `config.toml` replaces
  any of them, keyed `claude`, `codex`, `grok`, `muse`, `gemini`, `gh`, `minbot` or `talk`
  (`webconfig.bar_labels()`, tangentswarm #661).
- The strip shows only the accounts that are configured on this host (tangentswarm #659), so a
  host that does not use a provider gets no empty "unknown" bar for it. `dump_limits.py`
  includes Claude when `[web] claude_credentials` is set or `~/.claude/.credentials.json`
  exists; GitHub when `[web] gh` is set or `gh` is on PATH; minbot when `[web] minbot`
  and `minbot_user` are set; Gemini when `[web] agy` is set; Codex when `[web] codex` is set;
  Talk (the Anthropic API key) when `[web] talk_key` is set; Grok when the push key file exists or a row
  was pushed; Muse when the swarm-usage cache has a Muse row from the muse CLI. A configured
  account whose check fails (a timeout, an expired token, a missing file) still shows, as
  "unknown" with the reason. `[web] accounts = { codex = false, grok = true }` turns an account
  on or off by hand, with the keys of `[web] bar_labels` (`tangentswarm/config.example.toml`). With no account, the strip is hidden.
- Codex, Grok and Muse come from the swarm-usage rows (`tangentswarm/usage.py`), read by
  `dump_limits.py` as a file read. The Codex detail shows every window that the row reports
  (5-hour, weekly); a window that reset after the last reading shows no number (#1076). Grok has no host source: a MethBot routine POSTs its row to
  swarm-api `POST /api/usage/push` with the key in `~/.config/tangentswarm/usage-push-key`
  (chmod 600, 32+ characters). With no key file the push answers 503 and Grok stays "unknown".
  This page itself still serves only `GET`/`HEAD`.
- The events panel (`src/swarm-events.ts`, tangentswarm #508) is the `<swarm-events>` web
  component, a port of the `swarm-events` terminal view (`tangentswarm/events_view.py`, window 1
  of the tmux session). The Events icon in the header opens it as a split view at the bottom
  of the page (drag its top edge to resize). Its Pop out button opens it alone in a pop-up
  window (`?panel=events`). It has one screen:
  - One row per swarm event of today (the ET day of the events DB, whatever the display time zone), newest at the bottom, with the same merged rows
    as the terminal view. Every event is in the list (tangentswarm #584), also an event that
    the swarm took no action on: a new issue, a new comment, a review, a push.
  - A row has three parts: the time, what happened, and what the swarm did about it.
    A GitHub event is in plain words with a link: who did what to which issue or PR, then a
    short excerpt of the comment, or the title of the issue or PR. For example
    "tangentstorm commented on tangentswarm #583: ..." or "tangentstorm opened issue
    tangentswarm #583: the title". The words are from `events_view.describe`. The last part
    is the answer of the swarm ("handled: relayed to #583 worker", "queued"), or "no action".
    An action of the swarm (a move, a launch, a park, a merge, a deploy, an alert) shows its
    event, PR, actor and outcome, as before.
  - Bot noise is not dropped, but it is collapsed: check and workflow progress
    (`events_view.NOISE`) and redeliveries that the swarm took no action on, and a cascade
    pass that did nothing. A run of such rows is one dim row with their count ("5 bot noise
    events: 3 workflow_run, 2 check_suite"). "Show bot noise" (key `s`) shows each of them,
    or collapses them again.
  - Failed events are red, a signature failure is white on red. Rows of the last 2 minutes
    are bright, and each older minute is a darker gray.
  - "Auto-scroll" (tangentswarm #553, on by default) keeps the list at the newest event while
    new events come in. A scroll up pauses it and clears the box, so the list keeps its place.
    A scroll back to the bottom starts it again. A click on the box is the choice of the
    user: the browser keeps it (`localStorage`, key `swarm-events-autoscroll`), and with the
    box cleared by a click the list does not follow until the user sets the box again.
  - There is no Agents view (#553). It showed one row per tmux pane, which the Windows tab
    shows already. The host load is at the top of the page. The start capacity is in the
    line above the windows (below).

  Key while the panel has focus: `s` bot noise. The panel uses the page's WebSocket and
  polls `/status/api/events` while the socket is down. The server gets the data from
  `server/events_feed.py events`, a read-only Python feed that reuses `events_view`. The
  server starts the feed when a page asks for its data, and stops it 60 s after the last page
  stopped asking. The events line holds the newest 200 events and the newest 200
  noise ones, so bot noise never pushes an event on the work out of the list.
- The line above the windows in the Windows view shows the start capacity (`src/capacity.ts`): how many more
  workers the swarm can start now, or why it can start none (the CPU load, the worker memory
  or the cap on running Claudes). `dump_status.py` reads it with `livestate.capacity` and puts
  it in `/status/api/windows` as `capacity: {free, why}`. When the host state cannot be read,
  the line says "unknown".
- The launcher status (tangentswarm #904, `src/launch-status.ts`) is at the right of the
  status line in every view (#962). It is the number of active workers and their cap, green when the
  launcher can start a worker from Backlog now, else red with a short reason: `7/10 active`, or
  `7/10 active (load-limited)`. Its tooltip has the full reason, the number of free starts,
  the live workers and their cap, the queued launches, and the load and its limit. This is the gate
  of the launcher (`p6cap.headroom`), not the capacity line above. When launches are held, the
  status line lists them by reason at the left: the gate, or a backoff with the time it ends in the
  display time zone. The data is `launcher` of
  `/status/api/windows`: `{headroom, held, error}` (`tangentswarm/launchstatus.py`). It reads
  `tslaunch-held.json`, and what is still in the old `p6launch-held.json` (#905). When the headroom or
  the held queue cannot be read, the indicator says "unknown".
- The CI buttons (tangentswarm #1071, `src/ci-badges.ts`, `src/full-ci.ts`) are beside the RAM and disk
  bars in every view: one for the last hourly full CI run of `main` of the staged repo (#918), and one
  for the swarm's own tests (#1026). A button has only its label and an icon: a green check (pass), a
  red cross (fail, or error: the run has no result), a blue turning ring (a run goes on now), or a
  dashed grey question mark (the record cannot be read). The tooltip says the same and names the red suites.
  - A click opens the details: the run that goes on now, and the last result with its commit, the time
    it ended, the total time and the wait for the test slot, each suite with its result and time (for
    the swarm the red test files), the error and the path of the log. A second click, a click outside or Escape closes
    them. The hourly run tests `main` only when it has new merges, so a result can be some hours old.
  - The labels are `[web] ci_badge_label` in `config.toml`, keyed "owner/repo". A missing or empty
    label is the default: `MN` for the staged repo and `swarm` for the swarm's own repo
    (`webconfig.ci_badge_labels()`).
  - The data is `full_ci` and `swarm_ci` of `/status/api/windows` (`tangentswarm/fullci.py`), read from
    the record of the runner (`[web] full_ci_run`) and the record of `tangentswarm.hourlyci`. With no
    record and no run, the button is not shown.
  - `running` in that data comes from the files next to the record: the start of the run
    (`running.json`, or the last `run:` line of `checks.log` for the platform runner), and `run.lock`.
    It counts only when a process holds the lock now and that process is not younger than the start.
    So a run that was killed, or a check that finds nothing new, never shows as running.
- `src/` is the page (`main.ts`, `shell.ts`, `head-icons.ts`, `server-clock.ts`, `server-load.ts`, `host-bars.ts`, `ci-badges.ts`, `usage-strip.ts`, `capacity.ts`, `style.css`). It fetches
  `/status/api/*` by absolute path, so it works at `/` and at `/status/`.

### Login

The site has a cookie login (tangentswarm #554). It replaces the HTTP basic auth of nginx,
which the browser sometimes forgot. `server/site-auth.mts` is the gate; nginx asks it before
it serves the page, `/status/api/` and the WebSocket upgrade.

- `/site-login` is the login page. It takes the PIN one time and sets the session cookie.
  `/login` on this host is the swarm-tmux OAuth login, which is why the path is `/site-login`.
- The cookie is `__Host-swarm-site`: `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/` and no
  `Domain`, so the browser sends it only to this host. It lasts `site_session_days` (default
  30 days). When a request comes with a cookie that is more than one day old, the gate sends
  a new cookie, so the login stays as long as the page is used at least once in that time.
- `/site-auth/gate` answers 204 with a good cookie and 401 without one. nginx uses it with
  `auth_request`; it is `internal` in nginx.
- A page request with no good cookie goes to `/site-login?goal=<the address>` and comes back
  after the login. `/status/api/` answers a plain 401, and the open page then goes to the
  login page itself (`src/site-login.ts`).
- "Log out" in the app bar (`POST /site-logout`) deletes the cookie of that browser.
- The server keeps no session list. The cookie holds its issue time, its end time and an
  HMAC-SHA256 signature. The key of the signature comes from the secret file and the PIN
  file. To end every session at once, set a new PIN or delete the secret file.
- Wrong PINs are counted: 5 from one address or 30 in total in 15 minutes, then the login
  answers 429 until the window has passed. nginx adds its own `limit_req`.
- A POST with an `Origin` of another site is refused (403). The WebSocket keeps its own
  `Origin` check (`server/ws.mts`).

Files (both mode 0600, in `~/.config/tangentswarm/` unless `[web]` names another path):

| File | Use |
| --- | --- |
| `site-login-pin` | the scrypt hash of the PIN. The PIN itself is not stored. |
| `site-session-secret` | the secret of the cookie signature. The server makes it on first use. |

Set or change the PIN (no restart is needed):

```sh
~/.venvs/swarm-tmux/bin/python web/server/set_site_pin.py      # asks two times, no echo
```

With no PIN file the gate refuses every request and the login page says that the login is
not set up.

How to move the live site from basic auth to the cookie. The nginx steps need root.
`deploy/nginx/swarm-site-login.conf` has the blocks.

1. Run the server of this version (it has the `/site-*` paths) and set the PIN.
2. Add the "step 1" blocks to the 443 server block of
   `/etc/nginx/sites-enabled/swarm.tangentcode.com`. Then `nginx -t` and reload. The basic
   auth is still on.
3. Open `https://swarm.tangentcode.com/site-login`, type the PIN and check that the browser
   has the cookie.
4. Replace the `location ^~ /status/api/` and `location /` blocks with the "step 2" blocks
   (`auth_request` in place of `auth_basic`). Then `nginx -t` and reload.

Do not change `location = /login`, the `/mcp/*` locations or the OAuth locations.

### Config

The settings are in the `[web]` table of the tangentswarm config
(`~/.config/tangentswarm/config.toml` or `$TANGENTSWARM_CONFIG`). `tangentswarm/config.example.toml`
lists every key: the parked-screen directory, the account-limit commands and so on.
Each key is optional. Paths that the package already owns come from the package:

- the board snapshot: `boardcache.PATH`
- the GraphQL log: `gqlmeter.LOG`
- the tmux session: `tmux_status.SESSION`
- the parked screens: `parking.SCREENS` (`$SWARM_PARK_SCREENS`, else `~/srv/parked-screens`).
  `parked_dir` in `[web]` or `$STATUS_PARKED_DIR` names another directory.

These environment variables override the config. They are useful to run a test copy:

| Variable | Use |
| --- | --- |
| `SWARM_WEB_PYTHON` | the python that has tangentswarm's dependencies (default `python3`) |
| `STATUS_PORT`, `STATUS_HOST` | the address to listen on (default `127.0.0.1:8781`) |
| `STATUS_PARKED_DIR`, `STATUS_BOARDS_CACHE` | the parked screens and the boards cache file |
| `TANGENTSWARM_SRC` | the tangentswarm checkout for the Python readers |
| `STATUS_WEB_ROOT` | the directory that holds the served `version.json` |
| `STATUS_SITE_PIN_FILE`, `STATUS_SITE_SECRET_FILE` | the PIN file and the secret file of the login |
| `SWARM_EVENTS_DB` | the events DB of the events panel (else `events_db` in `[web]`, else `eventdb.PATH`) |

### Build

```sh
cd web
npm ci
npm run build        # dist/       base /status/
npm run build:root   # dist-root/  base /  (what nginx serves at the site root)
npm run build:server # dist-server/server.mjs  (the Node server, bundled by esbuild)
npm run typecheck    # tsc, strict, on the new typed modules
```

After each build, the build sets directories to 755 and files to 644 whatever the umask is,
because nginx (www-data) reads the output.

### Run

```sh
cd web
npm run build:server
SWARM_WEB_PYTHON=~/.venvs/swarm-tmux/bin/python npm start    # node dist-server/server.mjs
```

A systemd unit for the server:

```ini
[Service]
WorkingDirectory=/path/to/tangentswarm/web
Environment=SWARM_WEB_PYTHON=/path/to/venv/bin/python
ExecStart=/usr/bin/env node dist-server/server.mjs
Restart=on-failure
NoNewPrivileges=yes
```

A change to `server/*.mts` takes effect only after `npm run build:server` and a restart
(`systemctl restart <unit>`).
A change to `src/` only needs a build.

### nginx

nginx proxies `/status/api/` to the server with no rewrite, because the server handles the
`/status` prefix itself. The WebSocket also needs the upgrade headers. A location that sets
any `proxy_set_header` does not inherit the server-level ones:

```nginx
location ^~ /status/api/ {
    auth_request /site-auth/gate;          # the cookie login, see "Login" above
    auth_request_set $site_cookie $upstream_http_set_cookie;
    add_header Set-Cookie $site_cookie;
    proxy_pass http://127.0.0.1:8781;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;   # map $http_upgrade $connection_upgrade
    proxy_read_timeout 1h;
}
```

nginx serves the static build, so the cache headers of the page are set in nginx.
`index.html` and `version.json` must be checked again on each load (`no-cache`), so that a
reload always gets the newest page. The files under `assets/` have a hash in their names and
can stay cached:

```nginx
location = /index.html   { add_header Cache-Control "no-cache"; }
location = /version.json { add_header Cache-Control "no-cache"; }
location /assets/        { add_header Cache-Control "public, max-age=31536000, immutable"; }
```

If `location /` uses `try_files ... /index.html`, the first block also covers `/`.
A location with its own `add_header` does not inherit the `add_header Set-Cookie` of the
login, and a location other than `location /` does not inherit its `auth_request`. So each
of these three blocks also needs the three login lines of `location /`
(`deploy/nginx/swarm-site-login.conf`).

The server pings each socket every 25 s, so an idle socket stays well inside the read timeout.
The server accepts a WebSocket only when its `Origin` host is the same as its `Host`, so nginx
must pass `Host`.

### Tests

`npm test` at the repo root runs `web/**/*.test.mts` with vitest, including
`web/server/ws.test.mts`, `web/server/site-auth.test.mts`, `web/src/site-login.test.mts`, `web/server/version.test.mts`, `web/src/build-watch.test.mts`, `web/src/page-state.test.mts`, `web/server/feed.test.mts`, `web/server/snapshotter.test.mts` (the long-running windows reader, #966), `web/src/server-clock.test.mts`, `web/src/display-tz.test.mts`,
`web/src/swarm-events.test.mts`, `web/src/table-view.test.mts`, `web/src/board-pick.test.mts` (the board tab selection, #637), `web/src/worker-icon.test.mts` (the worker icon, #639, and its status color, #917), `web/src/interactive-sessions.test.mts` (interactive sessions, #895), `web/server/board-store.test.mts`, `web/server/board-local.test.mts` (few GitHub reads, #901), `web/server/board-events.test.mts`, `web/src/move-cue.test.mts`, `web/server/card-closes.test.mts`, `web/src/capacity.test.mts`, `web/src/launch-status.test.mts` (the launcher status, #904), `web/src/full-ci.test.mts` (the hourly full CI, #918, and its buttons, #1071), `web/src/usage-bars.test.mts` (the bar math and the strip)
`web/src/boards-fit.test.mts` (the boards area fits the window, so its horizontal scrollbar stays on screen, #627)
`web/src/modal-history.test.mts` (the Table is the start view, Back closes the pane modal, and the modal fits a phone screen, #655)
`web/src/table-help.test.mts` (the help key of the Table view is in a popover on the "?" button of the boards bar, #657),
and `web/src/table-age.test.mts` and `web/server/issue-events.test.mts` (the stopwatch column, its heat colors and the event history popup, #664; the hourglass column, #812),
and `web/src/table-sort-heads.test.mts` (the worker and stopwatch sort heads, #717),
and `web/src/table-labels.test.mts` (the label filter pills above Ticket: hide, solo, outline when off, kept across a reload, #719),
and `web/src/table-layout.test.mts` (the head of the Table view always renders and is the same for every board, #1070),
and `web/server/card-labels.test.mts` and `web/src/label-pill.test.mts` (every GitHub label shows, with no allowlist, #871),
and `web/src/hist-timeline.test.mts` (the time breakdown bar of the history popup and its filter, #675),
and `web/src/merged-chart.test.mts` (the merged-PRs chart, #723),
and `web/src/merged-history.test.mts` and `web/server/merged-history.test.mts` (the list of the merged PRs by board, #1074),
and `web/src/table-why.test.mts` and `web/server/why.test.mts` (why a row waits: the popover section, the tooltip preview and the two caches, #788),
and `web/server/column-names.test.mts` (a card in the swarm's "Parked" or "Pending" column shows in the live "Blocked" or "Merging" column, #690; a board whose option is still named "Staging" shows that name, #795).
`web/src/column-tint.test.mts` tests the tint of the column backgrounds (#999).
`web/src/view-menu.test.mts` tests the display dropdown and the page around it, and `web/src/server-load.test.mts` the load (#962).
`web/src/host-bars.test.mts` and `web/server/host-history.test.mts` test the RAM and disk bars and their samples (#1044).
`web/src/view-tabs.test.mts` and `web/server/transcript-ref.test.mts` test the Live / Transcript toggle of the worker popup (#896).
`web/src/markdown.test.mts` tests the Markdown of the transcript messages and its safety (#949).
`pytest tests/test_events_feed.py` tests the events panel feed. `pytest tests/test_why_card.py` tests the reader of why a row waits (#788). `pytest tests/test_issue_events.py` tests the stopwatch touch times and the event history (#664), the rows with no repo, the place lines and the phase signals (#675); `pytest tests/test_issue_events_matrix.py` tests the phase signal of a move into each column on Project 4 and Project 6. `pytest tests/test_merged_prs.py` tests the merge counts of the merged-PRs chart (#723). `pytest tests/test_board_events.py` tests the board change feed (#642). `pytest tests/test_web_config.py` also tests the start capacity of `dump_status.py`. `pytest tests/test_status_snapshotter.py` tests the screen cache and `dump_status.py --serve` (#966). `pytest tests/test_launchstatus.py` tests the launcher status (#904). `pytest tests/test_usage_push.py` tests the Grok push and the
Grok and Muse rows of `dump_limits.py`. `pytest tests/test_dump_limits.py` tests which accounts `dump_limits.py` shows (#659) and the Codex windows (#1076). `pytest tests/test_web_config.py` tests the `[web]` config reader and the bar titles of `dump_limits.py`.
`pytest tests/test_site_login.py` tests the PIN file writer, the login keys of `[web]` and the nginx blocks.
`pytest tests/test_web_favicon.py` tests the favicon files in `public/` and their `<link>` tags in `index.html`.

## Merge Queue modal (tangentswarm #781)

The **Merge Queue** icon in the header, right after **Events**, and its status icon
(tangentswarm #779, `src/merge-queue.ts`) open a modal (`src/merge-queue-modal.ts`):

- One tab across the top for each board that runs a Merging place. The tab shows the PR in
  Merging and the count that waits, or `✓ empty`. A tab switch changes both sides.
- Left: a column of cards in the Boards card shape. The PR in Merging is pinned at the top. It
  is not draggable, and it shows the step and the time since the step changed. Its **Cancel**
  button asks for a confirm. Below it, the waiting PRs in merge order, with `fast-track`,
  `human-review` and `canceled` marks and the wait time. Drag a card, or use the hover buttons
  `⤒` (Move to top), `↑` and `↓`, to reorder them.
- Right: the live tmux pane of the runner window: `merge-queue-<repo name>` when each place has
  its own window, else the window of #779 (`merge_queue` of the windows snapshot, default
  `merge-queue`), with the `#pane-modal` look. With no such window, the
  pane says so.

Data and writes (`server/merge-queue-api.mts`, `server/merge_queue.py`, no GitHub call):

- `GET /status/api/merge-queue`: the places, each with the PR in Merging and the waiting PRs in
  merge order. Titles and labels come from the kept board snapshot. The modal reads it every 2 s
  while it is open, and at once after a write.
- `POST /status/api/merge-queue/order` `{"repo", "order": [n, ...]}`: the manual order.
- `POST /status/api/merge-queue/cancel` `{"repo", "pr", "head"}`: cancel the PR in Merging.
- A write needs the login cookie of the site, the same origin and a JSON body. The script
  checks it again against the place record: an order may name only waiting PRs, and a Cancel
  must name the PR in Merging on its head (else 409).

The order and the Cancel request are kept in `place-order.json` next to the place record
(`tangentswarm/queueorder.py`, keyed by repo, with its own lock). The Merging place reads them:
a PR in the manual order goes before every PR that is not in it, also before a fast-track PR
(the manual order overrides fast-track). Cancel: on its next pass (the Cancel asks for one), the
place moves the PR from Merging back to Merge Queue (Auto Review on a board without that column),
stops its local test run, marks it `canceled`, puts it at the back of the queue, and starts the
next waiting PR. When no other PR waits, the canceled PR starts again.
