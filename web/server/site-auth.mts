// The cookie login of the site (tangentswarm #554). It replaces the HTTP basic auth of nginx.
//
// nginx asks this server before it serves the page, /status/api/ or the WebSocket upgrade
// (`auth_request /site-auth/gate`). web/README.md has the nginx config.
//
//   GET  /site-auth/gate   204 when the request has a good session cookie, else 401. When the
//                          cookie is older than refreshSec, the 204 carries a new cookie
//                          (nginx copies it to the client with auth_request_set).
//   GET  /site-login       the login page (?goal=<path to open after the login>)
//   POST /site-login       pin=...&goal=...: checks the PIN, sets the cookie, 303 to the goal
//   POST /site-logout      deletes the cookie, 303 to /site-login
//
// /login on this host is the swarm-tmux OAuth login, so the paths here start with /site-.
//
// The PIN is never in this repo or in the config. `set_site_pin.py` writes its scrypt hash
// to the PIN file (mode 0600): one line, scrypt$N$r$p$<salt b64>$<hash b64>.
//
// The session is the cookie itself: v1.<issued>.<expires>.<HMAC-SHA256>, times in seconds.
// The HMAC key comes from the secret file (made on first use, mode 0600) and the PIN line, so
// a new PIN or a new secret ends every session. No session list is kept on the server.
// With no PIN file the gate refuses every request (401) and the login answers 503.
//
// Wrong PINs are counted per client address (X-Real-IP from nginx) and in total. Past the
// limit the login answers 429 until the window has passed.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import type { IncomingMessage, ServerResponse } from 'node:http';

export const COOKIE = '__Host-swarm-site';
export const GATE_PATH = '/site-auth/gate';
export const LOGIN_PATH = '/site-login';
export const LOGOUT_PATH = '/site-logout';
export const PATHS = new Set([GATE_PATH, LOGIN_PATH, LOGOUT_PATH]);

// With "no-referrer" Chrome and Firefox send "Origin: null" on the form POST, and sameOrigin()
// refuses that (#596). "same-origin" sends the real origin to this site and no referrer to
// any other site.
export const REFERRER_POLICY = 'same-origin';

export const DEFAULT_SESSION_DAYS = 30;
const DAY = 86400;
const MAX_BODY = 2048;
const MAX_PIN = 128;
// scrypt costs that this server accepts from the PIN file (a bad file must not hang it).
const MAX_N = 1 << 17;

export interface SiteAuthOptions {
  pinFile: string;
  secretFile: string;
  sessionSec?: number;       // life of a cookie from its issue time
  refreshSec?: number;       // the gate sends a new cookie when the old one is this old
  maxFails?: number;         // wrong PINs of one address in the window
  maxFailsTotal?: number;    // wrong PINs of all addresses in the window
  failWindowSec?: number;
  now?: () => number;        // ms
}

export interface Session { issued: number; expires: number }

// ---- the PIN ----------------------------------------------------------------------------
export function hashPin(pin: string, salt: Buffer = crypto.randomBytes(16), N = 16384, r = 8, p = 1): string {
  const hash = crypto.scryptSync(Buffer.from(pin, 'utf8'), salt, 32, { N, r, p, maxmem: 256 * 1024 * 1024 });
  return `scrypt$${N}$${r}$${p}$${salt.toString('base64')}$${hash.toString('base64')}`;
}

function scrypt(pin: string, salt: Buffer, len: number, o: crypto.ScryptOptions): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    crypto.scrypt(Buffer.from(pin, 'utf8'), salt, len, o, (e, key) => (e ? reject(e) : resolve(key)));
  });
}

// True only when pin matches the PIN line. A bad line matches nothing.
export async function verifyPin(pin: string, line: string): Promise<boolean> {
  const m = /^scrypt\$(\d+)\$(\d+)\$(\d+)\$([A-Za-z0-9+/=]+)\$([A-Za-z0-9+/=]+)$/.exec(line.trim());
  if (!m || !pin || pin.length > MAX_PIN) return false;
  const [N, r, p] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const salt = Buffer.from(m[4], 'base64');
  const want = Buffer.from(m[5], 'base64');
  if (N < 2 || N > MAX_N || r < 1 || r > 16 || p < 1 || p > 4 || salt.length < 8 || want.length < 16) return false;
  try {
    const got = await scrypt(pin, salt, want.length, { N, r, p, maxmem: 256 * 1024 * 1024 });
    return crypto.timingSafeEqual(got, want);
  } catch {
    return false;
  }
}

