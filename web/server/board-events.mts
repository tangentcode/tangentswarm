// Live board changes for the status page (tangentswarm #642).
//
// createBoardEvents({...}) follows board_events.py, which reads the swarm events DB (the same
// DB as the events list), and patches the board cache (board-store.mts) with each change:
//   - move (a swarm card move): set the card's column at once, with no GitHub call. A move of
//     a card that is not cached (a new card) asks for the item.
//   - item (a projects_v2_item webhook): a Status change sets the column like a move;
//     deleted or archived removes the card; created, restored, converted and other field
//     changes ask for the item.
//   - content (an issues or pull_request webhook): asks for the items of the cards of that
//     issue or PR (a close, a merge, a new title or label).
// The items are read in batches (fetchItems: one GraphQL nodes() query for up to maxBatch
// ids), debounced (debounceMs after the last ask, at least minGapMs between two reads), and
// never more than budget points in an hour. A full board read per event never happens. A
// failed read expires the boards of those items, so the TTL read fills the gap.
//
// The follower runs only while the page reads the boards: touch() starts it, and it stops
// idleMs after the last touch(). It starts at the cursor that the store saved, so the events
// of the time it was stopped are applied too. With no cursor, or a gap the feed cannot read
// ("reset"), every board is marked out of date: the next read waits for a fresh board.
// The cursor moves on only after the line's changes are in the cache: it stays before the
// oldest event whose item read is not done yet (a failed read expires the boards instead).
import { spawn as nodeSpawn } from 'node:child_process';
import type { ChildProcess, SpawnOptions } from 'node:child_process';
import type { ItemRead } from './board-store.mts';

export type BoardEvent =
  | {id: number; kind: 'move'; item: string; col: string; board?: number | null; repo?: string; at?: number}
  | {id: number; kind: 'item'; action: string; item: string; owner?: string; project?: number | null; field?: string; to?: string | null; updated?: string | null; at?: number}
  | {id: number; kind: 'content'; event: string; action: string; repo: string; number: number; at?: number};

export type Line = {ok: boolean; last?: number | null; reset?: boolean; events?: BoardEvent[]; error?: string};

export interface Store {
  cursor: number | null;
  applyMove(id: string, col: string, atIso: string): 'moved' | 'same' | 'unknown' | 'stale';
  applyItems(items: ItemRead[], askedAt: number): number;
  removeItem(id: string): boolean;
  itemsOf(repo: string, number: number): {id: string; key: string}[];
  invalidate(key?: string): void;
  expire(key: string): void;
  setCursor(id: number): void;
  cache: Map<string, unknown>;
}

export interface BoardEventsOptions {
  store: Store;
  fetchItems: (ids: string[]) => Promise<{items: ItemRead[]; cost: number}>;
  command: string;
  args: (after: number | null) => string[];
  debounceMs?: number;
  maxWaitMs?: number;
  minGapMs?: number;
  maxBatch?: number;
  budget?: number;          // GraphQL points per hour for item reads
  idleMs?: number;
  restartMs?: number;
  spawn?: (command: string, args: string[], opts: SpawnOptions) => ChildProcess;
  now?: () => number;
  log?: (msg: string) => void;
}

const HOUR = 3600000;
const isoOf = (s: number | undefined, now: number): string => new Date(s ? s * 1000 : now).toISOString();

