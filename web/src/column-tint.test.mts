// @vitest-environment node
// tangentswarm #999: the background of each column leans a little toward the color of its cards.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {buildTable, tableHtml} from './table-view.ts'
import {statusTone, toneAttr} from './status-tone.ts'
import type {Board} from './board-lanes.ts'

const read = (f: string) => readFileSync(new URL(f, import.meta.url), 'utf8')
const css = read('./style.css').replace(/\/\*[\s\S]*?\*\//g, '')
const TONES = ['active', 'review', 'human', 'blocked', 'queue']
const GRAY = ['Backlog', 'Inbox', 'Deferred', 'Something New']

type Rgb = number[]
const rgb = (hex: string): Rgb => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const cssVar = (name: string): string => css.match(new RegExp(`--${name}:\\s*([^;]+);`))![1].trim()
const color = (v: string): Rgb => rgb(v.startsWith('var(') ? cssVar(v.slice(6, -1)) : v)
// the declarations of the rule with exactly this selector (in a list of selectors too)
const rule = (sel: string): string => {
  const hit = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter((m) => m[1].split(',').some((s) => s.trim() === sel))
  if (!hit.length) throw new Error(`no rule ${sel}`)
  return hit.map((m) => m[2]).join(';')
}
const lum = (c: Rgb): number => {
  const [r, g, b] = c.map((x) => x / 255).map((x) => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
const contrast = (a: Rgb, b: Rgb): number => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p)
  return (x + 0.05) / (y + 0.05)
}

// every column background: its selector, and the element that has the tone
const SURFACES = [
  {name: 'Boards column', sel: '.kcol', on: '.kcol'},
  {name: 'even cell', sel: '.tv-table td.cell', on: '.tv-table .cell'},
  {name: 'odd cell', sel: '.tv-table td.cell.odd', on: '.tv-table .cell'},
  {name: 'even head', sel: '.tv-table thead th.col::before', on: '.tv-table .col'},
  {name: 'odd head', sel: '.tv-table thead th.col.odd::before', on: '.tv-table .col'},
]
const pct = parseFloat(cssVar('tint-pct')) / 100
const baseOf = (sel: string): string => {
  const m = rule(sel).match(/background(?:-color)?: color-mix\(in srgb, var\(--col-tint, (var\(--[a-z]+\)|#[0-9a-f]{6})\) var\(--tint-pct\), (var\(--[a-z]+\)|#[0-9a-f]{6})\)/)
  if (!m) throw new Error(`${sel} has no tinted background`)
  expect(m[1]).toBe(m[2])   // with no tone the color is mixed with itself: no change
  return m[2]
}
const tintOf = (on: string, tone: string): string => rule(`${on}[data-tone="${tone}"]`).match(/--col-tint:\s*([^;]+);/)![1]
const mixed = (base: Rgb, tint: Rgb): Rgb => base.map((b, i) => b * (1 - pct) + tint[i] * pct)

describe('the tone of a column background (#999)', () => {
  it('is the tone of its cards, and Ready is as Merging', () => {
    expect(toneAttr('In Progress')).toBe(' data-tone="active"')
    expect(toneAttr('Merging')).toBe(' data-tone="queue"')
    expect(toneAttr('Ready')).toBe(toneAttr('Merging'))
    for (const c of GRAY) expect(toneAttr(c)).toBe('')
  })

  it('is on each head and each cell of the Table view', () => {
    const columns = [...GRAY, 'In Progress', 'Auto Review', 'Needs Input', 'Blocked', 'Merging', 'Ready', 'Done']
    const cards = columns.map((status, i) => ({kind: 'issue', repo: 'o/r', number: i + 1, status, title: 't', url: '', state: 'OPEN', labels: []}))
    const board = {number: 6, key: 'o/6', owner: 'o', label: 'x', title: 'X', columns, cards} as unknown as Board
    const t = buildTable([board], 'all', false, {now: Date.parse('2026-12-29T00:00:00Z'), hidden: []})
    const h = tableHtml(t)
    const tones = (tag: string, cls: string) => [...h.matchAll(new RegExp(`<${tag} class="${cls}[ "][^>]*>`, 'g'))]
      .map((m) => (m[0].match(/data-tone="(\w+)"/) || ['', ''])[1])
    const want = t.columns.map(statusTone)
    expect(want).toContain('queue')
    expect(tones('th', 'col')).toEqual(want)
    const cells = tones('td', 'cell')
    expect(cells.length).toBeGreaterThan(0)
    expect(cells.length % want.length).toBe(0)
    cells.forEach((c, i) => expect(c).toBe(want[i % want.length]))
  })

  it('is on each column of the Boards view: one board, lanes and merged', () => {
    const divs = [...read('./main.ts').matchAll(/<div class="(?:kcol|\$\{h\.cls\})[^>]*>/g)].map((m) => m[0])
    expect(divs).toHaveLength(4)
    for (const d of divs) expect(d).toMatch(/\$\{toneAttr\((?:h\.)?col\)\}>$/)
  })
})

describe.each(SURFACES)('the tint in style.css: $name (#999)', ({sel, on}) => {
  it('uses the color of the cards of each tone', () => {
    for (const tone of TONES) {
      const mark = rule(`.sq[data-tone="${tone}"]`).match(/--mk:\s*([^;]+);/)![1]
      expect(tintOf(on, tone)).toBe(mark)
    }
  })

  it('leaves Done gray: its cards are gray', () => {
    expect(() => rule(`${on}[data-tone="done"]`)).toThrow()
  })

  it('is visible, stays near black, and keeps the contrast of text and cards', () => {
    const base = color(baseOf(sel))
    for (const tone of TONES) {
      const tint = color(tintOf(on, tone))
      const bg = mixed(base, tint)
      expect(Math.max(...bg.map((x, i) => Math.abs(x - base[i]))), tone).toBeGreaterThanOrEqual(5)
      expect(Math.max(...bg), tone).toBeLessThan(64)
      expect(contrast(color('var(--fg)'), bg), tone).toBeGreaterThanOrEqual(7)
      expect(contrast(color('var(--muted)'), bg), tone).toBeGreaterThanOrEqual(4.5)
      expect(contrast(tint, bg), tone).toBeGreaterThanOrEqual(3)
    }
  })
})

it('keeps the stripes: the odd cells and heads differ from the even ones (#999)', () => {
  expect(color(baseOf('.tv-table td.cell.odd'))).not.toEqual(color(baseOf('.tv-table td.cell')))
  expect(color(baseOf('.tv-table thead th.col.odd::before'))).not.toEqual(color(baseOf('.tv-table thead th.col::before')))
})
