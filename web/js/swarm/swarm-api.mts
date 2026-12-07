// Typed client for the tangentswarm Swarm status API (tangentswarm#24), same origin under /api/.
// The paths below follow #24 and stay a draft until that API lands.

export type HumanActionId = 'approve' | 'close' | 'answer'

export interface Place {id: string, name: string, human?: boolean, limit?: number, tokens?: number}
export interface Card {id: string, title: string, place: string, number?: number, url?: string,
  summary?: string, proposed?: string, question?: string}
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

export class SwarmClient implements SwarmSource {
  readonly live = true
  constructor(private fetchFn: Fetch = (u, i) => fetch(u, i), readonly base = '/api/swarms/main') {}

  private async get<T>(path: string): Promise<T> {
    const r = await this.fetchFn(`${this.base}/${path}`, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
    if (!r.ok) throw new Error(`GET ${this.base}/${path}: ${r.status}`)
    return r.json() as Promise<T>}

  async load(): Promise<Snapshot> {
    const [board, transitions, events, lease] = await Promise.all([
      this.get<{places: Place[], cards: Card[]}>('places'),
      this.get<Transition[]>('transitions'),
      this.get<SwarmEvent[]>('events'),
      this.get<Lease | null>('lease')])
    return {places: board.places, cards: board.cards, transitions, events, lease}}

  async act(req: ActionRequest): Promise<void> {
    const r = await this.fetchFn(`${this.base}/actions`, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(req)})
    if (!r.ok) throw new Error(`POST ${this.base}/actions: ${r.status} ${await r.text()}`)}}

/** The human actions a step allows for a card in one of its input places. */
export function actionsFor(board: Board, card: Card): {step: Transition, action: HumanAction}[] {
  return board.transitions
    .filter(t => t.human && t.from.includes(card.place))
    .flatMap(t => (t.actions ?? []).map(action => ({step: t, action})))}

/** The place an action sends a card to: its own target, else the card's proposed place. */
export function actionTarget(action: HumanAction, card: Card): string | undefined {
  return action.to ?? card.proposed}
