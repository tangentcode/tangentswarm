// One sample a minute of some host numbers, kept for a fixed time (tangentswarm #854, #1044): the
// load of the past hour (load-history.mts), and the RAM and disk use (host-history.mts).
// The server samples all the time, also with no page open, so a new page shows the full time.
// The samples are also in a small JSON file ([[epoch s, value, ...], ...]), because each deploy
// restarts the server. The file is only a cache: a missing or bad file gives an empty history,
// and a failed write keeps the samples in memory.
import fs from 'node:fs';
import path from 'node:path';

export const SAMPLE_EVERY_S = 60;

export interface SampleHistoryOptions<S extends [number, ...unknown[]]> {
  name: string;                            // for the log
  read: (t: number) => S | null;           // one sample at t (whole epoch seconds); null = none now
  isSample: (s: unknown) => s is S;        // checks each entry of the file
  keepS: number;
  everyS?: number;
  file?: string;                           // '' = memory only
  now?: () => number;                      // epoch seconds
  log?: (msg: string) => void;
}

export function createSampleHistory<S extends [number, ...unknown[]]>({
  name, read, isSample, keepS, everyS = SAMPLE_EVERY_S, file = '', now = () => Date.now() / 1000,
  log = (msg) => console.error(msg),
}: SampleHistoryOptions<S>) {
  let samples: S[] = [];
  let timer: ReturnType<typeof setInterval> | null = null;
  let writeFailed = false;

  // Only the kept time, oldest first. A sample from the future (the clock went back) is dropped.
  const kept = (list: S[], t: number) => list.filter(([at]) => at <= t && at > t - keepS);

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
      if (!writeFailed) log(`${name}: ${(e as Error).message}`);   // once, not each minute
      writeFailed = true;
    }
  }

  // Take one sample. A restart right after a sample adds none, so the spacing stays even.
  function sample(): void {
    const t = now();
    samples = kept(samples, t);
    const last = samples[samples.length - 1];
    if (last && t - last[0] < everyS / 2) return;
    const s = read(Math.floor(t));   // floor: never in the future
    if (!s) return;
    samples.push(s);
    save();
  }

  return {
    sample,
    history: (): S[] => kept(samples, now()),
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
