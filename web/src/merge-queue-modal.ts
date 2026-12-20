// The Merge Queue modal (tangentswarm #781): one tab per board that runs a Staging place, a
// Boards-style card column on the left (the PR in Staging pinned at the top, with Cancel; the
// waiting PRs below in merge order, which drag-and-drop and the hover buttons reorder), and the
// live tmux pane of the merge queue runner on the right (the #pane-modal look).
//
// Data: /status/api/merge-queue (web/server/merge_queue.py read). Writes: POST
// /status/api/merge-queue/order and /cancel (web/server/merge-queue-api.mts). The modal reads
// the queue again every REFRESH_MS while it is open, and at once after a write.
// The runner window: `merge-queue-<repo name>` when each place has its own window, else the
// window of the windows snapshot's merge_queue (tangentswarm #779, mergequeue.WINDOW, default
// `merge-queue`). The header button and the status icon of #779 (merge-queue.ts) open this modal.
import { fmtAge, heatOf } from './table-view.ts';

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

export const MQ_API = '/status/api/merge-queue';
export const MQ_ORDER_API = '/status/api/merge-queue/order';
export const MQ_CANCEL_API = '/status/api/merge-queue/cancel';
export const PANE_API = '/status/api/pane';
export const REFRESH_MS = 2000;
export const RUNNER_WINDOW = 'merge-queue';

// tangentswarm #799: one suite of the local test run of the PR in Staging (tangentswarm.suiteprogress)
export type Suite = {
  name: string; status: string; why?: string; started?: number | null; finished?: number | null;
  elapsed_s?: number | null; completed?: number; total?: number | null; failed?: number; phase?: string | null;
};
// on 'github': the tests run on GitHub (dispatched, or the #735 fallback); 'none': no local run
// of this entry is known. Neither has bars. reused: a pass of an earlier entry of the head.
export type Tests = { on: 'local' | 'github' | 'none'; status?: string; error?: string; suites?: Suite[]; summary?: { done: number; total: number; failed: number; running?: string[] } | null; reused?: boolean };
// started: the time the PR entered Staging (the headline time); changed: its last step change
export type Current = { pr: number; head: string; step?: string; started?: number; changed?: number; note?: string; title?: string; tests?: Tests | null };
export type Waiting = { pr: number; head: string; since?: number; canceled?: number | null; fast_track?: boolean; human_review?: boolean; title?: string; manual?: boolean };
export type Place = { board: number; owner: string; name: string; repo: string; queue_col: string; current: Current | null; waiting: Waiting[]; manual: boolean; cancel: { pr: number; head: string } | null };
export type Win = { name?: string; pane?: string };

// ---- pure helpers ----------------------------------------------------------------------------

// The order after a hover button: 'top' (⤒), 'up' (↑) or 'down' (↓). An unknown n changes nothing.
export function moveTo(order: number[], n: number, kind: 'top' | 'up' | 'down'): number[] {
  const i = order.indexOf(n);
  if (i < 0) return order.slice();
  const out = order.slice();
  out.splice(i, 1);
  const j = kind === 'top' ? 0 : kind === 'up' ? Math.max(0, i - 1) : Math.min(out.length, i + 1);
  out.splice(j, 0, n);
  return out;
}

// The order after a drop of n before card `before` (null: at the end).
export function dropAt(order: number[], n: number, before: number | null): number[] {
  if (order.indexOf(n) < 0 || n === before) return order.slice();
  const out = order.filter((x) => x !== n);
  const j = before === null ? -1 : out.indexOf(before);
  out.splice(j < 0 ? out.length : j, 0, n);
  return out;
}

// The card that a drop of n on card target puts n before: target itself for the top half of
// the card, the card after target for the bottom half (null: the end of the list).
export function dropBefore(order: number[], n: number, target: number, after: boolean): number | null {
  const rest = order.filter((x) => x !== n);
  const k = rest.indexOf(target);
  if (k < 0) return target === n ? n : null;
  return after ? (rest[k + 1] ?? null) : target;
}

const midY = (el: HTMLElement) => { const r = el.getBoundingClientRect(); return r.top + r.height / 2; };

export const same = (a: number[], b: number[]) => a.length === b.length && a.every((x, i) => x === b[i]);

// The badge of a board tab: the PR in Staging and the count that waits, or a check mark and
// "empty" when nothing is in Staging and nothing waits (the OK state, not a warning).
export function tabBadge(p: Place): { text: string; cls: string } {
  const n = p.waiting.length;
  if (!p.current && !n) return { text: '\u2713 empty', cls: 'mqm-ok' };
  const parts: string[] = [];
  if (p.current) parts.push(`#${p.current.pr}`);
  if (n) parts.push(`${n} queued`);
  return { text: parts.join(' \u00b7 '), cls: p.current ? 'mqm-active' : 'mqm-waiting' };
}

