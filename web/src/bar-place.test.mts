// tangentswarm #663: the board tabs and the boards tools move into the Table head and back.
import {describe, expect, it} from 'vitest'
import {SHELL_HTML} from './shell.ts'
import {placeBarItems, type BarItems} from './bar-place.ts'
import {DEFAULT_OPTS, buildTable, tableHtml} from './table-view.ts'

const B = {owner: 'o', number: 4, title: 'B', url: '', repos: [], columns: ['Triage', 'Done'], cards: []}

function mount(): {app: HTMLElement, el: BarItems} {
  const app = document.createElement('div')
  app.innerHTML = SHELL_HTML
  const q = (s: string) => app.querySelector(s) as HTMLElement
  return {app, el: {bar: q('.boards-bar'), tabs: q('#board-tabs'), tools: q('#boards-tools'), table: q('#table-view')}}
}
const draw = (el: BarItems) => { el.table.innerHTML = tableHtml(buildTable([B as any], 'all', false, DEFAULT_OPTS)) }

describe('placeBarItems', () => {
  it('moves the tabs and tools into the table head and hides the bar', () => {
    const {el} = mount()
    draw(el)
    expect(placeBarItems(el, true)).toBe(true)
    expect(el.tabs.parentElement!.className).toBe('tv-tabs-slot')
    expect(el.tools.parentElement!.className).toBe('tv-tools-slot')
    expect(el.tools.querySelector('#boards-reload')).not.toBeNull()
    expect(el.bar.hidden).toBe(true)
  })

  it('keeps the same elements and their listeners across a new draw of the table', () => {
    const {el} = mount()
    let clicks = 0
    el.tools.querySelector('#boards-reload')!.addEventListener('click', () => { clicks += 1 })
    const tabs = el.tabs
    for (let i = 0; i < 3; i += 1) {
      placeBarItems(el, false)   // out first, as main.ts does: the draw drops the old head
      draw(el)
      placeBarItems(el, true)
    }
    expect(el.table.querySelectorAll('#board-tabs')).toHaveLength(1)
    expect(el.table.querySelectorAll('#boards-tools')).toHaveLength(1)
    expect(el.table.querySelector('#board-tabs')).toBe(tabs);
    (el.table.querySelector('#boards-reload') as HTMLButtonElement).click()
    expect(clicks).toBe(1)
  })

  it('puts them back in the bar, in order, for the Boards view', () => {
    const {el} = mount()
    draw(el)
    placeBarItems(el, true)
    expect(placeBarItems(el, false)).toBe(false)
    expect(el.bar.hidden).toBe(false)
    expect(el.bar.children[0]).toBe(el.tabs)
    expect(el.bar.children[1]).toBe(el.tools)
    expect(el.table.querySelector('#board-tabs')).toBeNull()
  })

  it('keeps them in the bar while the table has no head yet, so Reload stays reachable', () => {
    const {el} = mount()
    el.table.innerHTML = '<div class="muted pad">Loading</div>'
    expect(placeBarItems(el, true)).toBe(false)
    expect(el.bar.hidden).toBe(false)
    expect(el.tools.parentElement).toBe(el.bar)
  })
})
