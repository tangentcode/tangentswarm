// tangentswarm #371: the Boards view as the live methodology Petri net (petri-board.ts).
// A fake GS module stands in for the hosted library: no network.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {SHELL_HTML} from './shell.ts'
import {
  ARCS, GS_URL, MAX_CHIPS, MAX_DOTS, PETRI_KEY, PLACES, STEPS, chipOf, chipsHtml, drawBoards, fallbackNote, gsLoader,
  mapBoard, overlayHtml, placeFor, readPetri, unmappedHtml, writePetri, type Gs, type PCard,
} from './petri-board.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')
const card = (status: string, number: number, more: Partial<PCard> = {}): PCard =>
  ({repo: 'tangentcode/tangentswarm', number, title: `T${number}`, url: `https://github.com/tangentcode/tangentswarm/issues/${number}`, status, ...more})

function fakeGs() {
  const calls = {sketches: 0, setAttrs: 0}
  const set = (el: Element, attrs: Record<string, unknown>) => {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) el.removeAttribute(k)
      else el.setAttribute(k, v === true ? '1' : String(v))
    }
  }
  const add = (parent: Element, tag: string, attrs: Record<string, unknown>) => {
    const el = document.createElement(tag)
    set(el, attrs)
    parent.appendChild(el)
    return el
  }
  const gs: Gs = {
    createSketch: (p, a) => { calls.sketches++; return add(p, 'gs-sketch', a) },
    addNode: (p, id, a) => add(p, 'gs-node', {id, ...a}),
    addEdge: (p, src, dst, a) => add(p, 'gs-edge', {src, dst, ...a}),
    addShape: (p, tag, a) => add(p, tag, a),
    setAttrs: (el, a) => { calls.setAttrs++; set(el, a) },
  }
  return {gs, calls}
}

describe('placeFor: a board status to a place of the net', () => {
  it('maps each place by its column name, with case and spaces made the same', () => {
    for (const p of PLACES) expect(placeFor(p.column)?.id, p.column).toBe(p.id)
    expect(placeFor('in progress')?.id).toBe('in-progress')
    expect(placeFor('  Human_Review ')?.id).toBe('human-review')
  })
  it('maps the listed spelling Canceled to Cancelled', () => {
    expect(placeFor('Canceled')?.id).toBe('cancelled')
  })
  it('never guesses: a status with no place gives null', () => {
    for (const s of ['Todo', 'Review', 'In Review', 'Progress', 'No status', '', null, undefined]) expect(placeFor(s), String(s)).toBeNull()
  })
})

describe('mapBoard', () => {
  it('puts each card in its place and lists the statuses with no place as unmapped', () => {
    const m = mapBoard({columns: ['Backlog', 'Todo', 'In Progress', 'Review'], cards: [
      card('Backlog', 1), card('In Progress', 2), card('Todo', 3), card('Todo', 4), card('', 5), card('Odd', 6)]})
    expect(m.byPlace.get('backlog')!.map((c) => c.number)).toEqual([1])
    expect(m.byPlace.get('in-progress')!.map((c) => c.number)).toEqual([2])
    expect(m.unmapped.map((u) => [u.status, u.cards.map((c) => c.number)])).toEqual([
      ['Todo', [3, 4]], ['Review', []], ['No status', [5]], ['Odd', [6]]])
  })
  it('has no unmapped list when every status has a place', () => {
    expect(mapBoard({columns: PLACES.map((p) => p.column), cards: [card('Done', 1)]}).unmapped).toEqual([])
  })
})

