// What the page shows that is only in memory, kept across the reload for a new build
// (tangentswarm #528): the picked board, the open pane, parked screen or transcript, the
// "Claude windows only" toggle, the opened and closed board columns, and the "Show bot noise"
// toggle and the height of the events panel.
// The Boards view (URL hash), the swimlane toggle, the events dock and the Auto-scroll choice
// of the events panel (localStorage) keep themselves.
//
// saveState(store, state, now) writes the state before the reload. takeState(store, now)
// reads it one time on the new page and removes it, so a later reload by hand starts clean.
// A state older than maxAgeMs, or one that is not valid, gives null. Each field is checked
// on its own: a bad field is dropped and the other fields stay.
export const STATE_KEY = 'swarm-status-page-state';
export const STATE_MAX_AGE_MS = 120000;

// worker (#639): the worker popup of a ticket; its id is the refs of the ticket and its PRs.
// It finds its worker again after the reload.
// transcript: only from a page of a build before #896 (view-tabs.ts fromLegacy reads it).
export const VIEW_MODES = ['pane', 'parked', 'transcript', 'worker'] as const;

export interface OpenView {
  mode: (typeof VIEW_MODES)[number];
  id: string;
  query?: string;
  label?: string;
  tab?: 'screen' | 'transcript';   // the user's choice of the Live / Transcript toggle (#896)
}

export interface PageState {
  boardPick?: string;
  view?: OpenView | null;
  onlyClaude?: boolean;
  cols?: Record<string, boolean>;
  events?: { skips?: boolean; height?: string };
}

export interface StateStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

const MAX_TEXT = 500;
const text = (v: unknown): v is string => typeof v === 'string' && v.length > 0 && v.length <= MAX_TEXT;

function cleanView(v: any): OpenView | null {
  if (!v || typeof v !== 'object' || !VIEW_MODES.includes(v.mode) || !text(v.id)) return null;
  if (v.mode === 'transcript' && !text(v.query)) return null;   // a transcript is loaded by its query
  const out: OpenView = { mode: v.mode, id: v.id };
  if (text(v.query)) out.query = v.query;
  if (text(v.label)) out.label = v.label;
  if (v.tab === 'screen' || v.tab === 'transcript') out.tab = v.tab;
  return out;
}

export function cleanState(s: any): PageState {
  const out: PageState = {};
  if (!s || typeof s !== 'object') return out;
  if (text(s.boardPick)) out.boardPick = s.boardPick;
  const view = cleanView(s.view);
  if (view) out.view = view;
  if (typeof s.onlyClaude === 'boolean') out.onlyClaude = s.onlyClaude;
  if (s.cols && typeof s.cols === 'object' && !Array.isArray(s.cols)) {
    const cols: Record<string, boolean> = {};
    for (const [k, v] of Object.entries(s.cols).slice(0, 500)) if (text(k) && typeof v === 'boolean') cols[k] = v;
    out.cols = cols;
  }
  if (s.events && typeof s.events === 'object') {
    const e: NonNullable<PageState['events']> = {};
    if (typeof s.events.skips === 'boolean') e.skips = s.events.skips;
    if (typeof s.events.height === 'string' && /^\d{2,5}px$/.test(s.events.height)) e.height = s.events.height;
    out.events = e;
  }
  return out;
}

// True when the state was written. A failed write changes nothing: the reload still runs.
export function saveState(store: StateStore | null | undefined, state: PageState, now: number = Date.now()): boolean {
  try {
    if (!store) return false;
    store.setItem(STATE_KEY, JSON.stringify({ at: now, state: cleanState(state) }));
    return true;
  } catch {
    return false;
  }
}

export function takeState(store: StateStore | null | undefined, now: number = Date.now(), maxAgeMs: number = STATE_MAX_AGE_MS): PageState | null {
  let raw: string | null;
  try {
    if (!store) return null;
    raw = store.getItem(STATE_KEY);
    if (raw === null) return null;
    store.removeItem(STATE_KEY);
  } catch {
    return null;
  }
  let saved: any;
  try { saved = JSON.parse(raw); } catch { return null; }
  if (!saved || typeof saved !== 'object' || typeof saved.at !== 'number') return null;
  const age = now - saved.at;
  if (!(age >= 0 && age <= maxAgeMs)) return null;
  return cleanState(saved.state);
}
