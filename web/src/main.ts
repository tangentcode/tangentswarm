import './style.css';
import './server-clock.ts';
import './server-load.ts';
import './host-bars.ts';
import './usage-strip.ts';
import './merged-chart.ts';
import './swarm-events.ts';
import { SHELL_HTML } from './shell.ts';
import { checkVersionFile, createBuildWatch, pageSha } from './build-watch.ts';
import { fmtDayTime, fmtStamp, fmtTime, onDisplayTz } from './display-tz.ts';
import { capacityLine } from './capacity.ts';
import { saveState, takeState } from './page-state.ts';
import { apiFetch } from './site-login.ts';
import { workerBadge } from './worker-badge.ts';
import { isFrozen, labelHtml } from './label-pill.ts';
import { WINDOW_PREFIX } from '../server/worker-index.mts';
import { effectiveStatus, toneAttr } from './status-tone.ts';
import { iconHtml, iconRefs, isNeedsInput, paintIcons, refOf, retarget, workersOf } from './worker-icon.ts';
import { indicator, indicatorHtml, missingText, mqTarget } from './merge-queue.ts';
import { heldHtml, launchIndicator } from './launch-status.ts';
import './ci-badges.ts';
import { fitBoards, watchBoardsFit } from './boards-fit.ts';
import { ALL_PICK, clickPick, isAll, normalizePick, pickHas, startPick, tabOn, writePickParam } from './board-pick.ts';
import { boardKeyOf, boardLabel, boardName, columnOrder, merged, readSwimlanes, shared, writeSwimlanes } from './board-lanes.ts';
import { createCues, cueKey, cueTip } from './move-cue.ts';
import { ageCell, createdCell, buildTable, sortStale, clickLabel, clickSolo, clickSort, refreshSessions, sessionsStale, historyHtml, inputMarks, latestRequest, popoverHtml, prStatuses, readTableOpts, rowByKey, rowKeys, soloLabel, TABLE_KEY, tableHtml, toggleHidden, whyKey, writeTableOpts } from './table-view.ts';
import { createWhyCache } from './why-cache.ts';
import { createReplies, replyTarget } from './needs-input-reply.ts';
import { createModalHistory, startView, viewHash } from './modal-history.ts';
import { fromLegacy, nextTab, pickTab, toggleState, transcriptQuery } from './view-tabs.ts';
import { markdownHtml } from './markdown.ts';
import { clickFilter } from './hist-timeline.ts';
import { wireViewMenu } from './view-menu.ts';
import { wireTableHelp } from './table-help.ts';
import { wireLongPress } from './long-press.ts';
import { wireColHover } from './col-hover.ts';
import { placeBarItems as placeBar } from './bar-place.ts';
import { drawBoards, fallbackNote, gsLoader, readPetri, writePetri } from './petri-board.ts';
import { createMergeQueue } from './merge-queue-modal.ts';
import { createMergedHistory } from './merged-history.ts';

const REFRESH_MS = 5000;
const API = "/status/api/windows"; // absolute, so the page works at / and at /status/
const LIMITS_API = "/status/api/limits";
const LIMITS_REFRESH_MS = 60000; // the server caches limits for 60 s

const app = document.querySelector('#app');
app.innerHTML = SHELL_HTML;

const rowsEl = document.querySelector('#rows');
const parkedRowsEl = document.querySelector('#parked-rows');
const parkedCountEl = document.querySelector('#parked-count');
const countsEl = document.querySelector('#counts');
const capacityEl = document.querySelector('#capacity');
const agentsActiveEl = document.querySelector('#agents-active');
const updatedEl = document.querySelector('#updated');
const errorEl = document.querySelector('#error');
const onlyClaude = document.querySelector('#only-claude');
// What the page showed before it reloaded itself for a new build (page-state.ts, #528).
const pageStore = (() => { try { return sessionStorage; } catch { return null; } })();
const restored = takeState(pageStore) || {};
if (typeof restored.onlyClaude === 'boolean') onlyClaude.checked = restored.onlyClaude;
let last = null;
let lastWorkers = null;   // the worker index of last (#639), made when first asked for

// The worker of each ticket (#639): the index of the newest windows snapshot, null until one came.
function workersNow() {
  if (!last) return null;
  if (!lastWorkers) lastWorkers = workersOf(last);
  return lastWorkers;
}

