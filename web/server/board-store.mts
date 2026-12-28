// The board cache of the status page: one entry per owner/number (two owners can both
// have a project 6), a single flight per board, a TTL, and a persisted copy. server.mts
// builds one store; board-store.test.mts tests it without GitHub.
//
// The board events (tangentswarm #642, board-events.mts) patch single cards in the cache:
// applyMove sets a card's column from a swarm move or a Status webhook, and applyItems puts
// in the refetched items. A patch never changes the board's read time `at`: the TTL refresh
// stays the fallback for missed events. Each patch bumps `rev` and calls onChange.
//   - A read that was asked for before a card was patched does not undo the patch: a full
//     board read keeps the cards patched after it started, and an item read keeps the column
//     of a move that came after the read was asked for (out of order, #642).
//   - invalidate(key) marks a board dirty: the next entry() reads it again and waits for the
//     read, so a reload never shows a board that an event said is out of date.
// GitHub reads are few (tangentswarm #901): the TTL is slow, a board that another local copy
// keeps current (`current`, the Project 4 snapshot) is not read on the TTL at all, a failed
// read is not tried again before `retryAt`, and refresh() is the read on demand (Reload).
import {liveColumn} from './column-names.mts'

export const boardKey = (owner: unknown, number: unknown): string =>
  `${String(owner || '').toLowerCase()}/${number}`

export type Card = {id?: string; status?: string; repo?: string; number?: number | null; moved?: string; [k: string]: unknown}
export type Board = {number: number; owner: string; cards?: Card[]; [k: string]: unknown}
// dirty: when an event marked the board out of date (now()); cleared by a read that started later
// expired: when a change was lost (a failed item read): read again in the background, whatever
// the TTL says. tried: when the last failed read ended. retryAt: no read by itself before this.
export type Entry = {at?: number; board?: Board; error: string; dirty?: number; expired?: number; tried?: number; retryAt?: number}
// stale: the board was dirty or expired when it was saved, so a restart must read it again
export type Saved = {number: number; owner: string; at: number; board: Board; stale?: boolean}
export type BoardRef = {owner: string; number: number}
// One refetched project item: card null when the item is gone (deleted, archived, not found).
export type ItemRead = {id: string; board?: BoardRef | null; card: Card | null}

