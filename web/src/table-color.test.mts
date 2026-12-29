// @vitest-environment node
// tangentswarm #782: the Table view marks get their color from their column, the same scheme for
// issue squares and PR diamonds.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {LEGEND_HTML, buildTable, markTone, tableHtml, tableRows, type Mark} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const R = 'org-one/app'
const issue = (number: number, status: string, extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo: R, number, status, title: `issue ${number}`, url: `https://github.com/${R}/issues/${number}`, state: 'OPEN', labels: [], ...extra})
const pr = (number: number, status: string, closes: string[], extra: Record<string, unknown> = {}) =>
  ({kind: 'pr', repo: R, number, status, title: `pr ${number}`, url: `https://github.com/${R}/pull/${number}`, state: 'OPEN', draft: false, labels: [], closes, ...extra})
const NOW = Date.parse('2026-12-20T00:00:00Z')
const tone = (column: string, offboard?: true) => markTone({column, offboard} as Pick<Mark, 'column' | 'offboard'>)

const css = readFileSync(new URL('./style.css', import.meta.url), 'utf8')
const cssVar = (name: string): string => {
  const m = css.match(new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`))
  if (!m) throw new Error(`no --${name} in style.css`)
  return m[1]
}
// the --mk color of one tone, with var() read from :root
const toneColor = (t: string): string => {
  const m = css.match(new RegExp(`\\.sq\\[data-tone="${t}"\\]\\s*\\{\\s*--mk:\\s*([^;]+);`))
  if (!m) throw new Error(`no rule for tone ${t}`)
  const v = m[1].trim()
  const ref = v.match(/^var\(--([a-z-]+)\)$/)
  return ref ? cssVar(ref[1]) : v
}
const lum = (hex: string): number => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
const contrast = (a: string, b: string): number => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p)
  return (x + 0.05) / (y + 0.05)
}

describe('markTone (#782)', () => {
  it('maps each named column to its tone', () => {
    expect(tone('In Progress')).toBe('active')
    expect(tone('Active')).toBe('active')
    expect(tone('Auto Review')).toBe('review')
    expect(tone('Needs Input')).toBe('human')
    expect(tone('Human Review')).toBe('human')
    expect(tone('Triage')).toBe('human')    // #843
    expect(tone('Discuss')).toBe('human')
    expect(tone('Blocked')).toBe('blocked')
    expect(tone('Merge Queue')).toBe('queue')
    expect(tone('Staging')).toBe('queue')
    expect(tone('Merging')).toBe('queue')
    expect(tone('Ready')).toBe('queue')    // #999: right before Merging, the same purple
    expect(tone('Done')).toBe('done')
    expect(tone('Canceled')).toBe('done')
    expect(tone('Cancelled')).toBe('done')
  })

  it('ignores case and outer spaces in the column name', () => {
    expect(tone('in progress')).toBe('active')
    expect(tone('  MERGE QUEUE ')).toBe('queue')
  })

  it('gives the other columns, an empty column and an unknown column no tone', () => {
    for (const c of ['Inbox', 'Backlog', 'Deferred', 'Worker slot', '', 'Something New'])
      expect(tone(c)).toBe('')
  })

  it('gives a PR on no loaded board no tone: the issue column is not its state', () => {
    expect(tone('In Progress', true)).toBe('')
    expect(tone('Blocked', true)).toBe('')
  })
})

describe('the Table view marks have the tone of their column (#782)', () => {
  const B: Board = {number: 6, key: 'org-one/6', owner: 'org-one', label: 'x', title: 'X',
    columns: ['Backlog', 'In Progress', 'Needs Input', 'Auto Review', 'Blocked', 'Merge Queue', 'Staging', 'Human Review', 'Ready', 'Done'],
    cards: [
      issue(1, 'In Progress'),
      pr(2, 'Auto Review', [`${R}#1`]),
      pr(3, 'Merge Queue', [`${R}#1`], {draft: true}),
      pr(4, 'Blocked', [`${R}#1`]),
      issue(5, 'Needs Input'),
      pr(6, 'Human Review', [`${R}#5`]),
      issue(7, 'Backlog'),
      pr(8, 'Staging', [`${R}#7`]),
      issue(9, 'Ready', {closedBy: [{ref: 'org-one/other#3', title: 'x', url: '', draft: false}]}),
    ]}
  const t = buildTable([B], 'all', false, {now: NOW, hidden: []})
  const h = tableHtml(t)
  const row = (n: number) => h.split('<tr').find((x) => x.includes(`app#${n}`) && x.includes('class="sq'))!

  it('colors the issue square and each PR diamond by its own column', () => {
    const r1 = row(1)
    expect(r1).toMatch(/class="sq issue" data-tone="active"/)
    expect(r1).toMatch(/class="sq pr" data-tone="review"/)
    expect(r1).toMatch(/class="sq pr" data-tone="blocked"/)
    const r5 = row(5)
    expect(r5).toMatch(/class="sq issue" data-tone="human"/)
    expect(r5).toMatch(/class="sq pr" data-tone="human"/)
  })

  it('draws a ticket in Triage or Discuss gold, and its legend says so (#843)', () => {
    const b: Board = {...B, columns: ['Triage', 'Discuss', 'Backlog'], cards: [issue(1, 'Triage'), issue(2, 'Discuss'), issue(3, 'Backlog')]}
    const out = tableHtml(buildTable([b], 'all', false, {now: NOW, hidden: []}))
    const square = (n: number) => out.split('<tr').find((x) => x.includes(`app#${n}`) && x.includes('class="sq'))!
    expect(square(1)).toMatch(/class="sq issue" data-tone="human"/)
    expect(square(2)).toMatch(/class="sq issue" data-tone="human"/)
    expect(square(3)).toMatch(/class="sq issue" title=/)
    expect(LEGEND_HTML).toContain('data-tone="human"></span> Triage, Discuss, Needs Input, Human Review <')
  })

  it('keeps the hollow draft diamond and gives it the tone of its column', () => {
    expect(row(1)).toMatch(/class="sq pr draft" data-tone="queue"/)
  })

  it('draws a mark in another column with no tone', () => {
    const r7 = row(7)
    expect(r7).toMatch(/class="sq issue" title=/)
    expect(r7).toMatch(/class="sq pr" data-tone="queue"/)
  })

  it('keeps the dashed mark of a PR on no loaded board, with no tone', () => {
    const rows = tableRows([B], () => true, 7, NOW)
    const off = rows.find((r) => r.number === 9)!.marks.find((m) => m.offboard)
    expect(off).toBeDefined()
    expect(row(9)).toMatch(/class="sq pr offboard" title=/)
  })

  it('keeps the move cue next to the tone (#642)', () => {
    const hc = tableHtml(t, (m) => (m.number === 1 ? {tip: 'moved'} : null))
    expect(hc).toMatch(/class="sq issue moved" data-tone="active"/)
  })

  it('the legend shows every tone', () => {
    for (const k of ['active', 'review', 'human', 'blocked', 'queue', 'done'])
      expect(LEGEND_HTML).toContain(`data-tone="${k}"`)
  })
})

