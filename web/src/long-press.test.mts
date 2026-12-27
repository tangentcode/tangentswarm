// tangentswarm #696: a long press on a Table column label on a phone solos it, or ends the solo,
// like a Ctrl-click or Cmd-click on a desktop (#666).
import {readFileSync} from 'node:fs'
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest'
import {CLICK_WINDOW_MS, LONG_PRESS_MS, MOVE_PX, wireLongPress, type LongPress} from './long-press.ts'
import {LEGEND_HTML, clickSolo, toggleHidden, DEFAULT_OPTS, type TableOpts} from './table-view.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')

// A small copy of the Table view: a head with two column labels and the handlers of main.ts
// (the long press, then the click: Ctrl-click solos, a plain click hides the rows).
function setup() {
  document.body.innerHTML = `<div id="table-view"><table><thead><tr>
    <th class="col" data-col="Active"><div class="rot">Active</div></th>
    <th class="col" data-col="Triage"><div class="rot">Triage</div></th>
    <th data-sort="id">ID</th></tr></thead></table></div>`
  const root = document.querySelector('#table-view') as HTMLElement
  const st = {solo: [] as string[], opts: {...DEFAULT_OPTS, hidden: []} as TableOpts, redraws: 0}
  const redraw = () => {   // main.ts draws the table again: the old heads leave the page
    st.redraws++
    root.innerHTML = root.innerHTML
  }
  lp = wireLongPress(root, 'th[data-col]', (th) => { st.solo = clickSolo(st.solo, th.dataset.col!); redraw() })
  root.addEventListener('click', (e) => {
    const col = (e.target as Element).closest('th[data-col]') as HTMLElement | null
    if (col && (e.ctrlKey || e.metaKey)) { st.solo = clickSolo(st.solo, col.dataset.col!); redraw(); return }
    if (col) { st.opts = toggleHidden(st.opts, col.dataset.col!); redraw() }
  })
  const head = (c: string) => root.querySelector(`th[data-col="${c}"] .rot`) as HTMLElement
  return {root, st, head}
}

let lp: LongPress | null = null
let nextId = 1
const ptr = (el: Element, type: string, init: PointerEventInit = {}) =>
  el.dispatchEvent(new PointerEvent(type, {bubbles: true, cancelable: true, pointerType: 'touch', ...init}))
const click = (el: Element, init: MouseEventInit = {}) =>
  el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, ...init}))
const menu = (el: Element) => {
  const e = new MouseEvent('contextmenu', {bubbles: true, cancelable: true})
  el.dispatchEvent(e)
  return e.defaultPrevented
}
// A touch: down, hold for ms, then up and the click that the browser sends after it. The lift
// and the click go to the label that is in the page then: a long press draws the table again.
function tap(get: () => Element, ms: number, init: PointerEventInit = {}) {
  const pointerId = nextId++
  ptr(get(), 'pointerdown', {pointerId, clientX: 50, clientY: 50, ...init})
  vi.advanceTimersByTime(ms)
  ptr(get(), 'pointerup', {pointerId, clientX: 50, clientY: 50, ...init})
  click(get())
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { lp?.dispose(); lp = null; vi.useRealTimers() })