const RANK = { working: 0, limit: 1, idle: 2, program: 3, shell: 4 };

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
  return fmtDayTime(unixS * 1000);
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
      <tr class="row-parked${r.has_screen || r.transcript_session ? ' clickable' : ''}" data-parked="${esc(r.key)}" data-label="${esc(rowLabel(r))}" title="${r.transcript_session ? 'Show the transcript' : r.has_screen ? 'Show the saved screen' : ''}">
        <td class="name">${ticketCell(r)}</td>
        <td class="state"><span class="badge parked">parked</span>${columnBadge(r)}${when ? ` <span class="muted small" title="${esc(clock(r.parked_at))}">${esc(when)}</span>` : ''}
          ${r.session ? `<div class="branch-sm mono">${esc(r.session)}</div>` : ''}</td>
        <td>${r.transcript_session ? `<button type="button" class="btn tbtn" data-tparked="${esc(r.key)}">Transcript</button>` : ''}</td>
      </tr>`;
  }).join('');
}

function render(data) {
  last = data;
  lastWorkers = null;
  workersChanged();
  const nowS = Date.now() / 1000;
  const c = data.counts || {};
  countsEl.innerHTML = ['working', 'idle', 'shell', 'program']
    .map((k) => `<span class="count"><span class="dot ${k}"></span>${c[k] ?? 0} ${k}</span>`)
    .join('');
  const cap = capacityLine(data.capacity);
  capacityEl.textContent = cap.text;
  capacityEl.className = `capacity ${cap.cls}`;
  updatedEl.textContent = `tmux session ${data.session} · updated ${fmtTime(data.generated_at * 1000)}`;

  let windows = [...(data.windows || [])];
  if (onlyClaude.checked) windows = windows.filter((w) => w.state === 'working' || w.state === 'idle' || w.state === 'limit');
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
        <td class="state">${stateBadge(w)}${columnBadge(w)}${pane && w.transcript_session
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
  mqChanged();
  paintLaunch();
  paintFullCi();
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


// ---- the merged-PRs chart under the usage strip (#723) ------------------------------------
// /status/api/merged reads only the local events DB (the server caches it for 60 s), so a load
// never spends GitHub quota. Read again each MERGED_MS while the page is visible.
const MERGED_API = '/status/api/merged';
const MERGED_MS = 60000;
const mergedEl = document.querySelector('#merged-chart');
let mergedLoading = false;
// The list of the merged PRs by board (#1074, merged-history.ts): a click on the chart's total
// opens or closes it. Its range is the Done window of the Table view, in every view.
const mergedHistory = createMergedHistory(app, {
  fetch: apiFetch,
  days: () => tableOpts.doneDays,
  // Escape is for what is over the list: the worker pane, the event history, the Merge Queue
  covered: () => !!(view || hist.key || mergeQueue.isOpen()),
  onToggle: (open) => mergedEl.setHistoryOpen(open),
  opener: () => mergedEl.querySelector('[data-act="history"]'),
  // the head of the table, with the Done dropdown, wherever that is in it (#1070)
  below: () => (tableEl.hidden ? null : tableEl.querySelector('thead, .tv-headbar')),
});
mergedEl.addEventListener('merged-history', () => mergedHistory.toggle());
async function loadMerged() {
  if (mergedLoading || !mergedEl) return;
  mergedLoading = true;
  try {
    const res = await apiFetch(MERGED_API, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok && data.ok) data.ok = false;
    mergedEl.update(data);
    mergedHistory.refresh();   // does nothing while the list is closed
  } catch (e) {
    mergedEl.fail(e.message);
  } finally { mergedLoading = false; }
}
loadMerged();
setInterval(() => { if (!document.hidden) loadMerged(); }, MERGED_MS);
document.addEventListener('visibilitychange', () => { if (!document.hidden) loadMerged(); });

// ---- account limits: the usage strip at the top (tangentswarm #548: no side panel) --------
const usageStripEl = document.querySelector('#usage-strip');

function showLimits(data) {
  if (data && data.ok && !isNewer('limits', data)) return;
  if (!data || !data.ok) {
    usageStripEl.fail((data && data.error) || 'no answer');
    return;
  }
  usageStripEl.update(data);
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

// ---- server time (app bar) and load (header) -----------------------------------------
const UPTIME_API = '/status/api/uptime';
const uptimeEl = document.querySelector('#uptime');
const loadEl = document.querySelector('#load');
const hostBarsEl = document.querySelector('#host-bars');   // RAM and disk (#1044)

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
  loadEl.update(data);
  hostBarsEl.update(data);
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
const paneTabsEl = document.querySelector('#pane-tabs');
// {mode: 'pane'|'parked'|'worker'|'mq', id, label, target, tab, shown}. tab: the user's choice of
// the Live / Transcript toggle, if any; shown: the side on screen (view-tabs.ts, #896).
let view = null;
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

// The screen that a view shows: its pane or parked screen. A worker view (#639, the worker icon
// of the Table view and the board cards) shows the screen of the ticket's worker, its target:
// null while the ticket has no worker.
function screenOf(v) {
  if (!v) return null;
  if (v.mode === 'worker' || v.mode === 'mq') return v.target || null;
  return v.mode === 'pane' || v.mode === 'parked' ? { mode: v.mode, id: v.id } : null;
}
// The pane to refresh: none while the transcript is on screen.
const paneOf = (v) => { if (v && v.shown === 'transcript') return null; const s = screenOf(v); return s && s.mode === 'pane' ? s.id : null; };

async function loadScreen(first) {
  const v = view;
  const seq = viewSeq;
  const s = screenOf(v);
  if (!s) return;
  try {
    const url = s.mode === 'pane'
      ? `${PANE_API}?id=${encodeURIComponent(s.id)}`
      : `${PARKED_SCREEN_API}?key=${encodeURIComponent(s.id)}`;
    const data = await getJson(url);
    if (seq !== viewSeq) return;
    showScreen(v, data, first);
  } catch (e) {
    if (seq === viewSeq) showError(`Could not load screen: ${e.message}`);
  }
}

function showScreen(v, data, first) {
  if (!data.ok) { showError(`Could not load screen: ${data.error || 'no answer'}`); return; }
  const s = screenOf(v);
  if (!s) return;
  if (s.mode === 'pane' && !isNewer(`pane:${s.id}`, data)) return;
  {
    const el = paneScreenEl;
    const atBottom = first || el.scrollHeight - el.scrollTop - el.clientHeight < 8;
    el.innerHTML = data.html; // escaped HTML built by the server (ansiToHtml)
    if (atBottom) el.scrollTop = el.scrollHeight;
    showError('');
    paneUpdatedEl.textContent = s.mode === 'pane'
      ? `${s.id} · ${fmtTime(data.generated_at * 1000)}${data.truncated ? ' · truncated' : ''}`
      : `saved screen${data.parked_at ? ` · parked ${clock(data.parked_at)}` : ''}${data.truncated ? ' · newest part only' : ''}`;
  }
}

function fmtTs(ts) {
  return fmtStamp(Date.parse(ts || ''));
}

function entryHtml(e) {
  const cut = e.cut ? `<div class="muted small">… ${esc(e.cut)} more characters not shown</div>` : '';
  const time = fmtTs(e.ts);
  if (e.kind === 'user' || e.kind === 'assistant') {
    return `<div class="tmsg ${e.kind}"><div class="tmeta">${e.kind === 'user' ? 'User' : 'Claude'}${time ? ` · ${esc(time)}` : ''}</div>`
      + `<div class="ttext">${markdownHtml(e.text)}</div>${cut}</div>`;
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
  if (!v || v.shown !== 'transcript') return;
  const params = new URLSearchParams(transcriptQuery(screenOf(v)));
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
  v = fromLegacy(v);
  // A worker view finds its worker now (#639): the pane, the parked screen, or none yet.
  if (v.mode === 'worker') v = { ...v, target: retarget(workersNow(), v.id, null).target };
  if (v.mode === 'mq') v = { ...v, target: mqTarget(mqNow()) };   // #779: the merge-queue window
  // the Merge Queue runner is no worker: it has no transcript side
  v = { ...v, shown: v.mode === 'mq' ? 'screen' : pickTab(v.tab, last, screenOf(v)) };
  view = v;
  tState = null;
  clearInterval(paneTimer);
  paneTimer = null;
  paneTitleEl.textContent = v.label || v.id;
  paneUpdatedEl.textContent = '';
  showError('');
  const isT = v.shown === 'transcript';
  paintTabs();
  paneScreenEl.hidden = isT;
  transcriptEl.hidden = !isT;
  reloadBtn.hidden = !isT;
  const none = (v.mode === 'worker' || v.mode === 'mq') && !v.target;
  paneScreenEl.textContent = isT ? '' : none ? (v.mode === 'mq' ? missingText(mqNow(), !!last) : noWorkerText(v)) : 'Loading…';
  if (none) paneUpdatedEl.textContent = !last ? 'loading the windows…' : v.mode === 'mq' ? 'no window' : 'no worker yet';
  transcriptEl.innerHTML = isT ? '<div class="muted pad">Loading…</div>' : '';
  modalEl.hidden = false;
  document.body.classList.add('modal-open');
  if (isT) {
    loadTranscript('open');
  } else {
    loadScreen(true);
    if (paneOf(v) && !wsLive) paneTimer = setInterval(() => loadScreen(false), PANE_REFRESH_MS);
  }
  wsSendPane();
  modalHist.opened();   // one Back entry for the modal; a retarget of an open modal adds none (#655)
}

// The Live / Transcript toggle in the head of the popup (#896).
function paintTabs() {
  const t = toggleState(view.shown, last, view.mode === 'mq' ? null : screenOf(view));
  paneTabsEl.hidden = t.hidden;
  for (const b of paneTabsEl.querySelectorAll('button')) {
    const on = b.dataset.tab === view.shown;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
    if (b.dataset.tab === 'screen') b.textContent = t.screen;
  }
}

// A new snapshot: the toggle comes or goes, and a popup with no choice of the user follows its
// window (the transcript after /exit, the live screen when Claude runs again).
function tabsChanged() {
  if (!view || view.mode === 'mq') return;
  if (nextTab(view.tab, view.shown, last, screenOf(view)) !== view.shown) openView(view);
  else paintTabs();
}

function noWorkerText(v) {
  if (String(v.id).startsWith(WINDOW_PREFIX)) return 'This tmux window is not open any more.';   // #895
  return `No worker yet for ${(v.label || '').replace(/^Worker: /, '') || 'this ticket'}.\n\n`
    + 'No Claude runs for it and no parked session is recorded. This popup shows the live screen of\n'
    + 'its worker as soon as the swarm starts one.';
}

// A new windows snapshot (#639): paint the worker icons again, and point an open worker view at
// the worker of its ticket when that changed (a worker started, parked or went away).
function workersChanged() {
  const idx = workersNow();
  // by id, not the consts of the Boards view below: a snapshot can come before they are set
  for (const id of ['#table-view', '#boards']) { const el = document.querySelector(id); if (el) paintIcons(el, idx); }
  resortTable();
  if (!view || view.mode !== 'worker') { tabsChanged(); return; }
  const r = retarget(idx, view.id, view.target || null);
  if (r.changed) openView(view);   // it keeps the user's choice of the toggle
  else if (!r.target) paneUpdatedEl.textContent = 'no worker yet';
  else tabsChanged();
}

// ---- the Merge Queue button and indicator (#779) --------------------------------------------
// The status of the local Merge Queue / Merging runner comes with each windows snapshot
// (merge_queue). The indicator is painted on each snapshot and on an age tick; the button (or
// the indicator) opens the runner's tmux window in this modal, and follows it to a new pane.
const MQ_TICK_MS = 30000;
const mqOpenEl = document.querySelector('#mq-open');
const mqStatusEl = document.querySelector('#mq-status');
const MQ_LABEL = 'Merge Queue (local Merging runner)';
const mqNow = () => (last && last.merge_queue) || null;

function paintMq() {
  const mq = mqNow();
  const at = Date.now();
  mqStatusEl.innerHTML = indicatorHtml(mq, at);
  // #799: the tooltip has the detail: the suites, the total time in Merging and the step age
  const s = indicator(mq, at);
  const tip = s && mqStatusEl.querySelector('.mq-text') ? `${s.title}. Click to see its screen.` : '';
  mqStatusEl.title = tip;
  mqStatusEl.hidden = !mqStatusEl.innerHTML;
}

function mqChanged() {
  paintMq();
  if (!view || view.mode !== 'mq') return;
  const target = mqTarget(mqNow());
  const was = view.target ? view.target.id : '';
  if ((target ? target.id : '') !== was) openView({ mode: 'mq', id: 'merge-queue', label: MQ_LABEL });
}

// tangentswarm #781: the button and the indicator open the Merge Queue modal (merge-queue-modal.ts):
// the ordered queue on the left and this runner window's live pane on the right.
function openMq() {
  mergeQueue.open();
}
mqOpenEl.addEventListener('click', openMq);
mqStatusEl.addEventListener('click', openMq);
mqStatusEl.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openMq(); } });
setInterval(() => { if (!document.hidden) paintMq(); }, MQ_TICK_MS);

// ---- the launcher: the start headroom and the held launches (#904) ----------------------------
const launchHeldEl = document.querySelector('#launch-held');
let heldDrawn = '';

function paintLaunch() {
  const s = launchIndicator(last && last.launcher, last && last.capacity);
  agentsActiveEl.hidden = !s;
  agentsActiveEl.className = `launch-status ${s ? s.cls : ''}`;
  agentsActiveEl.textContent = s ? s.text : '';
  agentsActiveEl.title = s ? s.title : '';
  const html = heldHtml(last && last.launcher);
  if (heldDrawn !== html) launchHeldEl.innerHTML = heldDrawn = html;   // else a tooltip or a focus stays
  launchHeldEl.hidden = !html;
}

// ---- the last hourly full CI run of main (#918) and of tangentswarm itself (#1026), in the header (#1071)
const ciBadgesEl = document.querySelector('#ci-badges');
function paintFullCi() {
  ciBadgesEl.update(last);
}

// A click on a worker icon (Table row or board card) opens the worker popup of its ticket.
function iconClick(e) {
  const b = e.target.closest('button.wicon');
  if (!b) return false;
  const refs = iconRefs(b);
  if (refs.length) openView({ mode: 'worker', id: refs.join(' '), label: b.dataset.wlabel || refs[0] });
  return true;
}

// The modal as one history entry (#655): Back closes it; a close by hand goes back over it.
const modalHist = createModalHistory(history, closePaneNow);
window.addEventListener('popstate', (e) => modalHist.popped(e.state));

// The close button, a backdrop click or Escape.
function closePane() {
  closePaneNow();
  modalHist.closedByUser();
}

function closePaneNow() {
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
    const label = (tr && tr.dataset.label) || '';
    if (tb.dataset.tpane) openView({ mode: 'pane', id: tb.dataset.tpane, tab: 'transcript', label });
    else openView({ mode: 'parked', id: tb.dataset.tparked, tab: 'transcript', label: `${label} (parked)` });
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
    view.tab = 'transcript';   // it is being read: a new snapshot must not switch the side
    loadTranscript('older');
  }
});
paneTabsEl.addEventListener('click', (e) => {
  const b = e.target.closest('button[data-tab]');
  if (b && view && b.dataset.tab !== view.shown) openView({ ...view, tab: b.dataset.tab });
  else if (b && view) view.tab = b.dataset.tab;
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
// page (page-state.ts): the open pane or transcript, the toggles. The board selection is in the
// URL (?boards=..., #637), so the reload keeps it.
function pageState() {
  return {
    view,
    onlyClaude: onlyClaude.checked,
    cols: Object.fromEntries(colOpen),
    events: eventsEl ? {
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
  wsSend({ type: 'pane', id: paneOf(view) });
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
  if (paneOf(view) && !paneTimer) paneTimer = setInterval(() => loadScreen(false), PANE_REFRESH_MS);
}

function stopPolling() {
  for (const t of pollTimers) clearInterval(t);
  pollTimers = [];
  clearInterval(paneTimer);
  paneTimer = null;
}

function onPush(m) {
  if (m.type === 'version') buildSeen(m.data.sha);
  else if (m.type === 'events') { if (eventsEl) eventsEl.update(m.type, m.data); }
  else if (m.type === 'windows') showWindows(m.data);
  else if (m.type === 'limits') showLimits(m.data);
  else if (m.type === 'uptime') showUptime(m.data);
  else if (m.type === 'pane') {
    if (paneOf(view) && paneOf(view) === m.id) showScreen(view, m.data, false);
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
const tableEl = document.querySelector('#table-view');   // the Table view (#629): the same data and bar
// The hovered column: its head and its cells are marked, and marked again after each draw (#777).
const colHover = wireColHover(tableEl);
// tangentswarm #663: in the Table view the board tabs and the tools move into the table head
// (bar-place.ts).
const barItems = { bar: document.querySelector('.boards-bar'), tabs: boardTabsEl, tools: document.querySelector('#boards-tools'), table: tableEl };
const placeBarItems = (inTable) => placeBar(barItems, inTable);
let boardsMode = 'boards';   // 'boards' or 'table': the two views of the board data
const tableStore = (() => { try { return localStorage; } catch { return null; } })();
let tableOpts = readTableOpts(tableStore);   // sort, hidden columns, Done window (#631), empty columns (#665)
// Show empty columns (#665): a Table option next to Swimlanes, so it shows only in the Table view.
const showEmptyEl = document.querySelector('#show-empty');
const showEmptyWrapEl = document.querySelector('#show-empty-wrap');
// Show interactive windows (#919): the same kind of Table option, for the session rows of #895.
const showInteractiveEl = document.querySelector('#show-interactive');
const showInteractiveWrapEl = document.querySelector('#show-interactive-wrap');
const tableSearchEl = document.querySelector('#table-search');
// The "?" button at the far right of the boards bar: the help key of the Table view (#657).
const tableHelp = wireTableHelp(app);
const viewMenu = wireViewMenu(app, (v) => showView(v));   // the display dropdown (#962)
let tableQuery = '';   // the search box (#634): only in memory, so a clear gives the prior view
let tableSolo: string[] = [];   // the soloed columns (#666, #882): only in memory, like the search
// The row popover (#638): the key of the open row and the page x of the click. It is drawn again
// from the new table on each draw, so a push keeps it current, under its row also after a new
// sort; it closes when its row is gone.
let lastTable = null;
let tablePop = null;
const popHost = document.createElement('div');
popHost.id = 'tv-pop-host';
document.body.append(popHost);
function drawPop() {
  const r = tablePop && lastTable && boardsMode === 'table' && !tableEl.hidden ? rowByKey(lastTable, tablePop.key) : null;
  if (!r) { tablePop = null; popHtml = ''; popHost.innerHTML = ''; return; }
  // The same HTML is not set again, and the caret is put back (#832): a push must not disturb
  // a reply that is being typed.
  const html = popoverHtml(r, whyCache.get(whyKey(r)), Date.now(), replies.get);
  if (html !== popHtml) {
    const old = popHost.querySelector('.preply-text');
    const caret = old && old === document.activeElement ? [old.selectionStart, old.selectionEnd, old.scrollTop] : null;
    popHost.innerHTML = popHtml = html;
    const box = popHost.querySelector('.preply-text');
    const t = box && popReply();
    if (t) box.value = replies.get(t.target).text;
    if (box && caret) { box.focus({ preventScroll: true }); box.setSelectionRange(caret[0], caret[1]); box.scrollTop = caret[2]; }
  }
  const el = popHost.firstElementChild;
  const tr = tableEl.querySelector(`tr[data-key="${CSS.escape(tablePop.key)}"]`);
  if (!tr) { closePop(); return; }
  // Under the row, at the click, moved left when it would go past the right edge of the page.
  const maxX = window.scrollX + document.documentElement.clientWidth - el.offsetWidth - 8;
  el.style.left = `${Math.max(window.scrollX + 8, Math.min(tablePop.x, maxX))}px`;
  el.style.top = `${tr.getBoundingClientRect().bottom + window.scrollY + 2}px`;
}
function closePop() { tablePop = null; drawPop(); }
// The reply box of the open popover (#832, needs-input-reply.ts). A plain fetch, not apiFetch: a
// 401 shows a sign-in link and keeps the text, it does not leave the page.
let popHtml = '';
const replies = createReplies({
  fetch: (url, init) => fetch(url, init),
  store: (() => { try { return sessionStorage; } catch { return null; } })(),
  changed: () => drawPop(),
  settled: (t) => {   // read the question again: it can be answered now, or there is a new one
    const ref = `${t.repo}#${t.number}`.toLowerCase();
    for (const g of (lastTable ? lastTable.groups : [])) {
      for (const r of g.rows) if (whyKey(r).split(',').includes(ref)) { whyCache.reload(whyKey(r)); return; }
    }
  },
});
// The card and the question of the open popover's box, or null.
function popReply() {
  const r = tablePop && lastTable ? rowByKey(lastTable, tablePop.key) : null;
  const why = r && whyCache.get(whyKey(r));
  const q = why && typeof why === 'object' && 'question' in why ? why.question : null;
  const target = q && replyTarget(inputMarks(r), q, r.ticketColumns);
  return target ? { target, at: q.at } : null;
}
// Why a row waits (#788): the Needs Input question or the Blocked reason, from /status/api/why.
// The popover of a waiting row asks for it at once; the other waiting rows of the table are
// read one at a time in the background, so their tooltips get a preview. A new answer draws
// the table again (at most once per WHY_DRAW_MS), which also draws the open popover.
const whyCache = createWhyCache({
  fetchWhy: async (key) => {
    const res = await apiFetch(`/status/api/why?refs=${encodeURIComponent(key)}`, { cache: 'no-store' });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  },
  changed: () => scheduleWhyDraw(),
});
const WHY_DRAW_MS = 300;
let whyDrawTimer = null;
function scheduleWhyDraw() {
  if (whyDrawTimer) return;
  whyDrawTimer = setTimeout(() => {
    whyDrawTimer = null;
    if (boardsMode === 'table' && !tableEl.hidden) renderBoards();
  }, WHY_DRAW_MS);
}
// The stopwatch column (#664): the touch times of /status/api/touched. They are read again when
// they are older than TOUCHED_MS, and the age cells tick each TICK_MS with no redraw of the table.
const TOUCHED_API = '/status/api/touched';
const ISSUE_EVENTS_API = '/status/api/issue-events';
const TOUCHED_MS = 30000;
const TICK_MS = 30000;
let touched = null;
let touchedAt = 0;
let touchedLoading = false;
async function loadTouched() {
  if (touchedLoading) return;
  touchedLoading = true;
  try {
    const res = await apiFetch(TOUCHED_API, { cache: 'no-store' });
    const data = await res.json();
    if (res.ok && data.ok && data.touched && typeof data.touched === 'object') {
      touched = data.touched;
      touchedAt = Date.now();
      tickAges();
      resortTable();
    }
  } catch { /* the next tick tries again; the cells keep the times they have */ }
  finally { touchedLoading = false; }
}
// The worker and age sorts (#717): a new windows snapshot or new touch times can change the
// order, and a snapshot can add or drop an interactive session (#895). Draw the table again
// only when they do.
function resortTable() {
  if (!lastTable || boardsMode !== 'table' || tableEl.hidden) return;
  const workers = workersNow();
  if (sortStale(lastTable, { workers, touched }) || sessionsStale(lastTable, workers, touched)) { renderBoards(); return; }
  // The same rows in the same order: only the times of the session rows can be new (#919).
  if (refreshSessions(lastTable, workers)) tickAges();
}
function touchedStale() { return Date.now() - touchedAt >= TOUCHED_MS; }
// Draw the age cells again from the current table and touch times.
function tickAges() {
  if (!lastTable || boardsMode !== 'table' || tableEl.hidden) return;
  const now = Date.now();
  for (const el of tableEl.querySelectorAll('tr[data-key] td > .age')) {
    const r = rowByKey(lastTable, el.closest('tr').dataset.key);
    if (r) el.outerHTML = ageCell(r, touched, now);
  }
  for (const el of tableEl.querySelectorAll('tr[data-key] td > .cage')) {   // the hourglass (#812)
    const r = rowByKey(lastTable, el.closest('tr').dataset.key);
    if (r) el.outerHTML = createdCell(r, now);
  }
}
setInterval(() => {
  if (boardsMode !== 'table' || tableEl.hidden || document.hidden) return;
  if (touchedStale()) loadTouched();
  tickAges();
  tickHist();
}, TICK_MS);
// The event history of a row (#664): a click on its age cell. The answer is drawn only when the
// popup still shows the same row and the same request (a later click wins).
const histHost = document.createElement('div');
histHost.id = 'tv-hist-host';
document.body.append(histHost);
const hist = latestRequest();
// The drawn answer of the popup and its filter (#675): a click on a block or pill of the time
// bar limits the list, and the popup is drawn again from histState. A new row starts unfiltered;
// the same row keeps its filter.
let histState = null;
let histFilter = null;
let histFilterKey = null;
function closeHist() { hist.stop(); histHost.innerHTML = ''; histState = null; histFilter = null; histFilterKey = null; }
function drawHist() {
  const key = hist.key;
  const r = key && lastTable && rowByKey(lastTable, key);
  if (!r || !histState) return;
  const box = histHost.querySelector('.tv-hist');
  const top = box ? box.scrollTop : 0;
  histHost.innerHTML = historyHtml(r, histState, Date.now(), histFilter);
  const again = histHost.querySelector('.tv-hist');
  if (again) again.scrollTop = top;
}
// An open item's bar grows to now: draw it again on the age tick.
function tickHist() {
  const r = hist.key && lastTable && rowByKey(lastTable, hist.key);
  if (r && !r.done && Array.isArray(histState)) drawHist();
}
async function openHist(key) {
  const r = lastTable && rowByKey(lastTable, key);
  if (!r) return;
  const token = hist.start(key);
  if (histFilterKey !== key) { histFilter = null; histFilterKey = key; }
  histState = null;
  const refs = rowKeys(r);
  if (!refs.length) { histState = []; drawHist(); return; }
  histHost.innerHTML = historyHtml(r, 'loading');
  let state;
  try {
    const res = await apiFetch(`${ISSUE_EVENTS_API}?refs=${encodeURIComponent(refs.join(','))}`, { cache: 'no-store' });
    const data = await res.json();
    state = res.ok && data.ok && Array.isArray(data.events) ? data.events : { error: data.error || `HTTP ${res.status}` };
  } catch (e) {
    state = { error: e.message };
  }
  if (!hist.isCurrent(token, key)) return;
  histState = state;
  drawHist();
}
histHost.addEventListener('click', (e) => {
  if (e.target === histHost || e.target.closest('.hclose')) { closeHist(); return; }
  const block = e.target.closest('.tl-block');
  const pill = e.target.closest('.tl-pill');
  if (block) histFilter = clickFilter(histFilter, block.dataset.phase, Number(block.dataset.span));
  else if (pill) histFilter = clickFilter(histFilter, pill.dataset.phase);
  else if (e.target.closest('.tl-all, .tl-clear')) histFilter = null;
  else return;
  drawHist();
});
function setTableOpts(o) {
  tableOpts = o;
  writeTableOpts(tableStore, o);
  renderBoards();
  mergedHistory.draw();   // it follows the Done window (#1074)
}
// Another tab changed the stored options (the label filter, #719, the hidden columns, the sort):
// read them again, so the next click here starts from them and does not write back an old state.
window.addEventListener('storage', (e) => {
  if (e.key !== TABLE_KEY && e.key !== null) return;
  tableOpts = readTableOpts(tableStore);
  renderBoards();
  mergedHistory.draw();
});
let boardsData = null;
let boardsLoading = false;
// The picked boards (board-pick.ts, #637): 'all' or a list of board keys. One selection for the
// Boards and the Table view. The URL keeps it; a saved page state of an older build is the fallback.
let boardPick;
function setBoardPick(p) {
  boardPick = p;
  const search = writePickParam(location.search, p);
  if (search !== location.search) history.replaceState(history.state, '', location.pathname + search + location.hash);
}
setBoardPick(startPick(location.search, restored.boardPick).pick);   // into the URL at once
const ALL = 'all';   // the column-state key of the shared columns of "All boards"
const swimlanesEl = document.querySelector('#swimlanes');
const swimlanesWrapEl = document.querySelector('#swimlanes-wrap');
// The Petri net view of the Boards view (#371, petri-board.ts): the GS library is imported from
// its hosted URL on the first use. While it loads, or when it does not load, the grid is shown.
const petriEl = document.querySelector('#petri');
const petriWrapEl = document.querySelector('#petri-wrap');
let petri = readPetri((() => { try { return localStorage; } catch { return null; } })());
const gsLib = gsLoader();
let swimlanes = readSwimlanes((() => { try { return localStorage; } catch { return null; } })());
const colOpen = new Map(Object.entries(restored.cols || {}));   // `${board}:${column}` -> true/false (user choice)