function readLine(file: string): string {
  try {
    return fs.readFileSync(file, 'utf8').trim();
  } catch {
    return '';
  }
}

// The secret of the cookie signature. Made on first use. Two servers that start at the same
// time get the same secret: each writes its own temp file, and only the first link wins.
export function loadSecret(file: string): string {
  const have = readLine(file);
  if (have) return have;
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.${crypto.randomBytes(6).toString('hex')}.tmp`;
  fs.writeFileSync(tmp, `${crypto.randomBytes(32).toString('base64url')}\n`, { mode: 0o600, flag: 'wx' });
  try {
    fs.linkSync(tmp, file);
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code !== 'EEXIST') throw e;
  } finally {
    fs.rmSync(tmp, { force: true });
  }
  const made = readLine(file);
  if (!made) throw new Error(`site-auth: empty secret file ${file}`);
  return made;
}

// ---- the cookie -------------------------------------------------------------------------
function signature(key: Buffer, issued: number, expires: number): string {
  return crypto.createHmac('sha256', key).update(`v1.${issued}.${expires}`).digest('base64url');
}

export function makeToken(key: Buffer, issued: number, expires: number): string {
  return `v1.${issued}.${expires}.${signature(key, issued, expires)}`;
}

export function readToken(key: Buffer, token: string, nowSec: number): Session | null {
  const m = /^v1\.(\d{1,12})\.(\d{1,12})\.([A-Za-z0-9_-]{43})$/.exec(token);
  if (!m) return null;
  const issued = Number(m[1]);
  const expires = Number(m[2]);
  const want = Buffer.from(signature(key, issued, expires));
  const got = Buffer.from(m[3]);
  if (got.length !== want.length || !crypto.timingSafeEqual(got, want)) return null;
  // 60 s of slack for a clock that stepped back.
  if (expires <= nowSec || issued > nowSec + 60) return null;
  return { issued, expires };
}

// Every value of the cookie in a Cookie header (a browser can send one name twice).
export function cookieValues(header: string | undefined, name = COOKIE): string[] {
  const out: string[] = [];
  for (const part of String(header || '').split(';')) {
    const i = part.indexOf('=');
    if (i > 0 && part.slice(0, i).trim() === name) out.push(part.slice(i + 1).trim());
  }
  return out;
}

// HttpOnly, Secure, SameSite=Lax and no Domain: the browser sends it only to this host.
// The __Host- prefix makes the browser refuse the cookie without Secure and Path=/.
export function setCookie(value: string, maxAgeSec: number): string {
  return `${COOKIE}=${value}; Path=/; Max-Age=${Math.max(0, Math.floor(maxAgeSec))}; HttpOnly; Secure; SameSite=Lax`;
}

// The path to open after the login. Only a path of this site: no scheme, no other host.
export function safeGoal(goal: string | null | undefined): string {
  const g = String(goal || '');
  if (!g.startsWith('/') || g.startsWith('//') || /[\\\x00-\x1f\x7f]/.test(g) || g.length > 2000) return '/';
  const p = g.split(/[?#]/)[0];
  if (PATHS.has(p)) return '/';
  return g;
}

// ---- the pages --------------------------------------------------------------------------
function esc(s: string): string {
  return s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

export function loginPage(goal: string, message = ''): string {
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>swarm: log in</title>
<style>
body{background:#111;color:#ddd;font:16px system-ui,sans-serif;display:flex;justify-content:center;margin-top:18vh}
form{display:flex;flex-direction:column;gap:12px;width:260px}
input,button{font:inherit;padding:8px;border-radius:4px;border:1px solid #555;background:#1b1b1b;color:#eee}
button{background:#2a4a7a;cursor:pointer}
.msg{color:#f88;min-height:1.2em}
</style></head><body>
<form method="post" action="${LOGIN_PATH}">
<h1 style="font-size:20px;margin:0">swarm</h1>
<label for="pin">PIN</label>
<input id="pin" name="pin" type="password" autocomplete="current-password" autofocus required maxlength="${MAX_PIN}">
<input type="hidden" name="goal" value="${esc(goal)}">
<button type="submit">Log in</button>
<div class="msg" role="alert">${esc(message)}</div>
</form></body></html>
`;
}