describe('a long press on a column label (#696)', () => {
  it('solos the column, and a second long press on it ends the solo', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual(['Active'])
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual([])
  })

  it('adds another column to the solo, and a long press on one of them takes only it out (#882)', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    tap(() => head('Triage'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual(['Active', 'Triage'])
    expect(st.opts.hidden).toEqual([])
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual(['Triage'])
  })

  it('fires while the finger is still down, not at the lift', () => {
    const {st, head} = setup()
    ptr(head('Active'), 'pointerdown', {pointerId: 99, clientX: 5, clientY: 5})
    vi.advanceTimersByTime(LONG_PRESS_MS - 1)
    expect(st.solo).toEqual([])
    vi.advanceTimersByTime(2)
    expect(st.solo).toEqual(['Active'])
  })

  it('stops the click after it, so the rows of the column are not also hidden', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.opts.hidden).toEqual([])
    expect(st.redraws).toBe(1)
  })

  it('stops only that one click: the next tap hides the rows again', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    tap(() => head('Triage'), 50)
    expect(st.opts.hidden).toEqual(['triage'])
  })

  it('does not wait for a click that never comes: a later click works', () => {
    const {st, root, head} = setup()
    const pointerId = nextId++
    ptr(head('Active'), 'pointerdown', {pointerId, clientX: 5, clientY: 5})
    vi.advanceTimersByTime(LONG_PRESS_MS + 10)
    ptr(head('Active'), 'pointerup', {pointerId, clientX: 5, clientY: 5})   // no click from the browser
    vi.advanceTimersByTime(CLICK_WINDOW_MS + 1)
    click(head('Triage'))                                                     // a click from a keyboard
    expect(st.opts.hidden).toEqual(['triage'])
    expect(root).toBeTruthy()
  })

  it('stops the context menu while it is pending and after it fired, but not otherwise', () => {
    const {head} = setup()
    expect(menu(head('Active'))).toBe(false)
    const pointerId = nextId++
    ptr(head('Active'), 'pointerdown', {pointerId, clientX: 5, clientY: 5})
    vi.advanceTimersByTime(100)
    expect(menu(head('Active'))).toBe(true)
    vi.advanceTimersByTime(LONG_PRESS_MS)
    expect(menu(head('Active'))).toBe(true)
  })
})

describe('what cancels a long press (#696)', () => {
  it('a short tap: the plain click hides the rows, no solo', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS - 100)
    vi.advanceTimersByTime(LONG_PRESS_MS * 2)
    expect(st.solo).toEqual([])
    expect(st.opts.hidden).toEqual(['active'])
  })

  it('a move past the scroll limit', () => {
    const {st, head} = setup()
    const pointerId = nextId++
    ptr(head('Active'), 'pointerdown', {pointerId, clientX: 50, clientY: 50})
    ptr(head('Active'), 'pointermove', {pointerId, clientX: 50, clientY: 50 + MOVE_PX + 1})
    vi.advanceTimersByTime(LONG_PRESS_MS * 2)
    expect(st.solo).toEqual([])
  })

  it('not a small move inside the limit', () => {
    const {st, head} = setup()
    const pointerId = nextId++
    ptr(head('Active'), 'pointerdown', {pointerId, clientX: 50, clientY: 50})
    ptr(head('Active'), 'pointermove', {pointerId, clientX: 50 + MOVE_PX - 2, clientY: 50})
    vi.advanceTimersByTime(LONG_PRESS_MS + 10)
    expect(st.solo).toEqual(['Active'])
  })

  it('a pointercancel (the browser took the touch for a scroll)', () => {
    const {st, head} = setup()
    const pointerId = nextId++
    ptr(head('Active'), 'pointerdown', {pointerId, clientX: 50, clientY: 50})
    ptr(head('Active'), 'pointercancel', {pointerId})
    vi.advanceTimersByTime(LONG_PRESS_MS * 2)
    expect(st.solo).toEqual([])
  })

  it('a second finger (a pinch)', () => {
    const {st, head} = setup()
    ptr(head('Active'), 'pointerdown', {pointerId: 1, clientX: 50, clientY: 50})
    ptr(head('Triage'), 'pointerdown', {pointerId: 2, clientX: 90, clientY: 50})
    vi.advanceTimersByTime(LONG_PRESS_MS * 2)
    expect(st.solo).toEqual([])
  })

  it('a second finger outside the table (#697 review)', () => {
    const {st, head} = setup()
    const out = document.createElement('div')
    document.body.appendChild(out)
    ptr(head('Active'), 'pointerdown', {pointerId: 51, clientX: 50, clientY: 50})
    ptr(out, 'pointerdown', {pointerId: 52, clientX: 300, clientY: 300})
    vi.advanceTimersByTime(LONG_PRESS_MS * 2)
    expect(st.solo).toEqual([])
  })

  it('a press that starts outside the table never solos, and a later press on a label still works', () => {
    const {st, head} = setup()
    const out = document.createElement('div')
    document.body.appendChild(out)
    tap(() => out, LONG_PRESS_MS + 10)
    expect(st.solo).toEqual([])
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual(['Active'])
  })

  it('stops listening after dispose, on the table and on the document', () => {
    const {st, head} = setup()
    lp!.dispose()
    lp = null
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual([])
    expect(st.opts.hidden).toEqual(['active'])                       // the plain click still works
  })

  it('a move or lift of another pointer does not cancel it', () => {
    const {st, head} = setup()
    ptr(head('Active'), 'pointerdown', {pointerId: 7, clientX: 50, clientY: 50})
    ptr(head('Active'), 'pointermove', {pointerId: 8, clientX: 500, clientY: 500})
    ptr(head('Active'), 'pointerup', {pointerId: 8})
    vi.advanceTimersByTime(LONG_PRESS_MS + 10)
    expect(st.solo).toEqual(['Active'])
  })

  it('a lift that is lost (sent to a label that left the page) does not block the next press', () => {
    const {st, head} = setup()
    const old = head('Active')
    ptr(old, 'pointerdown', {pointerId: 31, clientX: 5, clientY: 5})
    vi.advanceTimersByTime(LONG_PRESS_MS + 10)                       // fires and draws the table again
    ptr(old, 'pointerup', {pointerId: 31})                           // old is out of the page: lost
    expect(st.solo).toEqual(['Active'])
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    expect(st.solo).toEqual([])
  })

  it('a move after the label was drawn again still cancels the press', () => {
    const {st, root, head} = setup()
    ptr(head('Active'), 'pointerdown', {pointerId: 41, clientX: 50, clientY: 50})
    root.innerHTML = root.innerHTML                                  // a push draws the table again
    ptr(head('Active'), 'pointermove', {pointerId: 41, clientX: 50, clientY: 50 + MOVE_PX + 5})
    vi.advanceTimersByTime(LONG_PRESS_MS * 2)
    expect(st.solo).toEqual([])
  })

  it('a press outside a column label never solos', () => {
    const {st, root} = setup()
    tap(() => root.querySelector('th[data-sort]')!, LONG_PRESS_MS + 10)
    expect(st.solo).toEqual([])
  })
})

