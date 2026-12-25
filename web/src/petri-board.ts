// The Boards view as the live methodology Petri net (tangentswarm #371). Each board Status is a
// place, each card is a token (a chip with repo#number) beside its place. The net is from
// tangentcode/methodology diagrams-src/petri.gsd; the GS library draws it (platform #860).
// A status with no place is listed as unmapped, never guessed.

// The hosted GS library, pinned (Michal, 2026-12-19: import it from here directly).
export const GS_URL = 'https://make.minneron.com/lib/gs/0.1.0/gs.js';
export const MAX_CHIPS = 4;   // chips beside a place; more cards show as a "+N" count badge
export const MAX_DOTS = 5;    // token dots drawn in a place
export const NET_W = 1000;
export const NET_H = 1850;  // tangentswarm #795: one more place (Pre-Merge)

export interface Gs {
  createSketch(parent: Element, attrs: Record<string, unknown>): Element;
  addNode(parent: Element, id: string, attrs: Record<string, unknown>): Element;
  addEdge(parent: Element, src: string, dst: string, attrs: Record<string, unknown>): Element;
  addShape(parent: Element, tag: string, attrs: Record<string, unknown>): Element;
  setAttrs(el: Element, attrs: Record<string, unknown>): void;
}

export interface PCard {
  repo?: string; number?: number | null; title?: string; url?: string; status?: string;
  labels?: string[]; worker?: { kind?: string; state?: string; window?: string } | null;
}
export interface PBoard { key?: string; number?: number; columns?: string[]; cards?: PCard[] }

type Tone = 'flow' | 'human' | 'done' | 'cancel' | 'slot';
export interface PlaceDef { id: string; column: string; x: number; y: number; tone: Tone; side: 'left' | 'right' }

// Places: one per board column (petri.gsd). side: where the chips go, clear of steps and labels.
export const PLACES: PlaceDef[] = [
  { id: 'triage', column: 'Triage', x: 390, y: 90, tone: 'human', side: 'left' },
  { id: 'backlog', column: 'Backlog', x: 390, y: 280, tone: 'flow', side: 'right' },
  { id: 'in-progress', column: 'In Progress', x: 390, y: 470, tone: 'flow', side: 'left' },
  { id: 'needs-input', column: 'Needs Input', x: 660, y: 400, tone: 'human', side: 'right' },
  { id: 'auto-review', column: 'Auto Review', x: 390, y: 660, tone: 'flow', side: 'right' },
  // tangentswarm #795: Pre-Merge, between Auto Review and Merge Queue: the checks that need no staging
  // deploy run on many PRs at once; only a PR that passed them all enters Merge Queue
  { id: 'pre-merge', column: 'Pre-Merge', x: 390, y: 850, tone: 'flow', side: 'right' },
  // tangentswarm #741: Merge Queue, between Pre-Merge and Merging: the PRs that wait for the place
  { id: 'merge-queue', column: 'Merge Queue', x: 390, y: 1040, tone: 'flow', side: 'right' },
  { id: 'staging', column: 'Merging', x: 390, y: 1230, tone: 'flow', side: 'right' },
  { id: 'human-review', column: 'Human Review', x: 600, y: 1425, tone: 'human', side: 'right' },
  { id: 'ready', column: 'Ready', x: 390, y: 1515, tone: 'flow', side: 'left' },
  { id: 'done', column: 'Done', x: 390, y: 1720, tone: 'done', side: 'right' },
  { id: 'cancelled', column: 'Cancelled', x: 660, y: 1720, tone: 'cancel', side: 'right' },
  { id: 'worker-slot', column: 'Worker slot', x: 80, y: 375, tone: 'slot', side: 'right' },
];
const PLACE_D = 80;
const TONES: Record<Tone, [string, string]> = {
  flow: ['#eef4ff', '#3b5bdb'], human: ['#fff1d6', '#c77700'], done: ['#d8f3dc', '#2b8a3e'],
  cancel: ['#fde0e0', '#c92a2a'], slot: ['#e9ecef', '#495057'],
};