// The pane of the runner window of place p: `merge-queue-<repo name>` first, then `merge-queue`.
// null when there is no such window (the modal says so).
export function runnerPane(p: Place, wins: Win[]): string | null {
  const name = (p.repo.split('/')[1] || '').toLowerCase();
  const ok = (w: Win) => /^%\d+$/.test(w.pane || '');
  const own = wins.find((w) => ok(w) && (w.name || '').toLowerCase() === `${RUNNER_WINDOW}-${name}`);
  const shared = wins.find((w) => ok(w) && w.name === RUNNER_WINDOW);
  return (own || shared)?.pane || null;
}

function age(sec: number | null | undefined, nowMs: number): string {
  if (!sec) return '';
  const ms = Math.max(0, nowMs - sec * 1000);
  return `<span class="age-${heatOf(ms)}" title="${esc(new Date(sec * 1000).toLocaleString())}">${esc(fmtAge(ms))}</span>`;
}

// A duration in seconds, short: '42s', '3m 05s', '1h 04m'.
export function fmtDur(sec: number | null | undefined): string {
  if (typeof sec !== 'number' || !Number.isFinite(sec) || sec < 0) return '';
  const t = Math.floor(sec);
  if (t < 60) return `${t}s`;
  const p2 = (n: number) => String(n).padStart(2, '0');
  if (t < 3600) return `${Math.floor(t / 60)}m ${p2(t % 60)}s`;
  return `${Math.floor(t / 3600)}h ${p2(Math.floor((t % 3600) / 60))}m`;
}

// The seconds suite s has run: elapsed_s once it ended, else from its start to now.
export function suiteSecs(s: Suite, nowMs: number): number | null {
  if (typeof s.elapsed_s === 'number') return s.elapsed_s;
  if (s.status === 'running' && s.started) return Math.max(0, nowMs / 1000 - s.started);
  return null;
}

// What one bar shows: the fill (0..1, or null for an indeterminate bar), and the label.
export function suiteBar(s: Suite, nowMs: number): { fill: number | null; label: string } {
  const done = s.completed || 0;
  const total = typeof s.total === 'number' && s.total > 0 ? s.total : null;
  const count = total !== null ? `${done}/${total}` : done ? `${done}` : '';
  const time = fmtDur(suiteSecs(s, nowMs));
  const join = (...xs: string[]) => xs.filter(Boolean).join(' \u00b7 ');
  switch (s.status) {
    case 'skipped': return { fill: 0, label: 'skipped' };
    case 'queued': return { fill: 0, label: 'queued' };
    case 'running':
      if (s.phase === 'compiling' && !done) return { fill: null, label: join('compiling', time) };
      return { fill: total !== null ? Math.min(1, done / total) : null, label: join(count, time) };
    case 'passed': return { fill: 1, label: join(count, time) };
    case 'failed': return { fill: 1, label: join(s.failed ? `${s.failed} failed` : 'failed', count, time) };
    case 'error': return { fill: 1, label: join('error', time) };
    case 'canceled': return { fill: 0, label: 'canceled' };
    default: return { fill: 0, label: s.status || '?' };
  }
}

const SUITE_STATES = new Set(['skipped', 'queued', 'running', 'passed', 'failed', 'error', 'canceled']);

// The bars of the tests of the PR in Staging: one compact row per suite, skipped ones grayed out.
// '' when the tests run on GitHub or the local run records no suites (an older runner).
export function suitesHtml(t: Tests | null | undefined, nowMs: number): string {
  if (!t || t.on !== 'local' || !t.suites || !t.suites.length) {
    if (t && t.on === 'github') return '<div class="mqm-line small muted">tests run on GitHub: no per-suite progress</div>';
    if (t && t.on === 'none') return '<div class="mqm-line small muted">no local test run of this entry yet</div>';
    return '';
  }
  const rows = t.suites.map((s) => {
    const b = suiteBar(s, nowMs);
    const st = SUITE_STATES.has(s.status) ? s.status : 'unknown';
    const fill = b.fill === null
      ? '<span class="mqm-fill mqm-ind"></span>'
      : `<span class="mqm-fill" style="width:${Math.round(b.fill * 100)}%"></span>`;
    const tip = [s.name, s.status, s.why || '', s.phase && s.status === 'running' ? s.phase : ''].filter(Boolean).join(': ');
    return `<div class="mqm-suite mqm-s-${st}" data-suite="${esc(s.name)}" title="${esc(tip)}">`
      + `<span class="mqm-sname">${esc(s.name)}</span><span class="mqm-bar">${fill}</span>`
      + `<span class="mqm-snum">${esc(b.label)}</span></div>`;
  }).join('');
  const sm = t.summary;
  const reused = t.reused ? ' <span class="muted" title="a pass of an earlier entry of this head, taken as it is">(earlier run)</span>' : '';
  const head = sm ? `<div class="mqm-line small"><span class="mqm-ssum">${esc(sm.done)}/${esc(sm.total)} suites</span>${sm.failed ? ` <span class="mqm-sfail">${esc(sm.failed)} failed</span>` : ''}${reused}</div>` : '';
  return `${head}<div class="mqm-suites">${rows}</div>`;
}

