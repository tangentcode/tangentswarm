// The RAM and disk use of the host for the two bars of the header (tangentswarm #1044).
// readHost() gives the numbers now; createHostHistory() keeps one sample of the two used shares
// per minute, for six hours (sample-history.mts). No command runs.
// RAM used is MemTotal - MemAvailable of /proc/meminfo, the measure of the launch memory gate.
// Disk is the filesystem of the home directory: statfs, the call under Python's shutil.disk_usage.
// The used share is used / (used + free to us), as df shows it: blocks that only root can use
// count as neither.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createSampleHistory } from './sample-history.mts';

export interface MemNow { total: number; available: number; swap_total: number; swap_free: number }   // bytes
export interface DiskNow { path: string; used: number; free: number }                                // bytes
export interface HostNow { ram: MemNow | null; disk: DiskNow | null }   // null = cannot be read
export type HostSample = [number, number | null, number | null];   // epoch seconds, RAM used %, disk used %

export const HOST_KEEP_S = 6 * 3600;

export function parseMeminfo(text: string): MemNow | null {
  const bytes = (key: string): number | null => {
    const m = new RegExp(`^${key}:\\s+(\\d+) kB`, 'm').exec(text);
    return m ? Number(m[1]) * 1024 : null;
  };
  const total = bytes('MemTotal');
  const available = bytes('MemAvailable');
  if (!total || available === null) return null;
  return { total, available, swap_total: bytes('SwapTotal') ?? 0, swap_free: bytes('SwapFree') ?? 0 };
}

export interface HostSources {
  meminfo?: () => string;
  statfs?: (dir: string) => { bsize: number; blocks: number; bfree: number; bavail: number };
  home?: string;
}

// Each number on its own: when one source fails, the other one still shows.
export function readHost({
  meminfo = () => fs.readFileSync('/proc/meminfo', 'utf8'), statfs = (dir) => fs.statfsSync(dir),
  home = os.homedir(),
}: HostSources = {}): HostNow {
  let ram: MemNow | null = null;
  let disk: DiskNow | null = null;
  try { ram = parseMeminfo(meminfo()); } catch { /* no /proc: not known */ }
  try {
    const s = statfs(home);
    const used = (s.blocks - s.bfree) * s.bsize;
    const free = s.bavail * s.bsize;
    if (used + free > 0) disk = { path: path.dirname(home), used, free };   // "/home", as people say it
  } catch { /* not known */ }
  return { ram, disk };
}

const pct = (used: number, total: number) => Math.round((used / total) * 1000) / 10;

// The two used shares of a reading, or null when neither is known.
export function hostSample(t: number, { ram, disk }: HostNow): HostSample | null {
  if (!ram && !disk) return null;
  return [t, ram && pct(ram.total - ram.available, ram.total), disk && pct(disk.used, disk.used + disk.free)];
}

const isPct = (x: unknown) => x === null || (typeof x === 'number' && x >= 0 && x <= 100);
const isSample = (s: unknown): s is HostSample => Array.isArray(s) && s.length === 3
  && typeof s[0] === 'number' && Number.isFinite(s[0]) && isPct(s[1]) && isPct(s[2]);

export interface HostHistoryOptions {
  file?: string;                 // '' = memory only
  now?: () => number;            // epoch seconds
  read?: () => HostNow;
  log?: (msg: string) => void;
}

export function createHostHistory({ read = () => readHost(), ...rest }: HostHistoryOptions = {}) {
  return createSampleHistory<HostSample>({
    ...rest, name: 'host history', keepS: HOST_KEEP_S, isSample, read: (t) => hostSample(t, read()),
  });
}
