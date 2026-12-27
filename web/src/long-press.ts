// tangentswarm #696: a long press on a touch screen. A phone has no Ctrl key, so a long press on
// a Table column label does what a Ctrl-click does on a desktop (#666): it adds the column to
// the solo, or takes it out (#882).
//
// Rules:
// - Only a touch or pen press starts the timer. A mouse keeps its plain click and Ctrl-click.
// - The press fires after LONG_PRESS_MS when the finger stays down and moves less than MOVE_PX.
// - A lift, a move past MOVE_PX (a scroll), a pointercancel or a second finger (anywhere on the
//   page) cancels it.
//   The move, lift and cancel are read on the document, so a label that is drawn again during
//   the press does not lose them.
// - After the press fires, the click that follows is stopped, so it does not also hide the rows
//   of the column. A click that does not come in CLICK_WINDOW_MS after the lift is not waited for.
// - The context menu of the label is stopped while a press is pending or has just fired.

export const LONG_PRESS_MS = 450;
export const MOVE_PX = 10;
export const CLICK_WINDOW_MS = 600;

export interface LongPressOpts {
  ms?: number;
  movePx?: number;
  clickWindowMs?: number;
}

export interface LongPress {
  dispose(): void;
}

// Call onLong(el) when a press on an element in root that matches selector is held long enough.
// el is the element where the press started. It can be out of the page when onLong runs (the
// table was drawn again), so read its data, not its place.
export function wireLongPress(
  root: HTMLElement,
  selector: string,
  onLong: (el: HTMLElement) => void,
  opts: LongPressOpts = {},
): LongPress {
  const ms = opts.ms ?? LONG_PRESS_MS;
  const movePx = opts.movePx ?? MOVE_PX;
  const clickWindowMs = opts.clickWindowMs ?? CLICK_WINDOW_MS;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pointerId: number | null = null;
  let startX = 0;
  let startY = 0;
  let fired = false;        // the press of the current gesture fired
  let eatClick = false;     // stop the next click
  let eatTimer: ReturnType<typeof setTimeout> | null = null;

  const stopTimer = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  };
  const stopEat = () => {
    if (eatTimer !== null) clearTimeout(eatTimer);
    eatTimer = null;
    eatClick = false;
  };
  // The gesture ended. When the press fired, stop a click that comes soon after the lift.
  const end = () => {
    stopTimer();
    pointerId = null;
    if (fired) {
      fired = false;
      if (eatTimer !== null) clearTimeout(eatTimer);
      eatTimer = setTimeout(stopEat, clickWindowMs);
    }
  };

  const onDown = (e: PointerEvent) => {
    // A second finger (a pinch) cancels a pending press.
    if (pointerId !== null && timer !== null) { stopTimer(); pointerId = null; return; }
    // A gesture whose lift never came to us: end it before this one starts.
    if (pointerId !== null) end();
    stopEat();   // a new gesture: a stale flag must not eat its click
    if (e.pointerType === 'mouse') return;
    const el = (e.target as Element | null)?.closest?.(selector) as HTMLElement | null;
    if (!el || !root.contains(el)) return;
    pointerId = e.pointerId;
    startX = e.clientX;
    startY = e.clientY;
    fired = false;
    timer = setTimeout(() => {
      timer = null;
      fired = true;
      eatClick = true;
      onLong(el);
    }, ms);
  };
  const onMove = (e: PointerEvent) => {
    if (e.pointerId !== pointerId || timer === null) return;
    if (Math.hypot(e.clientX - startX, e.clientY - startY) > movePx) { stopTimer(); pointerId = null; }
  };
  const onUp = (e: PointerEvent) => {
    if (e.pointerId === pointerId) end();
  };
  // The capture phase on root runs before the click handlers of root itself.
  const onClick = (e: Event) => {
    if (!eatClick) return;
    stopEat();
    e.preventDefault();
    e.stopImmediatePropagation();
  };
  const onMenu = (e: Event) => {
    if (timer !== null || fired || eatClick) e.preventDefault();
  };

  // The move, lift and cancel are on the document: the label can be drawn again, or the finger
  // can leave root, during the press.
  // The down is on the document too: a second finger outside root must cancel a pending press.
  // Only a down on a label in root starts a press (onDown checks it).
  const doc = root.ownerDocument;
  doc.addEventListener('pointerdown', onDown as EventListener);
  doc.addEventListener('pointermove', onMove as EventListener);
  doc.addEventListener('pointerup', onUp as EventListener);
  doc.addEventListener('pointercancel', onUp as EventListener);
  root.addEventListener('click', onClick, true);
  root.addEventListener('contextmenu', onMenu);
  return {
    dispose() {
      stopTimer();
      stopEat();
      doc.removeEventListener('pointerdown', onDown as EventListener);
      doc.removeEventListener('pointermove', onMove as EventListener);
      doc.removeEventListener('pointerup', onUp as EventListener);
      doc.removeEventListener('pointercancel', onUp as EventListener);
      root.removeEventListener('click', onClick, true);
      root.removeEventListener('contextmenu', onMenu);
    },
  };
}
