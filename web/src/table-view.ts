// The Table view of the status page (tangentswarm #629): one row per open issue, with a matrix
// of narrow columns on the left that works like a Kanban board. The issue has a green square in
// its column, and each PR that closes it has a blue diamond in the PR's own column. A PR that
// closes no shown issue has its own row with only its diamond. Done and Canceled items are
// left out. main.ts draws the HTML; this file is plain data and strings, so it is tested in node.
import { boardKeyOf, boardTag, sharedColumns, type Board, type Card, type Tag } from './board-lanes.ts';

export type Mark = {
  kind: 'issue' | 'pr' | 'note';
  column: string;
  repo: string;
  number: number | null;
  title: string;
  draft: boolean;
};
export type Row = {
  key: string;                // board key + repo#number (or card id): unique in the table
  board: Tag;
  boardColumns: string[];     // the columns of the row's board: the others are hatched
  kind: 'issue' | 'pr' | 'note';
  repo: string;
  number: number | null;
  title: string;
  url: string;
  labels: string[];
  column: string;             // the column of the row's own card
  marks: Mark[];
  prs: number;                // the number of linked PRs
};
export type Group = { tag: Tag | null; rows: Row[] };
export type Table = { columns: string[]; only: string[]; groups: Group[]; issues: number; prs: number };

const DONE = new Set(['done', 'canceled', 'cancelled']);
const NO_STATUS = 'No status';

type TCard = Card & {
  kind?: string; repo?: string; number?: number | null; title?: string; url?: string;
  state?: string; draft?: boolean; labels?: string[]; closes?: string[]; id?: string;
};

const colOf = (c: TCard): string => c.status || NO_STATUS;
// An open card: not in a Done or Canceled column, and not closed or merged.
export const isOpenCard = (c: TCard): boolean =>
  !DONE.has(colOf(c).toLowerCase()) && (!c.state || c.state === 'OPEN');
const refOf = (repo: string | undefined, n: number | null | undefined): string =>
  (repo && n ? `${repo}#${n}`.toLowerCase() : '');
const kindOf = (c: TCard): 'issue' | 'pr' | 'note' => (c.kind === 'pr' ? 'pr' : c.kind === 'issue' ? 'issue' : 'note');
const markOf = (c: TCard): Mark => ({
  kind: kindOf(c), column: colOf(c), repo: c.repo || '', number: c.number ?? null,
  title: c.title || '', draft: !!c.draft,
});

function rowOf(b: Board, c: TCard, i: number): Row {
  const ref = refOf(c.repo, c.number);
  return {
    key: `${boardKeyOf(b)}:${ref || c.id || `item-${i}`}`,
    board: boardTag(b),
    boardColumns: (b.columns || []).slice(),
    kind: kindOf(c),
    repo: c.repo || '',
    number: c.number ?? null,
    title: c.title || '',
    url: typeof c.url === 'string' ? c.url : '',
    labels: Array.isArray(c.labels) ? c.labels.slice() : [],
    column: colOf(c),
    marks: [markOf(c)],
    prs: 0,
  };
}

// The rows of every loaded board. A PR finds its issues on any loaded board, so a pick of one
// board still shows a PR that lives on another board. "shown" names the boards on screen: a PR
// links only to an issue row of a shown board, so a PR whose issues are all on hidden boards
// keeps its own row (#630, Codex) and is not lost in a row that the pick drops.
export function tableRows(boards: Board[], shown: (boardKey: string) => boolean = () => true): Row[] {
  const rows: Row[] = [];
  const byIssue = new Map<string, Row[]>();
  const prs: { b: Board; c: TCard; i: number }[] = [];
  for (const b of boards) {
    (b.cards || []).forEach((raw, i) => {
      const c = raw as TCard;
      if (!isOpenCard(c)) return;
      if (c.kind === 'pr') { prs.push({ b, c, i }); return; }
      const r = rowOf(b, c, i);
      rows.push(r);
      const ref = refOf(c.repo, c.number);
      if (c.kind === 'issue' && ref && shown(r.board.key)) (byIssue.get(ref) || byIssue.set(ref, []).get(ref)!).push(r);
    });
  }
  const linked = new Map<Row, Set<string>>();   // the PRs counted on each row
  for (const { b, c, i } of prs) {
    const targets = new Set<Row>();
    for (const k of c.closes || []) for (const r of byIssue.get(String(k).toLowerCase()) || []) targets.add(r);
    if (!targets.size) {
      const own = rowOf(b, c, i);
      own.prs = 1;
      rows.push(own);
      continue;
    }
    const m = markOf(c);
    const pr = refOf(c.repo, c.number) || String(c.id || '');
    for (const r of targets) {
      const seen = linked.get(r) || linked.set(r, new Set()).get(r)!;
      // The same PR on two boards: one count, and one mark for each column it is in.
      if (!r.marks.some((x) => x.kind === 'pr' && refOf(x.repo, x.number) === refOf(m.repo, m.number) && x.column === m.column)) r.marks.push(m);
      seen.add(pr);
      r.prs = seen.size;
    }
  }
  return rows;
}

