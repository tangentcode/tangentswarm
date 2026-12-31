// The boards of the status page's Boards view (tangentswarm #512): every open project of the
// owners of the swarm's boards, not only the boards in config.toml. A new project of the org
// shows up with no code change. A board the swarm does not run is read-only like the rest of
// the page, and it is marked swarm: false.
//
// The project list of an owner is one cheap GraphQL query (server.mts), kept ttlMs with a
// single flight. When the read fails, the last good list stays; with no list at all the page
// shows the configured boards. board-list.test.mts tests this module without GitHub.
import { boardKey } from './board-store.mts'

export type Configured = {number: number; owner: string; repos?: string[]; columns?: string[]; name?: string;
  tracking_only?: boolean; card_icon?: string}
export type Project = {owner: string; number: number; title?: string; url?: string; closed?: boolean}
export type ListedBoard = {
  number: number
  owner: string
  key: string        // owner/number: a project number is not unique across owners
  label: string      // the short name on the grid (mn, meth, ...)
  name: string       // the full name, for the tooltip ('' when not known yet)
  url: string
  repos: string[]
  columns: string[]
  swarm: boolean     // false: the swarm does not run this board
  prefixes: Record<string, string>  // owner/repo (lower case) -> ticket prefix of its rows (#770)
  trackingOnly: boolean   // its cards are worked outside the swarm (#1017)
  cardIcon: string        // the shape of its issue cards: square, triangle or play (#1017)
}

const OWNER_RE = /^[A-Za-z0-9-]{1,39}$/
const validRef = (b: {owner?: unknown; number?: unknown}): boolean =>
  Number.isInteger(b.number) && OWNER_RE.test(String(b.owner || ''))

// The label of a board with no label in the config: its name as a short slug, else p<number>.
export function defaultLabel(name: unknown, number: number): string {
  const slug = String(name || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 16)
  return slug.replace(/-+$/, '') || `p${number}`
}

function labelOf(labels: Record<string, unknown>, owner: string, number: number, name: string): string {
  for (const [k, v] of Object.entries(labels || {})) {
    if (k.toLowerCase() === boardKey(owner, number) && typeof v === 'string' && v.trim()) return v.trim()
  }
  return defaultLabel(name, number)
}

// The ticket prefix of each repo (tangentswarm #770, webconfig.repo_prefixes): keys lower case,
// values trimmed. A key that is no owner/repo or an empty value is left out.
export function cleanPrefixes(prefixes: Record<string, unknown> | null | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(prefixes && typeof prefixes === 'object' ? prefixes : {})) {
    const key = k.trim().toLowerCase()
    if (/^[^/\s]+\/[^/\s]+$/.test(key) && typeof v === 'string' && v.trim()) out[key] = v.trim()
  }
  return out
}

// The boards to show: the configured boards in config order (also when GitHub says closed, or
// says nothing), then every other open project by owner and number.
export function mergeBoards(configured: Configured[], projects: Project[], labels: Record<string, unknown> = {},
  repoPrefixes: Record<string, unknown> = {}): ListedBoard[] {
  const prefixes = cleanPrefixes(repoPrefixes)
  const byKey = new Map<string, Project>()
  for (const p of projects || []) if (p && validRef(p)) byKey.set(boardKey(p.owner, p.number), p)
  const out: ListedBoard[] = []
  const seen = new Set<string>()
  for (const b of configured || []) {
    if (!b || !validRef(b)) continue
    const key = boardKey(b.owner, b.number)
    if (seen.has(key)) continue
    seen.add(key)
    const p = byKey.get(key)
    const name = (p && p.title) || ''
    out.push({
      number: b.number, owner: b.owner, key, label: labelOf(labels, b.owner, b.number, name || b.name || ''),
      name, url: (p && p.url) || '', repos: [...(b.repos || [])], columns: [...(b.columns || [])], swarm: true, prefixes: {...prefixes},
      trackingOnly: b.tracking_only === true, cardIcon: b.card_icon || 'square',
    })
  }
  const rest = [...byKey.entries()].filter(([key, p]) => !seen.has(key) && !p.closed)
    .sort(([, a], [, b]) => a.owner.toLowerCase().localeCompare(b.owner.toLowerCase()) || a.number - b.number)
  for (const [key, p] of rest) {
    out.push({
      number: p.number, owner: p.owner, key, label: labelOf(labels, p.owner, p.number, p.title || ''),
      name: p.title || '', url: p.url || '', repos: [], columns: [], swarm: false, prefixes: {...prefixes},
      trackingOnly: false, cardIcon: 'square',
    })
  }
  return out
}

