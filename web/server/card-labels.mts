// The labels of a card (tangentswarm #871): every GitHub label of the issue or PR, in GitHub's
// order. There is no allowlist. The same shape comes from the board query of server.mts and from
// the Project 4 snapshot (tangentswarm/boardcache.py).
import {boardKey} from './board-store.mts'

type Content = { labels?: { nodes?: ({ name?: unknown } | null)[] | null } | null } | null | undefined;

export function labelsOf(c: Content): string[] {
  const out: string[] = [];
  for (const l of c?.labels?.nodes || []) {
    if (l && typeof l.name === 'string' && l.name && !out.includes(l.name)) out.push(l.name);
  }
  return out;
}

// The mark of a boards cache file whose cards have all their labels. An older server saved only
// four labels of a card, with no mark. The boards of such a file show at once, but they count as
// old, so the first page read gets them again and does not wait for the TTL.
export const CACHE_LABELS = 'all';
type Saved = { labels?: unknown; boards?: any[] } | null;

export function expireFiltered(saved: Saved, expire: (key: string) => void): void {
  if (!saved || saved.labels === CACHE_LABELS) return;
  for (const b of saved.boards || []) {
    const owner = b && (b.owner || (b.board && b.board.owner));
    if (owner) expire(boardKey(owner, b.number));
  }
}
