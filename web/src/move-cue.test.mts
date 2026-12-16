// @vitest-environment node
// Tests of the move cue (move-cue.ts, tangentswarm #642): which cards moved or are new between
// two pushes, how long a cue lasts, and the class on the marks of the Table view.
import {describe, expect, it} from 'vitest'
import {createCues, cueKey, cueTip, movedCards} from './move-cue.ts'
import {buildTable, tableHtml} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const c = (repo: string, number: number, status: string, id = `I${number}`) => ({id, kind: 'issue', repo, number, status, title: `t${number}`, state: 'OPEN', labels: []})
const data = (cards: any[], owner = 'org-one') => ({boards: [{owner, number: 6, cards}]})

describe('movedCards', () => {
  it('finds a column change and a new card, keyed by repo#number in lower case', () => {
    const m = movedCards(data([c('Org-One/App', 1, 'Backlog'), c('org-one/app', 2, 'Active')]),
      data([c('Org-One/App', 1, 'Active'), c('org-one/app', 2, 'Active'), c('org-one/app', 3, 'Triage')]))
    expect([...m]).toEqual([['org-one/app#1', {from: 'Backlog', to: 'Active'}], ['org-one/app#3', {from: null, to: 'Triage'}]])
  })

  it('cues nothing on the first load or for a board that was not loaded before', () => {
    expect(movedCards(null, data([c('o/a', 1, 'Active')])).size).toBe(0)
    expect(movedCards(data([c('o/a', 1, 'Active')], 'org-one'), data([c('o/a', 1, 'Done')], 'org-two')).size).toBe(0)
  })

  it('keys the same number in two repos apart (class 4)', () => {
    const m = movedCards(data([c('o/a', 7, 'Backlog'), c('o/b', 7, 'Backlog')]), data([c('o/a', 7, 'Backlog'), c('o/b', 7, 'Done')]))
    expect([...m.keys()]).toEqual(['o/b#7'])
  })

  it('uses the item id for a draft with no number', () => {
    expect(cueKey({id: 'PVTI_x'})).toBe('id:PVTI_x')
    expect(cueKey({})).toBe('')
  })
})

describe('createCues', () => {
  it('holds a cue for holdMs and says where the card came from', () => {
    let t = 0
    const cues = createCues(3000, () => t)
    expect(cues.update(data([c('o/a', 1, 'Backlog')]), data([c('o/a', 1, 'Active')]))).toBe(1)
    const k = cueTip(cues.get('o/a#1')!)
    expect(k).toBe('moved Backlog -> Active')
    t = 2999
    expect(cues.get('o/a#1')).not.toBeNull()
    t = 3000
    expect(cues.get('o/a#1')).toBeNull()
    expect(cues.get('')).toBeNull()
  })

  it('a later push with no change keeps the earlier cue until it ends', () => {
    let t = 0
    const cues = createCues(3000, () => t)
    const a = data([c('o/a', 1, 'Backlog')])
    const b = data([c('o/a', 1, 'Active')])
    cues.update(a, b)
    t = 1000
    cues.update(b, b)
    expect(cues.get('o/a#1')).not.toBeNull()
  })
})

describe('the Table view marks', () => {
  const B: Board = {number: 6, key: 'org-one/6', owner: 'org-one', label: 'x', title: 'X', columns: ['Backlog', 'Active'],
    cards: [c('org-one/app', 1, 'Active') as any, c('org-one/app', 2, 'Backlog') as any]}
  it('flash only the cued mark, with the move in its tip', () => {
    const t = buildTable([B], 'all', false, {now: Date.parse('2026-12-16T00:00:00Z'), hidden: []})
    const h = tableHtml(t, (m) => (m.number === 1 ? {tip: 'moved Backlog -> Active'} : null))
    expect(h.match(/class="sq issue moved"/g)).toHaveLength(1)
    expect(h).toContain('(moved Backlog -&gt; Active)')
    expect(tableHtml(t)).not.toMatch(/class="sq [^"]*moved/)
  })
})
