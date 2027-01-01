// <server-clock>: the server time. The load of the same answer is <server-load> (#962).
// update(data) takes an /status/api/uptime answer. Between answers the clock runs on from the
// last server time with a local 1 s timer (no request).
// The link attribute ("live" or "polling") colors the dot in front.
// display_timezone of the answer is the zone of all times on the page (display-tz.ts, #855).
import type { HostNow } from './host-bars.ts';
import { fmtTime24, setDisplayTz, tzLabel } from './display-tz.ts';

export interface UptimeAnswer {
  ok: boolean;
  now: number;        // server time, epoch seconds
  display_timezone?: string;   // the zone of the times on the page (IANA)
  load?: number[];    // 1, 5 and 15 min load averages; only the first is shown
  load_hold?: number | null;            // the load that holds worker starts
  load_history?: [number, number][];    // [epoch s, 1 min load], the past hour
  cpus?: number;
  host?: HostNow;                       // RAM, swap and disk now (#1044)
  host_history?: [number, number | null, number | null][];   // [epoch s, RAM %, disk %], the past 6 hours
}

interface ClockState { offsetMs: number; at: number }

export class ServerClock extends HTMLElement {
  private state: ClockState | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;
  private linkText = '';

  connectedCallback(): void {
    this.setTitle();
    this.timer = setInterval(() => this.draw(), 1000);
  }

  disconnectedCallback(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  // Keep the newest answer only: an HTTP answer can arrive after a newer push.
  update(data: UptimeAnswer | null | undefined): void {
    if (!data || !data.ok || typeof data.now !== 'number') return;
    if (this.state && data.now < this.state.at) return;
    this.state = { offsetMs: data.now * 1000 - Date.now(), at: data.now };
    setDisplayTz(data.display_timezone);
    this.draw();
  }

  set link(v: 'live' | 'polling') {
    this.setAttribute('link', v);
    this.linkText = v === 'live' ? 'live push' : 'polling, live push reconnecting';
    this.setTitle();
  }

  private setTitle(): void {
    this.title = ['server time', this.linkText].filter(Boolean).join(' · ');
  }

  draw(): void {
    const s = this.state;
    if (!s) return;
    const now = Date.now() + s.offsetMs;
    this.textContent = `${fmtTime24(now)} ${tzLabel(now)}`;
  }
}

if (!customElements.get('server-clock')) customElements.define('server-clock', ServerClock);