// The table for a pick: "all" or one board key. The columns are the shared columns of all loaded
// boards (board-lanes.ts) without Done and Canceled, kept to the columns of the shown boards
// and the columns that a mark on a shown row uses. "only": a column that a shown board lacks.
// Swimlanes on: one group per board. Off: one group, sorted by the column of the row's card.
export function buildTable(boards: Board[], pick: string, lanes: boolean): Table {
  const all = pick === 'all';
  const shownBoards = all ? boards : boards.filter((b) => boardKeyOf(b) === pick);
  const onScreen = (k: string): boolean => all || k === pick;
  const rows = tableRows(boards, onScreen).filter((r) => onScreen(r.board.key));
  const used = new Set<string>();
  for (const b of shownBoards) for (const c of b.columns || []) used.add(c);
  for (const r of rows) for (const m of r.marks) used.add(m.column);
  const columns = sharedColumns(boards).filter((c) => !DONE.has(c.toLowerCase()) && used.has(c));
  // A mark in a column that no board lists (a card status the server did not add) still shows.
  for (const r of rows) for (const m of r.marks) if (!columns.includes(m.column)) columns.push(m.column);
  const only = columns.filter((c) => shownBoards.some((b) => !(b.columns || []).includes(c)));
  const at = new Map(columns.map((c, i) => [c, i]));
  let groups: Group[];
  if (lanes && all) {
    groups = shownBoards.map((b) => ({ tag: boardTag(b), rows: rows.filter((r) => r.board.key === boardKeyOf(b)) }));
  } else {
    const sorted = lanes ? rows : rows.map((r, i) => ({ r, i }))
      .sort((x, y) => (at.get(x.r.column)! - at.get(y.r.column)!) || x.i - y.i).map((x) => x.r);
    groups = [{ tag: null, rows: sorted }];
  }
  const prKeys = new Set<string>();
  for (const r of rows) for (const m of r.marks) if (m.kind === 'pr') prKeys.add(refOf(m.repo, m.number) || `${r.key}:pr`);
  return { columns, only, groups, issues: rows.filter((r) => r.kind !== 'pr').length, prs: prKeys.size };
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
  return `${what} ${shortRef(m)} - ${m.column}${m.kind === 'pr' && m.draft ? ' (draft)' : ''}${m.title ? `: ${m.title}` : ''}`;
}

function markHtml(m: Mark): string {
  const cls = m.kind === 'pr' ? `pr${m.draft ? ' draft' : ''}` : 'issue';
  return `<span class="sq ${cls}" title="${esc(markTip(m))}"></span>`;
}

function rowHtml(r: Row, t: Table): string {
  const cells = t.columns.map((col, i) => {
    const hatched = !r.boardColumns.includes(col);
    const marks = r.marks.filter((m) => m.column === col).map(markHtml).join('');
    return `<td class="cell${i % 2 ? ' odd' : ''}${hatched ? ' dimcell' : ''}">${marks}</td>`;
  }).join('');
  const href = safeUrl(r.url);
  const ref = r.number ? `#${r.number}` : 'draft';
  const num = href
    ? `<a class="tnum" href="${esc(href)}" target="_blank" rel="noopener noreferrer" title="${esc(`${r.repo}#${r.number}`)}">${esc(ref)}</a>`
    : `<span class="tnum">${esc(ref)}</span>`;
  const type = r.kind === 'pr' ? '<span class="type p">PR</span>' : r.kind === 'issue' ? '<span class="type i">issue</span>' : '<span class="type n">note</span>';
  const labels = r.labels.map((l) => `<span class="lbl lbl-${esc(l)}">${esc(l)}</span>`).join('');
  const prs = r.kind !== 'pr' && r.prs ? `<span class="lbl">${r.prs} PR${r.prs > 1 ? 's' : ''}</span>` : '';
  return `<tr class="row${href ? ' clickable' : ''}"${href ? ` data-url="${esc(href)}"` : ''}>${cells}`
    + `<td class="t num mono">${num}</td>`
    + `<td class="t bd"><span class="btag" title="${esc(r.board.name)}">${esc(r.board.label)}</span>${type}</td>`
    + `<td class="t ttl">${esc(r.title || '(no title)')}${labels}${prs}</td></tr>`;
}

export function tableHtml(t: Table): string {
  if (!t.groups.some((g) => g.rows.length)) return '<div class="muted pad">No open items.</div>';
  const n = t.columns.length + 3;
  // An earlier head is above a later one: its label leans right, over the next heads.
  const heads = t.columns.map((c, i) =>
    `<th class="col${i % 2 ? ' odd' : ''}${t.only.includes(c) ? ' only' : ''}" style="z-index:${3 + t.columns.length - i}" title="${esc(c)}"><div class="rot">${esc(c)}</div></th>`).join('');
  const body = t.groups.map((g) => {
    const head = g.tag
      ? `<tr class="tv-lane"><td colspan="${n}"><span class="btag" title="${esc(g.tag.name)}">${esc(g.tag.label)}</span><span class="cnt">${g.rows.filter((r) => r.kind !== 'pr').length} open issues</span></td></tr>`
      : '';
    return head + g.rows.map((r) => rowHtml(r, t)).join('');
  }).join('');
  return `<table class="tv-table"><thead><tr>${heads}<th class="t num">#</th><th class="t bd">Board</th><th class="t ttl">Ticket</th></tr></thead><tbody>${body}</tbody></table>`;
}

export const LEGEND_HTML = `<div class="legend">
  <span class="k"><span class="sq issue"></span> issue: its column</span>
  <span class="k"><span class="sq pr"></span> pull request (one per linked PR)</span>
  <span class="k"><span class="sq pr draft"></span> draft PR</span>
  <span class="k">hover a square for its number and column · click a row to open the ticket · a column the board does not have is hatched</span>
</div>`;