// The boards that ?board= names: all of them, one owner/number key, or a bare number (every
// owner's board of that number).
export function pickBoards<T extends {key: string; number: number}>(boards: T[], want: string | null): T[] {
  if (!want || want === 'all') return boards
  const w = want.toLowerCase()
  return boards.filter((b) => (w.includes('/') ? b.key === w : String(b.number) === w))
}

// The project lists, one per owner: a TTL, a single flight per owner, and the last good list
// kept when a read fails.
export function createProjectLists(opts: {
  fetchProjects: (owner: string) => Promise<Project[]>
  ttlMs: number
  retryMs?: number   // the wait after a failed read (default: the TTL)
  now?: () => number
  log?: (msg: string) => void
}) {
  const now = opts.now || Date.now
  const retryMs = opts.retryMs ?? opts.ttlMs
  const cache = new Map<string, {at: number; tried: number; projects: Project[] | null}>()
  const inflight = new Map<string, Promise<void>>()

  // gapMs: a read on demand (#901): read when the last read or attempt is older, and wait for it.
  function refresh(owner: string, gapMs?: number): Promise<void> {
    const key = owner.toLowerCase()
    const hit = cache.get(key)
    // a failed read is tried again after retryMs: no call per page load while GitHub is down
    const keep = gapMs ?? (hit && hit.tried > hit.at ? retryMs : opts.ttlMs)
    const fresh = hit && now() - Math.max(hit.at, hit.tried) < keep
    if (!fresh && !inflight.has(key)) {
      const pr = opts.fetchProjects(owner)
        .then((projects) => { cache.set(key, {at: now(), tried: now(), projects}) })
        .catch((e: Error) => {
          const old = cache.get(key)
          cache.set(key, {at: old ? old.at : 0, tried: now(), projects: old ? old.projects : null})
          if (opts.log) opts.log(`projects of ${owner}: ${e.message}`)
        })
        .finally(() => { inflight.delete(key) })
      inflight.set(key, pr)
    }
    // first read ever: wait for it; afterwards serve the list and refresh in the background
    return hit && gapMs === undefined ? Promise.resolve() : inflight.get(key) || Promise.resolve()
  }

  // Every known project of the owners, after the first read of each.
  async function list(owners: string[], gapMs?: number): Promise<Project[]> {
    const first = new Map<string, string>()   // lower case -> the first spelling given
    for (const o of owners) if (OWNER_RE.test(o || '') && !first.has(o.toLowerCase())) first.set(o.toLowerCase(), o)
    const uniq = [...first.values()]
    await Promise.all(uniq.map((o) => refresh(o, gapMs)))
    return uniq.flatMap((o) => (cache.get(o.toLowerCase()) || {projects: null}).projects || [])
  }

  return {list, refresh, cache}
}

// The board column of each worker card: 'owner/repo#n' (lower case) -> {status, board}. Only
// the boards the swarm runs count (swarmKeys, in config order; the first board that has the
// card wins). A read-only board that the Boards view put in the same cache never gives a
// worker its column, and neither does a cached board that left the config (Codex on PR #515).
export function columnIndex(
  cache: Map<string, {board?: {number: number; cards?: unknown}}>,
  swarmKeys: string[],
): Map<string, {status: string; board: number}> {
  const index = new Map<string, {status: string; board: number}>()
  for (const key of swarmKeys) {
    const board = (cache.get(key) || {}).board
    const cards = (board && Array.isArray(board.cards) ? board.cards : []) as {repo?: string; number?: number; status?: string}[]
    for (const c of cards) {
      if (!c || !c.repo || !c.number || !c.status) continue
      const k = `${c.repo.toLowerCase()}#${c.number}`
      if (!index.has(k)) index.set(k, {status: c.status, board: board!.number})
    }
  }
  return index
}

// The cache keys of the configured boards, in config order, each once.
export function swarmKeysOf(configured: Configured[]): string[] {
  return [...new Set((configured || []).filter((b) => b && validRef(b)).map((b) => boardKey(b.owner, b.number)))]
}

// tangentswarm #671: "No status" and the Inbox option mean the same thing. The Boards view shows
// them as one column, labeled "Inbox", at the far left. The Inbox option (any case) leaves the
// option list, a card with no status or with the Inbox status gets the status "Inbox", and a
// card status that is not an option comes after the options. Changes the cards in place.
export const INBOX = 'Inbox'
export const isInbox = (s: unknown): boolean => !s || String(s).trim().toLowerCase() === 'inbox' || s === 'No status'
export function inboxColumns(options: string[], cards: {status?: string}[]): string[] {
  const columns = [INBOX, ...(options || []).filter((o) => !isInbox(o))]
  for (const c of cards) {
    if (isInbox(c.status)) c.status = INBOX
    else if (!columns.includes(c.status!)) columns.push(c.status!)
  }
  return columns
}