function prLink(owner: string, repo: string, n: number): string {
  return `<a href="https://github.com/${esc(repo)}/pull/${esc(n)}" target="_blank" rel="noopener">#${esc(n)}</a>`;
}

// The PR that an open Cancel confirm is for (Codex P1 on PR #784): the confirm is bound to it,
// never to whatever PR holds the place when "Yes" is clicked.
export type CancelTarget = { repo: string; pr: number; head: string };

// True when target is the PR that holds place p now, on the same head.
export function confirmFor(p: Place | null | undefined, t: CancelTarget | null | undefined): boolean {
  const c = p && p.current;
  return !!(t && c && p!.repo === t.repo && c.pr === t.pr && c.head === t.head);
}

// The pinned card of the PR in Staging. confirm: the inline Cancel confirm is open for it.
export function stagingCardHtml(p: Place, nowMs: number, confirm: boolean): string {
  const c = p.current;
  if (!c) return '<div class="mqm-empty muted">Merging is empty.</div>';
  const since = c.changed || c.started;   // the age of the step (a secondary line)
  const pending = p.cancel && p.cancel.pr === c.pr && p.cancel.head === c.head;
  const btn = pending
    ? '<span class="muted small">Cancel asked: the place acts on its next pass</span>'
    : confirm
      ? `<span class="mqm-confirm">Cancel #${esc(c.pr)}? It goes to the back of the queue. `
        + '<button type="button" class="btn mqm-cancel-yes">Yes, cancel</button> '
        + '<button type="button" class="btn mqm-cancel-no">No</button></span>'
      : '<button type="button" class="btn mqm-cancel" title="stop this run, send the PR to the back of the queue, start the next PR">Cancel</button>';
  return `<div class="kcard kind-pr mqm-card mqm-staging" data-pr="${esc(c.pr)}" data-head="${esc(c.head)}">
    <div class="mqm-line"><span class="mqm-tag">In Merging</span> ${prLink(p.owner, p.repo, c.pr)}<span class="mqm-total" title="the time since the PR entered Merging">${age(c.started, nowMs)}</span></div>
    <div class="mqm-title">${esc(c.title || '')}</div>
    <div class="mqm-line small muted">step <span title="${esc(c.note || '')}">${esc(c.step || '?')}</span> ${age(since, nowMs)}</div>
    ${suitesHtml(c.tests, nowMs)}
    <div class="mqm-actions">${btn}</div>
  </div>`;
}

export function waitingCardHtml(p: Place, w: Waiting, i: number, count: number, nowMs: number): string {
  const tags = [
    w.fast_track ? '<span class="badge mqm-ft">fast-track</span>' : '',
    w.human_review ? '<span class="badge mqm-hr">human-review</span>' : '',
    w.canceled ? '<span class="badge mqm-canceled" title="canceled in Merging">canceled</span>' : '',
  ].join('');
  const b = (kind: string, sym: string, tip: string, off: boolean) =>
    `<button type="button" class="mqm-move" data-move="${kind}" title="${tip}"${off ? ' disabled' : ''}>${sym}</button>`;
  return `<div class="kcard kind-pr mqm-card mqm-wait" draggable="true" data-pr="${esc(w.pr)}">
    <div class="mqm-line"><span class="mqm-pos muted">${i + 1}.</span> ${prLink(p.owner, p.repo, w.pr)} ${tags}
      <span class="mqm-moves">${b('top', '\u2912', 'Move to top', i === 0)}${b('up', '\u2191', 'Up', i === 0)}${b('down', '\u2193', 'Down', i === count - 1)}</span></div>
    <div class="mqm-title">${esc(w.title || '')}</div>
    <div class="mqm-line small muted">waits ${age(w.since, nowMs)}</div>
  </div>`;
}

