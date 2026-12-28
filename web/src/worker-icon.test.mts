// tangentswarm #639: the worker status icon of a Table row and a board card, and the target of
// its worker popup. The index comes from a windows snapshot, as /status/api/windows gives it.
import {readFileSync} from 'node:fs'
import {dirname, join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {describe, expect, it} from 'vitest'
import {ICON_LEGEND, bestWorker, iconHtml, iconState, isNeedsInput, paintIcons, retarget, workerTarget, workersOf} from './worker-icon.ts'
import {buildTable, rowRefs, tableHtml, type Row} from './table-view.ts'
import {cleanState} from './page-state.ts'
import type {Board} from './board-lanes.ts'

const R = 'tangentcode/tangentswarm'
const tk = (number: number, pr?: number) => ({repo: R, number, ...(pr ? {pr: {number: pr}} : {})})
const win = (name: string, state: string, pane: string, ticket: object, extra: Record<string, unknown> = {}) =>
  ({name, state, pane, ticket_info: ticket, ...extra})
const parked = (name: string, key: string, ticket: object) => ({name, key, parked_at: 1, ticket_info: ticket})
const snap = (windows: object[] = [], parkedRows: object[] = []) => ({ok: true, windows, parked: parkedRows})

const ref = (n: number) => `${R}#${n}`

describe('icon state', () => {
  it('says the state of each kind of worker', () => {
    const idx = workersOf(snap([
      win('w1', 'working', '%1', tk(1)), win('w2', 'idle', '%2', tk(2)), win('w3', 'limit', '%3', tk(3)),
      win('w4', 'blocked', '%4', tk(4)), win('w5', 'shell', '%5', tk(5)),
      win('w6', 'shell', '%6', tk(6), {found_session: '0123abcd-0123-4567-89ab-0123456789ab'}),
    ], [parked('w7', 'k7', tk(7))]))
    const cls = (n: number) => iconState(idx, [ref(n)]).cls
    expect([1, 2, 3, 4, 5, 6, 7, 8].map(cls)).toEqual(['working', 'idle', 'limit', 'blocked', 'dead', 'parked', 'parked', 'none'])
    expect(iconState(idx, [ref(8)]).label).toBe('worker: no worker yet')
    // #745: yellow is a Claude idle at its prompt, not one that needs input
    expect(iconState(idx, [ref(2)]).label).toBe('worker: idle at prompt (w2)')
    expect(iconState(idx, [ref(2)]).label).not.toContain('input')
  })

  it('is unknown, not "no worker", while the windows snapshot is not loaded', () => {
    expect(iconState(null, [ref(1)]).cls).toBe('unknown')
  })

  it('says needs input for a card in Needs Input, but a live Claude shows its own state', () => {
    const idx = workersOf(snap([win('w1', 'idle', '%1', tk(1))], [parked('w2', 'k2', tk(2))]))
    expect(iconState(idx, [ref(1)], true).cls).toBe('idle')
    expect(iconState(idx, [ref(2)], true).cls).toBe('input')
    expect(iconState(idx, [ref(3)], true).cls).toBe('input')
    expect(isNeedsInput('Needs Input')).toBe(true)
    expect(isNeedsInput('In Progress')).toBe(false)
  })

  it('takes the best worker of the issue and its PRs: a live PR worker wins over a parked issue', () => {
    const idx = workersOf(snap([win('w9', 'working', '%9', tk(20))], [parked('w8', 'k8', tk(10))]))
    expect(bestWorker(idx, [ref(10), ref(20)])).toMatchObject({kind: 'live', pane: '%9'})
    expect(bestWorker(idx, [ref(10)])).toMatchObject({kind: 'parked', key: 'k8'})
    expect(bestWorker(idx, [ref(30)])).toBeNull()
  })

  it('finds a window by the PR number of its ticket too', () => {
    const idx = workersOf(snap([win('w1', 'working', '%1', tk(5, 6))]))
    expect(iconState(idx, [ref(6)]).cls).toBe('working')
  })

  it('keys by repo: the same number in another repo is another ticket', () => {
    const idx = workersOf(snap([win('w1', 'working', '%1', {repo: 'tangentcode/minnow', number: 5})]))
    expect(iconState(idx, [ref(5)]).cls).toBe('none')
    expect(iconState(idx, ['tangentcode/minnow#5']).cls).toBe('working')
  })
})

// #894: the shape is the life of the agent, the color is the status.
describe('icon glyph', () => {
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'style.css'), 'utf8')
  // The declarations of .wicon.w-<cls>, of all its rules in order.
  const decls = (cls: string) => [...css.matchAll(/^([^{}\n]*\.wicon\.w-[^{}\n]*)\{([^}]*)\}/gm)]
    .filter((m) => m[1].split(',').some((s) => s.trim() === `.wicon.w-${cls}`)).map((m) => m[2].trim()).join(' ')
  const shape = (cls: string) => {
    const d = decls(cls)
    if (/background: linear-gradient\(45deg.*linear-gradient\(-45deg/.test(d) && d.includes('border: 0;')) return 'x'
    if (d.includes('background: var(--wc);')) return 'disk'
    return d.includes('border-color: var(--wc);') && !d.includes('background') ? 'ring' : ''
  }
  const color = (cls: string) => (decls(cls).match(/--wc: var\(--(\w+)\)/) || [])[1]
  const glyph = (cls: string) => `${color(cls)} ${shape(cls)}`

  it('is a gray X for a ticket that never had an agent', () => {
    expect(glyph(iconState(workersOf(snap()), [ref(1)]).cls)).toBe('muted x')
  })

  it('is a disk in the status color for each live agent, also in Needs Input', () => {
    const states = {working: 'working', idle: 'idle', limit: 'idle', blocked: 'error'}
    for (const [state, c] of Object.entries(states)) {
      const idx = workersOf(snap([win('w', state, '%1', tk(1))]))
      for (const needs of [false, true]) expect(glyph(iconState(idx, [ref(1)], needs).cls)).toBe(`${c} disk`)
    }
  })

  it('is a ring in the status color for an agent that does not run now', () => {
    const idx = workersOf(snap([
      win('w1', 'shell', '%1', tk(1)), win('w2', 'program', '%2', tk(2)),
      win('w3', 'shell', '%3', tk(3), {found_session: '0123abcd-0123-4567-89ab-0123456789ab'}),
    ], [parked('w4', 'k4', tk(4))]))
    expect([1, 2, 3, 4].map((n) => glyph(iconState(idx, [ref(n)]).cls))).toEqual(['error ring', 'error ring', 'shell ring', 'shell ring'])
    // 5 has no worker in the snapshot, but its agent asked the question
    expect([1, 3, 4, 5].map((n) => glyph(iconState(idx, [ref(n)], true).cls))).toEqual(Array(4).fill('error ring'))
  })

  it('is blue for an interactive session: a disk while its agent runs, else a ring (#895)', () => {
    const idx = workersOf(snap([
      win('a', 'idle', '%1', tk(1), {interactive: true}),
      win('b', 'shell', '%2', tk(2), {interactive: true, found_session: '0123abcd-0123-4567-89ab-0123456789ab'}),
    ]))
    expect([1, 2].map((n) => glyph(iconState(idx, [ref(n)]).cls))).toEqual(['interactive disk', 'interactive ring'])
  })

  it('has a legend with each shape', () => {
    const shapes = [...ICON_LEGEND.matchAll(/class="wicon w-([\w-]+)"/g)].map((m) => shape(m[1]))
    expect(shapes).toEqual(['disk', 'disk', 'disk', 'ring', 'ring', 'x', 'disk', 'ring'])   // the last two: interactive (#895)
    expect(ICON_LEGEND).toContain('never started')
  })
})

