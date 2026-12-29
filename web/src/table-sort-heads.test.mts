// @vitest-environment node
// tangentswarm #717: the worker icon head and the stopwatch head of the Table view sort the rows.
//   worker: working first, in the order of the Windows view; a second click reverses it
//   age:    the shortest time since the last real touch first; a second click: the longest first
// Rows with no state (done, or no known touch) are last in both directions.
import {describe, expect, it} from 'vitest'
import {DEFAULT_OPTS, WORKER_ORDER, buildTable, cleanOpts, clickSort, readTableOpts, sortRows, sortStale, tableHtml, tableRows, writeTableOpts, type TableOpts} from './table-view.ts'
import {workersOf} from './worker-icon.ts'
import type {Board} from './board-lanes.ts'

const MIN = 60000
const NOW = Date.parse('2026-12-19T12:00:00Z')
const R = 'tangentcode/tangentswarm'
const s = (ms: number) => ms / 1000

const issue = (number: number, status: string, extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo: R, number, status, title: `issue ${number}`, url: `https://github.com/${R}/issues/${number}`, state: 'OPEN', labels: [],
    created: new Date(NOW - number * MIN).toISOString(), ...extra})
const board = (cards: unknown[], number = 6, label = 'meth'): Board => ({number, key: `tangentcode/${number}`, owner: 'tangentcode', label, title: label,
  columns: ['Backlog', 'In Progress', 'Needs Input', 'Done'], cards} as Board)
const tk = (number: number) => ({repo: R, number})
const win = (name: string, state: string, pane: string, number: number, extra: Record<string, unknown> = {}) =>
  ({name, state, pane, ticket_info: tk(number), ...extra})
const snap = (windows: object[] = [], parked: object[] = []) => ({ok: true, windows, parked})
const done = (number: number) => issue(number, 'Done', {state: 'CLOSED', closed: new Date(NOW - MIN).toISOString()})

// 1 working, 2 limit, 3 idle, 4 blocked, 5 needs input, 6 parked, 7 dead (no Claude), 8 none, 9 done
const cards = [
  done(9), issue(8, 'Backlog'), issue(7, 'In Progress'), issue(6, 'In Progress'), issue(5, 'Needs Input'),
  issue(4, 'In Progress'), issue(3, 'In Progress'), issue(2, 'In Progress'), issue(1, 'In Progress'),
]
const idx = workersOf(snap([
  win('w1', 'working', '%1', 1), win('w2', 'limit', '%2', 2), win('w3', 'idle', '%3', 3),
  win('w4', 'blocked', '%4', 4), win('w7', 'shell', '%7', 7),
], [{name: 'w6', key: 'k6', parked_at: 1, ticket_info: tk(6)}]))
const nums = (o: Partial<TableOpts>, cs: unknown[] = cards) =>
  buildTable([board(cs)], 'all', false, {now: NOW, ...o}).groups.flatMap((g) => g.rows.map((r) => r.number))

describe('the worker sort', () => {
  it('puts working first, then limit, idle, blocked or input, parked, dead, none, and done last', () => {
    expect(WORKER_ORDER.slice(0, 3)).toEqual(['working', 'limit', 'idle'])
    expect(nums({sort: 'worker', workers: idx})).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9])
  })

  it('reverses the states on the second click, and keeps the done row last', () => {
    expect(nums({sort: 'worker', rev: true, workers: idx})).toEqual([8, 7, 6, 5, 4, 3, 2, 1, 9])
  })

  it('keeps the ID order within one state, in both directions', () => {
    const cs = [issue(12, 'In Progress'), issue(10, 'In Progress'), issue(1, 'In Progress'), issue(11, 'In Progress')]
    expect(nums({sort: 'worker', workers: idx}, cs)).toEqual([1, 10, 11, 12])
    expect(nums({sort: 'worker', rev: true, workers: idx}, cs)).toEqual([10, 11, 12, 1])
  })

  it('reads the state from the linked PR of a row, as its icon does', () => {
    const pr = {kind: 'pr', repo: R, number: 50, status: 'In Progress', title: 'pr', url: '', state: 'OPEN', draft: false, labels: [], closes: [`${R}#20`]}
    const cs = [issue(21, 'In Progress'), issue(20, 'In Progress'), pr]
    const w = workersOf(snap([win('w50', 'working', '%50', 50)]))
    expect(nums({sort: 'worker', workers: w}, cs)).toEqual([20, 21])
  })

  it('has every row unknown, by ID, while the windows are not loaded', () => {
    expect(nums({sort: 'worker', workers: null})).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9])
  })

  it('sorts each swimlane on its own', () => {
    const other = board([issue(1, 'In Progress'), issue(3, 'In Progress')].map((c) => ({...c, repo: 'tangentcode/other'})), 4, 'imp')
    const w = workersOf(snap([win('w3', 'working', '%3', 3)]))
    const t = buildTable([board([issue(1, 'In Progress'), issue(3, 'In Progress')]), other], 'all', true, {now: NOW, sort: 'worker', workers: w})
    expect(t.groups.map((g) => g.rows.map((r) => r.number))).toEqual([[3, 1], [1, 3]])
  })
})

