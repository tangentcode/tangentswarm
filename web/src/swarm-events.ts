// <swarm-events>: the swarm events panel (tangentswarm #508), a port of the `swarm-events`
// terminal view (tangentswarm/events_view.py, window 1 of the tmux session) to the page.
//
// It has one screen, the Events screen of the terminal view: one row per swarm event of today
// (ET): time, status, event, PR, actor, outcome. The newest event is at the bottom.
//   - A failed event is red, a signature failure is white on red. Rows of the last 2 minutes
//     are bright; each older minute is a darker gray (redrawn every 10 s).
//   - "Show skipped" (key s) shows the skipped events dim, or hides them again.
//   - "Auto-scroll" (tangentswarm #553, default on) keeps the list at the newest event while
//     new ones come in. A scroll up pauses it and clears the box; a scroll back to the bottom
//     starts it again. A click on the box is the user's choice: it is kept in localStorage
//     (AUTOSCROLL_KEY), and a box that the user cleared stays clear until the user sets it.
// The terminal view also has an Agents screen. The page does not: the Windows tab shows one
// row per window, and its header shows the start capacity (#553).
// Key while the panel has focus: s show or hide the skipped events.
//
// The data comes from the Node server: /status/api/events, pushed over the page's WebSocket
// while the panel is shown. The page gives the panel its socket as `link` and passes the
// pushes to update(). When the link is not live, the panel polls.
// It sends the events "panel-close" and "popout"; the page decides what they do. With the
// no-popout attribute (the pop-up window itself) there is no Pop out button.

import { apiFetch } from './site-login.ts';

export interface EventRow {
  key: string;
  t: number;          // epoch s
  at: string;         // ISO time, ET
  time: string;       // HH:MM:SS, ET
  status: string;     // handled, queued, failed, skipped, or '' for a server action
  event: string;
  where: string;
  actor: string;
  outcome: string;
  sig_bad: boolean;
  error: string;
}

export interface EventsAnswer {
  ok: boolean;
  generated_at?: number;
  error?: string;
  note?: string;
  since?: string;
  n_events?: number;
  n_skipped?: number;
  limit?: number;
  events?: EventRow[];
}

export interface Link {
  live: boolean;
  send(obj: unknown): void;
}

export const FRESH_SECONDS = 120;
export const GRAY_START = 250;
export const GRAY_END = 238;
export const REDRAW_MS = 10000;
export const POLL_MS = 5000;
export const AUTOSCROLL_KEY = 'swarm-events-autoscroll';
export const BOTTOM_SLACK_PX = 24;   // this near the end still counts as "at the bottom"

// True when a box of this scroll state shows its last line.
export function atBottom(scrollHeight: number, scrollTop: number, clientHeight: number, slack = BOTTOM_SLACK_PX): boolean {
  return scrollHeight - scrollTop - clientHeight < slack;
}

