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

// tangentswarm #663, #745: the Table view status line.
describe('agentsLine', () => {
  it('says how many of the capped workers are open and how many of them work', () => {
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: 1})).toBe('3 of 5 workers open (1 working)')
    expect(agentsLine({free: 0, why: 'x', claudes: 0, max_claudes: 1, working: 0})).toBe('0 of 1 worker open (0 working)')
    expect(agentsLine({free: 0, why: 'x', claudes: 10, max_claudes: 10, working: 2})).toBe('10 of 10 workers open (2 working)')
  })

  it('leaves out the working count when it is not known or more than the open count', () => {
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5})).toBe('3 of 5 workers open')   // an older server
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: null})).toBe('3 of 5 workers open')
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: 4})).toBe('3 of 5 workers open')
    expect(agentsLine({free: 2, why: '', claudes: 3, max_claudes: 5, working: 0.5 as any})).toBe('3 of 5 workers open')
  })

  it('shows nothing when a count is not known', () => {
    expect(agentsLine({free: 3, why: ''})).toBe('')   // an older server
    expect(agentsLine({free: null, why: 'e', claudes: null, max_claudes: null})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: null, max_claudes: 5})).toBe('')
    expect(agentsLine({free: 0, why: '', claudes: 1.5 as any, max_claudes: 5})).toBe('')
    expect(agentsLine(undefined)).toBe('')
    expect(agentsLine(null)).toBe('')
  })
})
