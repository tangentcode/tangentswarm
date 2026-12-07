// Ties the status API, the drawing in a gs-tool-app, the VFS store and the panels together.
import {actionsFor, type ActionRequest, type Snapshot, type SwarmSource} from './swarm-api.mjs'
import {emptyPanelState, layoutBoard, toggled, type Layout, type PanelState, type Ref} from './petri-layout.mjs'
import type {SwarmStore} from './swarm-store.mjs'

type App = HTMLElement & {value: string, sketch?: any, selection?: any}

export const CHANGE = 'swarm-change'

export class SwarmController {
  snap: Snapshot | null = null
  sel: Ref | null = null
  st: PanelState = emptyPanelState()
  layout: Layout | null = null
  error = ''
  private pending = 0
  private quiet = 0
  private seen = ''

  constructor(readonly app: App, public source: SwarmSource, readonly store: SwarmStore, public demo = '') {
    (app as any).swarm = this
    app.addEventListener('selection-changed', ((e: CustomEvent) => {
      if (this.quiet) return
      const shape = (e.detail?.selection ?? app.selection?.shapes ?? [])[0]
      const ref = shape && this.layout?.refs.get(shape.id)
      if (ref) { this.sel = ref; this.changed() }}) as EventListener)}

  /** True while any action is in flight. */
  get busy() { return this.pending > 0 }

  /** Tell the panels, but only when something they show differs from the last time. */
  changed() {
    const seen = JSON.stringify([this.snap, this.error, this.busy, this.sel, this.st, this.demo])
    if (seen === this.seen) return
    this.seen = seen
    this.app.dispatchEvent(new CustomEvent(CHANGE, {detail: this}))}

  async start() {
    this.st = await this.store.panelState()
    await this.refresh()}

  async refresh(keep = '') {
    try { this.snap = await this.source.load(); this.error = keep }
    catch (e) { this.error = String((e as Error).message ?? e) }
    this.draw()
    this.changed()}

  draw() {
    if (!this.snap) return
    const next = layoutBoard(this.snap, this.st)
    if (next.html !== this.layout?.html) {
      this.layout = next
      this.app.value = next.html
      void this.store.saveBoard(next.html)
      setTimeout(() => this.fit(), 200)
      if (this.sel) requestAnimationFrame(() => this.highlight(this.sel!))}
    else this.layout = next}

  /** Fit the whole board in view, like the Fit button. */
  fit() { this.app.shadowRoot?.querySelector('gs-zoom-status')?.dispatchEvent(new CustomEvent('reset-zoom')) }

  /** Select a place, card or step from a panel; the diagram follows. */
  select(ref: Ref | null) {
    this.sel = ref
    if (ref) this.highlight(ref)
    this.changed()}

  /** Select the shape for ref; a card in a collapsed place shows as its place.
   *  The selection-changed this causes is ours, so it must not replace sel. */
  private highlight(ref: Ref) {
    const ids = this.layout?.ids
    const place = ref.kind === 'card' ? this.snap?.cards.find(c => c.id === ref.id)?.place : undefined
    const id = ids?.get(`${ref.kind}:${ref.id}`) ?? (place ? ids?.get(`place:${place}`) : undefined)
    const sel = this.app.selection
    if (!id || !sel) return
    this.quiet++
    try { sel.shapes = []; sel.addById?.(id) }
    finally { this.quiet-- }}

  async toggle(placeId: string) {
    const p = this.snap?.places.find(p => p.id === placeId)
    if (!p) return
    this.st = toggled(p, this.st)
    this.draw()
    this.changed()
    await this.store.savePanelState(this.st)}

  async act(req: ActionRequest) {
    const card = this.snap?.cards.find(c => c.id === req.card)
    if (!card || !actionsFor(this.snap!, card).some(a => a.action.id === req.action)) return
    this.pending++; this.changed()
    let err = ''
    try { await this.source.act(req) }
    catch (e) { err = String((e as Error).message ?? e) }
    this.pending--
    await this.refresh(err)}}