describe('worker popup target', () => {
  it('shows the live pane, the saved screen of a parked worker, or nothing', () => {
    const idx = workersOf(snap([win('w1', 'idle', '%1', tk(1)), win('w2', 'shell', 'bad', tk(2))], [parked('w3', 'k3', tk(3))]))
    expect(workerTarget(bestWorker(idx, [ref(1)]))).toEqual({mode: 'pane', id: '%1'})
    expect(workerTarget(bestWorker(idx, [ref(3)]))).toEqual({mode: 'parked', id: 'k3'})
    expect(workerTarget(bestWorker(idx, [ref(2)]))).toBeNull()   // not a pane id
    expect(workerTarget(null)).toBeNull()
  })

  it('picks up the live screen once a worker starts, and follows it when it parks', () => {
    const refs = `${ref(1)} ${ref(2)}`
    const none = retarget(workersOf(snap()), refs, null)
    expect(none).toEqual({target: null, changed: false})
    const started = retarget(workersOf(snap([win('w', 'working', '%4', tk(2))])), refs, none.target)
    expect(started).toEqual({target: {mode: 'pane', id: '%4'}, changed: true})
    expect(retarget(workersOf(snap([win('w', 'idle', '%4', tk(2))])), refs, started.target).changed).toBe(false)
    const gone = retarget(workersOf(snap([], [parked('w', 'k', tk(2))])), refs, started.target)
    expect(gone).toEqual({target: {mode: 'parked', id: 'k'}, changed: true})
    expect(retarget(null, refs, null)).toEqual({target: null, changed: false})   // windows not loaded yet
  })

  it('keeps a worker popup across a reload, without its old target', () => {
    const view = {mode: 'worker', id: `${ref(1)} ${ref(2)}`, label: 'Worker: meth-1 x', target: {mode: 'pane', id: '%3'}}
    expect(cleanState({view}).view).toEqual({mode: 'worker', id: `${ref(1)} ${ref(2)}`, label: 'Worker: meth-1 x'})
  })
})

