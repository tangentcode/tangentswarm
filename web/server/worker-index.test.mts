// @vitest-environment node
// tangentswarm #547: a window whose Claude exited is not a live worker.
import {describe, expect, it} from 'vitest'
import {CLAUDE_STATES, workerIndex} from './worker-index.mts'

const REPO = 'tangentcode/platform'
const win = (n: number, state: string, extra = {}) =>
  ({name: `mn-${n}-x`, pane: `%${n}`, state, ticket_info: {repo: REPO, number: n + 1000, pr: {number: n}}, ...extra})
const parked = (n: number, repo = REPO) =>
  ({name: `mn-${n}-x`, key: `mn-${n}-x-20261208-223939`, parked_at: 1796769579, ticket_info: {repo, number: n + 1000, pr: {number: n}}})

describe('workerIndex', () => {
  it.each(CLAUDE_STATES)('calls a window live while Claude runs in it (%s)', (state) => {
    const idx = workerIndex({windows: [win(735, state)], parked: []})
    expect(idx.get('tangentcode/platform#735')).toEqual({kind: 'live', state, window: 'mn-735-x', pane: '%735'})
  })

  it.each(['shell', 'program'])('never calls a window with no Claude live (%s)', (state) => {
    // platform #735: its window ran a plain bash for 5 days and the board said "live"
    const idx = workerIndex({windows: [win(735, state)], parked: []})
    expect(idx.get('tangentcode/platform#735')).toEqual({kind: 'dead', state, window: 'mn-735-x', pane: '%735'})
    expect(idx.get('tangentcode/platform#1735')!.kind).toBe('dead')   // its issue too
  })

  it('shows a bash window with a parked session as parked, in either order', () => {
    for (const data of [{windows: [win(735, 'shell')], parked: [parked(735)]},
                        {parked: [parked(735)], windows: [win(735, 'shell')]}]) {
      const w = workerIndex(data).get('tangentcode/platform#735')!
      expect(w.kind).toBe('parked')
      expect(w).toMatchObject({key: 'mn-735-x-20261208-223939', parked_at: 1796769579})
    }
  })

  it('shows a resumed worker as live, not as its old parked record', () => {
    const w = workerIndex({windows: [win(735, 'working')], parked: [parked(735)]}).get('tangentcode/platform#735')!
    expect(w.kind).toBe('live')
  })

  it('keeps a live window of a card when another window of it runs a shell', () => {
    const data = {windows: [win(735, 'shell'), win(735, 'idle', {name: 'mn-735-y', pane: '%9'})], parked: []}
    expect(workerIndex(data).get('tangentcode/platform#735')).toMatchObject({kind: 'live', window: 'mn-735-y'})
  })

  it('keys by repo: the same number in two repos does not collide', () => {
    const idx = workerIndex({windows: [win(12, 'shell')], parked: [parked(12, 'tangentcode/Methodology')]})
    expect(idx.get('tangentcode/platform#12')!.kind).toBe('dead')
    expect(idx.get('tangentcode/methodology#12')!.kind).toBe('parked')
  })

  // tangentswarm #592: `claude --resume` works where Claude ran, also with no parked row
  const SID = '66562ecc-0e5d-4312-9910-f0e7d92805a6'

  it('the three cases: a parked row, a transcript only, neither', () => {
    const idx = workerIndex({
      windows: [win(120, 'shell', {found_session: SID}), win(125, 'shell', {found_session: SID}), win(81, 'shell', {found_session: ''})],
      parked: [parked(120)],
    })
    expect(idx.get('tangentcode/platform#120')!.kind).toBe('parked')   // the row stays the first source
    expect(idx.get('tangentcode/platform#125')).toEqual({kind: 'found', state: 'shell', window: 'mn-125-x', pane: '%125', session: SID})
    expect(idx.get('tangentcode/platform#1125')!.kind).toBe('found')   // its issue too
    expect(idx.get('tangentcode/platform#81')!.kind).toBe('dead')      // no transcript: nothing to resume
  })

  it('a parked row wins over a found session in either order', () => {
    for (const data of [{windows: [win(125, 'shell', {found_session: SID})], parked: [parked(125)]},
                        {parked: [parked(125)], windows: [win(125, 'shell', {found_session: SID})]}]) {
      expect(workerIndex(data).get('tangentcode/platform#125')!.kind).toBe('parked')
    }
  })

  it.each(CLAUDE_STATES)('a window where Claude runs is live, whatever was found (%s)', (state) => {
    const w = workerIndex({windows: [win(125, state, {found_session: SID})]}).get('tangentcode/platform#125')!
    expect(w.kind).toBe('live')
  })

  it('a found window of a card wins over a dead window of it, and a live one wins over both', () => {
    const dead = win(125, 'shell', {name: 'mn-125-old', pane: '%1'})
    const found = win(125, 'program', {found_session: SID})
    expect(workerIndex({windows: [dead, found]}).get('tangentcode/platform#125')).toMatchObject({kind: 'found', window: 'mn-125-x'})
    const live = win(125, 'idle', {name: 'mn-125-y', pane: '%9'})
    expect(workerIndex({windows: [dead, found, live]}).get('tangentcode/platform#125')!.kind).toBe('live')
  })

  it('never takes a found_session that is not a session id', () => {
    for (const bad of ['x; rm -rf /', '<b>', 7, null, {}]) {
      expect(workerIndex({windows: [win(125, 'shell', {found_session: bad})]}).get('tangentcode/platform#125')!.kind).toBe('dead')
    }
  })

  it('keys a found session by repo: the same number in two repos does not collide', () => {
    const other = {...win(12, 'shell'), ticket_info: {repo: 'tangentcode/Methodology', number: 1012, pr: {number: 12}}}
    const idx = workerIndex({windows: [win(12, 'shell', {found_session: SID}), other]})
    expect(idx.get('tangentcode/platform#12')!.kind).toBe('found')
    expect(idx.get('tangentcode/methodology#12')!.kind).toBe('dead')
  })

  it('reads an empty or broken snapshot as no workers', () => {
    expect(workerIndex({}).size).toBe(0)
    expect(workerIndex(null).size).toBe(0)
    expect(workerIndex({windows: [{name: 'scratch', state: 'shell'}]}).size).toBe(0)
  })
})
