// @vitest-environment node
// tangentswarm #528: the state that is only in memory comes back after the reload for a new
// build: the picked board, the open pane or transcript, the toggles, the events panel.
import {describe, expect, it} from 'vitest'
import {RELOADED_KEY, createBuildWatch} from './build-watch.ts'
import {STATE_KEY, STATE_MAX_AGE_MS, cleanState, saveState, takeState, type PageState} from './page-state.ts'

function fakeStore(init: Record<string, string> = {}) {
  const data = new Map(Object.entries(init))
  return {
    getItem: (k: string) => (data.has(k) ? data.get(k)! : null),
    setItem: (k: string, v: string) => { data.set(k, v) },
    removeItem: (k: string) => { data.delete(k) },
    data,
  }
}

const FULL: PageState = {
  boardPick: 'tangentcode/6',
  view: {mode: 'transcript', id: '%12', query: 'pane=%2512', label: 'tangentswarm #528'},
  onlyClaude: true,
  cols: {'tangentcode/6:Done': true, 'tangentcode/4:Backlog': false},
  events: {screen: 'agents', skips: true, height: '320px'},
}
const NOW = 1_800_000_000_000

describe('saveState and takeState', () => {
  it('gives back the picked board, the open view, the toggles and the events panel', () => {
    const store = fakeStore()
    expect(saveState(store, FULL, NOW)).toBe(true)
    expect(takeState(store, NOW + 1500)).toEqual(FULL)
  })

  it('gives the state one time: a later reload by hand starts clean', () => {
    const store = fakeStore()
    saveState(store, FULL, NOW)
    expect(takeState(store, NOW + 1)).toEqual(FULL)
    expect(store.data.has(STATE_KEY)).toBe(false)
    expect(takeState(store, NOW + 2)).toBeNull()
  })

  it('keeps each of the three kinds of open view', () => {
    for (const view of [{mode: 'pane', id: '%7', label: 'w'}, {mode: 'parked', id: 'key-1', label: 'w (parked)'},
      {mode: 'transcript', id: 'key-1', query: 'parked=key-1', label: 'w'}] as const) {
      const store = fakeStore()
      saveState(store, {view}, NOW)
      expect(takeState(store, NOW)!.view).toEqual(view)
    }
  })

  it('drops a state that is too old, from the future, or not the JSON of saveState', () => {
    const old = fakeStore()
    saveState(old, FULL, NOW)
    expect(takeState(old, NOW + STATE_MAX_AGE_MS + 1)).toBeNull()
    expect(old.data.has(STATE_KEY)).toBe(false)   // removed, not kept for the next load
    const future = fakeStore()
    saveState(future, FULL, NOW)
    expect(takeState(future, NOW - 5000)).toBeNull()
    for (const raw of ['', 'not json', 'null', '[]', '{"state":{}}', '{"at":"x","state":{}}']) {
      expect(takeState(fakeStore({[STATE_KEY]: raw}), NOW)).toBeNull()
    }
  })

  it('drops only the bad fields', () => {
    const s = cleanState({
      boardPick: 7, view: {mode: 'shell', id: '%1'}, onlyClaude: 'yes',
      cols: {'a:b': true, 'c:d': 'open'}, events: {screen: 'logs', skips: true, height: '100%; x'},
    })
    expect(s).toEqual({cols: {'a:b': true}, events: {skips: true}})
    expect(cleanState({view: {mode: 'transcript', id: '%1'}}).view).toBeUndefined()   // no query to load
    expect(cleanState({view: {mode: 'pane', id: 'x'.repeat(501)}}).view).toBeUndefined()
    expect(cleanState(null)).toEqual({})
  })

  it('reports a store that is missing or full, and does not throw', () => {
    expect(saveState(null, FULL, NOW)).toBe(false)
    expect(takeState(null, NOW)).toBeNull()
    const full = {getItem: () => null, removeItem: () => {}, setItem: () => { throw new Error('quota') }}
    expect(saveState(full, FULL, NOW)).toBe(false)
    const broken = {getItem: () => { throw new Error('denied') }, removeItem: () => {}, setItem: () => {}}
    expect(takeState(broken, NOW)).toBeNull()
  })
})

describe('the reload for a new build', () => {
  const A = 'a'.repeat(40)
  const B = 'b'.repeat(40)
  // the wiring of main.ts: save the state, then reload
  function page(store: ReturnType<typeof fakeStore>, state: PageState, log: string[]) {
    return createBuildWatch({own: A, store, reload: () => { saveState(store, state, NOW); log.push('reload') }})
  }

  it('saves the state before the reload, and the new page gets it', () => {
    const store = fakeStore()
    const log: string[] = []
    expect(page(store, FULL, log)(B)).toBe(true)
    expect(log).toEqual(['reload'])
    expect(takeState(store, NOW + 800)).toEqual(FULL)
    expect(store.data.get(RELOADED_KEY)).toBe(B)   // the loop guard has its own key
  })

  it('saves nothing when the sha did not change', () => {
    const store = fakeStore()
    const log: string[] = []
    expect(page(store, FULL, log)(A)).toBe(false)
    expect(store.data.has(STATE_KEY)).toBe(false)
    expect(log).toEqual([])
  })
})
