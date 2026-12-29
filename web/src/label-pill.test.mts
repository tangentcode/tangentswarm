// tangentswarm #871: every GitHub label shows as a pill; an unknown label has the plain style.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {isFrozen, labelClass, labelHtml, mergeLabels} from './label-pill.ts'
import {DEFAULT_OPTS, buildTable, clickLabel, labelPillsHtml, tableHtml} from './table-view.ts'
import {chipHtml, chipOf} from './petri-board.ts'
import type {Board} from './board-lanes.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')
const R = 'tangentcode/tangentswarm'
const issue = (number: number, labels: string[]) =>
  ({kind: 'issue', repo: R, number, status: 'Active', title: `issue ${number}`, url: `https://github.com/${R}/issues/${number}`, state: 'OPEN', labels})
const pr = (number: number, labels: string[], closes: string[]) =>
  ({kind: 'pr', repo: R, number, status: 'Active', title: `pr ${number}`, url: `https://github.com/${R}/pull/${number}`, state: 'OPEN', labels, closes})
const board = (...cards: unknown[]): Board =>
  ({number: 6, key: 'tangentcode/6', owner: 'tangentcode', label: 'meth', title: 'meth', columns: ['Active', 'Done'], cards} as unknown as Board)
const table = (b: Board, o = {}) => buildTable([b], 'all', false, {...DEFAULT_OPTS, hidden: [], ...o})

describe('the pill of a label', () => {
  it('gives the special labels their color class, in any case, and style.css has each color', () => {
    for (const l of ['fast-track', 'human-review', 'slow-track', 'blocked']) {
      expect(labelClass(l)).toBe(`lbl lbl-${l}`)
      expect(labelClass(l.toUpperCase())).toBe(`lbl lbl-${l}`)
      expect(src('style.css')).toContain(`.lbl-${l} {`)
    }
  })

  it('gives any other label the plain class only: no word of its name is a class', () => {
    for (const l of ['bug', 'good first issue', 'x off solo', 'fast track', '"><b>']) expect(labelClass(l)).toBe('lbl')
  })

  it('escapes the name', () => {
    expect(labelHtml('<img src=x> "q"')).toBe('<span class="lbl" title="&lt;img src=x&gt; &quot;q&quot;">&lt;img src=x&gt; &quot;q&quot;</span>')
  })

  it('draws the cards of the Boards view too', () => {
    expect(src('main.ts')).toContain('(c.labels || []).map(labelHtml)')
  })
})

// tangentswarm #993: the colors of the track labels, and the frozen cards of Backlog.
describe('the label colors', () => {
  const css = src('style.css')
  const rule = (sel: string) => css.split('\n').find((l) => l.startsWith(`${sel} {`)) || ''
  const value = (name: string) => css.match(new RegExp(`--${name}: (#[0-9a-f]{6});`))![1]
  const light = (hex: string) => [1, 3, 5].reduce((n, i) => n + parseInt(hex.slice(i, i + 2), 16), 0)

  it('gives each special label its color', () => {
    for (const [l, v] of [['fast-track', 'working'], ['human-review', 'idle'], ['slow-track', 'frozen'], ['blocked', 'error']]) {
      expect(rule(`.lbl-${l}`)).toContain(`background: var(--${v}); border-color: var(--${v});`)
    }
  })

  it('uses for Human Review the gold of the Human Review column', () => {
    expect(css).toContain('.sq[data-tone="human"] { --mk: var(--idle); }')
  })

  it('has a slow-track cyan that is lighter than the blue', () => {
    const hex = value('frozen')
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
    expect(Math.min(g, b)).toBeGreaterThan(r)
    expect(light(hex)).toBeGreaterThan(light(value('program')))
  })

  it('keeps any other label gray', () => {
    expect(rule('.lbl')).toContain('color: var(--muted)')
    expect(css.match(/^\.lbl-[a-z-]+/gm)!.sort()).toEqual(['.lbl-blocked', '.lbl-fast-track', '.lbl-human-review', '.lbl-slow-track'])
  })
})

describe('a frozen card', () => {
  it('is a slow-track card in Backlog, with each spelling that the swarm reads', () => {
    for (const l of ['slow-track', 'Slow-Track', 'slow track', 'slow_track', 'slowtrack', ' slow-track ']) {
      expect(isFrozen({status: 'Backlog', labels: ['bug', l]})).toBe(true)
    }
  })

  it('is no card in another column, with another label, or with no labels', () => {
    for (const status of ['Active', 'In Progress', 'Human Review', 'Blocked', 'Done', '', null]) expect(isFrozen({status, labels: ['slow-track']})).toBe(false)
    for (const labels of [['fast-track'], ['blocked'], ['not slow-track'], [], null, undefined]) expect(isFrozen({status: 'Backlog', labels})).toBe(false)
  })

  it('gets the tint on the Boards view, and style.css has it', () => {
    expect(src('main.ts')).toContain("${isFrozen(c) ? ' frozen' : ''}")
    expect(src('style.css')).toMatch(/\.kcard\.frozen \{ --muted: #[0-9a-f]{6}; background: color-mix\(in srgb, var\(--frozen\)/)
  })

  it('keeps its tint when the move cue ends', () => {
    const cue = src('style.css').match(/@keyframes kcard-moved \{[\s\S]*?\n\}/)![0]
    expect(cue.match(/100% \{[^}]*\}/)![0]).not.toContain('background')
  })
})

describe('the Table view', () => {
  it('shows an arbitrary label in the row and as a filter pill that works', () => {
    const b = board(issue(1, ['good first issue', 'blocked']), issue(2, ['x off']))
    const t = table(b)
    expect(tableHtml(t)).toContain('<span class="lbl" title="good first issue">good first issue</span><span class="lbl lbl-blocked"')
    expect(labelPillsHtml(t)).toContain('<button type="button" class="lbl tv-lpill" data-label="x off" aria-pressed="true"')
    const hid = table(b, clickLabel({...DEFAULT_OPTS, hidden: []}, 'good first issue'))
    expect(hid.groups.flatMap((g) => g.rows.map((r) => r.number))).toEqual([2])
  })

  it('shows the labels of a PR in the row of its issue, each label once', () => {
    const cards = [issue(1, ['bug', 'Blocked']), pr(9, ['blocked', 'needs docs'], [`${R}#1`])]
    const t = table(board(...cards))
    expect(t.groups.flatMap((g) => g.rows.map((r) => r.labels))).toEqual([['bug', 'Blocked', 'needs docs']])
    expect(cards[0].labels).toEqual(['bug', 'Blocked'])   // the card itself is not changed
  })

  it('shows the labels of a PR with its own row', () => {
    expect(tableHtml(table(board(pr(9, ['needs docs'], []))))).toContain('>needs docs</span>')
  })
})

it('mergeLabels keeps the order and ignores case', () => {
  expect(mergeLabels(['a', 'B'], ['b', 'c', 'C'])).toEqual(['a', 'B', 'c'])
})

it('a Petri net chip lists every label in its tooltip', () => {
  expect(chipHtml(chipOf(issue(1, ['bug', '<x>'])))).toContain('issue 1\nLabels: bug, &lt;x&gt;"')
  expect(chipHtml(chipOf(issue(1, [])))).not.toContain('Labels:')
})
