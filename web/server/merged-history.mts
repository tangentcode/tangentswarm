// The history of merged PRs of the status page (tangentswarm #1074): the merges of merged_prs.py
// (the stored webhooks) with the board and the closed tickets of each PR, from the board cache of
// server.mts and the swarm's snapshot. Plain data in and out: no read and no GitHub call here.
//
// The board of a PR is the first board, in the order of the Boards view, that has the card of the
// PR; else the first that has the card of a ticket it closed. It is never guessed from the repo:
// one repo can feed more than one board. With no card the PR has no board (board: null).
// The tickets are the ones that GitHub linked to the PR card. A PR with no card, or with a card
// that has no ticket, uses the closing keywords of its body (closes of merged_prs.py).
import { mergeBoards, swarmKeysOf, type Configured } from './board-list.mts'
import { boardKey } from './board-store.mts'
import { DONE_DAYS } from '../src/table-view.ts'

type Card = {kind?: string; repo?: string; number?: number | null; title?: string; closes?: string[]}
type Cached = {board?: {number: number; owner: string; title?: string; url?: string; cards?: Card[]} | null}
type Config = {boards?: Configured[]; labels?: Record<string, unknown>; prefixes?: Record<string, unknown>}
type Merge = {repo: string; n: number; at: number; title?: string; closes?: string[]}
type Ticket = {ref: string; title: string}
export type HistoryPr = {repo: string; n: number; at: number; title: string; board: string | null; closes: Ticket[]}
export type HistoryBoard = {key: string; label: string; name: string}

const DAY = 86400
const CLOSES_READ = 5   // a board read asks for this many tickets of a PR (ITEM_FIELDS): there can be more
const refOf = (repo: unknown, n: unknown): string => (repo && n ? `${repo}#${n}`.toLowerCase() : '')

// The answer of /status/api/merged: the chart needs only the repo, the number and the time.
export function chartAnswer(body: string): string {
  try {
    const d = JSON.parse(body)
    if (!Array.isArray(d.merges)) return body
    return JSON.stringify({...d, merges: d.merges.map((m: Merge) => ({repo: m.repo, n: m.n, at: m.at}))})
  } catch {
    return body
  }
}

export function historyAnswer(body: string, cfg: Config, cache: ReadonlyMap<string, Cached>, snap: {cards: Card[]} | null): string {
  let d
  try { d = JSON.parse(body) } catch { return body }
  if (!d.ok || !Array.isArray(d.merges)) return body

  // The boards in the order of the Boards view, with their labels. The cache has the titles.
  const configured = cfg.boards || []
  const cached = [...cache.values()].flatMap((e) => (e && e.board ? [e.board] : []))
  const listed = mergeBoards(configured, cached, cfg.labels || {}, cfg.prefixes || {})
  const snapKey = swarmKeysOf(configured)[0]   // the snapshot is of the first configured board (#874)
  const boardOf = new Map<string, string>()    // card ref -> board key
  const cardOf = new Map<string, Card>()
  for (const b of listed) {
    const own = cache.get(boardKey(b.owner, b.number))?.board?.cards || []
    for (const c of [...own, ...(b.key === snapKey && snap ? snap.cards : [])]) {
      const ref = refOf(c.repo, c.number)
      if (!ref || boardOf.has(ref)) continue
      boardOf.set(ref, b.key)
      cardOf.set(ref, c)
    }
  }

  const from = Number(d.generated_at) - Math.max(...DONE_DAYS) * DAY   // the widest Done window
  const prs: HistoryPr[] = []
  for (const m of d.merges as Merge[]) {
    if (m.at < from) continue
    const ref = refOf(m.repo, m.n)
    const linked = cardOf.get(ref)?.closes || []
    const refs = new Map<string, string>()
    for (const r of [...linked, ...(linked.length && linked.length < CLOSES_READ ? [] : m.closes || [])]) {
      if (!refs.has(r.toLowerCase())) refs.set(r.toLowerCase(), r)
    }
    // boardOf has the first board of each card, so the first listed board of any ticket is the first of all.
    const ticketBoards = new Set([...refs.keys()].map((r) => boardOf.get(r)))
    prs.push({
      repo: m.repo, n: m.n, at: m.at, title: m.title || cardOf.get(ref)?.title || '',
      board: boardOf.get(ref) || listed.find((b) => ticketBoards.has(b.key))?.key || null,
      closes: [...refs].map(([k, r]) => ({ref: r, title: cardOf.get(k)?.title || ''})),
    })
  }
  const used = new Set(prs.map((p) => p.board))
  const boards: HistoryBoard[] = listed.filter((b) => used.has(b.key)).map((b) => ({key: b.key, label: b.label, name: b.name || b.label}))
  return JSON.stringify({ok: true, generated_at: d.generated_at, since: Math.max(from, Number(d.since) || 0), boards, prs})
}
