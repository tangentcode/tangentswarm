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

// ---- live board changes (tangentswarm #642) ----------------------------------------------------
const card = (id: string, status: string, repo = 'org-one/app', number = 1) => ({id, status, repo, number, moved: '2026-12-15T00:00:00Z'})

function live(cards: any[] = [card('I1', 'Backlog')], extra: any = {}) {
  let t = 1000
  const saves: {list: any[]; cursor: number | null}[] = []
  let changes = 0
  const fetches: {b: any; resolve: (x: Board) => void}[] = []
  const s = createBoardStore({
    ttlMs: 60000, now: () => t,
    fetchBoard: (b) => new Promise<Board>((resolve) => fetches.push({b, resolve})),
    save: (list, cursor) => saves.push({list, cursor}),
    onChange: () => { changes += 1 },
    ...extra,
  })
  s.load({boards: [{owner: 'org-one', number: 6, at: t, board: {owner: 'org-one', number: 6, cards: cards.map((c) => ({...c}))}}]})
  return {s, saves, fetches, tick: (ms: number) => { t += ms }, get t() { return t }, get changes() { return changes }}
}
const cardsOf = (s: any) => s.get({owner: 'org-one', number: 6})!.board!.cards

describe('board store patches (#642)', () => {
  it('moves a card without a board read, and reports the change once', () => {
    const x = live()
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00.000Z')).toBe('moved')
    expect(cardsOf(x.s)[0]).toMatchObject({status: 'Active', moved: '2026-12-16T01:00:00.000Z'})
    expect(x.fetches.length).toBe(0)
    expect(x.changes).toBe(1)
    const rev = x.s.rev
    // the same move again (a duplicate event): no change, no push
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00.000Z')).toBe('same')
    expect(x.changes).toBe(1)
    expect(x.s.rev).toBe(rev)
    expect(x.s.applyMove('NOPE', 'Active', '2026-12-16T01:00:00.000Z')).toBe('unknown')
  })

  it('keeps the read time of the board: the TTL read stays the fallback', () => {
    const x = live()
    const at = x.s.get({owner: 'org-one', number: 6})!.at
    x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00.000Z')
    expect(x.s.get({owner: 'org-one', number: 6})!.at).toBe(at)
  })

  it('an item read asked for before a later move does not put the card back (out of order)', () => {
    const x = live()
    const askedAt = x.t
    x.tick(10)
    x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00.000Z')   // the move comes while the read runs
    x.tick(10)
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: {...card('I1', 'Backlog'), title: 'new title'}}], askedAt)
    expect(cardsOf(x.s)[0]).toMatchObject({status: 'Active', title: 'new title'})
    // a read asked for after the move wins
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: {...card('I1', 'Done'), title: 'new title'}}], x.t + 1)
    expect(cardsOf(x.s)[0].status).toBe('Done')
  })

  it('adds a new item, removes a gone one, and skips a board it does not hold', () => {
    const x = live()
    x.s.applyItems([{id: 'I2', board: {owner: 'org-one', number: 6}, card: card('I2', 'Triage', 'org-one/app', 2)}], x.t)
    expect(cardsOf(x.s).map((c: any) => c.id)).toEqual(['I1', 'I2'])
    x.s.applyItems([{id: 'I1', card: null}], x.t)
    expect(cardsOf(x.s).map((c: any) => c.id)).toEqual(['I2'])
    expect(x.s.applyItems([{id: 'I9', board: {owner: 'org-two', number: 6}, card: card('I9', 'Triage')}], x.t)).toBe(0)
    expect(x.s.cache.has('org-two/6')).toBe(false)
  })

  it('an item read asked for before a removal does not add the card back (Codex on PR #643)', () => {
    const x = live()
    const askedAt = x.t
    x.tick(10)
    x.s.removeItem('I1')                                  // archived while the read runs
    x.tick(10)
    expect(x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: card('I1', 'Backlog')}], askedAt)).toBe(0)
    expect(cardsOf(x.s)).toEqual([])
    // neighbor: a removal by an item read (null) is a tombstone too
    x.s.applyItems([{id: 'I2', board: {owner: 'org-one', number: 6}, card: card('I2', 'Triage', 'org-one/app', 2)}], x.t)
    const asked2 = x.t
    x.tick(5)
    x.s.applyItems([{id: 'I2', card: null}], x.t)
    x.s.applyItems([{id: 'I2', board: {owner: 'org-one', number: 6}, card: card('I2', 'Triage', 'org-one/app', 2)}], asked2)
    expect(cardsOf(x.s)).toEqual([])
    // a read asked for after the removal (a restored item) adds it again
    x.tick(5)
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: card('I1', 'Backlog')}], x.t)
    expect(cardsOf(x.s).map((c: any) => c.id)).toEqual(['I1'])
  })

  it('a move older than the card\'s newest change is stale and changes nothing (Codex on PR #643)', () => {
    const x = live()
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00Z')).toBe('moved')
    expect(x.s.applyMove('I1', 'Done', '2026-12-16T01:00:05Z')).toBe('moved')
    const rev = x.s.rev
    // the Active webhook comes after the Done move
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00Z')).toBe('stale')
    expect(cardsOf(x.s)[0].status).toBe('Done')
    expect(x.s.rev).toBe(rev)
    // the echo of the newest move is no change; a later move still applies
    expect(x.s.applyMove('I1', 'Done', '2026-12-16T01:00:04Z')).toBe('same')
    expect(x.s.applyMove('I1', 'Staging', '2026-12-16T01:00:09Z')).toBe('moved')
    // neighbor: older than the read item time of the card (a refetch) is stale too
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: {...card('I1', 'Review'), moved: '2026-12-16T02:00:00Z'}}], x.t + 1)
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:30:00Z')).toBe('stale')
    expect(cardsOf(x.s)[0].status).toBe('Review')
  })

  it('a same-column move newer than an in-flight read keeps the card (Codex on PR #643)', () => {
    const x = live()
    x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00Z')
    x.tick(10)
    const askedAt = x.t                                   // the read is asked for after that move
    x.tick(10)
    // GitHub went Active -> Backlog -> Active; the read caught Backlog, the webhook says Active
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:00:09Z')).toBe('same')
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: {...card('I1', 'Backlog'), moved: '2026-12-16T01:00:05Z'}}], askedAt)
    expect(cardsOf(x.s)[0].status).toBe('Active')
  })

  it('an old echo sets no marker, and a read newer than the move by source time wins', () => {
    const x = live()
    x.s.applyMove('I1', 'Active', '2026-12-16T01:00:09Z')
    x.tick(10)
    const askedAt = x.t
    x.tick(10)
    expect(x.s.applyMove('I1', 'Active', '2026-12-16T01:00:01Z')).toBe('same')   // an old echo
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: {...card('I1', 'Done'), moved: '2026-12-16T01:00:20Z'}}], askedAt)
    expect(cardsOf(x.s)[0].status).toBe('Done')
    // a move after the read was asked for, but older than the read item: the read wins too
    const asked2 = x.t
    x.tick(10)
    x.s.applyMove('I1', 'Staging', '2026-12-16T01:00:30Z')
    x.s.applyItems([{id: 'I1', board: {owner: 'org-one', number: 6}, card: {...card('I1', 'Review'), moved: '2026-12-16T01:00:40Z'}}], asked2)
    expect(cardsOf(x.s)[0].status).toBe('Review')
  })

  it('a full board read that started before a patch keeps the patched card (interleaving)', async () => {
    const x = live([card('I1', 'Backlog'), card('I2', 'Backlog', 'org-one/app', 2)])
    x.tick(120000)                                         // stale: the next entry reads the board
    const p = x.s.entry({owner: 'org-one', number: 6})
    expect(x.fetches.length).toBe(1)
    x.tick(5)
    x.s.applyMove('I1', 'Active', '2026-12-16T01:00:00.000Z')   // after the read started
    x.s.removeItem('I2')
    x.s.applyItems([{id: 'I3', board: {owner: 'org-one', number: 6}, card: card('I3', 'Triage', 'org-one/app', 3)}], x.t)
    x.fetches[0].resolve({owner: 'org-one', number: 6, cards: [card('I1', 'Backlog'), card('I2', 'Backlog', 'org-one/app', 2)]})
    await p
    await new Promise((r) => setTimeout(r, 0))
    const got = cardsOf(x.s)
    expect(got.map((c: any) => `${c.id}:${c.status}`)).toEqual(['I1:Active', 'I3:Triage'])
  })

  it('an invalidated board is read again and the read is waited for (no stale serve)', async () => {
    const x = live()
    x.s.invalidate()
    let done = false
    const p = x.s.entry({owner: 'org-one', number: 6}).then(() => { done = true })
    await new Promise((r) => setTimeout(r, 0))
    expect(x.fetches.length).toBe(1)
    expect(done).toBe(false)
    x.tick(1)
    x.fetches[0].resolve({owner: 'org-one', number: 6, cards: [card('I1', 'Done')]})
    await p
    expect(cardsOf(x.s)[0].status).toBe('Done')
    // clean again: the next entry serves the cache with no read
    await x.s.entry({owner: 'org-one', number: 6})
    expect(x.fetches.length).toBe(1)
  })

  it('a board marked out of date during its read stays out of date', async () => {
    const x = live()
    x.s.invalidate()
    const p = x.s.entry({owner: 'org-one', number: 6})
    x.tick(5)
    x.s.invalidate()                     // a newer event while the read runs
    x.fetches[0].resolve({owner: 'org-one', number: 6, cards: [card('I1', 'Done')]})
    await p
    x.s.entry({owner: 'org-one', number: 6})
    expect(x.fetches.length).toBe(2)
  })

  it('a failed read of an invalidated board does not hold later reads up', async () => {
    let t = 0
    const s = createBoardStore({ttlMs: 60000, now: () => t, fetchBoard: async () => { throw new Error('rate limited') }})
    s.load({boards: [{owner: 'org-one', number: 6, at: 0, board: board('org-one', 6, 'old')}]})
    s.invalidate()
    await s.entry({owner: 'org-one', number: 6})
    const e = s.get({owner: 'org-one', number: 6})!
    expect(e.error).toBe('rate limited')
    expect(e.dirty).toBeUndefined()
    expect(e.board!.title).toBe('old')
  })

  it('expire() refreshes in the background, not with a wait', async () => {
    const x = live()
    x.s.expire('org-one/6')
    await x.s.entry({owner: 'org-one', number: 6})   // resolves at once: the cache is served
    expect(x.fetches.length).toBe(1)
  })

  it('finds the cards of an issue by repo and number, not by number alone (class 4)', () => {
    const x = live([card('I1', 'Backlog', 'org-one/app', 7), card('I2', 'Backlog', 'org-one/lib', 7)])
    expect(x.s.itemsOf('Org-One/App', 7)).toEqual([{id: 'I1', key: 'org-one/6'}])
    expect(x.s.itemsOf('org-one/lib', 7)).toEqual([{id: 'I2', key: 'org-one/6'}])
  })

  it('saves the events cursor with the boards, and loads it back', () => {
    const x = live()
    x.s.setCursor(42)
    const last = x.saves[x.saves.length - 1]
    expect(last.cursor).toBe(42)
    const again = store(async () => board('org-one', 6, 't'))
    again.load({boards: last.list, events_after: 42})
    expect(again.cursor).toBe(42)
  })
})

