// @vitest-environment node
// tangentswarm #528: a changed served sha reloads the page once; an unchanged sha does not.
import {describe, expect, it} from 'vitest'
import {RELOADED_KEY, checkVersionFile, createBuildWatch, pageSha} from './build-watch.ts'

const A = 'a'.repeat(40)
const B = 'b'.repeat(40)
const C = 'c'.repeat(40)

function fakeStore(init: Record<string, string> = {}) {
  const data = new Map(Object.entries(init))
  return {getItem: (k: string) => (data.has(k) ? data.get(k)! : null), setItem: (k: string, v: string) => { data.set(k, v) }, data}
}

function watch(own: string | null, store: ReturnType<typeof fakeStore> | null = fakeStore()) {
  const reloads: string[] = []
  const seen = createBuildWatch({own, reload: () => reloads.push('reload'), store})
  return {seen, reloads, store}
}

describe('createBuildWatch', () => {
  it('does not reload while the served sha is the sha of the page', () => {
    const w = watch(A)
    expect(w.seen(A)).toBe(false)
    expect(w.seen(A)).toBe(false)
    expect(w.reloads).toEqual([])
    expect(w.store!.data.has(RELOADED_KEY)).toBe(false)
  })

  it('reloads one time when the served sha changes', () => {
    const w = watch(A)
    expect(w.seen(A)).toBe(false)
    expect(w.seen(B)).toBe(true)
    expect(w.reloads).toEqual(['reload'])
    expect(w.store!.data.get(RELOADED_KEY)).toBe(B)
  })

  it('reloads one time when the same new sha comes twice (the push and the file check)', () => {
    const w = watch(A)
    w.seen(B)
    w.seen(B)
    w.seen(C)   // the reload is already under way
    expect(w.reloads).toEqual(['reload'])
  })

  it('does not reload again for the same sha when the reload gave the old page (cached index.html)', () => {
    const store = fakeStore()
    watch(A, store).seen(B)
    const again = watch(A, store)   // the page after the reload: still build A
    expect(again.seen(B)).toBe(false)
    expect(again.reloads).toEqual([])
    expect(again.seen(C)).toBe(true)   // a later build is a new reason
    expect(again.reloads).toEqual(['reload'])
  })

  it('reloads for a rollback to an older sha too', () => {
    const store = fakeStore()
    watch(A, store).seen(B)
    const onB = watch(B, store)
    expect(onB.seen(B)).toBe(false)
    expect(onB.seen(A)).toBe(true)
    expect(onB.reloads).toEqual(['reload'])
  })

  it('takes the first sha as its own when the page has none, then reloads on a change', () => {
    const w = watch('')
    expect(w.seen(A)).toBe(false)
    expect(w.seen(A)).toBe(false)
    expect(w.seen(B)).toBe(true)
    expect(w.reloads).toEqual(['reload'])
  })

  it('ignores a value that is not a sha', () => {
    const w = watch(A)
    for (const v of ['', null, undefined, 7, 'not a sha', {sha: B}]) expect(w.seen(v)).toBe(false)
    expect(w.reloads).toEqual([])
  })

  it('does not reload when no store can hold the sha', () => {
    expect(watch(A, null).seen(B)).toBe(false)
    const broken = {getItem: () => null, setItem: () => { throw new Error('quota') }}
    const reloads: number[] = []
    expect(createBuildWatch({own: A, reload: () => reloads.push(1), store: broken})(B)).toBe(false)
    const deaf = {getItem: () => null, setItem: () => {}}   // takes the write, keeps nothing
    expect(createBuildWatch({own: A, reload: () => reloads.push(1), store: deaf})(B)).toBe(false)
    expect(reloads).toEqual([])
  })
})

describe('pageSha', () => {
  const doc = (content: string | null) => ({querySelector: (sel: string) => (
    sel === 'meta[name="swarm-web-sha"]' && content !== null ? {getAttribute: () => content} : null) as any})
  it('reads the meta tag that the deploy adds', () => {
    expect(pageSha(doc(A))).toBe(A)
  })
  it('is empty for a build with no meta tag', () => {
    expect(pageSha(doc(null))).toBe('')
  })
})

describe('checkVersionFile', () => {
  const answer = (body: unknown, ok = true) => (async (url: string, init: RequestInit) => {
    calls.push([url, init.cache])
    return {ok, json: async () => { if (body instanceof Error) throw body; return body }}
  }) as unknown as typeof fetch
  let calls: unknown[][] = []

  it('reads the file past the cache and reloads on a changed sha', async () => {
    calls = []
    const w = watch(A)
    expect(await checkVersionFile('/version.json', w.seen, answer({sha: B}))).toBe(true)
    expect(calls).toEqual([['/version.json', 'no-store']])
    expect(w.reloads).toEqual(['reload'])
  })

  it('does not reload on the same sha', async () => {
    const w = watch(A)
    expect(await checkVersionFile('/version.json', w.seen, answer({sha: A}))).toBe(false)
    expect(w.reloads).toEqual([])
  })

  it('changes nothing on a failed read or an answer that is not the version JSON', async () => {
    const w = watch(A)
    expect(await checkVersionFile('/version.json', w.seen, answer({sha: B}, false))).toBe(false)
    expect(await checkVersionFile('/version.json', w.seen, answer(new Error('<!doctype html>')))).toBe(false)
    expect(await checkVersionFile('/version.json', w.seen, answer(null))).toBe(false)
    expect(await checkVersionFile('/version.json', w.seen, (async () => { throw new Error('offline') }) as unknown as typeof fetch)).toBe(false)
    expect(w.reloads).toEqual([])
  })
})
