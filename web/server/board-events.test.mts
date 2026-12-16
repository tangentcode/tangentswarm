// @vitest-environment node
// Tests of the live board changes (board-events.mts, tangentswarm #642): a swarm move patches
// the cached card with no GitHub call; webhooks ask for single items, in debounced batches under
// an hourly budget; the cursor moves on only after the change is in; a reset or a failed read
// falls back to a board read. No network: fetchItems and the feed child are fakes.
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest'
import {EventEmitter} from 'node:events'
import {PassThrough} from 'node:stream'
import {createBoardEvents, type Line} from './board-events.mts'
import {createBoardStore, type ItemRead} from './board-store.mts'

class FakeChild extends EventEmitter {
  stdout = new PassThrough()
  stderr = new PassThrough()
  exitCode: number | null = null
  signalCode: string | null = null
  kill(sig: string) { this.signalCode = sig; this.emit('close', null); return true }
  say(obj: unknown) { this.stdout.write(JSON.stringify(obj) + '\n') }
}

const card = (id: string, status: string, repo = 'org-one/app', number = 1) => ({id, status, repo, number})
const DEBOUNCE = 100
const GAP = 400
const BUDGET = 5

function setup(opts: {fail?: boolean; cost?: number; budget?: number; boards?: any[]} = {}) {
  const fetchBoard = vi.fn(async (b: any) => ({owner: b.owner, number: b.number, cards: []}))
  const store = createBoardStore({ttlMs: 600000, fetchBoard})
  store.load({boards: opts.boards || [
    {owner: 'org-one', number: 6, at: Date.now(), board: {owner: 'org-one', number: 6, cards: [card('I1', 'Backlog'), card('I2', 'Active', 'org-one/app', 2)]}},
    {owner: 'org-two', number: 6, at: Date.now(), board: {owner: 'org-two', number: 6, cards: [card('J1', 'Backlog', 'org-two/app', 2)]}},
  ]})
  const reads: string[][] = []
  const fetchItems = vi.fn(async (ids: string[]) => {
    reads.push(ids)
    if (opts.fail) throw new Error('HTTP 502')
    const items: ItemRead[] = ids.map((id) => ({id, board: {owner: 'org-one', number: 6}, card: {...card(id, 'Triage', 'org-one/app', 9), title: `t ${id}`}}))
    return {items, cost: opts.cost ?? 1}
  })
  const children: FakeChild[] = []
  const spawn = vi.fn(() => { const c = new FakeChild(); children.push(c); return c as any })
  const ev = createBoardEvents({
    store, fetchItems, command: 'py', args: (after) => (after === null ? ['f.py'] : ['f.py', '--after', String(after)]),
    debounceMs: DEBOUNCE, maxWaitMs: 1000, minGapMs: GAP, budget: opts.budget ?? BUDGET, idleMs: 60000, restartMs: 1000,
    spawn, log: () => {},
  })
  return {store, ev, reads, fetchItems, fetchBoard, children, spawn}
}
const statusOf = (store: any, owner: string, id: string) =>
  store.get({owner, number: 6}).board.cards.find((c: any) => c.id === id)?.status
