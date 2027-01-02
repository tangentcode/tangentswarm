// <host-bars>: the RAM and disk use of the server as two small vertical bars in the header
// (tangentswarm #1044). Each bar fills from the bottom, and its color goes from green to red.
// Hover, focus or a tap opens the exact numbers and a sparkline of the past six hours. A click pins
// them open, so it works on a phone; a second click, a click outside or Escape closes them.
// update(data) takes the same /status/api/uptime answer as <server-load>. The numbers come from
// server/host-history.mts.
import type { UptimeAnswer } from './server-clock.ts';
import { sparkSamples, sparkSvg } from './load-spark.ts';
import type { LoadSample } from './load-spark.ts';

export interface HostNow {   // bytes; null = the server cannot read it
  ram: { total: number; available: number; swap_total: number; swap_free: number } | null;
  disk: { path: string; used: number; free: number } | null;
}

export type Level = 'green' | 'gold' | 'orange' | 'red';

// The used share (%) where each color starts: green under gold, red only above its number.
// This is the one place to tune them. The colors themselves are in style.css (.hb).
export const LEVELS = { gold: 60, orange: 75, red: 90 };

export function hostLevel(pct: number): Level {
  if (pct > LEVELS.red) return 'red';
  if (pct >= LEVELS.orange) return 'orange';
  if (pct >= LEVELS.gold) return 'gold';
  return 'green';
}

export const HOST_WINDOW_S = 6 * 3600;
const SPARK = { w: 240, h: 48, windowS: HOST_WINDOW_S, max: 100 };

const GB = 1024 ** 3;   // as free -h and df -h count
const gb = (bytes: number) => (bytes / GB).toFixed(1);

export interface HostReading { pct: number; text: string }

export function ramReading(ram: HostNow['ram'] | undefined): HostReading | null {
  if (!ram || !(ram.total > 0)) return null;
  const used = ram.total - ram.available;
  const swap = ram.swap_total > 0 ? `swap ${gb(ram.swap_total - ram.swap_free)} / ${gb(ram.swap_total)} GB` : 'no swap';
  return { pct: (used / ram.total) * 100, text: `RAM ${gb(used)} / ${gb(ram.total)} GB used, ${gb(ram.available)} GB free (${swap})` };
}

export function diskReading(disk: HostNow['disk'] | undefined): HostReading | null {
  if (!disk || !(disk.used + disk.free > 0)) return null;
  const pct = (disk.used / (disk.used + disk.free)) * 100;
  return { pct, text: `Disk ${Math.round(pct)}% of ${disk.path} used, ${Math.round(disk.free / GB)} GB free` };
}

// One value of the history rows ([epoch s, RAM %, disk %]) as sparkline samples. A row with no
// value (not readable then) is left out, so the line has a hole there.
export function hostSamples(history: unknown, column: 1 | 2, now: number): LoadSample[] {
  if (!Array.isArray(history)) return [];
  return sparkSamples(history.map((r) => (Array.isArray(r) ? [r[0], r[column]] : null)), now, HOST_WINDOW_S);
}

const BARS = [
  { key: 'ram', label: 'RAM', column: 1 },
  { key: 'disk', label: 'Disk', column: 2 },
] as const;
type Key = typeof BARS[number]['key'];

export const EDGE = 8;   // px between the details and the edge of the screen

// Keep open details inside the visible width: the button can be at either end of a row. The details
// are at the left edge of the parent of anchor, below it. Also for <ci-badges> (#1071).
export function placePop(anchor: HTMLElement, pop: HTMLElement): void {
  const at = anchor.getBoundingClientRect();
  const room = (window.visualViewport?.width ?? window.innerWidth) - pop.offsetWidth - EDGE;
  pop.style.left = `${Math.round(Math.max(EDGE, Math.min(at.left, room)) - at.left)}px`;
}

export class HostBars extends HTMLElement {
  private at = -Infinity;
  private openKey: Key | null = null;
  private pinned = false;

  get isOpen(): boolean { return this.openKey !== null; }

  // The buttons are made one time; update() changes only what is in them, so a push while the
  // details are open does not take the focus or the hover away.
  connectedCallback(): void {
    if (!this.firstElementChild) this.build();
    document.addEventListener('click', this.onDocClick);
    document.addEventListener('keydown', this.onKey);
  }

