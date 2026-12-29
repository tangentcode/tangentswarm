// <server-clock>: shows the server time and keeps only the newest answer. The load is in
// server-load.test.mts (#962).
import {afterEach, describe, expect, it} from 'vitest'
import './server-clock.ts'

const mount = () => {
  const el = document.createElement('server-clock') as any
  document.body.append(el)
  return el
}
afterEach(() => { document.body.innerHTML = '' })

describe('server-clock', () => {
  it('shows the time only, and ignores an answer older than the one shown', () => {
    const el = mount()
    el.update({ok: true, now: 2000, display_timezone: 'UTC', load: [1, 2, 3]})
    expect(el.textContent).toMatch(/^00:33:2\d UTC$/)
    el.update({ok: true, now: 1000, display_timezone: 'UTC', load: [9, 9, 9]})   // late HTTP answer
    expect(el.textContent).toMatch(/^00:33:2\d UTC$/)
    el.update({ok: true, now: 3000, display_timezone: 'UTC', load: [4, 5, 6]})
    expect(el.textContent).toMatch(/^00:50:0\d UTC$/)
    el.link = 'live'
    expect(el.getAttribute('link')).toBe('live')
  })
})
