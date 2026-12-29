// One long-running child process that answers each read with one snapshot (tangentswarm #966).
//
// createSnapshotter({command, args}) returns a snapshotter. snapshotter.read() starts the child
// when it does not run, writes one line to its stdin, and gives the one JSON line that the child
// prints for it. The child does no work between two reads. When no read came for idleMs, it is
// stopped: it runs only while a page shows its data. Reads at the same time share one request.
// A child that gives no answer in timeoutMs is killed. After a crash or a kill, that read gives
// an error, and the next read starts a new child.
import { spawn as nodeSpawn } from 'node:child_process';
import type { ChildProcess, SpawnOptions } from 'node:child_process';

export interface Answer { status: number; body: string }

export interface SnapshotterOptions {
  command: string;
  args: string[];
  idleMs?: number;
  timeoutMs?: number;
  spawn?: (command: string, args: string[], opts: SpawnOptions) => ChildProcess;
}

export interface Snapshotter {
  read(): Promise<Answer>;
  stop(): void;
  readonly running: boolean;
}

function failure(error: string, detail = ''): Answer {
  return { status: 500, body: JSON.stringify({ ok: false, error, ...(detail ? { detail } : {}) }) };
}

export function createSnapshotter({
  command,
  args,
  idleMs = 60000,
  timeoutMs = 20000,
  spawn = nodeSpawn,
}: SnapshotterOptions): Snapshotter {
  let child: ChildProcess | null = null;
  let inflight: Promise<Answer> | null = null;
  let settle: ((a: Answer) => void) | null = null;   // answers the read that waits
  let idleTimer: ReturnType<typeof setTimeout> | null = null;

  // Forget the child first, so nothing it still sends or reports reaches a later read.
  function drop(signal: NodeJS.Signals, why: Answer): void {
    if (idleTimer) { clearTimeout(idleTimer); idleTimer = null; }
    const c = child;
    child = null;
    if (c && c.exitCode === null && c.signalCode === null) c.kill(signal);
    settle?.(why);
  }

  function start(): void {
    const c = spawn(command, args, { stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env } });
    child = c;
    let parts: string[] = [];
    let err = '';
    c.stdin?.on('error', () => { /* it ended: 'close' tells */ });
    c.stdout?.setEncoding('utf8');
    c.stdout?.on('data', (d: string) => {
      if (child !== c) return;
      const end = d.indexOf('\n');
      if (end < 0) { parts.push(d); return; }
      const line = parts.join('') + d.slice(0, end);
      parts = [];
      let data: { ok?: unknown };
      try {
        data = JSON.parse(line);
      } catch {
        drop('SIGKILL', failure('dump failed (bad answer)', err.slice(-500)));
        return;
      }
      settle?.({ status: data?.ok ? 200 : 503, body: JSON.stringify(data) });   // compact, as ws.mts stableKey reads it
    });
    c.stderr?.on('data', (d: Buffer) => { err = (err + d).slice(-2000); });
    c.on('error', (e) => { if (child === c) drop('SIGKILL', failure(`spawn: ${e.message}`)); });
    c.on('close', (code) => {
      if (child === c) drop('SIGKILL', failure(`dump failed (exit ${code})`, err.slice(-500)));
    });
  }

  function read(): Promise<Answer> {
    if (inflight) return inflight;
    if (idleTimer) { clearTimeout(idleTimer); idleTimer = null; }
    const answer = new Promise<Answer>((resolve) => {
      const timer = setTimeout(() => drop('SIGKILL', failure(`dump failed (no answer in ${timeoutMs} ms)`)), timeoutMs);
      settle = (a) => {
        clearTimeout(timer);
        settle = null;
        inflight = null;
        if (child) {
          idleTimer = setTimeout(stop, idleMs);
          idleTimer.unref?.();
        }
        resolve(a);
      };
      try {
        if (!child) start();
        child?.stdin?.write('\n');
      } catch (e) {
        drop('SIGKILL', failure(`spawn: ${(e as Error).message}`));
      }
    });
    if (settle) inflight = answer;   // null: it failed at once, so the next read starts again
    return answer;
  }

  function stop(): void {
    drop('SIGTERM', failure('the reader stopped'));
  }

  return { read, stop, get running() { return child !== null; } };
}
