// The bar math of the usage strip (tangentswarm #434). Pure functions, no DOM.
// Input: one account of /status/api/limits (dump_limits.py). Output: the lines of its bar,
// each a used share from 0 to 100. A window with no number gives no line; an account with no
// line is "unknown" and the strip draws an empty outline. No number is ever guessed.
export interface LimitWindow {
  label: string;
  key?: string;               // 'core' or 'graphql' for the GitHub windows
  remaining: number | null;
  limit: number | null;
  unit: string;
  reset_at: number | null;    // epoch seconds
  blocked: boolean | null;
  note?: string;
}

export interface LimitAccount {
  name: string;
  short?: string;
  api?: string;
  source?: string;
  status?: string;
  reason?: string;
  plan?: string;
  as_of?: number | null;
  windows?: LimitWindow[];
  blocked?: boolean | null;
}

export interface BarLine {
  label: string;
  pct: number;        // the used share, clamped to 0..100, for the width
  used: number;       // the used share as the source gave it (it can pass 100)
  shade: string;      // a CSS class: 'main', 'core' or 'graphql'
  reset_at: number | null;
}

export interface Bar {
  label: string;
  lines: BarLine[];   // back to front: the last line is drawn on top
  unknown: boolean;
  blocked: boolean;
  text: string;       // the short number after the bar: '42%', '12% / 3%' or 'unknown'
}

// Used share (0..100+) of one window, or null when the window has no number.
// A '%' window with no limit counts against 100.
export function usedPct(w: LimitWindow): number | null {
  const rem = w.remaining;
  if (typeof rem !== 'number' || !Number.isFinite(rem)) return null;
  let limit = w.limit;
  if ((limit === null || limit === undefined) && w.unit === '%') limit = 100;
  if (typeof limit !== 'number' || !Number.isFinite(limit) || limit <= 0) return null;
  return ((limit - rem) / limit) * 100;
}

export function clampPct(p: number): number {
  return Math.max(0, Math.min(100, p));
}

function round(p: number): number {
  return Math.round(p * 10) / 10;
}

function line(w: LimitWindow, shade: string): BarLine | null {
  const u = usedPct(w);
  if (u === null) return null;
  return { label: w.label, pct: clampPct(u), used: round(u), shade, reset_at: w.reset_at ?? null };
}

// The GitHub windows: REST core and GraphQL, each normalized to its own limit.
function githubLines(ws: LimitWindow[]): BarLine[] | null {
  const gh = ws.filter((w) => w.key === 'core' || w.key === 'graphql');
  if (!gh.length) return null;
  const lines = gh.map((w) => line(w, w.key as string)).filter((l): l is BarLine => l !== null);
  // the larger line goes behind, so the smaller one stays visible in front
  return lines.sort((a, b) => b.pct - a.pct);
}

export function barOf(a: LimitAccount): Bar {
  const ws = a.windows || [];
  let lines = githubLines(ws);
  if (lines === null) {
    // one line: the window nearest its limit
    const all = ws.map((w) => line(w, 'main')).filter((l): l is BarLine => l !== null);
    all.sort((x, y) => y.used - x.used);
    lines = all.slice(0, 1);
  }
  const unknown = lines.length === 0;
  const blocked = a.blocked === true || lines.some((l) => l.used >= 100);
  const text = unknown ? 'unknown'
    : lines.length === 1 ? `${Math.round(lines[0].used)}%`
      : [...lines].reverse().map((l) => `${Math.round(l.used)}%`).join(' / ');
  return { label: a.short || a.name, lines, unknown, blocked, text };
}
