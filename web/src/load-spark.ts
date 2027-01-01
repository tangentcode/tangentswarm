// The load sparkline of the header (tangentswarm #854): the past hour of the 1-minute load
// average as a small inline SVG, with a dashed line at the load that holds worker starts.
// Pure functions, no DOM. The numbers come from /status/api/uptime (server/load-history.mts).
export type LoadSample = [number, number];   // epoch seconds, load

export const SPARK_W = 72;
export const SPARK_H = 16;
export const SPARK_WINDOW_S = 3600;
const GAP_S = 180;   // no line over a longer hole (the server was down)
const PAD = 1;

const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

// The samples of the window before now (the past hour), oldest first. Bad entries are dropped.
export function sparkSamples(history: unknown, now: number, windowS = SPARK_WINDOW_S): LoadSample[] {
  if (!Array.isArray(history)) return [];
  return history
    .filter((s): s is LoadSample => Array.isArray(s) && num(s[0]) && num(s[1]) && s[1] >= 0
      && s[0] <= now && s[0] >= now - windowS)
    .sort((a, b) => a[0] - b[0]);
}

// The SVG, or '' with fewer than two samples (an older server, or the first minute). The right
// edge is now. The scale starts at 0 and always has the hold line in it, so the height of the
// line shows how near the load is to the limit. The RAM and disk sparkline (#1044, host-bars.ts)
// has another size and window, and a fixed top (100%).
export interface SparkShape { w: number; h: number; windowS: number; max?: number }
const LOAD_SHAPE: SparkShape = { w: SPARK_W, h: SPARK_H, windowS: SPARK_WINDOW_S };

export function sparkSvg(samples: LoadSample[], now: number, hold: number | null, { w, h, windowS, max }: SparkShape = LOAD_SHAPE): string {
  if (samples.length < 2) return '';
  const top = max ?? Math.max(hold ?? 0, ...samples.map((s) => s[1]), 0.01) * 1.05;
  const x = (t: number) => (w - PAD - ((now - t) / windowS) * (w - 2 * PAD)).toFixed(1);
  const y = (v: number) => (h - PAD - (v / top) * (h - 2 * PAD)).toFixed(1);
  let d = '';
  samples.forEach(([t, v], i) => {
    const joined = i > 0 && t - samples[i - 1][0] <= GAP_S;
    d += `${joined ? 'L' : 'M'}${x(t)} ${y(v)}`;
  });
  const line = hold === null ? ''
    : `<line class="ls-hold" x1="0" x2="${w}" y1="${y(hold)}" y2="${y(hold)}"/>`;
  return `<svg class="load-spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">`
    + `${line}<path class="ls-line" d="${d}"/></svg>`;
}

// The tooltip text of the load: what the number is, the range of the hour, and the hold limit.
export function loadTitle(samples: LoadSample[], hold: number | null, cpus?: number): string {
  const parts = ['1-minute load average'];
  if (samples.length >= 2) {
    const v = samples.map((s) => s[1]);
    parts.push(`past hour ${Math.min(...v).toFixed(2)} to ${Math.max(...v).toFixed(2)}`);
  }
  if (hold !== null) parts.push(`worker starts hold at ${hold.toFixed(1)}${cpus ? ` (${cpus} CPUs)` : ''}`);
  return parts.join(' · ');
}
