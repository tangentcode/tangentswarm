// Typed client for the tangentswarm Swarm status API (swarm-api, tangentswarm/status_api.py),
// same origin under /api/. The adapters below turn its envelopes into the client snapshot.
export type HumanActionId = 'approve' | 'close' | 'answer'

export interface Place {id: string, name: string, human?: boolean, limit?: number, tokens?: number}
export interface Card {id: string, title: string, place: string, number?: number, url?: string,
  summary?: string, proposed?: string, question?: string,
  /** tangentswarm #583: the PR's Codex review rounds, and true when it has so many that its brief needs a review. */
  rounds?: number, roundFlag?: boolean}
export interface HumanAction {id: HumanActionId, label: string, to?: string}
export interface Transition {id: string, name: string, from: string[], to: string[], doc: string,
  human?: boolean, actions?: HumanAction[]}
export interface SwarmEvent {id: string, at: string, kind: string, text: string, handled: boolean, card?: string}
export interface Lease {holder: string, kind: 'bot' | 'coordinator' | 'person', expires?: string}
export interface Board {places: Place[], cards: Card[], transitions: Transition[]}
export interface Snapshot extends Board {events: SwarmEvent[], lease: Lease | null}
export interface ActionRequest {action: HumanActionId, card: string, answer?: string}

export interface SwarmSource {
  readonly live: boolean
  load(): Promise<Snapshot>
  act(req: ActionRequest): Promise<void>}

type Fetch = (url: string, init?: RequestInit) => Promise<Response>

// The swarm-api response shapes (tangentswarm/status_api.py). Only the fields the page reads.
export interface ApiSwarm {board: number, name?: string, owner?: string, repos?: string[], staging?: boolean,
  flow?: string, path?: string}
export interface ApiCard {number: number, repo: string, kind?: string, title?: string, col?: string | null, url?: string,
  codex_rounds?: number, codex_flag?: boolean}
export interface ApiPlace {key: string, name: string, count?: number, cards?: ApiCard[]}
export interface ApiTransition {name: string, from: string[], to: string, by?: string, rule?: string,
  human?: boolean, action?: string | null}
export interface ApiLimit {target?: number, min?: number, max?: number}
export interface ApiEvent {id: number, stage?: string, source?: string, event?: string | null, action?: string | null,
  repo?: string | null, pr?: number | null, sender?: string | null, actor?: string | null,
  received_at?: string | null, state?: string, why?: string | null}
export interface ApiCoordinator {holder: string | null, kind: string | null, expires_at?: string | null}

/** A card id that is unique across the repos of one board: owner/repo#number. */
export const cardId = (repo: string | null | undefined, n: number) => `${repo ?? ''}#${n}`

/** The board number to show: the one asked for, else the first board GET /api/swarms lists. */
export function pickBoard(body: {swarms?: ApiSwarm[]}, want?: number): number {
  const all = Array.isArray(body?.swarms) ? body.swarms : []
  const hit = want != null ? all.find(s => s.board === want) : all[0]
  if (!hit || !Number.isInteger(hit.board)) throw new Error(want != null ? `no swarm runs board ${want}` : 'no swarm board')
  return hit.board}

/** places envelope + the limits of the transitions envelope -> places and top-level cards. */
export function adaptPlaces(body: {places?: ApiPlace[]}, limits: Record<string, ApiLimit> = {}): {places: Place[], cards: Card[]} {
  const places: Place[] = [], cards: Card[] = []
  for (const p of body?.places ?? []) {
    const max = limits[p.key]?.max
    places.push(max != null ? {id: p.key, name: p.name, limit: max} : {id: p.key, name: p.name})
    for (const c of p.cards ?? [])
      cards.push({id: cardId(c.repo, c.number), number: c.number, title: c.title || `#${c.number}`, place: p.key,
        ...(c.url ? {url: c.url} : {}),
        ...(typeof c.codex_rounds === 'number' ? {rounds: c.codex_rounds, roundFlag: !!c.codex_flag} : {})})}
  return {places, cards}}

/** transitions envelope -> steps. "(none)" and "(any)" are not places, so they are left out.
 *  No step gets human actions: the page has no write route on swarm-api yet. */
