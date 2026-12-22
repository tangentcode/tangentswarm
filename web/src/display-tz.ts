// The time zone of every time on the status page (tangentswarm #855). It is [web]
// display_timezone of the tangentswarm config (an IANA name). The server sends it as
// display_timezone in each /status/api/uptime answer, and <server-clock> sets it here.
// Until an answer came, and for a name that the browser does not know, it is DEFAULT_TZ.
// A part of the page that keeps drawn times on screen draws them again on onDisplayTz().
// All times on the page go through the functions below, so they all have the zone label.

export const DEFAULT_TZ = 'America/New_York';   // as config.DEFAULT_DISPLAY_TIMEZONE

// tz when it is a time zone name that Intl knows, else DEFAULT_TZ.
export function validTz(tz: unknown): string {
  if (typeof tz !== 'string' || !tz.trim()) return DEFAULT_TZ;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone: tz.trim() });
    return tz.trim();
  } catch {
    return DEFAULT_TZ;
  }
}

let current = DEFAULT_TZ;
const listeners = new Set<() => void>();
const formats = new Map<string, Intl.DateTimeFormat>();

export const displayTz = (): string => current;

export function setDisplayTz(tz: unknown): void {
  const next = validTz(tz);
  if (next === current) return;
  current = next;
  for (const f of [...listeners]) f();
}

// Call f after each change of the zone. Returns the function that stops it.
export function onDisplayTz(f: () => void): () => void {
  listeners.add(f);
  return () => { listeners.delete(f); };
}

// A formatter in the display zone. It is kept, because making one is slow.
export function tzFormat(locale: string, o: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = `${current}|${locale}|${JSON.stringify(o)}`;
  let f = formats.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat(locale, { ...o, timeZone: current });
    formats.set(key, f);
  }
  return f;
}

function zoneName(ms: number, style: 'short' | 'shortGeneric'): string {
  return tzFormat('en-US', { timeZoneName: style }).formatToParts(new Date(ms)).find((p) => p.type === 'timeZoneName')?.value || '';
}

// The label of the zone at ms: ET, CT, PT. A zone with no such short name has the label of its
// offset at ms: UTC, GMT+1.
export function tzLabel(ms: number = Date.now()): string {
  const g = zoneName(ms, 'shortGeneric');
  return /^[A-Z]{1,2}T$/.test(g) && g !== 'GMT' ? g : zoneName(ms, 'short') || current;
}

const text = (ms: number, locale: string, o: Intl.DateTimeFormatOptions): string =>
  (Number.isFinite(ms) ? `${tzFormat(locale, o).format(new Date(ms))} ${tzLabel(ms)}` : '');

// Dec 17, 2026, 4:15:00 PM ET
export const fmtStamp = (ms: number): string => text(ms, 'en-US',
  { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit' });
// Dec 17, 4:15 PM ET
export const fmtDayTime = (ms: number): string => text(ms, 'en-US',
  { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
// 4:15:00 PM ET
export const fmtTime = (ms: number): string => text(ms, 'en-US', { hour: 'numeric', minute: '2-digit', second: '2-digit' });
// 16:15:00, with no label: for a column or a clock that shows the label on its own.
export const fmtTime24 = (ms: number): string => (Number.isFinite(ms)
  ? tzFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(new Date(ms)) : '');

// How far the wall clock of the display zone is ahead of UTC at ms, in ms.
export function tzOffset(ms: number): number {
  const p: Record<string, number> = {};
  const f = tzFormat('en-US', { year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', hourCycle: 'h23' });
  for (const x of f.formatToParts(new Date(ms))) p[x.type] = Number(x.value);
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute) - Math.floor(ms / 60000) * 60000;
}
