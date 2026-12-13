// <swarm-events>: the swarm events panel (tangentswarm #508), a port of the `swarm-events`
// terminal view (tangentswarm/events_view.py, window 1 of the tmux session) to the page.
//
// Two screens, like the terminal view:
//   events  one row per swarm event of today (ET): time, status, event, PR, actor, outcome.
//           A failed event is red, a signature failure is white on red. Rows of the last 2
//           minutes are bright; each older minute is a darker gray (redrawn every 10 s).
//           "Show skipped" (key s) shows the skipped events dim, or hides them again.
//   agents  the Agents screen: one row per tmux pane, under the host load and start capacity.
//           A click on a row opens its pane screen (the "open-pane" event).
// Keys while the panel has focus: e events, a agents, s show or hide the skipped events.
//
// The data comes from the Node server: /status/api/events and /status/api/agents, pushed over
// the page's WebSocket while the panel shows them. The page gives the panel its socket as
// `link` and passes the pushes to update(). When the link is not live, the panel polls.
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

export interface AgentRow {
  pane: string;
  index: number | string;
  window: string;
  claude: number | null;
  state: string;       // active, idle, blocked, no claude
  state_text: string;
  screen: string;
  mem: string;
  cpu: number | null;
  pr: number | null;
  card: string;
  procs: string;
  tests: boolean;
}

export interface AgentsAnswer {
  ok: boolean;
  generated_at?: number;
  error?: string;
  header?: string[];
  capacity_free?: number;
  summary?: string;
  agents?: AgentRow[];
}

export interface Link {
  live: boolean;
  send(obj: unknown): void;
}

export type Screen = 'events' | 'agents';

export const FRESH_SECONDS = 120;
export const GRAY_START = 250;
export const GRAY_END = 238;
export const REDRAW_MS = 10000;
export const POLL_MS = 5000;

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

export function agentRowHtml(r: AgentRow): string {
  const cls = ['ag'];
  if (r.state === 'blocked') cls.push('blocked');
  else if (r.tests) cls.push('tests');
  else if (r.state === 'active') cls.push('active');
  else if (r.state === 'no claude') cls.push('noclaude');
  const cpu = r.cpu === null || r.cpu === undefined ? '-' : `${Math.round(r.cpu)}%`;
  return `<tr class="${cls.join(' ')}" data-pane="${esc(r.pane)}" data-label="${esc(r.window)}" title="open the pane screen">`
    + `<td class="r">${esc(r.index)}</td><td>${esc(r.window)}</td><td class="r">${esc(r.claude ?? '-')}</td>`
    + `<td>${esc(r.state_text)}</td><td class="r">${esc(r.screen)}</td><td class="r">${esc(r.mem)}</td>`
    + `<td class="r">${cpu}</td><td>${r.pr ? `#${esc(r.pr)}` : ''}</td><td>${esc(r.card)}</td>`
    + `<td class="out" title="${esc(r.procs)}">${esc(r.procs)}</td></tr>`;
}

const STYLE = `
:host { display: flex; flex-direction: column; min-height: 0; background: var(--bg, #0f1115); color: var(--fg, #e6e6e6);
  font: 13px/1.35 ui-monospace, SFMono-Regular, Menlo, monospace; outline: none; }
.bar { display: flex; align-items: center; gap: 10px; padding: 6px 10px; border-bottom: 1px solid var(--line, #262a33);
  font-family: system-ui, sans-serif; font-size: 13px; flex-wrap: wrap; }
.bar h2 { font-size: 14px; margin: 0 6px 0 0; }
.tab, .btn { background: none; border: 1px solid var(--line, #262a33); color: var(--fg, #e6e6e6); border-radius: 4px;
  padding: 2px 9px; cursor: pointer; font: inherit; }
.tab.on { border-color: var(--program, #58a6ff); color: var(--program, #58a6ff); }
.btn[hidden] { display: none; }
.btn:hover, .tab:hover { border-color: var(--muted, #8a8f98); }
.spacer { flex: 1; }
.muted { color: var(--muted, #8a8f98); }
.toggle { color: var(--muted, #8a8f98); user-select: none; }
.close { background: none; border: 0; color: var(--muted, #8a8f98); font-size: 18px; cursor: pointer; line-height: 1; }
.close:hover { color: var(--fg, #e6e6e6); }
.body { flex: 1; overflow: auto; min-height: 0; }
.head { padding: 6px 10px; white-space: pre; }
.cap-ok { color: var(--working, #3fb950); }
.cap-no { color: var(--error, #f85149); }
.error { color: var(--error, #f85149); padding: 6px 10px; margin: 0; font-family: system-ui, sans-serif; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; padding: 1px 8px; white-space: nowrap; vertical-align: top; }
td.out { width: 100%; max-width: 0; overflow: hidden; text-overflow: ellipsis; }   /* one line per row, like the terminal */
td.r, th.r { text-align: right; }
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
tr.ag { cursor: pointer; }
tr.ag:hover td { background: var(--head, #161922); }
tr.ag.active { font-weight: 700; }
tr.ag.tests { color: var(--idle, #d29922); }
tr.ag.noclaude { opacity: 0.55; }
tr.ag.blocked { color: var(--error, #f85149); font-weight: 700; }
.foot { white-space: pre; overflow: hidden; text-overflow: ellipsis; padding: 4px 10px; border-top: 1px solid var(--line, #262a33); color: var(--muted, #8a8f98); font-family: system-ui, sans-serif; font-size: 12px; }
.empty { padding: 10px; color: var(--muted, #8a8f98); font-family: system-ui, sans-serif; }
`;

