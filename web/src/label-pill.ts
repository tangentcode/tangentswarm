// The label pills of the cards, the Table rows and the label filter (tangentswarm #871). Every
// GitHub label shows. A label with its own color in style.css gets the class lbl-<name>. Any other
// label gets only the plain "lbl" style: its name is free text ("good first issue", "x off"), and
// in a class attribute each word would be a class of its own.
const COLORED = new Set(['fast-track', 'human-review', 'slow-track', 'blocked']);

const esc = (s: unknown): string =>
  String(s ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]!));

export function labelClass(name: string): string {
  const k = String(name).toLowerCase();   // GitHub label names ignore case
  return COLORED.has(k) ? `lbl lbl-${k}` : 'lbl';
}

// A slow-track card in Backlog is frozen (#993): the swarm holds it in reserve. The label match is
// the one of the swarm (LABEL_RE in tangentswarm/slowtrack.py), so each card that it holds shows it.
const SLOW_TRACK = /^\s*slow[- _]?track\s*$/i;
export const isFrozen = (c: { status?: string | null; labels?: string[] | null }): boolean =>
  String(c.status || '').trim().toLowerCase() === 'backlog' && (c.labels || []).some((l) => SLOW_TRACK.test(String(l ?? '')));

// The title shows the full name of a label that is cut to the width of its card.
export const labelHtml = (name: string): string =>
  `<span class="${labelClass(name)}" title="${esc(name)}">${esc(name)}</span>`;

// The labels of two cards as one list: a label that both have shows once, in any case.
export function mergeLabels(a: string[], b: string[]): string[] {
  const seen = new Set(a.map((l) => String(l).toLowerCase()));
  const out = a.slice();
  for (const l of b) {
    const k = String(l).toLowerCase();
    if (!seen.has(k)) { seen.add(k); out.push(l); }
  }
  return out;
}
