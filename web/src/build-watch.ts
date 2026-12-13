// The page reloads itself when a new build is served (tangentswarm #528).
//
// The deploy writes the served sha to /version.json and to <meta name="swarm-web-sha"> of
// index.html. The server pushes the sha of version.json on the socket (topic "version").
// The page also reads version.json itself when the socket opens, when it drops, and while
// the page polls.
//
// createBuildWatch({own, reload, store}) returns seen(sha). The first sha that is not the
// page's own build starts one reload. Rules:
//   - own is the sha of this page. A page with no sha (a dev build) takes the first sha it
//     sees as its own.
//   - The sha that the page reloads for is written to the store (sessionStorage) before the
//     reload. A page that still has the old build after the reload (a cached index.html)
//     finds that sha in the store and does not reload again for it: no reload loop.
//   - With no store that can hold the sha, the page does not reload at all.
//   - One page reloads at most once. The new page makes its own watch.
export const RELOADED_KEY = 'swarm-status-reloaded-for';

const SHA_RE = /^[0-9a-f]{7,64}$/;

export interface ShaStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export interface BuildWatchOptions {
  own?: string | null;
  reload: () => void;
  store?: ShaStore | null;
}

export function createBuildWatch({ own, reload, store }: BuildWatchOptions): (sha: unknown) => boolean {
  let base = typeof own === 'string' && SHA_RE.test(own) ? own : '';
  let reloading = false;
  return function seen(sha: unknown): boolean {
    if (reloading || typeof sha !== 'string' || !SHA_RE.test(sha)) return false;
    if (!base) { base = sha; return false; }
    if (sha === base) return false;
    try {
      if (!store || store.getItem(RELOADED_KEY) === sha) return false;
      store.setItem(RELOADED_KEY, sha);
      if (store.getItem(RELOADED_KEY) !== sha) return false;
    } catch {
      return false;   // no storage: a reload loop could not be stopped
    }
    reloading = true;
    reload();
    return true;
  };
}

// The sha of the build that this document is, or '' (a build that the deploy did not publish).
export function pageSha(doc: Pick<Document, 'querySelector'>): string {
  const el = doc.querySelector('meta[name="swarm-web-sha"]');
  return (el && el.getAttribute('content')) || '';
}

// Read version.json (never from the cache) and give its sha to seen. A failed read, or an
// answer that is not the JSON of the deploy, changes nothing.
export async function checkVersionFile(url: string, seen: (sha: unknown) => boolean, fetcher: typeof fetch = fetch): Promise<boolean> {
  try {
    const r = await fetcher(url, { cache: 'no-store' });
    if (!r.ok) return false;
    const j = await r.json();
    return seen(j && j.sha);
  } catch {
    return false;
  }
}
