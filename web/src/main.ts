import './style.css';
import './server-clock.ts';
import './usage-strip.ts';
import './swarm-events.ts';
import { checkVersionFile, createBuildWatch, pageSha } from './build-watch.ts';
import { saveState, takeState } from './page-state.ts';
import { apiFetch, LOGOUT_PATH } from './site-login.ts';
import { boardKeyOf, boardLabel, boardName, merged, readSwimlanes, shared, writeSwimlanes } from './board-lanes.ts';

const REFRESH_MS = 5000;
const API = "/status/api/windows"; // absolute, so the page works at / and at /status/
const LIMITS_API = "/status/api/limits";
const LIMITS_REFRESH_MS = 60000; // the server caches limits for 60 s

const app = document.querySelector('#app');
app.innerHTML = `
  <usage-strip id="usage-strip" class="usage-strip"></usage-strip>
  <header>
    <div class="title-row">
      <h1>Swarm status</h1>
      <nav class="views">
        <button type="button" class="vtab" data-view="windows">Windows</button>
        <button type="button" class="vtab" data-view="boards">Boards</button>
        <button type="button" class="vtab" id="events-toggle" title="the swarm events and agents (split view)">Events</button>
        <form method="post" action="${LOGOUT_PATH}" class="logout"><button type="submit" class="vtab" title="end the login on this browser">Log out</button></form>
      </nav>
    </div>
    <div class="meta" id="windows-meta">
      <span id="counts"></span>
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
    </div>
    <p id="boards-error" class="error" hidden></p>
    <div id="boards"><div class="muted pad">Loading…</div></div>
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
  <aside class="panel limits">
    <div class="panel-head">
      <h2>Account limits</h2>
      <span id="limits-updated" class="muted small"></span>
    </div>
    <p id="limits-error" class="error" hidden></p>
    <details class="limits-all">
      <summary class="muted small pad">All account details (or click a bar at the top)</summary>
      <div id="limit-rows" class="limit-cards"><div class="muted pad">Loading…</div></div>
    </details>
    <div id="waiting"></div>
  </aside>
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

const rowsEl = document.querySelector('#rows');
const parkedRowsEl = document.querySelector('#parked-rows');
const parkedCountEl = document.querySelector('#parked-count');
const countsEl = document.querySelector('#counts');
const updatedEl = document.querySelector('#updated');
const errorEl = document.querySelector('#error');
const onlyClaude = document.querySelector('#only-claude');
// What the page showed before it reloaded itself for a new build (page-state.ts, #528).
const pageStore = (() => { try { return sessionStorage; } catch { return null; } })();
const restored = takeState(pageStore) || {};
if (typeof restored.onlyClaude === 'boolean') onlyClaude.checked = restored.onlyClaude;
let last = null;

const RANK = { working: 0, idle: 1, program: 2, shell: 3 };

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function ago(unixS, nowS) {
  if (!unixS) return '';
  let s = Math.max(0, Math.round(nowS - unixS));
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${m % 60}m ago`;
  return `${Math.floor(h / 24)}d ago`;
}

