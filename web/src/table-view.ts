// The Table view of the status page (tangentswarm #629): one row per open issue, with a matrix
// of narrow columns on the left that works like a Kanban board. The issue has a green square in
// its column, and each PR that closes it has a blue diamond in the PR's own column. A PR that
// closes no shown issue has its own row with only its diamond. A ticket of a tracking-only board
// that never gets a PR has a triangle (#1017). Canceled items are left out, and
// Done items too, except the ones closed or merged in the Done window (#631). main.ts draws the HTML; this file is plain data and strings, so it is tested in node.
import { boardKeyOf, boardTag, columnOfStatus, columnOrder, idPrefix, sharedColumns, type Board, type Card, type Tag } from './board-lanes.ts';
import { WINDOW_PREFIX, isInteractive, windowKey } from '../server/worker-index.mts';
import { bestWorker, ICON_LEGEND, iconHtml, iconState, isNeedsInput, refOf as workerRef, type IconState, type Index } from './worker-icon.ts';
import { effectiveStatus, statusTone, toneAttr, type Tone } from './status-tone.ts';
import { replyHtml, replyTarget, type ReplyOf } from './needs-input-reply.ts';
import { fmtStamp } from './display-tz.ts';
import { labelClass, labelHtml, mergeLabels } from './label-pill.ts';
import { PHASE_NAME, filterEvents, spanAt, timeSpans, timelineHtml, type HistFilter } from './hist-timeline.ts';

// The shape of an issue mark (#1017): a square is a ticket that should get a PR, a triangle is a
// ticket of a tracking-only board that never gets one. Its board can pick another shape (card_icon).
// The path is drawn in a 12 x 12 box with a 2 wide stroke and round joins: rounded corners. Both
// are equilateral (side 10).
const ICON_PATHS = { triangle: 'M6 1.67L11 10.33H1Z', play: 'M10.33 6L1.67 11V1Z' } as const;
export type CardIcon = keyof typeof ICON_PATHS;
const OPT_IN_LABEL = 'swarm';   // tracking.LABEL: this ticket is worked by the swarm after all
export function cardIcon(b: Board, labels: unknown): CardIcon | null {
  if (b.tracking_only && Array.isArray(labels) && labels.some((l) => String(l).trim().toLowerCase() === OPT_IN_LABEL)) return null;
  const k = String(b.card_icon || '');
  return Object.hasOwn(ICON_PATHS, k) ? k as CardIcon : null;
}
const iconSvg = (k: CardIcon): string => `<svg viewBox="0 0 12 12" aria-hidden="true"><path d="${ICON_PATHS[k]}"/></svg>`;

export type Mark = {
  kind: 'issue' | 'pr' | 'note';
  column: string;
  repo: string;
  number: number | null;
  title: string;
  draft: boolean;
  url: string;                // its GitHub link ('' when not known)
  tag: string;                // its ID prefix: its repo's prefix, else its card's board label (#770; '' for a PR on no loaded board)
  icon?: CardIcon;            // the shape of an issue mark that is no square (#1017)
  offboard?: true;            // a PR that is on no loaded board: drawn in the column of its issue
};
export type Row = {
  key: string;                // board key + repo#number (or card id): unique in the table
  board: Tag;
  boardColumns: string[];     // the columns of the row's board: the others are hatched
  ticketColumns: string[];    // the columns of the row's board that accept a ticket (#832)
  kind: 'issue' | 'pr' | 'note' | 'session';   // session: an interactive window with no ticket row (#895)
  repo: string;
  number: number | null;
  title: string;
  url: string;
  labels: string[];           // all labels of its card, and of the PRs on the row (#871)
  column: string;             // the column of the row's own card
  marks: Mark[];
  items: string[];            // the board item ids of the row's card and its linked PR cards (#664)
  prs: number;                // the number of linked PRs
  noIssue?: 'none' | 'hidden'; // a PR row: it closes no issue, or only issues the table does not show (#638)
  done: boolean;              // the row's own card was closed or merged in the Done window
  created: number;            // ms: the creation time of the row's card (0: not known)
  moved: number;              // ms: the last move of the row's card or of a linked PR card
  recent: number;             // ms: the last move or update of the row's card or a linked PR
  gone?: string;              // why the normal view leaves the card out (a search row only, #634)
  // Of a session row: its key in the worker index, its branch, and the start of its Claude in ms (0: not known).
  session?: { ref: string; branch: string; started: number };
  dim?: string;               // a search match that the filters hide: why (#634)
};
export type Group = { tag: Tag | null; rows: Row[] };
export type Table = {
  columns: string[]; only: string[]; groups: Group[]; issues: number; prs: number;
  done: number;               // the shown rows of recently closed or merged items
  hidden: string[];           // the columns whose rows are hidden (their labels show it)
  hiddenRows: number;         // the rows that are hidden because all their marks are in them
  shown: number;              // the issues (and draft notes) the table shows: the one number of the summary (#633)
  counts: Record<string, number>; // column -> its distinct items, also those of hidden rows (#633)
  sort: SortKey; rev: boolean; doneDays: number;
  query: string;              // the search text (#634); '' when there is no search
  matches: number;            // the rows that match the search
  dimmed: number;             // the matches that the filters hide: they show dimmed
  solo: string[];             // the soloed columns (#666, #882), in table order; [] when none
  soloRows: number;           // the rows that the solo shows, the dimmed ones included
  labels: LabelPill[];        // the label filter pills above Ticket (#719)
  labelSolo: string;          // the soloed label (#719), as the pill shows it; '' when none
  labelRows: number;          // the rows that the label filter hides (not those of hidden columns)
  ticketRows: Row[];          // the rows of all boards that the interactive windows join with (#895)
  sessions: string;           // the session rows it was built with (sessionSig)
  showInteractive: boolean;   // the session rows are shown (#919)
};
// A label filter pill (#719): the label, the number of shown-board rows that have it, and its state.
// off: its rows are filtered out (a hidden label, or any other label while one is soloed).
export type LabelPill = { name: string; n: number; off: boolean; solo: boolean };

// ---- options (tangentswarm #631): sort, hidden columns and the Done window -------------------
// Kept in localStorage, so a reload keeps them.
// The ID sort (#638) took the place of the Number and Board sorts: a stored one of them reads as ID.
// The worker and age sorts (#717) are the heads of the worker icon and stopwatch columns.
export type SortKey = 'created' | 'furthest' | 'recent' | 'id' | 'worker' | 'age';
export const SORTS: [SortKey, string][] = [
  ['created', 'Created (newest first)'],
  ['furthest', 'Furthest along'],
  ['recent', 'Recently moved or updated'],
  ['id', 'ID'],
  ['worker', 'Worker state (working first)'],
  ['age', 'Last touch (newest first)'],
];
const OLD_SORTS: Record<string, SortKey> = { number: 'id', board: 'id' };
export const DONE_DAYS = [1, 3, 7, 14, 30];
export type TableOpts = {
  sort: SortKey;
  rev: boolean;               // the reverse of the sort's own order
  hidden: string[];           // lower-case column names
  doneDays: number;           // the Done column shows items closed or merged in this many days
  showEmpty: boolean;         // show the columns with no item (#665); off: they are left out
  showInteractive: boolean;   // show the interactive windows as rows (#919); off: they are left out
  hiddenLabels: string[];     // lower-case labels whose rows are filtered out (#719)
  labelSolo: string;          // lower-case label: only its rows show (#719); '' for none
  now?: number;               // ms, for tests; else Date.now()
  query?: string;             // the search box (#634): never stored
  solo?: string[];            // the soloed columns (#666, #882): never stored
  workers?: Index | null;     // the worker index, for the worker sort (#717): never stored
  touched?: Touched | null;   // the touch times, for the age sort (#717): never stored
};
export const TABLE_KEY = 'swarm-status:table-view';
export const DEFAULT_OPTS: TableOpts = { sort: 'created', rev: false, hidden: ['deferred', 'discuss'], doneDays: 7, showEmpty: false, showInteractive: false, hiddenLabels: [], labelSolo: '' };
const DAY_MS = 86400000;

type Store = Pick<Storage, 'getItem' | 'setItem'>;

export function cleanOpts(v: unknown): TableOpts {
  const o = (v && typeof v === 'object' ? v : {}) as Record<string, unknown>;
  const sort = SORTS.some(([k]) => k === o.sort) ? (o.sort as SortKey)
    : typeof o.sort === 'string' && Object.hasOwn(OLD_SORTS, o.sort) ? OLD_SORTS[o.sort] : DEFAULT_OPTS.sort;
  const names = (v: unknown, dflt: string[]): string[] => (Array.isArray(v)
    ? [...new Set(v.filter((x) => typeof x === 'string' && x && x.length <= 100).map((x) => (x as string).toLowerCase()))].slice(0, 100)
    : dflt.slice());
  const hidden = names(o.hidden, DEFAULT_OPTS.hidden);
  const doneDays = DONE_DAYS.includes(o.doneDays as number) ? (o.doneDays as number) : DEFAULT_OPTS.doneDays;
  // The label filter (#719). A state stored before #719 has neither field: no label is filtered.
  const hiddenLabels = names(o.hiddenLabels, DEFAULT_OPTS.hiddenLabels);
  const labelSolo = typeof o.labelSolo === 'string' && o.labelSolo.length <= 100 ? o.labelSolo.trim().toLowerCase() : '';
  return { sort, rev: o.rev === true, hidden, doneDays, showEmpty: o.showEmpty === true, showInteractive: o.showInteractive === true, hiddenLabels, labelSolo };
}

// Nothing stored, no storage or a bad value: the defaults.
export function readTableOpts(store: Store | null | undefined): TableOpts {
  try {
    const v = store ? store.getItem(TABLE_KEY) : null;
    return cleanOpts(v ? JSON.parse(v) : null);
  } catch {
    return cleanOpts(null);
  }
}

export function writeTableOpts(store: Store | null | undefined, o: TableOpts): void {
  try {
    if (store) store.setItem(TABLE_KEY, JSON.stringify(cleanOpts(o)));
  } catch { /* private mode: the state lasts until the reload */ }
}

