// The last hour of host load for the header sparkline (tangentswarm #854).
// createLoadHistory() keeps one sample of the 1-minute load average per minute, for one hour.
// The server samples all the time, also with no page open, so a new page shows the full hour.
// The samples are also in a small JSON file ([[epoch s, load], ...]), because each deploy
// restarts the server. The file is only a cache: a missing or bad file gives an empty history,
// and a failed write keeps the samples in memory.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

export type LoadSample = [number, number];   // epoch seconds, 1-minute load average

export const LOAD_EVERY_S = 60;
export const LOAD_KEEP_S = 3600;

const round2 = (x: number) => Math.round(x * 100) / 100;

const isSample = (s: unknown): s is LoadSample => Array.isArray(s) && s.length === 2
  && s.every((x) => typeof x === 'number' && Number.isFinite(x) && x >= 0);

export interface LoadHistoryOptions {
  file?: string;                 // '' = memory only
  now?: () => number;            // epoch seconds
  read?: () => number;           // the 1-minute load average
  everyS?: number;
  keepS?: number;
  log?: (msg: string) => void;
}

export function createLoadHistory({
  file = '', now = () => Date.now() / 1000, read = () => os.loadavg()[0],
  everyS = LOAD_EVERY_S, keepS = LOAD_KEEP_S, log = (msg) => console.error(msg),
}: LoadHistoryOptions = {}) {
  let samples: LoadSample[] = [];
  let timer: ReturnType<typeof setInterval> | null = null;
  let writeFailed = false;

  // Only the kept hour, oldest first. A sample from the future (the clock went back) is dropped.
  const kept = (list: LoadSample[], t: number) => list.filter(([at]) => at <= t && at > t - keepS);

  function restore(): void {
    if (!file) return;
    try {
      const data = JSON.parse(fs.readFileSync(file, 'utf8'));
      if (Array.isArray(data)) samples = kept(data.filter(isSample), now()).sort((a, b) => a[0] - b[0]);
    } catch { /* no file yet, or a bad one: start empty */ }
  }

  function save(): void {
    if (!file) return;
    const tmp = `${file}.${process.pid}.tmp`;   // a second server (a test copy) has its own
    try {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(tmp, JSON.stringify(samples));
      fs.renameSync(tmp, file);
      writeFailed = false;
    } catch (e) {
      try { fs.rmSync(tmp, { force: true }); } catch { /* nothing to remove */ }
      if (!writeFailed) log(`load history: ${(e as Error).message}`);   // once, not each minute
      writeFailed = true;
    }
  }

  // Take one sample. A restart right after a sample adds none, so the spacing stays even.
  function sample(): void {
    const t = now();
    samples = kept(samples, t);
    const last = samples[samples.length - 1];
    if (last && t - last[0] < everyS / 2) return;
    const v = read();
    if (!Number.isFinite(v)) return;
    samples.push([Math.floor(t), round2(v)]);   // floor: never in the future
    save();
  }

  return {
    sample,
    history: (): LoadSample[] => kept(samples, now()),
    start(): void {
      if (timer) return;
      restore();
      sample();
      timer = setInterval(sample, everyS * 1000);
      timer.unref();
    },
    stop(): void {
      if (timer) clearInterval(timer);
      timer = null;
    },
  };
}

export interface UptimeInput {
  now: number;
  displayTimezone: string;   // the zone of all times on the page (#855)
  load: number[];
  uptimeS: number;
  cpus: number;
  loadPerCpu: number;            // the load per core that holds worker starts; 0 = not known
  history: LoadSample[];
}

// The body of /status/api/uptime and of the "uptime" push. load keeps its three averages for
// other readers; the page shows only the first. load_hold is the load that holds worker starts.
export function uptimeBody({ now, displayTimezone, load, uptimeS, cpus, loadPerCpu, history }: UptimeInput): string {
  return JSON.stringify({
    ok: true,
    now,
    display_timezone: displayTimezone,
    load: load.map(round2),
    load_hold: loadPerCpu > 0 ? round2(loadPerCpu * (cpus || 1)) : null,
    load_history: history,
    uptime_s: Math.round(uptimeS),
    cpus,
  });
}
