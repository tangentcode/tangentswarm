// The page's cache of /status/api/why (tangentswarm #788): why the cards of a Table row wait (the
// Needs Input question, the Blocked reason), keyed by whyKey(row) (its refs, sorted).
// - load(key): read now, unless the key has a fresh answer or is being read. The row popover
//   calls it on a click.
// - prefetch(keys): read the stale keys one at a time in the background (the tooltips get a
//   preview). Only the newest list counts: a key that left the table is not read.
// - reload(key): read now, also when the answer is fresh.
// - get(key): the answer for the popover and the tooltips, never a request: the answer, an
//   error, 'loading' while the first read runs, or undefined.
// One read per key at a time, so two answers of one key never race. A good answer is kept for
// ttl ms. A failed read does not drop a good answer: it stays shown, and the key is tried again
// after retryMs. With no good answer, the error is shown and tried again after retryMs.
import type { Why, WhyState } from './table-view.ts';

export type WhyCacheOpts = {
  fetchWhy: (key: string) => Promise<Why>;
  changed?: () => void;     // an answer came in (or a read started with nothing to show)
  ttl?: number;
  retryMs?: number;
  maxEntries?: number;
  now?: () => number;
};

export function createWhyCache(o: WhyCacheOpts) {
  const ttl = o.ttl ?? 120000;
  const retryMs = o.retryMs ?? 30000;
  const maxEntries = o.maxEntries ?? 500;
  const now = o.now ?? Date.now;
  const changed = o.changed ?? (() => {});
  const entries = new Map<string, { at: number; state: WhyState; failedAt?: number }>();
  const loading = new Set<string>();
  const again = new Set<string>();   // keys to read once more when the running read ends
  let queue: string[] = [];
  let prefetching = '';

  const fresh = (key: string): boolean => {
    const e = entries.get(key);
    if (!e) return false;
    if (e.failedAt !== undefined) return now() - e.failedAt < retryMs;
    return now() - e.at < ('error' in (e.state as object) ? retryMs : ttl);
  };
  const keep = (key: string, v: { at: number; state: WhyState; failedAt?: number }) => {
    entries.delete(key);
    entries.set(key, v);
    while (entries.size > maxEntries) entries.delete(entries.keys().next().value as string);
  };

  function load(key: string): Promise<void> {
    if (!key || fresh(key) || loading.has(key)) return Promise.resolve();
    loading.add(key);
    if (!entries.has(key)) changed();
    return o.fetchWhy(key).then((data) => {
      keep(key, { at: now(), state: data });
    }, (e) => {
      const old = entries.get(key);
      if (old && !('error' in (old.state as object))) keep(key, { ...old, failedAt: now() });
      else keep(key, { at: now(), state: { error: String(e?.message || e) } });
    }).finally(() => {
      loading.delete(key);
      if (prefetching === key) prefetching = '';
      if (again.delete(key)) void reload(key);
      changed();
      pump();
    });
  }

  // Read key now, also when its answer is fresh (#832: a reply changed the card). The old answer
  // stays shown until the new one is in.
  function reload(key: string): Promise<void> {
    if (loading.has(key)) { again.add(key); return Promise.resolve(); }
    const e = entries.get(key);
    if (e) entries.set(key, { at: -Infinity, state: e.state });
    return load(key);
  }

  function pump(): void {
    if (prefetching) return;
    while (queue.length) {
      const key = queue.shift() as string;
      if (fresh(key) || loading.has(key)) continue;
      prefetching = key;
      void load(key);
      return;
    }
  }

  return {
    load,
    reload,
    prefetch(keys: string[]): void {
      queue = [...new Set(keys.filter(Boolean))];
      pump();
    },
    get(key: string): WhyState | undefined {
      if (!key) return undefined;
      const e = entries.get(key);
      if (e) return e.state;
      return loading.has(key) ? 'loading' : undefined;
    },
  };
}
