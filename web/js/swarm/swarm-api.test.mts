// Tests for the Swarm status API client, the demo fixture and the source choice.
import {describe, it, expect} from 'vitest'
import {actionsFor, adaptLease, adaptPlaces, SwarmClient} from './swarm-api.mjs'
import {emptyPanelState, layoutBoard} from './petri-layout.mjs'
import {FixtureSwarm, fixtureSnapshot} from './swarm-fixture.mjs'
import {pickSource} from './swarm-source.mjs'

const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), {status, headers: {'Content-Type': 'application/json'}})

// Bodies in the shape swarm-api (tangentswarm/status_api.py) answers with.
const R = 'tangentcode/tangentswarm', O = 'tangentcode/other'
const apiCard = (repo: string, number: number, col: string, kind = 'pr') => ({number, repo, kind, title: `t${number}`, item: `I${number}`,
  col, draft: false, head: 'abc', labels: [], own_labels: [], closes: [], due: null, milestone: null, ft: false,
  url: `https://github.com/${repo}/${kind === 'pr' ? 'pull' : 'issues'}/${number}`})
const API = {
  swarms: {swarms: [{board: 6, repos: [R], staging: true, path: '/api/swarms/6'}, {board: 7, repos: [O], staging: false, path: '/api/swarms/7'}]},
  places: {board: 6, at: 1, active_fast_track: false, places: [
    {key: 'Triage', name: 'Triage', count: 1, cards: [apiCard(R, 11, 'Triage', 'issue')]},
    {key: 'In Progress', name: 'In Progress', count: 2, cards: [apiCard(R, 12, 'In Progress'), apiCard(O, 12, 'In Progress')]},
    {key: 'Needs Input', name: 'Needs Input', count: 0, cards: []},
    {key: 'Pending', name: 'Staging', count: 0, cards: []},
    {key: 'Ready', name: 'Ready', count: 0, cards: []},
    {key: 'Done', name: 'Done', count: 0, cards: []}]},
  transitions: {board: 6, limits: {Pending: {target: 2, min: 2, max: 3}}, transitions: [
    {name: 'new issue', from: ['(none)'], to: 'Triage', by: 'swarm-webhook', rule: 'a new issue gets its card in Triage', human: false, action: null},
    {name: 'triage: approve', from: ['Triage'], to: 'In Progress', by: 'human', rule: 'approve', human: true, action: 'POST ...'},
    {name: 'needs input', from: ['In Progress'], to: 'Needs Input', by: 'agent-report', rule: 'asks', human: false, action: null},
    {name: 'answer', from: ['Needs Input'], to: 'In Progress', by: 'human', rule: 'answers', human: true, action: 'POST ...'},
    {name: 'pull', from: ['In Progress'], to: 'Pending', by: 'swarm-flow', rule: 'pull', human: false, action: null},
    {name: 'to Ready', from: ['Pending'], to: 'Ready', by: 'swarm-promoted', rule: 'gated', human: false, action: null},
    {name: 'merged', from: ['Ready'], to: 'Done', by: 'owner bot', rule: 'merge', human: false, action: null},
    {name: 'closed', from: ['(any)'], to: 'Canceled', by: 'swarm-webhook', rule: 'closed', human: false, action: null}]},
  events: {next: 3, events: [
    {id: 1, stage: 'event', source: 'github', event: 'pull_request', action: 'opened', delivery: 'd1', repo: R, pr: 12,
      sender: 'bob', actor: null, received: 1, received_at: '2026-12-07T10:00:00-05:00', reason: null, error: null,
      state: 'handled', why: null, done: [], notes: [], decisions: []},
    {id: 2, stage: 'received', source: 'github', event: 'issue_comment', action: null, delivery: 'd2', repo: O, pr: 12,
      sender: 'amy', actor: null, received: 2, received_at: '2026-12-07T10:01:00-05:00', reason: null, error: null,
      state: 'unhandled', why: 'received, but no handled row', done: [], notes: [], decisions: []},
    {id: 3, stage: 'received', source: 'github', event: 'push', action: null, delivery: 'd3', repo: R, pr: null,
      sender: null, actor: null, received: 3, received_at: '2026-12-07T10:02:00-05:00', reason: 'bad signature', error: null,
      state: 'dropped', why: 'bad signature', done: [], notes: [], decisions: []}]},
  lease: {coordinator: {holder: null, kind: null, expires_at: null, handoff_to: null, status: 'none', note: 'planned'},
    serial_lock: {holder: null, queued: []}}}

const apiFetch = (seen: string[] = [], api: any = API) => async (url: string) => {
  seen.push(url)
  if (url === '/api/swarms') return json(api.swarms)
  const m = url.match(/^\/api\/swarms\/(\d+)\/(\w+)$/)
  return m ? json(api[m[2]]) : json({error: 'not found'}, 404)}

