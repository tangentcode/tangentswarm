// Tests for the Swarm status API client, the demo fixture and the source choice.
import {describe, it, expect} from 'vitest'
import {actionsFor, SwarmClient} from './swarm-api.mjs'
import {FixtureSwarm, fixtureSnapshot} from './swarm-fixture.mjs'
import {pickSource} from './swarm-source.mjs'

const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), {status, headers: {'Content-Type': 'application/json'}})

describe('SwarmClient', () => {
  it('reads places, transitions, events and lease under /api/ only', async () => {
    const s = fixtureSnapshot(), seen: string[] = []
    const c = new SwarmClient(async (url) => {
      seen.push(url)
      const part = url.split('/').pop()
      return json(part === 'places' ? {places: s.places, cards: s.cards}
        : part === 'transitions' ? s.transitions : part === 'events' ? s.events : s.lease)})
    expect(await c.load()).toEqual(s)
    expect(seen.sort()).toEqual(['places', 'transitions', 'events', 'lease'].sort().map(p => `/api/swarms/main/${p}`))
    for (const u of seen) expect(u).not.toMatch(/\/(login|token|authorize|register|revoke|\.well-known)\b/)})

  it('posts a human action as JSON and throws on a refusal', async () => {
    let got: any
    const c = new SwarmClient(async (url, init) => {
      got = {url, method: init?.method, body: JSON.parse(String(init?.body))}
      return got.body.action === 'answer' ? new Response('no', {status: 409}) : new Response(null, {status: 204})})
    await c.act({action: 'close', card: 'c1'})
    expect(got).toEqual({url: '/api/swarms/main/actions', method: 'POST', body: {action: 'close', card: 'c1'}})
    await expect(c.act({action: 'answer', card: 'c1', answer: 'x'})).rejects.toThrow(/409 no/)})

  it('fails the load when any read fails', async () => {
    const c = new SwarmClient(async url => url.endsWith('events') ? json({}, 500) : json([]))
    await expect(c.load()).rejects.toThrow(/events: 500/)})})

describe('FixtureSwarm', () => {
  const at = () => '2026-11-14T15:00:00Z'
  it('offers the two Triage actions only on Triage cards and Answer only on Needs Input cards', () => {
    const s = fixtureSnapshot(), card = (id: string) => s.cards.find(c => c.id === id)!
    expect(actionsFor(s, card('c498')).map(a => a.action.id)).toEqual(['approve', 'close'])
    expect(actionsFor(s, card('c482')).map(a => a.action.id)).toEqual(['answer'])
    expect(actionsFor(s, card('c480'))).toEqual([])
    expect(actionsFor(s, card('c477'))).toEqual([])})

  it('moves a card along the step of its action and logs a handled event', async () => {
    const f = new FixtureSwarm(fixtureSnapshot(), at)
    await f.act({action: 'approve', card: 'c497'})
    await f.act({action: 'close', card: 'c498'})
    await f.act({action: 'answer', card: 'c482', answer: 'Keep it'})
    const s = await f.load(), place = (id: string) => s.cards.find(c => c.id === id)!.place
    expect([place('c497'), place('c498'), place('c482')]).toEqual(['backlog', 'cancelled', 'in-progress'])
    expect(s.cards.find(c => c.id === 'c482')!.question).toBeUndefined()
    expect(s.events.slice(-3).map(e => [e.kind, e.handled])).toEqual([['human.approve', true], ['human.close', true], ['human.answer', true]])
    expect(s.events.at(-1)!.text).toBe('Answer: #482 - Keep it')})

  it('refuses actions the step does not allow, and an action with no target and no proposed place', async () => {
    const f = new FixtureSwarm(fixtureSnapshot(), at)
    await expect(f.act({action: 'close', card: 'c480'})).rejects.toThrow(/not allowed/)
    await expect(f.act({action: 'answer', card: 'c498'})).rejects.toThrow(/not allowed/)
    await expect(f.act({action: 'approve', card: 'nope'})).rejects.toThrow(/no card/)
    await f.act({action: 'close', card: 'c498'})
    await expect(f.act({action: 'approve', card: 'c498'})).rejects.toThrow(/not allowed/)
    const s = fixtureSnapshot()
    delete s.transitions.find(t => t.id === 'approve')!.actions![0].to
    s.cards.push({id: 'q', title: 'q', place: 'triage'}, {id: 'p', title: 'p', place: 'triage', proposed: 'backlog'})
    const g = new FixtureSwarm(s, at)
    await expect(g.act({action: 'approve', card: 'q'})).rejects.toThrow(/no proposed place/)
    await g.act({action: 'approve', card: 'p'})
    expect((await g.load()).cards.find(c => c.id === 'p')!.place).toBe('backlog')})

  it('hands out copies, so a caller cannot change the board by accident', async () => {
    const f = new FixtureSwarm(fixtureSnapshot(), at)
    ;(await f.load()).cards[0].place = 'done'
    expect((await f.load()).cards[0].place).toBe('triage')})

  it('has at least one unhandled event, so the log shows the marking', () => {
    expect(fixtureSnapshot().events.some(e => !e.handled)).toBe(true)})})

describe('pickSource', () => {
  const live = (ok: boolean) => ({live: true, load: async () => { if (!ok) throw new Error('404'); return fixtureSnapshot() }, act: async () => {}})
  it('uses the live API when it answers', async () => {
    const r = await pickSource(live(true), () => new FixtureSwarm())
    expect([r.source.live, r.demo]).toEqual([true, ''])})
  it('falls back to labelled demo data when the API fails, or when ?fixture is set', async () => {
    const r = await pickSource(live(false), () => new FixtureSwarm())
    expect(r.source.live).toBe(false)
    expect(r.demo).toMatch(/Demo data.*tangentswarm#24.*404/)
    const f = await pickSource(live(true), () => new FixtureSwarm(), true)
    expect(f.source.live).toBe(false)
    expect(f.demo).toMatch(/fixture/)})})
