// <server-clock>: shows the server time and load, and keeps only the newest answer.
import {describe, expect, it} from 'vitest'
import './server-clock.ts'

describe('server-clock', () => {
  it('shows the load averages and ignores an answer older than the one shown', () => {
    const el = document.createElement('server-clock') as any
    document.body.append(el)
    el.update({ok: true, now: 2000, tz: 'UTC', load: [1, 2, 3]})
    expect(el.textContent).toContain('load 1.00 2.00 3.00')
    el.update({ok: true, now: 1000, tz: 'UTC', load: [9, 9, 9]})   // late HTTP answer
    expect(el.textContent).toContain('load 1.00 2.00 3.00')
    el.update({ok: true, now: 3000, tz: 'UTC', load: [4, 5, 6]})
    expect(el.textContent).toContain('load 4.00 5.00 6.00')
    el.link = 'live'
    expect(el.getAttribute('link')).toBe('live')
    el.remove()
  })
})