describe('the mark colors in style.css (#782)', () => {
  it('uses the green, blue, gold and red of the page for the tones', () => {
    expect(toneColor('active')).toBe(cssVar('working'))
    expect(toneColor('review')).toBe(cssVar('program'))
    expect(toneColor('human')).toBe(cssVar('idle'))
    expect(toneColor('blocked')).toBe(cssVar('error'))
  })

  it('gives each tone its own color', () => {
    const all = ['active', 'review', 'human', 'blocked', 'queue', 'done'].map(toneColor)
    expect(new Set(all.map((c) => c.toLowerCase())).size).toBe(all.length)
    expect(all).not.toContain(cssVar('muted'))
  })

  it('fills and outlines the marks with the tone color, so a draft or dashed mark has it too', () => {
    expect(css).toMatch(/\.sq \{ --mk: var\(--muted\);/)
    expect(css).toMatch(/\.sq\.issue \{ background: var\(--mk\);/)
    expect(css).toMatch(/\.sq\.pr \{ background: var\(--mk\);/)
    expect(css).toMatch(/\.sq\.pr\.draft \{ background: transparent; border: 2px solid var\(--mk\); \}/)
    expect(css).toMatch(/\.sq\.pr\.offboard \{ background: transparent; border: 2px dashed var\(--mk\); \}/)
  })

  it('has 3:1 contrast for each tone on the even, odd and hovered cells', () => {
    const cells = [cssVar('bg'), '#171b24', '#222838']
    for (const c of cells) expect(css).toContain(c)
    for (const k of ['active', 'review', 'human', 'blocked', 'queue', 'done', 'muted']) {
      const fg = k === 'muted' ? cssVar('muted') : toneColor(k)
      for (const c of cells) expect(contrast(fg, c), `${k} on ${c}`).toBeGreaterThanOrEqual(3)
    }
  })
})