function isOpen(board, col) {
  const k = `${board}:${col}`;
  return colOpen.has(k) ? colOpen.get(k) : !COLLAPSED_BY_DEFAULT.has(col);
}

// The move cue (#642, move-cue.ts): a card that the last push moved or added flashes.
const cues = createCues();
const markCue = (m) => { const c = cues.get(cueKey(m)); return c ? { tip: cueTip(c) } : null; };

let prStatusOf = new Map();   // issue ref -> the statuses of its open PRs (#917), of boardsData
function cardHtml(c, tag = null) {
  const repo = (c.repo || '').split('/').pop();
  const ref = c.number ? `${repo}#${c.number}` : 'draft';
  const kind = c.kind === 'pr' ? (c.draft ? 'draft PR' : 'PR') : c.kind === 'issue' ? 'issue' : 'note';
  const closed = c.state && c.state !== 'OPEN' ? ` <span class="muted small">${esc(c.state.toLowerCase())}</span>` : '';
  const href = safeUrl(c.url);
  const title = href
    ? `<a class="tlink" href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(c.title || '(no title)')}</a>`
    : esc(c.title || '(no title)');
  // The worker icon (#639): on each open card, not on a closed, Done or Canceled one.
  const ended = (c.state && c.state !== 'OPEN') || /^(done|canceled)$/i.test(c.status || '');
  const ticket = refOf(c.repo, c.number);
  // Its color (#917): the status of the ticket's PR, else of the card itself.
  const prs = prStatusOf.get(ticket) || [];
  const status = effectiveStatus(c.status || '', prs);
  const icon = !ended && ticket ? iconHtml([ticket], `Worker: ${ref} ${c.title || ''}`.trim(), [c.status, ...prs].some(isNeedsInput), workersNow(), status) : '';
  const badge = workerBadge(c.worker);
  const worker = badge ? `<span class="badge ${esc(badge.cls)}" title="${esc(badge.title)}">${esc(badge.label)}</span>` : '';
  const labels = (c.labels || []).map(labelHtml).join('');
  const cue = cues.get(cueKey(c));
  return `<div class="kcard kind-${esc(c.kind)}${isFrozen(c) ? ' frozen' : ''}${cue ? ' moved' : ''}"${cue ? ` title="${esc(cueTip(cue))}"` : ''}>
    <div class="kref">${tag ? `<span class="btag" title="${esc(tag.name)}">${esc(tag.label)}</span> ` : ''}<span class="mono">${esc(ref)}</span> <span class="kkind">${esc(kind)}</span>${closed}${worker ? ` ${worker}` : ''}${icon ? ` ${icon}` : ''}</div>
    <div class="ktitle">${title}</div>
    ${labels ? `<div class="klabels">${labels}</div>` : ''}
  </div>`;
}