// Steps: [id, x, y, w, h, by]. by 'human' is drawn orange.
export const STEPS: [string, number, number, number, number, 'tool' | 'human'][] = [
  ['new-issue', 375, 34, 110, 12, 'tool'], ['triage-approve', 375, 219, 110, 12, 'tool'],
  ['close-not-planned', 604, 108, 12, 44, 'tool'], ['launch', 375, 409, 110, 12, 'tool'],
  ['ask', 559, 386, 12, 44, 'tool'], ['answer', 559, 450, 12, 44, 'human'],
  ['mark-ready', 375, 599, 110, 12, 'tool'], ['codex-finding', 244, 678, 12, 44, 'tool'],
  ['clean-post-check', 375, 789, 110, 12, 'tool'],
  ['pre-merge-pass', 375, 979, 110, 12, 'tool'], ['pre-merge-fails', 244, 868, 12, 44, 'tool'], ['next-in-line', 375, 1169, 110, 12, 'tool'], ['staging-fails', 244, 1248, 12, 44, 'tool'],
  ['gate-no-label', 375, 1369, 110, 12, 'tool'], ['gate-human-review-label', 585, 1359, 110, 12, 'tool'],
  ['human-approves', 539, 1508, 12, 44, 'human'], ['human-rejects', 844, 1443, 12, 44, 'human'],
  ['sent-back', 244, 1533, 12, 44, 'tool'], ['merge-to-main', 375, 1654, 110, 12, 'tool'],
];

// Arcs: [src, dst, extra attrs]. The loops back to In Progress bend round the left side.
const BACK = { 'control-count': 2, 'dst-anchor-x': 0, 'dst-anchor-y': 0.5 };
export const ARCS: [string, string, Record<string, unknown>?][] = [
  ['new-issue', 'triage'], ['triage', 'triage-approve'], ['triage-approve', 'backlog'],
  ['triage', 'close-not-planned'], ['backlog', 'launch'], ['launch', 'in-progress'],
  ['in-progress', 'ask'], ['ask', 'needs-input'], ['needs-input', 'answer'], ['answer', 'in-progress'],
  ['in-progress', 'mark-ready'], ['mark-ready', 'auto-review'], ['auto-review', 'codex-finding'],
  ['auto-review', 'clean-post-check'], ['clean-post-check', 'pre-merge'], ['pre-merge', 'pre-merge-pass'],
  ['pre-merge-pass', 'merge-queue'], ['pre-merge', 'pre-merge-fails'], ['merge-queue', 'next-in-line'],
  ['next-in-line', 'staging'], ['staging', 'staging-fails'],
  ['staging', 'gate-no-label'], ['staging', 'gate-human-review-label'], ['gate-no-label', 'ready'],
  ['gate-human-review-label', 'human-review'], ['human-review', 'human-approves'], ['human-approves', 'ready'],
  ['human-review', 'human-rejects'], ['ready', 'sent-back'], ['ready', 'merge-to-main'], ['merge-to-main', 'done'],
  ['codex-finding', 'in-progress', { ...BACK, 'ctrl1-x': 250, 'ctrl1-y': 550, 'ctrl2-x': 250, 'ctrl2-y': 510 }],
  ['pre-merge-fails', 'in-progress', { ...BACK, 'ctrl1-x': 250, 'ctrl1-y': 760, 'ctrl2-x': 250, 'ctrl2-y': 510 }],
  ['staging-fails', 'in-progress', { ...BACK, 'ctrl1-x': 250, 'ctrl1-y': 1120, 'ctrl2-x': 250, 'ctrl2-y': 510 }],
  ['sent-back', 'in-progress', { ...BACK, 'ctrl1-x': 250, 'ctrl1-y': 1405, 'ctrl2-x': 250, 'ctrl2-y': 510 }],
  ['human-rejects', 'in-progress', { 'control-count': 2, 'ctrl1-x': 850, 'ctrl1-y': 685, 'ctrl2-x': 600, 'ctrl2-y': 545, 'dst-anchor-x': 0.85, 'dst-anchor-y': 0.85 }],
  ['close-not-planned', 'cancelled', { 'control-count': 2, 'ctrl1-x': 950, 'ctrl1-y': 130, 'ctrl2-x': 950, 'ctrl2-y': 1760, 'dst-anchor-x': 1, 'dst-anchor-y': 0.5 }],
  ['worker-slot', 'launch', { 'dst-anchor-x': 0, 'dst-anchor-y': 0.5 }],
  ['merge-to-main', 'worker-slot', { sc: '#868e96', dashed: 'true', 'control-count': 2, 'ctrl1-x': 120, 'ctrl1-y': 1660, 'ctrl2-x': 120, 'ctrl2-y': 600, 'src-anchor-x': 0, 'src-anchor-y': 0.5, 'dst-anchor-x': 0.5, 'dst-anchor-y': 1 }],
];

