// The board selection of the Boards and Table views (tangentswarm #637), as plain data.
// A plain click on a board tab shows only that board, or every board ("All boards").
// A Ctrl-click (Cmd-click on macOS) turns one board on or off in the selection. Any set of
// boards can be on, also none (an empty view). A selection of every board is "All boards".
// One selection is shared by both views. It is kept in the URL (?boards=...), so a reload
// keeps it.

export const ALL_PICK = 'all';
// 'all', or the keys of the boards that are on (in the order they were turned on).
export type Pick = typeof ALL_PICK | string[];

export const PICK_PARAM = 'boards';

// Accepts the old form too: one board key as a string (a saved page state, an old test).
export function asPick(p: unknown): Pick {
  if (p === ALL_PICK) return ALL_PICK;
  if (typeof p === 'string') return p ? [p] : ALL_PICK;
  if (Array.isArray(p)) return [...new Set(p.filter((k): k is string => typeof k === 'string' && k.length > 0))];
  return ALL_PICK;
}

// The selection against the loaded boards. A key of no loaded board is dropped. A selection
// of every loaded board is 'all'. A non-empty selection with no loaded board left (the boards
// changed) falls back to 'all', as the single pick did before. An empty selection stays empty.
export function normalizePick(pick: Pick, keys: string[]): Pick {
  if (pick === ALL_PICK) return ALL_PICK;
  const known = pick.filter((k) => keys.includes(k));
  if (pick.length && !known.length) return ALL_PICK;
  if (keys.length && keys.every((k) => known.includes(k))) return ALL_PICK;
  return known;
}

// The new selection after a click on the tab `key` ('all' for "All boards").
// multi: the click was a Ctrl-click or a Cmd-click.
export function clickPick(pick: Pick, key: string, multi: boolean, keys: string[]): Pick {
  if (!multi) return key === ALL_PICK ? ALL_PICK : [key];
  const on = pick === ALL_PICK ? keys.slice() : pick.filter((k) => keys.includes(k));
  if (key === ALL_PICK) return pick === ALL_PICK ? [] : ALL_PICK;   // all on <-> all off
  const next = on.includes(key) ? on.filter((k) => k !== key) : [...on, key];
  return normalizePick(next, keys);
}

export const isAll = (pick: Pick): boolean => pick === ALL_PICK;
export const pickHas = (pick: Pick, key: string): boolean => pick === ALL_PICK || pick.includes(key);

// Is the tab `key` lit? "All boards" is lit only for 'all'; a board tab when it is on.
export const tabOn = (pick: Pick, key: string): boolean => (key === ALL_PICK ? pick === ALL_PICK : pick !== ALL_PICK && pick.includes(key));

// ---- the URL ----------------------------------------------------------------------------------
// No parameter: all boards. "?boards=" (empty): no board. "?boards=a,b": the boards a and b.
// A board key (owner/number) has no comma.
export function readPickParam(search: string): Pick | null {
  const p = new URLSearchParams(search);
  if (!p.has(PICK_PARAM)) return null;
  return (p.get(PICK_PARAM) || '').split(',').map((s) => s.trim()).filter(Boolean);
}

// The search string with the selection in it, and the other parameters kept.
export function writePickParam(search: string, pick: Pick): string {
  const p = new URLSearchParams(search);
  if (pick === ALL_PICK) p.delete(PICK_PARAM);
  else p.set(PICK_PARAM, pick.join(','));
  const s = p.toString().replace(/%2F/gi, '/').replace(/%2C/gi, ',');
  return s ? `?${s}` : '';
}

// The selection when the page starts, and the search string to put in the URL for it.
// The URL wins. With no parameter, the selection of a saved page state (an older build, which
// kept it only in memory: one board key) is used, and it goes into the URL, so the next reload
// keeps it too (#640, Codex). The URL is the only store of the selection after the start.
export function startPick(search: string, legacy: unknown): { pick: Pick; search: string } {
  const pick = readPickParam(search) ?? asPick(legacy);
  return { pick, search: writePickParam(search, pick) };
}
