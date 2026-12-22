// <server-clock>: the server time, the 1-minute load average and its past hour as a sparkline
// (tangentswarm #854, load-spark.ts), on one line.
// update(data) takes an /status/api/uptime answer. Between answers the clock runs on from the
// last server time with a local 1 s timer (no request).
// The link attribute ("live" or "polling") colors the dot in front.
// display_timezone of the answer is the zone of all times on the page (display-tz.ts, #855).
import { fmtTime24, setDisplayTz, tzLabel } from './display-tz.ts';
import { loadTitle, sparkSamples, sparkSvg } from './load-spark.ts';

export interface UptimeAnswer {
  ok: boolean;
  now: number;        // server time, epoch seconds
  display_timezone?: string;   // the zone of the times on the page (IANA)
  load?: number[];    // 1, 5 and 15 min load averages; only the first is shown
  load_hold?: number | null;            // the load that holds worker starts
  load_history?: [number, number][];    // [epoch s, 1 min load], the past hour
  cpus?: number;
}

interface ClockState { offsetMs: number; at: number }

export class ServerClock extends HTMLElement {
  private state: ClockState | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;
  private linkText = '';
  private loadText = '1-minute load average';
  private timeEl = document.createElement('span');
  private loadEl = document.createElement('span');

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
    this.drawLoad(data);
    this.draw();
  }

  set link(v: 'live' | 'polling') {
    this.setAttribute('link', v);
    this.linkText = v === 'live' ? 'live push' : 'polling, live push reconnecting';
    this.setTitle();
  }

  private setTitle(): void {
    this.title = ['server time', this.loadText, this.linkText].filter(Boolean).join(' · ');
  }

  // The load part changes only with an answer, so the 1 s timer does not draw the SVG again.
  private drawLoad(data: UptimeAnswer): void {
    const load = data.load?.[0];
    const known = typeof load === 'number' && Number.isFinite(load);
    const hold = typeof data.load_hold === 'number' && data.load_hold > 0 ? data.load_hold : null;
    const samples = sparkSamples(data.load_history, data.now);
    // The line ends at the number that is shown, not at the last whole minute.
    if (known && samples.length && samples[samples.length - 1][0] < data.now) samples.push([data.now, load]);
    this.loadEl.className = known && hold !== null && load >= hold ? 'load over' : 'load';
    this.loadEl.innerHTML = known ? ` · load <b>${load.toFixed(2)}</b>${sparkSvg(samples, data.now, hold)}` : '';
    this.loadText = loadTitle(samples, hold, data.cpus);
    this.setTitle();
  }

  draw(): void {
    const s = this.state;
    if (!s) return;
    const now = Date.now() + s.offsetMs;
    this.timeEl.textContent = `${fmtTime24(now)} ${tzLabel(now)}`;
    if (this.timeEl.parentNode !== this) this.replaceChildren(this.timeEl, this.loadEl);
  }
}

if (!customElements.get('server-clock')) customElements.define('server-clock', ServerClock);