// ---- few GitHub reads (tangentswarm #901) --------------------------------------------------------
const TTL = 60000
const RETRY = 7000
const GAP = 3000
const ONE = {owner: 'org-one', number: 6}
const TWO = {owner: 'org-two', number: 6}

function quiet(extra: any = {}) {
  const c = {t: 1_000_000, fail: '' as string, paused: 0, current: false, reads: [] as string[], logs: [] as string[], saved: [] as any[]}
  const s = createBoardStore({
    ttlMs: TTL, retryMs: RETRY, refreshGapMs: GAP, now: () => c.t,
    pausedUntil: () => c.paused,
    current: (b) => c.current && b.owner === 'org-one',
    log: (m) => c.logs.push(m),
    save: (list) => { c.saved = JSON.parse(JSON.stringify(list)) },
    fetchBoard: async (b) => {
      c.reads.push(`${b.owner}/${b.number}`)
      if (c.fail) throw new Error(c.fail)
      return board(b.owner, b.number, 'new')
    },
    ...extra,
  })
  const load = (...refs: {owner: string; number: number}[]) =>
    s.load({boards: refs.map((b) => ({...b, at: c.t, board: board(b.owner, b.number, 'old')}))})
  const settle = () => new Promise((r) => setTimeout(r, 0))
  const entry = async (b: {owner: string; number: number}) => { await s.entry(b); await settle() }
  return {c, s, load, entry, settle}
}