// ---- the handler ------------------------------------------------------------------------
function readBody(req: IncomingMessage): Promise<string | null> {
  return new Promise((resolve) => {
    let size = 0;
    const parts: Buffer[] = [];
    let done = false;
    const end = (v: string | null) => { if (!done) { done = true; resolve(v); } };
    req.on('data', (d: Buffer) => {
      size += d.length;
      if (size > MAX_BODY) { end(null); req.resume(); return; }
      parts.push(d);
    });
    req.on('end', () => end(Buffer.concat(parts).toString('utf8')));
    req.on('error', () => end(null));
  });
}

// A form POST from a page of another site is refused. A browser sends Origin with a POST.
// "Origin: null" is refused too: the login pages send "Referrer-Policy: same-origin" (see
// REFERRER_POLICY), so a browser sends the real origin with a POST from them (#596).
function sameOrigin(req: IncomingMessage): boolean {
  const origin = req.headers.origin;
  if (!origin) return true;
  let host = '';
  try { host = new URL(origin).host; } catch { /* bad origin */ }
  return !!host && host === req.headers.host;
}

export function createSiteAuth(opts: SiteAuthOptions) {
  const sessionSec = opts.sessionSec ?? DEFAULT_SESSION_DAYS * DAY;
  const refreshSec = opts.refreshSec ?? Math.min(DAY, Math.floor(sessionSec / 2));
  const maxFails = opts.maxFails ?? 5;
  const maxFailsTotal = opts.maxFailsTotal ?? 30;
  const failWindowMs = (opts.failWindowSec ?? 900) * 1000;
  const now = opts.now ?? Date.now;
  const fails = new Map<string, number[]>();   // address -> times of the wrong PINs
  let allFails: number[] = [];

  // The PIN line and the secret are read again for each request, so a new PIN or a new
  // secret takes effect at once and ends the old sessions.
  function pinLine(): string {
    return readLine(opts.pinFile);
  }
  function keyFor(line: string): Buffer {
    return crypto.createHmac('sha256', loadSecret(opts.secretFile)).update(line).digest();
  }

  // The session of the request, with the key that its cookie was checked with. A refresh must
  // sign with this same key and never read the files again: when the PIN or the secret
  // changes after the check, the new cookie then ends with the old sessions (Codex P2, #559).
  function session(cookieHeader: string | undefined): (Session & { key: Buffer }) | null {
    const line = pinLine();
    if (!line) return null;
    let key: Buffer;
    try { key = keyFor(line); } catch { return null; }
    const nowSec = Math.floor(now() / 1000);
    let best: Session | null = null;
    for (const v of cookieValues(cookieHeader)) {
      const s = readToken(key, v, nowSec);
      if (s && (!best || s.expires > best.expires)) best = s;
    }
    return best ? { ...best, key } : null;
  }

  function newCookie(key: Buffer): string {
    const nowSec = Math.floor(now() / 1000);
    return setCookie(makeToken(key, nowSec, nowSec + sessionSec), sessionSec);
  }

  function recent(list: number[]): number[] {
    const from = now() - failWindowMs;
    return list.filter((t) => t > from);
  }

  // Seconds until this address may try again, or 0 when it may try now.
  function lockedFor(addr: string): number {
    const mine = recent(fails.get(addr) || []);
    allFails = recent(allFails);
    let until = 0;
    if (mine.length >= maxFails) until = Math.max(until, mine[mine.length - maxFails] + failWindowMs);
    if (allFails.length >= maxFailsTotal) until = Math.max(until, allFails[allFails.length - maxFailsTotal] + failWindowMs);
    return until > now() ? Math.ceil((until - now()) / 1000) : 0;
  }

  function addFail(addr: string): number {
    const t = now();
    for (const [k, v] of fails) {
      const left = recent(v);
      if (left.length) fails.set(k, left); else fails.delete(k);
    }
    fails.set(addr, [...(fails.get(addr) || []), t]);
    allFails.push(t);
    return t;
  }

  function dropFail(addr: string, t: number): void {
    const mine = (fails.get(addr) || []);
    const i = mine.indexOf(t);
    if (i >= 0) mine.splice(i, 1);
    if (!mine.length) fails.delete(addr);
    const j = allFails.indexOf(t);
    if (j >= 0) allFails.splice(j, 1);
  }

  function reply(res: ServerResponse, status: number, headers: Record<string, string>, body = '', head = false): void {
    res.writeHead(status, {
      'Cache-Control': 'no-store',
      'X-Content-Type-Options': 'nosniff',
      'Referrer-Policy': REFERRER_POLICY,
      ...headers,
    });
    res.end(head ? undefined : body);
  }

  function page(res: ServerResponse, status: number, goal: string, message: string, extra: Record<string, string> = {}, head = false): void {
    reply(res, status, {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
      ...extra,
    }, loginPage(goal, message), head);
  }

  async function login(req: IncomingMessage, res: ServerResponse): Promise<void> {
    if (!sameOrigin(req)) return reply(res, 403, { 'Content-Type': 'text/plain; charset=utf-8' }, 'forbidden\n');
    const body = await readBody(req);
    if (body === null) return reply(res, 413, { 'Content-Type': 'text/plain; charset=utf-8' }, 'too large\n');
    const form = new URLSearchParams(body);
    const goal = safeGoal(form.get('goal'));
    const pin = form.get('pin') || '';
    if (!pinLine()) return page(res, 503, goal, 'The login is not set up on the server.');
    const addr = String(req.headers['x-real-ip'] || req.socket.remoteAddress || '?');
    const wait = lockedFor(addr);
    if (wait) return page(res, 429, goal, 'Too many wrong PINs. Try again later.', { 'Retry-After': String(wait) });
    // Count the try before the slow check, so that tries that run at the same time cannot
    // pass the limit. A good PIN takes its count back.
    const mark = addFail(addr);
    // Read the line again for the check and sign with the same line: the PIN file can change
    // while a request waits.
    const line = pinLine();
    if (!line || !(await verifyPin(pin, line))) return page(res, 401, goal, 'Wrong PIN.');
    dropFail(addr, mark);
    let cookie: string;
    try {
      cookie = newCookie(keyFor(line));
    } catch {
      return page(res, 503, goal, 'The login is not set up on the server.');
    }
    return reply(res, 303, { Location: goal, 'Set-Cookie': cookie });
  }

  // Answers the request when its path is one of PATHS. Returns false for any other path.
  async function handle(req: IncomingMessage, res: ServerResponse): Promise<boolean> {
    const url = new URL(req.url || '/', 'http://localhost');
    const p = url.pathname;
    if (!PATHS.has(p)) return false;
    const method = req.method || 'GET';
    const head = method === 'HEAD';
    const read = method === 'GET' || head;
    if (p === GATE_PATH) {
      if (!read) { reply(res, 405, { Allow: 'GET, HEAD' }); return true; }
      const s = session(req.headers.cookie);
      if (!s) { reply(res, 401, {}); return true; }
      const headers: Record<string, string> = {};
      if (Math.floor(now() / 1000) - s.issued >= refreshSec) headers['Set-Cookie'] = newCookie(s.key);
      reply(res, 204, headers);
      return true;
    }
    if (p === LOGIN_PATH) {
      const goal = safeGoal(url.searchParams.get('goal'));
      if (read) {
        if (session(req.headers.cookie)) reply(res, 303, { Location: goal });
        else if (!pinLine()) page(res, 503, goal, 'The login is not set up on the server.', {}, head);
        else page(res, 200, goal, '', {}, head);
        return true;
      }
      if (method !== 'POST') { reply(res, 405, { Allow: 'GET, HEAD, POST' }); return true; }
      await login(req, res);
      return true;
    }
    // LOGOUT_PATH
    if (method !== 'POST') { reply(res, 405, { Allow: 'POST' }); return true; }
    if (!sameOrigin(req)) { reply(res, 403, { 'Content-Type': 'text/plain; charset=utf-8' }, 'forbidden\n'); return true; }
    req.resume();
    reply(res, 303, { Location: LOGIN_PATH, 'Set-Cookie': setCookie('', 0) });
    return true;
  }

  return { handle, session, lockedFor };
}
