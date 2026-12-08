// @vitest-environment node
// Regression tests for the owner-qualified board cache (Codex on PR #387): two owners that
// both have a project 6 must stay two boards in memory, in flight and on disk.
import {describe, expect, it} from 'vitest'
import {boardKey, createBoardStore, type Board} from './board-store.mts'

const board = (owner: string, number: number, title: string): Board => ({owner, number, title, cards: []})

function store(fetchBoard: (b: {owner: string; number: number}) => Promise<Board>, saved: unknown[] = []) {
  return createBoardStore({fetchBoard, ttlMs: 60000, save: (p) => saved.push(p)})
}

describe('board cache keys', () => {
  it('differ by owner for the same project number, and ignore the owner case', () => {
    expect(boardKey('org-one', 6)).not.toBe(boardKey('org-two', 6))
    expect(boardKey('Org-One', 6)).toBe(boardKey('org-one', 6))
  })
})

describe('createBoardStore', () => {
  it('fetches org-one/6 and org-two/6 concurrently and keeps each owner\'s own board', async () => {
    const calls: string[] = []
    const s = store(async (b) => { calls.push(`${b.owner}/${b.number}`); return board(b.owner, b.number, `board of ${b.owner}`) })
    await Promise.all([s.entry({owner: 'org-one', number: 6}), s.entry({owner: 'org-two', number: 6})])
    expect(calls.sort()).toEqual(['org-one/6', 'org-two/6'])
    expect(s.get({owner: 'org-one', number: 6})!.board!.title).toBe('board of org-one')
    expect(s.get({owner: 'org-two', number: 6})!.board!.title).toBe('board of org-two')
  })

  it('shares one flight for the same owner and number', async () => {
    let n = 0
    const s = store(async (b) => { n += 1; return board(b.owner, b.number, 't') })
    await Promise.all([s.entry({owner: 'org-one', number: 6}), s.entry({owner: 'org-one', number: 6})])
    expect(n).toBe(1)
  })

  it('persists the owner and loads each entry back under its own key', async () => {
    const saved: any[] = []
    const s = store(async (b) => board(b.owner, b.number, `board of ${b.owner}`), saved)
    await Promise.all([s.entry({owner: 'org-one', number: 6}), s.entry({owner: 'org-two', number: 6})])
    const last = saved[saved.length - 1]
    expect(last.map((x: any) => `${x.owner}/${x.number}`).sort()).toEqual(['org-one/6', 'org-two/6'])
    const again = store(async () => { throw new Error('must not fetch: the cache is fresh') })
    again.load({boards: last.map((x: any) => ({...x, at: Date.now()}))})
    expect(again.get({owner: 'org-two', number: 6})!.board!.title).toBe('board of org-two')
    expect(again.get({owner: 'org-one', number: 6})!.board!.title).toBe('board of org-one')
  })

  it('does not load a persisted entry that has no owner', () => {
    const s = store(async (b) => board(b.owner, b.number, 't'))
    s.load({boards: [{number: 6, at: 1, board: {number: 6, cards: []}}]})
    expect(s.cache.size).toBe(0)
  })

  it('keeps the old board and records the error when a refresh fails', async () => {
    let t = 0
    let fail = false
    const s = createBoardStore({ttlMs: 10, now: () => t, fetchBoard: async (b) => { if (fail) throw new Error('rate limited'); return board(b.owner, b.number, 'ok') }})
    await s.entry({owner: 'org-one', number: 6})
    t = 100; fail = true
    await s.entry({owner: 'org-one', number: 6})
    await new Promise((r) => setTimeout(r, 5))
    const e = s.get({owner: 'org-one', number: 6})!
    expect(e.board!.title).toBe('ok')
    expect(e.error).toBe('rate limited')
  })
})
