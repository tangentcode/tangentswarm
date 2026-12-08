// The board cache of the status page: one entry per owner/number (two owners can both
// have a project 6), a single flight per board, a TTL, and a persisted copy. server.mts
// builds one store; board-store.test.mts tests it without GitHub.
export const boardKey = (owner: unknown, number: unknown): string =>
  `${String(owner || '').toLowerCase()}/${number}`

export type Board = {number: number; owner: string; [k: string]: unknown}
export type Entry = {at?: number; board?: Board; error: string}
export type BoardRef = {owner: string; number: number}

export function createBoardStore(opts: {
  fetchBoard: (b: BoardRef) => Promise<Board>
  ttlMs: number
  now?: () => number
  save?: (persisted: {number: number; owner: string; at: number; board: Board}[]) => void
  log?: (msg: string) => void
}) {
  const now = opts.now || Date.now
  const cache = new Map<string, Entry>()
  const inflight = new Map<string, Promise<void>>()

  function load(raw: {boards?: any[]} | null): void {
    for (const b of (raw && raw.boards) || []) {
      const owner = b && (b.owner || (b.board && b.board.owner))
      if (b && Number.isInteger(b.number) && b.board && owner) {
        cache.set(boardKey(owner, b.number), {at: b.at, board: b.board, error: ''})
      }
    }
  }

  function persisted() {
    return [...cache.values()]
      .filter((v) => v.board)
      .map((v) => ({number: v.board!.number, owner: v.board!.owner, at: v.at as number, board: v.board!}))
  }

  function entry(b: BoardRef): Promise<void> {
    const key = boardKey(b.owner, b.number)
    const hit = cache.get(key)
    const fresh = hit && hit.board && now() - (hit.at || 0) < opts.ttlMs
    if (!fresh && !inflight.has(key)) {
      const pr = opts.fetchBoard(b)
        .then((board) => {
          cache.set(key, {at: now(), board, error: ''})
          if (opts.save) opts.save(persisted())
        })
        .catch((e: Error) => {
          const old = cache.get(key) || {error: ''}
          cache.set(key, {...old, error: e.message})
          if (opts.log) opts.log(`board ${key}: ${e.message}`)
        })
        .finally(() => { inflight.delete(key) })
      inflight.set(key, pr)
    }
    // first read ever: wait for it; afterwards serve the cache and refresh in the background
    return hit && hit.board ? Promise.resolve() : inflight.get(key) || Promise.resolve()
  }

  const get = (b: BoardRef): Entry | undefined => cache.get(boardKey(b.owner, b.number))
  return {entry, get, load, persisted, cache}
}