function clock(unixS) {
  if (!unixS) return '';
  return new Date(unixS * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

// Job 4: the board column (Project status) of the worker's card, from the cached board data.
function columnBadge(w) {
  const c = w.board_column;
  if (!c || !c.status) return '';
  const repo = (c.repo || '').split('/').pop();
  // stacked under the worker state (Michal 7:29 PM ET): just the column name
  return `<div class="colrow"><span class="badge colbadge" title="Project ${esc(c.board)} column of ${esc(repo)}#${esc(c.number)}">${esc(c.status)}</span></div>`;
}

function stateBadge(w) {
  let label = w.state;
  let extra = '';
  if (w.state === 'idle' && w.claude_status === 'waiting') {
    extra = w.waiting_for ? ` (waiting: ${w.waiting_for})` : ' (waiting)';
  } else if (w.state === 'program' && w.command) {
    extra = ` (${w.command})`;
  }
  return `<span class="badge ${esc(w.state)}">${esc(label)}</span>${extra ? `<span class="muted small">${esc(extra)}</span>` : ''}`;
}

// Only http(s) GitHub links become hrefs.
function safeUrl(u) {
  return /^https:\/\/github\.com\//.test(u || '') ? u : '';
}

// 'tangentswarm-363-x' -> 'tangentswarm #363' (live rows get this from the server as w.ticket)
function ticketOf(w) {
  if (w.ticket) return w.ticket;
  const m = /^([a-z][a-z0-9]*)-(\d{1,7})(?:-|$)/i.exec(w.name || '');
  return m ? `${m[1]} #${m[2]}` : '';
}

function rowLabel(w) {
  const t = w.ticket_info || {};
  return [ticketOf(w) || (t.pr ? `PR #${t.pr.number}` : w.name), t.title || (t.pr && t.pr.title) || ''].filter(Boolean).join(' ');
}

function ticketCell(w) {
  const t = w.ticket_info || {};
  const pr = t.pr || null;
  const num = ticketOf(w) || (pr ? `#${pr.number}` : '');
  const title = t.title || (pr && pr.title) || (t.loading ? '' : w.name);
  const href = safeUrl(pr && pr.url) || safeUrl(t.url);
  const label = `${num ? `<span class="tnum">${esc(num)}</span> ` : ''}${title ? esc(title) : `<span class="muted">${t.loading ? 'loading…' : esc(w.name)}</span>`}`;
  const main = href
    ? `<a class="tlink" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label}</a>`
    : `<span>${label}</span>`;
  let note = '';
  if (pr && pr.state && pr.state !== 'open') note = pr.state;
  else if (pr && pr.draft) note = 'draft';
  else if (!pr && num && !t.loading && t.repo) note = 'no PR';
  return `<div>${main}${note ? ` <span class="muted small">(${esc(note)})</span>` : ''}</div>`
    + `<div class="branch-sm mono" title="${esc(w.worktree || '')}">${esc(w.branch || w.name)}</div>`;
}

function renderParked(rows, nowS) {
  parkedCountEl.textContent = rows.length ? `${rows.length} session${rows.length === 1 ? '' : 's'}` : '';
  if (!rows.length) {
    parkedRowsEl.innerHTML = '<tr><td colspan="3" class="muted">No parked sessions.</td></tr>';
    return;
  }
  parkedRowsEl.innerHTML = rows.map((r) => {
    const when = r.parked_at ? ago(r.parked_at, nowS) : '';
    return `
      <tr class="row-parked${r.has_screen ? ' clickable' : ''}" data-parked="${esc(r.key)}" data-label="${esc(rowLabel(r))}" title="${r.has_screen ? 'Show the saved screen' : ''}">
        <td class="name">${ticketCell(r)}</td>
        <td class="state"><span class="badge parked">parked</span>${columnBadge(r)}${when ? ` <span class="muted small" title="${esc(clock(r.parked_at))}">${esc(when)}</span>` : ''}
          ${r.session ? `<div class="branch-sm mono">${esc(r.session)}</div>` : ''}</td>
        <td>${r.session ? `<button type="button" class="btn tbtn" data-tparked="${esc(r.key)}">Transcript</button>` : ''}</td>
      </tr>`;
  }).join('');
}

function render(data) {
  last = data;
  const nowS = Date.now() / 1000;
  const c = data.counts || {};
  countsEl.innerHTML = ['working', 'idle', 'shell', 'program']
    .map((k) => `<span class="count"><span class="dot ${k}"></span>${c[k] ?? 0} ${k}</span>`)
    .join('');
  updatedEl.textContent = `tmux session ${data.session} · updated ${new Date(data.generated_at * 1000).toLocaleTimeString()}`;

  let windows = [...(data.windows || [])];
  if (onlyClaude.checked) windows = windows.filter((w) => w.state === 'working' || w.state === 'idle');
  windows.sort((a, b) => (RANK[a.state] ?? 9) - (RANK[b.state] ?? 9) || a.index - b.index);

  renderParked(data.parked || [], nowS);
  if (!windows.length) {
    rowsEl.innerHTML = '<tr><td colspan="4" class="muted">No windows.</td></tr>';
    return;
  }
  rowsEl.innerHTML = windows
    .map((w) => {
      const when = ago(w.last_activity_at, nowS);
      const pane = /^%\d+$/.test(w.pane || '') ? w.pane : '';
      return `
      <tr class="row-${esc(w.state)}${pane ? ' clickable' : ''}" data-pane="${esc(pane)}" data-label="${esc(rowLabel(w))}" title="${pane ? 'Show this tmux pane' : ''}">
        <td class="num muted">${esc(w.index)}</td>
        <td class="name">${ticketCell(w)}</td>
        <td class="state">${stateBadge(w)}${columnBadge(w)}${pane && (w.state === 'working' || w.state === 'idle') && w.worktree
          ? `<div><button type="button" class="btn tbtn" data-tpane="${esc(pane)}">Transcript</button></div>` : ''}</td>
        <td class="activity"><div class="line">${esc(w.last_activity)}</div>${when ? `<div class="muted small" title="${esc(clock(w.last_activity_at))}">${esc(when)}</div>` : ''}</td>
      </tr>`;
    })
    .join('');
}

function showWindows(data) {
  if (data && data.ok && !isNewer('windows', data)) return;
  if (!data || !data.ok) {
    errorEl.hidden = false;
    errorEl.textContent = `Could not load status: ${(data && data.error) || 'no answer'}`;
    return;
  }
  errorEl.hidden = true;
  render(data);
}

async function refresh() {
  try {
    const res = await apiFetch(API, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok && data.ok) data.ok = false;
    showWindows(data);
  } catch (e) {
    showWindows({ ok: false, error: e.message });
  }
}


// ---- account limits panel -------------------------------------------------
const limitRowsEl = document.querySelector('#limit-rows');
const limitsUpdatedEl = document.querySelector('#limits-updated');
const limitsErrorEl = document.querySelector('#limits-error');
const waitingEl = document.querySelector('#waiting');
const usageStripEl = document.querySelector('#usage-strip');

const ET = 'America/New_York';

function etTime(epochS) {
  if (!epochS) return '';
  return new Date(epochS * 1000).toLocaleString('en-US', {
    timeZone: ET, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
  }) + ' ET';
}

function until(epochS, nowS) {
  if (!epochS) return '';
  let s = Math.round(epochS - nowS);
  if (s <= 0) return 'now';
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `in ${d}d ${h}h`;
  if (h > 0) return `in ${h}h ${m}m`;
  return `in ${m}m`;
}

function fmtNum(n) {
  if (n === null || n === undefined) return null;
  return Number.isInteger(n) ? n.toLocaleString('en-US') : String(n);
}

function remainingText(w) {
  const r = fmtNum(w.remaining);
  const l = fmtNum(w.limit);
  if (r === null) return '<span class="muted">—</span>';
  if (w.unit === '%') return `${r}% left`;
  if (l === null) return `${r} left`;
  return `${r} / ${l}`;
}

function blockedBadge(b) {
  if (b === true) return '<span class="badge blocked">blocked</span>';
  if (b === false) return '<span class="badge ok">ok</span>';
  return '<span class="badge unknown">unknown</span>';
}

function renderLimits(data) {
  const nowS = Date.now() / 1000;
  limitsUpdatedEl.textContent = `updated ${new Date(data.generated_at * 1000).toLocaleTimeString('en-US', { timeZone: ET })} ET`;
  const out = [];
  for (const a of data.accounts || []) {
    const statusNote = a.status === 'stale' ? ' <span class="badge stale">stale</span>' : '';
    const asOf = a.as_of ? ` <span class="muted small">as of ${esc(etTime(a.as_of))}</span>` : '';
    const wins = (a.windows || []).map((w) => {
      const reset = w.reset_at
        ? `${esc(etTime(w.reset_at))} <span class="muted">${esc(until(w.reset_at, nowS))}</span>`
        : '<span class="muted">—</span>';
      return `<div class="lw">
        <div class="lw-label">${esc(w.label)}</div>
        <div class="lw-rem">${remainingText(w)}${w.note ? `<div class="muted small">${esc(w.note)}</div>` : ''}</div>
        <div class="lw-reset">${reset}</div>
        <div class="lw-blocked">${blockedBadge(w.blocked)}</div>
      </div>`;
    }).join('');
    const unknownRow = wins ? '' : `<div class="lw">
        <div class="lw-label muted">limit</div><div class="lw-rem muted">unknown</div>
        <div class="lw-reset muted">unknown</div><div class="lw-blocked">${blockedBadge(null)}</div></div>`;
    out.push(`<div class="lcard">
      <div class="lcard-head">
        <div><span class="lcard-name">${esc(a.name)}</span>${statusNote}${asOf}</div>
        <div class="muted small">${esc(a.api)}</div>
      </div>
      ${a.reason ? `<div class="reason small">${esc(a.reason)}</div>` : ''}
      <div class="lw lw-head muted small"><div>Window</div><div>Remaining / limit</div><div>Resets (ET)</div><div>Blocked</div></div>
      ${wins}${unknownRow}
      <div class="muted small src" title="${esc(a.source)}">source: ${esc(a.source)}</div>
    </div>`);
  }
  limitRowsEl.innerHTML = out.join('') || '<div class="muted pad">No accounts.</div>';

  waitingEl.innerHTML = (data.waiting || []).map((q) => {
    const cols = {};
    for (const it of q.items || []) cols[it.column || '?'] = (cols[it.column || '?'] || 0) + 1;
    const colTxt = Object.entries(cols).map(([k, v]) => `${v} in ${k}`).join(', ');
    const nums = (q.items || []).map((it) => `#${it.number}`).join(', ');
    const pickup = q.pickup_on === true ? 'on' : q.pickup_on === false ? 'off' : 'unknown';
    return `<div class="queue">
      <div class="panel-head queue-head"><h3>Waiting for a token reset</h3></div>
      ${q.count === null || q.count === undefined
        ? `<div><strong>unknown</strong> ${esc(q.label)} tickets <span class="reason small">${esc(q.snapshot_error || q.error || 'no board snapshot')}</span></div>`
        : `<div><strong>${esc(q.count)}</strong> ${esc(q.label)} ticket${q.count === 1 ? '' : 's'}${colTxt ? ` <span class="muted small">(${esc(colTxt)})</span>` : ''}</div>`}
      <div class="small">Pickup: <span class="badge ${pickup === 'on' ? 'ok' : 'idle'}">${esc(pickup)}</span> <span class="muted">${esc(q.pickup_why || '')}</span></div>
      ${q.reset_at ? `<div class="small">Weekly reset (${esc(q.reset_rule || '')}): ${esc(etTime(q.reset_at))} <span class="muted">${esc(until(q.reset_at, nowS))}</span></div>` : ''}
      ${q.window_opens_at && !q.pickup_on ? `<div class="small muted">Pickup window opens ${esc(etTime(q.window_opens_at))}</div>` : ''}
      ${nums ? `<details class="small"><summary class="muted">tickets</summary><div class="mono">${esc(nums)}</div></details>` : ''}
      ${q.snapshot_at ? `<div class="muted small">board snapshot ${esc(etTime(q.snapshot_at))}</div>` : ''}
    </div>`;
  }).join('');
}

function showLimits(data) {
  if (data && data.ok && !isNewer('limits', data)) return;
  if (!data || !data.ok) {
    limitsErrorEl.hidden = false;
    limitsErrorEl.textContent = `Could not load account limits: ${(data && data.error) || 'no answer'}`;
    return;
  }
  limitsErrorEl.hidden = true;
  usageStripEl.update(data);
  renderLimits(data);
}

async function refreshLimits() {
  try {
    const res = await apiFetch(LIMITS_API, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok && data.ok) data.ok = false;
    showLimits(data);
  } catch (e) {
    showLimits({ ok: false, error: e.message });
  }
}

// ---- server time and load averages (header, upper right) ---------------------------------
const UPTIME_API = '/status/api/uptime';
const uptimeEl = document.querySelector('#uptime');

// Drop an answer that is older than the one on screen (an HTTP answer can arrive after a
// newer push). key: the topic, for a pane its id.
const shownAt = new Map();
function isNewer(key, data) {
  const t = data && Number(data.generated_at);
  if (!Number.isFinite(t)) return true;
  if (t < (shownAt.get(key) || 0)) return false;
  shownAt.set(key, t);
  return true;
}

function showUptime(data) {
  uptimeEl.update(data);
}

async function refreshUptime() {
  try {
    const res = await apiFetch(UPTIME_API, { cache: 'no-store' });
    showUptime(await res.json());
  } catch { /* keep the last value */ }
}

onlyClaude.addEventListener('change', () => last && render(last));

// ---- modal: live pane, saved screen of a parked worker, Claude transcript -----------------
const PANE_API = '/status/api/pane';
const PARKED_SCREEN_API = '/status/api/parked-screen';
const TRANSCRIPT_API = '/status/api/transcript';
const PANE_REFRESH_MS = 2000;
const TRANSCRIPT_PAGE = 300;
const modalEl = document.querySelector('#pane-modal');
const paneTitleEl = document.querySelector('#pane-title');
const paneUpdatedEl = document.querySelector('#pane-updated');
const paneErrorEl = document.querySelector('#pane-error');
const paneScreenEl = document.querySelector('#pane-screen');
const transcriptEl = document.querySelector('#transcript');
const reloadBtn = document.querySelector('#pane-reload');
let view = null;       // {mode: 'pane'|'parked'|'transcript', id, query, label}
let viewSeq = 0;       // bumps on each open, so late answers for an old view are dropped
let paneTimer = null;
let tState = null;     // transcript paging: {start, total, session}

function showError(msg) {
  paneErrorEl.hidden = !msg;
  paneErrorEl.textContent = msg || '';
}

async function getJson(url) {
  const res = await apiFetch(url, { cache: 'no-store' });
  const data = await res.json();
  if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

async function loadScreen(first) {
  const v = view;
  const seq = viewSeq;
  if (!v || v.mode === 'transcript') return;
  try {
    const url = v.mode === 'pane'
      ? `${PANE_API}?id=${encodeURIComponent(v.id)}`
      : `${PARKED_SCREEN_API}?key=${encodeURIComponent(v.id)}`;
    const data = await getJson(url);
    if (seq !== viewSeq) return;
    showScreen(v, data, first);
  } catch (e) {
    if (seq === viewSeq) showError(`Could not load screen: ${e.message}`);
  }
}

function showScreen(v, data, first) {
  if (!data.ok) { showError(`Could not load screen: ${data.error || 'no answer'}`); return; }
  if (v.mode === 'pane' && !isNewer(`pane:${v.id}`, data)) return;
  {
    const el = paneScreenEl;
    const atBottom = first || el.scrollHeight - el.scrollTop - el.clientHeight < 8;
    el.innerHTML = data.html; // escaped HTML built by the server (ansiToHtml)
    if (atBottom) el.scrollTop = el.scrollHeight;
    showError('');
    paneUpdatedEl.textContent = v.mode === 'pane'
      ? `${v.id} · ${new Date(data.generated_at * 1000).toLocaleTimeString()}${data.truncated ? ' · truncated' : ''}`
      : `saved screen${data.parked_at ? ` · parked ${clock(data.parked_at)}` : ''}${data.truncated ? ' · newest part only' : ''}`;
  }
}

function fmtTs(ts) {
  const t = Date.parse(ts || '');
  return Number.isFinite(t) ? new Date(t).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit' }) : '';
}

function entryHtml(e) {
  const cut = e.cut ? `<div class="muted small">… ${esc(e.cut)} more characters not shown</div>` : '';
  const time = fmtTs(e.ts);
  if (e.kind === 'user' || e.kind === 'assistant') {
    return `<div class="tmsg ${e.kind}"><div class="tmeta">${e.kind === 'user' ? 'User' : 'Claude'}${time ? ` · ${esc(time)}` : ''}</div>`
      + `<div class="ttext">${esc(e.text)}</div>${cut}</div>`;
  }
  let summary;
  if (e.kind === 'tool_use') {
    const first = (e.text.match(/"(?:command|file_path|path|pattern|url|description|prompt)":\s*"((?:[^"\\]|\\.){0,120})/) || [])[1] || '';
    summary = `<span class="tname">${esc(e.name)}</span> <span class="muted">${esc(first)}</span>`;
  } else if (e.kind === 'tool_result') {
    const line = (e.text.split('\n').find((l) => l.trim()) || '').slice(0, 120);
    summary = `<span class="${e.error ? 'terr' : 'muted'}">${e.error ? 'error' : 'result'}</span> <span class="muted">${esc(line)}</span>`;
  } else {
    summary = `<span class="muted">system note</span> <span class="muted">${esc(e.text.slice(0, 100))}</span>`;
  }
  return `<details class="ttool ${esc(e.kind)}"><summary>${summary}${time ? ` <span class="muted small">${esc(time)}</span>` : ''}</summary>`
    + `<pre class="tpre">${esc(e.text)}</pre>${cut}</details>`;
}

