// tangentswarm #663: in the Table view the board tabs and the boards tools (Swimlanes, Reload, the
// status line and the "?" key) are in the table head above ID and Ticket, not in a bar of their
// own. The table is drawn again on each change, so its head has only empty slots (table-view.ts,
// headbarHtml). This moves the live elements, so their listeners and state stay.
import { TABS_SLOT, TOOLS_SLOT } from './table-view.ts';

export interface BarItems {
  bar: HTMLElement;     // .boards-bar: the home of the items, and the place for the Boards view
  tabs: HTMLElement;    // #board-tabs
  tools: HTMLElement;   // #boards-tools
  table: HTMLElement;   // #table-view
}

// Put the items into the table head when inTable and the table has both slots, else back into
// the bar. The bar is hidden only while the items are in the table, so with no table yet (loading,
// a failed load) the bar still has Reload. Returns true when the items are in the table.
export function placeBarItems(el: BarItems, inTable: boolean): boolean {
  const tabsSlot = inTable ? el.table.querySelector(`.${TABS_SLOT}`) : null;
  const toolsSlot = inTable ? el.table.querySelector(`.${TOOLS_SLOT}`) : null;
  const moved = Boolean(tabsSlot && toolsSlot);
  if (moved) {
    tabsSlot!.append(el.tabs);
    toolsSlot!.append(el.tools);
  } else if (el.tabs.parentElement !== el.bar || el.tools.parentElement !== el.bar) {
    el.bar.prepend(el.tools);
    el.bar.prepend(el.tabs);
  }
  el.bar.hidden = moved;
  return moved;
}