describe('chips', () => {
  it('shows repo#number, the title on hover and a GitHub link', () => {
    const ch = chipOf(card('Backlog', 371))
    expect(ch.ref).toBe('tangentswarm#371')
    const html = chipsHtml([card('Backlog', 371)])
    expect(html).toContain('href="https://github.com/tangentcode/tangentswarm/issues/371"')
    expect(html).toContain('title="tangentswarm#371: T371"')
  })
  it('makes no link from a URL that is not on GitHub, and escapes the title', () => {
    const html = chipsHtml([card('Backlog', 1, {url: 'javascript:alert(1)', title: '<b>x</b>'})])
    expect(html).not.toContain('href=')
    expect(html).toContain('&lt;b&gt;x&lt;/b&gt;')
  })
  it('marks fast-track, human-review and the worker', () => {
    const marks = chipOf(card('Ready', 2, {labels: ['fast-track', 'human-review'], worker: {kind: 'live', state: 'working', window: 'w1'}})).marks
    expect(marks.map((m) => m.title)).toEqual(['fast-track', 'human-review', 'worker: working (w1)'])
    expect(chipOf(card('Ready', 3, {worker: {kind: 'found'}})).marks.map((m) => m.cls)).toEqual(['pm-w parked'])
    expect(chipOf(card('Ready', 4)).marks).toEqual([])
  })
  it('shows a count badge when a place is crowded, with the rest in its hover', () => {
    const cards = Array.from({length: MAX_CHIPS + 3}, (_, i) => card('Backlog', i + 1))
    const html = chipsHtml(cards)
    expect(html.match(/class="pchip"/g)!.length).toBe(MAX_CHIPS - 1)
    expect(html).toContain('>+4</span>')
    expect(html).toContain(`tangentswarm#${MAX_CHIPS + 3}: T${MAX_CHIPS + 3}`)
    const exact = chipsHtml(cards.slice(0, MAX_CHIPS))
    expect(exact.match(/class="pchip"/g)!.length).toBe(MAX_CHIPS)
    expect(exact).not.toContain('pmore')
  })
  it('places the chips beside their place, and lists the unmapped statuses with a count', () => {
    const m = mapBoard({columns: ['Backlog', 'Todo'], cards: [card('Backlog', 1), card('Todo', 2)]})
    const o = overlayHtml(m)
    const backlog = PLACES.find((p) => p.id === 'backlog')!
    expect(o).toContain(`data-place="backlog" style="left:${backlog.x + 86}px;top:${backlog.y}px"`)
    expect(o).not.toContain('data-place="triage"')
    expect(unmappedHtml(m)).toContain('<span class="pstatus">Todo</span> <span class="kcount">1</span>')
    expect(unmappedHtml(mapBoard({columns: ['Backlog'], cards: []}))).toBe('')
  })
})

describe('Triage and Discuss are gold (tangentswarm #843)', () => {
  it('draws the Triage place in the colors of Needs Input and Human Review', () => {
    const view = document.createElement('div')
    drawBoards(view, fakeGs().gs, [{key: 'o/6', cards: [card('Triage', 1)]}], () => '')
    const colors = (id: string) => ['fc', 'sc'].map((a) => view.querySelector(`#${id}`)!.getAttribute(a))
    expect(colors('triage')).toEqual(colors('human-review'))
    expect(colors('triage')).toEqual(colors('needs-input'))
    expect(colors('triage')).not.toEqual(colors('backlog'))
  })
  it('gives Discuss, which has no place in the net, the human tone in the unmapped list', () => {
    const view = document.createElement('div')
    const tones = (columns: string[], cards: PCard[]) => {
      view.innerHTML = unmappedHtml(mapBoard({columns, cards}))
      return [...view.querySelectorAll<HTMLElement>('.punmapped-row')].map((r) => [r.querySelector('.pstatus')!.textContent, r.dataset.tone])
    }
    expect(tones(['Discuss', 'Todo'], [card('Discuss', 1), card('Todo', 2)])).toEqual([['Discuss', 'human'], ['Todo', undefined]])
    expect(tones([], [card(' discuss ', 1)])).toEqual([[' discuss ', 'human']])
  })
  it('uses the colors of the human places for the Discuss chips', () => {
    const view = document.createElement('div')
    drawBoards(view, fakeGs().gs, [{key: 'o/6', cards: []}], () => '')
    const [fc, sc] = ['fc', 'sc'].map((a) => view.querySelector('#human-review')!.getAttribute(a))
    expect(src('./style.css')).toContain(`.punmapped-row[data-tone="human"] .pchip { background: ${fc}; border-color: ${sc}; }`)
  })
})

