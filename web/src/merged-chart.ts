// <merged-chart>: a small stacked bar chart of the PRs merged to the default branch, by repo,
// at the top of the status page (tangentswarm #723). The data is /status/api/merged
// (server/merged_prs.py): the stored pull_request webhooks, never a GitHub call.
//
// - Compact by default: one thin row under the usage strip with the total of the view.
//   "Expand" makes it taller, with time labels, a y scale and a legend of each repo's total.
// - "Day" and "Hour" pick the bar size. The bins are days and hours of the display
//   zone (display-tz.ts), like the rest of the page. A day bar of a DST day is 23 or 25 hours long.
// - Zoom: the mouse wheel (or "+" and "-") zooms around the pointer, a drag pans, a
//   double-click (or "Reset") goes back to the default window. A click on a day bar shows the
//   hours of that day.
// - Hover a bar: its time, its total and the count of each repo.
// - The total ("46 in 2d") is a button: it sends a 'merged-history' event, and main.ts opens or
//   closes the list of the merged PRs (#1074, merged-history.ts).
// - The bar size and Expand are kept in localStorage (STORE_KEY). The zoom is not kept.
// The pure functions below (binsOf, zoomView, panView, ...) are tested in merged-chart.test.mts.

import { onDisplayTz, tzFormat, tzLabel, tzOffset } from './display-tz.ts';

export type Unit = 'day' | 'hour';
export interface Merge { repo: string; n: number; at: number }
export interface MergedAnswer { ok: boolean; generated_at?: number; since?: number; merges?: Merge[]; error?: string }
export interface View { unit: Unit; from: number; to: number }   // epoch s, [from, to)
export interface Bin { key: string; start: number; end: number; label: string; total: number; by: Record<string, number> }
export interface Bounds { since: number; now: number }

export const HOUR = 3600;
export const DAY = 86400;
export const STORE_KEY = 'swarm-status:merged-chart';
// The default window of each bar size, and the narrowest and widest zoom.
export const DEFAULT_SPAN: Record<Unit, number> = { day: 14 * DAY, hour: 48 * HOUR };
export const MIN_SPAN: Record<Unit, number> = { day: 3 * DAY, hour: 6 * HOUR };
export const MAX_SPAN: Record<Unit, number> = { day: 90 * DAY, hour: 7 * DAY };
// Distinct colors that read on the dark page. A repo's color is its place in the sorted list
// of all repos of the answer, so it does not change when the view changes.
// No two are near: a repo past the twelfth shares a color.
export const PALETTE = ['#4e79a7', '#f28e2b', '#59a14f', '#e15759', '#76b7b2', '#edc948', '#b07aa1',
  '#ff9da7', '#9c755f', '#bab0ac', '#8cd17d', '#d37295'];

