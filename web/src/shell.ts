// The static shell of the status page. main.ts puts it in #app and fills it.
// The account limits show only as the usage strip at the top (tangentswarm #548): there is no
// limits side panel, so the windows table has the full width.
import { LOGOUT_PATH } from './site-login.ts';
import { TABLE_HELP_HTML } from './table-help.ts';
import { MQ_MODAL_HTML } from './merge-queue-modal.ts';
// The Table view's own controls (Done window, Sort by) are in the head of the table, not in the
// boards bar (tangentswarm #633): table-view.ts draws them.
// tangentswarm #663: the top bar is the usage strip, then the title, the view tabs, the server
// load and Log out at the far right. In the Table view the board tabs and #boards-tools move from
// the boards bar into the table head (main.ts, placeBarItems), and the bar is hidden.
// tangentswarm #779: Merge Queue, right after Events, opens the tmux window of the local Merge
// Queue / Merging runner; #mq-status next to it says what the runner does (merge-queue.ts).
// tangentswarm #904: #launch-status says if the launcher can start a worker now, and #launch-held,
// the line below the header, shows the held launches (hidden when none is held; launch-status.ts).
// tangentswarm #918: #full-ci says how the last hourly full CI run of main ended. A click shows its
// suites and their times in #full-ci-detail, the line below the header (full-ci.ts).

export const SHELL_HTML = `
  <usage-strip id="usage-strip" class="usage-strip"></usage-strip>
  <merged-chart id="merged-chart" class="merged-chart"></merged-chart>
  <header>
    <div class="title-row">
      <h1>tangentswarm</h1>
      <nav class="views">
        <button type="button" class="vtab" data-view="table" title="one row per open issue, with a narrow Kanban column grid">Table</button>
        <button type="button" class="vtab" data-view="boards">Boards</button>
        <button type="button" class="vtab" data-view="windows">Windows</button>
        <input type="search" id="table-search" class="tv-search" placeholder="Search tickets" aria-label="Search tickets" autocomplete="off" spellcheck="false" title="filter the table rows by ID (imp-2, #2), title or PR; matches that the filters hide show dimmed" hidden />
        <button type="button" class="vtab" id="events-toggle" title="the swarm events (split view)">Events</button>
        <button type="button" class="vtab" id="mq-open" title="the live screen of the local Merge Queue / Merging runner (its tmux window)">Merge Queue</button>
        <span id="mq-status" class="mq-status" role="button" tabindex="0"></span>
        <span id="launch-status" class="launch-status" hidden></span>
        <button type="button" id="full-ci" class="full-ci" aria-expanded="false" aria-controls="full-ci-detail" hidden></button>
      </nav>
    </div>
    <div class="meta" id="windows-meta">
      <span id="counts"></span>
      <span id="capacity" class="capacity" title="how many more workers the swarm can start now"></span>
      <span id="updated" class="muted"></span>
      <label class="toggle"><input type="checkbox" id="only-claude" /> Claude windows only</label>
    </div>
    <div class="head-end">
      <server-clock id="uptime" class="uptime small"></server-clock>
      <form method="post" action="${LOGOUT_PATH}" class="logout"><button type="submit" class="vtab" title="end the login on this browser">Log out</button></form>
    </div>
  </header>
  <div id="launch-held" class="launch-held" hidden></div>
  <div id="full-ci-detail" class="full-ci-detail" hidden></div>
  <p id="error" class="error" hidden></p>
  <section id="view-boards" class="boards-view" hidden>
    <div class="boards-bar">
      <div id="board-tabs" class="board-tabs"></div>
      <div id="boards-tools" class="boards-tools">
        <label class="toggle" id="petri-wrap" title="On: each board is drawn as the methodology Petri net, each card a chip beside its place (#371). Off: the column grid." hidden><input type="checkbox" id="petri" /> Petri net</label>
        <label class="toggle" id="swimlanes-wrap" title="On: each board is one lane across shared status columns. Off: all cards share the columns, and each card shows its board." hidden><input type="checkbox" id="swimlanes" /> Swimlanes</label>
        <label class="toggle" id="show-empty-wrap" title="On: the Table shows all columns. Off: it leaves out the columns with no item." hidden><input type="checkbox" id="show-empty" /> Show empty columns</label>
        <label class="toggle" id="show-interactive-wrap" title="Interactive windows are tmux sessions someone drives by hand, not tied to a ticket or PR, and usually long-running. On: the Table shows them as rows. Off: it leaves them out." hidden><input type="checkbox" id="show-interactive" /> Show interactive windows</label>
        <button type="button" id="boards-reload" class="btn icon-btn" title="Reload the boards" aria-label="Reload the boards">&#x21bb;</button>
        <span id="boards-status" class="muted small"></span>
        <span id="agents-active" class="muted small" title="the counted Claudes of the swarm and their cap" hidden></span>
        ${TABLE_HELP_HTML}
      </div>
    </div>
    <p id="boards-error" class="error" hidden></p>
    <div id="boards"><div class="muted pad">Loading…</div></div>
    <div id="table-view" class="tv" hidden><div class="muted pad">Loading…</div></div>
  </section>
  <div class="layout" id="view-windows">
  <section class="panel">
  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th class="num">#</th>
          <th>Ticket</th>
          <th>State</th>
          <th>Last activity</th>
        </tr>
      </thead>
      <tbody id="rows"><tr><td colspan="4" class="muted">Loading…</td></tr></tbody>
    </table>
  </div>
  <div class="panel-head parked-head">
    <h2>Parked</h2>
    <span id="parked-count" class="muted small"></span>
  </div>
  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Ticket</th>
          <th>Parked</th>
          <th></th>
        </tr>
      </thead>
      <tbody id="parked-rows"><tr><td colspan="3" class="muted">Loading…</td></tr></tbody>
    </table>
  </div>
  </section>
  </div>
  <div id="events-dock" class="events-dock" hidden>
    <div class="events-grip" id="events-grip" title="drag to resize"></div>
  </div>
  <div id="pane-modal" class="modal" hidden>
    <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="pane-title">
      <div class="modal-head">
        <div id="pane-title" class="modal-title"></div>
        <div id="pane-tabs" class="pane-tabs" role="group" aria-label="Show the screen or the transcript" hidden>
          <button type="button" class="vtab" data-tab="screen" aria-pressed="true">Live</button>
          <button type="button" class="vtab" data-tab="transcript" aria-pressed="false">Transcript</button>
        </div>
        <span id="pane-updated" class="muted small"></span>
        <button id="pane-reload" type="button" class="btn" hidden>Reload</button>
        <button id="pane-close" type="button" class="modal-close" aria-label="Close">×</button>
      </div>
      <p id="pane-error" class="error" hidden></p>
      <pre id="pane-screen" class="term"></pre>
      <div id="transcript" class="transcript" hidden></div>
    </div>
  </div>
${MQ_MODAL_HTML}
`;