async function loadTranscript(mode) {
  // mode: 'open' (newest page, scroll to bottom), 'older' (prepend a page), 'reload'
  const v = view;
  const seq = viewSeq;
  if (!v || v.mode !== 'transcript') return;
  const params = new URLSearchParams(v.query);
  params.set('limit', String(TRANSCRIPT_PAGE));
  if (mode === 'older' && tState) params.set('before', String(tState.start));
  try {
    const data = await getJson(`${TRANSCRIPT_API}?${params}`);
    if (seq !== viewSeq) return;
    showError('');
    const body = data.entries.map(entryHtml).join('');
    const more = data.start > 0
      ? `<div class="tmore"><button type="button" class="btn" id="t-older">Load older (${data.start} more)</button></div>` : '';
    if (mode === 'older') {
      const oldHeight = transcriptEl.scrollHeight;
      const oldTop = transcriptEl.scrollTop;
      const prev = transcriptEl.querySelector('.tmore');
      if (prev) prev.remove();
      transcriptEl.insertAdjacentHTML('afterbegin', more + body);
      transcriptEl.scrollTop = oldTop + (transcriptEl.scrollHeight - oldHeight);
      tState.start = data.start;
    } else {
      transcriptEl.innerHTML = more + (body || '<div class="muted pad">No messages.</div>');
      transcriptEl.scrollTop = transcriptEl.scrollHeight;
      tState = { start: data.start, total: data.total, session: data.session };
    }
    const kb = Math.round(data.size / 1024);
    paneUpdatedEl.textContent = `session ${data.session} · ${data.total} entries · ${kb} KB · updated ${clock(data.modified_at)}${data.capped ? ' · file over the size cap' : ''}`;
  } catch (e) {
    if (seq === viewSeq) showError(`Could not load transcript: ${e.message}`);
  }
}