// 'YYYY-MM-DD' (day) or 'YYYY-MM-DD HH' (hour) of epoch s t, in the display zone.
export function zoneKey(t: number, unit: Unit): string {
  const p: Record<string, string> = {};
  const fmt = tzFormat('en-CA', { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23' });
  for (const x of fmt.formatToParts(new Date(t * 1000))) p[x.type] = x.value;
  const d = `${p.year}-${p.month}-${p.day}`;
  return unit === 'day' ? d : `${d} ${p.hour}`;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export function keyLabel(key: string, unit: Unit): string {
  const [d, h] = key.split(' ');
  const [, m, dd] = d.split('-');
  const day = `${MONTHS[Number(m) - 1]} ${Number(dd)}`;
  return unit === 'day' ? day : `${day} ${h}:00`;
}

// The step that finds each bin start near t. In a zone with an offset of whole hours (New York)
// every hour starts on a full UTC hour. In other zones (India, +5:30) it starts on a quarter.
function stepAt(t: number): number {
  const whole = (s: number) => tzOffset(s * 1000) % (HOUR * 1000) === 0;
  return whole(t) && whole(t - 182 * DAY) ? HOUR : HOUR / 4;   // both sides of a DST change
}

// The start of the bin of the display zone that holds t.
export function binStart(t: number, unit: Unit, step = stepAt(t)): number {
  let s = Math.floor(t / step) * step;
  if (unit === 'hour' && step === HOUR) return s;
  const k = binId(s, unit, step);
  while (binId(s - step, unit, step) === k) s -= step;
  return s;
}

// The identity of the bin that holds t. An hour bin is the UTC time of its start: on the
// fall-back day New York has two 01:00 hours, so the local text is not unique and is only the
// label (Codex P2 on PR #729). A day bin is its local date: the 23 and 25 hour days are one bin each.
export function binId(t: number, unit: Unit, step = stepAt(t)): string {
  if (unit === 'day') return zoneKey(t, 'day');
  const off = step === HOUR ? 0 : tzOffset(t * 1000) / 1000;
  return String(Math.floor((t + off) / HOUR) * HOUR - off);
}

// The bins of view, oldest first, each with the merges of its time by repo. The first bin
// starts at the bin start of view.from; the last bin is the one that holds view.to - 1.
export function binsOf(merges: Merge[], view: View): Bin[] {
  const bins: Bin[] = [];
  const byKey = new Map<string, Bin>();
  const last = view.to - 1;
  const step = stepAt(view.from);
  for (let t = binStart(view.from, view.unit, step); t <= last; t += step) {
    const key = binId(t, view.unit, step);
    if (byKey.has(key)) continue;
    const prev = bins[bins.length - 1];
    if (prev) prev.end = t;
    let label = keyLabel(zoneKey(t, view.unit), view.unit);
    // the second 01:00 of the fall-back day: the same local text, so say which one it is
    if (view.unit === 'hour' && zoneKey(t - HOUR, 'hour') === zoneKey(t, 'hour')) label += ' (2nd)';
    const b: Bin = { key, start: t, end: t + HOUR, label, total: 0, by: {} };
    bins.push(b);
    byKey.set(key, b);
  }
  if (bins.length) {
    const tail = bins[bins.length - 1];
    let e = tail.start + step;
    while (binId(e, view.unit, step) === tail.key) e += step;
    tail.end = e;
  }
  if (!bins.length) return bins;
  const lo = bins[0].start;
  const hi = bins[bins.length - 1].end;
  for (const m of merges) {
    if (!(m.at >= lo && m.at < hi)) continue;
    const b = byKey.get(binId(m.at, view.unit, step));
    if (!b) continue;
    b.total += 1;
    b.by[m.repo] = (b.by[m.repo] || 0) + 1;
  }
  return bins;
}

// All repos of the merges, sorted, and the color of each.
export function repoColors(merges: Merge[]): Map<string, string> {
  const repos = [...new Set(merges.map((m) => m.repo))].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
  return new Map(repos.map((r, i) => [r, PALETTE[i % PALETTE.length]]));
}

// The repo name without its owner, unless two owners have a repo of that name.
export function shortRepo(repo: string, all: Iterable<string>): string {
  const name = repo.split('/').pop() || repo;
  for (const o of all) if (o !== repo && (o.split('/').pop() || o) === name) return repo;
  return name;
}

function clampSpan(span: number, unit: Unit, bounds: Bounds): number {
  const widest = Math.max(MIN_SPAN[unit], Math.min(MAX_SPAN[unit], bounds.now - bounds.since));
  return Math.max(MIN_SPAN[unit], Math.min(widest, span));
}

// Move [from, to) inside [since, now] with its span kept (the span is not wider than that).
function fit(view: View, bounds: Bounds): View {
  const span = view.to - view.from;
  let { from, to } = view;
  if (to > bounds.now) { to = bounds.now; from = to - span; }
  if (from < bounds.since) { from = bounds.since; to = Math.min(bounds.now, from + span); }
  return { unit: view.unit, from, to };
}

export function defaultView(unit: Unit, bounds: Bounds): View {
  const span = clampSpan(DEFAULT_SPAN[unit], unit, bounds);
  return fit({ unit, from: bounds.now - span, to: bounds.now }, bounds);
}

// factor < 1 zooms in. at (0..1) is the place of the pointer in the view: it stays put.
export function zoomView(view: View, factor: number, at: number, bounds: Bounds): View {
  const span = view.to - view.from;
  const next = clampSpan(span * factor, view.unit, bounds);
  const a = Math.max(0, Math.min(1, Number.isFinite(at) ? at : 0.5));
  const pivot = view.from + span * a;
  return fit({ unit: view.unit, from: pivot - next * a, to: pivot - next * a + next }, bounds);
}

// dt > 0 moves the view later in time.
export function panView(view: View, dt: number, bounds: Bounds): View {
  return fit({ unit: view.unit, from: view.from + dt, to: view.to + dt }, bounds);
}

// The hours of the local day of a day bin.
export function dayHours(bin: Bin, bounds: Bounds): View {
  const span = clampSpan(bin.end - bin.start, 'hour', bounds);
  return fit({ unit: 'hour', from: bin.start, to: bin.start + span }, bounds);
}

// A view that ends at (or near) the newest time follows the clock on a refresh.
export function isLive(view: View, bounds: Bounds): boolean {
  return view.to >= bounds.now - (view.unit === 'day' ? HOUR : 60);
}

export function follow(view: View, bounds: Bounds): View {
  return fit({ unit: view.unit, from: bounds.now - (view.to - view.from), to: bounds.now }, bounds);
}

export function spanText(view: View): string {
  const s = view.to - view.from;
  if (s >= 2 * DAY) return `${Math.round(s / DAY)}d`;
  return `${Math.round(s / HOUR)}h`;
}

export function readPrefs(store: Pick<Storage, 'getItem'> | null): { unit: Unit; expanded: boolean } {
  try {
    const o = JSON.parse(store?.getItem(STORE_KEY) || '{}');
    return { unit: o.unit === 'hour' ? 'hour' : 'day', expanded: o.expanded === true };
  } catch {
    return { unit: 'day', expanded: false };
  }
}

export function writePrefs(store: Pick<Storage, 'setItem'> | null, p: { unit: Unit; expanded: boolean }): void {
  try { store?.setItem(STORE_KEY, JSON.stringify(p)); } catch { /* private mode: not kept */ }
}

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

// The breakdown of one bar: its time, its total and each repo's count, the largest first.
export function tipHtml(b: Bin, colors: Map<string, string>, names: string[]): string {
  const rows = Object.entries(b.by).sort((x, y) => y[1] - x[1] || x[0].localeCompare(y[0]))
    .map(([r, c]) => `<div class="mc-tiprow"><span class="mc-sw" style="background:${colors.get(r) || '#888'}"></span>`
      + `<span>${esc(shortRepo(r, names))}</span><span class="mc-n">${c}</span></div>`).join('');
  return `<div class="mc-tiphead">${esc(`${b.label} ${tzLabel(b.start * 1000)}`)}${b.total ? '' : ' (none)'}</div>${rows}`
    + `<div class="mc-tiprow mc-tot"><span></span><span>total</span><span class="mc-n">${b.total}</span></div>`;
}

// The SVG of the bars. Only numbers and colors from the palette go in: no text of the answer.
export function barsSvg(bins: Bin[], colors: Map<string, string>, w: number, h: number): string {
  const n = Math.max(1, bins.length);
  const top = Math.max(1, ...bins.map((b) => b.total));
  const step = w / n;
  const gap = step > 4 ? 1 : 0;
  const order = [...colors.keys()];
  let out = '';
  bins.forEach((b, i) => {
    const x = (i * step).toFixed(2);
    const bw = Math.max(0.5, step - gap).toFixed(2);
    out += `<rect class="mc-hit" data-i="${i}" x="${x}" y="0" width="${bw}" height="${h}"></rect>`;
    let y = h;
    for (const r of order) {
      const c = b.by[r];
      if (!c) continue;
      const bh = (c / top) * h;
      y -= bh;
      out += `<rect data-i="${i}" x="${x}" y="${y.toFixed(2)}" width="${bw}" height="${bh.toFixed(2)}" fill="${colors.get(r)}"></rect>`;
    }
  });
  return `<svg class="mc-svg" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}" preserveAspectRatio="none">${out}</svg>`;
}

export class MergedChart extends HTMLElement {
  private merges: Merge[] = [];
  private bounds: Bounds = { since: 0, now: 0 };
  private at = 0;
  private view: View | null = null;
  private unit: Unit = 'day';
  private expanded = false;
  private bins: Bin[] = [];
  private colors = new Map<string, string>();
  private error = '';
  private historyOpen = false;
  private offTz: (() => void) | null = null;
  private drag: { x: number; view: View; moved: boolean } | null = null;

  connectedCallback(): void {
    const p = readPrefs(this.store());
    this.unit = p.unit;
    this.expanded = p.expanded;
    this.addEventListener('click', this.onClick);
    this.addEventListener('dblclick', this.onDbl);
    this.addEventListener('wheel', this.onWheel, { passive: false });
    this.addEventListener('mousedown', this.onDown);
    this.addEventListener('mousemove', this.onMove);
    this.addEventListener('mouseleave', this.onLeave);
    document.addEventListener('mouseup', this.onUp);
    this.offTz = onDisplayTz(() => this.render());
    if (!this.innerHTML) this.render();
  }

  disconnectedCallback(): void {
    this.removeEventListener('click', this.onClick);
    this.removeEventListener('dblclick', this.onDbl);
    this.removeEventListener('wheel', this.onWheel);
    this.removeEventListener('mousedown', this.onDown);
    this.removeEventListener('mousemove', this.onMove);
    this.removeEventListener('mouseleave', this.onLeave);
    document.removeEventListener('mouseup', this.onUp);
    this.offTz?.();
    this.offTz = null;
  }

  private store(): Storage | null {
    try { return window.localStorage; } catch { return null; }
  }

  // Keep the newest answer only: an older answer that comes late changes nothing.
  update(data: MergedAnswer | null | undefined): void {
    if (!data || !data.ok || !Array.isArray(data.merges)) {
      this.fail((data && data.error) || 'no answer');
      return;
    }
    const t = Number(data.generated_at);
    if (Number.isFinite(t)) {
      if (t < this.at) return;
      this.at = t;
    }
    const now = Number.isFinite(t) ? t : Date.now() / 1000;
    const since = Number.isFinite(Number(data.since)) ? Number(data.since) : now - MAX_SPAN.day;
    const prev = this.bounds;
    this.merges = data.merges.filter((m) => m && typeof m.repo === 'string' && Number.isFinite(m.at));
    this.bounds = { since, now };
    this.error = '';
    if (!this.view) this.view = defaultView(this.unit, this.bounds);
    else if (isLive(this.view, prev)) this.view = follow(this.view, this.bounds);
    this.render();
  }

  // A failed load: shown only while there is no data. Bars on screen stay.
  fail(why: string): void {
    if (this.merges.length || this.view) return;
    this.error = why;
    this.render();
  }

  get currentView(): View | null { return this.view; }

  setView(v: View): void {
    this.view = v;
    this.unit = v.unit;
    this.render();
  }

  // Whether the list of the merged PRs is open (#1074): the state of the total's button.
  setHistoryOpen(open: boolean): void {
    this.historyOpen = open;
    this.querySelector('[data-act="history"]')?.setAttribute('aria-expanded', String(open));
  }

  private save(): void { writePrefs(this.store(), { unit: this.unit, expanded: this.expanded }); }

  private width(): number {
    const el = this.querySelector('.mc-plot') as HTMLElement | null;
    const w = el?.clientWidth || this.clientWidth || 0;
    return Math.max(120, Math.round(w || 600));
  }

  // Each draw replaces the buttons (also the refresh of each minute): the one with the keyboard
  // focus gets it back.
  render(): void {
    const on = document.activeElement;
    const act = on && this.contains(on) ? on.getAttribute('data-act') : null;
    this.draw();
    if (act) (this.querySelector(`[data-act="${act}"]`) as HTMLElement | null)?.focus({ preventScroll: true });
  }

  private draw(): void {
    const zone = esc(tzLabel());
    const head = (total: string, button = false) => `<div class="mc-row"><span class="mc-title" title="PRs merged to the default branch, by repo (from the stored webhooks)">merged</span>`
      + (button
        ? `<button type="button" class="mc-total" data-act="history" aria-haspopup="dialog" aria-expanded="${this.historyOpen}" aria-controls="merged-history" aria-label="merged ${total}: list the merged PRs" title="list the merged PRs by board">${total}</button>`
        : `<span class="mc-total">${total}</span>`)
      + `<div class="mc-plot"></div>`
      + `<span class="mc-ctl">`
      + `<button type="button" data-act="day" class="${this.unit === 'day' ? 'on' : ''}" title="one bar per ${zone} day">Day</button>`
      + `<button type="button" data-act="hour" class="${this.unit === 'hour' ? 'on' : ''}" title="one bar per ${zone} hour">Hour</button>`
      + `<button type="button" data-act="in" title="zoom in (or the mouse wheel)">+</button>`
      + `<button type="button" data-act="out" title="zoom out">-</button>`
      + `<button type="button" data-act="reset" title="the default window (or a double-click)">Reset</button>`
      + `<button type="button" data-act="expand" aria-expanded="${this.expanded}">${this.expanded ? 'Compact' : 'Expand'}</button>`
      + `</span></div>`;
    this.classList.toggle('expanded', this.expanded);
    if (!this.view) {
      this.innerHTML = head(this.error ? `<span class="mc-err">${esc(this.error)}</span>` : '<span class="muted">loading...</span>');
      return;
    }
    const v = this.view;
    this.bins = binsOf(this.merges, v);
    this.colors = repoColors(this.merges);
    const names = [...this.colors.keys()];
    const total = this.bins.reduce((s, b) => s + b.total, 0);
    const peak = Math.max(0, ...this.bins.map((b) => b.total));
    this.innerHTML = head(`${total} in ${spanText(v)}`, true) + (this.expanded ? this.detailHtml(peak, names) : '')
      + '<div class="mc-tip" hidden></div>';
    const plot = this.querySelector('.mc-plot') as HTMLElement;
    const big = this.expanded ? (this.querySelector('.mc-big') as HTMLElement) : null;
    const target = big || plot;
    const w = Math.max(120, Math.round(target.clientWidth || this.width()));
    target.innerHTML = barsSvg(this.bins, this.colors, w, this.expanded ? 140 : 22);
  }

  private detailHtml(peak: number, names: string[]): string {
    const b = this.bins;
    const sums = new Map<string, number>();
    for (const x of b) for (const [r, c] of Object.entries(x.by)) sums.set(r, (sums.get(r) || 0) + c);
    const legend = [...sums.entries()].sort((x, y) => y[1] - x[1] || x[0].localeCompare(y[0]))
      .map(([r, c]) => `<span class="mc-leg"><span class="mc-sw" style="background:${this.colors.get(r)}"></span>${esc(shortRepo(r, names))} ${c}</span>`).join('');
    const mid = b[Math.floor(b.length / 2)];
    return `<div class="mc-detail"><div class="mc-yax"><span>${peak}</span><span>0</span></div><div class="mc-big"></div></div>`
      + `<div class="mc-xax"><span>${esc(b[0]?.label || '')}</span><span>${esc(mid?.label || '')}</span><span>${esc(b[b.length - 1]?.label || '')}</span></div>`
      + `<div class="mc-legend">${legend || '<span class="muted">no merges in this window</span>'}</div>`
      + `<div class="mc-hint muted">times in ${esc(tzLabel())}, wheel: zoom, drag: pan, double-click: reset, click a day: its hours</div>`;
  }

  // The place (0..1) of a pointer event in the bars, and the bin under it.
  private where(e: MouseEvent): { at: number; i: number } | null {
    const svg = this.querySelector('.mc-svg') as SVGElement | null;
    if (!svg) return null;
    const r = svg.getBoundingClientRect();
    if (!r.width) return null;
    const at = (e.clientX - r.left) / r.width;
    return { at, i: Math.floor(at * this.bins.length) };
  }

  private onClick = (e: Event): void => {
    const t = e.target as HTMLElement;
    const act = t.closest('button')?.getAttribute('data-act');
    if (act) {
      this.act(act);
      return;
    }
    if (this.drag?.moved) return;
    const rect = t.closest('rect');
    if (!rect || !this.view || this.view.unit !== 'day') return;
    const b = this.bins[Number(rect.getAttribute('data-i'))];
    if (!b) return;
    this.unit = 'hour';
    this.save();
    this.setView(dayHours(b, this.bounds));
  };

  act(a: string): void {
    if (a === 'history') {
      this.dispatchEvent(new CustomEvent('merged-history', { bubbles: true }));
      return;
    }
    if (a === 'expand') {
      this.expanded = !this.expanded;
      this.save();
      this.render();
      return;
    }
    if (!this.view) return;
    if (a === 'day' || a === 'hour') {
      if (this.unit === a) return;
      this.unit = a;
      this.save();
      this.setView(defaultView(a, this.bounds));
    } else if (a === 'in' || a === 'out') {
      this.setView(zoomView(this.view, a === 'in' ? 0.5 : 2, 0.5, this.bounds));
    } else if (a === 'reset') {
      this.setView(defaultView(this.unit, this.bounds));
    }
  }

  private onDbl = (e: Event): void => {
    if ((e.target as HTMLElement).closest('button') || !this.view) return;
    this.setView(defaultView(this.unit, this.bounds));
  };

  private onWheel = (e: WheelEvent): void => {
    if (!this.view || !(e.target as HTMLElement).closest('.mc-svg')) return;
    e.preventDefault();
    const w = this.where(e);
    this.setView(zoomView(this.view, e.deltaY < 0 ? 0.8 : 1.25, w ? w.at : 0.5, this.bounds));
  };

  private onDown = (e: MouseEvent): void => {
    if (!this.view || e.button !== 0 || !(e.target as HTMLElement).closest('.mc-svg')) return;
    this.drag = { x: e.clientX, view: this.view, moved: false };
  };

  private onMove = (e: MouseEvent): void => {
    if (this.drag && this.view) {
      const dx = e.clientX - this.drag.x;
      if (Math.abs(dx) > 3) this.drag.moved = true;
      if (this.drag.moved) {
        const svg = this.querySelector('.mc-svg') as SVGElement | null;
        const w = svg?.getBoundingClientRect().width || 1;
        const v = this.drag.view;
        this.setView(panView(v, (-dx / w) * (v.to - v.from), this.bounds));
        return;
      }
    }
    this.tip(e);
  };

  private onUp = (): void => {
    // The click after a drag must not zoom into a day: keep 'moved' until that click is done.
    if (this.drag) setTimeout(() => { this.drag = null; }, 0);
  };

  private onLeave = (): void => {
    const tip = this.querySelector('.mc-tip') as HTMLElement | null;
    if (tip) tip.hidden = true;
  };

  private tip(e: MouseEvent): void {
    const tip = this.querySelector('.mc-tip') as HTMLElement | null;
    if (!tip) return;
    const w = (e.target as HTMLElement).closest?.('.mc-svg') ? this.where(e) : null;
    const b = w ? this.bins[w.i] : undefined;
    if (!b) { tip.hidden = true; return; }
    tip.innerHTML = tipHtml(b, this.colors, [...this.colors.keys()]);
    tip.hidden = false;
    const box = this.getBoundingClientRect();
    const x = Math.min(Math.max(0, e.clientX - box.left + 12), Math.max(0, box.width - 220));
    tip.style.left = `${x}px`;
    tip.style.top = `${e.clientY - box.top + 14}px`;
  }
}

if (!customElements.get('merged-chart')) customElements.define('merged-chart', MergedChart);
