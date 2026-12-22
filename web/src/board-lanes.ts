// The "All boards" layouts of the Boards view (tangentswarm #512), as plain data: main.ts
// draws them. Swimlanes on: each board is one lane across one shared set of status columns.
// Swimlanes off: all cards share the columns, and each card carries the tag of its board.
// The toggle state is kept in localStorage, so a reload keeps it.

export type Card = { status?: string; [k: string]: unknown };
export type Board = {
  number: number;
  key?: string;       // owner/number
  label?: string;     // the short name (mn, meth, ...)
  title?: string;     // the full name
  owner?: string;
  columns?: string[];
  ticket_columns?: string[];  // the live columns that accept a ticket (#832)
  cards?: Card[];
  prefixes?: Record<string, string>;  // owner/repo (lower case) -> the ticket prefix of its rows (#770)
  [k: string]: unknown;
};
export type Tag = { key: string; label: string; name: string; prefixes?: Record<string, string> };
export type TaggedCard = Card & { board: Tag };
export type Lane = { board: Board; tag: Tag; cells: TaggedCard[][]; count: number };
export type Shared = { columns: string[]; counts: number[]; lanes: Lane[] };

export const SWIMLANES_KEY = 'swarm-status:board-swimlanes';
// tangentswarm #671: "No status" and the Inbox option are one column, labeled "Inbox", at the far
// left. The server sends it so; a card with no status (or "No status") counts as Inbox here too.
export const INBOX = 'Inbox';
export const columnOfStatus = (s: string | undefined): string =>
  !s || s === 'No status' || s.trim().toLowerCase() === 'inbox' ? INBOX : s;

// A project number is not unique across owners: the key is owner/number when the server sends it.
export const boardKeyOf = (b: Board): string => String(b.key || b.number);
export const boardLabel = (b: Board): string => String(b.label || `Project ${b.number}`);
// The tooltip of a label: the full name, with the owner and number.
export function boardName(b: Board): string {
  const where = `${b.owner ? `${b.owner} ` : ''}#${b.number}`;
  return b.title ? `${b.title} (${where})` : where;
}
export const boardTag = (b: Board): Tag => {
  const t: Tag = { key: boardKeyOf(b), label: boardLabel(b), name: boardName(b) };
  if (b.prefixes && typeof b.prefixes === 'object') t.prefixes = b.prefixes;
  return t;
};
// The ticket prefix of an item of a repo on a board (tangentswarm #770): the repo's own prefix
// when the config gives one (mb for tangentcode/minbot), else the board label (meth).
export function idPrefix(tag: Tag, repo: string | null | undefined): string {
  const own = repo && tag.prefixes ? tag.prefixes[repo.toLowerCase()] : undefined;
  return typeof own === 'string' && own.trim() ? own.trim() : tag.label;
}

// One column list for all boards: the columns of the first board, and each column that only
// a later board has right after the column before it on that board. A status that only a
// card has comes after them. Inbox (also "No status") is first.
export function sharedColumns(boards: Board[]): string[] {
  const out: string[] = [];
  for (const b of boards) {
    let at = -1;
    for (const col of b.columns || []) {
      if (columnOfStatus(col) === INBOX) continue;
      const i = out.indexOf(col);
      if (i >= 0) { at = i; continue; }
      at += 1;
      out.splice(at, 0, col);
    }
  }
  let inbox = boards.some((b) => (b.columns || []).some((col) => columnOfStatus(col) === INBOX));
  for (const b of boards) {
    for (const c of b.cards || []) {
      const col = columnOfStatus(c.status);
      if (col === INBOX) inbox = true;
      else if (!out.includes(col)) out.push(col);
    }
  }
  if (inbox) out.unshift(INBOX);
  return out;
}

// The lanes: for each board its cards per shared column, in the order the board gave them.
export function shared(boards: Board[]): Shared {
  const columns = sharedColumns(boards);
  const index = new Map(columns.map((c, i) => [c, i]));
  const counts = columns.map(() => 0);
  const lanes = boards.map((board) => {
    const tag = boardTag(board);
    const cells: TaggedCard[][] = columns.map(() => []);
    for (const c of board.cards || []) {
      const i = index.get(columnOfStatus(c.status)) as number;
      cells[i].push({ ...c, board: tag });
      counts[i] += 1;
    }
    return { board, tag, cells, count: (board.cards || []).length };
  });
  return { columns, counts, lanes };
}

// Swimlanes off: one cell per shared column, with the cards of every board in board order.
export function merged(s: Shared): TaggedCard[][] {
  return s.columns.map((_, i) => s.lanes.flatMap((l) => l.cells[i]));
}

type Store = Pick<Storage, 'getItem' | 'setItem'>;

// The stored toggle state. Nothing stored (or no storage): swimlanes are on.
export function readSwimlanes(store: Store | null | undefined): boolean {
  try {
    const v = store ? store.getItem(SWIMLANES_KEY) : null;
    return v === null ? true : v !== 'off';
  } catch {
    return true;   // private mode
  }
}

export function writeSwimlanes(store: Store | null | undefined, on: boolean): void {
  try {
    if (store) store.setItem(SWIMLANES_KEY, on ? 'on' : 'off');
  } catch { /* private mode: the state lasts until the reload */ }
}