  disconnectedCallback(): void {
    document.removeEventListener('click', this.onDocClick);
    document.removeEventListener('keydown', this.onKey);
    this.close();
  }

  // Keep the newest answer only: an HTTP answer can arrive after a newer push.
  update(data: UptimeAnswer | null | undefined): void {
    if (!data || !data.ok || typeof data.now !== 'number' || data.now < this.at) return;
    this.at = data.now;
    this.hidden = !data.host;   // an older server
    if (!data.host) { this.close(); return; }
    this.draw('ram', ramReading(data.host.ram), data);
    this.draw('disk', diskReading(data.host.disk), data);
    this.place();
  }

  private build(): void {
    this.hidden = true;   // until the first answer
    this.innerHTML = BARS.map(({ key, label }) => `<span class="hb" data-key="${key}">`
      + `<button type="button" class="hb-btn" aria-expanded="false" aria-controls="hb-pop-${key}">`
      + `<span class="hb-track"><span class="hb-fill"></span></span><span>${label}</span></button>`
      + `<div class="hb-pop" id="hb-pop-${key}" role="tooltip" hidden><div class="hb-text"></div><div class="hb-spark"></div></div></span>`).join('');
    for (const { key } of BARS) {
      const wrap = this.bar(key);
      wrap.addEventListener('mouseenter', () => { if (!this.pinned) this.show(key); });
      wrap.addEventListener('mouseleave', () => { if (!this.pinned) this.close(); });
      wrap.addEventListener('focusin', () => { if (!this.pinned) this.show(key); });
      wrap.addEventListener('focusout', () => { if (!this.pinned) this.close(); });
      this.inBar(key, '.hb-btn').addEventListener('click', () => {
        if (this.pinned && this.openKey === key) { this.close(); return; }
        this.pinned = true;
        this.show(key);
      });
    }
  }

  private bar(key: Key): HTMLElement { return this.querySelector(`.hb[data-key="${key}"]`) as HTMLElement; }
  private inBar(key: Key, sel: string): HTMLElement { return this.bar(key).querySelector(sel) as HTMLElement; }

  private draw(key: Key, reading: HostReading | null, data: UptimeAnswer): void {
    const { label, column } = BARS.find((b) => b.key === key)!;
    const text = reading ? reading.text : `${label}: not known`;
    this.bar(key).dataset.level = reading ? hostLevel(reading.pct) : 'unknown';
    this.inBar(key, '.hb-fill').style.height = `${reading ? Math.max(0, Math.min(100, reading.pct)).toFixed(1) : 0}%`;
    this.inBar(key, '.hb-btn').setAttribute('aria-label', text);
    this.inBar(key, '.hb-text').textContent = text;
    const samples = hostSamples(data.host_history, column, data.now);
    // The line ends at the number that is shown, not at the last whole minute.
    if (reading && samples.length && samples[samples.length - 1][0] < data.now) samples.push([data.now, reading.pct]);
    const svg = sparkSvg(samples, data.now, LEVELS.red, SPARK);
    const v = samples.map((s) => s[1]);
    this.inBar(key, '.hb-spark').innerHTML = svg
      ? `${svg}<div class="hb-axis"><span>${HOST_WINDOW_S / 3600} h ago</span>`
        + `<span>${Math.round(Math.min(...v))}% to ${Math.round(Math.max(...v))}%</span><span>now</span></div>`
      : '<div class="hb-axis">no history yet</div>';
  }

  private show(key: Key): void {
    this.openKey = key;
    this.toggle();
    this.place();
  }

  private close(): void {
    this.openKey = null;
    this.pinned = false;
    this.toggle();
  }

  private toggle(): void {
    for (const { key } of BARS) {
      const on = key === this.openKey;
      this.inBar(key, '.hb-pop').hidden = !on;
      this.inBar(key, '.hb-btn').setAttribute('aria-expanded', String(on));
    }
  }

  private place(): void {
    if (this.openKey) placePop(this.bar(this.openKey), this.inBar(this.openKey, '.hb-pop'));
  }

  private onDocClick = (e: Event): void => { if (this.isOpen && !e.composedPath().includes(this)) this.close(); };
  private onKey = (e: KeyboardEvent): void => { if (e.key === 'Escape' && this.isOpen) this.close(); };
}

if (!customElements.get('host-bars')) customElements.define('host-bars', HostBars);
