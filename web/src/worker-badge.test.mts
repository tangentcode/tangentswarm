// tangentswarm #547: the card badge never says "live" for a window with no Claude.
import {describe, expect, it} from 'vitest'
import {workerBadge} from './worker-badge.ts'

describe('workerBadge', () => {
  it('names the state of a live Claude', () => {
    expect(workerBadge({kind: 'live', state: 'working', window: 'mn-1-x'})).toEqual({cls: 'working', label: 'working', title: 'mn-1-x'})
    expect(workerBadge({kind: 'live', state: 'idle', window: 'mn-1-x'})!.label).toBe('idle')
    expect(workerBadge({kind: 'live', state: 'blocked', window: 'mn-1-x'})).toMatchObject({cls: 'blocked', label: 'live'})
    // tangentswarm #611: a Claude that waits for its usage limit is live, and says so
    expect(workerBadge({kind: 'live', state: 'limit', window: 'mn-1-x'})).toMatchObject({cls: 'limit', label: 'usage limit'})
  })

  it('shows a parked session as parked', () => {
    expect(workerBadge({kind: 'parked', window: 'mn-735-x'})).toEqual({cls: 'parked', label: 'parked', title: 'mn-735-x'})
  })

  it('shows a window with a transcript but no parked row as resumable, with the session id in the tooltip', () => {
    // tangentswarm #592 (mn-125): claude --resume works there, so the card is not dead
    const sid = '66562ecc-0e5d-4312-9910-f0e7d92805a6'
    const b = workerBadge({kind: 'found', state: 'shell', window: 'mn-125-x', session: sid})!
    expect(b.label).toBe('parked (found)')
    expect(b.cls).toBe('parked')
    expect(b.title).toContain('mn-125-x')
    expect(b.title).toContain(`claude --resume ${sid}`)
  })

  it('shows a window with no Claude and no parked session as dead, and says why', () => {
    const b = workerBadge({kind: 'dead', state: 'shell', window: 'mn-735-x'})!
    expect(b.label).toBe('dead')
    expect(b.cls).toBe('dead')
    expect(b.title).toContain('no Claude runs')
  })

  it('shows nothing for no worker or an unknown kind', () => {
    expect(workerBadge(null)).toBeNull()
    expect(workerBadge(undefined)).toBeNull()
    expect(workerBadge({kind: 'other', window: 'x'})).toBeNull()
  })
})