function boardHtml(b) {
  const by = new Map(b.columns.map((c) => [c, []]));
  for (const c of b.cards) (by.get(c.status) || by.set(c.status, []).get(c.status)).push(c);
  const head = boardHead(b);
  const cols = columnOrder(b.columns).map((col) => {
    const cards = by.get(col) || [];
    const open = isOpen(boardKeyOf(b), col) && cards.length > 0;
    const empty = cards.length === 0;
    return `<div class="kcol${open ? '' : ' closed'}${empty ? ' empty' : ''}"${toneAttr(col)}>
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
  const top = `<div class="lane lane-top"><div class="lname"></div>${heads.map((h) => `<div class="${h.cls}"${toneAttr(h.col)}>${headButton(h)}</div>`).join('')}</div>`;
  const lanes = s.lanes.map((l) => {
    const b = l.board;
    const link = safeUrl(b.url);
    const name = `<span class="lanelabel" title="${esc(l.tag.name)}">${esc(l.tag.label)}</span>`;
    const cells = heads.map((h, i) => {
      const cards = l.cells[i];
      const body = h.open ? cards.map((c) => cardHtml(c)).join('') : (cards.length ? `<span class="kcount">${esc(cards.length)}</span>` : '');
      return `<div class="${h.cls} lcell"${toneAttr(h.col)}><div class="kcards">${body}</div></div>`;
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
  const cols = sharedHeads(s).map((h, i) => `<div class="${h.cls}"${toneAttr(h.col)}>${headButton(h)}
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
  const keys = d.boards.map(boardKeyOf);
  const tabs = [...d.boards.map((b) => [boardKeyOf(b), boardLabel(b), boardName(b)]), [ALL_PICK, 'All', 'Every board']];
  const pick = normalizePick(boardPick, keys);
  if (JSON.stringify(pick) !== JSON.stringify(boardPick)) setBoardPick(pick);
  const tip = ' (Ctrl-click or Cmd-click: add or remove)';
  boardTabsEl.innerHTML = tabs.map(([k, label, name]) =>
    `<button type="button" class="vtab${tabOn(pick, k) ? ' on' : ''}" data-board-tab="${esc(k)}" title="${esc(name + tip)}">${esc(label)}</button>`).join('');
  const all = isAll(pick);
  const shown = d.boards.filter((b) => pickHas(pick, boardKeyOf(b)));
  const many = all || shown.length > 1;   // the shared layouts: swimlanes, or one set of columns
  // In the Table the toggle keeps its place when it has no use, so the other icons do not move (#1070).
  swimlanesWrapEl.hidden = !many && boardsMode !== 'table';
  swimlanesWrapEl.classList.toggle('unused', !many);
  swimlanesEl.checked = swimlanes;
  const paused = d.paused_until ? ` · GitHub board reads paused until ${fmtTime(d.paused_until * 1000)}` : '';
  const loaded = `loaded ${fmtTime(d.generated_at * 1000)} · server cache ${Math.round(d.ttl_s / 60)} min${paused}`;
  if (boardsMode === 'table') {
    showEmptyEl.checked = tableOpts.showEmpty;
    showInteractiveEl.checked = tableOpts.showInteractive;
    const t = buildTable(d.boards, pick, swimlanes, { ...tableOpts, query: tableQuery, solo: tableSolo, workers: workersNow(), touched });
    const pillScroll = tableEl.querySelector('.tv-labels')?.scrollTop || 0;
    // Out of the table first: the new draw would drop them with the old head.
    placeBarItems(false);
    tableEl.innerHTML = tableHtml(t, markCue, workersNow(), touched, Date.now(), (r) => whyCache.get(whyKey(r)), boardNotes(shown));
    if (pillScroll) tableEl.querySelector('.tv-labels').scrollTop = pillScroll;   // a draw keeps the place in a long pill list
    colHover.refresh();
    placeBarItems(true);
    lastTable = t;
    if (touchedStale()) loadTouched();
    if (!document.hidden) whyCache.prefetch(t.groups.flatMap((g) => g.rows.map(whyKey)));
    drawPop();
    // Only the number of rows shown (#633, #663), so the line stays short. The load time is the
    // tip. "<N>/<M> active" is #agents-active before it (paintLaunch).
    boardsStatusEl.textContent = `${t.shown} shown${paused}`;
    boardsStatusEl.title = loaded;
    return;
  }
  petriEl.checked = petri;
  let note = '';
  if (petri && shown.length) {
    const st = gsLib.state;
    if (st.status === 'ready') {
      let view = boardsEl.querySelector(':scope > .petri-view');
      if (!view) { boardsEl.innerHTML = '<div class="petri-view"></div>'; view = boardsEl.firstElementChild; }
      drawBoards(view, st.gs, shown, boardHead);
      swimlanesWrapEl.hidden = true;   // the net draws each board on its own
      boardsStatusEl.textContent = loaded;
      boardsStatusEl.title = '';
      return;
    }
    gsLib.load(renderBoards);
    note = fallbackNote(gsLib.state, gsLib.url);
  }
  const x = boardsEl.scrollLeft;
  const html = !shown.length ? '' : !many ? shown.map(boardHtml).join('') : swimlanes ? lanesHtml(shown) : mergedHtml(shown);
  boardsEl.innerHTML = note + (html || `<div class="muted pad">${d.boards.length ? 'No board picked. Click a board tab.' : 'No boards.'}</div>`);
  boardsEl.scrollLeft = x;
  boardsStatusEl.textContent = loaded;
  boardsStatusEl.title = '';
}

// refresh: the Reload button. The server also reads the boards from GitHub, at most once in 5
// min each, and pushes the result (#901).
async function loadBoards(refresh = false) {
  if (boardsLoading) return;
  boardsLoading = true;
  boardsStatusEl.textContent = 'loading…';
  try {
    const res = await apiFetch(refresh ? `${BOARDS_API}?refresh=1` : BOARDS_API, { cache: 'no-store' });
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
  cues.update(boardsData, data);
  boardsData = data;
  prStatusOf = prStatuses(data.boards);
  renderBoards();
}

// Boards and Table show the same board data in the same section: the board tabs, All boards,
// Swimlanes and Reload are shared, and the data is pushed while either is open.
function showView(v) {
  const boards = v === 'boards' || v === 'table';
  if (boards) boardsMode = v;
  viewBoardsEl.hidden = !boards;
  viewWindowsEl.hidden = boards;
  boardsStatusEl.hidden = !boards;   // on the status line, which every view has (#962)
  boardsEl.hidden = v !== 'boards';
  tableEl.hidden = v !== 'table';
  tableSearchEl.hidden = v !== 'table';
  showEmptyWrapEl.hidden = v !== 'table';
  showInteractiveWrapEl.hidden = v !== 'table';
  petriWrapEl.hidden = v !== 'boards';
  if (v !== 'table') { closePop(); closeHist(); placeBarItems(false); }
  tableHelp.setShown(v === 'table');   // the help key of the Table view (#657)
  viewMenu.setView(v);
  const hash = viewHash(v);
  if (location.hash !== hash) history.replaceState(history.state, '', location.pathname + location.search + hash);
  if (boards && boardsData) renderBoards();
  if (boards) fitBoards(boardsEl, document.querySelector('#events-dock'));
  mergedHistory.place();
  if (boards && !boardsData && !wsLive) loadBoards();
  wsSendBoards();
}

boardTabsEl.addEventListener('click', (e) => {
  const b = e.target.closest('[data-board-tab]');
  if (!b || !boardsData) return;
  // A plain click shows one board (or All boards); a Ctrl-click or Cmd-click adds or removes it (#637).
  const keys = boardsData.boards.map(boardKeyOf);
  setBoardPick(clickPick(normalizePick(boardPick, keys), b.dataset.boardTab, e.ctrlKey || e.metaKey, keys));
  renderBoards();
});
boardsEl.addEventListener('click', (e) => {
  if (iconClick(e)) return;   // the worker icon of a card (#639)
  const h = e.target.closest('button.khead');
  if (!h || h.disabled) return;
  const k = `${h.dataset.board}:${h.dataset.col}`;
  colOpen.set(k, !isOpen(h.dataset.board, h.dataset.col));
  renderBoards();
});
// A row of the Table view opens its popover (#638): the issue and its PRs, each a link. A second
// click on the same row closes it. A link in the row (the ID) opens on its own.
// A click on a column label hides the rows only in that column, or shows them again; a click
// on the ID head sorts by it (#631, #638).
tableEl.addEventListener('click', (e) => {
  if (iconClick(e)) return;   // the worker icon (#639): the worker popup, not the row popover
  // Ctrl-click or Cmd-click on a column label: add it to the solo, or take it out (#666, #882).
  if (e.target.closest('.tv-unsolo')) { tableSolo = []; renderBoards(); return; }
  const col = e.target.closest('th[data-col]');
  if (col && (e.ctrlKey || e.metaKey)) { tableSolo = clickSolo(tableSolo, col.dataset.col); renderBoards(); return; }
  if (col) { setTableOpts(toggleHidden(tableOpts, col.dataset.col)); return; }
  // A label pill above Ticket (#719): a click hides or shows its rows (or ends a label solo);
  // a Ctrl-click or Cmd-click solos the label, or ends the solo. Both are stored, like the hidden columns.
  const pill = e.target.closest('[data-label]');
  if (pill) { setTableOpts(e.ctrlKey || e.metaKey ? soloLabel(tableOpts, pill.dataset.label) : clickLabel(tableOpts, pill.dataset.label)); return; }
  const head = e.target.closest('thead [data-sort]');
  if (head) { setTableOpts(clickSort(tableOpts, head.dataset.sort)); return; }
  if (e.target.closest('a')) return;
  const tr = e.target.closest('tr[data-key]');
  if (!tr || tr.classList.contains('session')) return;   // an interactive session (#895) has no popover and no events
  if (e.target.closest('td > .age')) { closePop(); openHist(tr.dataset.key); return; }   // the stopwatch (#664)
  tablePop = tablePop && tablePop.key === tr.dataset.key ? null : { key: tr.dataset.key, x: e.pageX };
  const popRow = tablePop && lastTable ? rowByKey(lastTable, tablePop.key) : null;
  if (popRow) whyCache.load(whyKey(popRow));   // a row that waits (#788): read why, unless fresh
  drawPop();
});
// A long press on a column label on a phone adds it to the solo, or takes it out, like a Ctrl-click (#696, #882).
// The click that follows the long press is stopped, so it does not also hide the rows.
wireLongPress(tableEl, 'th[data-col]', (th) => { tableSolo = clickSolo(tableSolo, th.dataset.col); renderBoards(); });
// A long press on a label pill solos the label, or ends the solo, like a Ctrl-click (#719).
wireLongPress(tableEl, '[data-label]', (el) => setTableOpts(soloLabel(tableOpts, el.dataset.label)));
popHost.addEventListener('click', (e) => {
  if (e.target.closest('.pclose')) { closePop(); return; }
  const t = e.target.closest('.preply-send') && popReply();
  if (t) replies.send(t.target, t.at);
});
popHost.addEventListener('input', (e) => {
  const t = popReply();
  if (!t) return;
  if (e.target.matches('.preply-text')) replies.edit(t.target, { text: e.target.value });
  else if (e.target.matches('.preply-to')) replies.edit(t.target, { to: e.target.value });
});
// A click outside the popover and the table, or Escape, closes it. The path of the event, not
// contains(): a click on a head draws the table again, so its target is no longer in the page.
document.addEventListener('click', (e) => {
  const path = e.composedPath();
  if (tablePop && !path.includes(popHost) && !path.includes(tableEl)) closePop();
});
// Escape clears the filter of the event history popup (#675) first, then closes the popup (#664),
// then the row popover.
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if (hist.key && histFilter) { histFilter = null; drawHist(); }
  else if (hist.key) closeHist();
  else if (tablePop) closePop();
});
// Escape ends a solo (#666) when nothing else takes it: not the row popover, the history popup
// (#664), the worker pane, the help key or a search box with text. In the capture phase, so it
// sees their state before their own Escape listeners close them.
document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || !tableSolo.length || boardsMode !== 'table') return;
  if (tablePop || hist.key || view || tableHelp.isOpen || viewMenu.isOpen || hostBarsEl.isOpen || (e.target === tableSearchEl && tableSearchEl.value)) return;
  tableSolo = [];
  renderBoards();
}, true);
// The Done window and Sort by menus are in the table head (#633): the table is drawn again on
// each change, so the listener is on the table.
tableEl.addEventListener('change', (e) => {
  const el = e.target;
  if (el.id === 'table-sort') setTableOpts({ ...tableOpts, sort: el.value, rev: false });
  else if (el.id === 'table-done') setTableOpts({ ...tableOpts, doneDays: Number(el.value) });
});
// The search box (#634): each key filters the rows again. Escape clears it.
tableSearchEl.addEventListener('input', () => { tableQuery = tableSearchEl.value; renderBoards(); });
tableSearchEl.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape' || !tableSearchEl.value) return;
  tableSearchEl.value = '';
  tableQuery = '';
  renderBoards();
});
swimlanesEl.addEventListener('change', () => {
  swimlanes = swimlanesEl.checked;
  try { writeSwimlanes(localStorage, swimlanes); } catch { /* no storage: the state lasts until the reload */ }
  renderBoards();
});
petriEl.addEventListener('change', () => {
  petri = petriEl.checked;
  try { writePetri(localStorage, petri); } catch { /* no storage: the state lasts until the reload */ }
  renderBoards();
});
showEmptyEl.addEventListener('change', () => setTableOpts({ ...tableOpts, showEmpty: showEmptyEl.checked }));
showInteractiveEl.addEventListener('change', () => setTableOpts({ ...tableOpts, showInteractive: showInteractiveEl.checked }));
document.querySelector('#boards-reload').addEventListener('click', () => loadBoards(true));
showView(startView(location.hash));   // no hash: Windows (#962)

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
    if (restoredEvents.skips) eventsEl.setAttribute('skips', '');
    if (restoredEvents.height) document.documentElement.style.setProperty('--events-h', restoredEvents.height);
    restoredEvents = null;
  }
  document.body.classList.add('events-open');
  fitBoards(boardsEl, eventsDockEl);
  eventsToggleEl.setAttribute('aria-pressed', 'true');
  if (!eventsOnly) storeEvents('open');
}