// Step labels: [x, y, anchor, label, who fires it].
const LABELS: [number, number, string, string, string][] = [
  [495, 37, 'start', 'new issue', 'webhook'], [495, 222, 'start', 'triage: approve', 'manager agent'],
  [610, 85, 'middle', 'close: not planned', 'manager agent'], [495, 412, 'start', 'launch', 'free slot'],
  [565, 363, 'middle', 'ask', 'worker'], [565, 507, 'middle', 'answer', 'human'],
  [495, 602, 'start', 'push, mark ready', 'worker'], [234, 697, 'end', 'Codex finding', 'back to draft'],
  [495, 792, 'start', 'clean + post-check', 'MinBot pass'],
  [495, 982, 'start', 'Pre-Merge checks pass', 'many PRs at once'], [234, 887, 'end', 'Pre-Merge fails', 'back to draft'], [495, 1172, 'start', 'next in line', 'the place is free'], [234, 1267, 'end', 'tests or gate fail', 'back to draft'],
  [365, 1372, 'end', 'no label', 'gate passes'], [705, 1362, 'start', 'human-review label', 'gate passes'],
  [545, 1565, 'middle', 'moves card to Ready', 'human approves'], [850, 1500, 'middle', 'reject', 'comments, then moves the card'],
  [234, 1552, 'end', 'sent back', 'manager agent'], [495, 1657, 'start', 'merge to main', 'manager agent'],
];

// ---- statuses to places ----

/** A status name with case, spaces, hyphens and underscores made the same. */
export function statusKey(s: string | null | undefined): string {
  return String(s ?? '').trim().toLowerCase().replace(/[\s_-]+/g, ' ');
}
// Spellings that name the same column. Listed by hand: anything else is unmapped.
// tangentswarm #795: the Merging column was shown as Staging (internal key Pending), with the same option id.
const ALIASES: Record<string, string> = { canceled: 'cancelled', staging: 'merging', pending: 'merging' };
const BY_KEY = new Map(PLACES.map((p) => [statusKey(p.column), p]));

/** The place of a board status, or null when the net has no place for it. */
export function placeFor(status: string | null | undefined): PlaceDef | null {
  const k = statusKey(status);
  return BY_KEY.get(ALIASES[k] ?? k) ?? null;
}

const NO_STATUS = 'No status';
export interface Mapped { byPlace: Map<string, PCard[]>; unmapped: { status: string; cards: PCard[] }[] }

/** The cards of a board by place, and the statuses (columns and card statuses) with no place. */
export function mapBoard(b: PBoard): Mapped {
  const byPlace = new Map<string, PCard[]>(PLACES.map((p) => [p.id, []]));
  const un = new Map<string, { status: string; cards: PCard[] }>();
  const miss = (status: string) => {
    const k = statusKey(status);
    if (!un.has(k)) un.set(k, { status, cards: [] });
    return un.get(k)!;
  };
  for (const col of b.columns || []) if (!placeFor(col)) miss(col);
  for (const c of b.cards || []) {
    const p = c.status ? placeFor(c.status) : null;
    if (p) byPlace.get(p.id)!.push(c);
    else miss(c.status || NO_STATUS).cards.push(c);
  }
  return { byPlace, unmapped: [...un.values()] };
}

// ---- chips ----

export interface Mark { cls: string; text: string; title: string }
export interface Chip { ref: string; title: string; href: string; marks: Mark[]; labels?: string[] }

const safeUrl = (u: unknown): string => (/^https:\/\/github\.com\//.test(String(u || '')) ? String(u) : '');

/** The chip of a card: repo#number, the title for the hover, a GitHub link and its markers. */
export function chipOf(c: PCard): Chip {
  const repo = (c.repo || '').split('/').pop() || '';
  const marks: Mark[] = [];
  const labels = c.labels || [];
  if (labels.includes('fast-track')) marks.push({ cls: 'pm-ft', text: 'FT', title: 'fast-track' });
  if (labels.includes('human-review')) marks.push({ cls: 'pm-hr', text: 'HR', title: 'human-review' });
  const w = c.worker;
  if (w && w.kind) {
    const state = w.kind === 'live' ? (w.state || 'live') : w.kind === 'found' ? 'parked' : w.kind;
    marks.push({ cls: `pm-w ${state}`, text: 'W', title: `worker: ${state}${w.window ? ` (${w.window})` : ''}` });
  }
  return { ref: c.number ? `${repo}#${c.number}` : 'draft', title: c.title || '(no title)', href: safeUrl(c.url), marks, ...(labels.length ? { labels } : {}) };
}

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]!));
}

