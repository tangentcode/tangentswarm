// tangentswarm #627: the boards area fits the visible window, so its horizontal scrollbar is
// on screen at the bottom of the window, or just above the events panel when it is open.
import {readFileSync} from 'node:fs'
import {dirname, join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {describe, expect, it} from 'vitest'
import {BOARDS_MIN_H, boardsHeight, fitBoards, watchBoardsFit} from './boards-fit.ts'

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'style.css'), 'utf8')

// A fake window: only what boards-fit reads.
function fakeWin(innerHeight: number, scrollY = 0) {
  const handlers: Record<string, Array<() => void>> = {}
  const observed: Element[] = []
  const observers: Array<() => void> = []
  class RO {
    cb: () => void
    constructor(cb: () => void) { this.cb = cb; observers.push(cb) }
    observe(el: Element) { observed.push(el) }
  }
  const win = {
    innerHeight, scrollY, ResizeObserver: RO,
    addEventListener: (t: string, f: () => void) => { (handlers[t] ||= []).push(f) },
  }
  return {win: win as unknown as Window & {innerHeight: number, scrollY: number}, handlers, observed, observers}
}

function boxAt(el: HTMLElement, top: number, height = 0) {
  el.getBoundingClientRect = () => ({top, height, bottom: top + height, left: 0, right: 0, width: 0, x: 0, y: top, toJSON() {}}) as DOMRect
}

function setup(top: number, dockH: number, dockOpen: boolean) {
  const view = document.createElement('section')
  const boards = document.createElement('div')
  view.append(boards)
  const dock = document.createElement('div')
  dock.hidden = !dockOpen
  document.body.append(view, dock)
  boxAt(boards, top)
  boxAt(dock, 0, dockH)
  return {view, boards, dock}
}

describe('boardsHeight', () => {
  it('is the window height below the top of the boards', () => {
    expect(boardsHeight(1000, 200, 0)).toBe(800)
  })
  it('leaves out the events panel', () => {
    expect(boardsHeight(1000, 200, 300)).toBe(500)
  })
  it('never goes below the minimum, so a short window scrolls the page', () => {
    expect(boardsHeight(400, 300, 300)).toBe(BOARDS_MIN_H)
    expect(boardsHeight(400, 300, 300, 50)).toBe(50)
  })
})

describe('fitBoards', () => {
  it('sets the max height so the bottom edge (the scrollbar) is at the bottom of the window', () => {
    const {win} = fakeWin(900)
    const {boards, dock} = setup(150, 0, false)
    expect(fitBoards(boards, dock, win)).toBe(900 - 150)
    expect(boards.style.maxHeight).toBe(`${900 - 150}px`)
  })

  it('puts the bottom edge just above the open events panel', () => {
    const {win} = fakeWin(900)
    const {boards, dock} = setup(150, 320, true)
    expect(fitBoards(boards, dock, win)).toBe(900 - 150 - 320)
  })

  it('ignores a closed events panel', () => {
    const {win} = fakeWin(900)
    const {boards, dock} = setup(150, 320, false)
    expect(fitBoards(boards, dock, win)).toBe(900 - 150)
  })

  it('uses the top in page coordinates, so a scrolled page gives the same height', () => {
    const {win} = fakeWin(900, 100)
    const {boards, dock} = setup(150 - 100, 0, false)
    expect(fitBoards(boards, dock, win)).toBe(900 - 150)
  })

  it('does nothing while the boards view is hidden', () => {
    const {win} = fakeWin(900)
    const {view, boards, dock} = setup(150, 0, false)
    view.hidden = true
    expect(fitBoards(boards, dock, win)).toBeNull()
    expect(boards.style.maxHeight).toBe('')
  })
})

describe('watchBoardsFit', () => {
  it('fits at once, and again on a window resize', () => {
    const {win, handlers} = fakeWin(900)
    const {boards, dock} = setup(150, 0, false)
    watchBoardsFit(boards, dock, [], win)
    expect(boards.style.maxHeight).toBe('750px')
    win.innerHeight = 700
    for (const f of handlers.resize) f()
    expect(boards.style.maxHeight).toBe('550px')
  })

  it('fits again when the events panel is resized with its grip', () => {
    const {win, observed, observers} = fakeWin(900)
    const {boards, dock} = setup(150, 200, true)
    const above = document.createElement('header')
    watchBoardsFit(boards, dock, [above, null], win)
    expect(observed).toContain(dock)
    expect(observed).toContain(above)
    expect(boards.style.maxHeight).toBe('550px')
    boxAt(dock, 0, 400)
    for (const f of observers) f()
    expect(boards.style.maxHeight).toBe('350px')
  })
})

describe('the boards style', () => {
  const rule = css.match(/#boards\s*\{([^}]*)\}/)![1]
  it('lets #boards scroll in both directions inside its own box', () => {
    expect(rule).toMatch(/overflow:\s*auto/)
    expect(rule).toMatch(/max-height:/)
  })
})
