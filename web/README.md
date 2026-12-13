# web/

Web pages of the swarm. Today web/ holds the swarm status page. Michal wants web/ to grow beyond it.
`web/js/` holds the modules of the Petri-net swarm page, which the root `vite.config.mjs`
builds. That page is separate and is not described here.

Stack: TypeScript and Vite, with no framework. Where the UI needs a component, it is a plain
web component (`customElements`), for example `src/server-clock.ts`. The Node server is TypeScript too.
esbuild bundles it to `dist-server/server.mjs`, because Node 20 does not run `.mts` files.

## Status page

The status page shows the swarm's tmux windows, parked workers, account limits and the
project boards. It is read-only: it never sends keys, moves cards or writes to GitHub.

- `server/server.mts` is the Node 20 API. It listens on `127.0.0.1:8781` and serves only
  `GET`/`HEAD` under `/status/api/`:
  - `windows`, `limits`, `uptime`, `health`
  - `pane?id=%NNN`
  - `parked-screen?key=...`
  - `transcript?...`
  - `boards[?board=N|owner/N|all]`
  - `events`, `agents` (the events panel, below)
- `/status/api/ws` is a WebSocket. While the page is open, the server pushes these, each only
  when it changed:
  - windows
  - limits
  - uptime
  - the open pane's screen
  - the boards, only while the Boards view is open
  - the events or the agents, only while the events panel shows them
  - version: the sha of the served build (below)
  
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
    the events dock are in the URL and in `localStorage`. The rest is only in memory, so the
    page saves it to `sessionStorage` right before the reload and restores it one time
    (`src/page-state.ts`): the picked board, the open pane, parked screen or transcript,
    "Claude windows only", the opened and closed board columns, and the screen, the "Show
    skipped" toggle and the height of the events panel. Scroll positions are not kept.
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
    name is the tooltip. The labels of tangentcode are built in
    (`webconfig.DEFAULT_BOARD_LABELS`); `[web] board_labels` in the config adds or replaces
    one, keyed `"owner/number"`. A board with no label shows a slug of its GitHub title.
  - A board that the swarm does not run is marked "read-only". The whole page is read-only.
  - "All boards" has a Swimlanes toggle (`src/board-lanes.ts`). On: each board is one lane
    across shared status columns. Off: all cards share one set of columns, and each card
    shows the label of its board. The browser keeps the toggle state (`localStorage`).
- `server/dump_*.py` are fixed, read-only Python readers that the server runs with no
  arguments. They import `tangentswarm` from `$TANGENTSWARM_SRC`, or else from this checkout.
- The usage strip (`src/usage-strip.ts`, bar math in `src/usage-bars.ts`) is a row of tiny
  0-100% bars at the very top, one per account of `/status/api/limits`. GitHub shows its REST
  core and GraphQL limits as two lines in one bar, each normalized to its own limit, the
  smaller one in front. An account with no number is an empty dashed outline marked
  "unknown". A click on a bar opens its detail; the full account cards stay folded under
  "All account details".
- Grok and Muse come from the swarm-usage rows (`tangentswarm/usage.py`), read by
  `dump_limits.py` as a file read. Grok has no host source: a MethBot routine POSTs its row to
  swarm-api `POST /api/usage/push` with the key in `~/.config/tangentswarm/usage-push-key`
  (chmod 600, 32+ characters). With no key file the push answers 503 and Grok stays "unknown".
  This page itself still serves only `GET`/`HEAD`.
- The events panel (`src/swarm-events.ts`, tangentswarm #508) is the `<swarm-events>` web
  component, a port of the `swarm-events` terminal view (`tangentswarm/events_view.py`, window 1
  of the tmux session). The Events button in the header opens it as a split view at the bottom
  of the page (drag its top edge to resize). Its Pop out button opens it alone in a pop-up
  window (`?panel=events`). It has the two screens of the terminal view:
  - Events: one row per swarm event of today (ET), newest at the bottom, with the same merged
    rows and plain-word outcomes. Failed events are red, a signature failure is white on red.
    Rows of the last 2 minutes are bright, and each older minute is a darker gray. "Show
    skipped" (key `s`) shows the skipped events dim, or hides them again.
  - Agents: one row per tmux pane, under the host load and the start capacity. A click on a
    row opens its pane screen.

  Keys while the panel has focus: `e` events, `a` agents, `s` skipped events. The panel uses
  the page's WebSocket and polls `/status/api/events` or `/status/api/agents` while the socket
  is down. The server gets the data from `server/events_feed.py events|agents`, a read-only
  Python feed that reuses `events_view` and `livestate`. The server starts the feed when a
  page asks for its data, and stops it 60 s after the last page stopped asking. The events
  line holds the newest 200 shown events and the newest 200 skipped ones.
- `src/` is the page (`main.ts`, `server-clock.ts`, `usage-strip.ts`, `style.css`). It fetches
  `/status/api/*` by absolute path, so it works at `/` and at `/status/`.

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

The server pings each socket every 25 s, so an idle socket stays well inside the read timeout.
The server accepts a WebSocket only when its `Origin` host is the same as its `Host`, so nginx
must pass `Host`.

### Tests

`npm test` at the repo root runs `web/**/*.test.mts` with vitest, including
`web/server/ws.test.mts`, `web/server/version.test.mts`, `web/src/build-watch.test.mts`, `web/src/page-state.test.mts`, `web/server/feed.test.mts`, `web/src/server-clock.test.mts`,
`web/src/swarm-events.test.mts` and `web/src/usage-bars.test.mts` (the bar math and the strip).
`pytest tests/test_events_feed.py` tests the events panel feed. `pytest tests/test_usage_push.py` tests the Grok push and the
Grok and Muse rows of `dump_limits.py`. `pytest tests/test_web_config.py` tests the `[web]` config reader.