export function chipHtml(ch: Chip): string {
  const marks = ch.marks.map((m) => `<span class="pmark ${esc(m.cls)}" title="${esc(m.title)}">${esc(m.text)}</span>`).join('');
  // A chip has no room for pills: the hover lists every label (#871).
  const tip = esc(`${ch.ref}: ${ch.title}${ch.labels?.length ? `\nLabels: ${ch.labels.join(', ')}` : ''}`);
  const ref = ch.href
    ? `<a class="pref" href="${esc(ch.href)}" target="_blank" rel="noopener noreferrer" title="${tip}">${esc(ch.ref)}</a>`
    : `<span class="pref" title="${tip}">${esc(ch.ref)}</span>`;
  return `<span class="pchip">${ref}${marks}</span>`;
}

/** At most max chips; a crowded place adds a "+N" badge whose hover lists the rest. */
export function chipsHtml(cards: PCard[], max = MAX_CHIPS): string {
  const chips = cards.map(chipOf);
  const shown = chips.length > max ? chips.slice(0, max - 1) : chips;
  const rest = chips.slice(shown.length);
  const more = rest.length
    ? `<span class="pmore" title="${esc(rest.map((c) => `${c.ref}: ${c.title}`).join('\n'))}">+${rest.length}</span>` : '';
  return shown.map(chipHtml).join('') + more;
}

/** The chips of every place, placed beside it, as absolutely positioned boxes. */
export function overlayHtml(m: Mapped, max = MAX_CHIPS): string {
  return PLACES.map((p) => {
    const cards = m.byPlace.get(p.id) || [];
    if (!cards.length) return '';
    const pos = p.side === 'right' ? `left:${p.x + PLACE_D + 6}px` : `right:${NET_W - p.x + 6}px`;
    return `<div class="pchips ${p.side}" data-place="${esc(p.id)}" style="${pos};top:${p.y}px">${chipsHtml(cards, max)}</div>`;
  }).join('');
}

// Statuses with no place in the net that wait for a person: gold, as the human places (#843).
const HUMAN_UNMAPPED = new Set(['discuss']);

export function unmappedHtml(m: Mapped, max = MAX_CHIPS): string {
  if (!m.unmapped.length) return '';
  const rows = m.unmapped.map((u) =>
    `<div class="punmapped-row"${HUMAN_UNMAPPED.has(statusKey(u.status)) ? ' data-tone="human"' : ''}><span class="pstatus">${esc(u.status)}</span> <span class="kcount">${u.cards.length}</span> ${chipsHtml(u.cards, max)}</div>`).join('');
  return `<div class="punmapped" title="Board statuses with no place in the Petri net">
    <div class="small muted">Unmapped statuses (no place in the net):</div>${rows}</div>`;
}

// ---- the GS library ----

export type GsState =
  | { status: 'idle' } | { status: 'loading' } | { status: 'ready'; gs: Gs } | { status: 'failed'; error: string };

const API = ['createSketch', 'addNode', 'addEdge', 'addShape', 'setAttrs'] as const;

/** Loads the GS module once. done() runs when it is ready or failed. A failure stays: no retry loop. */
export function gsLoader(url = GS_URL, imp: (u: string) => Promise<unknown> = (u) => import(/* @vite-ignore */ u)) {
  let st: GsState = { status: 'idle' };
  return {
    url,
    get state(): GsState { return st; },
    load(done: () => void = () => {}): void {
      if (st.status !== 'idle') return;
      st = { status: 'loading' };
      let p: Promise<unknown>;
      try { p = imp(url); } catch (e) { p = Promise.reject(e); }
      p.then((m: any) => {
        const missing = API.filter((f) => typeof m?.[f] !== 'function');
        st = missing.length ? { status: 'failed', error: `not the GS library (no ${missing.join(', ')})` } : { status: 'ready', gs: m as Gs };
      }, (e) => { st = { status: 'failed', error: e instanceof Error ? e.message : String(e) }; })
        .then(done);
    },
  };
}

