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

// Local token counts (Muse, tangentswarm #1077). input contains cached; total is input + output.
export interface TokenCount {
  input: number;
  cached: number;
  output: number;
  total: number;
}

export interface TokenTotals {
  windows: (TokenCount & { label: string; models: (TokenCount & { model: string | null })[] })[];
  last_activity_at: number | null;   // epoch seconds
  unreadable?: number;               // logs that could not be read: the counts are too low
  bad_lines?: number;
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
  tokens?: TokenTotals;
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
  tokens: boolean;    // text is a token count: there is no share, so the strip draws no bar
  text: string;       // the short number after the bar: '42%', '12% / 3%', '0 tokens / 7d' or 'unknown'
}

const TOKEN_WINDOW = '7-day';   // the window of the token count in the strip

// 950, 12.3K, 34.2M
export function shortCount(n: number): string {
  return new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

// '0 tokens / 7d', or null when the account has no such count.
export function tokenText(a: LimitAccount): string | null {
  const w = a.tokens?.windows.find((x) => x.label === TOKEN_WINDOW);
  return w && Number.isFinite(w.total) ? `${shortCount(w.total)} tokens / 7d` : null;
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
  // a percentage wins; a token count is never turned into one
  const count = lines.length === 0 ? tokenText(a) : null;
  const unknown = lines.length === 0 && count === null;
  const blocked = a.blocked === true || lines.some((l) => l.used >= 100);
  const text = count !== null ? count : unknown ? 'unknown'
    : lines.length === 1 ? `${Math.round(lines[0].used)}%`
      : [...lines].reverse().map((l) => `${Math.round(l.used)}%`).join(' / ');
  return { label: a.short || a.name, lines, unknown, blocked, tokens: count !== null, text };
}