describe('the mouse keeps its clicks (#666, #696)', () => {
  it('a long mouse press is a plain click: it hides the rows', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS * 2, {pointerType: 'mouse'})
    expect(st.solo).toEqual([])
    expect(st.opts.hidden).toEqual(['active'])
  })

  it('a Ctrl-click or Cmd-click still solos, and a plain click still hides', () => {
    const {st, head} = setup()
    click(head('Active'), {ctrlKey: true})
    expect(st.solo).toEqual(['Active'])
    click(head('Active'), {metaKey: true})
    expect(st.solo).toEqual([])
    click(head('Triage'))
    expect(st.opts.hidden).toEqual(['triage'])
  })

  it('a Ctrl-click right after a long press is not eaten once its click went', () => {
    const {st, head} = setup()
    tap(() => head('Active'), LONG_PRESS_MS + 10)
    click(head('Triage'), {ctrlKey: true})
    expect(st.solo).toEqual(['Active', 'Triage'])
  })
})

describe('the wiring of the page (#696)', () => {
  it('main.ts solos the column on a long press of a column label of the table', () => {
    const main = src('./main.ts')
    expect(main).toContain("wireLongPress(tableEl, 'th[data-col]', (th) => { tableSolo = clickSolo(tableSolo, th.dataset.col); renderBoards(); });")
  })

  it('the help of the Table view and the label tips tell about the long press', () => {
    expect(LEGEND_HTML).toContain('Ctrl-click a column label (long-press on a phone) to show only that column, and more labels to add their columns')
    const tv = src('./table-view.ts')
    expect(tv).toContain("'Long-press, Ctrl-click or Escape to end the focus'")
    expect(tv).toContain("'Ctrl-click (long-press on a phone) to show only this column'")
    expect(tv).toContain('Ctrl-click or long-press a column label to add it or take it out.')
  })

  it('the column labels stop the text selection and the touch callout', () => {
    const css = src('./style.css')
    expect(css).toMatch(/\.tv-table th\.col \{[^}]*user-select: none;[^}]*-webkit-touch-callout: none;/)
  })
})
