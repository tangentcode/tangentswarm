// tangentswarm #547: the card badge never says "live" for a window with no Claude.
import {describe, expect, it} from 'vitest'
import {workerBadge} from './worker-badge.ts'

describe('workerBadge', () => {
  it('names the state of a live Claude', () => {
    expect(workerBadge({kind: 'live', state: 'working', window: 'mn-1-x'})).toEqual({cls: 'working', label: 'working', title: 'mn-1-x'})
    expect(workerBadge({kind: 'live', state: 'idle', window: 'mn-1-x'})!.label).toBe('idle')
    expect(workerBadge({kind: 'live', state: 'blocked', window: 'mn-1-x'})).toMatchObject({cls: 'blocked', label: 'live'})
  })

  it('shows a parked session as parked', () => {
    expect(workerBadge({kind: 'parked', window: 'mn-735-x'})).toEqual({cls: 'parked', label: 'parked', title: 'mn-735-x'})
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