// A click on a column label: hide its rows, or show them again.
export function toggleHidden(o: TableOpts, column: string): TableOpts {
  const k = column.toLowerCase();
  const hidden = o.hidden.includes(k) ? o.hidden.filter((x) => x !== k) : [...o.hidden, k];
  return { ...o, hidden };
}

// A Ctrl-click or Cmd-click on a column label (#666): add that column to the solo, or take it out
// when it is soloed already (#882). The table shows the union of the soloed columns. The result
// is the new list ([] ends the solo); the old list is not changed. The page text says "focus".
export function clickSolo(solo: readonly string[], column: string): string[] {
  const k = column.toLowerCase();
  const rest = solo.filter((c) => c.toLowerCase() !== k);
  return rest.length < solo.length ? rest : [...solo, column];
}

// ---- the label filter (tangentswarm #719) --------------------------------------------------
// Pills above Ticket, one per label of the rows of the shown boards. The state is in TableOpts,
// so a reload keeps it.
//   A click on a pill hides the rows that have its label, or shows them again. While a label is
//   soloed, a click on any pill ends the solo (the pills then show the stored hidden labels again).
//   A Ctrl-click or Cmd-click (a long press on a phone) solos the label: only the rows with it
//   show. A Ctrl-click on the soloed label ends the solo; on another label it moves the solo there.
// A row with no label is filtered out only by a solo, so with all labels on it always shows.
// A row with a hidden label is filtered out, also when it has other labels that are on.
export function clickLabel(o: TableOpts, label: string): TableOpts {
  if (o.labelSolo) return { ...o, labelSolo: '' };
  const k = label.toLowerCase();
  const hiddenLabels = o.hiddenLabels.includes(k) ? o.hiddenLabels.filter((x) => x !== k) : [...o.hiddenLabels, k];
  return { ...o, hiddenLabels };
}
export function soloLabel(o: TableOpts, label: string): TableOpts {
  const k = label.toLowerCase();
  return { ...o, labelSolo: o.labelSolo === k ? '' : k };
}
// Whether the label filter hides a row. hidden: the lower-case hidden labels; solo: lower case.
export function labelOut(r: { labels: string[] }, hidden: ReadonlySet<string>, solo: string): boolean {
  const ls = r.labels.map((l) => String(l).toLowerCase());
  return solo ? !ls.includes(solo) : ls.some((l) => hidden.has(l));
}

// A click on a sortable head (ID, hourglass, stopwatch, worker): sort by it, or reverse the order when it is the sort already.
export function clickSort(o: TableOpts, sort: SortKey): TableOpts {
  return o.sort === sort ? { ...o, rev: !o.rev } : { ...o, sort, rev: false };
}

const CANCELED = new Set(['canceled', 'cancelled']);

const DONE = new Set(['done', ...CANCELED]);

type LinkedPr = { ref?: string; title?: string; url?: string; draft?: boolean };
type TCard = Card & {
  kind?: string; repo?: string; number?: number | null; title?: string; url?: string;
  state?: string; draft?: boolean; labels?: string[]; closes?: string[]; id?: string;
  created?: string; updated?: string; moved?: string; closed?: string; closedBy?: LinkedPr[];
};

const colOf = (c: TCard): string => columnOfStatus(c.status);   // Inbox for no status (#671)
const ms = (s: unknown): number => {
  const t = Date.parse(String(s || ''));
  return Number.isFinite(t) ? t : 0;
};
// An open card: not in a Done or Canceled column, and not closed or merged.
export const isOpenCard = (c: TCard): boolean =>
  !DONE.has(colOf(c).toLowerCase()) && (!c.state || c.state === 'OPEN');
// What the table does with a card: 'open', 'done' (closed or merged within the window: the Done
// column) or null (left out: canceled, a PR closed without a merge, or done before the window).
// The time of a done card is its close or merge time, else the last move of its card.
export function cardState(c: TCard, doneDays: number, now: number): 'open' | 'done' | null {
  if (CANCELED.has(colOf(c).toLowerCase())) return null;
  if (isOpenCard(c)) return 'open';
  if (c.kind === 'pr' && c.state === 'CLOSED') return null;
  const t = ms(c.closed) || ms(c.moved);
  return t && now - t <= doneDays * DAY_MS ? 'done' : null;
}
// Why the normal view leaves out a card that cardState drops (the search shows it dimmed, #634).
const goneWhy = (c: TCard): string =>
  CANCELED.has(colOf(c).toLowerCase()) ? 'canceled'
    : c.kind === 'pr' && c.state === 'CLOSED' ? 'closed without a merge'
      : 'closed before the Done window';
const refOf = (repo: string | undefined, n: number | null | undefined): string =>
  (repo && n ? `${repo}#${n}`.toLowerCase() : '');
const kindOf = (c: TCard): 'issue' | 'pr' | 'note' => (c.kind === 'pr' ? 'pr' : c.kind === 'issue' ? 'issue' : 'note');
// A done card shows in the Done column of its board, also when its card was not moved there.
const doneColOf = (b: Board): string => (b.columns || []).find((x) => x.toLowerCase() === 'done') || 'Done';
const markOf = (b: Board, c: TCard, column: string): Mark => {
  const icon = kindOf(c) === 'issue' ? cardIcon(b, c.labels) : null;
  return {
    kind: kindOf(c), column, repo: c.repo || '', number: c.number ?? null,
    title: c.title || '', draft: !!c.draft, url: typeof c.url === 'string' ? c.url : '', tag: idPrefix(boardTag(b), c.repo),
    ...(icon ? { icon } : {}),
  };
};

function rowOf(b: Board, c: TCard, i: number, done: boolean): Row {
  const ref = refOf(c.repo, c.number);
  const column = done && colOf(c).toLowerCase() !== 'done' ? doneColOf(b) : colOf(c);
  const moved = ms(c.moved);
  return {
    key: `${boardKeyOf(b)}:${ref || c.id || `item-${i}`}`,
    board: boardTag(b),
    boardColumns: (b.columns || []).slice(),
    ticketColumns: (b.ticket_columns || []).slice(),
    kind: kindOf(c),
    repo: c.repo || '',
    number: c.number ?? null,
    title: c.title || '',
    url: typeof c.url === 'string' ? c.url : '',
    labels: Array.isArray(c.labels) ? c.labels.slice() : [],
    column,
    marks: [markOf(b, c, column)],
    items: c.id ? [String(c.id)] : [],
    prs: 0,
    done,
    created: ms(c.created) || ms(c.updated),
    moved,
    recent: Math.max(moved, ms(c.updated)),
  };
}