/** Draws the net into host: places (no tokens yet), steps, arcs and step labels. */
export function buildNet(gs: Gs, host: Element): Element {
  const sk = gs.createSketch(host, { width: NET_W, height: NET_H, bg: '#ffffff' });
  for (const p of PLACES) {
    const [fc, sc] = TONES[p.tone];
    gs.addNode(sk, p.id, {
      'data-kind': 'place', 'data-column': p.column, 'shape-type': 'ellipse', x: p.x, y: p.y, w: PLACE_D, h: PLACE_D,
      fc, sc, 'stroke-width': 2.2, tc: '#1b1f24', 'font-size': p.column.length > 9 ? 12 : 13, bold: 1,
      text: p.column.replace(' ', '\n'), tokens: 0,
    });
  }
  for (const [id, x, y, w, h, by] of STEPS) {
    const c = by === 'human' ? '#c77700' : '#212529';
    gs.addNode(sk, id, { 'data-kind': 'transition', 'data-by': by, 'shape-type': 'rectangle', x, y, w, h, br: 2, fc: c, sc: c });
  }
  for (const [src, dst, extra] of ARCS) gs.addEdge(sk, src, dst, { 'arrow-state': 2, sc: '#495057', ...(extra || {}) });
  for (const [x, y, anchor, label, by] of LABELS) {
    gs.addShape(sk, 'gs-text', { x, y, 'text-anchor': anchor, size: 12.5, fc: '#1b1f24', bold: 1, text: label });
    gs.addShape(sk, 'gs-text', { x, y: y + 15, 'text-anchor': anchor, size: 11, fc: '#5b6470', bold: 0, text: by });
  }
  return sk;
}

/** Sets the token dots of each place: only the changed attributes redraw. */
export function setTokens(gs: Gs, sk: Element, m: Mapped): void {
  for (const p of PLACES) {
    const node = sk.querySelector(`[id="${p.id}"]`);
    const n = Math.min((m.byPlace.get(p.id) || []).length, MAX_DOTS);
    if (node && node.getAttribute('tokens') !== String(n)) gs.setAttrs(node, { tokens: n });
  }
}

const keyOf = (b: PBoard) => String(b.key ?? b.number ?? '');

/** Draws the shown boards into view. A board that is already drawn keeps its sketch: only its
 *  tokens, chips, head and unmapped list change, so a live push does not redraw the net. */
export function drawBoards(view: HTMLElement, gs: Gs, boards: PBoard[], headHtml: (b: PBoard) => string): void {
  const have = new Map<string, HTMLElement>();
  for (const el of view.querySelectorAll<HTMLElement>(':scope > .pboard')) have.set(el.dataset.board || '', el);
  const keep = new Set<string>();
  for (const b of boards) {
    const k = keyOf(b);
    keep.add(k);
    let el = have.get(k);
    if (!el) {
      el = document.createElement('div');
      el.className = 'pboard';
      el.dataset.board = k;
      el.innerHTML = `<div class="phead"></div><div class="pnet" style="width:${NET_W}px;height:${NET_H}px"><div class="psketch"></div><div class="poverlay"></div></div><div class="pextra"></div>`;
      buildNet(gs, el.querySelector('.psketch')!);
    }
    view.appendChild(el);   // keeps the order of the shown boards
    const m = mapBoard(b);
    el.querySelector('.phead')!.innerHTML = headHtml(b);
    const sk = el.querySelector('.psketch')!.firstElementChild;
    if (sk) setTokens(gs, sk, m);
    el.querySelector('.poverlay')!.innerHTML = overlayHtml(m);
    el.querySelector('.pextra')!.innerHTML = unmappedHtml(m);
  }
  for (const [k, el] of have) if (!keep.has(k)) el.remove();
}

/** The note above the column grid while the GS library loads, or when it did not load. */
export function fallbackNote(st: GsState, url: string): string {
  if (st.status === 'failed')
    return `<p class="petri-note">Petri net: the GS library did not load from ${esc(url)} (${esc(st.error)}). The column grid is shown.</p>`;
  if (st.status === 'loading' || st.status === 'idle') return '<p class="petri-note muted">Petri net: loading the GS library...</p>';
  return '';
}

export const PETRI_KEY = 'swarm-status:board-petri';
type Store = Pick<Storage, 'getItem' | 'setItem'>;
/** The stored Petri toggle. Nothing stored (or no storage): off, the column grid. */
export function readPetri(store: Store | null | undefined): boolean {
  try { return !!store && store.getItem(PETRI_KEY) === 'on'; } catch { return false; }
}
export function writePetri(store: Store | null | undefined, on: boolean): void {
  try { if (store) store.setItem(PETRI_KEY, on ? 'on' : 'off'); } catch { /* private mode */ }
}