export function columnHtml(p: Place, nowMs: number, confirm: boolean): string {
  const waits = p.waiting.map((w, i) => waitingCardHtml(p, w, i, p.waiting.length, nowMs)).join('');
  return `${stagingCardHtml(p, nowMs, confirm)}
    <div class="mqm-subhead">${esc(p.queue_col)} <span class="muted small">${p.waiting.length ? `${p.waiting.length} in merge order${p.manual ? ' (manual order)' : ''}` : ''}</span></div>
    <div class="mqm-list">${waits || '<div class="mqm-empty muted">No PR waits.</div>'}</div>`;
}

export function tabsHtml(places: Place[], sel: number): string {
  return places.map((p, i) => {
    const b = tabBadge(p);
    return `<button type="button" class="vtab mqm-tab${i === sel ? ' on' : ''}" data-tab="${i}">${esc(p.name)} <span class="mqm-badge ${b.cls}">${esc(b.text)}</span></button>`;
  }).join('');
}

export const MQ_MODAL_HTML = `
  <div id="mqm-modal" class="modal" hidden>
    <div class="modal-box mqm-box" role="dialog" aria-modal="true" aria-labelledby="mqm-title">
      <div class="modal-head">
        <div id="mqm-title" class="modal-title">Merge Queue</div>
        <nav id="mqm-tabs" class="mqm-tabs"></nav>
        <span id="mqm-updated" class="muted small"></span>
        <button id="mqm-close" type="button" class="modal-close" aria-label="Close">\u00d7</button>
      </div>
      <p id="mqm-error" class="error" hidden></p>
      <div class="mqm-body">
        <div id="mqm-column" class="mqm-column"></div>
        <pre id="mqm-screen" class="term mqm-screen"></pre>
      </div>
    </div>
  </div>`;

// ---- the controller --------------------------------------------------------------------------

type Deps = {
  fetch: (url: string, init?: RequestInit) => Promise<Response>;
  windows: () => Win[];
  runner?: () => string | null;   // the pane of the snapshot's merge_queue (#779), when known
  now?: () => number;
};

