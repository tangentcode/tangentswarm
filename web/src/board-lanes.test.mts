// @vitest-environment node
// tangentswarm #512: the two layouts of "All boards" and the stored swimlane toggle.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {SWIMLANES_KEY, boardKeyOf, boardLabel, boardName, columnOrder, merged, readSwimlanes, shared, sharedColumns, writeSwimlanes, type Board} from './board-lanes.ts'

const card = (status: string, number: number) => ({status, number})
const MN: Board = {number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', title: 'Platform Work',
  columns: ['Backlog', 'In Progress', 'Staging', 'Done'], cards: [card('Backlog', 1), card('Done', 2), card('Backlog', 3)]}
const METH: Board = {number: 6, key: 'tangentcode/6', owner: 'tangentcode', label: 'meth', title: 'Methodology',
  columns: ['Backlog', 'In Progress', 'Done'], cards: [card('In Progress', 10)]}
const BEX: Board = {number: 9, key: 'tangentcode/9', owner: 'tangentcode', label: 'bex', title: 'BEX',
  columns: ['Todo', 'In Progress', 'Review', 'Done'], cards: [card('Review', 20), card('No status', 21), card('Todo', 22)]}

function fakeStore(init: Record<string, string> = {}) {
  const data = new Map(Object.entries(init))
  return {getItem: (k: string) => (data.has(k) ? data.get(k)! : null), setItem: (k: string, v: string) => { data.set(k, v) }, data}
}

describe('board names', () => {
  it('shows the short label, with the full name for the tooltip', () => {
    expect(boardLabel(MN)).toBe('mn')
    expect(boardName(MN)).toBe('Platform Work (tangentcode #4)')
    expect(boardKeyOf(MN)).toBe('tangentcode/4')
  })
  it('falls back to the project number when the server sent no label or key', () => {
    expect(boardLabel({number: 7})).toBe('Project 7')
    expect(boardName({number: 7})).toBe('#7')
    expect(boardKeyOf({number: 7})).toBe('7')
  })
})

describe('sharedColumns', () => {
  it('is one column list for all boards, with a column of a later board next to its neighbor', () => {
    expect(sharedColumns([MN, METH, BEX])).toEqual(['Inbox', 'Todo', 'Backlog', 'In Progress', 'Review', 'Staging', 'Done'])
  })
  it('adds a status that only a card has, and puts "No status" first as "Inbox" (#671)', () => {
    const b: Board = {number: 1, columns: ['A'], cards: [card('No status', 1), card('Odd', 2)]}
    expect(sharedColumns([b, {number: 2, columns: ['A', 'B']}])).toEqual(['Inbox', 'A', 'B', 'Odd'])
  })
  it('makes Inbox, no status and "No status" one column, first, also when a board lists Inbox later (#671)', () => {
    const a: Board = {number: 1, columns: ['Backlog', 'Inbox', 'Done'], cards: [card('Inbox', 1)]}
    const b: Board = {number: 2, columns: ['Backlog', 'Done'], cards: [{number: 2}, card('No status', 3), card('inbox', 4)]}
    expect(sharedColumns([a, b])).toEqual(['Inbox', 'Backlog', 'Done'])
    const s = shared([a, b])
    expect(s.lanes[0].cells[0].map((c) => c.number)).toEqual([1])
    expect(s.lanes[1].cells[0].map((c) => c.number)).toEqual([2, 3, 4])
    expect(s.counts).toEqual([4, 0, 0])
  })
  it('has no Inbox column when no board has it and every card has a status', () => {
    expect(sharedColumns([{number: 1, columns: ['A', 'B'], cards: [card('B', 1)]}])).toEqual(['A', 'B'])
  })
  it('is empty for no boards', () => {
    expect(sharedColumns([])).toEqual([])
  })
})

describe('shared (swimlanes on)', () => {
  const s = shared([MN, METH, BEX])
  it('gives each board its own lane across the shared columns', () => {
    expect(s.lanes.map((l) => l.tag.label)).toEqual(['mn', 'meth', 'bex'])
    for (const l of s.lanes) expect(l.cells).toHaveLength(s.columns.length)
    const at = (col: string) => s.columns.indexOf(col)
    expect(s.lanes[0].cells[at('Backlog')].map((c) => c.number)).toEqual([1, 3])
    expect(s.lanes[0].cells[at('In Progress')]).toEqual([])
    expect(s.lanes[1].cells[at('In Progress')].map((c) => c.number)).toEqual([10])
    expect(s.lanes[2].cells[at('Inbox')].map((c) => c.number)).toEqual([21])
  })
  it('counts the cards per column over all lanes, and per lane', () => {
    expect(s.counts.reduce((a, b) => a + b, 0)).toBe(7)
    expect(s.counts[s.columns.indexOf('Backlog')]).toBe(2)
    expect(s.lanes.map((l) => l.count)).toEqual([3, 1, 3])
  })
  it('keeps the cards of two owners with the same project number in two lanes', () => {
    const other: Board = {...MN, key: 'other-org/4', owner: 'other-org', label: 'theirs', cards: [card('Backlog', 99)]}
    const two = shared([MN, other])
    expect(two.lanes.map((l) => l.tag.key)).toEqual(['tangentcode/4', 'other-org/4'])
    expect(two.lanes[1].cells[0].map((c) => c.number)).toEqual([99])
  })
})

