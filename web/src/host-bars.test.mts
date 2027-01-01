// <host-bars> (tangentswarm #1044): the RAM and disk bars of the header, their colors, and the
// details with the sparkline.
import {afterEach, describe, expect, it, vi} from 'vitest'
import {diskReading, hostLevel, hostSamples, HOST_WINDOW_S, LEVELS, ramReading} from './host-bars.ts'

const NOW = 1_800_000_000
const GB = 1024 ** 3
const host = (ramPct = 50, diskPct = 61) => ({
  ram: {total: 8 * GB, available: 8 * GB * (1 - ramPct / 100), swap_total: 4.5 * GB, swap_free: 2.2 * GB},
  disk: {path: '/home', used: diskPct * GB, free: (100 - diskPct) * GB}})
const answer = (over = {}) => ({ok: true, now: NOW, host: host(), host_history: [[NOW - 120, 40, 60], [NOW - 60, 45, 60.5]], ...over})

const mount = () => {
  const el = document.createElement('host-bars') as any
  document.body.append(el)
  return el
}
const bar = (el: Element, key: string) => el.querySelector(`.hb[data-key="${key}"]`) as HTMLElement
const btn = (el: Element, key: string) => bar(el, key).querySelector('.hb-btn') as HTMLButtonElement
const open = (el: Element) => [...el.querySelectorAll('.hb')].filter((b) => !(b.querySelector('.hb-pop') as HTMLElement).hidden)
  .map((b) => (b as HTMLElement).dataset.key)
const fire = (el: Element, type: string) => el.dispatchEvent(new Event(type, {bubbles: type.startsWith('focus')}))
afterEach(() => { document.body.innerHTML = ''; vi.restoreAllMocks() })

describe('hostLevel', () => {
  it('goes from green to gold to orange to red at the thresholds', () => {
    const {gold, orange, red} = LEVELS
    expect([0, gold - 0.1].map(hostLevel)).toEqual(['green', 'green'])
    expect([gold, orange - 0.1].map(hostLevel)).toEqual(['gold', 'gold'])
    expect([orange, red].map(hostLevel)).toEqual(['orange', 'orange'])
    expect([red + 0.1, 100].map(hostLevel)).toEqual(['red', 'red'])
  })
})

describe('the readings', () => {
  it('say the exact numbers, with the swap', () => {
    expect(ramReading({total: 7.8 * GB, available: 2.7 * GB, swap_total: 4.5 * GB, swap_free: 2.2 * GB})!.text)
      .toBe('RAM 5.1 / 7.8 GB used, 2.7 GB free (swap 2.3 / 4.5 GB)')
    expect(ramReading({total: GB, available: GB, swap_total: 0, swap_free: 0})!.text).toContain('(no swap)')
    expect(diskReading({path: '/home', used: 61 * GB, free: 39 * GB})!.text).toBe('Disk 61% of /home used, 39 GB free')
  })

  it('are null when the server does not know', () => {
    expect(ramReading(null)).toBeNull()
    expect(diskReading(undefined)).toBeNull()
    expect(diskReading({path: '/home', used: 0, free: 0})).toBeNull()
  })
})

describe('hostSamples', () => {
  it('takes one value of each row of the six hours, and leaves out the rows without it', () => {
    const rows = [[NOW - HOST_WINDOW_S - 1, 1, 1], [NOW - 120, 40, null], null, [NOW - 60, 45, 60]]
    expect(hostSamples(rows, 1, NOW)).toEqual([[NOW - 120, 40], [NOW - 60, 45]])
    expect(hostSamples(rows, 2, NOW)).toEqual([[NOW - 60, 60]])
    expect(hostSamples(undefined, 1, NOW)).toEqual([])
  })
})