export function createMergeQueue(root: HTMLElement, deps: Deps) {
  const now = deps.now || Date.now;
  const $ = (s: string) => root.querySelector(s) as HTMLElement;
  const modal = $('#mqm-modal');
  const tabs = $('#mqm-tabs');
  const col = $('#mqm-column');
  const screen = $('#mqm-screen');
  const err = $('#mqm-error');
  const updated = $('#mqm-updated');
  let places: Place[] = [];
  let sel = 0;
  let target: CancelTarget | null = null;   // the PR the open Cancel confirm is for
  let timer: ReturnType<typeof setInterval> | null = null;
  let seq = 0;           // a late answer of an older read is dropped
  let busy = false;      // a write runs: no reorder until it is done
  let dragging: number | null = null;
  let writeErr = '';     // the refusal of the last write: kept until the next write or a close

  const place = () => places[sel] || null;
  const showError = (m: string) => { err.hidden = !m; err.textContent = m || ''; };

  function draw() {
    tabs.innerHTML = tabsHtml(places, sel);
    const p = place();
    col.innerHTML = p ? columnHtml(p, now(), confirmFor(p, target)) : '<div class="mqm-empty muted">No board runs a Staging place.</div>';
  }

  async function load() {
    const s = ++seq;
    try {
      const res = await deps.fetch(MQ_API, { cache: 'no-store' });
      const d = await res.json();
      if (s !== seq) return;
      if (!res.ok || !d.ok) throw new Error(d.error || `HTTP ${res.status}`);
      places = d.places || [];
      if (sel >= places.length) sel = 0;
      if (target && !confirmFor(place(), target)) {   // the place changed: never retarget the confirm
        writeErr = `#${target.pr} does not hold the Staging place on ${target.head.slice(0, 8)} any more: Cancel dismissed`;
        target = null;
      }
      if (!busy) draw();
      updated.textContent = new Date(now()).toLocaleTimeString();
      showError(writeErr);
    } catch (e: any) {
      if (s === seq) showError(`Could not load the queue: ${e.message}`);
    }
    await loadScreen();
  }

  async function loadScreen() {
    const p = place();
    const pane = p ? runnerPane(p, deps.windows()) || (deps.runner && deps.runner()) || null : null;
    if (!pane) {
      screen.textContent = `No merge queue runner window (${RUNNER_WINDOW}) in the swarm's tmux session.`;
      return;
    }
    try {
      const res = await deps.fetch(`${PANE_API}?id=${encodeURIComponent(pane)}`, { cache: 'no-store' });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.error || `HTTP ${res.status}`);
      const atBottom = screen.scrollHeight - screen.scrollTop - screen.clientHeight < 8;
      screen.innerHTML = d.html; // escaped HTML built by the server (ansiToHtml)
      if (atBottom) screen.scrollTop = screen.scrollHeight;
    } catch (e: any) {
      screen.textContent = `Could not load the runner pane ${pane}: ${e.message}`;
    }
  }

  async function post(url: string, body: object): Promise<boolean> {
    busy = true;
    try {
      const res = await deps.fetch(url, {
        method: 'POST', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      let d: any = {};
      try { d = await res.json(); } catch { /* no JSON */ }
      writeErr = !res.ok || !d.ok ? d.error || `HTTP ${res.status}` : '';
      showError(writeErr);
      return !writeErr;
    } catch (e: any) {
      writeErr = e.message || 'the write failed';
      showError(writeErr);
      return false;
    } finally {
      busy = false;
      seq++;            // a read that started before the write is old now
      await load();
    }
  }

  function reorder(next: number[]) {
    const p = place();
    if (!p || busy) return;
    const cur = p.waiting.map((w) => w.pr);
    if (same(cur, next)) return;
    const by = new Map(p.waiting.map((w) => [w.pr, w]));
    p.waiting = next.map((n) => by.get(n)!).filter(Boolean);   // shown at once; the read confirms it
    p.manual = true;
    draw();
    void post(MQ_ORDER_API, { repo: p.repo, order: next });
  }

  col.addEventListener('click', (ev) => {
    const t = ev.target as HTMLElement;
    const p = place();
    if (!p) return;
    const card = t.closest('.mqm-staging') as HTMLElement | null;
    if (t.closest('.mqm-cancel') && card) {   // bound to the card that was clicked, as drawn
      const want = { repo: p.repo, pr: Number(card.dataset.pr), head: card.dataset.head || '' };
      target = confirmFor(p, want) ? want : null;
      draw();
      return;
    }
    if (t.closest('.mqm-cancel-no')) { target = null; draw(); return; }
    if (t.closest('.mqm-cancel-yes')) {
      const want = target;
      target = null;
      // Codex P1 on PR #784: post the PR the confirm was opened for, and only while it still
      // holds the place on that head; the server checks it again.
      if (want && confirmFor(p, want)) void post(MQ_CANCEL_API, want);
      else draw();
      return;
    }
    const mv = t.closest('.mqm-move') as HTMLElement | null;
    const wcard = t.closest('.mqm-wait') as HTMLElement | null;
    if (mv && wcard) {
      reorder(moveTo(p.waiting.map((w) => w.pr), Number(wcard.dataset.pr), mv.dataset.move as any));
    }
  });
  col.addEventListener('dragstart', (ev) => {
    const card = (ev.target as HTMLElement).closest?.('.mqm-wait') as HTMLElement | null;
    if (!card || busy) { ev.preventDefault(); return; }
    dragging = Number(card.dataset.pr);
    card.classList.add('dragging');
    ev.dataTransfer?.setData('text/plain', String(dragging));
  });
  col.addEventListener('dragover', (ev) => { if (dragging !== null) ev.preventDefault(); });
  col.addEventListener('dragend', () => { dragging = null; draw(); });
  col.addEventListener('drop', (ev) => {
    ev.preventDefault();
    const p = place();
    const n = dragging;
    dragging = null;
    if (!p || n === null) return;
    const card = (ev.target as HTMLElement).closest?.('.mqm-wait') as HTMLElement | null;
    const order = p.waiting.map((w) => w.pr);
    reorder(dropAt(order, n, card ? dropBefore(order, n, Number(card.dataset.pr), ev.clientY > midY(card)) : null));
  });
  tabs.addEventListener('click', (ev) => {
    const b = (ev.target as HTMLElement).closest('.mqm-tab') as HTMLElement | null;
    if (!b) return;
    sel = Number(b.dataset.tab) || 0;
    target = null;
    screen.textContent = '';
    draw();
    void loadScreen();
  });

  function open() {
    modal.hidden = false;
    document.body.classList.add('modal-open');
    draw();
    void load();
    if (timer) clearInterval(timer);
    timer = setInterval(() => { if (!busy && dragging === null) void load(); }, REFRESH_MS);
  }
  function close() {
    modal.hidden = true;
    document.body.classList.remove('modal-open');
    if (timer) clearInterval(timer);
    timer = null;
    target = null;
    writeErr = '';
    showError('');
    seq++;
  }
  $('#mqm-close').addEventListener('click', close);
  modal.addEventListener('click', (ev) => { if (ev.target === modal) close(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && !modal.hidden) close(); });

  return { open, close, isOpen: () => !modal.hidden, state: () => ({ places, sel, target }) };
}