describe('merged (swimlanes off)', () => {
  it('puts all cards in one set of columns, each tagged with its board label', () => {
    const s = shared([MN, METH, BEX])
    const cells = merged(s)
    expect(cells).toHaveLength(s.columns.length)
    const done = cells[s.columns.indexOf('Done')]
    expect(done.map((c) => [c.number, c.board.label])).toEqual([[2, 'mn']])
    const prog = cells[s.columns.indexOf('In Progress')]
    expect(prog.map((c) => [c.number, c.board.label, c.board.name])).toEqual([[10, 'meth', 'Methodology (tangentcode #6)']])
    expect(cells.flat().map((c) => c.board.label).sort()).toEqual(['bex', 'bex', 'bex', 'meth', 'mn', 'mn', 'mn'])
  })
})

describe('columnOrder: Ready between Merging and Done (#892)', () => {
  const RAW = ['Inbox', 'Auto Review', 'Pre-Merge', 'Merge Queue', 'Needs Input', 'Human Review', 'Ready', 'Merging', 'Done', 'Canceled', 'Blocked']
  const WANT = ['Inbox', 'Auto Review', 'Needs Input', 'Human Review', 'Pre-Merge', 'Merge Queue', 'Merging', 'Ready', 'Done', 'Canceled', 'Blocked']

  it.each<[string, string[], string[]]>([
    ['the full lifecycle', RAW, WANT],
    ['already in order', WANT, WANT],
    ['the older name Staging', ['Human Review', 'Ready', 'Staging', 'Done'], ['Human Review', 'Staging', 'Ready', 'Done']],
    ['the internal name Pending', ['Human Review', 'Ready', 'Pending', 'Done'], ['Human Review', 'Pending', 'Ready', 'Done']],
    ['Merging before Human Review', ['Ready', 'Staging', 'Human Review', 'Done'], ['Staging', 'Human Review', 'Ready', 'Done']],
    ['two Merging columns', ['Human Review', 'Ready', 'Merging', 'Staging', 'Done'], ['Human Review', 'Merging', 'Staging', 'Ready', 'Done']],
    ['no Merging: Ready stays right before Done', ['Human Review', 'Ready', 'Done'], ['Human Review', 'Ready', 'Done']],
    ['no Merging, with a queue', ['Merge Queue', 'Human Review', 'Ready', 'Done'], ['Human Review', 'Merge Queue', 'Ready', 'Done']],
    ['no Merging: a Ready at the start stays', ['Backlog', 'Ready', 'In Progress', 'Done'], ['Backlog', 'Ready', 'In Progress', 'Done']],
    ['no Ready', ['Human Review', 'Merging', 'Done'], ['Human Review', 'Merging', 'Done']],
    ['a Merging after Done never pulls Ready past Done', ['Ready', 'Done', 'Merging'], ['Ready', 'Done', 'Merging']],
    ['no columns', [], []],
  ])('%s', (_name, cols, want) => {
    const before = cols.slice()
    expect(columnOrder(cols)).toEqual(want)
    expect(cols).toEqual(before)               // the input is not changed
    expect(columnOrder(want)).toEqual(want)    // a second pass changes nothing
  })

  it('the lanes and the merged columns use it, and each card stays in its own column', () => {
    const a: Board = {number: 4, label: 'a', columns: RAW, cards: [card('Ready', 1), card('Merging', 2), card('Merge Queue', 3)]}
    const b: Board = {number: 6, label: 'b', columns: ['Human Review', 'Ready', 'Done'], cards: [card('Ready', 4), card('Done', 5)]}
    const s = shared([a, b])
    expect(s.columns).toEqual(WANT)
    const cells = merged(s)
    const at = (col: string) => cells[s.columns.indexOf(col)].map((c) => c.number)
    expect([at('Merge Queue'), at('Merging'), at('Ready'), at('Done')]).toEqual([[3], [2], [1, 4], [5]])
    expect(s.counts[s.columns.indexOf('Ready')]).toBe(2)
  })

  it('the Kanban of one board uses it', () => {
    // main.ts runs the whole page on import, so read its source
    const main = readFileSync(new URL('./main.ts', import.meta.url), 'utf8')
    const body = main.slice(main.indexOf('function boardHtml('), main.indexOf('function sharedHeads('))
    expect(body).toContain('columnOrder(b.columns).map(')
    expect(body).not.toContain(' b.columns.map((col)')
  })
})

describe('the swimlane toggle state', () => {
  it('is on when nothing is stored', () => {
    expect(readSwimlanes(fakeStore())).toBe(true)
    expect(readSwimlanes(null)).toBe(true)
  })
  it('is remembered across a reload, both off and on', () => {
    const store = fakeStore()
    writeSwimlanes(store, false)
    expect(store.data.get(SWIMLANES_KEY)).toBe('off')
    expect(readSwimlanes(store)).toBe(false)     // the next page load reads the same storage
    writeSwimlanes(store, true)
    expect(readSwimlanes(store)).toBe(true)
  })
  it('survives a storage that throws (private mode)', () => {
    const bad = {getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('denied') }}
    expect(readSwimlanes(bad)).toBe(true)
    expect(() => writeSwimlanes(bad, false)).not.toThrow()
  })
})