describe('gsLoader', () => {
  it('imports the pinned hosted URL once and is ready with the GS API', async () => {
    const {gs} = fakeGs()
    const urls: string[] = []
    const lib = gsLoader(undefined, async (u) => { urls.push(u); return gs })
    expect(lib.state.status).toBe('idle')
    let done = 0
    await new Promise<void>((r) => lib.load(() => { done++; r() }))
    lib.load(() => { done++ })
    expect(urls).toEqual([GS_URL])
    expect(lib.state.status).toBe('ready')
    expect(done).toBe(1)
  })
  it('fails, and stays failed, when the import is refused (no CORS header)', async () => {
    let n = 0
    const lib = gsLoader('https://x.test/gs.js', async () => { n++; throw new TypeError('Failed to fetch dynamically imported module') })
    await new Promise<void>((r) => lib.load(r))
    lib.load()
    expect(n).toBe(1)
    expect(lib.state).toEqual({status: 'failed', error: 'Failed to fetch dynamically imported module'})
    expect(fallbackNote(lib.state, lib.url)).toContain('did not load from https://x.test/gs.js')
    expect(fallbackNote(lib.state, lib.url)).toContain('The column grid is shown.')
  })
  it('fails when the module is not the GS library', async () => {
    const lib = gsLoader('u', async () => ({createSketch() {}}))
    await new Promise<void>((r) => lib.load(r))
    expect(lib.state.status).toBe('failed')
    expect((lib.state as {error: string}).error).toContain('addNode')
  })
  it('shows a loading note until it is ready, and no note then', () => {
    expect(fallbackNote({status: 'loading'}, 'u')).toContain('loading')
    expect(fallbackNote({status: 'ready', gs: fakeGs().gs}, 'u')).toBe('')
  })
})

describe('drawBoards', () => {
  const head = (b: {key?: string}) => `<h2>${b.key}</h2>`
  it('draws every place, step and arc of the net, with a token dot per card', () => {
    const {gs} = fakeGs()
    const view = document.createElement('div')
    drawBoards(view, gs, [{key: 'o/6', columns: ['Backlog'], cards: [card('Backlog', 1), card('Backlog', 2)]}], head)
    expect(view.querySelectorAll('gs-node[data-kind="place"]').length).toBe(PLACES.length)
    expect(view.querySelectorAll('gs-node[data-kind="transition"]').length).toBe(STEPS.length)
    expect(view.querySelectorAll('gs-edge').length).toBe(ARCS.length)
    expect(view.querySelector('#backlog')!.getAttribute('tokens')).toBe('2')
    expect(view.querySelector('.phead')!.innerHTML).toBe('<h2>o/6</h2>')
  })
  it('updates a drawn board live: same sketch, only the changed tokens set', () => {
    const {gs, calls} = fakeGs()
    const view = document.createElement('div')
    drawBoards(view, gs, [{key: 'o/6', cards: [card('Backlog', 1)]}], head)
    const sk = view.querySelector('gs-sketch')
    const before = calls.setAttrs
    drawBoards(view, gs, [{key: 'o/6', cards: [card('In Progress', 1)]}], head)
    expect(calls.sketches).toBe(1)
    expect(view.querySelector('gs-sketch')).toBe(sk)
    expect(calls.setAttrs - before).toBe(2)   // backlog 1 -> 0, in-progress 0 -> 1
    expect(view.querySelector('#backlog')!.getAttribute('tokens')).toBe('0')
    expect(view.querySelector('#in-progress')!.getAttribute('tokens')).toBe('1')
    expect(view.querySelector('.pchips')!.getAttribute('data-place')).toBe('in-progress')
  })
  it('caps the token dots and keeps the boards apart by key', () => {
    const {gs, calls} = fakeGs()
    const view = document.createElement('div')
    const many = Array.from({length: MAX_DOTS + 4}, (_, i) => card('Ready', i + 1))
    drawBoards(view, gs, [{key: 'a/4', cards: many}, {key: 'b/4', cards: [card('Ready', 1)]}], head)
    const [a, b] = [...view.querySelectorAll<HTMLElement>('.pboard')]
    expect([a.dataset.board, b.dataset.board]).toEqual(['a/4', 'b/4'])
    expect(a.querySelector('#ready')!.getAttribute('tokens')).toBe(String(MAX_DOTS))
    expect(b.querySelector('#ready')!.getAttribute('tokens')).toBe('1')
    drawBoards(view, gs, [{key: 'b/4', cards: []}], head)
    expect([...view.querySelectorAll<HTMLElement>('.pboard')].map((e) => e.dataset.board)).toEqual(['b/4'])
    expect(calls.sketches).toBe(2)
  })
})

