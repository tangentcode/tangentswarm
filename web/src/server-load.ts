// <server-load>: the 1-minute load average of the server and its past hour as a sparkline
// (tangentswarm #854, load-spark.ts). It is in the left part of the header (#962); the server time
// is <server-clock>. update(data) takes the same /status/api/uptime answer.
import type { UptimeAnswer } from './server-clock.ts';
import { loadTitle, sparkSamples, sparkSvg } from './load-spark.ts';

export class ServerLoad extends HTMLElement {
  private at = -Infinity;

  // Keep the newest answer only: an HTTP answer can arrive after a newer push.
  update(data: UptimeAnswer | null | undefined): void {
    if (!data || !data.ok || typeof data.now !== 'number' || data.now < this.at) return;
    this.at = data.now;
    const load = data.load?.[0];
    const known = typeof load === 'number' && Number.isFinite(load);
    const hold = typeof data.load_hold === 'number' && data.load_hold > 0 ? data.load_hold : null;
    const samples = sparkSamples(data.load_history, data.now);
    // The line ends at the number that is shown, not at the last whole minute.
    if (known && samples.length && samples[samples.length - 1][0] < data.now) samples.push([data.now, load]);
    this.classList.toggle('over', known && hold !== null && load >= hold);
    this.innerHTML = known ? `${sparkSvg(samples, data.now, hold)}<span>load <b>${load.toFixed(2)}</b></span>` : '';
    this.title = loadTitle(samples, hold, data.cpus);
  }
}

if (!customElements.get('server-load')) customElements.define('server-load', ServerLoad);
