// @vitest-environment node
// tangentswarm #788: the server cache of /status/api/why (why.mts).
import {describe, expect, it} from 'vitest'
import {createWhy, parseWhyRefs, WHY_MAX_REFS} from './why.mts'

describe('parseWhyRefs', () => {
  it('takes owner/repo#n refs, lower case, each once, sorted', () => {
    expect(parseWhyRefs('b/c#2, A/B#1,a/b#1')).toEqual(['a/b#1', 'b/c#2'])
  })
  it('refuses item ids, other text, none, and too many', () => {
    expect(parseWhyRefs('item:PVTI_1')).toBeNull()
    expect(parseWhyRefs('a/b#1;rm -rf')).toBeNull()
    expect(parseWhyRefs('--help')).toBeNull()
    expect(parseWhyRefs('')).toBeNull()
    expect(parseWhyRefs(null)).toBeNull()
    expect(parseWhyRefs(Array.from({length: WHY_MAX_REFS + 1}, (_, i) => `a/b#${i + 1}`).join(','))).toBeNull()
  })
})

describe('createWhy', () => {
  const okReply = (n: number) => ({status: 200, body: JSON.stringify({ok: true, n})})
  it('a bad ask is a 400 and runs nothing', async () => {
    let runs = 0
    const get = createWhy(async () => { runs++; return okReply(1) })
    expect((await get('nope')).status).toBe(400)
    expect(runs).toBe(0)
  })
  it('shares a running read, keeps a good answer for ttl, in any ref order', async () => {
    let clock = 0
    const seen: string[][] = []
    const get = createWhy(async (refs) => { seen.push(refs); return okReply(seen.length) }, {ttl: 1000, now: () => clock})
    const [a, b] = await Promise.all([get('a/b#2,a/b#1'), get('a/b#1,a/b#2')])
    expect(seen).toEqual([['a/b#1', 'a/b#2']])
    expect(a).toEqual(b)
    clock = 999
    expect(await get('a/b#1,a/b#2')).toEqual(a)
    clock = 1000
    await get('a/b#1,a/b#2')
    expect(seen).toHaveLength(2)
  })
  it('does not keep a failed read: the next ask reads again', async () => {
    let n = 0
    const get = createWhy(async () => (++n === 1 ? {status: 503, body: '{"ok":false}'} : okReply(n)))
    expect((await get('a/b#1')).status).toBe(503)
    expect((await get('a/b#1')).status).toBe(200)
    expect(n).toBe(2)
  })
  it('a read that throws is a 500, not kept, and frees its place', async () => {
    let n = 0
    const get = createWhy(async () => { if (++n === 1) throw new Error('spawn'); return okReply(n) }, {busy: 1})
    expect((await get('a/b#1')).status).toBe(500)
    expect((await get('a/b#2')).status).toBe(200)
  })
  it('more than busy reads at a time get a 503, and the place is free after', async () => {
    let release = () => {}
    const get = createWhy(() => new Promise((res) => { release = () => res(okReply(1)) }), {busy: 1})
    const first = get('a/b#1')
    expect((await get('a/b#2')).status).toBe(503)
    release()
    await first
    const again = get('a/b#2')
    release()
    expect((await again).status).toBe(200)
  })
})

describe('drop (#832)', () => {
  it('a reply makes the next ask read again, also when a read runs; other keys stay', async () => {
    let n = 0
    const waits: (() => void)[] = []
    const get = createWhy(() => new Promise((res) => { const i = ++n; waits.push(() => res({status: 200, body: String(i)})) }))
    const old = get('a/b#1,a/b#2'); const other = get('a/b#11')
    get.drop('A/B#1')                       // while the read runs
    const next = get('a/b#1,a/b#2')
    waits.forEach((w) => w())
    expect([(await old).body, (await other).body, (await next).body]).toEqual(['1', '2', '3'])
    expect((await get('a/b#1,a/b#2')).body).toBe('3')    // the old read did not replace it
    get.drop('a/b#1')
    const again = get('a/b#2,a/b#1')
    waits[3]()
    expect((await again).body).toBe('4')
    expect((await get('a/b#11')).body).toBe('2')
  })
})
