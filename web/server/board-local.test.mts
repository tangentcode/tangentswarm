// @vitest-environment node
// tangentswarm #901: which board the swarm's snapshot covers, so that it needs no TTL read.
import {describe, expect, it} from 'vitest'
import {snapshotCovers} from './board-local.mts'

const NOW = 5_000_000_000
const MAX = 60_000
const at = (ageMs: number, cards: unknown[] = [{}]) => ({at: (NOW - ageMs) / 1000, cards})
const covers = (key: string, own: string | undefined, snap: ReturnType<typeof at> | null) => snapshotCovers(key, own, snap, NOW, MAX)

describe('snapshotCovers', () => {
  it('covers the board of the snapshot while its last sync is recent', () => {
    expect(covers('org-one/4', 'org-one/4', at(MAX - 1000))).toBe(true)
    expect(covers('org-one/4', 'org-one/4', at(MAX))).toBe(false)
  })

  it('covers no other board, also not the same number of another owner', () => {
    expect(covers('org-one/6', 'org-one/4', at(0))).toBe(false)
    expect(covers('org-two/4', 'org-one/4', at(0))).toBe(false)
    expect(covers('org-one/4', undefined, at(0))).toBe(false)
  })

  it('covers nothing with no snapshot, an empty one, or one with no sync time', () => {
    expect(covers('org-one/4', 'org-one/4', null)).toBe(false)
    expect(covers('org-one/4', 'org-one/4', at(0, []))).toBe(false)
    expect(covers('org-one/4', 'org-one/4', {at: 0, cards: [{}]})).toBe(false)
  })
})
