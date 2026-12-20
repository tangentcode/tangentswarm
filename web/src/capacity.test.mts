// The start-capacity line of the Windows tab header (#553).
import {describe, expect, it} from 'vitest'
import {agentsLine, capacityLine} from './capacity.ts'

describe('capacityLine', () => {
  it('says how many starts are free', () => {
    expect(capacityLine({free: 3, why: ''})).toEqual({text: 'capacity: 3 starts free', cls: 'cap-ok'})
    expect(capacityLine({free: 1, why: ''})).toEqual({text: 'capacity: 1 start free', cls: 'cap-ok'})
  })

  it('says why no start is free', () => {
    expect(capacityLine({free: 0, why: '10 Claudes run (cap 10)'}))
      .toEqual({text: 'capacity: none: 10 Claudes run (cap 10)', cls: 'cap-no'})
    expect(capacityLine({free: 0})).toEqual({text: 'capacity: none', cls: 'cap-no'})
  })

  it('says unknown when the host state could not be read, and shows nothing with no data', () => {
    expect(capacityLine({free: null, why: 'RuntimeError: no slice'}))
      .toEqual({text: 'capacity: unknown: RuntimeError: no slice', cls: 'cap-unknown'})
    expect(capacityLine(undefined)).toEqual({text: '', cls: ''})
    expect(capacityLine(null)).toEqual({text: '', cls: ''})
  })
})

// tangentswarm #663, #767: the Table view status line.
describe('agentsLine', () => {
  it('says how many of the capped workers are active as N/M', () => {
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 10})).toBe('3/10 active')
    expect(agentsLine({free: 10, why: '', claudes: 0, max_claudes: 10})).toBe('0/10 active')
    expect(agentsLine({free: 0, why: 'x', claudes: 1, max_claudes: 1})).toBe('1/1 active')
    expect(agentsLine({free: 0, why: 'x', claudes: 10, max_claudes: 10})).toBe('10/10 active')
  })

  it('does not show the working count (#767)', () => {
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: 1})).toBe('3/5 active')
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: null})).toBe('3/5 active')
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: 4})).toBe('3/5 active')
  })

  it('shows nothing when a count is not known', () => {
    expect(agentsLine({free: 3, why: ''})).toBe('')   // an older server
    expect(agentsLine({free: null, why: 'e', claudes: null, max_claudes: null})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: null, max_claudes: 5})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: 1.5 as any, max_claudes: 5})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: -1, max_claudes: 5})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: 2, max_claudes: -1})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: 2, max_claudes: '5' as any})).toBe('')
    expect(agentsLine(undefined)).toBe('')
    expect(agentsLine(null)).toBe('')
  })
})