describe('the age sort', () => {
  const touched = {[`${R}#1`]: s(NOW - 3 * 60 * MIN), [`${R}#2`]: s(NOW - MIN), [`${R}#3`]: s(NOW - 30 * MIN), [`${R}#9`]: s(NOW - 10)}
  const cs = [done(9), issue(4, 'Backlog'), issue(3, 'In Progress'), issue(2, 'In Progress'), issue(1, 'In Progress')]

  it('puts the shortest time first, and the rows with no touch and done rows last', () => {
    expect(nums({sort: 'age', touched}, cs)).toEqual([2, 3, 1, 4, 9])
  })

  it('puts the longest time first on the second click, with the same rows last', () => {
    expect(nums({sort: 'age', rev: true, touched}, cs)).toEqual([1, 3, 2, 4, 9])
  })

  it('keeps the ID order for the same touch time, and for no touch times at all', () => {
    const same = {[`${R}#1`]: s(NOW - MIN), [`${R}#3`]: s(NOW - MIN), [`${R}#2`]: s(NOW - MIN)}
    expect(nums({sort: 'age', touched: same}, cs)).toEqual([1, 2, 3, 4, 9])
    expect(nums({sort: 'age', rev: true, touched: same}, cs)).toEqual([1, 2, 3, 4, 9])
    expect(nums({sort: 'age', touched: null}, cs)).toEqual([1, 2, 3, 4, 9])
  })

  it('sortRows does not change its input', () => {
    const rows = tableRows([board(cs)], () => true, 7, NOW)
    const before = rows.map((r) => r.number)
    sortRows(rows, [], 'age', true, {touched})
    sortRows(rows, [], 'worker', true, {workers: idx})
    expect(rows.map((r) => r.number)).toEqual(before)
  })
})

describe('the sortable heads', () => {
  it('draws the stopwatch and worker heads as sort heads, with the arrow on the sorted one', () => {
    const h = tableHtml(buildTable([board(cards)], 'all', false, {now: NOW}))
    expect(h).toMatch(/<span class="age sortable" data-sort="age" title="sort by [^"]*shortest first[^"]*">\u23f1<\/span>/)
    expect(h).toMatch(/<span class="wk sortable" data-sort="worker" title="sort by worker state \(working first[^"]*">.*?class="wicon w-working" data-tone="active".*?<\/span><\/span>/)
    const on = tableHtml(buildTable([board(cards)], 'all', false, {now: NOW, sort: 'worker', rev: true}))
    expect(on).toMatch(/<span class="wk sortable on rev" data-sort="worker"/)
    expect(on).toMatch(/<span class="age sortable" data-sort="age"/)
    const age = tableHtml(buildTable([board(cards)], 'all', false, {now: NOW, sort: 'age'}))
    expect(age).toMatch(/<span class="age sortable on" data-sort="age"/)
  })

  it('a click sorts by the head, a second click reverses it', () => {
    for (const k of ['worker', 'age'] as const) {
      let o = clickSort({...DEFAULT_OPTS}, k)
      expect([o.sort, o.rev]).toEqual([k, false])
      o = clickSort(o, k)
      expect([o.sort, o.rev]).toEqual([k, true])
    }
  })

  it('keeps the sort and its direction over a reload, but never the worker or touch data', () => {
    const m = new Map<string, string>()
    const store = {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v)}
    for (const k of ['worker', 'age'] as const) {
      writeTableOpts(store, {...DEFAULT_OPTS, sort: k, rev: true, workers: idx, touched: {[`${R}#1`]: 1}})
      expect(readTableOpts(store)).toMatchObject({sort: k, rev: true})
      expect(Object.keys(readTableOpts(store))).not.toContain('workers')
      expect(Object.keys(readTableOpts(store))).not.toContain('touched')
      expect(cleanOpts({sort: k}).sort).toBe(k)
    }
  })
})

describe('sortStale: draw again only when new data changes the order', () => {
  it('is true when a worker starts working, and false for the same order or another sort', () => {
    const cs = [issue(2, 'In Progress'), issue(1, 'In Progress')]
    const t = buildTable([board(cs)], 'all', false, {now: NOW, sort: 'worker', workers: workersOf(snap([win('w1', 'working', '%1', 1)]))})
    expect(sortStale(t, {workers: workersOf(snap([win('w1', 'working', '%1', 1)]))})).toBe(false)
    expect(sortStale(t, {workers: workersOf(snap([win('w2', 'working', '%2', 2)]))})).toBe(true)
    const byId = buildTable([board(cs)], 'all', false, {now: NOW, sort: 'id'})
    expect(sortStale(byId, {workers: workersOf(snap([win('w2', 'working', '%2', 2)]))})).toBe(false)
  })

  it('is true when new touch times change the age order', () => {
    const cs = [issue(2, 'In Progress'), issue(1, 'In Progress')]
    const t = buildTable([board(cs)], 'all', false, {now: NOW, sort: 'age', touched: {[`${R}#1`]: s(NOW - MIN), [`${R}#2`]: s(NOW - 9 * MIN)}})
    expect(t.groups[0].rows.map((r) => r.number)).toEqual([1, 2])
    expect(sortStale(t, {touched: {[`${R}#1`]: s(NOW - MIN), [`${R}#2`]: s(NOW - 9 * MIN)}})).toBe(false)
    expect(sortStale(t, {touched: {[`${R}#1`]: s(NOW - MIN), [`${R}#2`]: s(NOW - 10)}})).toBe(true)
  })
})