export function adaptTransitions(body: {transitions?: ApiTransition[]}): Transition[] {
  const seen = new Set<string>()
  return (body?.transitions ?? []).map((t, i) => {
    const id = seen.has(t.name) ? `${t.name} (${i})` : t.name
    seen.add(id)
    const real = (xs: string[]) => xs.filter(x => !/^\(.*\)$/.test(x))
    const doc = [t.rule, t.by && `By: ${t.by}.`].filter(Boolean).join(' ')
    return {id, name: t.name, from: real(t.from ?? []), to: real(t.to ? [t.to] : []), doc, human: !!t.human}})}

/** events envelope -> log rows. A handled or dropped row needs no one; the rest are marked. */
export function adaptEvents(body: {events?: ApiEvent[]}): SwarmEvent[] {
  return (body?.events ?? []).map(e => {
    const kind = [e.event, e.action].filter(Boolean).join('.') || e.stage || 'event'
    const who = e.actor || e.sender
    const where = e.pr != null ? `${e.repo ?? ''}#${e.pr} ` : e.repo ? `${e.repo} ` : ''
    const state = e.state ?? 'handled'
    const text = `${where}${kind}` + (who ? ` by ${who}` : '') + (state !== 'handled' ? ` (${state}${e.why ? `: ${e.why}` : ''})` : '')
    return {id: String(e.id), at: e.received_at ?? '', kind, text, handled: state === 'handled' || state === 'dropped',
      ...(e.pr != null ? {card: cardId(e.repo, e.pr)} : {})}})}

/** lease envelope -> the coordinator lease, or null while no coordinator holds it. */
export function adaptLease(body: {coordinator?: ApiCoordinator | null}): Lease | null {
  const c = body?.coordinator
  if (!c?.holder) return null
  const kind = (['bot', 'coordinator', 'person'] as const).find(k => k === c.kind) ?? 'coordinator'
  return {holder: c.holder, kind, ...(c.expires_at ? {expires: c.expires_at} : {})}}

export class SwarmClient implements SwarmSource {
  readonly live = true
  private base = ''
  /** board: the board number to show; without it, the first board GET /api/swarms lists. */
  constructor(private fetchFn: Fetch = (u, i) => fetch(u, i), readonly root = '/api', readonly board?: number) {}

  private async json<T>(url: string): Promise<T> {
    const r = await this.fetchFn(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
    if (!r.ok) throw new Error(`GET ${url}: ${r.status}`)
    return r.json() as Promise<T>}

  /** /api/swarms/{n}: kept only after GET /api/swarms answered, so a failed lookup is tried again. */
  private async swarmBase(): Promise<string> {
    if (!this.base) this.base = `${this.root}/swarms/${pickBoard(await this.json(`${this.root}/swarms`), this.board)}`
    return this.base}

  async load(): Promise<Snapshot> {
    const base = await this.swarmBase()
    const get = <T,>(path: string) => this.json<T>(`${base}/${path}`)
    const [places, transitions, events, lease] = await Promise.all([
      get<{places?: ApiPlace[]}>('places'),
      get<{transitions?: ApiTransition[], limits?: Record<string, ApiLimit>}>('transitions'),
      get<{events?: ApiEvent[]}>('events'),
      get<{coordinator?: ApiCoordinator}>('lease')])
    return {...adaptPlaces(places, transitions?.limits ?? {}), transitions: adaptTransitions(transitions),
      events: adaptEvents(events), lease: adaptLease(lease)}}

  async act(req: ActionRequest): Promise<void> {
    const base = await this.swarmBase()
    const r = await this.fetchFn(`${base}/actions`, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(req)})
    if (!r.ok) throw new Error(`POST ${base}/actions: ${r.status} ${await r.text()}`)}}

/** The human actions a step allows for a card in one of its input places. */
export function actionsFor(board: Board, card: Card): {step: Transition, action: HumanAction}[] {
  return board.transitions
    .filter(t => t.human && t.from.includes(card.place))
    .flatMap(t => (t.actions ?? []).map(action => ({step: t, action})))}

/** The place an action sends a card to: its own target, else the card's proposed place. */
export function actionTarget(action: HumanAction, card: Card): string | undefined {
  return action.to ?? card.proposed}