const line = (events: any[], last: number, extra: Partial<Line> = {}): Line => ({ok: true, last, reset: false, events, ...extra})

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe('board events (#642)', () => {
  it('a swarm move sets the column at once, with no GitHub read, and moves the cursor', async () => {
    const x = setup()
    x.ev.apply(line([{id: 10, kind: 'move', item: 'I1', col: 'Active', board: 6, at: 1765846800}], 10))
    expect(statusOf(x.store, 'org-one', 'I1')).toBe('Active')
    expect(x.store.cursor).toBe(10)
    await vi.advanceTimersByTimeAsync(5000)
    expect(x.fetchItems).not.toHaveBeenCalled()
    expect(x.fetchBoard).not.toHaveBeenCalled()
  })

  it('the same move twice (a duplicate) changes nothing the second time', () => {
    const x = setup()
    const mv = {id: 10, kind: 'move' as const, item: 'I1', col: 'Active'}
    x.ev.apply(line([mv], 10))
    const rev = x.store.rev
    x.ev.apply(line([mv], 10))
    expect(x.store.rev).toBe(rev)
  })

  it('a move of a card that is not cached (a new card) reads that one item', async () => {
    const x = setup()
    x.ev.apply(line([{id: 11, kind: 'move', item: 'NEW', col: 'Triage'}], 11))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.reads).toEqual([['NEW']])
    expect(statusOf(x.store, 'org-one', 'NEW')).toBe('Triage')
  })

  it('batches many webhook asks into one item read, and never reads a whole board', async () => {
    const x = setup()
    x.ev.apply(line([
      {id: 1, kind: 'item', action: 'created', item: 'N1'},
      {id: 2, kind: 'item', action: 'created', item: 'N2'},
      {id: 3, kind: 'content', event: 'issues', action: 'closed', repo: 'org-one/app', number: 2},
      {id: 4, kind: 'item', action: 'created', item: 'N1'},
    ], 4))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.reads.length).toBe(1)
    expect(x.reads[0].sort()).toEqual(['I2', 'N1', 'N2'])
    expect(x.fetchBoard).not.toHaveBeenCalled()
  })

  it('keeps a gap between two reads', async () => {
    const x = setup()
    x.ev.apply(line([{id: 1, kind: 'item', action: 'created', item: 'N1'}], 1))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    x.ev.apply(line([{id: 2, kind: 'item', action: 'created', item: 'N2'}], 2))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.reads.length).toBe(1)
    await vi.advanceTimersByTimeAsync(GAP)
    expect(x.reads.length).toBe(2)
  })

  it('a Status webhook moves the card with no read; another field change is ignored', async () => {
    const x = setup()
    x.ev.apply(line([
      {id: 1, kind: 'item', action: 'edited', item: 'I1', field: 'Status', to: 'Done'},
      {id: 2, kind: 'item', action: 'edited', item: 'I2', field: 'Worker', to: null},
    ], 2))
    await vi.advanceTimersByTimeAsync(5000)
    expect(statusOf(x.store, 'org-one', 'I1')).toBe('Done')
    expect(x.fetchItems).not.toHaveBeenCalled()
  })

  it('a late Status webhook (older updated_at) does not undo a newer move; it reads the item (Codex on PR #643)', async () => {
    const x = setup()
    x.fetchItems.mockImplementationOnce(async (ids: string[]) => ({cost: 1,
      items: ids.map((id) => ({id, board: {owner: 'org-one', number: 6}, card: {...card(id, 'Done'), moved: '2026-12-16T01:00:05Z'}}))}))
    x.ev.apply(line([{id: 1, kind: 'move', item: 'I1', col: 'Active', at: Date.parse('2026-12-16T01:00:01Z') / 1000},
      {id: 2, kind: 'move', item: 'I1', col: 'Done', at: Date.parse('2026-12-16T01:00:06Z') / 1000}], 2))
    x.ev.apply(line([{id: 3, kind: 'item', action: 'edited', item: 'I1', field: 'Status', to: 'Active', updated: '2026-12-16T01:00:00Z', at: Date.parse('2026-12-16T01:00:09Z') / 1000}], 3))
    expect(statusOf(x.store, 'org-one', 'I1')).toBe('Done')
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.fetchItems.mock.calls.map((c) => c[0])).toEqual([['I1']])
    expect(statusOf(x.store, 'org-one', 'I1')).toBe('Done')
  })

  it('the webhook echo of the newest move reads nothing', async () => {
    const x = setup()
    x.ev.apply(line([{id: 1, kind: 'move', item: 'I1', col: 'Done', at: Date.parse('2026-12-16T01:00:06Z') / 1000},
      {id: 2, kind: 'item', action: 'edited', item: 'I1', field: 'Status', to: 'Done', updated: '2026-12-16T01:00:05Z'}], 2))
    await vi.advanceTimersByTimeAsync(5000)
    expect(x.fetchItems).not.toHaveBeenCalled()
  })

  it('a deleted or archived item leaves its board', () => {
    const x = setup()
    x.ev.apply(line([{id: 1, kind: 'item', action: 'archived', item: 'I1'}], 1))
    expect(statusOf(x.store, 'org-one', 'I1')).toBeUndefined()
  })

  it('an issue event reads only the cards of that repo and number, not a same number in another repo (class 4)', async () => {
    const x = setup()
    x.ev.apply(line([{id: 1, kind: 'content', event: 'issues', action: 'closed', repo: 'org-two/app', number: 2}], 1))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.reads).toEqual([['J1']])
  })

  it('a failed item read records no change and expires the board, so the TTL read fills it (class 3)', async () => {
    const x = setup({fail: true})
    const rev = x.store.rev
    x.ev.apply(line([{id: 1, kind: 'content', event: 'issues', action: 'edited', repo: 'org-one/app', number: 2}], 1))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.reads).toEqual([['I2']])
    expect(x.store.rev).toBe(rev)
    expect(x.store.get({owner: 'org-two', number: 6})!.at).toBeGreaterThan(Date.now() - 600000)   // not this board
    await x.store.entry({owner: 'org-one', number: 6})
    expect(x.fetchBoard).toHaveBeenCalledTimes(1)
  })

  it('stops reading items when the hourly budget is used, and reads again after the hour', async () => {
    const x = setup({cost: 3, budget: 5})
    for (let i = 0; i < 3; i += 1) {
      x.ev.apply(line([{id: i, kind: 'item', action: 'created', item: `N${i}`}], i))
      await vi.advanceTimersByTimeAsync(GAP + DEBOUNCE + 1)
    }
    expect(x.reads.length).toBe(2)            // 3 + 3 points: the third read waits
    await vi.advanceTimersByTimeAsync(3600000 + 2000)
    expect(x.reads.length).toBe(3)
  })

  it('a reset line marks every board out of date: the next read waits for a fresh board', async () => {
    const x = setup()
    x.ev.apply(line([], 500, {reset: true}))
    expect(x.store.get({owner: 'org-one', number: 6})!.dirty).toBeDefined()
    expect(x.store.cursor).toBe(500)
    await x.store.entry({owner: 'org-one', number: 6})
    expect(x.fetchBoard).toHaveBeenCalledTimes(1)
  })

  it('an item read asked for before a later move does not undo the move (out of order, class 5)', async () => {
    const x = setup()
    let release: (v: any) => void = () => {}
    x.fetchItems.mockImplementationOnce((ids: string[]) => new Promise((r) => {
      release = () => r({cost: 1, items: ids.map((id) => ({id, board: {owner: 'org-one', number: 6}, card: {...card(id, 'Backlog'), title: 'fresh'}}))})
    }))
    x.ev.apply(line([{id: 1, kind: 'content', event: 'issues', action: 'edited', repo: 'org-one/app', number: 1}], 1))
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    x.ev.apply(line([{id: 2, kind: 'move', item: 'I1', col: 'Active'}], 2))   // while the read runs
    release(null)
    await vi.advanceTimersByTimeAsync(0)
    const c = x.store.get({owner: 'org-one', number: 6})!.board!.cards!.find((y: any) => y.id === 'I1')!
    expect(c.status).toBe('Active')
    expect(c.title).toBe('fresh')
  })

  it('starts the feed at the saved cursor, and settled() waits for the first line and the reads', async () => {
    const x = setup()
    x.store.setCursor(77)
    x.ev.touch()
    expect(x.spawn.mock.calls[0][1]).toEqual(['f.py', '--after', '77'])
    let settled = false
    x.ev.settled(5000).then(() => { settled = true })
    await vi.advanceTimersByTimeAsync(10)
    expect(settled).toBe(false)
    x.children[0].say(line([{id: 80, kind: 'item', action: 'created', item: 'N1'}], 80))
    await vi.advanceTimersByTimeAsync(10)
    expect(settled).toBe(false)               // the item is not read yet
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 10)
    expect(settled).toBe(true)
    expect(statusOf(x.store, 'org-one', 'N1')).toBe('Triage')
    expect(x.store.cursor).toBe(80)
    x.ev.stop()
  })

  it('settled() gives up after its time limit, and does not wait when the feed does not run', async () => {
    const x = setup()
    await x.ev.settled(1000)                  // not running: at once
    x.ev.touch()
    let settled = false
    x.ev.settled(1000).then(() => { settled = true })
    await vi.advanceTimersByTimeAsync(1001)
    expect(settled).toBe(true)
    x.ev.stop()
  })

  it('stops the feed when no page read the boards for idleMs', async () => {
    const x = setup()
    x.ev.touch()
    expect(x.ev.running).toBe(true)
    await vi.advanceTimersByTimeAsync(70000)
    expect(x.ev.running).toBe(false)
    expect(x.children[0].signalCode).toBe('SIGTERM')
  })

  it('holds the cursor before an event whose item read is not done, then moves it on (class 3)', async () => {
    const x = setup()
    x.store.setCursor(10)
    x.ev.apply(line([{id: 12, kind: 'move', item: 'I1', col: 'Active'}, {id: 14, kind: 'item', action: 'created', item: 'N1'}], 20))
    expect(x.store.cursor).toBe(13)          // the move is in; the item read of event 14 is not
    await vi.advanceTimersByTimeAsync(DEBOUNCE + 1)
    expect(x.store.cursor).toBe(20)
  })

  it('a line that is not ok changes nothing, also not the cursor', () => {
    const x = setup()
    x.store.setCursor(5)
    x.ev.apply({ok: false, error: 'events DB: locked'})
    expect(x.store.cursor).toBe(5)
  })
})
