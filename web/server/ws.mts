// Live push over a WebSocket (RFC 6455, no library) for the web/ pages.
//
// createPushHub({topics, ...}) returns a hub. hub.handleUpgrade(req, socket) is the http
// server's 'upgrade' handler. While at least one client is connected, a 1 s ticker reads
// each topic on its own period and sends it to each client only when it changed for that
// client. With no client connected there is no timer.
//
// topics: {name: async (arg) => JSON body string}. These topics are per client:
//   pane    sent only to a client that asked for a pane: {"type":"pane","id":"%NNN"|null}
//   boards, events
//           sent only to a client that turned the topic on: {"type":<topic>,"on":true|false}
//           (boards: the Boards view; events: the events panel, #508)
// Every other topic goes to every client (version: the served build sha, #528).
// hub.nudge(topic) reads and pushes a topic at once (the boards after a board event, #642).
// A push is {"type":<topic>,"data":<body>}, plus
// "id" for a pane. Client frames must be masked and unfragmented, at most maxIn bytes.
import crypto from 'node:crypto';
import type { IncomingMessage } from 'node:http';
import type { Duplex } from 'node:stream';

export type TopicReader = (arg?: string) => Promise<string>;
export type Topics = Partial<Record<'uptime' | 'windows' | 'limits' | 'pane' | 'boards' | string, TopicReader>>;

// The topics that a client turns on and off with {"type":<topic>,"on":true|false}.
export const SUBSCRIPTIONS = new Set(['boards', 'events']);

export interface Frame { fin: boolean; op: number; payload: Buffer }

interface Client {
  sock: Duplex;
  buf: Buffer;
  pane: string | null;
  subs: Set<string>;
  sent: Map<string, string>;
  missedPongs: number;
  closed: boolean;
}

export interface HubOptions {
  topics: Topics;
  path?: string;
  every?: Record<string, number>;
  tickMs?: number;
  maxClients?: number;
  maxIn?: number;
  maxBuffered?: number;
  first?: string[];
  log?: (msg: string) => void;
}

export const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
export const PANE_ID_RE = /^%\d{1,7}$/;

export function acceptKey(key: string): string {
  return crypto.createHash('sha1').update(key + WS_GUID).digest('base64');
}

