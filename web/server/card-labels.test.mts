// @vitest-environment node
// tangentswarm #871: a card keeps every GitHub label, with no allowlist.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {CACHE_LABELS, expireFiltered, labelsOf} from './card-labels.mts'
import {createBoardStore, type Board} from './board-store.mts'

const nodes = (...names: unknown[]) => ({labels: {nodes: names.map((name) => ({name}))}})

describe('labelsOf', () => {
  it('keeps every label, in order', () => {
    expect(labelsOf(nodes('bug', 'fast-track', 'good first issue', 'area: web')))
      .toEqual(['bug', 'fast-track', 'good first issue', 'area: web'])
  })

  it('drops bad and duplicate nodes, and takes a card with no labels', () => {
    expect(labelsOf({labels: {nodes: [null, {}, {name: ''}, {name: 5}, {name: 'bug'}, {name: 'bug'}]}})).toEqual(['bug'])
    expect(labelsOf({labels: null})).toEqual([])
    expect(labelsOf({})).toEqual([])
    expect(labelsOf(null)).toEqual([])
  })
})

describe('server.mts', () => {
  const src = readFileSync(new URL('server.mts', import.meta.url), 'utf8')
  it('has no label allowlist, and builds the card labels with labelsOf', () => {
    expect(src).not.toMatch(/\bBOARD_LABELS\b/)
    expect(src).toContain('labels: labelsOf(c)')
  })

  it('asks for as many labels as GitHub allows on an item (100)', () => {
    const asked = [...src.matchAll(/labels\(first:(\d+)\)/g)].map((m) => m[1])
    expect(asked).toEqual(['100', '100'])
  })

  it('marks the cache it saves, and checks the mark when it loads one', () => {
    expect(src).toContain('labels: CACHE_LABELS })')
    expect(src).toContain('expireFiltered(saved, boards.expire)')
  })
})

describe('a boards cache saved by an older server', () => {
  const card = (labels: string[]) => ({id: 'I1', status: 'Active', labels})
  const setup = () => {
    let reads = 0
    const store = createBoardStore({ttlMs: 1000, now: () => 5000,
      fetchBoard: async (b) => { reads += 1; return {...b, cards: [card(['blocked', 'bug'])]} as Board}})
    return {store, reads: () => reads}
  }
  const saved = (extra: object) => ({...extra, boards: [{number: 6, owner: 'Org-One', at: 4900,
    board: {number: 6, owner: 'Org-One', cards: [card(['blocked'])]}}]})
  const labels = (s: ReturnType<typeof setup>['store']) => s.get({owner: 'org-one', number: 6})!.board!.cards![0].labels

  it('shows at once and is read again before its TTL is over', async () => {
    const {store, reads} = setup()
    const old = saved({})
    store.load(old)
    expireFiltered(old, store.expire)
    await store.entry({owner: 'org-one', number: 6})
    expect(reads()).toBe(1)
    await new Promise((r) => setTimeout(r, 0))   // the background read
    expect(labels(store)).toEqual(['blocked', 'bug'])
  })

  it('with the mark is still fresh: no extra read', async () => {
    const {store, reads} = setup()
    const now = saved({labels: CACHE_LABELS})
    store.load(now)
    expireFiltered(now, store.expire)
    await store.entry({owner: 'org-one', number: 6})
    expect(reads()).toBe(0)
  })

  it('takes a bad file', () => {
    const {store} = setup()
    expect(() => { expireFiltered(null, store.expire); expireFiltered({boards: [null, {number: 6}]}, store.expire) }).not.toThrow()
  })
})