function openView(v) {
  viewSeq += 1;
  view = v;
  tState = null;
  clearInterval(paneTimer);
  paneTimer = null;
  paneTitleEl.textContent = v.label || v.id;
  paneUpdatedEl.textContent = '';
  showError('');
  const isT = v.mode === 'transcript';
  paneScreenEl.hidden = isT;
  transcriptEl.hidden = !isT;
  reloadBtn.hidden = !isT;
  paneScreenEl.textContent = isT ? '' : 'Loading…';
  transcriptEl.innerHTML = isT ? '<div class="muted pad">Loading…</div>' : '';
  modalEl.hidden = false;
  document.body.classList.add('modal-open');
  if (isT) {
    loadTranscript('open');
  } else {
    loadScreen(true);
    if (v.mode === 'pane' && !wsLive) paneTimer = setInterval(() => loadScreen(false), PANE_REFRESH_MS);
  }
  wsSendPane();
}

function closePane() {
  viewSeq += 1;
  view = null;
  tState = null;
  clearInterval(paneTimer);
  paneTimer = null;
  wsSendPane();
  modalEl.hidden = true;
  paneScreenEl.textContent = '';
  transcriptEl.innerHTML = '';
  document.body.classList.remove('modal-open');
}

function rowClick(e) {
  if (e.target.closest('a')) return;               // the ticket link opens GitHub
  const tb = e.target.closest('button[data-tpane], button[data-tparked]');
  if (tb) {
    const tr = tb.closest('tr');
    const label = `Transcript: ${(tr && tr.dataset.label) || ''}`;
    if (tb.dataset.tpane) openView({ mode: 'transcript', id: tb.dataset.tpane, query: `pane=${encodeURIComponent(tb.dataset.tpane)}`, label });
    else openView({ mode: 'transcript', id: tb.dataset.tparked, query: `parked=${encodeURIComponent(tb.dataset.tparked)}`, label });
    return;
  }
  if (window.getSelection && String(window.getSelection())) return;   // text selection
  const tr = e.target.closest('tr');
  if (!tr) return;
  if (tr.dataset.pane) openView({ mode: 'pane', id: tr.dataset.pane, label: tr.dataset.label });
  else if (tr.dataset.parked && tr.classList.contains('clickable')) openView({ mode: 'parked', id: tr.dataset.parked, label: `${tr.dataset.label} (parked)` });
}

