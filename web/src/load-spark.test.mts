// tangentswarm #854: the load sparkline of the header.
import {describe, expect, it} from 'vitest'
import {loadTitle, SPARK_H, SPARK_W, SPARK_WINDOW_S, sparkSamples, sparkSvg} from './load-spark.ts'
import type {LoadSample} from './load-spark.ts'

const NOW = 1_800_000_000
const draw = (samples: LoadSample[], hold: number | null) => {
  const el = document.createElement('div')
  el.innerHTML = sparkSvg(samples, NOW, hold)
  return el
}
const points = (el: Element) => [...el.querySelector('.ls-line')!.getAttribute('d')!.matchAll(/([ML])([\d.-]+) ([\d.-]+)/g)]
  .map((m) => ({op: m[1], x: Number(m[2]), y: Number(m[3])}))

describe('sparkSamples', () => {
  it('keeps the past hour in time order and drops bad entries', () => {
    const old = NOW - SPARK_WINDOW_S - 1
    expect(sparkSamples([[NOW - 60, 2], [NOW - 120, 1], [old, 5], [NOW + 9, 5], ['a', 1], [NOW, null], [NOW - 5, -1], null], NOW))
      .toEqual([[NOW - 120, 1], [NOW - 60, 2]])
    for (const none of [undefined, null, 'x', {}]) expect(sparkSamples(none, NOW)).toEqual([])
  })
})

describe('sparkSvg', () => {
  it('draws the hour from left to right, higher load higher up, inside the box', () => {
    const p = points(draw([[NOW - SPARK_WINDOW_S, 0], [NOW - SPARK_WINDOW_S + 60, 4], [NOW - SPARK_WINDOW_S + 120, 20]], 6))
    expect(p.map((q) => q.op).join('')).toBe('MLL')
    expect(p[0].x).toBeLessThan(p[1].x)
    expect(p[0].y).toBeGreaterThan(p[1].y)
    expect(p[1].y).toBeGreaterThan(p[2].y)
    for (const q of p) {
      expect(q.x).toBeGreaterThanOrEqual(0); expect(q.x).toBeLessThanOrEqual(SPARK_W)
      expect(q.y).toBeGreaterThanOrEqual(0); expect(q.y).toBeLessThanOrEqual(SPARK_H)
    }
  })

  it('puts the hold line between the samples under it and over it, also when all are low', () => {
    const el = draw([[NOW - 120, 1], [NOW - 60, 9]], 6)
    const y = Number(el.querySelector('.ls-hold')!.getAttribute('y1'))
    const [low, high] = points(el)
    expect(low.y).toBeGreaterThan(y)
    expect(high.y).toBeLessThan(y)
    const calm = Number(draw([[NOW - 120, 0.1], [NOW - 60, 0.1]], 6).querySelector('.ls-hold')!.getAttribute('y1'))
    expect(calm).toBeGreaterThanOrEqual(0)
    expect(calm).toBeLessThan(SPARK_H / 2)
  })

  it('has no hold line when the limit is not known, and draws a load of zero', () => {
    const el = draw([[NOW - 120, 0], [NOW - 60, 0]], null)
    expect(el.querySelector('.ls-hold')).toBeNull()
    expect(el.innerHTML).not.toContain('NaN')
    expect(points(el)).toHaveLength(2)
  })

  it('leaves a hole where the server was down', () => {
    const p = points(draw([[NOW - 1800, 1], [NOW - 1740, 1], [NOW - 120, 2], [NOW - 60, 2]], 6))
    expect(p.map((q) => q.op).join('')).toBe('MLML')
  })

  it('draws nothing with fewer than two samples', () => {
    expect(sparkSvg([], NOW, 6)).toBe('')
    expect(sparkSvg([[NOW, 1]], NOW, 6)).toBe('')
  })
})

describe('loadTitle', () => {
  it('says the range of the hour and the limit, each only when known', () => {
    expect(loadTitle([[NOW - 60, 0.5], [NOW, 7]], 6, 4))
      .toBe('1-minute load average · past hour 0.50 to 7.00 · worker starts hold at 6.0 (4 CPUs)')
    expect(loadTitle([], null)).toBe('1-minute load average')
  })
})