export function createBoardEvents({
  store, fetchItems, command, args,
  debounceMs = 1500, maxWaitMs = 5000, minGapMs = 4000, maxBatch = 50, budget = 600,
  idleMs = 300000, restartMs = 5000,
  spawn = nodeSpawn, now = Date.now, log = (m: string) => console.error(m),
}: BoardEventsOptions) {
  const queue = new Set<string>()          // item ids to read
  const keysOf = new Map<string, Set<string>>()   // item id -> board keys to expire if its read fails
  let timer: ReturnType<typeof setTimeout> | null = null
  let reading: Promise<void> | null = null
  let lastRead = -Infinity
  const spent: {at: number; cost: number}[] = []
  let child: ChildProcess | null = null
  let startedAt = -Infinity
  let lastTouch = 0
  let idleTimer: ReturnType<typeof setInterval> | null = null
  let caughtUp = false
  let waiters: Array<() => void> = []

  const used = (): number => {
    const t = now() - HOUR
    while (spent.length && spent[0].at < t) spent.shift()
    return spent.reduce((s, x) => s + x.cost, 0)
  }

  // over the hourly budget, the waiting items do not hold a page read up (the TTL read is the fallback)
  let blocked = false
  let firstAsk: number | null = null   // the oldest ask since the last read: the debounce waits at most maxWaitMs
  function idle(): boolean { return caughtUp && !reading && (blocked || (!queue.size && !timer)) }
  function wake(): void {
    if (!idle()) return
    const w = waiters
    waiters = []
    for (const f of w) f()
  }

  // The cursor stays before the oldest event whose item read is not done, so a restart
  // applies that event again (replays are harmless: a move to the same column is no change).
  const since = new Map<string, number>()   // item id -> the oldest event id that asked for it
  let seen: number | null = null            // the `last` of the newest line
  function save(): void {
    if (seen === null) return
    let safe = seen
    for (const v of since.values()) safe = Math.min(safe, v - 1)
    if (store.cursor === null || safe > store.cursor) store.setCursor(safe)
  }

  function ask(id: string, key?: string, eventId?: number): void {
    queue.add(id)
    if (Number.isInteger(eventId) && !since.has(id)) since.set(id, eventId as number)
    if (key) (keysOf.get(id) || keysOf.set(id, new Set()).get(id)!).add(key)
    schedule(debounceMs)
  }

  function schedule(delay: number): void {
    if (reading || blocked) return         // the read's end (or the budget timer) schedules the next one
    if (timer) clearTimeout(timer)
    if (firstAsk === null) firstAsk = now()
    const wait = Math.max(Math.min(delay, firstAsk + maxWaitMs - now()), lastRead + minGapMs - now(), 0)
    timer = setTimeout(() => { timer = null; flush() }, wait)
    timer.unref?.()
  }

  function flush(): void {
    blocked = false
    firstAsk = null
    if (reading || !queue.size) { wake(); return }
    if (used() >= budget) {
      blocked = true
      // over the hourly budget: read nothing now; try again when the oldest read leaves the hour
      const retry = spent.length ? spent[0].at + HOUR - now() + 1000 : minGapMs
      log(`board events: item read budget (${budget}/h) used, ${queue.size} items wait`)
      for (const id of queue) for (const k of keysOf.get(id) || []) store.expire(k)
      timer = setTimeout(() => { timer = null; flush() }, Math.max(retry, minGapMs))
      timer.unref?.()
      wake()
      return
    }
    const ids = [...queue].slice(0, maxBatch)
    for (const id of ids) queue.delete(id)
    const askedAt = now()
    lastRead = askedAt
    reading = fetchItems(ids)
      .then(({items, cost}) => {
        spent.push({at: now(), cost: Math.max(1, cost || 0)})
        store.applyItems(items, askedAt)
        for (const id of ids) { keysOf.delete(id); if (!queue.has(id)) since.delete(id) }
        save()
      })
      .catch((e: Error) => {
        spent.push({at: now(), cost: 1})
        log(`board events: item read failed: ${e.message}`)
        // the TTL read fills the gap: expire the boards of these items (all of them when unknown)
        for (const id of ids) {
          const keys = keysOf.get(id)
          if (keys && keys.size) for (const k of keys) store.expire(k)
          else for (const k of store.cache.keys()) store.expire(k)
          keysOf.delete(id)
          if (!queue.has(id)) since.delete(id)   // the expired board covers it: the TTL read
        }
        save()
      })
      .finally(() => {
        reading = null
        if (queue.size) schedule(0)
        else wake()
      })
  }

  // Apply one line of the feed. Exported for tests through the returned object.
  function apply(line: Line): void {
    if (!line || !line.ok) {
      if (line && line.error) log(`board events: ${line.error}`)
      return
    }
    if (line.reset) store.invalidate()
    for (const e of line.events || []) {
      const at = isoOf(e.at, now())
      if (e.kind === 'move') {
        const r = store.applyMove(e.item, e.col, at)
        if (r === 'unknown' || r === 'stale') ask(e.item, undefined, e.id)
      } else if (e.kind === 'item') {
        if (e.action === 'deleted' || e.action === 'archived') store.removeItem(e.item)
        else if (e.action === 'edited' && e.to && (e.field || '').toLowerCase() === 'status') {
          // the order of a webhook is its item's updated_at, not when it came (Codex on PR #643);
          // a stale one asks for the item, so the cache ends at GitHub's state
          const r = store.applyMove(e.item, e.to, e.updated || at)
          if (r === 'unknown' || r === 'stale') ask(e.item, undefined, e.id)
        } else if (e.action === 'edited' && e.field && e.field.toLowerCase() !== 'status') {
          // another field (Worker, a date): the board shows none of them
        } else ask(e.item, undefined, e.id)
      } else if (e.kind === 'content') {
        for (const h of store.itemsOf(e.repo, e.number)) ask(h.id, h.key, e.id)
      }
    }
    if (line.reset && Number.isInteger(line.last)) {
      since.clear()                        // every board is read again: no item read holds the place
      store.setCursor(line.last as number)
    }
    if (Number.isInteger(line.last)) { seen = line.last as number; save() }
    if (!caughtUp) { caughtUp = true; wake() }
  }

  function stop(): void {
    if (idleTimer) { clearInterval(idleTimer); idleTimer = null }
    const c = child
    child = null
    caughtUp = false
    if (c && c.exitCode === null && c.signalCode === null) c.kill('SIGTERM')
    const w = waiters
    waiters = []
    for (const f of w) f()
  }

  function start(): void {
    startedAt = now()
    caughtUp = false
    let c: ChildProcess
    try {
      c = spawn(command, args(store.cursor), {stdio: ['ignore', 'pipe', 'pipe'], env: {...process.env}})
    } catch (e) {
      log(`board events: spawn: ${(e as Error).message}`)
      return
    }
    child = c
    let buf = ''
    let err = ''
    c.stdout?.setEncoding('utf8')
    c.stdout?.on('data', (d: string) => {
      if (child !== c) return
      buf += d
      let i: number
      while ((i = buf.indexOf('\n')) >= 0) {
        const text = buf.slice(0, i).trim()
        buf = buf.slice(i + 1)
        if (!text) continue
        let line: Line
        try { line = JSON.parse(text) } catch { log('board events: a line that is not JSON'); continue }
        apply(line)
      }
      if (buf.length > (8 << 20)) { log('board events: line too long, dropped'); buf = '' }
    })
    c.stderr?.on('data', (d: Buffer) => { err = (err + d).slice(-2000) })
    const gone = (why: string) => {
      if (child !== c) return
      child = null
      caughtUp = false
      log(`board events: ${why}${err ? `: ${err.trim().split('\n').pop()}` : ''}`)
      const w = waiters
      waiters = []
      for (const f of w) f()
    }
    c.on('error', (e) => gone(`spawn: ${e.message}`))
    c.on('close', (code) => gone(`feed ended (exit ${code})`))
    if (!idleTimer) {
      idleTimer = setInterval(() => { if (now() - lastTouch >= idleMs) stop() }, Math.max(1000, Math.min(idleMs, 10000)))
      idleTimer.unref?.()
    }
  }

  // A page reads the boards: keep the follower running (start it when it does not run).
  function touch(): void {
    lastTouch = now()
    if (!child && now() - startedAt >= restartMs) start()
  }

  // Wait until the follower caught up and every asked item was read, at most ms. A follower
  // that does not run (no DB, a crash) does not hold the read up.
  function settled(ms: number): Promise<void> {
    if (!child || idle()) return Promise.resolve()
    return new Promise((resolve) => {
      let done = false
      const fin = () => { if (!done) { done = true; clearTimeout(t); resolve() } }
      const t = setTimeout(() => { waiters = waiters.filter((f) => f !== fin); fin() }, ms)
      t.unref?.()
      waiters.push(fin)
    })
  }

  return {
    touch, stop, settled, apply,
    get running() { return child !== null },
    get pending() { return queue.size },
  }
}
