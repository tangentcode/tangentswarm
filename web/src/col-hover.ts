// tangentswarm #777: the Table view highlights the column of the hovered grid cell or column
// label, from the slanted head down through every row, so it is easy to see the column of an item.
// The row highlight is CSS (tr.row:hover). A column is not an element, so this handler marks the
// head and the cells of the column with the class 'col-hover'.
//
// The head and the cells carry data-ci, the index of the column in the grid (tableHtml).
// The handler keeps the name of the column (data-col of the head), not the index: after a new
// draw of the table (a WebSocket push) refresh() marks the same column again, also when the
// columns moved. A column that is gone after the draw is not marked.
// Touch does not show the hover (a tap is a click); a mouse and a pen do.

export const HOVER_CLASS = 'col-hover';

export interface ColHover {
  refresh(): void;          // mark the column again after a new draw of the table
  readonly col: string;     // the name of the hovered column, '' for none
}

// The name of the column of a grid cell or a column head, or '' for any other element.
export function colOf(el: Element | null): string {
  const hit = el?.closest('th.col[data-ci], td.cell[data-ci]') as HTMLElement | null;
  if (!hit) return '';
  if (hit.tagName === 'TH') return hit.dataset.col || '';
  const ci = hit.dataset.ci;
  const head = Array.from(hit.closest('table')?.querySelectorAll<HTMLElement>('th.col[data-ci]') || [])
    .find((th) => th.dataset.ci === ci);
  return head?.dataset.col || '';
}

// Mark the head and the cells of column `col` in root; clear every other mark.
export function markCol(root: Element, col: string): void {
  root.querySelectorAll(`.${HOVER_CLASS}`).forEach((el) => el.classList.remove(HOVER_CLASS));
  if (!col) return;
  root.querySelectorAll<HTMLElement>('th.col[data-ci]').forEach((th) => {
    if (th.dataset.col !== col) return;
    const table = th.closest('table');
    if (!table) return;
    table.querySelectorAll<HTMLElement>('th.col[data-ci], td.cell[data-ci]').forEach((el) => {
      if (el.dataset.ci === th.dataset.ci) el.classList.add(HOVER_CLASS);
    });
  });
}

export function wireColHover(root: HTMLElement): ColHover {
  let col = '';
  const set = (c: string) => {
    if (c === col) return;
    col = c;
    markCol(root, col);
  };
  root.addEventListener('pointerover', (e) => {
    if ((e as PointerEvent).pointerType === 'touch') return;
    set(colOf(e.target as Element));
  });
  root.addEventListener('pointerleave', () => set(''));
  return {
    refresh: () => markCol(root, col),
    get col() { return col; },
  };
}
