// The move cue of the Boards and Table views (tangentswarm #642). When pushed board data puts
// a card in another column than the data before it, or adds a card, the card (Boards view) and
// its mark (Table view) flash for a short time, so a move is easy to see. Plain data: main.ts
// and table-view.ts draw the class, and this file is tested in node.

type CueCard = { id?: string; repo?: string; number?: number | null; status?: string };
type CueBoard = { owner?: string; number?: number; cards?: CueCard[] };
type CueData = { boards?: CueBoard[] } | null | undefined;

export type Cue = { from: string | null; to: string; until: number };

// The key of a card or mark: "owner/repo#n" in lower case, else the item id.
export function cueKey(c: { id?: string; repo?: string; number?: number | null }): string {
  if (c.repo && c.number) return `${c.repo}#${c.number}`.toLowerCase();
  return c.id ? `id:${c.id}` : '';
}

const boardOf = (b: CueBoard): string => `${String(b.owner || '').toLowerCase()}/${b.number}`;

// The cards of next that moved or are new since prev: key -> {from, to}. With no prev (the
// first load), nothing moved. A board that prev did not have is new as a whole: no cue.
export function movedCards(prev: CueData, next: CueData): Map<string, { from: string | null; to: string }> {
  const out = new Map<string, { from: string | null; to: string }>();
  if (!prev || !prev.boards || !next || !next.boards) return out;
  const before = new Map<string, Map<string, string>>();
  for (const b of prev.boards) {
    const m = new Map<string, string>();
    for (const c of b.cards || []) { const k = cueKey(c); if (k) m.set(k, c.status || ''); }
    before.set(boardOf(b), m);
  }
  for (const b of next.boards) {
    const old = before.get(boardOf(b));
    if (!old) continue;
    for (const c of b.cards || []) {
      const k = cueKey(c);
      if (!k) continue;
      const was = old.get(k);
      if (was === undefined) out.set(k, { from: null, to: c.status || '' });
      else if (was !== (c.status || '')) out.set(k, { from: was, to: c.status || '' });
    }
  }
  return out;
}

// The cues of the shown data: update() with each new data, get() while drawing.
export function createCues(holdMs = 3000, now: () => number = Date.now) {
  const cues = new Map<string, Cue>();
  return {
    update(prev: CueData, next: CueData): number {
      const t = now();
      for (const [k, c] of cues) if (c.until <= t) cues.delete(k);
      const moved = movedCards(prev, next);
      for (const [k, m] of moved) cues.set(k, { ...m, until: t + holdMs });
      return moved.size;
    },
    get(key: string): Cue | null {
      const c = key ? cues.get(key) : undefined;
      return c && c.until > now() ? c : null;
    },
  };
}

export const cueTip = (c: Cue): string => (c.from === null ? `new in ${c.to}` : `moved ${c.from} -> ${c.to}`);
