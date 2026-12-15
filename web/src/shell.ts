// The static shell of the status page. main.ts puts it in #app and fills it.
// The account limits show only as the usage strip at the top (tangentswarm #548): there is no
// limits side panel, so the windows table has the full width.
import { LOGOUT_PATH } from './site-login.ts';
import { DONE_DAYS, SORTS } from './table-view.ts';

// The Table view's own controls (tangentswarm #631), at the right end of the boards bar.
const TABLE_CONTROLS = `<span id="table-controls" class="tv-controls" hidden>
        <label class="toggle" title="the Done column shows the issues and PRs closed or merged in this time">Done in last <select id="table-done">${
  DONE_DAYS.map((d) => `<option value="${d}">${d} ${d === 1 ? 'day' : 'days'}</option>`).join('')}</select></label>
        <label class="toggle">Sort by <select id="table-sort">${SORTS.map(([k, t]) => `<option value="${k}">${t}</option>`).join('')}</select></label>
      </span>`;

export const SHELL_HTML = `
  <usage-strip id="usage-strip" class="usage-strip"></usage-strip>
  <header>
    <div class="title-row">
      <h1>Swarm status</h1>
      <nav class="views">
        <button type="button" class="vtab" data-view="windows">Windows</button>
        <button type="button" class="vtab" data-view="boards">Boards</button>
        <button type="button" class="vtab" data-view="table" title="one row per open issue, with a narrow Kanban column grid">Table</button>
        <button type="button" class="vtab" id="events-toggle" title="the swarm events (split view)">Events</button>
        <form method="post" action="${LOGOUT_PATH}" class="logout"><button type="submit" class="vtab" title="end the login on this browser">Log out</button></form>
      </nav>
    </div>
    <div class="meta" id="windows-meta">
      <span id="counts"></span>
      <span id="capacity" class="capacity" title="how many more workers the swarm can start now"></span>
      <span id="updated" class="muted"></span>
      <label class="toggle"><input type="checkbox" id="only-claude" /> Claude windows only</label>
    </div>
    <server-clock id="uptime" class="uptime small"></server-clock>
  </header>
  <p id="error" class="error" hidden></p>
  <section id="view-boards" class="boards-view" hidden>
    <div class="boards-bar">
      <div id="board-tabs" class="board-tabs"></div>
      <label class="toggle" id="swimlanes-wrap" title="On: each board is one lane across shared status columns. Off: all cards share the columns, and each card shows its board." hidden><input type="checkbox" id="swimlanes" /> Swimlanes</label>
      <button type="button" id="boards-reload" class="btn">Reload</button>
      <span id="boards-status" class="muted small"></span>
      ${TABLE_CONTROLS}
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
        <span id="pane-updated" class="muted small"></span>
        <button id="pane-reload" type="button" class="btn" hidden>Reload</button>
        <button id="pane-close" type="button" class="modal-close" aria-label="Close">×</button>
      </div>
      <p id="pane-error" class="error" hidden></p>
      <pre id="pane-screen" class="term"></pre>
      <div id="transcript" class="transcript" hidden></div>
    </div>
  </div>
`;
