// The start-capacity line of the Windows tab header (#553).
import {describe, expect, it} from 'vitest'
import {capacityLine} from './capacity.ts'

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
