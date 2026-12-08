// Tests for the AI usage strip: tiles for normal, near-limit, unknown and stale data; the API client;
// the debounced refresh button; and late or failed answers.
import {describe, it, expect, afterEach} from 'vitest'
import {readFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {adaptUsage, fixtureUsage, FixtureUsage, fmtET, nextRefreshMs, pickUsage, startUsage, tileView, UsageClient,
  DEBOUNCE_MS, type RefreshResult, type SwarmUsageStrip, type UsageReport, type UsageRow, type UsageSource} from './swarm-usage.mjs'

const NOW = Date.parse('2026-12-07T20:00:00Z')   // 3:00 PM ET
const min = 60000
const iso = (dt: number) => new Date(NOW + dt).toISOString()
const json = (v: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(v), {status, headers: {'Content-Type': 'application/json', ...headers}})
const flush = () => new Promise(r => setTimeout(r, 0))

class FakeSource implements UsageSource {
  live = true
  loads = 0
  posts = 0
  constructor(public report: UsageReport, public post: () => Promise<RefreshResult> = async () => ({})) {}
  async load() { this.loads++; return structuredClone(this.report) }
  async refresh() { this.posts++; return this.post() }}

async function strip(src: UsageSource, now = NOW): Promise<SwarmUsageStrip> {
  const el = document.createElement('swarm-usage-strip') as SwarmUsageStrip
  el.now = () => now
  document.body.append(el)
  el.source = src
  await flush(); await flush()
  return el}
const tile = (el: Element, p: string) => el.shadowRoot!.querySelector(`.tile[data-provider="${p}"]`) as HTMLElement
const btn = (el: Element) => el.shadowRoot!.querySelector('button[data-usage-refresh]') as HTMLButtonElement

describe('usage tiles', () => {
  afterEach(() => { document.body.innerHTML = '' })

  it('normal: shows plan, used/limit, a bar, the reset in ET and the fetch age', async () => {
    const el = await strip(new FakeSource({rows: [
      {provider: 'Claude', plan: 'Max', used: 41, limit: 100, unit: '%', resets_at: iso(3 * 60 * min), fetched_at: iso(-2 * min)}]}))
    const t = tile(el, 'Claude')
    expect(t.className).toBe('tile ok')
    expect(t.textContent).toContain('Max')
    expect(t.querySelector('.amount')!.textContent).toBe('41% of 100%')
    expect((t.querySelector('.fill') as HTMLElement).style.width).toBe('41.0%')
    expect(t.textContent).toContain('resets Dec 7, 6:00 PM ET')
    expect(t.textContent).toContain('fetched 2 min ago')
    expect(t.querySelector('[data-stale]')).toBeNull()})

  it('near the limit: marks the tile near and keeps the bar inside 100%', async () => {
    const el = await strip(new FakeSource({rows: [
      {provider: 'Codex', used: 92, limit: 100, unit: '%', fetched_at: iso(-min)},
      {provider: 'Gemini', used: 1200, limit: 1000, unit: 'requests', fetched_at: iso(-min)}]}))
    expect(tile(el, 'Codex').className).toBe('tile near')
    expect(tile(el, 'Gemini').className).toBe('tile near')
    expect(tile(el, 'Gemini').querySelector('.amount')!.textContent).toBe('1200 / 1000 requests')
    expect((tile(el, 'Gemini').querySelector('.fill') as HTMLElement).style.width).toBe('100.0%')
    expect(tileView({provider: 'x', used: 79, limit: 100}, NOW).state).toBe('ok')
    expect(tileView({provider: 'x', used: 80, limit: 100}, NOW).state).toBe('near')})

  it('error or no source: shows unknown with the reason, never a number', async () => {
    const el = await strip(new FakeSource({rows: [
      {provider: 'Muse', used: null, limit: null, fetched_at: iso(-min), error: 'no source'},
      {provider: 'Grok', used: 5, limit: 10, fetched_at: iso(-min), error: 'HTTP 401'},
      {provider: 'Cursor', fetched_at: iso(-min)}]}))
    for (const [p, why] of [['Muse', 'no source'], ['Grok', 'HTTP 401'], ['Cursor', 'no data']]) {
      const t = tile(el, p)
      expect(t.className).toBe('tile unknown')
      expect(t.querySelector('.reason')!.textContent).toBe(`unknown: ${why}`)
      expect(t.querySelector('.bar')).toBeNull()
      expect(t.querySelector('.amount')).toBeNull()}
    expect(tile(el, 'Grok').textContent).not.toMatch(/\b5\b|\b10\b/)})

  it('used with no limit: shows the real number and no bar', () => {
    const v = tileView({provider: 'x', used: 7, limit: null, unit: 'runs', fetched_at: iso(0)}, NOW)
    expect(v).toMatchObject({state: 'ok', amount: '7 runs used, limit unknown', pct: null})})

  it('stale: data older than 30 minutes, or never fetched, is marked stale', async () => {
    const el = await strip(new FakeSource({rows: [
      {provider: 'Fresh', used: 1, limit: 2, fetched_at: iso(-30 * min)},
      {provider: 'Old', used: 1, limit: 2, fetched_at: iso(-31 * min)},
      {provider: 'Never', used: 1, limit: 2, fetched_at: null}]}))
    expect(tile(el, 'Fresh').querySelector('[data-stale]')).toBeNull()
    expect(tile(el, 'Old').className).toBe('tile ok stale')
    expect(tile(el, 'Old').querySelector('[data-stale]')!.textContent).toBe('stale')
    expect(tile(el, 'Old').textContent).toContain('fetched 31 min ago')
    expect(tile(el, 'Never').textContent).toContain('never fetched')
    expect(tile(el, 'Never').querySelector('[data-stale]')).not.toBeNull()})

  it('the demo fixture has one tile each: normal, near, unknown, stale', async () => {
    const el = await strip(new FakeSource({rows: fixtureUsage(NOW)}))
    expect(tile(el, 'Claude').className).toBe('tile ok')
    expect(tile(el, 'Codex').className).toBe('tile near')
    expect(tile(el, 'Muse').className).toBe('tile unknown')
    expect(tile(el, 'Gemini').className).toBe('tile ok stale')})

  it('escapes provider text', async () => {
    const el = await strip(new FakeSource({rows: [{provider: '<b>x</b>', error: '<img src=y>'}]}))
    expect(el.shadowRoot!.querySelector('b, img')).toBeNull()})})

describe('usage refresh button', () => {
  afterEach(() => { document.body.innerHTML = '' })

  it('is disabled and says when the next real refresh is allowed', async () => {
    const src = new FakeSource({rows: [{provider: 'A', used: 1, limit: 2, fetched_at: iso(-min)}]})
    const el = await strip(src)
    expect(btn(el).disabled).toBe(true)
    expect(el.shadowRoot!.querySelector('[data-next]')!.textContent).toBe(`next refresh at ${fmtET(NOW - min + DEBOUNCE_MS)}`)
    await el.refreshNow()
    expect(src.posts).toBe(0)})

  it('POSTs a refresh, then loads, and keeps the next time the server gives', async () => {
    const src = new FakeSource({rows: [{provider: 'A', used: 1, limit: 2, fetched_at: iso(-10 * min)}]},
      async () => ({nextRefreshAt: iso(5 * min)}))
    const el = await strip(src)
    expect(btn(el).disabled).toBe(false)
    btn(el).click()
    await flush(); await flush()
    expect(src.posts).toBe(1)
    expect(src.loads).toBe(2)
    expect(btn(el).disabled).toBe(true)
    expect(el.shadowRoot!.querySelector('[data-next]')!.textContent).toBe(`next refresh at ${fmtET(NOW + 5 * min)}`)})

  it('a second click while one refresh is in flight sends nothing', async () => {
    let done!: () => void
    const src = new FakeSource({rows: []}, () => new Promise(r => { done = () => r({}) }))
    const el = await strip(src)
    const a = el.refreshNow(), b = el.refreshNow()
    expect(btn(el).disabled).toBe(true)
    done(); await a; await b
    expect(src.posts).toBe(1)})

  it('a failed refresh shows the error, records no next time, and can be tried again', async () => {
    let fail = true
    const src = new FakeSource({rows: [{provider: 'A', used: 1, limit: 2, fetched_at: iso(-10 * min)}]},
      async () => { if (fail) throw new Error('POST /api/usage/refresh: 502'); return {} })
    const el = await strip(src)
    await el.refreshNow()
    expect(el.shadowRoot!.querySelector('.error')!.textContent).toBe('POST /api/usage/refresh: 502')
    expect(el.allowedAt()).toBe(NOW - 10 * min + DEBOUNCE_MS)
    expect(btn(el).disabled).toBe(false)
    expect(src.loads).toBe(1)
    fail = false
    await el.refreshNow()
    expect(src.posts).toBe(2)
    expect(el.shadowRoot!.querySelector('.error')).toBeNull()})

  it('a late answer to an older load does not replace a newer one', async () => {
    const answers: ((r: UsageReport) => void)[] = []
    const src: UsageSource = {live: true, refresh: async () => ({}),
      load: () => new Promise(r => answers.push(r))}
    const el = document.createElement('swarm-usage-strip') as SwarmUsageStrip
    el.now = () => NOW
    document.body.append(el)
    el.source = src
    const second = el.load()
    answers[1]({rows: [{provider: 'New', used: 1, limit: 2, fetched_at: iso(0)}]})
    await second
    answers[0]({rows: [{provider: 'Old', used: 1, limit: 2, fetched_at: iso(-60 * min)}]})
    await flush()
    expect(el.report!.rows.map(r => r.provider)).toEqual(['New'])
    expect(tile(el, 'Old')).toBeNull()})})

describe('usage API client', () => {
  const rows: UsageRow[] = [{provider: 'claude', plan: 'Max', used: 3, limit: 10, unit: '%', fetched_at: iso(0)}]

  it('reads a list, a {providers: list} or a {providers: {name: row}} body', () => {
    expect(adaptUsage(rows).rows).toEqual(rows)
    expect(adaptUsage({providers: rows, next_refresh_at: iso(min)})).toEqual({rows, nextRefreshAt: iso(min)})
    expect(adaptUsage({providers: {codex: {used: 1, limit: 2}}}).rows).toEqual([{provider: 'codex', used: 1, limit: 2}])
    expect(adaptUsage({usage: [{plan: 'no provider'}]}).rows).toEqual([])
    expect(adaptUsage(null).rows).toEqual([])})

  it('next refresh: the API time, else the newest fetch plus the debounce', () => {
    expect(nextRefreshMs({rows, nextRefreshAt: iso(7 * min)})).toBe(NOW + 7 * min)
    expect(nextRefreshMs({rows: [...rows, {provider: 'b', fetched_at: iso(-20 * min)}]})).toBe(NOW + DEBOUNCE_MS)
    expect(nextRefreshMs({rows: [{provider: 'b'}]})).toBeNull()})

  it('GETs /api/usage and POSTs /api/usage/refresh with the session cookie', async () => {
    const calls: [string, RequestInit | undefined][] = []
    const c = new UsageClient(async (u, i) => { calls.push([u, i]); return u.endsWith('/refresh') ? json({next_refresh_at: iso(min)}) : json({providers: rows}) })
    expect((await c.load()).rows).toEqual(rows)
    expect(await c.refresh()).toEqual({nextRefreshAt: iso(min)})
    expect(calls.map(([u, i]) => [u, i?.method ?? 'GET', i?.credentials])).toEqual([
      ['/api/usage', 'GET', 'same-origin'], ['/api/usage/refresh', 'POST', 'same-origin']])})

  it('a debounced refresh (429) is not an error; Retry-After gives the next time', async () => {
    const c = new UsageClient(async () => new Response('', {status: 429, headers: {'Retry-After': '120'}}))
    const t0 = Date.now()
    const at = Date.parse((await c.refresh()).nextRefreshAt!)
    expect(at - t0).toBeGreaterThanOrEqual(119000)
    expect(at - t0).toBeLessThan(125000)})

  it('a failed GET or POST throws', async () => {
    const c = new UsageClient(async () => json({}, 500))
    await expect(c.load()).rejects.toThrow('GET /api/usage: 500')
    await expect(c.refresh()).rejects.toThrow('POST /api/usage/refresh: 500')})

  it('falls back to labelled demo data when GET /api/usage does not answer', async () => {
    const down = new UsageClient(async () => json({}, 404))
    const p = await pickUsage(down, () => new FixtureUsage())
    expect(p.source.live).toBe(false)
    expect(p.demo).toContain('GET /api/usage: 404')
    const up = new UsageClient(async () => json(rows))
    expect(await pickUsage(up, () => new FixtureUsage())).toEqual({source: up, demo: ''})
    expect((await pickUsage(up, () => new FixtureUsage(), true)).demo).toBe('Demo usage (?fixture is set).')})})

describe('usage start does not hold up the board (Codex on #326)', () => {
  afterEach(() => { document.body.innerHTML = '' })
  const hang = (_u: string, i?: RequestInit) => new Promise<Response>((_, no) =>
    i?.signal?.addEventListener('abort', () => no(new Error('aborted'))))

  it('a GET /api/usage that never answers fails after the timeout and aborts the request', async () => {
    let signal: AbortSignal | undefined
    const c = new UsageClient((u, i) => { signal = i?.signal ?? undefined; return hang(u, i) }, '/api', 20)
    await expect(c.load()).rejects.toThrow('GET /api/usage: no answer in 0.02 s')
    expect(signal?.aborted).toBe(true)})

  it('a stalled usage API falls back to demo data in the strip', async () => {
    const el = document.createElement('swarm-usage-strip') as SwarmUsageStrip
    document.body.append(el)
    await startUsage(el, new UsageClient(hang, '/api', 20), () => new FixtureUsage())
    await flush(); await flush()
    expect(el.source!.live).toBe(false)
    expect(el.demo).toContain('no answer in 0.02 s')
    expect(tile(el, 'Claude')).not.toBeNull()})

  it('a stalled reload shows an error and keeps the last tiles', async () => {
    let stall = false
    const c = new UsageClient((u, i) => stall ? hang(u, i) : Promise.resolve(json([{provider: 'A', used: 1, limit: 2, fetched_at: iso(0)}])), '/api', 20)
    const el = await strip(c)
    stall = true
    await el.load()
    expect(el.shadowRoot!.querySelector('.error')!.textContent).toContain('no answer')
    expect(tile(el, 'A')).not.toBeNull()})

  it('the page entry starts usage without awaiting it, outside the board start', () => {
    const src = readFileSync(resolve(import.meta.dirname, '../../../app/swarm/swarm.mts'), 'utf8')
    expect(src).toMatch(/^void startUsage\(/m)
    const board = src.slice(src.indexOf('await Promise.all('), src.indexOf('const ctl ='))
    expect(board).not.toMatch(/usage/i)})})
