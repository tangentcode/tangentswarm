// The last hour of host load for the header sparkline (tangentswarm #854).
// createLoadHistory() keeps one sample of the 1-minute load average per minute, for one hour
// (sample-history.mts).
import os from 'node:os';
import type { HostNow, HostSample } from './host-history.mts';
import { createSampleHistory, SAMPLE_EVERY_S } from './sample-history.mts';

export type LoadSample = [number, number];   // epoch seconds, 1-minute load average

export const LOAD_EVERY_S = SAMPLE_EVERY_S;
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

export function createLoadHistory({ read = () => os.loadavg()[0], keepS = LOAD_KEEP_S, ...rest }: LoadHistoryOptions = {}) {
  return createSampleHistory<LoadSample>({
    ...rest, name: 'load history', keepS, isSample,
    read: (t) => { const v = read(); return Number.isFinite(v) ? [t, round2(v)] : null; },
  });
}

export interface UptimeInput {
  now: number;
  displayTimezone: string;   // the zone of all times on the page (#855)
  load: number[];
  uptimeS: number;
  cpus: number;
  loadPerCpu: number;            // the load per core that holds worker starts; 0 = not known
  history: LoadSample[];
  host: HostNow;                 // RAM, swap and disk now (#1044)
  hostHistory: HostSample[];
}

// The body of /status/api/uptime and of the "uptime" push. load keeps its three averages for
// other readers; the page shows only the first. load_hold is the load that holds worker starts.
export function uptimeBody({ now, displayTimezone, load, uptimeS, cpus, loadPerCpu, history, host, hostHistory }: UptimeInput): string {
  return JSON.stringify({
    ok: true,
    now,
    display_timezone: displayTimezone,
    load: load.map(round2),
    load_hold: loadPerCpu > 0 ? round2(loadPerCpu * (cpus || 1)) : null,
    load_history: history,
    uptime_s: Math.round(uptimeS),
    cpus,
    host,
    host_history: hostHistory,
  });
}
