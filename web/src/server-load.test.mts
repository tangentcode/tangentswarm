// <server-load> (tangentswarm #854, #962): one load number and its sparkline, in the left part of the
// header. It keeps only the newest answer.
import {afterEach, describe, expect, it} from 'vitest'
import './server-load.ts'

const mount = () => {
  const el = document.createElement('server-load') as any
  document.body.append(el)
  return el
}
afterEach(() => { document.body.innerHTML = '' })

describe('server-load', () => {
  it('shows one load number and ignores an answer older than the one shown', () => {
    const el = mount()
    el.update({ok: true, now: 2000, load: [1, 2, 3]})
    expect(el.textContent).toBe('load 1.00')   // #854: not the 5 and 15 minute averages
    el.update({ok: true, now: 1000, load: [9, 9, 9]})   // late HTTP answer
    expect(el.textContent).toBe('load 1.00')
    el.update({ok: true, now: 3000, load: [4, 5, 6]})
    expect(el.textContent).toBe('load 4.00')
  })

  it('draws the past hour next to the number, up to the number shown (#854)', () => {
    const el = mount()
    el.update({ok: true, now: 10000, tz: 'UTC', load: [3, 2, 1], load_hold: 6, cpus: 4, load_history: [[9900, 1], [9960, 2]]})
    const number = el.querySelector('b')!
    expect(number.textContent).toBe('3.00')
    expect(el.firstElementChild!.matches('svg.load-spark')).toBe(true)
    expect(el.querySelector('.ls-line')!.getAttribute('d')!.match(/[ML]/g)).toHaveLength(3)
    expect(el.querySelector('.ls-hold')).not.toBeNull()
    expect(el.title).toContain('past hour 1.00 to 3.00 · worker starts hold at 6.0 (4 CPUs)')
  })

  it('marks the number at or over the limit, and clears the mark', () => {
    const el = mount()
    const at = (now: number, load: number, hold?: number) => {
      el.update({ok: true, now, load: [load], load_hold: hold})
      return el.classList.contains('over')
    }
    expect(at(1, 5.99, 6)).toBe(false)
    expect(at(2, 6, 6)).toBe(true)
    expect(at(3, 1, 6)).toBe(false)
    expect(at(4, 99)).toBe(false)   // no limit in the answer
  })

  it('an older server with no samples shows the number only', () => {
    const el = mount()
    el.update({ok: true, now: 10000, tz: 'UTC', load: [3, 2, 1]})
    expect(el.querySelector('svg')).toBeNull()
    el.update({ok: true, now: 10001, tz: 'UTC'})
    expect(el.textContent).not.toContain('load')
  })
})
