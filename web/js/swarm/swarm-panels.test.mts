// Tests for the swarm controller with its detail and log panels: selection, queues, actions, VFS state.
import {describe, it, expect, beforeEach, afterEach} from 'vitest'
import {SwarmController} from './swarm-controller.mjs'
import {FixtureSwarm} from './swarm-fixture.mjs'
import {SwarmStore, BOARD_PATH, PANEL_PATH} from './swarm-store.mjs'
import './swarm-panels.mjs'
import '/gs/shapes/GsNodeShape'
import {GsSelection} from '/gs/components/GsSelection'
import type {IFs} from '/js/fs/IFs.mjs'

function memFs(files: Record<string, string> = {}): IFs & {files: Record<string, string>} {
  return {files,
    exists: async p => p in files || Object.keys(files).some(k => k.startsWith(p + '/')),
    rdFile: async p => { if (!(p in files)) throw new Error('404'); return files[p] },
    wrFile: async (p, c) => { files[p] = String(c) },
    mkDir: async () => {}} as any}

function fakeApp() {
  const app = document.createElement('div') as any
  app.loads = 0
  Object.defineProperty(app, 'value', {set(v: string) { this._v = v; this.loads++ }, get() { return this._v }})
  const overlay = document.createElement('div')
  overlay.attachShadow({mode: 'open'}).innerHTML = '<svg id="selection-container"></svg>'
  app.append(overlay)
  const shapes = new Map<string, HTMLElement>()
  const sketch = {addEventListener() {}, removeEventListener() {}, svgToClientCoordinates: (x: number, y: number) => ({x, y}),
    getShapeById(id: string) {
      if (!shapes.has(id)) { const n = document.createElement('gs-node'); n.setAttribute('id', id); shapes.set(id, n) }
      return shapes.get(id)}}
  app.selection = new GsSelection(overlay, sketch as any)
  app.overlay = overlay
  app.clickShape = (id: string) => app.selection.addById(id)
  document.body.append(app)
  return app}

const picked = (app: any) => app.selection.shapes.map((s: Element) => s.id)

const flush = () => new Promise(r => setTimeout(r, 0))
const sr = (el: Element) => el.shadowRoot!
const button = (el: Element, text: string) =>
  [...sr(el).querySelectorAll('button')].find(b => b.textContent === text) as HTMLButtonElement