describe('SwarmClient', () => {
  it('takes the numeric board ID from GET /api/swarms, never "main", and reads only under /api/', async () => {
    const seen: string[] = []
    await new SwarmClient(apiFetch(seen)).load()
    expect(seen[0]).toBe('/api/swarms')
    expect(seen.slice(1).sort()).toEqual(['events', 'lease', 'places', 'transitions'].map(p => `/api/swarms/6/${p}`))
    for (const u of seen) expect(u).not.toMatch(/main|\/(login|token|authorize|register|revoke|\.well-known)\b/)})

  it('reads the board it is asked for, and fails when no swarm runs it', async () => {
    const seen: string[] = []
    await new SwarmClient(apiFetch(seen), '/api', 7).load()
    expect(seen.slice(1).every(u => u.startsWith('/api/swarms/7/'))).toBe(true)
    await expect(new SwarmClient(apiFetch(), '/api', 9).load()).rejects.toThrow(/no swarm runs board 9/)
    await expect(new SwarmClient(apiFetch([], {...API, swarms: {swarms: []}})).load()).rejects.toThrow(/no swarm board/)})

  it('tries the board lookup again after it failed, and then keeps it', async () => {
    let down = true
    const seen: string[] = [], f = apiFetch(seen)
    const c = new SwarmClient(async url => down && url === '/api/swarms' ? json({}, 502) : f(url))
    await expect(c.load()).rejects.toThrow(/swarms: 502/)
    down = false
    await c.load(); await c.load()
    expect(seen.filter(u => u === '/api/swarms')).toHaveLength(1)})

  it('turns the swarm-api envelopes into a snapshot the board can draw', async () => {
    const s = await new SwarmClient(apiFetch()).load()
    expect(s.places.map(p => [p.id, p.name, p.limit])).toEqual([['Triage', 'Triage', undefined], ['In Progress', 'In Progress', undefined],
      ['Needs Input', 'Needs Input', undefined], ['Pending', 'Staging', 3], ['Ready', 'Ready', undefined], ['Done', 'Done', undefined]])
    expect(s.cards.map(c => [c.id, c.place, c.number])).toEqual([[`${R}#11`, 'Triage', 11], [`${R}#12`, 'In Progress', 12], [`${O}#12`, 'In Progress', 12]])
    expect(s.cards[0].url).toBe(`https://github.com/${R}/issues/11`)
    const step = (n: string) => s.transitions.find(t => t.name === n)!
    expect([step('new issue').from, step('new issue').to]).toEqual([[], ['Triage']])
    expect([step('closed').from, step('closed').to]).toEqual([[], ['Canceled']])
    expect([step('pull').from, step('pull').to, step('pull').human]).toEqual([['In Progress'], ['Pending'], false])
    expect(step('answer').human).toBe(true)
    expect(step('pull').doc).toBe('pull By: swarm-flow.')
    expect(s.transitions.every(t => Array.isArray(t.from) && Array.isArray(t.to) && !t.actions)).toBe(true)
    expect(s.events.map(e => [e.id, e.kind, e.handled, e.card])).toEqual([
      ['1', 'pull_request.opened', true, `${R}#12`], ['2', 'issue_comment', false, `${O}#12`], ['3', 'push', true, undefined]])
    expect(s.events[1].text).toBe(`${O}#12 issue_comment by amy (unhandled: received, but no handled row)`)
    expect(s.events[0].at).toBe('2026-12-07T10:00:00-05:00')
    expect(s.lease).toBeNull()
    expect(() => layoutBoard(s, emptyPanelState())).not.toThrow()})

  it('keeps the same PR number in two repos apart, in cards and in the event links', async () => {
    const s = await new SwarmClient(apiFetch()).load()
    const ip = s.cards.filter(c => c.place === 'In Progress').map(c => c.id)
    expect(new Set(ip).size).toBe(2)
    expect(s.events[0].card).not.toBe(s.events[1].card)})

  it('carries the Codex round count and flag of a PR card, keyed by repo (tangentswarm #583)', () => {
    const {cards} = adaptPlaces({places: [{key: 'Auto Review', name: 'Auto Review', cards: [
      {...apiCard(R, 12, 'Auto Review'), codex_rounds: 6, codex_flag: true},
      {...apiCard(O, 12, 'Auto Review'), codex_rounds: 1, codex_flag: false},
      apiCard(R, 11, 'Auto Review', 'issue')]}]})
    expect(cards.map(c => [c.id, c.rounds, c.roundFlag])).toEqual([
      [`${R}#12`, 6, true], [`${O}#12`, 1, false], [`${R}#11`, undefined, undefined]])})

  it('shows a coordinator lease when one is held', () => {
    expect(adaptLease({coordinator: {holder: 'swarmbot', kind: 'bot', expires_at: '2026-12-07T11:00:00Z'}}))
      .toEqual({holder: 'swarmbot', kind: 'bot', expires: '2026-12-07T11:00:00Z'})
    expect(adaptLease({coordinator: {holder: 'x', kind: 'odd'}})).toEqual({holder: 'x', kind: 'coordinator'})
    expect(adaptLease({})).toBeNull()})

  it('posts a human action as JSON to the numeric board and throws on a refusal', async () => {
    let got: any
    const f = apiFetch()
    const c = new SwarmClient(async (url, init) => {
      if (init?.method !== 'POST') return f(url)
      got = {url, method: init?.method, body: JSON.parse(String(init?.body))}
      return got.body.action === 'answer' ? new Response('no', {status: 409}) : new Response(null, {status: 204})})
    await c.act({action: 'close', card: 'c1'})
    expect(got).toEqual({url: '/api/swarms/6/actions', method: 'POST', body: {action: 'close', card: 'c1'}})
    await expect(c.act({action: 'answer', card: 'c1', answer: 'x'})).rejects.toThrow(/409 no/)})

  it('fails the load when any read fails, so the page falls back to the labelled demo data', async () => {
    const f = apiFetch()
    const c = new SwarmClient(async url => url.endsWith('events') ? json({}, 500) : f(url))
    await expect(c.load()).rejects.toThrow(/events: 500/)
    const r = await pickSource(c, () => new FixtureSwarm())
    expect(r.source.live).toBe(false)})})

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
