// @vitest-environment node
// tangentswarm #655: the status page opens on the Table, and the pane modal is one entry of the
// browser history: Back closes it, and a close by hand leaves no extra entry behind.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {MODAL_MARK, createModalHistory, isMarked, startView, viewHash, withMark} from './modal-history.ts'

// A history stack like the browser's: back() lands later, with the popstate event.
function fakeHistory(start: any = null) {
  const entries: any[] = [start]
  let at = 0
  const queued: (() => void)[] = []
  let onPop: (state: any) => void = () => {}
  return {
    entries,
    get at() { return at },
    get state() { return entries[at] },
    pushState(data: any) { entries.splice(at + 1); entries.push(data); at += 1 },
    replaceState(data: any) { entries[at] = data },
    back() { queued.push(() => { if (at > 0) { at -= 1; onPop(entries[at]) } }) },
    // the user presses Back: the browser moves at once and sends popstate
    userBack() { at -= 1; onPop(entries[at]) },
    listen(fn: (state: any) => void) { onPop = fn },
    flush() { while (queued.length) queued.shift()!() },
  }
}

function setup(start: any = null) {
  const hist = fakeHistory(start)
  let closes = 0
  const mh = createModalHistory(hist, () => { closes += 1 })
  hist.listen((s) => mh.popped(s))
  return {hist, mh, closes: () => closes}
}

describe('startView', () => {
  it('opens the Table with no hash, and each named view with its hash', () => {
    expect(startView('')).toBe('windows')
    expect(startView('#windows')).toBe('windows')
    expect(startView('#boards')).toBe('boards')
    expect(startView('#table')).toBe('table')
    expect(startView('#nonsense')).toBe('windows')
  })
  it('gives each view its own hash, the Windows view too', () => {
    for (const v of ['windows', 'boards', 'table'] as const) expect(startView(viewHash(v))).toBe(v)
    expect(viewHash('windows')).toBe('#windows')
  })
})

describe('the pane modal in the history', () => {
  it('pushes one entry when it opens, and none when an open modal changes its view', () => {
    const {hist, mh} = setup()
    mh.opened()
    expect(hist.entries.length).toBe(2)
    expect(isMarked(hist.state)).toBe(true)
    mh.opened()   // workersChanged retargets the worker view
    mh.opened()
    expect(hist.entries.length).toBe(2)
  })

  it('closes on Back, one time, and does not move the history again', () => {
    const {hist, mh, closes} = setup()
    mh.opened()
    hist.userBack()
    expect(closes()).toBe(1)
    expect(mh.open).toBe(false)
    expect(hist.at).toBe(0)
    hist.flush()
    expect(hist.at).toBe(0)   // close() asked for no back()
  })

  it('goes back over its entry when closed by hand, and its own popstate does not close again', () => {
    const {hist, mh, closes} = setup()
    mh.opened()
    mh.closedByUser()
    hist.flush()
    expect(hist.at).toBe(0)
    expect(isMarked(hist.state)).toBe(false)
    expect(closes()).toBe(0)
    // a later open and Back takes one tap
    mh.opened()
    expect(hist.at).toBe(1)
    hist.userBack()
    expect(closes()).toBe(1)
    expect(hist.at).toBe(0)
  })

  it('opened again before its back() landed: the late popstate does not close it, and it gets a new entry', () => {
    const {hist, mh, closes} = setup()
    mh.opened()
    mh.closedByUser()
    mh.opened()          // before the popstate of the back()
    expect(hist.entries.length).toBe(2)
    hist.flush()
    expect(closes()).toBe(0)
    expect(mh.open).toBe(true)
    expect(hist.at).toBe(1)
    expect(isMarked(hist.state)).toBe(true)
    hist.userBack()
    expect(closes()).toBe(1)
  })

  it('a second close by hand does not go back twice', () => {
    const {hist, mh} = setup()
    mh.opened()
    mh.closedByUser()
    mh.closedByUser()
    hist.flush()
    expect(hist.at).toBe(0)
  })

  it('a popstate with the modal closed does nothing', () => {
    const {mh, closes} = setup()
    mh.popped(null)
    mh.popped({[MODAL_MARK]: true})
    expect(closes()).toBe(0)
  })

  it('reopened after a reload on its entry: uses that entry, no second one', () => {
    const {hist, mh, closes} = setup({[MODAL_MARK]: true})
    mh.opened()
    expect(hist.entries.length).toBe(1)
    mh.closedByUser()
    hist.flush()
    expect(closes()).toBe(0)
  })

  it('a stale marker with no modal to show is dropped, other state stays', () => {
    const {hist, mh} = setup({[MODAL_MARK]: true, other: 1})
    mh.unmarkStale()
    expect(hist.state).toEqual({other: 1})
    mh.opened()
    expect(hist.entries.length).toBe(2)
  })

  it('withMark keeps other keys', () => {
    expect(withMark({a: 1}, true)).toEqual({a: 1, [MODAL_MARK]: true})
    expect(withMark({[MODAL_MARK]: true}, false)).toBeNull()
    expect(withMark(null, false)).toBeNull()
  })
})

describe('main.ts wiring', () => {
  const main = readFileSync(new URL('./main.ts', import.meta.url), 'utf8')
  it('starts on startView, opens and closes the modal through the history helper', () => {
    expect(main).toContain('showView(startView(location.hash))')
    expect(main).toContain('modalHist.opened()')
    expect(main).toContain('modalHist.closedByUser()')
    expect(main).toMatch(/addEventListener\('popstate', \(e\) => modalHist\.popped\(e\.state\)\)/)
    // the page's own replaceState calls keep the state, so they do not drop the marker
    expect(main).not.toMatch(/history\.replaceState\(null/)
  })
})

describe('the modal layout on a phone', () => {
  const css = readFileSync(new URL('./style.css', import.meta.url), 'utf8')
  it('sizes by the visible area and keeps the head out of the scroll', () => {
    expect(css).toMatch(/max-height: 96vh; max-height: 96dvh/)
    expect(css).toMatch(/\.modal-head \{ flex: none;/)
    const phone = css.slice(css.indexOf('@media (max-width: 700px)'))
    expect(phone).toContain('env(safe-area-inset-top)')
    // the screen width, not the layout viewport that wide page content can stretch
    expect(phone).toMatch(/\.modal \{\s*right: auto; width: 100vw;/)
    expect(css).toMatch(/\.modal-box \{[^}]*min-width: 0;/)
    expect(phone).toMatch(/\.modal-close \{ min-width: 44px; min-height: 44px;/)
  })
})