function closeEvents() {
  if (eventsOnly) { window.close(); return; }
  if (!eventsEl) return;
  eventsEl.remove();   // it unsubscribes when it leaves the page
  eventsEl = null;
  eventsDockEl.hidden = true;
  document.body.classList.remove('events-open');
  fitBoards(boardsEl, eventsDockEl);
  eventsToggleEl.setAttribute('aria-pressed', 'false');
  storeEvents('');
}

eventsToggleEl.addEventListener('click', () => (eventsEl ? closeEvents() : openEvents()));

// The display time zone changed (#855): it came after the first draw, or the server has a new
// config. Draw the times on screen again. The elements draw themselves, and an open pane or the
// Merge Queue modal is drawn again on its next refresh.
onDisplayTz(() => {
  if (last) render(last);
  paintLaunch();   // the backoff times (#904)
  paintFullCi();   // the end of the full CI run (#918)
  if (boardsData) renderBoards();
  drawHist();
  loadTranscript('reload');   // only when a transcript is open
});

// The Merge Queue modal (tangentswarm #781, merge-queue.ts). The runner pane is found in the
// windows snapshot that the page already keeps (last).
const mergeQueue = createMergeQueue(app, {
  fetch: apiFetch,
  windows: () => (last && last.windows) || [],
  runner: () => { const t = mqTarget(mqNow()); return t ? t.id : null; },
});
eventsDockEl.addEventListener('panel-close', closeEvents);
eventsDockEl.addEventListener('popout', () => {
  const url = `${location.pathname}?panel=events`;
  const w = window.open(url, 'swarm-events', 'popup,width=1200,height=760');
  if (w) closeEvents();
});
document.querySelector('#events-grip').addEventListener('pointerdown', (e) => {
  e.preventDefault();
  const grip = e.target;
  grip.setPointerCapture(e.pointerId);
  const move = (ev) => {
    const h = Math.max(120, Math.min(window.innerHeight - 80, window.innerHeight - ev.clientY));
    document.documentElement.style.setProperty('--events-h', `${h}px`);
    fitBoards(boardsEl, eventsDockEl);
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
else modalHist.unmarkStale();
// #627: the boards fill the visible area, so their horizontal scrollbar stays on screen.
watchBoardsFit(boardsEl, eventsDockEl, ['#app-bar', '#merged-chart', 'header', '#status-line', '#error', '.boards-bar', '#boards-error'].map((q) => document.querySelector(q)));
connectWs();
