// tangentswarm #657: the help key of the Table view is in a popover on a "?" button at the far
// right of the boards bar, not in two lines above the table.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {SHELL_HTML} from './shell.ts'
import {LEGEND_HTML} from './table-view.ts'
import {ICON_LEGEND} from './worker-icon.ts'
import {wireTableHelp} from './table-help.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')

function setup() {
  document.body.innerHTML = SHELL_HTML
  const help = wireTableHelp(document.body, document)
  const wrap = document.querySelector('#table-help-wrap') as HTMLElement
  const btn = document.querySelector('#table-help') as HTMLButtonElement
  const pop = document.querySelector('#table-help-pop') as HTMLElement
  return {help, wrap, btn, pop}
}

const fire = (el: EventTarget, type: string, init: EventInit = {}) =>
  el.dispatchEvent(new Event(type, {bubbles: true, ...init}))

describe('the "?" help button of the Table view', () => {
  // #663: it is the last item of the boards tools, the group that is last in the boards bar and
  // that the Table view moves into its head.
  it('is the last item of the boards bar, with the accessible markup', () => {
    const {btn, wrap} = setup()
    const bar = document.querySelector('.boards-bar') as HTMLElement
    const tools = document.querySelector('#boards-tools') as HTMLElement
    expect(bar.lastElementChild).toBe(tools)
    expect(tools.lastElementChild).toBe(wrap)
    expect(btn.getAttribute('aria-label')).toBe('Table legend and help')
    expect(btn.getAttribute('aria-controls')).toBe('table-help-pop')
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(btn.textContent).toBe('?')
  })

  it('is pushed to the far right, and its popover is right-aligned and over the table', () => {
    const css = src('style.css')
    expect(css).toMatch(/\.tv-help \{[^}]*margin-left: auto/)
    const pop = css.match(/\.tv-help-pop \{([^}]*)\}/)![1]
    expect(pop).toMatch(/position: absolute/)
    expect(pop).toMatch(/right: 0/)
    expect(pop).toMatch(/max-width: min\([^;]*100vw/)
    // over the sticky heads of the table (z-index 2) and the row popover (50)
    expect(Number(pop.match(/z-index: (\d+)/)![1])).toBeGreaterThan(50)
  })

  it('holds the full help key: swatches, worker icons and tips', () => {
    const {pop} = setup()
    expect(pop.innerHTML).toContain(LEGEND_HTML.trim().slice(0, 40))
    for (const cls of ['.sq.issue', '.sq.pr', '.sq.pr.draft', '.sq.pr.offboard', '.wicon']) {
      expect(pop.querySelector(cls), cls).not.toBeNull()
    }
    expect(pop.innerHTML).toContain(ICON_LEGEND.slice(0, 30))
    expect(pop.textContent).toContain('hover a square for its number and column')
    expect(pop.textContent).toContain('click a row for its issue and PRs')
  })

  it('shows only in the Table view, and is hidden at the start', () => {
    const {help, wrap} = setup()
    expect(wrap.hidden).toBe(true)
    help.setShown(true)
    expect(wrap.hidden).toBe(false)
    help.setShown(false)
    expect(wrap.hidden).toBe(true)
  })

  it('opens on hover and closes when the mouse leaves', () => {
    const {help, wrap, btn, pop} = setup()
    help.setShown(true)
    expect(pop.hidden).toBe(true)
    fire(wrap, 'mouseenter', {bubbles: false})
    expect(pop.hidden).toBe(false)
    expect(btn.getAttribute('aria-expanded')).toBe('true')
    fire(wrap, 'mouseleave', {bubbles: false})
    expect(pop.hidden).toBe(true)
    expect(btn.getAttribute('aria-expanded')).toBe('false')
  })

  it('opens on focus and closes when the focus goes out', () => {
    const {help, wrap, pop} = setup()
    help.setShown(true)
    wrap.dispatchEvent(new FocusEvent('focusin', {bubbles: true}))
    expect(pop.hidden).toBe(false)
    wrap.dispatchEvent(new FocusEvent('focusout', {bubbles: true, relatedTarget: document.body}))
    expect(pop.hidden).toBe(true)
  })

  it('a click pins it open; the mouse leaving does not close it; a second click does', () => {
    const {help, wrap, btn, pop} = setup()
    help.setShown(true)
    fire(wrap, 'mouseenter', {bubbles: false})
    btn.click()
    expect(help.pinned).toBe(true)
    expect(pop.hidden).toBe(false)
    fire(wrap, 'mouseleave', {bubbles: false})
    expect(pop.hidden).toBe(false)
    btn.click()
    expect(pop.hidden).toBe(true)
    expect(help.pinned).toBe(false)
  })

  it('a tap with no hover (a phone) opens it', () => {
    const {help, btn, pop} = setup()
    help.setShown(true)
    btn.click()
    expect(pop.hidden).toBe(false)
  })

  it('a click inside the popover keeps it open; a click outside closes it', () => {
    const {help, btn, pop} = setup()
    help.setShown(true)
    btn.click()
    pop.querySelector('.legend')!.dispatchEvent(new MouseEvent('click', {bubbles: true}))
    expect(pop.hidden).toBe(false)
    document.querySelector('#boards-reload')!.dispatchEvent(new MouseEvent('click', {bubbles: true}))
    expect(pop.hidden).toBe(true)
    expect(help.pinned).toBe(false)
  })

  it('Escape closes it', () => {
    const {help, btn, pop} = setup()
    help.setShown(true)
    btn.click()
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))
    expect(pop.hidden).toBe(true)
  })

  it('a change to another view closes it, and it does not open while hidden', () => {
    const {help, wrap, btn, pop} = setup()
    help.setShown(true)
    btn.click()
    help.setShown(false)
    expect(pop.hidden).toBe(true)
    expect(help.isOpen).toBe(false)
    fire(wrap, 'mouseenter', {bubbles: false})
    expect(pop.hidden).toBe(true)
    help.setShown(true)
    expect(pop.hidden).toBe(true)
  })
})

describe('the Table view', () => {
  it('no longer draws the help key above the table', () => {
    const main = src('main.ts')
    expect(main).not.toContain('LEGEND_HTML')
    expect(main).toMatch(/tableHelp\.setShown\(v === 'table'\)/)
  })

  it('has no .legend block in #table-view of the shell', () => {
    document.body.innerHTML = SHELL_HTML
    expect(document.querySelector('#table-view .legend')).toBeNull()
    expect(document.querySelectorAll('.legend').length).toBe(1)
    expect(document.querySelector('.legend')!.closest('#table-help-pop')).not.toBeNull()
  })
})