describe('a failed board read backs off (#901)', () => {
  it('is not tried again on every boards read, and is tried again after the wait', async () => {
    const x = quiet()
    x.load(ONE)
    x.c.t += TTL
    x.c.fail = 'HTTP 502'
    for (let i = 0; i < 5; i += 1) await x.entry(ONE)
    expect(x.c.reads.length).toBe(1)
    expect(x.c.logs.length).toBe(1)
    expect(x.s.get(ONE)).toMatchObject({error: 'HTTP 502', board: {title: 'old'}})
    x.c.t += RETRY - 1
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(1)
    x.c.t += 1
    x.c.fail = ''
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(2)
    expect(x.s.get(ONE)).toMatchObject({error: '', board: {title: 'new'}})
    expect(x.s.get(ONE)!.retryAt).toBeUndefined()
  })

  it('also waits when the board was never read, and does not hold the page up', async () => {
    const x = quiet()
    x.c.fail = 'HTTP 502'
    for (let i = 0; i < 3; i += 1) await x.entry(ONE)
    expect(x.c.reads.length).toBe(1)
    expect(x.s.get(ONE)!.error).toBe('HTTP 502')
  })

  it('waits for the rate-limit reset when that is later than the normal wait', async () => {
    const x = quiet()
    x.load(ONE)
    x.c.t += TTL
    x.c.fail = 'rate limit'
    x.c.paused = x.c.t + 5 * RETRY
    await x.entry(ONE)
    x.c.t = x.c.paused - 1
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(1)
    x.c.t += 1
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(2)
  })

  it('keeps the wait of one owner apart from the same number of another owner (class 4)', async () => {
    const x = quiet()
    x.load(ONE)
    x.c.t += TTL
    x.c.fail = 'HTTP 502'
    await x.entry(ONE)
    x.c.fail = ''
    await x.entry(TWO)
    expect(x.c.reads).toEqual(['org-one/6', 'org-two/6'])
    expect(x.s.get(TWO)!.board!.title).toBe('new')
  })

  it('an event during the wait starts no read, and the board is still read after it (classes 3 and 5)', async () => {
    const x = quiet()
    x.load(ONE)
    x.s.invalidate()
    x.c.fail = 'HTTP 502'
    await x.entry(ONE)
    x.s.invalidate()
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(1)
    x.c.t += RETRY
    x.c.fail = ''
    await x.entry(ONE)
    expect(x.s.get(ONE)!.board!.title).toBe('new')
  })

  it('a dirty board whose read failed is still out of date, before its TTL (class 3)', async () => {
    const x = quiet()
    x.load(ONE)
    x.s.invalidate()
    x.c.fail = 'HTTP 502'
    await x.entry(ONE)
    x.c.fail = ''
    x.c.t += RETRY
    expect(RETRY).toBeLessThan(TTL)
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(2)
  })
})