export interface Store {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

// The stored Auto-scroll choice. On unless the user turned it off.
export function readAutoScroll(store: Store | null | undefined): boolean {
  try { return !store || store.getItem(AUTOSCROLL_KEY) !== '0'; } catch { return true; }
}

export function writeAutoScroll(store: Store | null | undefined, on: boolean): void {
  try { if (store) store.setItem(AUTOSCROLL_KEY, on ? '1' : '0'); } catch { /* private mode: the choice lasts until the reload */ }
}

function pageStore(): Store | null {
  try { return localStorage; } catch { return null; }
}

// The 256-color gray of a row of this age in seconds (as events_view.shade), or null: bright.
export function shade(ageS: number): number | null {
  if (ageS < FRESH_SECONDS) return null;
  return Math.max(GRAY_END, GRAY_START - Math.floor((ageS - FRESH_SECONDS) / 60));
}

// The CSS color of the xterm 256-color gray n (232..255).
export function gray256(n: number): string {
  const v = 8 + (n - 232) * 10;
  return `rgb(${v}, ${v}, ${v})`;
}

export function visibleEvents(ans: EventsAnswer | null, skips: boolean): EventRow[] {
  const evs = (ans && ans.events) || [];
  return skips ? evs : evs.filter((e) => e.status !== 'skipped');
}

// The line under the events (as events_view.footer).
export function footerText(ans: EventsAnswer | null, skips: boolean): string {
  const n = (ans && ans.n_events) || 0;
  const k = (ans && ans.n_skipped) || 0;
  const shown = skips ? n + k : n;
  const lim = ans && ans.limit && (n > ans.limit || (skips && k > ans.limit)) ? ` (the newest ${ans.limit} of each listed)` : '';
  return `${shown} events, ${k} skipped ${skips ? 'shown' : 'hidden'}${lim}`;
}

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

export function eventRowHtml(e: EventRow): string {
  const cls = ['ev'];
  if (e.sig_bad) cls.push('sigbad');
  else if (e.status === 'failed') cls.push('failed');
  else if (e.status === 'skipped') cls.push('skipped');
  let tail = esc(e.outcome);
  let full = e.outcome || '';
  if (e.sig_bad) { tail += ' <span class="sig">SIGNATURE FAILED</span>'; full += ' SIGNATURE FAILED'; }
  else if (e.error) { tail += ` <span class="err">ERROR: ${esc(e.error)}</span>`; full += `  ERROR: ${e.error}`; }
  return `<tr class="${cls.join(' ')}" data-t="${Number(e.t) || 0}" data-key="${esc(e.key)}">`
    + `<td class="tm">${esc(e.time)}</td><td>${esc(e.status)}</td><td>${esc(e.event)}</td>`
    + `<td>${esc(e.where)}</td><td>${esc(e.actor)}</td><td class="out" title="${esc(full.trim())}">${tail}</td></tr>`;
}

const STYLE = `
:host { display: flex; flex-direction: column; min-height: 0; background: var(--bg, #0f1115); color: var(--fg, #e6e6e6);
  font: 13px/1.35 ui-monospace, SFMono-Regular, Menlo, monospace; outline: none; }
.bar { display: flex; align-items: center; gap: 10px; padding: 6px 10px; border-bottom: 1px solid var(--line, #262a33);
  font-family: system-ui, sans-serif; font-size: 13px; flex-wrap: wrap; }
.bar h2 { font-size: 14px; margin: 0 6px 0 0; }
.btn { background: none; border: 1px solid var(--line, #262a33); color: var(--fg, #e6e6e6); border-radius: 4px;
  padding: 2px 9px; cursor: pointer; font: inherit; }
.btn[hidden] { display: none; }
.btn:hover { border-color: var(--muted, #8a8f98); }
.spacer { flex: 1; }
.muted { color: var(--muted, #8a8f98); }
.toggle { color: var(--muted, #8a8f98); user-select: none; }
.toggle.paused { color: var(--idle, #d29922); }
.close { background: none; border: 0; color: var(--muted, #8a8f98); font-size: 18px; cursor: pointer; line-height: 1; }
.close:hover { color: var(--fg, #e6e6e6); }
.body { flex: 1; overflow: auto; min-height: 0; }
.error { color: var(--error, #f85149); padding: 6px 10px; margin: 0; font-family: system-ui, sans-serif; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 1px 8px; white-space: nowrap; vertical-align: top; }
td.out { width: 100%; max-width: 0; overflow: hidden; text-overflow: ellipsis; }   /* one line per row, like the terminal */
table.evt { table-layout: fixed; }   /* the terminal's column widths; the outcome takes the rest */
table.evt td { overflow: hidden; text-overflow: ellipsis; }
table.evt td.out { max-width: none; }
col.c7 { width: calc(8ch + 18px); } col.c8 { width: calc(9ch + 18px); } col.c14 { width: calc(15ch + 18px); }
col.c20 { width: calc(21ch + 18px); } col.c28 { width: calc(29ch + 18px); }
th { position: sticky; top: 0; background: var(--head, #161922); color: var(--muted, #8a8f98); font-weight: 600; }
tr.ev.fresh { font-weight: 700; color: var(--fg, #e6e6e6); }
tr.failed { color: var(--error, #f85149) !important; }
tr.sigbad .sig { background: #c62828; color: #fff; font-weight: 700; padding: 0 4px; }
tr.skipped { color: ${gray256(GRAY_END)} !important; font-weight: 400 !important; }
.err { font-weight: inherit; }
.foot { white-space: pre; overflow: hidden; text-overflow: ellipsis; padding: 4px 10px; border-top: 1px solid var(--line, #262a33); color: var(--muted, #8a8f98); font-family: system-ui, sans-serif; font-size: 12px; }
.empty { padding: 10px; color: var(--muted, #8a8f98); font-family: system-ui, sans-serif; }
`;

export class SwarmEvents extends HTMLElement {
  private root: ShadowRoot;
  private skips = false;
  private autoPref = true;    // the user's Auto-scroll choice (the stored one)
  private paused = false;     // the user scrolled up: no following until the list is at its end again
  private events: EventsAnswer | null = null;
  private linkObj: Link | null = null;
  private active = false;
  private sent: boolean | null = null;   // the last subscription sent on this socket
  private redrawTimer: ReturnType<typeof setInterval> | null = null;
  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private pollSeq = 0;
  private resizeWatch: ResizeObserver | null = null;