export function createBoardStore(opts: {
  fetchBoard: (b: BoardRef) => Promise<Board>
  ttlMs: number
  now?: () => number
  retryMs?: number                          // the wait after a failed read (default: the TTL)
  refreshGapMs?: number                     // refresh() reads a board at most once in this time
  pausedUntil?: () => number                // the rate-limit reset (ms), 0 when not paused
  current?: (b: BoardRef) => boolean        // true: a local copy covers this board, no TTL read
  save?: (persisted: Saved[], cursor: number | null) => void
  log?: (msg: string) => void
  onChange?: () => void
}) {
  const now = opts.now || Date.now
  const retryMs = opts.retryMs ?? opts.ttlMs
  const pausedUntil = opts.pausedUntil || (() => 0)
  const cache = new Map<string, Entry>()
  const inflight = new Map<string, Promise<void>>()
  const touched = new Map<string, number>()   // card id -> when a patch last changed it (now())
  const moves = new Map<string, number>()     // card id -> when a move set its column (now())
  const gone = new Map<string, number>()      // card id -> when it was removed (now()): a tombstone
  // card id -> the source time (ms) of the newest move applied: GitHub's updated_at of a Status
  // webhook, or the time of a swarm move row (Codex on PR #643: delivery order is not change order)
  const ver = new Map<string, number>()
  let cursor: number | null = null            // the last events DB row applied (board-events.mts)
  let rev = 0

  function load(raw: {boards?: any[]; events_after?: unknown} | null): void {
    for (const b of (raw && raw.boards) || []) {
      const owner = b && (b.owner || (b.board && b.board.owner))
      if (b && Number.isInteger(b.number) && b.board && owner) {
        // #690: a cache saved by an older server can hold an internal name ("Parked", "Pending")
        const opts = b.board.options as string[] | undefined
        const cards = Array.isArray(b.board.cards)
          ? b.board.cards.map((c: Card) => (c && c.status ? {...c, status: liveColumn(c.status, opts)} : c))
          : b.board.cards
        cache.set(boardKey(owner, b.number), {at: b.at, board: {...b.board, cards}, error: '', ...(b.stale ? {expired: now()} : {})})
      }
    }
    const c = raw && raw.events_after
    if (Number.isInteger(c)) cursor = c as number
  }

  function persisted(): Saved[] {
    return [...cache.values()]
      .filter((v) => v.board)
      .map((v) => ({number: v.board!.number, owner: v.board!.owner, at: v.at as number, board: v.board!,
        ...(v.dirty !== undefined || v.expired !== undefined ? {stale: true} : {})}))
  }

  const save = () => { if (opts.save) opts.save(persisted(), cursor) }
  const changed = () => { rev += 1; save(); if (opts.onChange) opts.onChange() }

  // Read a board from GitHub, one flight per board.
  function read(b: BoardRef): void {
    const key = boardKey(b.owner, b.number)
    if (!inflight.has(key)) {
      const started = now()
      const pr = opts.fetchBoard(b)
        .then((board) => {
          const old = cache.get(key)
          // the cards patched while the board was read are newer than this read: keep them
          if (old && old.board && Array.isArray(board.cards)) {
            const mine = new Map((old.board.cards || []).map((c) => [c.id, c]))
            const kept: Card[] = []
            for (const c of board.cards) {
              const t = c.id ? touched.get(c.id) : undefined
              if (t !== undefined && t >= started) {
                const m = mine.get(c.id)
                if (m) kept.push(m)   // a card removed by a patch stays removed
              } else kept.push(c)
            }
            const have = new Set(board.cards.map((c) => c.id))
            for (const c of old.board.cards || []) {
              const t = c.id ? touched.get(c.id) : undefined
              if (t !== undefined && t >= started && !have.has(c.id)) kept.push(c)
            }
            board = {...board, cards: kept}
          }
          const d = old && old.dirty !== undefined && old.dirty > started ? old.dirty : undefined
          const x = old && old.expired !== undefined && old.expired > started ? old.expired : undefined
          cache.set(key, {at: now(), board, error: '', dirty: d, expired: x})
          changed()
        })
        .catch((e: Error) => {
          const old = cache.get(key) || {error: ''}
          // Never wait on a failing read, but keep the mark: a dirty board is still out of date.
          // #901: the failed attempt counts, so the next boards read does not try again at once.
          const t = now()
          cache.set(key, {...old, error: e.message, dirty: undefined, expired: old.expired ?? old.dirty,
            tried: t, retryAt: Math.max(t + retryMs, pausedUntil())})
          if (opts.log) opts.log(`board ${key}: ${e.message}`)
        })
        .finally(() => { inflight.delete(key) })
      inflight.set(key, pr)
    }
  }

  function entry(b: BoardRef): Promise<void> {
    const key = boardKey(b.owner, b.number)
    const hit = cache.get(key)
    const due = !hit || !hit.board || hit.dirty !== undefined || hit.expired !== undefined
      || (now() - (hit.at || 0) >= opts.ttlMs && !(opts.current && opts.current(b)))
    const held = !!hit && hit.retryAt !== undefined && now() < hit.retryAt
    if (due && !held) read(b)
    // first read ever, or a board an event marked out of date: wait for it; otherwise serve
    // the cache and refresh in the background
    return hit && hit.board && hit.dirty === undefined ? Promise.resolve() : inflight.get(key) || Promise.resolve()
  }

  // Read a board on demand (the Reload button), in the background: onChange tells when it is
  // in. Not during a rate-limit pause, and not within refreshGapMs of the last read or attempt.
  function refresh(b: BoardRef): boolean {
    const key = boardKey(b.owner, b.number)
    const hit = cache.get(key)
    const last = hit ? Math.max(hit.at || 0, hit.tried || 0) : -Infinity
    if (inflight.has(key) || now() < pausedUntil() || now() - last < (opts.refreshGapMs || 0)) return false
    read(b)
    return true
  }

  const get = (b: BoardRef): Entry | undefined => cache.get(boardKey(b.owner, b.number))

  // Mark a board (or every board) out of date: the next entry() reads it and waits.
  function invalidate(key?: string): void {
    const t = now()
    for (const [k, e] of cache) if (key === undefined || k === key) e.dirty = t
  }

  // Mark a board old, so the next entry() refreshes it in the background (a failed item read).
  // It is a mark, not an old `at`: a board with a current local copy is read again too (#901).
  function expire(key: string): void {
    const e = cache.get(key)
    if (e) e.expired = now()
  }

  // Every cached card of a project item id, with its board key.
  function find(id: string): {key: string; board: Board; i: number}[] {
    const out: {key: string; board: Board; i: number}[] = []
    for (const [key, e] of cache) {
      const cards = (e.board && e.board.cards) || []
      const i = cards.findIndex((c) => c.id === id)
      if (i >= 0) out.push({key, board: e.board!, i})
    }
    return out
  }

  // The item ids of the cards of one issue or PR (repo "owner/name", any case), on any board.
  function itemsOf(repo: string, number: number): {id: string; key: string}[] {
    const r = repo.toLowerCase()
    const out: {id: string; key: string}[] = []
    for (const [key, e] of cache) {
      for (const c of (e.board && e.board.cards) || []) {
        if (c.id && c.number === number && String(c.repo || '').toLowerCase() === r) out.push({id: c.id, key})
      }
    }
    return out
  }

  // A move (a swarm move or a Status webhook): set the column of the item's card. atIso is the
  // source time of the change. Returns 'moved', 'same' (already there), 'unknown' (no such
  // card) or 'stale': the card already has a newer change (a late or out-of-order webhook,
  // Codex on PR #643). A stale move changes nothing; the caller reads the item when it can.
  function applyMove(id: string, col: string, atIso: string): 'moved' | 'same' | 'unknown' | 'stale' {
    const hits = find(id)
    if (!hits.length) return 'unknown'
    const at = msOf(atIso)
    const newest = Math.max(ver.get(id) ?? -Infinity, ...hits.map((h) => msOf(h.board.cards![h.i].moved)))
    // #690: a swarm move names the column by its internal key ("Pending", an old "Parked"):
    // each board gets the name of its own Status option
    const to = (h: {board: Board}): string => liveColumn(col, h.board.options as string[] | undefined)
    if (hits.every((h) => h.board.cards![h.i].status === to(h))) {
      // no change to draw, but a newer move still sets the order marker (Codex on PR #643): an
      // item read in flight may hold an older column, and it must not put the card back
      if (at >= newest) { moves.set(id, now()); ver.set(id, at) }
      return 'same'
    }
    if (at < newest) return 'stale'
    const t = now()
    moves.set(id, t)
    ver.set(id, at)
    for (const h of hits) {
      const cards = h.board.cards!
      const c = cards[h.i]
      const name = to(h)
      if (c.status === name) continue
      cards[h.i] = {...c, status: name, moved: new Date(at).toISOString()}
      touched.set(id, t)
    }
    changed()
    return 'moved'
  }

  // Remove the card of an item (deleted or archived) from every board.
  function removeItem(id: string): boolean {
    let any = false
    for (const h of find(id)) {
      h.board.cards = h.board.cards!.filter((c) => c.id !== id)
      any = true
    }
    const t = now()
    gone.set(id, t)   // also with no card: an item read asked for before this must not add it back
    if (any) { touched.set(id, t); changed() }
    return any
  }

  // Put in refetched items. askedAt: when the read was asked for (now() then). A move that
  // came after that keeps its column. An item on a board that is not cached is skipped.
  function applyItems(items: ItemRead[], askedAt: number): number {
    let n = 0
    const t = now()
    for (const it of items) {
      if (!it.card) {
        for (const h of find(it.id)) { h.board.cards = h.board.cards!.filter((c) => c.id !== it.id); n += 1 }
        touched.set(it.id, t)
        gone.set(it.id, t)
        continue
      }
      // a removal after the read was asked for is newer than the read: the card stays gone
      const rm = gone.get(it.id)
      if (rm !== undefined && rm >= askedAt) continue
      const key = it.board ? boardKey(it.board.owner, it.board.number) : ''
      const e = key ? cache.get(key) : undefined
      if (!e || !e.board) continue
      const cards = (e.board.cards = e.board.cards || [])
      let card = it.card
      const mv = moves.get(it.id)
      const i = cards.findIndex((c) => c.id === it.id)
      // a move applied after the read was asked for wins, unless the read item is newer than
      // that move by source time (its updatedAt): the order is the source time, as in applyMove
      if (mv !== undefined && mv >= askedAt && i >= 0 && !(msOf(card.moved) > (ver.get(it.id) ?? -Infinity))) {
        card = {...card, status: cards[i].status, moved: cards[i].moved}
      }
      if (i >= 0) {
        if (JSON.stringify(cards[i]) === JSON.stringify(card)) continue
        cards[i] = card
      } else cards.push(card)
      touched.set(it.id, t)
      n += 1
    }
    if (n) changed()
    return n
  }

  function msOf(iso: unknown): number {
    const v = Date.parse(String(iso || ''))
    return Number.isFinite(v) ? v : -Infinity
  }

  function setCursor(id: number): void {
    if (id === cursor) return
    cursor = id
    save()
  }

  return {
    entry, refresh, get, load, persisted, cache, invalidate, expire, itemsOf, applyMove, applyItems, removeItem, setCursor,
    get cursor() { return cursor },
    get rev() { return rev },
  }
}
