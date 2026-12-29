// The display dropdown of the header (tangentswarm #962): one icon button in place of the Table,
// Boards and Windows tabs. The button shows the icon and the name of the current view. A click opens
// the menu; a choice, a click outside, Escape or the focus leaving closes it.
import { ICONS } from './head-icons.ts';
import { VIEWS, type View } from './modal-history.ts';

export const VIEW_NAME: Record<View, string> = { table: 'Table', boards: 'Boards', windows: 'Windows' };
const VIEW_TIP: Record<View, string> = {
  table: 'one row per open issue, with a narrow Kanban column grid',
  boards: 'the project boards as columns of cards',
  windows: 'the tmux windows and the parked workers',
};

const face = (v: View): string => `${ICONS[v]}<span>${VIEW_NAME[v]}</span>`;

export const VIEW_MENU_HTML = `<div class="view-menu" id="view-menu">
        <button type="button" id="view-menu-btn" class="ibtn view-btn" aria-haspopup="menu" aria-expanded="false" aria-controls="view-menu-list"></button>
        <div id="view-menu-list" class="view-list" role="menu" aria-label="Display" hidden>${VIEWS.map((v) =>
    `<button type="button" role="menuitemradio" aria-checked="false" data-view="${v}" title="${VIEW_TIP[v]}">${face(v)}</button>`).join('')}</div>
      </div>`;

export interface ViewMenu {
  setView(v: View): void;   // the view on screen: the face of the button and the checked item
  readonly isOpen: boolean;
}

export function wireViewMenu(root: ParentNode, pick: (v: View) => void, doc: Document = document): ViewMenu {
  const wrap = root.querySelector('#view-menu') as HTMLElement;
  const btn = root.querySelector('#view-menu-btn') as HTMLButtonElement;
  const list = root.querySelector('#view-menu-list') as HTMLElement;
  const items = Array.from(list.querySelectorAll<HTMLButtonElement>('[data-view]'));
  const show = (open: boolean) => {
    list.hidden = !open;
    btn.setAttribute('aria-expanded', String(open));
  };
  const open = () => {
    show(true);
    (items.find((b) => b.getAttribute('aria-checked') === 'true') || items[0]).focus();
  };
  btn.addEventListener('click', () => (list.hidden ? open() : show(false)));
  list.addEventListener('click', (e) => {
    const b = (e.target as Element).closest<HTMLElement>('[data-view]');
    if (!b) return;
    show(false);
    btn.focus();
    pick(b.dataset.view as View);
  });
  wrap.addEventListener('keydown', (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    if (list.hidden) { open(); return; }
    const at = items.indexOf(doc.activeElement as HTMLButtonElement);
    items[(at + step + items.length) % items.length].focus();
  });
  wrap.addEventListener('focusout', (e) => {
    const to = (e as FocusEvent).relatedTarget as Node | null;
    if (to && !wrap.contains(to)) show(false);
  });
  doc.addEventListener('click', (e) => { if (!list.hidden && !e.composedPath().includes(wrap)) show(false); });
  doc.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || list.hidden) return;
    show(false);
    btn.focus();
  });
  return {
    setView(v: View) {
      btn.innerHTML = `${face(v)}<span class="caret" aria-hidden="true">\u25BE</span>`;
      btn.title = `Display: ${VIEW_NAME[v]}. Click to choose Table, Boards or Windows`;
      btn.setAttribute('aria-label', `Display: ${VIEW_NAME[v]}`);
      for (const b of items) b.setAttribute('aria-checked', String(b.dataset.view === v));
    },
    get isOpen() { return !list.hidden; },
  };
}
