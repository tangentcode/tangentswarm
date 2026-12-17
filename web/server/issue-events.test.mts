// @vitest-environment node
// tangentswarm #664: the refs of /status/api/issue-events go to issue_events.py as arguments.
import {describe, expect, it} from 'vitest'
import {MAX_REFS, parseRefs} from './issue-events.mts'

describe('parseRefs', () => {
  it('splits, trims, lowercases and dedupes the refs', () => {
    expect(parseRefs('tangentcode/TangentSwarm#664, tangentcode/tangentswarm#668,tangentcode/tangentswarm#664'))
      .toEqual(['tangentcode/tangentswarm#664', 'tangentcode/tangentswarm#668'])
  })

  it('refuses a ref with no repo, a bad number or other text', () => {
    for (const q of ['#664', 'tangentswarm#664', 'a/b#x', 'a/b#', 'a/b#1 --x', '-x/b#1;rm', 'a/b/c#1', 'a/b#1234567890', '', null, undefined, ',,']) {
      expect(parseRefs(q), String(q)).toBeNull()
    }
  })

  it('refuses more than MAX_REFS refs', () => {
    const refs = (n: number) => Array.from({length: n}, (_, i) => `a/b#${i + 1}`).join(',')
    expect(parseRefs(refs(MAX_REFS))).toHaveLength(MAX_REFS)
    expect(parseRefs(refs(MAX_REFS + 1))).toBeNull()
  })

  it('takes board item ids and keeps their case (a node id is case sensitive)', () => {
    expect(parseRefs('a/B#1,item:PVTI_lADOCSzm,item:PVTI_lADOCSzm')).toEqual(['a/b#1', 'item:PVTI_lADOCSzm'])
    for (const q of ['item:', 'item:a b', 'item:x;rm', 'items:x', `item:${'x'.repeat(101)}`]) expect(parseRefs(q), q).toBeNull()
  })
})
