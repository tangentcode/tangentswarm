// <server-clock>: shows the server time, one load number and its sparkline, and keeps only the
// newest answer.
import {afterEach, describe, expect, it} from 'vitest'
import './server-clock.ts'

const mount = () => {
  const el = document.createElement('server-clock') as any
  document.body.append(el)
  return el
}
afterEach(() => { document.body.innerHTML = '' })

describe('server-clock', () => {
  it('shows one load number and ignores an answer older than the one shown', () => {
    const el = mount()
    el.update({ok: true, now: 2000, tz: 'UTC', load: [1, 2, 3]})
    expect(el.textContent).toMatch(/ · load 1\.00$/)   // #854: not the 5 and 15 minute averages
    el.update({ok: true, now: 1000, tz: 'UTC', load: [9, 9, 9]})   // late HTTP answer
    expect(el.textContent).toMatch(/ · load 1\.00$/)
    el.update({ok: true, now: 3000, tz: 'UTC', load: [4, 5, 6]})
    expect(el.textContent).toMatch(/ · load 4\.00$/)
    el.link = 'live'
    expect(el.getAttribute('link')).toBe('live')
  })

  it('draws the past hour right after the number, up to the number shown (#854)', () => {
    const el = mount()
    el.update({ok: true, now: 10000, tz: 'UTC', load: [3, 2, 1], load_hold: 6, cpus: 4, load_history: [[9900, 1], [9960, 2]]})
    const number = el.querySelector('.load b')!
    expect(number.textContent).toBe('3.00')
    expect(number.nextElementSibling!.matches('svg.load-spark')).toBe(true)
    expect(el.querySelector('.ls-line')!.getAttribute('d')!.match(/[ML]/g)).toHaveLength(3)
    expect(el.querySelector('.ls-hold')).not.toBeNull()
    expect(el.title).toContain('past hour 1.00 to 3.00 · worker starts hold at 6.0 (4 CPUs)')
    el.link = 'polling'   // the link state does not drop the load from the tooltip
    expect(el.title).toContain('worker starts hold at 6.0')
    expect(el.title).toContain('polling')
  })

  it('marks the number at or over the limit, and clears the mark', () => {
    const el = mount()
    const at = (now: number, load: number, hold?: number) => {
      el.update({ok: true, now, load: [load], load_hold: hold})
      return el.querySelector('.load')!.classList.contains('over')
    }
    expect(at(1, 5.99, 6)).toBe(false)
    expect(at(2, 6, 6)).toBe(true)
    expect(at(3, 1, 6)).toBe(false)
    expect(at(4, 99)).toBe(false)   // no limit in the answer
  })

  it('the clock timer keeps the drawn sparkline', () => {
    const el = mount()
    el.update({ok: true, now: 10000, tz: 'UTC', load: [3], load_history: [[9900, 1], [9960, 2]]})
    const svg = el.querySelector('svg')
    el.draw()
    expect(el.querySelector('svg')).toBe(svg)
  })

  it('an older server with no samples shows the number only', () => {
    const el = mount()
    el.update({ok: true, now: 10000, tz: 'UTC', load: [3, 2, 1]})
    expect(el.querySelector('svg')).toBeNull()
    el.update({ok: true, now: 10001, tz: 'UTC'})
    expect(el.textContent).not.toContain('load')
  })
})
