// The static shell of the status page. main.ts puts it in #app and fills it.
// The account limits show only as the usage strip at the top (tangentswarm #548): there is no
// limits side panel, so the windows table has the full width.
import { LOGOUT_PATH } from './site-login.ts';
import { TABLE_HELP_HTML } from './table-help.ts';
import { MQ_MODAL_HTML } from './merge-queue-modal.ts';
import { ICONS } from './head-icons.ts';
import { VIEW_MENU_HTML } from './view-menu.ts';
// The Table view's own controls (Done window, Sort by) are in the head of the table, not in the
// boards bar (tangentswarm #633): table-view.ts draws them.
// tangentswarm #962: three rows. The app bar has the title, the usage strip, the server time and Log
// out. The header has the display dropdown (view-menu.ts), the Events toggle, the Merge Queue button
// with #mq-status (what the local Merging runner does, #779), the search box, the server load and the
// RAM and disk bars (host-bars.ts, #1044).
// The status line has the last hourly full CI run of main (#918, full-ci.ts) and the held launches
// (#904, launch-status.ts) at the left, and at the right the active workers, in the color of the
// launcher headroom, and #boards-status (the number of shown tickets).
// In the Table view the board tabs and #boards-tools move from the boards bar into the table head
// (#663, main.ts, placeBarItems), and the bar is hidden.

// A toggle as a small icon (#962). It stays a checkbox: the text is for a screen reader only, and
// the tooltip says what the toggle does.
const iconToggle = (id: string, icon: string, name: string, tip: string): string =>
  `<label class="itoggle" id="${id}-wrap" title="${name}. ${tip}" hidden><input type="checkbox" id="${id}" class="vh" />${icon}<span class="vh">${name}</span></label>`;

export const SHELL_HTML = `
  <div id="app-bar" class="app-bar">
    <h1>tangentswarm</h1>
    <usage-strip id="usage-strip" class="usage-strip"></usage-strip>
    <server-clock id="uptime" class="uptime small"></server-clock>
    <form method="post" action="${LOGOUT_PATH}" class="logout"><button type="submit" class="vtab" title="end the login on this browser">Log out</button></form>
  </div>
  <merged-chart id="merged-chart" class="merged-chart"></merged-chart>
  <header>
    ${VIEW_MENU_HTML}
    <button type="button" class="ibtn" id="events-toggle" aria-label="Events" aria-pressed="false" title="Events: the swarm events (split view)">${ICONS.events}</button>
    <button type="button" class="ibtn" id="mq-open" aria-label="Merge Queue" title="Merge Queue: the live screen of the local Merge Queue / Merging runner (its tmux window)">${ICONS.mergeQueue}</button>
    <span id="mq-status" class="mq-status" role="button" tabindex="0"></span>
    <input type="search" id="table-search" class="tv-search" placeholder="Search tickets" aria-label="Search tickets" autocomplete="off" spellcheck="false" title="filter the table rows by ID (imp-2, #2), title or PR; matches that the filters hide show dimmed" hidden />
    <server-load id="load" class="load small"></server-load>
    <host-bars id="host-bars" class="host-bars small"></host-bars>
  </header>
  <div id="status-line" class="status-line">
    <button type="button" id="full-ci" class="full-ci" aria-expanded="false" aria-controls="full-ci-detail" hidden></button>
    <button type="button" id="swarm-ci" class="full-ci" aria-expanded="false" aria-controls="swarm-ci-detail" hidden></button>
    <div id="launch-held" class="launch-held" hidden></div>
    <div class="status-end">
      <span id="agents-active" class="launch-status" hidden></span>
      <span id="boards-status" class="muted" hidden></span>
    </div>
  </div>
  <div id="full-ci-detail" class="full-ci-detail" hidden></div>
  <div id="swarm-ci-detail" class="full-ci-detail" hidden></div>
  <p id="error" class="error" hidden></p>
  <section id="view-boards" class="boards-view" hidden>
    <div class="boards-bar">
      <div id="board-tabs" class="board-tabs"></div>
      <div id="boards-tools" class="boards-tools">
        <label class="toggle" id="petri-wrap" title="On: each board is drawn as the methodology Petri net, each card a chip beside its place (#371). Off: the column grid." hidden><input type="checkbox" id="petri" /> Petri net</label>
        ${iconToggle('show-interactive', ICONS.interactive, 'Show interactive windows', 'Interactive windows are tmux sessions someone drives by hand, not tied to a ticket or PR, and usually long-running. On: the Table shows them as rows. Off: it leaves them out.')}
        ${iconToggle('show-empty', ICONS.emptyColumns, 'Show empty columns', 'On: the Table shows all columns. Off: it leaves out the columns with no item.')}
        ${iconToggle('swimlanes', ICONS.swimlanes, 'Swimlanes', 'On: each board is one lane across shared status columns. Off: all cards share the columns, and each card shows its board.')}
        <button type="button" id="boards-reload" class="btn icon-btn" title="Reload the boards" aria-label="Reload the boards">&#x21bb;</button>
        ${TABLE_HELP_HTML}
      </div>
    </div>
    <p id="boards-error" class="error" hidden></p>
    <div id="boards"><div class="muted pad">Loading…</div></div>
    <div id="table-view" class="tv" hidden><div class="muted pad">Loading…</div></div>
  </section>
  <div class="layout" id="view-windows">
  <section class="panel">
  <div class="meta" id="windows-meta">
    <span id="counts"></span>
    <span id="capacity" class="capacity" title="how many more workers the swarm can start now"></span>
    <span id="updated" class="muted"></span>
    <label class="toggle"><input type="checkbox" id="only-claude" /> Claude windows only</label>
  </div>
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