  constructor() {
    super();
    this.root = this.attachShadow({ mode: 'open' });
    this.root.innerHTML = `<style>${STYLE}</style>
      <div class="bar">
        <h2>Swarm events</h2>
        <label class="toggle" title="key s"><input type="checkbox" id="skips"> Show skipped</label>
        <label class="toggle" title="keep the newest event in view; a scroll up pauses it"><input type="checkbox" id="autoscroll" checked> Auto-scroll</label>
        <span class="spacer"></span>
        <span id="status" class="muted"></span>
        <button type="button" class="btn" id="popout" title="open in its own window">Pop out</button>
        <button type="button" class="close" id="close" aria-label="Close">&times;</button>
      </div>
      <p id="error" class="error" hidden></p>
      <div class="body" id="body"><div class="empty">Loading&hellip;</div></div>
      <div class="foot" id="foot"></div>`;
    this.root.addEventListener('click', (e) => this.onClick(e as MouseEvent));
    this.root.querySelector<HTMLInputElement>('#skips')!.addEventListener('change', (e) => {
      this.setSkips((e.target as HTMLInputElement).checked);
    });
    this.root.querySelector<HTMLInputElement>('#autoscroll')!.addEventListener('change', (e) => {
      this.setAutoScroll((e.target as HTMLInputElement).checked);
    });
    this.root.querySelector<HTMLElement>('#body')!.addEventListener('scroll', () => this.onScroll(), { passive: true });
    this.addEventListener('keydown', (e) => this.onKey(e));
  }

  static get observedAttributes(): string[] { return ['skips']; }

  attributeChangedCallback(name: string, _old: string | null, v: string | null): void {
    if (name === 'skips' && (v !== null) !== this.skips) this.setSkips(v !== null);
  }

  connectedCallback(): void {
    if (!this.hasAttribute('tabindex')) this.tabIndex = 0;
    this.root.querySelector<HTMLElement>('#popout')!.hidden = this.hasAttribute('no-popout');
    this.active = true;
    this.autoPref = readAutoScroll(pageStore());
    this.paused = false;
    this.redrawTimer = setInterval(() => this.reshade(), REDRAW_MS);
    // A smaller panel hides the last rows with no scroll event: go to the end again.
    if (typeof ResizeObserver !== 'undefined') {
      this.resizeWatch = new ResizeObserver(() => { if (this.following) this.toBottom(); });
      this.resizeWatch.observe(this.root.querySelector<HTMLElement>('#body')!);
    }
    this.draw();
    this.sync();
  }

  disconnectedCallback(): void {
    this.active = false;
    if (this.redrawTimer) clearInterval(this.redrawTimer);
    this.redrawTimer = null;
    if (this.resizeWatch) this.resizeWatch.disconnect();
    this.resizeWatch = null;
    this.sync();
  }

  // The page's socket. Set live with `live` when it opens or closes.
  set link(l: Link | null) {
    this.linkObj = l;
    this.sent = null;
    this.sync();
  }

  get link(): Link | null { return this.linkObj; }

  // The page calls this when its socket opened again: the server forgot the subscriptions.
  resubscribe(): void {
    this.sent = null;
    this.sync();
  }

  // Shown (true) or hidden in the page: only a shown panel subscribes or polls.
  set shown(v: boolean) {
    if (this.active === (v && this.isConnected)) return;
    this.active = v && this.isConnected;
    this.sync();
  }

  get showSkips(): boolean { return this.skips; }
  // True while the list follows the newest event: the choice is on and no scroll up paused it.
  get following(): boolean { return this.autoPref && !this.paused; }
  get autoScroll(): boolean { return this.autoPref; }

  // A push or an HTTP answer. Older data than what is shown is ignored.
  update(type: string, data: EventsAnswer | null): void {
    if (type !== 'events' || !data || typeof data !== 'object') return;
    if (!this.newer(this.events, data)) return;
    this.events = data;
    this.draw();
  }

  private newer(have: { generated_at?: number } | null, got: { generated_at?: number }): boolean {
    return !have || typeof have.generated_at !== 'number' || typeof got.generated_at !== 'number'
      || got.generated_at >= have.generated_at;
  }

  setSkips(on: boolean): void {
    if (on === this.skips) return;
    this.skips = on;
    if (on !== this.hasAttribute('skips')) this.toggleAttribute('skips', on);
    this.draw();
  }

  // The user's click on the Auto-scroll box: the choice is stored, and a pause ends.
  setAutoScroll(on: boolean): void {
    this.autoPref = on;
    this.paused = false;
    writeAutoScroll(pageStore(), on);
    this.drawAutoScroll();
    if (on) this.toBottom();
  }

  // A scroll of the list. Up from the end pauses the following; back at the end starts it
  // again. With the choice off, a scroll changes nothing: only the user turns it on.
  private onScroll(): void {
    if (!this.autoPref) return;
    const body = this.root.querySelector<HTMLElement>('#body')!;
    const paused = !atBottom(body.scrollHeight, body.scrollTop, body.clientHeight);
    if (paused === this.paused) return;
    this.paused = paused;
    this.drawAutoScroll();
  }

