// Which boards the page shows, and the switcher that changes them (tangentswarm #216).
// The URL holds the choice: /?board=4 shows one board, /?board=4,6 shows them side by side.
import type {ApiSwarm} from './swarm-api.mjs'

type Fetch = (url: string, init?: RequestInit) => Promise<Response>

/** GET /api/swarms: the boards the swarm runs, in its order. */
export async function listSwarms(fetchFn: Fetch = (u, i) => fetch(u, i), root = '/api'): Promise<ApiSwarm[]> {
  const url = `${root}/swarms`
  const r = await fetchFn(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
  if (!r.ok) throw new Error(`GET ${url}: ${r.status}`)
  const body = await r.json()
  return (Array.isArray(body?.swarms) ? body.swarms : []).filter((s: ApiSwarm) => Number.isInteger(s?.board))}

/** "4,6" -> [4, 6]: the board numbers the URL asks for, once each, in its order. Junk is left out. */
export function parseBoards(param: string | null | undefined): number[] {
  const out: number[] = []
  for (const part of String(param ?? '').split(',')) {
    const t = part.trim()
    if (/^\d+$/.test(t) && !out.includes(Number(t))) out.push(Number(t))}
  return out}

/** The boards to show: the asked ones the swarm runs, else the first board it lists.
 *  A board it does not run is named in `missing`, so the page can say so. */
export function pickBoards(all: ApiSwarm[], want: number[]): {boards: number[], missing: number[]} {
  const runs = new Set(all.map(s => s.board))
  const boards = want.filter(b => runs.has(b)), missing = want.filter(b => !runs.has(b))
  if (!boards.length && all.length) boards.push(all[0].board)
  return {boards, missing}}

/** The label of a board: its name from swarm-api, else its number. */
export function boardName(all: ApiSwarm[], b: number): string {
  const s = all.find(s => s.board === b)
  return s?.name ? `${s.name} (Project ${b})` : `Project ${b}`}

/** The page URL search for a choice of boards; other parameters (?fixture) stay. */
export function boardsSearch(search: string, boards: number[]): string {
  const q = new URLSearchParams(search)
  if (boards.length) q.set('board', boards.join(','))
  else q.delete('board')
  const s = q.toString().replace(/%2C/gi, ',')
  return s ? `?${s}` : ''}

/** The choice after a switcher click: "only" shows just that board; "toggle" adds it beside the
 *  others or takes it away. The last board is never taken away. Shown boards keep swarm-api order. */
export function nextBoards(all: ApiSwarm[], shown: number[], b: number, how: 'only' | 'toggle'): number[] {
  if (how === 'only') return [b]
  const on = shown.includes(b) ? shown.filter(x => x !== b) : [...shown, b]
  if (!on.length) return shown
  const order = all.map(s => s.board)
  return on.sort((x, y) => (order.indexOf(x) + 1 || 1e9) - (order.indexOf(y) + 1 || 1e9))}

const esc = (s: unknown) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;')

/** The switcher bar: per board a button that shows only it and a box that shows it beside the others. */
export function switcherHtml(all: ApiSwarm[], shown: number[], note = ''): string {
  return all.map(s => {
    const on = shown.includes(s.board), name = esc(boardName(all, s.board))
    return `<span class="sw${on ? ' on' : ''}">`
      + `<input type="checkbox" data-toggle-board="${s.board}" title="Show beside the others"${on ? ' checked' : ''}${on && shown.length === 1 ? ' disabled' : ''}>`
      + `<button data-only-board="${s.board}" title="Show only this board">${name}</button></span>`}).join('')
    + (note ? `<span class="note">${esc(note)}</span>` : '')}
