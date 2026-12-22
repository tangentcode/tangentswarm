// /status/api/why?refs=owner/repo#n,... (tangentswarm #788): why the cards of one Table row wait,
// read by why_card.py (GitHub REST). This file is the cache in front of it:
// - The refs are checked (REF_RE of issue-events.mts, no item ids, at most WHY_MAX_REFS) and
//   sorted, so the same row gives the same key in any order. No other text reaches the command line.
// - A good answer is kept for ttl ms per key. A failed one is not kept: the next ask reads again.
// - Asks for a key that is being read share that read. At most `busy` reads run at a time; more
//   get a 503 "busy", and the page tries again later.
import { REF_RE } from './issue-events.mts';

export const WHY_MAX_REFS = 10;
export const WHY_TTL_MS = Math.max(30000, Number(process.env.STATUS_WHY_TTL_MS || 120000));
const MAX_ENTRIES = 500;

export type Reply = { status: number; body: string };

// "a/b#1,c/d#2" -> ['a/b#1', 'c/d#2'] (lower case, each once, sorted), or null when a ref is bad,
// when there is none, or when there are more than WHY_MAX_REFS.
export function parseWhyRefs(q: string | null | undefined): string[] | null {
  const parts = String(q || '').split(',').map((s) => s.trim()).filter(Boolean);
  if (!parts.length || parts.length > WHY_MAX_REFS) return null;
  const out: string[] = [];
  for (const p of parts) {
    if (!REF_RE.test(p)) return null;
    const k = p.toLowerCase();
    if (!out.includes(k)) out.push(k);
  }
  return out.sort();
}

export function createWhy(run: (refs: string[]) => Promise<Reply>,
  opts: { ttl?: number; busy?: number; now?: () => number } = {}) {
  const ttl = opts.ttl ?? WHY_TTL_MS;
  const busy = opts.busy ?? 4;
  const now = opts.now ?? Date.now;
  const cache = new Map<string, { at: number; reply: Reply }>();
  const runs = new Map<string, Promise<Reply>>();
  function get(q: string | null | undefined): Promise<Reply> {
    const refs = parseWhyRefs(q);
    if (!refs) return Promise.resolve({ status: 400, body: JSON.stringify({ ok: false, error: `refs must be 1 to ${WHY_MAX_REFS} owner/repo#n, comma separated` }) });
    const k = refs.join(',');
    const hit = cache.get(k);
    if (hit && now() - hit.at < ttl) return Promise.resolve(hit.reply);
    const running = runs.get(k);
    if (running) return running;
    if (runs.size >= busy) return Promise.resolve({ status: 503, body: JSON.stringify({ ok: false, error: 'busy: try again' }) });
    const started = now();
    const p = run(refs).then((reply) => {
      if (reply.status === 200 && runs.get(k) === p) {   // not dropped while it ran
        cache.delete(k);
        cache.set(k, { at: started, reply });
        while (cache.size > MAX_ENTRIES) cache.delete(cache.keys().next().value as string);
      }
      return reply;
    }, (e) => ({ status: 500, body: JSON.stringify({ ok: false, error: String(e?.message || e) }) }))
      .finally(() => { if (runs.get(k) === p) runs.delete(k); });
    runs.set(k, p);
    return p;
  }
  // A write changed the card ref (tangentswarm #832): the next ask of each key with it reads
  // again, and a read that runs now does not keep its answer.
  get.drop = (ref: string): void => {
    const r = ref.toLowerCase();
    for (const m of [cache, runs]) for (const k of [...m.keys()]) if (k.split(',').includes(r)) m.delete(k);
  };
  return get;
}
