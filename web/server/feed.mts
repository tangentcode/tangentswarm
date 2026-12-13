// A lazy line feed from a long-running child process (the events panel, tangentswarm #508).
//
// createFeed({command, args}) returns a feed. feed.read() starts the child when it does not
// run, and gives the newest line it printed (a JSON body string). The first read waits for
// the first line, at most firstWaitMs. When no read came for idleMs, the child is stopped:
// a feed runs only while a page shows its data. A child that exits is started again on the
// next read, but not sooner than restartMs after the last start.
import { spawn as nodeSpawn } from 'node:child_process';
import type { ChildProcess, SpawnOptions } from 'node:child_process';

export interface FeedOptions {
  command: string;
  args: string[];
  idleMs?: number;
  firstWaitMs?: number;
  restartMs?: number;
  maxLine?: number;
  spawn?: (command: string, args: string[], opts: SpawnOptions) => ChildProcess;
  now?: () => number;
  log?: (msg: string) => void;
}

export interface Feed {
  read(): Promise<string>;
  stop(): void;
  readonly running: boolean;
}

export function errorBody(error: string): string {
  return JSON.stringify({ ok: false, generated_at: Math.round(Date.now() / 1000), error });
}

export function createFeed({
  command,
  args,
  idleMs = 60000,
  firstWaitMs = 15000,
  restartMs = 5000,
  maxLine = 8 << 20,
  spawn = nodeSpawn,
  now = Date.now,
  log = (msg: string) => console.error(msg),
}: FeedOptions): Feed {
  let child: ChildProcess | null = null;
  let latest: string | null = null;     // the newest complete line of the running child
  let lastError = '';
  let startedAt = -Infinity;
  let lastRead = 0;
  let idleTimer: ReturnType<typeof setInterval> | null = null;
  let waiters: Array<(body: string) => void> = [];

  function settle(body: string): void {
    const w = waiters;
    waiters = [];
    for (const f of w) f(body);
  }

  function stop(): void {
    if (idleTimer) { clearInterval(idleTimer); idleTimer = null; }
    const c = child;
    child = null;
    latest = null;
    if (c && c.exitCode === null && c.signalCode === null) c.kill('SIGTERM');
    settle(errorBody('feed stopped'));
  }

  function start(): void {
    startedAt = now();
    latest = null;
    let buf = '';
    let c: ChildProcess;
    try {
      c = spawn(command, args, { stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env } });
    } catch (e) {
      lastError = `spawn: ${(e as Error).message}`;
      settle(errorBody(lastError));
      return;
    }
    child = c;
    let err = '';
    c.stdout?.setEncoding('utf8');
    c.stdout?.on('data', (d: string) => {
      if (child !== c) return;
      buf += d;
      let i: number;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i).trim();
        buf = buf.slice(i + 1);
        if (!line) continue;
        latest = line;
        settle(line);
      }
      if (buf.length > maxLine) {          // a runaway line: drop it, never hold it all
        log(`feed ${args.join(' ')}: line over ${maxLine} bytes dropped`);
        buf = '';
      }
    });
    c.stderr?.on('data', (d: Buffer) => { err = (err + d).slice(-2000); });
    c.on('error', (e) => {
      if (child !== c) return;
      child = null;
      lastError = `spawn: ${e.message}`;
      settle(errorBody(lastError));
    });
    c.on('close', (code) => {
      if (child !== c) return;
      child = null;
      latest = null;
      lastError = `feed ended (exit ${code})${err ? `: ${err.trim().split('\n').pop()}` : ''}`;
      log(`feed ${args.join(' ')}: ${lastError}`);
      settle(errorBody(lastError));
    });
    if (!idleTimer) {
      idleTimer = setInterval(() => { if (now() - lastRead >= idleMs) stop(); }, Math.max(1000, Math.min(idleMs, 10000)));
      idleTimer.unref?.();
    }
  }

  function read(): Promise<string> {
    lastRead = now();
    if (!child) {
      if (now() - startedAt < restartMs) return Promise.resolve(errorBody(lastError || 'feed restarting'));
      start();
      if (!child) return Promise.resolve(errorBody(lastError));
    }
    if (latest !== null) return Promise.resolve(latest);
    return new Promise((resolve) => {
      let done = false;
      const t = setTimeout(() => {
        if (done) return;
        done = true;
        waiters = waiters.filter((f) => f !== finish);
        resolve(errorBody('feed: no data yet'));
      }, firstWaitMs);
      t.unref?.();
      const finish = (body: string): void => {
        if (done) return;
        done = true;
        clearTimeout(t);
        resolve(body);
      };
      waiters.push(finish);
    });
  }

  return { read, stop, get running() { return child !== null; } };
}