export class SwarmEvents extends HTMLElement {
  private root: ShadowRoot;
  private screen: Screen = 'events';
  private skips = false;
  private events: EventsAnswer | null = null;
  private agents: AgentsAnswer | null = null;
  private linkObj: Link | null = null;
  private active = false;
  private sent: Record<string, boolean> = {};
  private redrawTimer: ReturnType<typeof setInterval> | null = null;
  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private pollSeq = 0;

  constructor() {
    super();
    this.root = this.attachShadow({ mode: 'open' });
    this.root.innerHTML = `<style>${STYLE}</style>
      <div class="bar">
        <h2>Swarm events</h2>
        <button type="button" class="tab" data-screen="events" title="key e">Events</button>
        <button type="button" class="tab" data-screen="agents" title="key a">Agents</button>
        <label class="toggle" title="key s"><input type="checkbox" id="skips"> Show skipped</label>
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
    this.addEventListener('keydown', (e) => this.onKey(e));
  }

  static get observedAttributes(): string[] { return ['screen', 'skips']; }

  attributeChangedCallback(name: string, _old: string | null, v: string | null): void {
    if (name === 'screen' && (v === 'events' || v === 'agents') && v !== this.screen) this.setScreen(v);
    if (name === 'skips' && (v !== null) !== this.skips) this.setSkips(v !== null);
  }

  connectedCallback(): void {
    if (!this.hasAttribute('tabindex')) this.tabIndex = 0;
    this.root.querySelector<HTMLElement>('#popout')!.hidden = this.hasAttribute('no-popout');
    this.active = true;
    this.redrawTimer = setInterval(() => this.reshade(), REDRAW_MS);
    this.draw();
    this.sync();
  }

  disconnectedCallback(): void {
    this.active = false;
    if (this.redrawTimer) clearInterval(this.redrawTimer);
    this.redrawTimer = null;
    this.sync();
  }

  // The page's socket. Set live with `live` when it opens or closes.
  set link(l: Link | null) {
    this.linkObj = l;
    this.sent = {};
    this.sync();
  }

  get link(): Link | null { return this.linkObj; }

  // The page calls this when its socket opened again: the server forgot the subscriptions.
  resubscribe(): void {
    this.sent = {};
    this.sync();
  }

  // Shown (true) or hidden in the page: only a shown panel subscribes or polls.
  set shown(v: boolean) {
    if (this.active === (v && this.isConnected)) return;
    this.active = v && this.isConnected;
    this.sync();
  }

  get currentScreen(): Screen { return this.screen; }
  get showSkips(): boolean { return this.skips; }

  // A push or an HTTP answer. Older data than what is shown is ignored.
  update(type: string, data: EventsAnswer | AgentsAnswer | null): void {
    if (!data || typeof data !== 'object') return;
    if (type === 'events') {
      if (!this.newer(this.events, data)) return;
      this.events = data as EventsAnswer;
    } else if (type === 'agents') {
      if (!this.newer(this.agents, data)) return;
      this.agents = data as AgentsAnswer;
    } else {
      return;
    }
    if (type === this.screen) this.draw();
  }

  private newer(have: { generated_at?: number } | null, got: { generated_at?: number }): boolean {
    return !have || typeof have.generated_at !== 'number' || typeof got.generated_at !== 'number'
      || got.generated_at >= have.generated_at;
  }

  setScreen(s: Screen): void {
    if (s === this.screen) return;
    this.screen = s;
    if (this.getAttribute('screen') !== s) this.setAttribute('screen', s);
    this.draw();
    this.sync();
  }

  setSkips(on: boolean): void {
    if (on === this.skips) return;
    this.skips = on;
    if (on !== this.hasAttribute('skips')) this.toggleAttribute('skips', on);
    if (this.screen === 'events') this.draw();
  }

  // Subscribe the shown screen over the socket, or poll it when the socket is not live.
  private sync(): void {
    const l = this.linkObj;
    const want: Record<string, boolean> = { events: this.active && this.screen === 'events', agents: this.active && this.screen === 'agents' };
    if (l && l.live) {
      this.stopPolling();
      for (const t of ['events', 'agents']) {
        if (this.sent[t] !== want[t]) {
          l.send({ type: t, on: want[t] });
          this.sent[t] = want[t];
        }
      }
    } else {
      this.sent = {};
      if (this.active) this.startPolling(); else this.stopPolling();
    }
    this.drawStatus();
  }

  // The page calls this after its socket opened or closed.
  set live(_v: boolean) {
    this.sent = {};
    this.sync();
  }

  private startPolling(): void {
    this.stopPolling();
    const poll = () => this.fetchScreen();
    poll();
    this.pollTimer = setInterval(poll, POLL_MS);
  }

  private stopPolling(): void {
    if (this.pollTimer) clearInterval(this.pollTimer);
    this.pollTimer = null;
    this.pollSeq += 1;
  }

  private async fetchScreen(): Promise<void> {
    const seq = this.pollSeq;
    const s = this.screen;
    try {
      const r = await apiFetch(`/status/api/${s}`, { cache: 'no-store' });
      const data = await r.json();
      if (seq === this.pollSeq) this.update(s, data);
    } catch (e) {
      if (seq === this.pollSeq) this.update(s, { ok: false, error: (e as Error).message });
    }
  }

  private onClick(e: MouseEvent): void {
    const t = e.target as HTMLElement;
    const tab = t.closest<HTMLElement>('[data-screen]');
    if (tab) { this.setScreen(tab.dataset.screen as Screen); return; }
    if (t.closest('#close')) { this.dispatchEvent(new CustomEvent('panel-close', { bubbles: true, composed: true })); return; }
    if (t.closest('#popout')) { this.dispatchEvent(new CustomEvent('popout', { bubbles: true, composed: true })); return; }
    const tr = t.closest<HTMLElement>('tr.ag');
    if (tr && tr.dataset.pane) {
      this.dispatchEvent(new CustomEvent('open-pane', {
        bubbles: true, composed: true, detail: { pane: tr.dataset.pane, label: tr.dataset.label || tr.dataset.pane },
      }));
    }
  }

  private onKey(e: KeyboardEvent): void {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key.toLowerCase();
    if (k === 'e') this.setScreen('events');
    else if (k === 'a') this.setScreen('agents');
    else if (k === 's') this.setSkips(!this.skips);
    else return;
    e.preventDefault();
  }

  private drawStatus(): void {
    const st = this.root.querySelector('#status');
    if (st) st.textContent = this.linkObj && this.linkObj.live ? 'live' : 'polling';
  }

  draw(): void {
    for (const b of this.root.querySelectorAll<HTMLElement>('.tab')) b.classList.toggle('on', b.dataset.screen === this.screen);
    const box = this.root.querySelector<HTMLInputElement>('#skips')!;
    box.checked = this.skips;
    (box.parentElement as HTMLElement).hidden = this.screen !== 'events';
    if (this.screen === 'events') this.drawEvents(); else this.drawAgents();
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
    // follow the newest row at the bottom, like the terminal, unless the user scrolled up
    const atEnd = body.scrollHeight - body.scrollTop - body.clientHeight < 24;
    const rows = visibleEvents(a, this.skips);
    body.innerHTML = rows.length
      ? '<table class="evt"><colgroup><col class="c8"><col class="c7"><col class="c28"><col class="c14"><col class="c20"><col></colgroup>'
        + `<thead><tr><th>time</th><th>status</th><th>event</th><th>PR</th><th>actor</th><th>outcome</th></tr></thead>`
        + `<tbody>${rows.map(eventRowHtml).join('')}</tbody></table>`
      : `<div class="empty">${esc(a.note || 'No events today yet.')}</div>`;
    foot.textContent = `${footerText(a, this.skips)}    keys: s ${this.skips ? 'hide' : 'show'} skips  a agents  e events`;
    this.reshade();
    if (atEnd) body.scrollTop = body.scrollHeight;
  }

  // The age shading: computed again every REDRAW_MS, without a new answer.
  reshade(now = Date.now() / 1000): void {
    if (this.screen !== 'events') return;
    for (const tr of this.root.querySelectorAll<HTMLElement>('tr.ev')) {
      if (tr.classList.contains('failed') || tr.classList.contains('sigbad') || tr.classList.contains('skipped')) continue;
      const g = shade(now - Number(tr.dataset.t || 0));
      tr.classList.toggle('fresh', g === null);
      tr.style.color = g === null ? '' : gray256(g);
    }
  }

  private drawAgents(): void {
    const body = this.root.querySelector<HTMLElement>('#body')!;
    const foot = this.root.querySelector<HTMLElement>('#foot')!;
    const a = this.agents;
    this.showError(a && !a.ok ? `Could not read the agents: ${a.error || 'no answer'}` : '');
    if (!a || !a.ok) {
      if (!a) body.innerHTML = '<div class="empty">Loading&hellip;</div>';
      return;
    }
    const head = a.header || [];
    const top = body.scrollTop;
    body.innerHTML = `<div class="head">${esc(head[0] || '')}\n<span class="${a.capacity_free ? 'cap-ok' : 'cap-no'}">${esc(head[1] || '')}</span></div>`
      + '<table><thead><tr><th class="r">#</th><th>window</th><th class="r">claude</th><th>state</th><th class="r">screen</th>'
      + '<th class="r">mem</th><th class="r">cpu</th><th>PR</th><th>card</th><th>processes</th></tr></thead>'
      + `<tbody>${(a.agents || []).map(agentRowHtml).join('')}</tbody></table>`;
    body.scrollTop = top;
    foot.textContent = `${a.summary || ''}    keys: e events  a agents`;
  }
}

if (!customElements.get('swarm-events')) customElements.define('swarm-events', SwarmEvents);