describe('swarm panels', () => {
  let app: any, ctl: SwarmController, detail: any, log: any, fs: ReturnType<typeof memFs>
  beforeEach(async () => {
    app = fakeApp(); fs = memFs()
    ctl = new SwarmController(app, new FixtureSwarm(), new SwarmStore(fs), 'Demo data: test')
    detail = document.createElement('swarm-detail-panel'); log = document.createElement('swarm-log-panel')
    document.body.append(detail, log)
    detail.app = app; log.app = app
    await ctl.start()})
  afterEach(() => { document.body.innerHTML = '' })

  it('saves the drawing to the VFS and shows the demo banner and the lease', () => {
    expect(fs.files[BOARD_PATH]).toContain('swarm-kind="place"')
    expect(sr(detail).querySelector('.banner')!.textContent).toBe('Demo data: test')
    expect(sr(detail).textContent).toContain('swarmbot')})

  it('maps a diagram selection to a place and lists its queue', () => {
    app.dispatchEvent(new CustomEvent('selection-changed', {detail: {selection: [{id: 'place-backlog'}]}}))
    expect(sr(detail).querySelector('h3')!.textContent).toBe('Backlog')
    expect([...sr(detail).querySelectorAll('li')].map(l => l.textContent)).toEqual(['#480 Renders retry', '#479 Outline search'])})

  it('opens a card from the queue and highlights it, or its collapsed place, in the diagram', () => {
    ctl.select({kind: 'place', id: 'backlog'})
    button(detail, '#480 Renders retry').click()
    expect(ctl.sel).toEqual({kind: 'card', id: 'c480'})
    expect(picked(app)).toEqual(['place-backlog'])
    expect(sr(detail).querySelector('h3')!.textContent).toBe('#480 Renders retry')
    expect(sr(detail).querySelector('button.act')).toBeNull()
    ctl.select({kind: 'card', id: 'c498'})
    expect(picked(app)).toEqual(['card-c498'])
    expect(ctl.sel).toEqual({kind: 'card', id: 'c498'})})

  it('keeps the card when the diagram re-highlights after a redraw or an expand', async () => {
    ctl.select({kind: 'card', id: 'c480'})
    await ctl.toggle('needs-input')
    await new Promise(r => requestAnimationFrame(r))
    expect(ctl.sel).toEqual({kind: 'card', id: 'c480'})
    expect(picked(app)).toEqual(['place-backlog'])
    await ctl.toggle('backlog')
    await new Promise(r => requestAnimationFrame(r))
    expect(ctl.sel).toEqual({kind: 'card', id: 'c480'})
    expect(picked(app)).toEqual(['card-c480'])})

  it('still follows a real click in the diagram after a highlight', () => {
    ctl.select({kind: 'card', id: 'c480'})
    app.clickShape('place-staging')
    expect(ctl.sel).toEqual({kind: 'place', id: 'staging'})
    app.clickShape('card-c498')
    expect(ctl.sel).toEqual({kind: 'card', id: 'c498'})})

  it('keeps an unsent answer, its focus and caret, and the scroll across refreshes and redraws', async () => {
    ctl.select({kind: 'card', id: 'c482'})
    const ta = () => sr(detail).querySelector('textarea')!
    ta().focus()
    ta().value = 'Keep the'
    ta().dispatchEvent(new Event('input', {bubbles: true}))
    ta().setSelectionRange(2, 4)
    detail.scrollTop = 7
    const before = ta()
    await ctl.refresh()
    expect(ta()).toBe(before)
    ;(ctl as any).pending++; ctl.changed()
    expect(ta()).not.toBe(before)
    expect(ta().value).toBe('Keep the')
    expect(sr(detail).activeElement).toBe(ta())
    expect([ta().selectionStart, ta().selectionEnd]).toEqual([2, 4])
    expect(detail.scrollTop).toBe(7)
    ;(ctl as any).pending--; ctl.changed()
    ctl.select({kind: 'card', id: 'c498'})
    ctl.select({kind: 'card', id: 'c482'})
    expect(ta().value).toBe('Keep the')})

  it('drops the draft once the answer is sent, and keeps it when sending fails', async () => {
    ctl.select({kind: 'card', id: 'c482'})
    const ta = () => sr(detail).querySelector('textarea')!
    const fixture = ctl.source
    ctl.source = {live: true, load: () => fixture.load(), act: async () => { throw new Error('500') }}
    ta().value = 'Yes'; ta().dispatchEvent(new Event('input', {bubbles: true}))
    button(detail, 'Answer').click()
    await flush(); await flush()
    expect(ta().value).toBe('Yes')
    ctl.source = fixture
    button(detail, 'Answer').click()
    await flush(); await flush()
    ctl.select({kind: 'card', id: 'c482'})
    expect(sr(detail).querySelector('textarea')).toBeNull()
    expect((detail as any).drafts.size).toBe(0)})

  describe('busy state', () => {
    const acts = () => [...sr(detail).querySelectorAll<HTMLButtonElement>('button.act')]
    const enabled = () => acts().length > 0 && acts().every(b => !b.disabled)
    const deferred = () => { let ok!: () => void, no!: (e: Error) => void
      const p = new Promise<void>((a, b) => { ok = a; no = b }); return {p, ok, no} }
    let fixture: any
    beforeEach(() => { fixture = ctl.source; ctl.select({kind: 'card', id: 'c498'}) })

    it('enables the buttons again after the same failure twice', async () => {
      ctl.source = {live: true, load: () => fixture.load(), act: async () => { throw new Error('409 busy') }}
      for (let i = 0; i < 2; i++) {
        await ctl.act({action: 'approve', card: 'c498'})
        expect(ctl.busy).toBe(false)
        expect(enabled()).toBe(true)
        expect(sr(detail).querySelector('.err')!.textContent).toBe('409 busy')}})

    it('enables the buttons again after a success that leaves the board as it was, twice', async () => {
      ctl.source = {live: true, load: () => fixture.load(), act: async () => {}}
      for (let i = 0; i < 2; i++) {
        await ctl.act({action: 'approve', card: 'c498'})
        expect(enabled()).toBe(true)
        expect(sr(detail).querySelector('.err')).toBeNull()}})

    it('enables the buttons again after two real moves in a row', async () => {
      await ctl.act({action: 'close', card: 'c498'})
      ctl.select({kind: 'card', id: 'c497'})
      await ctl.act({action: 'approve', card: 'c497'})
      ctl.select({kind: 'step', id: 'clean'})
      ctl.select({kind: 'card', id: 'c482'})
      expect(enabled()).toBe(true)})

    it('stays busy until the last of two overlapping actions ends', async () => {
      const a = deferred(), b = deferred(), waits = [a, b]
      ctl.source = {live: true, load: () => fixture.load(), act: () => waits.shift()!.p}
      const first = ctl.act({action: 'approve', card: 'c498'}), second = ctl.act({action: 'close', card: 'c498'})
      expect(acts().every(x => x.disabled)).toBe(true)
      a.ok(); await first
      expect(ctl.busy).toBe(true)
      expect(acts().every(x => x.disabled)).toBe(true)
      b.no(new Error('500')); await second
      expect(ctl.busy).toBe(false)
      expect(enabled()).toBe(true)})

    it('keeps the buttons disabled when a poll lands during an action', async () => {
      const a = deferred()
      ctl.source = {live: true, load: () => fixture.load(), act: () => a.p}
      const run = ctl.act({action: 'approve', card: 'c498'})
      await ctl.refresh()
      expect(acts().every(x => x.disabled)).toBe(true)
      a.ok(); await run
      expect(enabled()).toBe(true)})})

  it('counts free worker slots as tokens, not cards, in the place detail and the board list', () => {
    ctl.select({kind: 'place', id: 'worker-slot'})
    expect(sr(detail).querySelector('.muted')!.textContent).toBe('2 free')
    ctl.select(null)
    expect(sr(detail).textContent).toContain('Worker slot: 2')})

  it('sends one change per real change of selection or expand state', async () => {
    let n = 0
    app.addEventListener('swarm-change', () => n++)
    ctl.select({kind: 'place', id: 'backlog'}); ctl.select({kind: 'place', id: 'backlog'})
    expect(n).toBe(1)
    await ctl.toggle('backlog')
    expect(n).toBe(2)})

  it('does not repaint the panels when a refresh finds the same board', async () => {
    let n = 0
    app.addEventListener('swarm-change', () => n++)
    const log0 = sr(log).firstElementChild
    await ctl.refresh()
    expect(n).toBe(0)
    expect(sr(log).firstElementChild).toBe(log0)})

  it('runs a Triage action from the card detail and redraws the board', async () => {
    ctl.select({kind: 'card', id: 'c498'})
    expect([...sr(detail).querySelectorAll('button.act')].map(b => b.textContent))
      .toEqual(['Approve', 'Close: not planned'])
    const loads = app.loads
    button(detail, 'Close: not planned').click()
    await flush(); await flush()
    expect(ctl.snap!.cards.find(c => c.id === 'c498')!.place).toBe('cancelled')
    expect(app.loads).toBe(loads + 1)
    expect(sr(log).textContent).toContain('Close: not planned: #498')})

  it('shows what a step does, also from a click on its edges, and the actions for each waiting card', () => {
    app.dispatchEvent(new CustomEvent('selection-changed', {detail: {selection: [{id: 'step-approve'}]}}))
    expect(sr(detail).querySelector('h3')!.textContent).toBe('Triage: approve')
    expect(sr(detail).textContent).toContain('approves the issue for the Backlog')
    expect(sr(detail).querySelectorAll('button.act').length).toBe(4)
    ctl.select(null)
    app.dispatchEvent(new CustomEvent('selection-changed', {detail: {selection: [{id: 'step-approve-e1'}]}}))
    expect(ctl.sel).toEqual({kind: 'step', id: 'approve'})
    ctl.select({kind: 'step', id: 'launch'})
    expect(sr(detail).textContent).toContain('Automatic step')
    expect(sr(detail).querySelectorAll('button.act').length).toBe(0)})

  it('needs an answer before it sends Answer', async () => {
    ctl.select({kind: 'card', id: 'c482'})
    button(detail, 'Answer').click()
    await flush()
    expect(ctl.snap!.cards.find(c => c.id === 'c482')!.place).toBe('needs-input')
    sr(detail).querySelector('textarea')!.value = 'Keep it'
    button(detail, 'Answer').click()
    await flush(); await flush()
    expect(ctl.snap!.cards.find(c => c.id === 'c482')!.place).toBe('in-progress')})

  it('shows an action error and keeps the board', async () => {
    ctl.source = {live: true, load: () => new FixtureSwarm().load(), act: async () => { throw new Error('403 not signed in') }}
    ctl.select({kind: 'card', id: 'c498'})
    button(detail, 'Approve').click()
    await flush(); await flush()
    expect(sr(detail).querySelector('.err')!.textContent).toBe('403 not signed in')
    expect(ctl.snap!.cards.find(c => c.id === 'c498')!.place).toBe('triage')})

  it('expands and collapses a place in the diagram and keeps that per user in the VFS', async () => {
    ctl.select({kind: 'place', id: 'backlog'})
    button(detail, 'Expand in diagram').click()
    await flush()
    expect(app.value).toMatch(/id="place-backlog"[^>]*shape-type="roundRect"/)
    expect(JSON.parse(fs.files[PANEL_PATH])).toEqual({open: ['backlog'], shut: []})
    button(detail, 'Collapse in diagram').click()
    await flush()
    expect(app.value).toMatch(/id="place-backlog"[^>]*shape-type="ellipse"/)
    const again = new SwarmController(fakeApp(), new FixtureSwarm(), new SwarmStore(fs))
    await again.start()
    expect(again.st).toEqual({open: [], shut: ['backlog']})})

  it('does not reload the diagram or rewrite the file when a refresh finds no change', async () => {
    const loads = app.loads, file = fs.files[BOARD_PATH]
    fs.files[BOARD_PATH] = 'touched'
    await ctl.refresh()
    expect(app.loads).toBe(loads)
    expect(fs.files[BOARD_PATH]).toBe('touched')
    expect(file).toContain('<gs-sketch')})

  it('marks handled and unhandled events in the log, and a click opens the card', () => {
    expect(sr(log).textContent).toContain('1 unhandled')
    const bad = sr(log).querySelector('.ev.unhandled') as HTMLElement
    expect(bad.textContent).toContain('UNHANDLED')
    bad.click()
    expect(ctl.sel).toEqual({kind: 'card', id: 'c483'})})})

describe('SwarmStore', () => {
  it('reads an empty or broken panel state as empty, and works with no VFS', async () => {
    expect(await new SwarmStore(memFs({[PANEL_PATH]: '{bad'})).panelState()).toEqual({open: [], shut: []})
    expect(await new SwarmStore(memFs({[PANEL_PATH]: '{"open":[1,"a"],"shut":"x"}'})).panelState()).toEqual({open: ['a'], shut: []})
    const none = new SwarmStore(null)
    expect(await none.panelState()).toEqual({open: [], shut: []})
    await none.saveBoard('<x>')})})