rowsEl.addEventListener('click', rowClick);
parkedRowsEl.addEventListener('click', rowClick);
transcriptEl.addEventListener('click', (e) => {
  if (e.target.closest('#t-older')) {
    e.target.disabled = true;
    loadTranscript('older');
  }
});
reloadBtn.addEventListener('click', () => loadTranscript('reload'));
document.querySelector('#pane-close').addEventListener('click', closePane);
modalEl.addEventListener('click', (e) => { if (e.target === modalEl) closePane(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && view) closePane(); });
// ---- live push over a WebSocket, with HTTP polling as the fallback ----------------------------
// While the socket is open the server pushes windows, limits, uptime, the open pane and (with
// the Boards view open) boards, each only when it changed. When the socket is down, the page
// polls the HTTP endpoints as before and tries the socket again with a growing delay.
const WS_URL = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/status/api/ws`;
let ws = null;
let wsLive = false;
let wsRetry = 0;
let wsRetryTimer = null;
let pollTimers = [];
let eventsEl = null;   // <swarm-events> while the events panel is open (see below)

// A new served build reloads the page (build-watch.ts, #528). The Boards view, the swimlane
// toggle and the events dock are in the URL and in localStorage. The rest of what the page
// shows is only in memory, so it is saved right before the reload and restored on the new
// page (page-state.ts): the picked board, the open pane or transcript, the toggles.
function pageState() {
  return {
    boardPick,
    view,
    onlyClaude: onlyClaude.checked,
    cols: Object.fromEntries(colOpen),
    events: eventsEl ? {
      screen: eventsEl.getAttribute('screen') === 'agents' ? 'agents' : 'events',
      skips: eventsEl.hasAttribute('skips'),
      height: document.documentElement.style.getPropertyValue('--events-h').trim(),
    } : undefined,
  };
}
const VERSION_URL = new URL('version.json', location.href).pathname;
const VERSION_POLL_MS = 60000;
const buildSeen = createBuildWatch({
  own: pageSha(document),
  reload: () => { saveState(pageStore, pageState()); location.reload(); },
  store: pageStore,
});
const checkBuild = () => checkVersionFile(VERSION_URL, buildSeen);

function wsSend(obj) {
  if (ws && wsLive) ws.send(JSON.stringify(obj));
}

function wsSendPane() {
  wsSend({ type: 'pane', id: view && view.mode === 'pane' ? view.id : null });
}

function wsSendBoards() {
  wsSend({ type: 'boards', on: !viewBoardsEl.hidden });
}

function setLinkState() {
  document.body.classList.toggle('live', wsLive);
  uptimeEl.link = wsLive ? 'live' : 'polling';
  if (eventsEl) eventsEl.live = wsLive;   // it subscribes again on a new socket, or polls
}

function startPolling() {
  if (pollTimers.length) return;
  pollTimers = [
    setInterval(refresh, REFRESH_MS),
    setInterval(refreshLimits, LIMITS_REFRESH_MS),
    setInterval(refreshUptime, REFRESH_MS),
    setInterval(checkBuild, VERSION_POLL_MS),
  ];
  if (view && view.mode === 'pane' && !paneTimer) paneTimer = setInterval(() => loadScreen(false), PANE_REFRESH_MS);
}

function stopPolling() {
  for (const t of pollTimers) clearInterval(t);
  pollTimers = [];
  clearInterval(paneTimer);
  paneTimer = null;
}

function onPush(m) {
  if (m.type === 'version') buildSeen(m.data.sha);
  else if (m.type === 'events' || m.type === 'agents') { if (eventsEl) eventsEl.update(m.type, m.data); }
  else if (m.type === 'windows') showWindows(m.data);
  else if (m.type === 'limits') showLimits(m.data);
  else if (m.type === 'uptime') showUptime(m.data);
  else if (m.type === 'pane') {
    if (view && view.mode === 'pane' && view.id === m.id) showScreen(view, m.data, false);
  } else if (m.type === 'boards') showBoardsData(m.data);
}

function connectWs() {
  clearTimeout(wsRetryTimer);
  let s;
  try { s = new WebSocket(WS_URL); } catch { scheduleWs(); return; }
  ws = s;
  s.onopen = () => {
    if (ws !== s) return;
    wsLive = true;
    wsRetry = 0;
    stopPolling();
    setLinkState();
    wsSendPane();
    wsSendBoards();
    checkBuild();   // also when the server is an older one that does not push the version
  };
  s.onmessage = (ev) => {
    if (ws !== s) return;
    let m;
    try { m = JSON.parse(ev.data); } catch { return; }
    if (m && m.data) onPush(m);
  };
  s.onclose = () => {
    if (ws !== s) return;
    ws = null;
    wsLive = false;
    setLinkState();
    startPolling();
    scheduleWs();
    checkBuild();   // the socket drops when a deploy restarts the server
  };
}

function scheduleWs() {
  clearTimeout(wsRetryTimer);
  const delay = Math.min(30000, 1000 * 2 ** wsRetry) * (0.5 + Math.random() / 2);
  wsRetry = Math.min(wsRetry + 1, 5);
  wsRetryTimer = setTimeout(connectWs, delay);
}

// first paint over HTTP, then live push (or polling when the socket cannot open)
refresh();
refreshLimits();
refreshUptime();
setLinkState();

// ---- Boards view: kanban grid per project board (read-only; pushed while open, else loaded on open) ----
// Every open board of the org, under its short label (tangentswarm #512). "All boards" has two
// layouts (board-lanes.ts): swimlanes, or one set of columns with a board tag on each card.
const BOARDS_API = '/status/api/boards';
const COLLAPSED_BY_DEFAULT = new Set(['Done', 'Canceled']);
const boardTabsEl = document.querySelector('#board-tabs');
const boardsEl = document.querySelector('#boards');
const boardsStatusEl = document.querySelector('#boards-status');
const boardsErrorEl = document.querySelector('#boards-error');
const viewBoardsEl = document.querySelector('#view-boards');
const viewWindowsEl = document.querySelector('#view-windows');
const windowsMetaEl = document.querySelector('#windows-meta');
let boardsData = null;
let boardsLoading = false;
let boardPick = restored.boardPick || 'all';
const ALL = 'all';   // the column-state key of the shared columns of "All boards"
const swimlanesEl = document.querySelector('#swimlanes');
const swimlanesWrapEl = document.querySelector('#swimlanes-wrap');
let swimlanes = readSwimlanes((() => { try { return localStorage; } catch { return null; } })());
const colOpen = new Map(Object.entries(restored.cols || {}));   // `${board}:${column}` -> true/false (user choice)

function isOpen(board, col) {
  const k = `${board}:${col}`;
  return colOpen.has(k) ? colOpen.get(k) : !COLLAPSED_BY_DEFAULT.has(col);
}

function cardHtml(c, tag = null) {
  const repo = (c.repo || '').split('/').pop();
  const ref = c.number ? `${repo}#${c.number}` : 'draft';
  const kind = c.kind === 'pr' ? (c.draft ? 'draft PR' : 'PR') : c.kind === 'issue' ? 'issue' : 'note';
  const closed = c.state && c.state !== 'OPEN' ? ` <span class="muted small">${esc(c.state.toLowerCase())}</span>` : '';
  const href = safeUrl(c.url);
  const title = href
    ? `<a class="tlink" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(c.title || '(no title)')}</a>`
    : esc(c.title || '(no title)');
  let worker = '';
  if (c.worker && c.worker.kind === 'live') {
    worker = `<span class="badge ${esc(c.worker.state)}" title="${esc(c.worker.window)}">${esc(c.worker.state === 'working' || c.worker.state === 'idle' ? c.worker.state : 'live')}</span>`;
  } else if (c.worker && c.worker.kind === 'parked') {
    worker = `<span class="badge parked" title="${esc(c.worker.window)}">parked</span>`;
  }
  const labels = (c.labels || []).map((l) => `<span class="lbl lbl-${esc(l)}">${esc(l)}</span>`).join('');
  return `<div class="kcard kind-${esc(c.kind)}">
    <div class="kref">${tag ? `<span class="btag" title="${esc(tag.name)}">${esc(tag.label)}</span> ` : ''}<span class="mono">${esc(ref)}</span> <span class="kkind">${esc(kind)}</span>${closed}${worker ? ` ${worker}` : ''}</div>
    <div class="ktitle">${title}</div>
    ${labels ? `<div class="klabels">${labels}</div>` : ''}
  </div>`;
}

