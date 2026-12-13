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

  it('reads an empty or broken snapshot as no workers', () => {
    expect(workerIndex({}).size).toBe(0)
    expect(workerIndex(null).size).toBe(0)
    expect(workerIndex({windows: [{name: 'scratch', state: 'shell'}]}).size).toBe(0)
  })
})
