// The write requests of the Merge Queue modal (tangentswarm #781). Pure checks, so they are
// tested without a server; server.mts wires them.
//
//   GET  /status/api/merge-queue          the places and their ordered queues (merge_queue.py read)
//   POST /status/api/merge-queue/order    {"repo": "owner/name", "order": [12, 9, 15]}
//   POST /status/api/merge-queue/cancel   {"repo": "owner/name", "pr": 7, "head": "<sha>"}
//
// A write is the same kind of request as the other POSTs of this server (the site login): it
// needs the site's login cookie (site-auth.mts session), the same origin, and a small JSON body.
// The Python script (merge_queue.py) writes under its own lock, atomically, and checks the
// request again against the place record as it is then.

export const MQ_READ = '/status/api/merge-queue';
export const MQ_ORDER = '/status/api/merge-queue/order';
export const MQ_CANCEL = '/status/api/merge-queue/cancel';
export const MQ_WRITES = new Set([MQ_ORDER, MQ_CANCEL]);
export const MQ_MAX_BODY = 8192;
export const MQ_MAX_ORDER = 200;   // as queueorder.MAX_ORDER

const REPO_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]*\/[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const HEAD_RE = /^[0-9a-f]{7,64}$/;

export type Refusal = { status: number; error: string };
export type WriteReq = { method?: string; headers: Record<string, string | string[] | undefined> };

const one = (v: string | string[] | undefined): string => (Array.isArray(v) ? v[0] : v) || '';

// Why a write request may not go on, or null. sessionOk: the request carries a good login cookie.
// A browser fetch sends Origin with every POST, so a write with no Origin is refused too.
export function refuseWrite(req: WriteReq, sessionOk: boolean): Refusal | null {
  if (req.method !== 'POST') return { status: 405, error: 'POST only' };
  if (!sessionOk) return { status: 401, error: 'sign in first' };
  const origin = one(req.headers.origin);
  let host = '';
  try { host = new URL(origin).host; } catch { /* no or bad origin */ }
  if (!host || host !== one(req.headers.host)) return { status: 403, error: 'cross-origin request' };
  const ctype = one(req.headers['content-type']).split(';')[0].trim().toLowerCase();
  if (ctype !== 'application/json') return { status: 415, error: 'send Content-Type: application/json' };
  return null;
}

function isPr(x: unknown): x is number {
  return typeof x === 'number' && Number.isInteger(x) && x > 0;
}

// The argv of merge_queue.py for a write body, or a refusal. by: who asked (the site login has
// no user name, so the server passes "site").
export function writeArgs(p: string, text: string, by: string): string[] | Refusal {
  let body: any;
  try { body = JSON.parse(text); } catch { return { status: 400, error: 'the body is not JSON' }; }
  if (!body || typeof body !== 'object' || Array.isArray(body)) return { status: 400, error: 'the body must be a JSON object' };
  const repo = body.repo;
  if (typeof repo !== 'string' || !REPO_RE.test(repo)) return { status: 400, error: 'repo must be owner/name' };
  const who = /^[A-Za-z0-9_.:-]{1,40}$/.test(by) ? by : 'site';
  if (p === MQ_ORDER) {
    const order = body.order;
    if (!Array.isArray(order) || order.length > MQ_MAX_ORDER || !order.every(isPr)) {
      return { status: 400, error: `order must be a list of at most ${MQ_MAX_ORDER} PR numbers` };
    }
    if (new Set(order).size !== order.length) return { status: 400, error: 'order names a PR twice' };
    return ['order', repo, order.join(','), who];
  }
  if (p === MQ_CANCEL) {
    if (!isPr(body.pr)) return { status: 400, error: 'pr must be a PR number' };
    if (typeof body.head !== 'string' || !HEAD_RE.test(body.head)) return { status: 400, error: 'head must be a commit sha' };
    return ['cancel', repo, String(body.pr), body.head, who];
  }
  return { status: 404, error: 'not found' };
}

// The HTTP status of an answer of merge_queue.py: its own status when it refused, else 200.
export function answerStatus(out: string): number {
  try {
    const d = JSON.parse(out);
    if (d && d.ok === true) return 200;
    const s = Number(d && d.status);
    return Number.isInteger(s) && s >= 400 && s < 600 ? s : 502;
  } catch {
    return 502;
  }
}