// The rows of every loaded board. A PR finds its issues on any loaded board, so a pick of one
// board still shows a PR that lives on another board. "shown" names the boards on screen: a PR
// links only to an issue row of a shown board, so a PR whose issues are all on hidden boards
// keeps its own row (#630, Codex) and is not lost in a row that the pick drops.
// A PR links to an issue by the PR's closing references ("closes") and by the issue's own list
// of the open PRs that close it ("closedBy", #631): either side alone is enough. A PR of that
// list that is on no loaded board is a mark in the issue's own column (offboard).
// wide (the search, #634): also every card that the normal view leaves out (canceled, closed
// before the Done window, closed without a merge). Its row has "gone": the reason. Such a PR
// never joins an issue row: it has its own row, so the search finds it by its own number and
// title also when its issue is a row of the normal view (#636, Codex).
export function tableRows(boards: Board[], shown: (boardKey: string) => boolean = () => true,
  doneDays: number = DEFAULT_OPTS.doneDays, now: number = Date.now(), wide = false): Row[] {
  const rows: Row[] = [];
  const byIssue = new Map<string, Row[]>();
  const byPr = new Map<string, Row[]>();         // PR ref -> the issue rows whose closedBy has it
  const prInfo = new Map<string, LinkedPr>();    // PR ref -> its title and draft flag
  const onBoards = new Set<string>();            // the refs of every PR card on a loaded board
  const anyClosedBy = new Set<string>();         // PR refs in the closedBy of any issue card, shown or not
  const prs: { b: Board; c: TCard; i: number; done: boolean; gone: string }[] = [];
  const add = (m: Map<string, Row[]>, k: string, r: Row) => {
    const l = m.get(k) || m.set(k, []).get(k)!;
    if (!l.includes(r)) l.push(r);
  };
  for (const b of boards) {
    (b.cards || []).forEach((raw, i) => {
      const c = raw as TCard;
      if (c.kind === 'pr') { const k = refOf(c.repo, c.number); if (k) onBoards.add(k); }
      if (c.kind === 'issue' && Array.isArray(c.closedBy)) {
        for (const p of c.closedBy) if (p && typeof p.ref === 'string') anyClosedBy.add(p.ref.toLowerCase());
      }
      const st = cardState(c, doneDays, now) || (wide ? goneWhy(c) : null);
      if (!st) return;
      if (c.kind === 'pr') { prs.push({ b, c, i, done: st === 'done', gone: st === 'open' || st === 'done' ? '' : st }); return; }
      const r = rowOf(b, c, i, st === 'done');
      if (st !== 'open' && st !== 'done') r.gone = st;
      rows.push(r);
      const ref = refOf(c.repo, c.number);
      if (c.kind !== 'issue' || !ref || !shown(r.board.key)) return;
      add(byIssue, ref, r);
      for (const p of Array.isArray(c.closedBy) ? c.closedBy : []) {
        if (!p || typeof p.ref !== 'string' || !/^[^#\s]+\/[^#\s]+#\d+$/.test(p.ref)) continue;
        const k = p.ref.toLowerCase();
        add(byPr, k, r);
        if (!prInfo.has(k)) prInfo.set(k, p);
      }
    });
  }
  const linked = new Map<Row, Set<string>>();   // the PRs counted on each row
  const link = (r: Row, m: Mark, pr: string) => {
    const seen = linked.get(r) || linked.set(r, new Set()).get(r)!;
    // The same PR on two boards: one count, and one mark for each column it is in.
    if (!r.marks.some((x) => x.kind === 'pr' && refOf(x.repo, x.number) === refOf(m.repo, m.number) && x.column === m.column)) r.marks.push(m);
    seen.add(pr);
    r.prs = seen.size;
  };
  for (const { b, c, i, done, gone } of prs) {
    const pr = refOf(c.repo, c.number);
    const targets = new Set<Row>();
    for (const k of c.closes || []) for (const r of byIssue.get(String(k).toLowerCase()) || []) targets.add(r);
    for (const r of (pr && byPr.get(pr)) || []) targets.add(r);
    if (gone || !targets.size) {
      const own = rowOf(b, c, i, done);
      if (gone) own.gone = gone;
      own.prs = 1;
      // "no linked issue" only when the PR closes none; else its issues are not shown here. A
      // search row of a left-out PR (gone) has no such label: its dim tooltip says why it shows.
      if (!gone) own.noIssue = (Array.isArray(c.closes) && c.closes.length) || (pr && anyClosedBy.has(pr)) ? 'hidden' : 'none';
      rows.push(own);
      continue;
    }
    const m = markOf(b, c, done && colOf(c).toLowerCase() !== 'done' ? doneColOf(b) : colOf(c));
    const moved = ms(c.moved);
    for (const r of targets) {
      link(r, m, pr || String(c.id || ''));
      if (Array.isArray(c.labels)) r.labels = mergeLabels(r.labels, c.labels);   // the PR has no row of its own (#871)
      if (c.id && !r.items.includes(String(c.id))) r.items.push(String(c.id));
      r.moved = Math.max(r.moved, moved);
      r.recent = Math.max(r.recent, moved, ms(c.updated));
    }
  }
  // The open PRs that close an issue but are on no loaded board: a hollow mark in its column.
  for (const [pr, targets] of byPr) {
    if (onBoards.has(pr)) continue;
    const at = pr.lastIndexOf('#');
    const info = prInfo.get(pr) || {};
    const ref = String(info.ref || pr);
    for (const r of targets) {
      link(r, { kind: 'pr', column: r.column, repo: ref.slice(0, at), number: Number(ref.slice(at + 1)) || null,
        title: info.title || '', draft: !!info.draft, url: typeof info.url === 'string' ? info.url : '', tag: '', offboard: true }, pr);
    }
  }
  return rows;
}
// The order of the rows (#631). Each sort has its own direction; rev turns it around.
//   created:  the newest created first: a fixed order, so a row does not jump on an update
//   furthest: the rightmost mark first, then the most recently moved
//   recent:   the most recently moved or updated first
//   id:       the natural order of the ID (#638): by ID prefix, then by number as a number, so
//             imp-2 comes before imp-10. Never a plain string sort. A row with no number is last.
//   worker:   by the state of the worker icon (#717), in the order of the Windows view: working
//             first (WORKER_ORDER). Same state: by ID.
//   age:      by the last real touch (#717): the shortest time first. Same time: by ID.
// For worker and age, rev turns only the main order around: the rows with no state (done, or no
// known touch) stay last, and the ID order of a tie stays the same.
const byNumber = (a: Row, b: Row): number =>
  ((b.number ?? -1) - (a.number ?? -1)) || a.repo.localeCompare(b.repo) || a.key.localeCompare(b.key);
const natural = (x: string, y: string): number => x.localeCompare(y, 'en', { numeric: true, sensitivity: 'base' }) || (x < y ? -1 : x > y ? 1 : 0);
export const byId = (a: Row, b: Row): number =>
  (Number(a.kind === 'session') - Number(b.kind === 'session'))   // no ID: after the tickets (#919)
  || natural(idPrefix(a.board, a.repo), idPrefix(b.board, b.repo))
  || ((a.number ?? Infinity) - (b.number ?? Infinity) || 0)
  || a.repo.localeCompare(b.repo) || a.key.localeCompare(b.key);
// The ID of a row (#638): its ID prefix and its number, for example meth-634. The prefix is the
// repo's own prefix when the config gives one (#770: mb-5 for tangentcode/minbot), else the
// short tag of its board.
// A session row has no ticket, so it has no ID: a dash, like the other empty cells (#919).
export const rowId = (r: { board: Tag; repo?: string; number: number | null; kind?: Row['kind'] }): string =>
  (r.kind === 'session' ? '-' : `${idPrefix(r.board, r.repo)}-${r.number ?? 'draft'}`);
export const WORKER_ORDER = ['working', 'limit', 'idle', 'user', 'blocked', 'input', 'user-off', 'parked', 'dead', 'none', 'unknown'];
// The rank of a row's worker icon state; a row with no icon (done, or gone) is after all of them.
export function workerRank(r: Row, workers: Index | null | undefined): number {
  if (r.done || r.gone) return Infinity;
  const i = WORKER_ORDER.indexOf(rowIconState(r, workers).cls);
  return i < 0 ? WORKER_ORDER.length : i;
}
export type SortData = { workers?: Index | null; touched?: Touched | null };
export function sortRows(rows: Row[], columns: string[], sort: SortKey, rev = false, data: SortData = {}): Row[] {
  if (sort === 'worker' || sort === 'age') {
    // The key of each row once, then a sort with the rows of no key last in both directions.
    const key = new Map<Row, number>(rows.map((r) => [r, sort === 'worker'
      ? workerRank(r, data.workers)
      : (r.done || r.gone ? 0 : lastTouch(r, data.touched))]));
    const none = (r: Row): boolean => (sort === 'worker' ? key.get(r) === Infinity : !key.get(r));
    return rows.slice().sort((a, b) => {
      const na = none(a), nb = none(b);
      if (na || nb) return (Number(na) - Number(nb)) || (Number(!!a.done) - Number(!!b.done)) || byId(a, b);
      const d = sort === 'worker' ? key.get(a)! - key.get(b)! : key.get(b)! - key.get(a)!;
      return (rev ? -d : d) || byId(a, b);
    });
  }
  const at = new Map(columns.map((c, i) => [c, i]));
  const far = (r: Row): number => Math.max(-1, ...r.marks.map((m) => at.get(m.column) ?? -1));
  const cmp: Record<SortKey, (a: Row, b: Row) => number> = {
    created: (a, b) => (b.created - a.created) || byNumber(a, b),
    furthest: (a, b) => (far(b) - far(a)) || (b.moved - a.moved) || (b.created - a.created) || byNumber(a, b),
    recent: (a, b) => (b.recent - a.recent) || byNumber(a, b),
    id: byId,
    worker: byId,   // handled above
    age: byId,
  };
  const f = cmp[sort] || cmp.created;
  return rows.slice().sort((a, b) => (rev ? -f(a, b) : f(a, b)));
}

// Whether new worker or touch data changes the order of a table that sorts by them (#717): then
// main.ts draws the table again. Other sorts never change with them.
export function sortStale(t: Table, data: SortData): boolean {
  if (t.sort !== 'worker' && t.sort !== 'age') return false;
  return t.groups.some((g) => sortRows(g.rows, t.columns, t.sort, t.rev, data).some((r, i) => r !== g.rows[i]));
}

// ---- interactive sessions (tangentswarm #895) ------------------------------------------------
// The outer join of the ticket rows with the interactive windows of the Windows view. A window
// whose ticket row shows it (it is the best worker of the row) has no row of its own: the icon
// of that row is blue. Each other interactive window has a row with no mark, so it also shows
// when its ticket is done, or has a worker of the swarm. The rows show only with "Show interactive
// windows" on (#919). Their age is the start of their Claude, else (no agent runs) their last activity.
const SESSION_TAG: Tag = { key: 'interactive', label: 'tmux', name: 'Interactive sessions' };
export function sessionRows(tickets: Row[], workers: Index | null | undefined): Row[] {
  const joined = new Set<string>();
  for (const r of tickets) {
    if (r.done || r.gone) continue;   // it has no icon
    const w = bestWorker(workers, rowRefs(r));
    if (w && w.kind !== 'parked' && isInteractive(w)) joined.add(windowKey(w.pane));
  }
  const out: Row[] = [];
  for (const [ref, w] of workers || []) {
    if (!ref.startsWith(WINDOW_PREFIX) || joined.has(ref) || w.kind === 'parked') continue;
    const at = (w.about?.at || 0) * 1000;
    const started = (w.about?.started || 0) * 1000;
    out.push({
      key: ref, board: SESSION_TAG, boardColumns: [], ticketColumns: [], kind: 'session',
      repo: w.about?.repo || '', number: null, title: w.window, url: '', labels: [], column: '', marks: [],
      items: [], prs: 0, done: false, created: started || at, moved: at, recent: at,
      session: { ref, branch: w.about?.branch || '', started },
    });
  }
  return out;
}
const sessionSig = (rows: Row[]): string => JSON.stringify(rows.map((r) => [r.key, r.title, r.repo, r.session?.branch]));
// Whether a new windows snapshot adds, drops or changes a session row, or its activity times
// change the order of the table: then main.ts draws the table again. The state of a session is
// not a part: paintIcons paints it in place, and sortStale checks the worker sort.
export function sessionsStale(t: Table, workers: Index | null | undefined, touched?: Touched | null): boolean {
  if (!t.showInteractive) return false;
  const rows = sessionRows(t.ticketRows, workers);
  if (sessionSig(rows) !== t.sessions) return true;
  if (!rows.length || t.sort === 'id' || t.sort === 'worker') return false;   // the other sorts are by a time
  const fresh = new Map(rows.map((r) => [r.key, r]));
  return t.groups.some((g) => sortRows(g.rows.map((r) => fresh.get(r.key) || r), t.columns, t.sort, t.rev, { touched })
    .some((r, i) => r.key !== g.rows[i].key));
}
// Put the times of a new snapshot on the session rows of a drawn table (#919), so its age cells
// stay true when no new draw is needed. Returns whether a time changed.
export function refreshSessions(t: Table, workers: Index | null | undefined): boolean {
  if (!t.showInteractive) return false;
  const fresh = new Map(sessionRows(t.ticketRows, workers).map((r) => [r.key, r]));
  let changed = false;
  for (const g of t.groups) for (const r of g.rows) {
    const f = r.session && fresh.get(r.key);
    if (!f || (f.recent === r.recent && f.created === r.created && f.session?.started === r.session?.started)) continue;
    Object.assign(r, { created: f.created, moved: f.moved, recent: f.recent, session: f.session });
    changed = true;
  }
  return changed;
}

// ---- search (tangentswarm #634) ------------------------------------------------------------
// The text that the search box matches: the ID (ID prefix and number, as "imp-2" or "mb-5"), the
// number ("#2", "repo#2", "owner/repo#2"), the title and the labels, and the number and title
// of each linked PR. Lower case.
const refTexts = (label: string, repo: string, n: number | null): string[] =>
  (n ? [`${label}-${n}`, `#${n}`, `${repo.split('/').pop() || ''}#${n}`, `${repo}#${n}`] : []);
export function searchText(r: Row): string {
  const parts = [...refTexts(idPrefix(r.board, r.repo), r.repo, r.number), r.title, ...r.labels];
  if (r.session) parts.push(r.board.label, r.repo, r.session.branch);
  for (const m of r.marks) if (m.kind === 'pr') parts.push(...refTexts(idPrefix(r.board, m.repo), m.repo, m.number), m.title);
  return parts.join('\n').toLowerCase();
}
// Every word of the query must be in the text of the row. An empty query matches every row.
export function matchRow(r: Row, query: string): boolean {
  const text = searchText(r);
  return query.toLowerCase().split(/\s+/).filter(Boolean).every((w) => text.includes(w));
}

const isTicket = (r: Row): boolean => r.kind !== 'pr' && r.kind !== 'session';

// The table for a pick: "all", one board key, or a list of board keys (#637). The columns are the shared columns of all loaded
// boards (board-lanes.ts) without Canceled, and with Done last (it holds only the items closed
// or merged in the Done window). They do not depend on the pick, so a change of the board moves
// nothing (#1070). "only": a column that a shown board lacks. With opts.showEmpty off (the
// default, #665) a column with no item on any loaded board is left out, but the columns of a
// board with no row always stay, so an empty board has its full head.
// A row whose marks are all in hidden columns is left out (#631). Swimlanes on: one group per
// board when all or more than one board is picked, and for a board not picked that has a
// search row. The rows are sorted by opts.sort in each group.
// A search (opts.query, #634) keeps only the matching rows. It also finds the rows that the
// filters hide: rows only in hidden columns, rows of the boards not picked, and canceled or
// closed cards (all Done items, at any age). Those show dimmed ("dim" says why). With no
// query the table is the same as with no search.
// A solo (opts.solo, #666) keeps only the rows with a mark in a soloed column: the union when
// more than one is soloed (#882). Like the search, it also finds the rows of those columns that
// the filters hide (the Done window, the hidden columns, the board pick), and shows them dimmed.
// A search and a solo together keep only the rows that match both.
export function buildTable(boards: Board[], pick: string | string[], lanes: boolean, opts: Partial<TableOpts> = {}): Table {
  const o = { ...DEFAULT_OPTS, ...opts };
  const all = pick === 'all';
  const picked = new Set(Array.isArray(pick) ? pick : [pick]);
  const onScreen = (k: string): boolean => all || picked.has(k);
  const shownBoards = boards.filter((b) => onScreen(boardKeyOf(b)));
  const now = o.now ?? Date.now();
  const rows = tableRows(boards, onScreen, o.doneDays, now).filter((r) => onScreen(r.board.key));
  // The interactive windows (#895) join with the rows of all boards, so a window whose ticket is
  // on a board not picked gets no row. The session rows are on no board: they show for each pick.
  const ticketRows = all ? rows.slice() : tableRows(boards, () => true, o.doneDays, now);
  const sessions = o.showInteractive ? sessionRows(ticketRows, o.workers) : [];
  rows.push(...sessions);
  const query = (o.query || '').trim();
  // Lower-case name -> the name as given, so a column counts once in any case.
  const soloed = new Map((o.solo || []).map((c) => c.trim()).filter(Boolean).map((c) => [c.toLowerCase(), c]));
  const inSolo = (r: Row): boolean => !soloed.size || r.marks.some((m) => soloed.has(m.column.toLowerCase()));
  const want = (r: Row): boolean => inSolo(r) && (!query || matchRow(r, query));
  const filtering = !!(query || soloed.size);
  const hiddenSet = new Set(o.hidden.map((x) => x.toLowerCase()));
  // The search finds the rows that the filters hide: the rows of all boards and all cards
  // (wide), minus the rows of the normal view. A row of the normal view keeps its own form.
  const extra: Row[] = [];
  if (filtering) {
    const have = new Set(rows.map((r) => r.key));
    for (const r of tableRows(boards, () => true, o.doneDays, now, true)) {
      if (have.has(r.key) || !want(r)) continue;
      have.add(r.key);
      r.dim = r.gone || (!onScreen(r.board.key) ? `on board ${r.board.label}, which is not picked` : 'filtered out');
      extra.push(r);
    }
  }
  // The columns: of the shown rows, the search's extra rows included.
  const all2 = rows.concat(extra);
  const used = new Set<string>();
  for (const b of boards) for (const c of b.columns || []) used.add(columnOfStatus(c));
  const all3 = all2.concat(ticketRows);   // the rows of the boards not picked too (#1070)
  for (const r of all3) for (const m of r.marks) used.add(m.column);
  const isDone = (c: string): boolean => c.toLowerCase() === 'done';
  // Done goes last before the order is made, so a column that only a card has (sharedColumns puts
  // it after Done) also gets its place (#892).
  const cols = sharedColumns(boards).filter((c) => !CANCELED.has(c.toLowerCase()));
  const shared = columnOrder([...cols.filter((c) => !isDone(c)), ...cols.filter(isDone)]).filter((c) => used.has(c));
  const columns = shared.filter((c) => !isDone(c));
  // A mark in a column that no board lists (a card status the server did not add) still shows.
  for (const r of all3) for (const m of r.marks) if (!columns.includes(m.column) && !isDone(m.column)) columns.push(m.column);
  for (const c of shared) if (isDone(c)) columns.push(c);
  for (const r of all3) for (const m of r.marks) if (!columns.includes(m.column)) columns.push(m.column);
  // Show empty columns off (#665): a column with no mark on any row of any board is left out,
  // unless a board with no row at all has it (#1070). The pick does not count. The rows of a
  // hidden (struck-out) column and the search's extra rows count, so their marks still show.
  // A soloed column (#666) always stays, so a Ctrl-click on its head can take it out of the solo.
  if (!o.showEmpty) {
    const marked = new Set<string>();
    for (const r of all3) for (const m of r.marks) marked.add(m.column);
    const filled = new Set(ticketRows.map((r) => r.board.key));
    for (const b of boards) if (!filled.has(boardKeyOf(b))) for (const c of b.columns || []) marked.add(columnOfStatus(c));
    const keep = (c: string): boolean => marked.has(c) || soloed.has(c.toLowerCase());
    for (let i = columns.length - 1; i >= 0; i--) if (!keep(columns[i])) columns.splice(i, 1);
  }
  const only = columns.filter((c) => shownBoards.some((b) => !(b.columns || []).includes(c)));
  const hidden = columns.filter((c) => hiddenSet.has(c.toLowerCase()));
  const isHid = (r: Row): boolean => r.marks.length > 0 && r.marks.every((m) => hiddenSet.has(m.column.toLowerCase()));
  // The label filter (#719): hidden labels, or a soloed label.
  const hidLabels = new Set(o.hiddenLabels.map((x) => x.toLowerCase()));
  const labelSoloK = (o.labelSolo || '').trim().toLowerCase();
  const isLabelOut = (r: Row): boolean => labelOut(r, hidLabels, labelSoloK);
  const labelWhy = (r: Row): string => (labelSoloK
    ? `the label ${labelSoloK} is in focus`
    : `hidden label: ${r.labels.filter((l) => hidLabels.has(l.toLowerCase())).join(', ')}`);
  const visible = rows.filter((r) => !isHid(r) && !isLabelOut(r));
  let shown = visible;
  if (filtering) {
    shown = [];
    for (const r of rows) {
      if (!want(r)) continue;
      if (isHid(r)) r.dim = `only in hidden columns: ${[...new Set(r.marks.map((m) => m.column))].join(', ')}`;
      else if (isLabelOut(r)) r.dim = labelWhy(r);
      shown.push(r);
    }
    shown.push(...extra);
  }
  const lit = shown.filter((r) => !r.dim);
  const sorted = (rs: Row[]): Row[] => sortRows(rs, columns, o.sort, o.rev, { workers: o.workers, touched: o.touched });
  // Swimlanes with more than one board: one group per picked board, and one per board not
  // picked that has a search row (#637), so no found row is dropped.
  const groupBoards = boards.filter((b) => onScreen(boardKeyOf(b)) || shown.some((r) => r.board.key === boardKeyOf(b)));
  const groups: Group[] = lanes && (all || shownBoards.length > 1)
    ? groupBoards.map((b) => ({ tag: boardTag(b), rows: sorted(shown.filter((r) => r.board.key === boardKeyOf(b))) }))
    : [{ tag: null, rows: sorted(shown) }];
  const lane = shown.filter((r) => r.kind === 'session');
  if (groups[0]?.tag && lane.length) groups.push({ tag: SESSION_TAG, rows: sorted(lane) });
  // The count of a column label (#633): its distinct items. A PR that closes two issues is one
  // item. The rows hidden by the column count too, so a struck-out label says what it hides.
  const seen = new Map<string, Set<string>>();
  for (const r of rows) for (const m of r.marks) {
    const k = `${m.kind}:${refOf(m.repo, m.number) || r.key}`;
    (seen.get(m.column) || seen.set(m.column, new Set()).get(m.column)!).add(k);
  }
  const counts: Record<string, number> = {};
  for (const c of columns) counts[c] = seen.get(c)?.size || 0;
  // The pills (#719): each label of the rows of the shown boards, in the case it first shows in,
  // with its rows count. A hidden or soloed label stays a pill when no row has it any more, so a
  // click can still clear it.
  const pillN = new Map<string, { name: string; n: number }>();
  const pillOf = (l: string) => {
    const k = l.toLowerCase();
    return pillN.get(k) || pillN.set(k, { name: l, n: 0 }).get(k)!;
  };
  for (const r of rows) for (const l of new Set(r.labels.filter((x) => typeof x === 'string' && x))) pillOf(l).n += 1;
  for (const k of hidLabels) pillOf(k);
  if (labelSoloK) pillOf(labelSoloK);
  const labels: LabelPill[] = [...pillN.entries()]
    .map(([k, p]) => ({ name: p.name, n: p.n, solo: k === labelSoloK, off: labelSoloK ? k !== labelSoloK : hidLabels.has(k) }))
    .sort((a, b) => natural(a.name, b.name));
  // The soloed columns in table order, then the ones that no board has any more.
  const soloCols = columns.filter((c) => soloed.has(c.toLowerCase()));
  const drawn = new Set(soloCols.map((c) => c.toLowerCase()));
  for (const [k, c] of soloed) if (!drawn.has(k)) soloCols.push(c);
  const prKeys = new Set<string>();
  for (const r of lit) for (const m of r.marks) if (m.kind === 'pr') prKeys.add(refOf(m.repo, m.number) || `${r.key}:pr`);
  return {
    columns, only, groups,
    issues: lit.filter((r) => isTicket(r) && !r.done).length,
    prs: prKeys.size,
    done: lit.filter((r) => r.done).length,
    hidden,
    hiddenRows: rows.filter(isHid).length,
    shown: lit.filter(isTicket).length,
    counts,
    sort: o.sort,
    rev: o.rev,
    doneDays: o.doneDays,
    query,
    matches: query ? shown.length : 0,
    dimmed: shown.length - lit.length,
    solo: soloCols,
    soloRows: soloed.size ? shown.length : 0,
    labels,
    labelSolo: labelSoloK ? (labels.find((p) => p.solo)?.name || labelSoloK) : '',
    labelRows: rows.filter((r) => !isHid(r) && isLabelOut(r)).length,
    ticketRows,
    sessions: sessionSig(sessions),
    showInteractive: o.showInteractive,
  };
}

// ---- HTML ----------------------------------------------------------------------------------
function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}
const safeUrl = (u: string): string => (/^https:\/\/github\.com\//.test(u) ? u : '');
const shortRef = (m: { repo: string; number: number | null }): string =>
  (m.number ? `${m.repo.split('/').pop() || ''}#${m.number}` : 'draft');

export function markTip(m: Mark): string {
  const what = m.kind === 'pr' ? 'PR' : m.kind === 'issue' ? 'issue' : 'note';
  const where = m.offboard ? 'on no loaded board' : m.column;
  return `${what} ${shortRef(m)} - ${where}${m.kind === 'pr' && m.draft ? ' (draft)' : ''}${m.title ? `: ${m.title}` : ''}`;
}

// The move cue of a mark (#642, move-cue.ts): a mark that just moved or is new flashes.
export type MarkCue = (m: Mark) => { tip: string } | null;

// The color of a mark (#782): one scheme for issues and PRs, by the mark's column (status-tone.ts).
export type MarkTone = Tone;
export function markTone(m: Pick<Mark, 'column' | 'offboard'>): MarkTone {
  // A PR on no loaded board is drawn in its issue's column: that column is not its state.
  if (m.offboard) return '';
  return statusTone(m.column);
}

// why: the row's answer of /status/api/why (#788), when it is loaded: a mark in Needs Input or
// Blocked adds a one-line preview of the question or the blockers to its tooltip.
function markHtml(m: Mark, cue?: MarkCue, why?: WhyState): string {
  const cls = m.kind === 'pr' ? `pr${m.draft ? ' draft' : ''}${m.offboard ? ' offboard' : ''}` : `issue${m.icon ? ` ${m.icon}` : ''}`;
  const c = cue && !m.offboard ? cue(m) : null;
  const tone = markTone(m);
  const more = !m.offboard ? whyTip(why, m.column) : '';
  return `<span class="sq ${cls}${c ? ' moved' : ''}"${tone ? ` data-tone="${tone}"` : ''} title="${esc(markTip(m) + (c ? ` (${c.tip})` : '') + (more ? ` - ${more}` : ''))}">${m.icon ? iconSvg(m.icon) : ''}</span>`;
}

// ---- why a card waits (#788) ----------------------------------------------------------------
// A row whose card, or one of its PRs, is in Needs Input or Blocked gets the question it waits
// on or what blocks it, from /status/api/why (web/server/why_card.py): in its popover, and as a
// short preview in the tooltip of its marks once the answer is loaded. Other rows: no change.
export type WhyBlocker = { ref: string; title?: string; url?: string };
export type WhyQuestion = { text: string; at: number; on: string; url: string; answered: boolean; blocker: boolean };
export type Why = {
  question: WhyQuestion | null;
  blocked: { by: WhyBlocker[]; source: string; reason: string; at: number; url: string };
  errors?: string[];
};
export type WhyState = 'loading' | { error: string } | Why;
export const isBlockedColumn = (column: string | undefined): boolean => (column || '').trim().toLowerCase() === 'blocked';
// A mark that waits: on a loaded board (an offboard PR is drawn in its issue's column, which is
// not its own), in Needs Input or Blocked.
const waits = (m: Mark): boolean => !m.offboard && (isNeedsInput(m.column) || isBlockedColumn(m.column));
export function rowWaits(r: Row): { input: boolean; blocked: boolean } {
  const live = r.done || r.gone ? [] : r.marks.filter(waits);
  return { input: live.some((m) => isNeedsInput(m.column)), blocked: live.some((m) => isBlockedColumn(m.column)) };
}
// The refs to read for a row that waits (the server's key, lower case and sorted): the cards in
// Needs Input or Blocked, and the row's own issue (a PR's question is also posted there, and a
// PR is blocked by its issue's blockers). [] for a row that does not wait. At most 10.
export const WHY_MAX_REFS = 10;
export function whyRefs(r: Row): string[] {
  const w = rowWaits(r);
  if (!w.input && !w.blocked) return [];
  const out: string[] = [];
  const add = (repo: string, n: number | null) => {
    const k = n ? `${repo}#${n}`.toLowerCase() : '';
    if (k && repo && !out.includes(k)) out.push(k);
  };
  for (const m of r.marks) if (waits(m)) add(m.repo, m.number);
  add(r.repo, r.number);
  return out.sort().slice(0, WHY_MAX_REFS);
}
export const whyKey = (r: Row): string => whyRefs(r).join(',');
// A loaded answer, or null ('loading', an error, or nothing).
const whyOk = (st: WhyState | undefined): Why | null =>
  (st && st !== 'loading' && !('error' in st) ? st : null);
const oneLine = (s: string, max = 120): string => {
  const t = String(s || '').replace(/\s+/g, ' ').trim();
  return t.length > max ? `${t.slice(0, max - 3).trimEnd()}...` : t;
};
const refShort = (ref: string): string => {
  const [repo, n] = String(ref || '').split('#');
  return `${repo.split('/').pop() || repo}#${n || ''}`;
};
// The tooltip preview of a mark in column: '' while nothing is loaded, or for a mark that
// does not wait. Never asks the server: the hover is never held up.
export function whyTip(st: WhyState | undefined, column: string): string {
  const w = whyOk(st);
  if (!w) return '';
  const q = w.question;
  if (isNeedsInput(column)) {
    if (!q) return '';
    return `${q.blocker ? 'blocker' : 'question'}${q.answered ? ' (answered)' : ''}: ${oneLine(q.text)}`;
  }
  if (isBlockedColumn(column)) {
    if (w.blocked.by.length) return `blocked by ${w.blocked.by.map((b) => refShort(b.ref)).join(', ')}`;
    if (q && q.blocker && !q.answered) return `blocker: ${oneLine(q.text)}`;
    return 'no blocker recorded';
  }
  return '';
}
const whenHtml = (at: number, now: number): string =>
  (at > 0 ? `<span class="pwhen" title="${esc(fmtStamp(at * 1000))}">${esc(fmtAgo(now - at * 1000))}</span>` : '');
const linkHtml = (url: string | undefined, text: string): string => {
  const href = safeUrl(url || '');
  return href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>` : esc(text);
};
function questionHtml(q: WhyQuestion, head: string, now: number): string {
  const where = q.on ? ` on ${linkHtml(q.url, refShort(q.on))}` : '';
  const answered = q.answered ? ' <span class="pans">answered since</span>' : '';
  return `<div class="pwhy-h">${esc(head)} ${q.blocker ? 'reported' : 'asked'} ${whenHtml(q.at, now)}${where}${answered}</div>`
    + `<div class="pwhy-text">${esc(q.text)}</div>`;
}
// The cards of a row that are in Needs Input: only they take a reply (#832), never a Blocked one.
export const inputMarks = (r: Row): Mark[] =>
  (r.done || r.gone ? [] : r.marks.filter((m) => !m.offboard && isNeedsInput(m.column)));
// The section under the popover's list: '' for a row that does not wait. reply: the state of the
// reply box of a card (#832); with none, no box.
export function whyHtml(r: Row, st: WhyState | undefined, now: number = Date.now(), reply?: ReplyOf): string {
  const wt = rowWaits(r);
  if (!wt.input && !wt.blocked) return '';
  if (!st || st === 'loading') return '<div class="pwhy muted">Reading why it waits...</div>';
  if ('error' in st) return `<div class="pwhy"><span class="reason">Could not read why it waits: ${esc(st.error)}</span></div>`;
  const parts: string[] = [];
  const q = st.question;
  if (wt.input) {
    parts.push(q ? questionHtml(q, q.blocker ? 'Needs Input: the blocker' : 'Needs Input: the question', now)
      : '<div class="pwhy-h">Needs Input: no question found</div>');
    if (q && reply) parts.push(replyHtml(replyTarget(inputMarks(r), q, r.ticketColumns), q, reply));
  }
  if (wt.blocked) {
    const b = st.blocked;
    if (b.by.length) {
      const src = b.source === 'comment' ? ` (from the ${linkHtml(b.url, 'Blocked by comment')} ${whenHtml(b.at, now)})` : '';
      parts.push(`<div class="pwhy-h">Blocked by${src}</div><ul class="pwhy-by">${b.by.map((x) =>
        `<li>${linkHtml(x.url, refShort(x.ref))}${x.title ? ` ${esc(x.title)}` : ''}</li>`).join('')}</ul>`
        + (b.reason ? `<div class="pwhy-text">Reason: ${esc(b.reason)}</div>` : ''));
    } else if (q && q.blocker && !q.answered && !wt.input) {
      parts.push(questionHtml(q, 'Blocked: the blocker', now));
    } else {
      parts.push('<div class="pwhy-h">Blocked: no blocker recorded</div>');
    }
  }
  if (st.errors && st.errors.length) parts.push(`<div class="pwhy-err muted">Not all of it could be read: ${esc(st.errors.join('; '))}</div>`);
  return `<div class="pwhy">${parts.join('')}</div>`;
}

// The worker icon of a row (#639): the ticket and its linked PRs, and whether one of them is in
// Needs Input. A done row has none, and neither has a canceled or closed row that only the
// search shows (gone).
// The one ref of a session row is its window (#895).
export function rowRefs(r: Row): string[] {
  if (r.session) return [r.session.ref];
  const refs: string[] = [];
  const add = (k: string) => { if (k && !refs.includes(k)) refs.push(k); };
  add(workerRef(r.repo, r.number));
  for (const m of r.marks) add(workerRef(m.repo, m.number));
  return refs;
}
const rowNeedsInput = (r: Row): boolean => r.marks.some((m) => !m.offboard && isNeedsInput(m.column));
// The workflow status of a row (#917), the color of its icon: of its PRs, else of its own card.
// null: a session row has no ticket (#895). An offboard PR is drawn in its issue's column, so
// its own status is not known.
export const rowStatus = (r: Row): string | null => (r.session ? null
  : effectiveStatus(r.column, r.marks.filter((m) => m.kind === 'pr' && !m.offboard).map((m) => m.column)));
// The statuses of the open PRs of each issue ('owner/repo#n' in lower case), for the board cards
// (#917). boards: all loaded boards, as a PR can be on another board than its issue. The links
// are those of tableRows: the PR's "closes" and the issue's "closedBy".
export function prStatuses(boards: Board[]): Map<string, string[]> {
  const cards = boards.flatMap((b) => (b.cards || []) as TCard[]);
  const issuesOf = new Map<string, Set<string>>();   // PR ref -> the issues that it closes
  const add = (pr: string, issue: string) => {
    if (pr && issue) (issuesOf.get(pr) || issuesOf.set(pr, new Set()).get(pr)!).add(issue);
  };
  for (const c of cards) {
    const ref = refOf(c.repo, c.number);
    if (c.kind === 'issue') {
      for (const p of Array.isArray(c.closedBy) ? c.closedBy : []) if (p && typeof p.ref === 'string') add(p.ref.toLowerCase(), ref);
    } else if (c.kind === 'pr') {
      for (const k of c.closes || []) add(ref, String(k).toLowerCase());
    }
  }
  const out = new Map<string, string[]>();
  for (const c of cards) {
    if (c.kind !== 'pr' || !isOpenCard(c)) continue;
    for (const k of issuesOf.get(refOf(c.repo, c.number)) || []) (out.get(k) || out.set(k, []).get(k)!).push(colOf(c));
  }
  return out;
}
export function rowIcon(r: Row, workers: Index | null | undefined): string {
  if (r.done || r.gone) return '';
  const label = r.session ? `Interactive session: ${r.title}` : `Worker: ${rowId(r)} ${r.title || ''}`.trim();
  return iconHtml(rowRefs(r), label, rowNeedsInput(r), workers, rowStatus(r));
}
// The state of a row's icon, as rowIcon draws it (the worker sort, #717).
export const rowIconState = (r: Row, workers: Index | null | undefined): IconState =>
  iconState(workers, rowRefs(r), rowNeedsInput(r));

// ---- the stopwatch column (tangentswarm #664) ------------------------------------------------
// The time since the last real touch of a row: of its issue or of a linked PR. The server gives
// the touch times from the events DB (/status/api/touched, issue_events.py): noise and skipped
// events never reset them. A column move is in the events DB too (a swarm move, or the
// issues/status_changed webhook of a move by hand). The card times of the board (moved,
// updated) are not used: they are the item's updatedAt, so any field edit would reset them.
export type Touched = Record<string, number>;   // owner/repo#n (lower case) -> epoch seconds
const MIN_MS = 60000;
const HOUR_MS = 3600000;

// The keys of a row in the touch times and the event history: the refs of its issue and linked
// PRs (owner/repo#n), and item:<id> for the board item of each of their cards. A Status move by
// hand comes as a projects_v2_item webhook with no repo and no number: only the item id (#664).
export function rowKeys(r: Row): string[] {
  if (r.session) return [];   // no ticket, so no events
  const keys = rowRefs(r);
  for (const id of r.items || []) if (id && !keys.includes(`item:${id}`)) keys.push(`item:${id}`);
  return keys;
}

// The last touch of a row in ms (0: not known): the newest touch of its keys. A session row has
// no keys: its last activity (#919).
export function lastTouch(r: Row, touched: Touched | null | undefined): number {
  if (r.session) return r.recent;
  let t = 0;
  for (const k of rowKeys(r)) {
    const s = touched && Object.hasOwn(touched, k) ? Number(touched[k]) : 0;
    if (Number.isFinite(s) && s * 1000 > t) t = s * 1000;
  }
  return t;
}

// A short age, at most 3 characters: <1m, 12m, 5h, 3d, 98d, then old from 99 days (#932). A time
// in the future is <1m. It is only a label: a sort uses the real time (sortRows), never this text.
const OLD_DAYS = 99;
export function fmtAge(ms: number): string {
  return ms >= OLD_DAYS * DAY_MS ? 'old' : exactAge(ms);
}
// The age in words for a tooltip or a line of text: the real number of days, also for an old one.
export const fmtAgo = (ms: number): string => `${exactAge(ms)} ago`;
function exactAge(ms: number): string {
  if (!(ms >= MIN_MS)) return '<1m';
  if (ms < HOUR_MS) return `${Math.floor(ms / MIN_MS)}m`;
  if (ms < DAY_MS) return `${Math.floor(ms / HOUR_MS)}h`;
  return `${Math.floor(ms / DAY_MS)}d`;
}

// The flow heat of an age: the steps of the spectrum from fresh to stuck.
//   fresh  <= 5m    green
//   warm   <= 30m   yellow
//   slow   <  2h    orange
//   stuck  >= 2h    red
export type Heat = 'fresh' | 'warm' | 'slow' | 'stuck';
export const HEAT = { fresh: 5 * MIN_MS, warm: 30 * MIN_MS, stuck: 2 * HOUR_MS };
export function heatOf(ms: number): Heat {
  if (ms <= HEAT.fresh) return 'fresh';
  if (ms <= HEAT.warm) return 'warm';
  if (ms < HEAT.stuck) return 'slow';
  return 'stuck';
}

// The stopwatch cell of a row: a check mark for a done row, '-' when no touch is known, else
// the age in its heat color. A click opens the event history of the row (main.ts, .age).
export function ageCell(r: Row, touched: Touched | null | undefined, now: number): string {
  if (r.done) return '<span class="age age-done" title="done">\u2713</span>';
  const t = lastTouch(r, touched);
  if (r.session) {   // no ticket, so no events to open
    if (!t) return '<span class="age age-none" title="last activity not known">-</span>';
    const idle = Math.max(0, now - t);
    return `<span class="age age-${heatOf(idle)}" title="${esc(`last activity ${fmtAgo(idle)} (${fmtStamp(t)})`)}">${fmtAge(idle)}</span>`;
  }
  if (!t) return `<span class="age age-none clickable" title="${esc(touched ? 'no real touch in the events of the last 14 days: click for its events' : 'loading the touch times')}">-</span>`;
  const age = Math.max(0, now - t);
  const tip = `last real touch ${fmtAgo(age)} (${fmtStamp(t)}): click for its events`;
  return `<span class="age age-${heatOf(age)} clickable" title="${esc(tip)}">${fmtAge(age)}</span>`;
}

// ---- the hourglass column (tangentswarm #812) -----------------------------------------------
// The age of the ticket: the time since its creation (r.created), left of the stopwatch. It has
// the heat colors of the stopwatch: a check mark for a done row, '-' when the creation is not known.
export function createdCell(r: Row, now: number): string {
  if (r.done) return '<span class="cage age-done" title="done">\u2713</span>';
  const c = Number(r.session ? r.session.started : r.created);
  if (!(Number.isFinite(c) && c > 0)) return `<span class="cage age-none" title="${r.session ? 'start' : 'creation'} time not known">-</span>`;
  const age = Math.max(0, now - c);
  const tip = `${r.session ? 'agent started' : 'created'} ${fmtAgo(age)} (${fmtStamp(c)})`;
  return `<span class="cage age-${heatOf(age)}" title="${esc(tip)}">${esc(fmtAge(age))}</span>`;
}

export const CREATED_TIP = 'time since the ticket was created (green: fresh, yellow, orange, red: 2h or more; a check mark: done).';

// ---- the event history popup (tangentswarm #664) -------------------------------------------
// One event of /status/api/issue-events (issue_events.py history).
export type HistEvent = {
  t?: number; at?: string; ref?: string; what?: string; text?: string; url?: string;
  response?: string; status?: string; error?: string; touch?: boolean;
  phase?: string;   // its phase signal for the timeline (#675, hist-timeline.ts)
  moved?: boolean;  // true: the event moved the card to another column (#845)
};

// The history popup asks the server for the events of one row. A later click (another row, or
// a close) makes an earlier answer stale: only the answer of the newest request is drawn.
export function latestRequest() {
  let seq = 0;
  let key: string | null = null;
  return {
    start(k: string): number { key = k; return ++seq; },
    stop(): void { key = null; seq += 1; },
    isCurrent(token: number, k: string): boolean { return token === seq && key === k; },
    get key(): string | null { return key; },
  };
}

// The events that belong to the row: only those of its own keys (the issue, its linked PRs and
// their board items), oldest first. The server sends only those already; this check keeps a
// stale or odd answer out. A ref matches in any case; an item id only as it is.
export function rowEvents(r: Row, events: HistEvent[]): HistEvent[] {
  const keys = new Set(rowKeys(r));
  const mine = (ref: string): boolean => (ref.startsWith('item:') ? keys.has(ref) : keys.has(ref.toLowerCase()));
  return events.filter((e) => mine(String(e.ref || '')))
    .sort((a, b) => (Number(a.t) || 0) - (Number(b.t) || 0));
}

// The popup: a head with the row's ID and title, the time breakdown (#675, hist-timeline.ts),
// then one line per event (newest first): its phase color, its time, its ref, what happened and
// what the swarm did. An event that did not reset the clock (noise, skipped) is muted. state:
// 'loading', an error text, or the events. filter: the phase or span the list is limited to.
export function historyHtml(r: Row, state: 'loading' | { error: string } | HistEvent[], now: number = Date.now(), filter: HistFilter = null): string {
  const head = `<div class="hhead"><span class="mono">${esc(rowId(r))}</span> ${esc(r.title || '(no title)')}</div>`;
  const close = '<button type="button" class="hclose" title="close" aria-label="close">\u00d7</button>';
  let body: string;
  if (state === 'loading') body = '<div class="muted">loading the events...</div>';
  else if (!Array.isArray(state)) body = `<div class="reason">Could not load the events: ${esc(state.error)}</div>`;
  else {
    const all = rowEvents(r, state);
    const spans = timeSpans(all, !!r.done, now);
    const f = filter && spans.some((s) => s.phase === filter.phase) ? filter : null;
    const evs = filterEvents(all, spans, f).reverse();
    const list = !all.length ? '<div class="muted">No events of this issue or its PRs in the events DB.</div>'
      : !evs.length ? '<div class="muted">No events in this part of the time.</div>'
      : `<ul>${evs.map((e) => {
        const t = (Number(e.t) || 0) * 1000;
        const when = t ? fmtAgo(Math.max(0, now - t)) : '';
        const sp = t ? spanAt(spans, t) : null;
        const sq = sp ? `<span class="hph ph-${sp.phase}" title="${esc(PHASE_NAME[sp.phase])}"></span>` : '<span class="hph"></span>';
        const href = safeUrl(String(e.url || ''));
        const what = href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(e.what || e.status || '-')}</a>` : esc(e.what || e.status || '-');
        const resp = e.error ? `<span class="reason">${esc(e.error)}</span>` : e.response ? `<span class="hresp">${esc(e.response)}</span>` : '';
        const text = e.text ? `<div class="htext">${esc(e.text)}</div>` : '';
        return `<li class="hitem${e.touch ? '' : ' noise'}" title="${esc(`${t ? fmtStamp(t) : e.at || ''}${e.touch ? '' : ' - does not reset the stopwatch'}`)}">${sq}<span class="hwhen mono">${esc(when)}</span><span class="href mono">${esc(String(e.ref || '').startsWith('item:') ? 'card' : shortRef({ repo: String(e.ref || '').split('#')[0], number: Number(String(e.ref || '').split('#')[1]) || null }))}</span>${what} ${resp}${text}</li>`;
      }).join('')}</ul>`;
    body = timelineHtml(spans, all, f, !!r.done) + list;
  }
  return `<div class="tv-hist" role="dialog" aria-label="event history" data-key="${esc(r.key)}">${close}${head}${body}</div>`;
}

function rowHtml(r: Row, t: Table, cue?: MarkCue, workers?: Index | null, touched?: Touched | null, now: number = Date.now(), why?: WhyOf): string {
  const w = why ? why(r) : undefined;
  const cells = t.columns.map((col, i) => {
    const hatched = !r.boardColumns.includes(col);
    const marks = r.marks.filter((m) => m.column === col).map((m) => markHtml(m, cue, w)).join('');
    return `<td class="cell${i % 2 ? ' odd' : ''}${hatched ? ' dimcell' : ''}"${toneAttr(col)} data-ci="${i}">${marks}</td>`;
  }).join('');
  const href = safeUrl(r.url);
  // One ID cell (#638): the board tag and the number. The tooltip names the board and repo.
  const tip = r.session ? 'an interactive tmux session with no open ticket row' : `${r.board.name} - ${r.number ? `${r.repo}#${r.number}` : 'draft'}`;
  const id = href
    ? `<a class="tnum" href="${esc(href)}" target="_blank" rel="noopener noreferrer" title="${esc(tip)}">${esc(rowId(r))}</a>`
    : `<span class="${r.session ? 'muted' : 'tnum'}" title="${esc(tip)}">${esc(rowId(r))}</span>`;
  const labels = r.labels.map(labelHtml).join('');
  const prs = r.kind !== 'pr' && r.prs ? `<span class="lbl">${r.prs} PR${r.prs > 1 ? 's' : ''}</span>` : '';
    const dim = r.dim ? ` title="${esc(`normally filtered out: ${r.dim}`)}"` : '';
  const lone = r.noIssue === 'none' ? '<span class="lbl lone">no linked issue</span>'
    : r.noIssue === 'hidden' ? '<span class="lbl lone" title="the issues this PR closes are not shown here">issue not shown</span>' : '';
  const where = r.session ? [r.repo, r.session.branch].filter(Boolean).join(' ') : '';
  const sess = r.session ? `<span class="lbl lone">interactive</span>${where ? ` <span class="muted small">${esc(where)}</span>` : ''}` : '';
  // A row click opens its popover (#638): main.ts finds the row by data-key. A session row has none.
  return `<tr class="row${r.session ? ' session' : ' clickable'}${r.done ? ' done' : ''}${r.dim ? ' dim' : ''}" data-key="${esc(r.key)}"${dim}>${cells}`
    // Four columns of a fixed width (#1070): the ID, the hourglass, the stopwatch and the worker icon.
    + `<td class="t tid"><span class="id mono">${id}</span></td><td class="t tn">${createdCell(r, now)}</td><td class="t tn">${ageCell(r, touched, now)}</td><td class="t tn"><span class="wk">${rowIcon(r, workers)}</span></td>`
    + `<td class="t ttl">${esc(r.title || '(no title)')}${labels}${lone}${prs}${sess}</td></tr>`;
}

// The popover of a row (#638): the issue (or the row's own card) and each of its PRs, one item
// each, with its column, draft state, ID and title, each a link to GitHub. A PR in two columns
// (on two boards) is one item with both columns.
// why: the row's answer of /status/api/why (#788): a row that waits shows it under the list.
export function popoverHtml(r: Row, why?: WhyState, now: number = Date.now(), reply?: ReplyOf): string {
  type Item = { m: Mark; columns: string[] };
  const items: Item[] = [];
  for (const m of r.marks) {
    const k = m.kind === 'pr' ? refOf(m.repo, m.number) : '';
    const same = k ? items.find((x) => x.m.kind === 'pr' && refOf(x.m.repo, x.m.number) === k) : undefined;
    if (same) { if (!same.columns.includes(m.column)) same.columns.push(m.column); continue; }
    items.push({ m, columns: [m.column] });
  }
  const li = ({ m, columns }: Item): string => {
    const what = m.kind === 'pr' ? 'PR' : m.kind === 'issue' ? 'issue' : 'note';
    const id = m.number ? (m.tag ? `${m.tag}-${m.number}` : shortRef(m)) : `${m.tag || ''}${m.tag ? '-' : ''}draft`;
    const where = m.offboard ? 'on no loaded board' : columns.join(', ');
    const draft = m.kind === 'pr' && m.draft ? ' <span class="pdraft">draft</span>' : '';
    const href = safeUrl(m.url);
    const text = `<span class="pid mono" title="${esc(m.number ? `${m.repo}#${m.number}` : 'draft')}">${esc(id)}</span> ${esc(m.title || '(no title)')}`;
    const body = href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text;
    return `<li class="pitem ${m.kind}"><span class="pkind">${what}</span><span class="pcol">${esc(where)}</span>${draft}${body}</li>`;
  };
  const head = r.noIssue === 'none' ? '<div class="phead muted">no linked issue</div>'
    : r.noIssue === 'hidden' ? '<div class="phead muted">its issues are not shown here</div>' : '';
  return `<div class="tv-pop" role="dialog" data-key="${esc(r.key)}"><button type="button" class="pclose" title="close" aria-label="close">\u00d7</button>${head}<ul>${items.map(li).join('')}</ul>${whyHtml(r, why, now, reply)}</div>`;
}

// The row of a key in a table, for the popover.
export const rowByKey = (t: Table, key: string): Row | undefined => {
  for (const g of t.groups) for (const r of g.rows) if (r.key === key) return r;
  return undefined;
};

// The sort head of the ID, hourglass, stopwatch or worker column: a click sorts by it, a second click reverses the order.
// html: the head's own content, already escaped. more: more tooltip text.
function sortHead(t: Table, cls: string, key: SortKey, html: string, what: string, more = ''): string {
  const on = t.sort === key;
  return `<span class="${cls} sortable${on ? ` on${t.rev ? ' rev' : ''}` : ''}" data-sort="${key}" title="${esc(`sort by ${what}; click again to reverse${more ? `. ${more}` : ''}`)}">${html}</span>`;
}

// The label of a column head: the name, and the count in parentheses when the column has items (#633).
export const colLabel = (t: Table, c: string): string => (t.counts[c] ? `${c} (${t.counts[c]})` : c);

// The Table view's own controls (#631), at the start of the top line of the head (#1070). The table is drawn again on each change: main.ts listens on the table.
export function controlsHtml(t: Table): string {
  const days = DONE_DAYS.map((d) => `<option value="${d}"${d === t.doneDays ? ' selected' : ''}>${d} ${d === 1 ? 'day' : 'days'}</option>`).join('');
  const sorts = SORTS.map(([k, x]) => `<option value="${k}"${k === t.sort ? ' selected' : ''}>${esc(x)}</option>`).join('');
  return `<div class="tv-controls">`
    + `<label class="toggle" title="the Done column shows the issues and PRs closed or merged in this time">Done: <select id="table-done">${days}</select></label>`
    + `<label class="toggle">Sort by <select id="table-sort">${sorts}</select></label></div>`;
}

// The toolbar in the head (tangentswarm #663, #1070), above the hourglass, stopwatch, worker and
// Ticket columns. Top line: the Done and Sort by menus, then the icons (Swimlanes, Reload, ...).
// Then the board tabs, then the label pills. The table is drawn again on each change, so it has only empty slots: main.ts moves
// the live elements of the boards bar (#board-tabs, #boards-tools) into them after each draw.
export const TABS_SLOT = 'tv-tabs-slot';
export const TOOLS_SLOT = 'tv-tools-slot';
export function headbarHtml(t: Table): string {
  return `<div class="tv-headbar"><div class="tv-headtop">${controlsHtml(t)}<div class="${TOOLS_SLOT}"></div></div>`
    + `<div class="${TABS_SLOT}"></div>${labelPillsHtml(t)}</div>`;
}

// The label filter pills (#719), under the board tabs. With no label the box is still there, so
// the head keeps its height (#1070). An off pill (its rows filtered out) is a
// hollow outline. main.ts finds the pill by data-label.
export function labelPillsHtml(t: Table): string {
  const labels = t.labels || [];
  const pills = labels.map((p) => {
    const tip = p.solo
      ? `${p.name}: only the rows with this label show. Click, Ctrl-click or long-press to end the focus`
      : `${p.name}: ${t.labelSolo ? 'click to end the focus' : `click to ${p.off ? 'show' : 'hide'} the rows with this label`}; `
        + 'Ctrl-click (long-press on a phone) to show only this label';
    return `<button type="button" class="${labelClass(p.name)} tv-lpill${p.off ? ' off' : ''}${p.solo ? ' solo' : ''}"`
      + ` data-label="${esc(p.name)}" aria-pressed="${p.off ? 'false' : 'true'}" title="${esc(tip)}">${esc(p.name)}${p.n ? ` (${p.n})` : ''}</button>`;
  }).join('');
  return `<div class="tv-labels" role="group" aria-label="label filter">${pills}</div>`;
}

// workers: the worker index of the windows snapshot (#639); null while it is not loaded.
// touched: the touch times of /status/api/touched (#664); null while they are not loaded.
// why: the loaded /status/api/why answer of a row (#788), for the tooltips of its marks.
export type WhyOf = (r: Row) => WhyState | undefined;
export function tableHtml(t: Table, cue?: MarkCue, workers: Index | null = null, touched: Touched | null = null, now: number = Date.now(), why?: WhyOf, notes = ''): string {
  // No row to show: the message is a row under the normal head (#1070).
  const none = t.solo.length ? ''
    : t.query && !t.matches ? `No ticket matches "${esc(t.query)}".`
    : !t.groups.some((g) => g.rows.length) && !t.hiddenRows && !t.labelRows ? 'No open items.' : '';
  const n = t.columns.length + 5;   // the ID, the hourglass, the stopwatch, the worker icon and the title
  // An earlier head is above a later one: its label leans right, over the next heads.
  // A click on a head hides the rows whose marks are all in its column, or shows them again.
  // A Ctrl-click or Cmd-click adds the column to the solo, or takes it out (#666, #882); so does a
  // long press (#696).
  const soloKeys = new Set(t.solo.map((c) => c.toLowerCase()));
  const heads = t.columns.map((c, i) => {
    const off = t.hidden.includes(c);
    const soloed = soloKeys.has(c.toLowerCase());
    const tip = `${c}: click to ${off ? 'show' : 'hide'} the rows that are only in this column; `
      + (!soloKeys.size ? 'Ctrl-click (long-press on a phone) to show only this column'
        : !soloed ? 'Ctrl-click (long-press on a phone) to add this column to the focus'
        : soloKeys.size > 1 ? 'Long-press or Ctrl-click to take it out of the focus, Escape to end the focus'
        : 'Long-press, Ctrl-click or Escape to end the focus');
    return `<th class="col${i % 2 ? ' odd' : ''}${t.only.includes(c) ? ' only' : ''}${off ? ' off' : ''}${soloed ? ' solo' : ''}" rowspan="2" style="z-index:${3 + t.columns.length - i}"${toneAttr(c)} data-ci="${i}" data-col="${esc(c)}" title="${esc(tip)}"><div class="rot">${esc(colLabel(t, c))}</div></th>`;
  }).join('');
  const body = none ? `<tr class="tv-hidden tv-none"><td colspan="${n}">${none}</td></tr>` : t.groups.map((g) => {
    const head = g.tag
      ? `<tr class="tv-lane"><td colspan="${n}"><span class="btag" title="${esc(g.tag.name)}">${esc(g.tag.label)}</span><span class="cnt">${g.tag.key === SESSION_TAG.key ? `${g.rows.length} ${g.rows.length === 1 ? 'session' : 'sessions'}` : `${g.rows.filter((r) => r.kind !== 'pr' && !r.done).length} open issues`}</span></td></tr>`
      : '';
    return head + g.rows.map((r) => rowHtml(r, t, cue, workers, touched, now, why)).join('');
  }).join('');
  const soloNote = t.solo.length
    ? `<tr class="tv-hidden tv-solo"><td colspan="${n}">Focus: ${esc(t.solo.join(', '))}. ${t.soloRows} ${t.soloRows === 1 ? 'row' : 'rows'}${t.query ? ` match "${esc(t.query)}"` : ''}`
      + `${t.dimmed ? `; ${t.dimmed} dimmed: the filters normally hide ${t.dimmed === 1 ? 'it' : 'them'}` : ''}. `
      + `<button type="button" class="tv-unsolo">End focus</button> (or press Escape). Ctrl-click or long-press a column label to add it or take it out.</td></tr>`
    : '';
  const note = none ? '' : soloNote ? soloNote : t.query
    ? `<tr class="tv-hidden"><td colspan="${n}">${t.matches} ${t.matches === 1 ? 'row matches' : 'rows match'} "${esc(t.query)}"${t.dimmed ? `; ${t.dimmed} dimmed: the filters normally hide ${t.dimmed === 1 ? 'it' : 'them'}` : ''}. Clear the search to see the normal view.</td></tr>`
    : t.hiddenRows || t.labelRows
    ? `<tr class="tv-hidden"><td colspan="${n}">${[
      t.hiddenRows ? `${t.hiddenRows} ${t.hiddenRows === 1 ? 'row is' : 'rows are'} hidden: only in ${esc(t.hidden.filter((c) => t.counts[c]).join(', '))}. Click a struck-out column label to show them.` : '',
      t.labelRows ? `${t.labelRows} ${t.labelRows === 1 ? 'row is' : 'rows are'} hidden by the label filter${t.labelSolo ? ` (focus: ${esc(t.labelSolo)})` : ''}. Click a label pill above Ticket to change it.` : '',
    ].filter(Boolean).join(' ')}</td></tr>`
    : '';
  // The head has two rows (#1070): the toolbar is above the hourglass, stopwatch, worker and
  // Ticket heads. The column labels and ID span both rows, so the labels lean over the ID column
  // only. The widths are fixed (colgroup), so they do not depend on the rows.
  const cols = `<colgroup>${'<col class="c-k">'.repeat(t.columns.length)}<col class="c-id"><col class="c-n"><col class="c-n"><col class="c-n"><col></colgroup>`;
  const top = `<tr>${heads}<th class="t tid" rowspan="2">${sortHead(t, 'id', 'id', 'ID', 'board tag, then number')}</th><th class="t tv-bar" colspan="4">${headbarHtml(t)}</th></tr>`;
  const sorts = `<tr class="tv-sorts"><th class="t tn">${sortHead(t, 'cage', 'created', '\u23f3', 'the time since the ticket was created (newest first)', CREATED_TIP)}</th>`
    + `<th class="t tn">${sortHead(t, 'age', 'age', '\u23f1', 'the time since the last real touch (shortest first)', AGE_TIP)}</th>`
    + `<th class="t tn">${sortHead(t, 'wk', 'worker', '<span class="wicon w-working" data-tone="active"></span>', 'worker state (working first, then usage limit, idle, interactive, blocked or needs input, interactive with no agent, parked, no Claude, no worker)', 'Click an icon in a row for its screen.')}</th><th class="t ttl">Ticket</th></tr>`;
  // notes: HTML of the caller (a board that could not be read), the first row under the head.
  const noteRow = notes ? `<tr class="tv-hidden"><td colspan="${n}">${notes}</td></tr>` : '';
  return `<table class="tv-table" style="--cols:${t.columns.length}">${cols}<thead>${top}${sorts}</thead><tbody>${noteRow}${body}${note}</tbody></table>`;
}

export const AGE_TIP = 'time since the last real work or move on the issue or its PRs (green: fresh, yellow, orange, red: stuck for 2h or more; a check mark: done). Noise and skipped events do not count. Click a cell for its events.';

export const LEGEND_HTML = `<div class="legend">
  <span class="k"><span class="sq issue" data-tone="active"></span> issue: its column</span>
  <span class="k"><span class="sq issue triangle" data-tone="active">${iconSvg('triangle')}</span> ticket of a tracking-only board: no PR</span>
  <span class="k"><span class="sq pr" data-tone="active"></span> pull request (one per linked PR)</span>
  <span class="k"><span class="sq pr draft" data-tone="active"></span> draft PR</span>
  <span class="k"><span class="sq pr offboard"></span> PR on no loaded board</span>
  <span class="k tones">color, by column: <span class="sq issue" data-tone="active"></span> In Progress, Active <span class="sq issue" data-tone="review"></span> Auto Review <span class="sq issue" data-tone="human"></span> Triage, Discuss, Needs Input, Human Review <span class="sq issue" data-tone="blocked"></span> Blocked <span class="sq issue" data-tone="queue"></span> Pre-Merge, Merge Queue, Merging, Ready <span class="sq issue"></span> other <span class="sq issue" data-tone="done"></span> Done</span>
  ${ICON_LEGEND}
  <span class="k"><span class="age age-fresh">5m</span><span class="age age-warm">20m</span><span class="age age-slow">1h</span><span class="age age-stuck">3h</span> \u23f1 time since the last real touch: click it for the events; \u23f3 time since the ticket was created</span>
  <span class="k">hover a square for its number and column · click a row for its issue and PRs · a column the board does not have is hatched · click a column label to hide or show the rows only in it · Ctrl-click a column label (long-press on a phone) to show only that column, and more labels to add their columns · click a label pill above Ticket to hide or show its rows; Ctrl-click it (long-press) to show only that label · Done shows only recent items</span>
</div>`;