function boardHtml(b) {
  const by = new Map(b.columns.map((c) => [c, []]));
  for (const c of b.cards) (by.get(c.status) || by.set(c.status, []).get(c.status)).push(c);
  const head = boardHead(b);
  const cols = b.columns.map((col) => {
    const cards = by.get(col) || [];
    const open = isOpen(boardKeyOf(b), col) && cards.length > 0;
    const empty = cards.length === 0;
    return `<div class="kcol${open ? '' : ' closed'}${empty ? ' empty' : ''}">
      <button type="button" class="khead" data-board="${esc(boardKeyOf(b))}" data-col="${esc(col)}" ${empty ? 'disabled' : ''}
        title="${empty ? '' : open ? 'Collapse' : 'Expand'}"><span>${esc(col)}</span> <span class="kcount">${esc(cards.length)}</span></button>
      ${open ? `<div class="kcards">${cards.map((c) => cardHtml(c)).join('')}</div>` : ''}
    </div>`;
  }).join('');
  return `<div class="board">${head}<div class="kanban">${cols}</div></div>`;
}

// A board the swarm does not run: shown, but the swarm moves no card on it.
const READ_ONLY = (b) => (b.swarm === false
  ? '<span class="lbl" title="The swarm does not run this board. It is shown read-only.">read-only</span> ' : '');