const issue = (number: number, status: string, extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo: R, number, status, title: `issue ${number}`, url: `https://github.com/${R}/issues/${number}`, state: 'OPEN', labels: [], ...extra})
const pr = (number: number, status: string, closes: string[]) =>
  ({kind: 'pr', repo: R, number, status, title: `pr ${number}`, url: `https://github.com/${R}/pull/${number}`, state: 'OPEN', draft: false, labels: [], closes})
const NOW = Date.parse('2026-12-16T12:00:00Z')
const B: Board = {number: 6, key: 'tangentcode/6', owner: 'tangentcode', label: 'meth', title: 'Methodology',
  columns: ['Backlog', 'Active', 'In Progress', 'Needs Input', 'Done'],
  cards: [
    issue(1, 'Backlog'),
    issue(2, 'Active'), pr(3, 'In Progress', [ref(2)]),
    issue(4, 'Needs Input'),
    issue(5, 'Done', {state: 'CLOSED', closed: '2026-12-16T10:00:00Z'}),
  ]}
const rowHtmlOf = (h: string, n: number) => (h.match(new RegExp(`<tr class="row[^"]*" data-key="tangentcode/6:${R}#${n}">.*?</tr>`)) || [''])[0]

describe('Table view icon', () => {
  it('gives each row that is not done an icon with the refs of its issue and PRs', () => {
    const t = buildTable([B], 'all', false, {now: NOW, hidden: []})
    const rows = t.groups[0].rows
    expect(rowRefs(rows.find((r: Row) => r.number === 2)!)).toEqual([ref(2), ref(3)])
    const h = tableHtml(t, undefined, workersOf(snap([win('w', 'working', '%7', tk(3))])))
    expect(rowHtmlOf(h, 2)).toContain(`<button type="button" class="wicon w-working" data-wrefs="${ref(2)} ${ref(3)}"`)
    expect(rowHtmlOf(h, 1)).toContain('class="wicon w-none"')   // a Backlog card: no worker yet, still clickable
    expect(rowHtmlOf(h, 4)).toMatch(/class="wicon w-input" data-wrefs="[^"]*" data-winput="1"/)
    expect(rowHtmlOf(h, 5)).toContain('<td class="t wk"></td>')   // done: no icon
    expect(rowHtmlOf(h, 5)).not.toBe('')
  })

  it('has no icon on a canceled or closed row that only the search shows', () => {
    const b: Board = {...B, cards: [issue(9, 'Done', {state: 'CLOSED', closed: '2026-01-01T00:00:00Z'})]}
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW, query: 'issue 9'}), undefined, workersOf(snap()))
    expect(h).toContain(`data-key="tangentcode/6:${R}#9"`)
    expect(h).not.toContain('data-wrefs')
  })

  it('shows the state as unknown while the windows are not loaded', () => {
    const h = tableHtml(buildTable([B], 'all', false, {now: NOW, hidden: []}))
    expect(rowHtmlOf(h, 1)).toContain('class="wicon w-unknown"')
  })

  it('escapes the popup label', () => {
    expect(iconHtml([ref(1)], 'Worker: <b>"x"', false, null)).toContain('data-wlabel="Worker: &lt;b&gt;&quot;x&quot;"')
  })
})

describe('paint', () => {
  it('paints the icons in place with a new snapshot', () => {
    const el = document.createElement('div')
    el.innerHTML = iconHtml([ref(1)], 'Worker: meth-1', false, workersOf(snap())) + iconHtml([ref(4)], 'w', true, null)
    paintIcons(el, workersOf(snap([win('w', 'idle', '%2', tk(1))])))
    const [a, b] = Array.from(el.querySelectorAll('button.wicon')) as HTMLElement[]
    expect(a.className).toBe('wicon w-idle')
    expect(a.title).toContain('idle')
    expect(a.dataset.wlabel).toBe('Worker: meth-1')
    expect(b.className).toBe('wicon w-input')
  })
})
