// tangentswarm #657: the help key of the Table view is not a block above the table. It is in a
// popover on a "?" button at the far right of the boards bar. The button shows only in the
// Table view. Hover or focus opens the popover. A click pins it open, so it works on a phone.
// A second click on "?", a click outside, Escape, or a change to another view closes it.
import { LEGEND_HTML } from './table-view.ts';

export const TABLE_HELP_HTML = `<span class="tv-help" id="table-help-wrap" hidden>
        <button type="button" id="table-help" class="tv-help-btn" aria-label="Table legend and help" aria-expanded="false" aria-controls="table-help-pop" aria-haspopup="true">?</button>
        <div id="table-help-pop" class="tv-help-pop" role="tooltip" hidden>${LEGEND_HTML}</div>
      </span>`;

export interface TableHelp {
  open(pin?: boolean): void;
  close(): void;
  // Show or hide the button: true only in the Table view. Hiding it also closes the popover.
  setShown(shown: boolean): void;
  readonly isOpen: boolean;
  readonly pinned: boolean;
}

// Wire the "?" button in root. root is the element that holds TABLE_HELP_HTML; doc gets the
// outside-click and Escape listeners.
export function wireTableHelp(root: ParentNode, doc: Document = document): TableHelp {
  const wrap = root.querySelector('#table-help-wrap') as HTMLElement;
  const btn = root.querySelector('#table-help') as HTMLButtonElement;
  const pop = root.querySelector('#table-help-pop') as HTMLElement;
  let isOpen = false;
  let pinned = false;

  const draw = () => {
    pop.hidden = !isOpen;
    btn.setAttribute('aria-expanded', String(isOpen));
    btn.classList.toggle('on', pinned);
  };
  const open = (pin = false) => {
    if (wrap.hidden) return;
    isOpen = true;
    if (pin) pinned = true;
    draw();
  };
  const close = () => {
    isOpen = false;
    pinned = false;
    draw();
  };
  const unhover = () => { if (!pinned) close(); };

  wrap.addEventListener('mouseenter', () => open());
  wrap.addEventListener('mouseleave', unhover);
  wrap.addEventListener('focusin', () => open());
  wrap.addEventListener('focusout', (e) => {
    const to = (e as FocusEvent).relatedTarget as Node | null;
    if (!to || !wrap.contains(to)) unhover();
  });
  btn.addEventListener('click', () => {
    if (pinned) close();
    else open(true);
  });
  // The path of the event, not contains(): the same rule as the row popover of the table.
  doc.addEventListener('click', (e) => {
    if (isOpen && !e.composedPath().includes(wrap)) close();
  });
  doc.addEventListener('keydown', (e) => {
    if ((e as KeyboardEvent).key === 'Escape' && isOpen) close();
  });

  return {
    open, close,
    setShown(shown: boolean) {
      if (!shown) close();
      wrap.hidden = !shown;
    },
    get isOpen() { return isOpen; },
    get pinned() { return pinned; },
  };
}