// One server frame (never masked).
export function wsFrame(op: number, payload: Buffer): Buffer {
  const len = payload.length;
  let head: Buffer;
  if (len < 126) {
    head = Buffer.from([0x80 | op, len]);
  } else if (len < 65536) {
    head = Buffer.alloc(4);
    head[0] = 0x80 | op; head[1] = 126; head.writeUInt16BE(len, 2);
  } else {
    head = Buffer.alloc(10);
    head[0] = 0x80 | op; head[1] = 127; head.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([head, payload]);
}

// Parse the complete client frames at the start of buf.
// Returns {frames: [{fin, op, payload}], rest, error}: error is a close code (1002 not
// masked, 1009 too big) and then the connection must close.
export function parseFrames(buf: Buffer, maxIn: number): { frames: Frame[]; rest: Buffer; error: number | null } {
  const frames: Frame[] = [];
  let b = buf;
  for (;;) {
    if (b.length < 2) break;
    const fin = (b[0] & 0x80) !== 0;
    const op = b[0] & 0x0f;
    const masked = (b[1] & 0x80) !== 0;
    let len = b[1] & 0x7f;
    let off = 2;
    if (len === 126) {
      if (b.length < 4) break;
      len = b.readUInt16BE(2); off = 4;
    } else if (len === 127) {
      if (b.length < 10) break;
      const big = b.readBigUInt64BE(2);
      len = big > BigInt(maxIn) ? maxIn + 1 : Number(big); off = 10;
    }
    if (!masked) return { frames, rest: b, error: 1002 };
    if (len > maxIn) return { frames, rest: b, error: 1009 };
    if (b.length < off + 4 + len) break;
    const mask = b.subarray(off, off + 4);
    const payload = Buffer.from(b.subarray(off + 4, off + 4 + len));
    for (let i = 0; i < payload.length; i += 1) payload[i] ^= mask[i & 3];
    frames.push({ fin, op, payload });
    b = b.subarray(off + 4 + len);
  }
  return { frames, rest: b, error: null };
}

// The change-detection key of a body: without its generated_at time. For boards also
// without snapshot_at: the swarm rewrites its board snapshot often with the same cards,
// and a board answer is large.
export function stableKey(body: string, topic: string): string {
  const k = body.replace(/"generated_at":[0-9.]+,?/, '');
  return topic === 'boards' ? k.replace(/"snapshot_at":[0-9.]+/g, '') : k;
}

export const DEFAULT_EVERY: Record<string, number> = { uptime: 5, windows: 3, limits: 15, pane: 2, boards: 10, events: 1, version: 5, ping: 25 };

export function createPushHub({
  topics,
  path = '/status/api/ws',
  every = DEFAULT_EVERY,
  tickMs = 1000,
  maxClients = 64,
  maxIn = 4096,
  maxBuffered = 4 << 20,
  first = ['version', 'uptime', 'windows', 'limits'],
  log = (msg: string) => console.error(msg),
}: HubOptions) {
  const clients = new Set<Client>();
  const busy = new Set<string>();   // `${topic}` or `pane:${id}` being read now
  const again = new Set<string>();  // topics nudged while they were read: read again after
  let timer: ReturnType<typeof setInterval> | null = null;
  let ticks = 0;

  function write(c: Client, op: number, payload: Buffer): boolean {
    if (c.closed || c.sock.destroyed) return false;
    if ((c.sock as Duplex).writableLength > maxBuffered) return false;   // far behind: skip, resend later
    c.sock.write(wsFrame(op, payload));
    return true;
  }

  function drop(c: Client): void {
    c.closed = true;
    clients.delete(c);
    if (!clients.size && timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  function close(c: Client, code: number): void {
    if (c.closed) return;
    const b = Buffer.alloc(2);
    b.writeUInt16BE(code, 0);
    try { c.sock.write(wsFrame(0x8, b)); } catch { /* gone */ }
    drop(c);
    c.sock.end();
    setTimeout(() => c.sock.destroy(), 2000).unref();
  }

  // slot: the topic, or `pane:<id>`. Sent only when the body changed since the last send
  // of that slot to that client. The key is recorded only after the write was queued.
  function push(c: Client, slot: string, topic: string, body: string, extra = ''): void {
    const key = stableKey(body, topic);
    if (c.sent.get(slot) === key) return;
    if (write(c, 0x1, Buffer.from(`{"type":"${topic}"${extra},"data":${body}}`))) c.sent.set(slot, key);
  }

  async function run(topic: string, who: Client[]): Promise<void> {
    const read = topics[topic];
    if (!who.length || !read) return;
    if (topic === 'pane') {
      const ids = new Set(who.map((c) => c.pane).filter((x): x is string => !!x));
      await Promise.all([...ids].map(async (id) => {
        const slot = `pane:${id}`;
        if (busy.has(slot)) return;
        busy.add(slot);
        try {
          const body = await read(id);
          // a client may have switched panes while the screen was read: check again now
          for (const c of who) if (c.pane === id) push(c, slot, 'pane', body, `,"id":${JSON.stringify(id)}`);
        } catch (e) {
          log(`ws push pane: ${(e as Error).message}`);
        } finally {
          busy.delete(slot);
        }
      }));
      return;
    }
    if (busy.has(topic)) return;
    busy.add(topic);
    try {
      const body = await read();
      // a client may have turned the topic off while it was read: check again now
      for (const c of who) if (!SUBSCRIPTIONS.has(topic) || c.subs.has(topic)) push(c, topic, topic, body);
    } catch (e) {
      log(`ws push ${topic}: ${(e as Error).message}`);
    } finally {
      busy.delete(topic);
      if (again.delete(topic)) run(topic, audience(topic, [...clients]));
    }
  }

  // Push a topic now, not at its next period (tangentswarm #642: a board change). A nudge
  // while the topic is read reads it once more after, so the change is never lost.
  function nudge(topic: string): void {
    if (!clients.size || topic === 'pane' || !topics[topic]) return;
    if (busy.has(topic)) { again.add(topic); return; }
    run(topic, audience(topic, [...clients]));
  }

  function audience(topic: string, all: Client[]): Client[] {
    if (topic === 'pane') return all.filter((c) => c.pane);
    if (SUBSCRIPTIONS.has(topic)) return all.filter((c) => c.subs.has(topic));
    return all;
  }

  function tick(): void {
    ticks += 1;
    const all = [...clients];
    for (const t of Object.keys(topics)) {
      if (!every[t] || ticks % every[t] !== 0) continue;
      run(t, audience(t, all));
    }
    if (every.ping && ticks % every.ping === 0) {
      for (const c of all) {
        if (c.missedPongs >= 2) { c.sock.destroy(); drop(c); continue; }
        c.missedPongs += 1;
        write(c, 0x9, Buffer.alloc(0));
      }
    }
  }

  function message(c: Client, text: string): void {
    let m: any;
    try { m = JSON.parse(text); } catch { return; }
    if (!m || typeof m !== 'object') return;
    // A repeated request (the same pane, boards on again) changes nothing: no second push.
    if (m.type === 'pane') {
      const id = typeof m.id === 'string' && PANE_ID_RE.test(m.id) ? m.id : null;
      if (id === c.pane) return;
      c.pane = id;
      for (const k of [...c.sent.keys()]) if (k.startsWith('pane:')) c.sent.delete(k);
      if (c.pane) run('pane', [c]);
    } else if (typeof m.type === 'string' && SUBSCRIPTIONS.has(m.type)) {
      const t: string = m.type;
      const on = m.on === true;
      if (on === c.subs.has(t)) return;
      if (on) c.subs.add(t); else c.subs.delete(t);
      c.sent.delete(t);
      if (on) run(t, [c]);
    }
  }

  function data(c: Client, chunk: Buffer): void {
    c.buf = c.buf.length ? Buffer.concat([c.buf, chunk]) : chunk;
    const r = parseFrames(c.buf, maxIn);
    c.buf = r.rest;
    for (const f of r.frames) {
      if (c.closed) return;
      if (!f.fin || f.op === 0x0) return close(c, 1003);   // no fragments
      if (f.op === 0x1) message(c, f.payload.toString('utf8'));
      else if (f.op === 0x8) return close(c, 1000);
      else if (f.op === 0x9) write(c, 0xA, f.payload.subarray(0, 125));
      else if (f.op === 0xA) c.missedPongs = 0;
      else return close(c, 1003);
    }
    if (r.error) close(c, r.error);
  }

  function reject(sock: Duplex, code: number, text: string): void {
    sock.end(`HTTP/1.1 ${code} ${text}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
  }

  function handleUpgrade(req: IncomingMessage, sock: Duplex): void {
    sock.on('error', () => {});
    const url = new URL(req.url || '/', 'http://localhost');
    if (url.pathname !== path || req.method !== 'GET') return reject(sock, 404, 'Not Found');
    const key = String(req.headers['sec-websocket-key'] || '');
    if (!/websocket/i.test(req.headers.upgrade || '') || req.headers['sec-websocket-version'] !== '13'
        || Buffer.from(key, 'base64').length !== 16) {
      return reject(sock, 400, 'Bad Request');
    }
    // A browser always sends Origin. Refuse a page of another site: the browser could send
    // the login of this site with it (the session cookie is SameSite=Lax, and a WebSocket
    // from another site of the same registrable domain still carries it).
    const origin = req.headers.origin;
    if (origin) {
      let host = '';
      try { host = new URL(origin).host; } catch { /* bad origin */ }
      if (!host || host !== req.headers.host) return reject(sock, 403, 'Forbidden');
    }
    if (clients.size >= maxClients) return reject(sock, 503, 'Service Unavailable');
    sock.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
      + `Sec-WebSocket-Accept: ${acceptKey(key)}\r\n\r\n`);
    const tcp = sock as Duplex & { setNoDelay?: (v: boolean) => void; setTimeout?: (ms: number) => void };
    tcp.setNoDelay?.(true);
    tcp.setTimeout?.(0);
    const c: Client = { sock, buf: Buffer.alloc(0), pane: null, subs: new Set(), sent: new Map(), missedPongs: 0, closed: false };
    clients.add(c);
    sock.on('data', (d: Buffer) => data(c, d));
    sock.on('close', () => drop(c));
    // The http server keeps upgraded sockets half-open: a client that goes away without a
    // close frame only ends its side. Drop it and end ours, or it would stay in the set.
    sock.on('end', () => { drop(c); sock.end(); });
    if (!timer) timer = setInterval(tick, tickMs);
    for (const t of first) run(t, [c]);   // the first pushes right away; later ones on change
  }

  function shutdown(): void {
    for (const c of [...clients]) { c.sock.destroy(); drop(c); }
  }

  return { handleUpgrade, shutdown, nudge, clients, get running() { return timer !== null; } };
}