describe('host-bars', () => {
  it('fills each bar to its share, in the color of its level', () => {
    const el = mount()
    el.update(answer({host: host(50, 95)}))
    expect(el.hidden).toBe(false)
    expect([bar(el, 'ram').dataset.level, bar(el, 'disk').dataset.level]).toEqual(['green', 'red'])
    const height = (k: string) => (bar(el, k).querySelector('.hb-fill') as HTMLElement).style.height
    expect([height('ram'), height('disk')]).toEqual(['50.0%', '95.0%'])
    expect(btn(el, 'ram').getAttribute('aria-label')).toBe('RAM 4.0 / 8.0 GB used, 4.0 GB free (swap 2.3 / 4.5 GB)')
  })

  it('draws the past hours in the details, up to the number shown', () => {
    const el = mount()
    el.update(answer())
    const d = bar(el, 'ram').querySelector('.ls-line')!.getAttribute('d')!
    expect(d.match(/[ML]/g)).toHaveLength(3)
    expect(bar(el, 'ram').querySelector('.hb-axis')!.textContent).toContain('40% to 50%')
    expect(bar(el, 'disk').querySelector('.hb-axis')!.textContent).toContain('60% to 61%')
  })

  it('keeps the scale at 0 to 100%, so a higher share is higher in both sparklines', () => {
    const el = mount()
    el.update(answer({host: host(50, 50), host_history: [[NOW - 60, 50, 50]]}))
    const line = (k: string) => bar(el, k).querySelector('.ls-line')!.getAttribute('d')
    expect(line('ram')).toBe(line('disk'))
    const y = Number(line('ram')!.split(' ').pop())
    expect(y).toBe(Number(bar(el, 'ram').querySelector('svg')!.getAttribute('height')) / 2)
  })

  it('opens on hover and closes when the pointer leaves', () => {
    const el = mount()
    el.update(answer())
    expect(open(el)).toEqual([])
    fire(bar(el, 'ram'), 'mouseenter')
    expect(open(el)).toEqual(['ram'])
    fire(bar(el, 'ram'), 'mouseleave')
    expect(open(el)).toEqual([])
  })

  it('a tap opens and stays open, a tap on the other bar changes to it, a second tap closes', () => {
    const el = mount()
    el.update(answer())
    // a phone sends the mouse events and the focus before the click
    const tap = (k: string) => { fire(bar(el, k), 'mouseenter'); fire(btn(el, k), 'focusin'); btn(el, k).click() }
    tap('ram')
    expect(open(el)).toEqual(['ram'])
    fire(bar(el, 'ram'), 'mouseleave')
    expect(open(el)).toEqual(['ram'])
    tap('disk')
    expect(open(el)).toEqual(['disk'])
    expect(btn(el, 'disk').getAttribute('aria-expanded')).toBe('true')
    tap('disk')
    expect(open(el)).toEqual([])
  })

  it('closes on a click outside and on Escape', () => {
    const el = mount()
    el.update(answer())
    btn(el, 'ram').click()
    document.body.click()
    expect(el.isOpen).toBe(false)
    btn(el, 'ram').click()
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))
    expect(el.isOpen).toBe(false)
  })

  it('a push keeps the open details and the same button, and an older answer changes nothing', () => {
    const el = mount()
    el.update(answer())
    const b = btn(el, 'ram')
    b.click()
    el.update(answer({now: NOW + 5, host: host(80)}))
    expect(btn(el, 'ram')).toBe(b)
    expect(open(el)).toEqual(['ram'])
    expect(bar(el, 'ram').dataset.level).toBe('orange')
    el.update(answer({now: NOW, host: host(10)}))   // late HTTP answer
    expect(bar(el, 'ram').dataset.level).toBe('orange')
  })

  it('keeps the details inside the screen at the right edge and at the left edge', () => {
    const el = mount()
    el.update(answer())
    const width = window.visualViewport?.width ?? window.innerWidth
    const pop = bar(el, 'ram').querySelector('.hb-pop') as HTMLElement
    Object.defineProperty(pop, 'offsetWidth', {value: 300})
    const at = (left: number) => {
      vi.spyOn(bar(el, 'ram'), 'getBoundingClientRect').mockReturnValue({left} as DOMRect)
      el.update(answer())
      return left + parseFloat(pop.style.left)
    }
    btn(el, 'ram').click()
    expect(at(width - 20) + 300).toBeLessThan(width)
    expect(at(-5)).toBeGreaterThan(0)
    expect(at(50)).toBe(50)
  })

  it('shows an unknown number as unknown, and nothing for an older server', () => {
    const el = mount()
    expect(el.hidden).toBe(true)
    el.update(answer({host: {ram: null, disk: host().disk}, host_history: []}))
    expect(bar(el, 'ram').dataset.level).toBe('unknown')
    expect(bar(el, 'ram').querySelector('.hb-text')!.textContent).toBe('RAM: not known')
    expect(bar(el, 'disk').querySelector('.hb-spark')!.textContent).toBe('no history yet')
    btn(el, 'disk').click()
    el.update({ok: true, now: NOW + 5})
    expect(el.hidden).toBe(true)
    expect(el.isOpen).toBe(false)
  })
})
