// The start view and the Back button of the pane modal (tangentswarm #655).
//
// startView(hash): the view for the URL hash. No hash (or an unknown one) opens Windows (#962).
// viewHash(v): the hash of a view; each view has one, so a switch always writes it.
//
// createModalHistory(hist, close): the pane modal (#pane-modal) as one browser history entry.
// - opened(): the modal opens. From a closed modal it pushes one entry with a marker. An open
//   modal that only changes its view (a worker retarget) pushes nothing.
// - closedByUser(): the close button, a backdrop click or Escape closed the modal. It goes back
//   over our entry, so a later Back does not need two taps.
// - popped(state): the popstate event. Back from our entry closes the modal with close(); that
//   close does not touch the history again. The popstate of our own back() is ignored.
// The URL of the pushed entry is the current URL, so the view hash (#table, #boards, #windows)
// stays as it is.
export const VIEWS = ['table', 'boards', 'windows'] as const;
export type View = (typeof VIEWS)[number];
export const MODAL_MARK = 'swarmPaneModal';

export function startView(hash: string): View {
  const v = (hash || '').replace(/^#/, '');
  return (VIEWS as readonly string[]).includes(v) ? (v as View) : 'windows';
}

export function viewHash(v: View): string {
  return `#${v}`;
}

export interface HistoryLike {
  readonly state: any;
  pushState(data: any, unused: string, url?: string | null): void;
  replaceState(data: any, unused: string, url?: string | null): void;
  back(): void;
}

export function isMarked(state: any): boolean {
  return !!(state && typeof state === 'object' && state[MODAL_MARK]);
}

// A copy of the state with our marker set (on) or removed (off). Other keys stay.
export function withMark(state: any, on: boolean): any {
  const base = state && typeof state === 'object' ? { ...state } : {};
  if (on) base[MODAL_MARK] = true;
  else delete base[MODAL_MARK];
  return Object.keys(base).length ? base : null;
}

export function createModalHistory(hist: HistoryLike, close: () => void) {
  let open = false;
  let pendingBacks = 0;    // our own back() calls whose popstate has not come yet

  function push() {
    hist.pushState(withMark(hist.state, true), '');
  }

  return {
    get open() { return open; },
    opened() {
      if (open) return;            // a new view in an open modal: no new entry
      open = true;
      // A back() of ours is still on its way: popped() pushes the new entry when it lands.
      if (pendingBacks > 0) return;
      // A reload with the modal open keeps our entry: use it, do not stack a second one.
      if (!isMarked(hist.state)) push();
    },
    closedByUser() {
      if (!open) return;
      open = false;
      if (pendingBacks === 0 && isMarked(hist.state)) {
        pendingBacks += 1;
        hist.back();
      }
    },
    popped(state: any) {
      if (pendingBacks > 0) {
        pendingBacks -= 1;
        // The modal was opened again before our back() landed: it gets its entry now.
        if (open && pendingBacks === 0 && !isMarked(state)) push();
        return;
      }
      if (open && !isMarked(state)) {
        open = false;
        close();
      }
    },
    // A page that starts on our entry with no modal to show (a reload by hand): drop the marker,
    // so the entry is a plain one and the next modal pushes its own.
    unmarkStale() {
      if (!open && isMarked(hist.state)) hist.replaceState(withMark(hist.state, false), '');
    },
  };
}
