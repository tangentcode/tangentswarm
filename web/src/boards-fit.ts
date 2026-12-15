// tangentswarm #627: keep the horizontal scrollbar of the boards on screen.
// #boards scrolls on its own, in both directions. Its height is the visible area below its top,
// minus the events panel when that panel is open. So its bottom edge, where the browser draws
// the horizontal scrollbar, is at the bottom of the window or just above the events panel.

// The smallest height. In a very short window the page scrolls instead.
export const BOARDS_MIN_H = 160

// The height for the boards: from its top (in page coordinates) to the bottom of the window,
// less the events panel height.
export function boardsHeight(viewH: number, top: number, dockH: number, min = BOARDS_MIN_H): number {
  return Math.max(min, Math.floor(viewH - top - dockH))
}

// Set the max height of el. Does nothing while el is hidden. Gives the height it set, or null.
export function fitBoards(el: HTMLElement, dock: HTMLElement | null, win: Window = window): number | null {
  if (!el.isConnected || el.closest('[hidden]')) return null
  const top = el.getBoundingClientRect().top + win.scrollY
  const dockH = dock && !dock.hidden ? dock.getBoundingClientRect().height : 0
  const h = boardsHeight(win.innerHeight, top, dockH)
  const v = `${h}px`
  if (el.style.maxHeight !== v) el.style.maxHeight = v
  return h
}

// Fit el now, and again when the window or one of the watched elements changes size: the parts
// above the boards (they can wrap) and the events panel (open, closed, or resized with its grip).
export function watchBoardsFit(el: HTMLElement, dock: HTMLElement | null, watched: Array<Element | null>, win: Window = window): () => void {
  const fit = () => { fitBoards(el, dock, win) }
  win.addEventListener('resize', fit)
  const RO = (win as unknown as {ResizeObserver?: typeof ResizeObserver}).ResizeObserver
  const ro = RO ? new RO(fit) : null
  for (const w of [...watched, dock]) if (w && ro) ro.observe(w)
  fit()
  return fit
}
