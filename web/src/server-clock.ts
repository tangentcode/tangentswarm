// <server-clock>: the server time and load averages on one line, like `uptime`.
// update(data) takes an /status/api/uptime answer ({now, tz, load}). Between answers the
// clock runs on from the last server time with a local 1 s timer (no request).
// The link attribute ("live" or "polling") colors the dot in front.
export interface UptimeAnswer {
  ok: boolean;
  now: number;        // server time, epoch seconds
  tz?: string;        // server time zone (IANA)
  load?: number[];    // 1, 5 and 15 min load averages
}

interface ClockState { offsetMs: number; tz: string; load: number[]; at: number }

export class ServerClock extends HTMLElement {
  private state: ClockState | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;

  connectedCallback(): void {
    if (!this.title) this.title = 'server time and load averages (1, 5, 15 min)';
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
    this.state = { offsetMs: data.now * 1000 - Date.now(), tz: data.tz || 'UTC', load: data.load || [], at: data.now };
    this.draw();
  }

  set link(v: 'live' | 'polling') {
    this.setAttribute('link', v);
    this.title = `server time and load averages (1, 5, 15 min) · ${v === 'live' ? 'live push' : 'polling, live push reconnecting'}`;
  }

  draw(): void {
    const s = this.state;
    if (!s) return;
    const now = new Date(Date.now() + s.offsetMs);
    let t: string;
    try {
      t = now.toLocaleTimeString('en-GB', { timeZone: s.tz, timeZoneName: 'short' });
    } catch {
      t = `${now.toISOString().slice(11, 19)} UTC`;
    }
    this.textContent = `${t} · load ${s.load.map((x) => Number(x).toFixed(2)).join(' ')}`;
  }
}

if (!customElements.get('server-clock')) customElements.define('server-clock', ServerClock);