// The shared column heads of "All boards": one open/closed state for all lanes.
function sharedHeads(s) {
  return s.columns.map((col, i) => {
    const n = s.counts[i];
    const open = isOpen(ALL, col) && n > 0;
    return { col, n, open, cls: `kcol${open ? '' : ' closed'}${n ? '' : ' empty'}` };
  });
}

function headButton(h) {
  return `<button type="button" class="khead" data-board="${ALL}" data-col="${esc(h.col)}" ${h.n ? '' : 'disabled'}
    title="${h.n ? (h.open ? 'Collapse' : 'Expand') : ''}"><span>${esc(h.col)}</span> <span class="kcount">${esc(h.n)}</span></button>`;
}

// The boards that could not be read, above the shared grid.
function boardNotes(boards) {
  const bad = boards.filter((b) => b.error);
  return bad.length ? `<div class="bnotes">${bad.map((b) =>
    `<span class="reason small"><span class="btag" title="${esc(boardName(b))}">${esc(boardLabel(b))}</span> ${esc(b.error)}</span>`).join('')}</div>` : '';
}

// Swimlanes on: one lane per board across the shared status columns.
function lanesHtml(boards) {
  const s = shared(boards);
  const heads = sharedHeads(s);
  const top = `<div class="lane lane-top"><div class="lname"></div>${heads.map((h) => `<div class="${h.cls}">${headButton(h)}</div>`).join('')}</div>`;
  const lanes = s.lanes.map((l) => {
    const b = l.board;
    const link = safeUrl(b.url);
    const name = `<span class="lanelabel" title="${esc(l.tag.name)}">${esc(l.tag.label)}</span>`;
    const cells = heads.map((h, i) => {
      const cards = l.cells[i];
      const body = h.open ? cards.map((c) => cardHtml(c)).join('') : (cards.length ? `<span class="kcount">${esc(cards.length)}</span>` : '');
      return `<div class="${h.cls} lcell"><div class="kcards">${body}</div></div>`;
    }).join('');
    return `<div class="lane" data-lane="${esc(l.tag.key)}"><div class="lname">${link ? `<a class="tlink" href="${esc(link)}" target="_blank" rel="noopener noreferrer">${name}</a>` : name}
      <span class="muted small">${esc(l.count)} ${l.count === 1 ? 'card' : 'cards'}</span>${READ_ONLY(b)}</div>${cells}</div>`;
  }).join('');
  return `<div class="board">${boardNotes(boards)}<div class="lanes">${top}${lanes}</div></div>`;
}

// Swimlanes off: all cards in one set of columns, each card tagged with its board.
function mergedHtml(boards) {
  const s = shared(boards);
  const cells = merged(s);
  const cols = sharedHeads(s).map((h, i) => `<div class="${h.cls}">${headButton(h)}
    ${h.open ? `<div class="kcards">${cells[i].map((c) => cardHtml(c, c.board)).join('')}</div>` : ''}</div>`).join('');
  return `<div class="board">${boardNotes(boards)}<div class="kanban merged">${cols}</div></div>`;
}

function boardHead(b) {
  const when = b.fetched_at ? `board read ${clock(b.fetched_at)}` : 'board not read yet';
  const snap = b.snapshot_at ? ` · swarm snapshot ${clock(b.snapshot_at)}` : '';
  const link = safeUrl(b.url);
  return `<div class="bhead"><h2>${link ? `<a class="tlink" href="${esc(link)}" target="_blank" rel="noopener noreferrer">` : ''}<span title="${esc(boardName(b))}">${esc(boardLabel(b))}</span>: ${esc(b.title)}${link ? '</a>' : ''}</h2>
    ${READ_ONLY(b)}<span class="muted small">${esc((b.repos || []).join(', '))} · ${esc(b.cards.length)} cards · ${esc(when + snap)}</span>
    ${b.error ? `<span class="reason small">${esc(b.error)}</span>` : ''}</div>`;
}

function renderBoards() {
  const d = boardsData;
  if (!d) return;
  const tabs = [...d.boards.map((b) => [boardKeyOf(b), boardLabel(b), boardName(b)]), ['all', 'All boards', 'Every board']];
  if (!tabs.some(([k]) => k === boardPick)) boardPick = 'all';
  boardTabsEl.innerHTML = tabs.map(([k, label, name]) =>
    `<button type="button" class="vtab${k === boardPick ? ' on' : ''}" data-board-tab="${esc(k)}" title="${esc(name)}">${esc(label)}</button>`).join('');
  const all = boardPick === 'all';
  swimlanesWrapEl.hidden = !all;
  swimlanesEl.checked = swimlanes;
  const shown = all ? d.boards : d.boards.filter((b) => boardKeyOf(b) === boardPick);
  const x = boardsEl.scrollLeft;
  const html = !shown.length ? '' : !all ? shown.map(boardHtml).join('') : swimlanes ? lanesHtml(shown) : mergedHtml(shown);
  boardsEl.innerHTML = html || '<div class="muted pad">No boards.</div>';
  boardsEl.scrollLeft = x;
  const paused = d.paused_until ? ` · GitHub board reads paused until ${new Date(d.paused_until * 1000).toLocaleTimeString()}` : '';
  boardsStatusEl.textContent = `loaded ${new Date(d.generated_at * 1000).toLocaleTimeString()} · server cache ${Math.round(d.ttl_s / 60)} min${paused}`;
}