describe('a board that a local copy keeps current (#901)', () => {
  it('is not read on the TTL, and is read again when the copy is not current', async () => {
    const x = quiet()
    x.load(ONE, TWO)
    x.c.current = true
    x.c.t += 10 * TTL
    await x.entry(ONE)
    await x.entry(TWO)
    expect(x.c.reads).toEqual(['org-two/6'])   // only the board with no local copy
    x.c.current = false
    await x.entry(ONE)
    expect(x.c.reads).toEqual(['org-two/6', 'org-one/6'])
  })

  it('is read when it was never read, when an event was lost and when it is dirty', async () => {
    const x = quiet()
    x.c.current = true
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(1)
    x.c.t += 1
    x.s.expire('org-one/6')
    x.c.t += 1
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(2)
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(2)           // the read cleared the mark
    x.s.invalidate()
    x.c.t += 1
    await x.entry(ONE)
    expect(x.c.reads.length).toBe(3)
  })

  it('an item lost while the board is read keeps the board expired (class 5)', async () => {
    const x = live()
    x.s.expire('org-one/6')
    x.s.entry(ONE)
    x.tick(5)
    x.s.expire('org-one/6')
    x.fetches[0].resolve({...ONE, cards: []})
    await new Promise((r) => setTimeout(r, 0))
    x.s.entry(ONE)
    expect(x.fetches.length).toBe(2)
  })

  it('keeps the out-of-date mark across a restart, and loads a cache with no mark', async () => {
    const x = quiet()
    x.load(ONE, TWO)
    x.s.expire('org-one/6')
    x.s.setCursor(7)                           // the save that the board events make
    expect(x.c.saved.map((b) => !!b.stale)).toEqual([true, false])
    const y = quiet()
    y.c.current = true
    y.s.load({boards: x.c.saved})
    await y.entry(ONE)
    await y.entry(TWO)
    expect(y.c.reads).toEqual(['org-one/6'])
  })
})

describe('refresh(): a read on demand (#901)', () => {
  it('reads a fresh board, but not twice within the gap, also after a failure', async () => {
    const x = quiet()
    x.load(ONE)
    x.c.current = true
    expect(x.s.refresh(ONE)).toBe(false)       // just read
    x.c.t += GAP
    x.c.fail = 'HTTP 502'
    expect(x.s.refresh(ONE)).toBe(true)
    expect(x.s.refresh(ONE)).toBe(false)       // one flight
    await x.settle()
    expect(x.s.refresh(ONE)).toBe(false)       // the failed attempt counts
    x.c.t += GAP
    x.c.fail = ''
    expect(x.s.refresh(ONE)).toBe(true)
    await x.settle()
    expect(x.s.get(ONE)).toMatchObject({error: '', board: {title: 'new'}})
    expect(x.c.reads.length).toBe(2)
  })

  it('reads nothing during a rate-limit pause', async () => {
    const x = quiet()
    x.load(ONE)
    x.c.t += GAP
    x.c.paused = x.c.t + 1
    expect(x.s.refresh(ONE)).toBe(false)
    x.c.t += 1
    expect(x.s.refresh(ONE)).toBe(true)
  })
})
