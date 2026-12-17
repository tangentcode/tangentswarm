// The refs of /status/api/issue-events (tangentswarm #664): the issue and the PRs of one Table
// row, as owner/repo#n, and the board items of their cards, as item:<node id> (the Status moves
// by hand). The server passes them to issue_events.py as arguments, so each one must match
// REF_RE or ITEM_RE: no other text ever reaches the command line.
export const REF_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+#\d{1,9}$/;
export const ITEM_RE = /^item:[A-Za-z0-9_-]{1,100}$/;
export const MAX_REFS = 40;

// "a/b#1,c/d#2" -> ['a/b#1', 'c/d#2'] (lower case, each once; an item id keeps its case: a node
// id is case sensitive). null when a ref is bad, when
// there is none, or when there are more than MAX_REFS.
export function parseRefs(q: string | null | undefined): string[] | null {
  const parts = String(q || '').split(',').map((s) => s.trim()).filter(Boolean);
  if (!parts.length || parts.length > MAX_REFS) return null;
  const out: string[] = [];
  for (const p of parts) {
    const item = ITEM_RE.test(p);
    if (!item && !REF_RE.test(p)) return null;
    const k = item ? p : p.toLowerCase();
    if (!out.includes(k)) out.push(k);
  }
  return out;
}