describe('the stored toggle', () => {
  it('is off by default and keeps the choice', () => {
    const data = new Map<string, string>()
    const store = {getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => { data.set(k, v) }}
    expect(readPetri(store)).toBe(false)
    expect(readPetri(null)).toBe(false)
    writePetri(store, true)
    expect(data.get(PETRI_KEY)).toBe('on')
    expect(readPetri(store)).toBe(true)
    writePetri(store, false)
    expect(readPetri(store)).toBe(false)
  })
})

describe('the Petri net toggle on the page', () => {
  it('sits in the boards bar before the icon toggles, hidden until the Boards view, and falls back to the grid', () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    const wrap = app.querySelector('#view-boards .boards-bar #petri-wrap') as HTMLElement
    expect(wrap.hidden).toBe(true)
    expect(wrap.nextElementSibling?.id).toBe('show-interactive-wrap')   // the icon toggles (#962), Swimlanes the last
    expect((wrap.querySelector('input#petri') as HTMLInputElement).checked).toBe(false)
    const main = src('./main.ts')
    expect(main).toContain(`petriWrapEl.hidden = v !== 'boards'`)
    expect(main).toContain('gsLib.load(renderBoards)')
    expect(main).toContain('boardsEl.innerHTML = note + (html')
  })
})

describe('Merge Queue (tangentswarm #741)', () => {
  it('has a Merge Queue place between Auto Review and Staging, on the same spine', () => {
    const at = (id: string) => PLACES.find((p) => p.id === id)!
    expect(placeFor('Merge Queue')?.id).toBe('merge-queue')
    expect(at('auto-review').y).toBeLessThan(at('merge-queue').y)
    expect(at('merge-queue').y).toBeLessThan(at('staging').y)
    expect(at('merge-queue').x).toBe(at('staging').x)
  })
  it('draws Auto Review -> Pre-Merge -> Merge Queue -> Merging, and no arc that skips the queue', () => {
    const arcs = ARCS.map(([a, b]) => `${a}>${b}`)
    for (const a of ['auto-review>clean-post-check', 'clean-post-check>pre-merge', 'pre-merge>pre-merge-pass',
      'pre-merge-pass>merge-queue', 'merge-queue>next-in-line', 'next-in-line>staging']) expect(arcs).toContain(a)
    for (const a of ['clean-post-check>staging', 'clean-post-check>merge-queue']) expect(arcs).not.toContain(a)
    const step = (id: string) => STEPS.find((s) => s[0] === id)!
    expect(step('clean-post-check')[2]).toBeLessThan(PLACES.find((p) => p.id === 'pre-merge')!.y)
    expect(step('pre-merge-pass')[2]).toBeLessThan(PLACES.find((p) => p.id === 'merge-queue')!.y)
    expect(step('next-in-line')[2]).toBeGreaterThan(PLACES.find((p) => p.id === 'merge-queue')!.y)
  })
})

describe('Pre-Merge and Merging (tangentswarm #795)', () => {
  it('has a Pre-Merge place between Auto Review and Merge Queue, on the same spine', () => {
    const at = (id: string) => PLACES.find((p) => p.id === id)!
    expect(placeFor('Pre-Merge')?.id).toBe('pre-merge')
    expect(at('auto-review').y).toBeLessThan(at('pre-merge').y)
    expect(at('pre-merge').y).toBeLessThan(at('merge-queue').y)
    expect(at('pre-merge').x).toBe(at('merge-queue').x)
  })
  it('a failed Pre-Merge check goes back to In Progress', () => {
    const arcs = ARCS.map(([a, b]) => `${a}>${b}`)
    expect(arcs).toContain('pre-merge>pre-merge-fails')
    expect(arcs).toContain('pre-merge-fails>in-progress')
  })
  it('maps Merging, and the old names Staging and Pending, to the one-at-a-time place', () => {
    for (const name of ['Merging', 'Staging', 'Pending']) expect(placeFor(name)?.id).toBe('staging')
  })
})