  private toBottom(): void {
    const body = this.root.querySelector<HTMLElement>('#body')!;
    body.scrollTop = body.scrollHeight;
  }

  private drawAutoScroll(): void {
    const box = this.root.querySelector<HTMLInputElement>('#autoscroll')!;
    box.checked = this.following;
    (box.parentElement as HTMLElement).classList.toggle('paused', this.autoPref && this.paused);
  }

  // Subscribe the events over the socket, or poll them when the socket is not live.
  private sync(): void {
    const l = this.linkObj;
    const want = this.active;
    if (l && l.live) {
      this.stopPolling();
      if (this.sent !== want) {
        l.send({ type: 'events', on: want });
        this.sent = want;
      }
    } else {
      this.sent = null;
      if (this.active) this.startPolling(); else this.stopPolling();
    }
    this.drawStatus();
  }

  // The page calls this after its socket opened or closed.
  set live(_v: boolean) {
    this.sent = null;
    this.sync();
  }

  private startPolling(): void {
    this.stopPolling();
    const poll = () => this.fetchEvents();
    poll();
    this.pollTimer = setInterval(poll, POLL_MS);
  }

  private stopPolling(): void {
    if (this.pollTimer) clearInterval(this.pollTimer);
    this.pollTimer = null;
    this.pollSeq += 1;
  }

  private async fetchEvents(): Promise<void> {
    const seq = this.pollSeq;
    try {
      const r = await apiFetch('/status/api/events', { cache: 'no-store' });
      const data = await r.json();
      if (seq === this.pollSeq) this.update('events', data);
    } catch (e) {
      if (seq === this.pollSeq) this.update('events', { ok: false, error: (e as Error).message });
    }
  }

  private onClick(e: MouseEvent): void {
    const t = e.target as HTMLElement;
    if (t.closest('#close')) { this.dispatchEvent(new CustomEvent('panel-close', { bubbles: true, composed: true })); return; }
    if (t.closest('#popout')) this.dispatchEvent(new CustomEvent('popout', { bubbles: true, composed: true }));
  }

  private onKey(e: KeyboardEvent): void {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key.toLowerCase() !== 's') return;
    this.setSkips(!this.skips);
    e.preventDefault();
  }

  private drawStatus(): void {
    const st = this.root.querySelector('#status');
    if (st) st.textContent = this.linkObj && this.linkObj.live ? 'live' : 'polling';
  }

  draw(): void {
    this.root.querySelector<HTMLInputElement>('#skips')!.checked = this.skips;
    this.drawAutoScroll();
    this.drawEvents();
    this.drawStatus();
  }

  private showError(msg: string): void {
    const el = this.root.querySelector<HTMLElement>('#error')!;
    el.hidden = !msg;
    el.textContent = msg;
  }

  private drawEvents(): void {
    const body = this.root.querySelector<HTMLElement>('#body')!;
    const foot = this.root.querySelector<HTMLElement>('#foot')!;
    const a = this.events;
    this.showError(a && !a.ok ? `Could not read the events: ${a.error || 'no answer'}` : '');
    if (!a || !a.ok) {
      if (!a) body.innerHTML = '<div class="empty">Loading&hellip;</div>';
      return;
    }
    const rows = visibleEvents(a, this.skips);
    body.innerHTML = rows.length
      ? '<table class="evt"><colgroup><col class="c8"><col class="c7"><col class="c28"><col class="c14"><col class="c20"><col></colgroup>'
        + `<thead><tr><th>time</th><th>status</th><th>event</th><th>PR</th><th>actor</th><th>outcome</th></tr></thead>`
        + `<tbody>${rows.map(eventRowHtml).join('')}</tbody></table>`
      : `<div class="empty">${esc(a.note || 'No events today yet.')}</div>`;
    foot.textContent = `${footerText(a, this.skips)}    key: s ${this.skips ? 'hide' : 'show'} skips`;
    this.reshade();
    // Follow the newest row at the bottom, like the terminal. The decision is the state as it
    // is now, after the new rows are in: a scroll up before this answer keeps its place.
    if (this.following) this.toBottom();
  }

  // The age shading: computed again every REDRAW_MS, without a new answer.
  reshade(now = Date.now() / 1000): void {
    for (const tr of this.root.querySelectorAll<HTMLElement>('tr.ev')) {
      if (tr.classList.contains('failed') || tr.classList.contains('sigbad') || tr.classList.contains('skipped')) continue;
      const g = shade(now - Number(tr.dataset.t || 0));
      tr.classList.toggle('fresh', g === null);
      tr.style.color = g === null ? '' : gray256(g);
    }
  }
}

if (!customElements.get('swarm-events')) customElements.define('swarm-events', SwarmEvents);