async function loadBoards() {
  if (boardsLoading) return;
  boardsLoading = true;
  boardsStatusEl.textContent = 'loading…';
  try {
    const res = await apiFetch(BOARDS_API, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    showBoardsData(data);
  } catch (e) {
    boardsErrorEl.hidden = false;
    boardsErrorEl.textContent = `Could not load boards: ${e.message}`;
    boardsStatusEl.textContent = '';
  } finally {
    boardsLoading = false;
  }
}

function showBoardsData(data) {
  if (data && data.ok && !isNewer('boards', data)) return;
  if (!data || !data.ok) {
    boardsErrorEl.hidden = false;
    boardsErrorEl.textContent = `Could not load boards: ${(data && data.error) || 'no answer'}`;
    return;
  }
  boardsErrorEl.hidden = true;
  boardsData = data;
  renderBoards();
}

function showView(v) {
  const boards = v === 'boards';
  viewBoardsEl.hidden = !boards;
  viewWindowsEl.hidden = boards;
  windowsMetaEl.hidden = boards;
  for (const b of document.querySelectorAll('.views .vtab')) b.classList.toggle('on', b.dataset.view === v);
  if (location.hash !== (boards ? '#boards' : '')) history.replaceState(null, '', boards ? '#boards' : location.pathname + location.search);
  if (boards && !boardsData && !wsLive) loadBoards();
  wsSendBoards();
}

document.querySelector('.views').addEventListener('click', (e) => {
  const b = e.target.closest('[data-view]');
  if (b) showView(b.dataset.view);
});
boardTabsEl.addEventListener('click', (e) => {
  const b = e.target.closest('[data-board-tab]');
  if (b) { boardPick = b.dataset.boardTab; renderBoards(); }
});
boardsEl.addEventListener('click', (e) => {
  const h = e.target.closest('button.khead');
  if (!h || h.disabled) return;
  const k = `${h.dataset.board}:${h.dataset.col}`;
  colOpen.set(k, !isOpen(h.dataset.board, h.dataset.col));
  renderBoards();
});
swimlanesEl.addEventListener('change', () => {
  swimlanes = swimlanesEl.checked;
  try { writeSwimlanes(localStorage, swimlanes); } catch { /* no storage: the state lasts until the reload */ }
  renderBoards();
});
document.querySelector('#boards-reload').addEventListener('click', loadBoards);
showView(location.hash === '#boards' ? 'boards' : 'windows');

// ---- events panel (#508): <swarm-events> in a split view at the bottom, or in its own window ----
// It shares this page's socket (the link below). ?panel=events is the pop-up: only the panel.
const EVENTS_KEY = 'swarm-events-dock';
const eventsDockEl = document.querySelector('#events-dock');
const eventsToggleEl = document.querySelector('#events-toggle');
const eventsOnly = new URLSearchParams(location.search).get('panel') === 'events';
const eventsLink = { get live() { return wsLive; }, send: wsSend };

function storeEvents(v) {
  try { localStorage.setItem(EVENTS_KEY, v); } catch { /* private mode */ }
}

let restoredEvents = restored.events || null;

function openEvents() {
  if (eventsEl) return;
  eventsEl = document.createElement('swarm-events');
  if (eventsOnly) eventsEl.setAttribute('no-popout', '');
  eventsEl.link = eventsLink;
  eventsDockEl.append(eventsEl);
  eventsDockEl.hidden = false;
  if (restoredEvents) {   // the panel as it was before the reload for a new build; one time
    if (restoredEvents.screen) eventsEl.setAttribute('screen', restoredEvents.screen);
    if (restoredEvents.skips) eventsEl.setAttribute('skips', '');
    if (restoredEvents.height) document.documentElement.style.setProperty('--events-h', restoredEvents.height);
    restoredEvents = null;
  }
  document.body.classList.add('events-open');
  eventsToggleEl.classList.add('on');
  if (!eventsOnly) storeEvents('open');
}

function closeEvents() {
  if (eventsOnly) { window.close(); return; }
  if (!eventsEl) return;
  eventsEl.remove();   // it unsubscribes when it leaves the page
  eventsEl = null;
  eventsDockEl.hidden = true;
  document.body.classList.remove('events-open');
  eventsToggleEl.classList.remove('on');
  storeEvents('');
}

eventsToggleEl.addEventListener('click', () => (eventsEl ? closeEvents() : openEvents()));
eventsDockEl.addEventListener('panel-close', closeEvents);
eventsDockEl.addEventListener('popout', () => {
  const url = `${location.pathname}?panel=events`;
  const w = window.open(url, 'swarm-events', 'popup,width=1200,height=760');
  if (w) closeEvents();
});
eventsDockEl.addEventListener('open-pane', (e) => {
  const d = e.detail || {};
  if (d.pane) openView({ mode: 'pane', id: d.pane, label: d.label || d.pane });
});
document.querySelector('#events-grip').addEventListener('pointerdown', (e) => {
  e.preventDefault();
  const grip = e.target;
  grip.setPointerCapture(e.pointerId);
  const move = (ev) => {
    const h = Math.max(120, Math.min(window.innerHeight - 80, window.innerHeight - ev.clientY));
    document.documentElement.style.setProperty('--events-h', `${h}px`);
  };
  const up = () => {
    grip.removeEventListener('pointermove', move);
    grip.removeEventListener('pointerup', up);
  };
  grip.addEventListener('pointermove', move);
  grip.addEventListener('pointerup', up);
});
if (eventsOnly) {
  document.body.classList.add('events-only');
  document.title = 'Swarm events';
}
if (eventsOnly || (() => { try { return localStorage.getItem(EVENTS_KEY) === 'open'; } catch { return false; } })()) openEvents();
if (restored.view && !eventsOnly) openView(restored.view);
connectWs();
