// <swarm-events> (#508): the port of the swarm-events terminal view to a web component.
import {afterEach, describe, expect, it, vi} from 'vitest'
import {
  type EventRow, eventRowHtml, footerText, gray256, GRAY_END, GRAY_START, shade, visibleEvents,
} from './swarm-events.ts'

function ev(over: Partial<EventRow>): EventRow {
  return {key: 'd:1', t: 0, at: '', time: '12:00:00', status: 'handled', event: 'pull_request/closed', where: '#1',
    actor: 'x', outcome: 'moved #1 to Done', sig_bad: false, error: '', ...over}
}

function make(link?: any) {
  const el = document.createElement('swarm-events') as any
  if (link) el.link = link
  document.body.append(el)
  return el
}

const rows = (el: any, sel = 'tr.ev') => [...el.shadowRoot.querySelectorAll(sel)] as HTMLElement[]

afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('pure parts', () => {
  it('shades like the terminal: bright for 2 minutes, then one gray step darker per minute', () => {
    expect(shade(0)).toBeNull()
    expect(shade(119)).toBeNull()
    expect(shade(120)).toBe(GRAY_START)
    expect(shade(180)).toBe(GRAY_START - 1)
    expect(shade(99999)).toBe(GRAY_END)
    expect(gray256(232)).toBe('rgb(8, 8, 8)')
    expect(gray256(255)).toBe('rgb(238, 238, 238)')
  })

  it('hides the skipped events unless the toggle is on, and counts them in the footer', () => {
    const ans = {ok: true, n_events: 1, n_skipped: 1, limit: 200,
      events: [ev({key: 'a'}), ev({key: 'b', status: 'skipped'})]}
    expect(visibleEvents(ans, false).map((e) => e.key)).toEqual(['a'])
    expect(visibleEvents(ans, true).map((e) => e.key)).toEqual(['a', 'b'])
    expect(footerText(ans, false)).toBe('1 events, 1 skipped hidden')
    expect(footerText(ans, true)).toBe('2 events, 1 skipped shown')
    expect(footerText({...ans, n_events: 900}, false)).toContain('the newest 200')
  })

  it('escapes the event text and marks failures', () => {
    const html = eventRowHtml(ev({outcome: '<img src=x onerror=alert(1)>', status: 'failed', error: 'boom'}))
    expect(html).not.toContain('<img')
    expect(html).toContain('class="ev failed"')
    expect(html).toContain('ERROR: boom')
    expect(eventRowHtml(ev({sig_bad: true}))).toContain('SIGNATURE FAILED')
  })
})

describe('<swarm-events>', () => {
  it('subscribes the shown screen over a live link, switches with the keys, and unsubscribes on removal', () => {
    const sent: any[] = []
    const el = make({live: true, send: (o: any) => sent.push(o)})
    expect(sent).toContainEqual({type: 'events', on: true})
    expect(sent).toContainEqual({type: 'agents', on: false})
    sent.length = 0
    el.dispatchEvent(new KeyboardEvent('keydown', {key: 'a'}))
    expect(el.currentScreen).toBe('agents')
    expect(sent).toEqual([{type: 'events', on: false}, {type: 'agents', on: true}])
    sent.length = 0
    el.dispatchEvent(new KeyboardEvent('keydown', {key: 'a'}))   // the same screen again: nothing sent
    expect(sent).toEqual([])
    el.remove()
    expect(sent).toEqual([{type: 'agents', on: false}])
  })

  it('subscribes again when the page has a new socket', () => {
    const sent: any[] = []
    const link = {live: true, send: (o: any) => sent.push(o)}
    const el = make(link)
    sent.length = 0
    el.resubscribe()
    expect(sent).toContainEqual({type: 'events', on: true})
  })

  it('shows the events, toggles the skipped ones with s, and keeps the newest answer only', () => {
    const el = make({live: true, send: () => {}})
    const now = Date.now() / 1000
    el.update('events', {ok: true, generated_at: 20, n_events: 2, n_skipped: 1, limit: 200, events: [
      ev({key: 'old', t: now - 600}), ev({key: 'skip', status: 'skipped', t: now}), ev({key: 'new', t: now - 5})]})
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['old', 'new'])
    expect(rows(el)[0].classList.contains('fresh')).toBe(false)
    expect(rows(el)[0].style.color).toBe(gray256(shade(600)!))
    expect(rows(el)[1].classList.contains('fresh')).toBe(true)
    el.dispatchEvent(new KeyboardEvent('keydown', {key: 's'}))
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['old', 'skip', 'new'])
    expect(el.shadowRoot.querySelector('#foot').textContent).toContain('1 skipped shown')
    el.update('events', {ok: true, generated_at: 10, events: [ev({key: 'stale'})]})   // a late HTTP answer
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['old', 'skip', 'new'])
    el.update('events', {ok: false, generated_at: 30, error: 'events DB: locked'})
    expect(el.shadowRoot.querySelector('#error').textContent).toContain('locked')
  })

  it('shows the agents screen and asks the page to open a pane on a click', () => {
    const el = make({live: true, send: () => {}})
    el.setScreen('agents')
    el.update('agents', {ok: true, generated_at: 1, header: ['load 1.00', 'capacity: none: busy'], capacity_free: 0,
      summary: '1 panes', agents: [{pane: '%7', index: 3, window: 'mn-7', claude: 9, state: 'blocked',
        state_text: 'BLOCKED', screen: '1m', mem: '10M', cpu: 5, pr: 7, card: 'Staging', procs: 'on exit_menu', tests: false}]})
    const tr = rows(el, 'tr.ag')
    expect(tr).toHaveLength(1)
    expect(tr[0].classList.contains('blocked')).toBe(true)
    expect(el.shadowRoot.querySelector('.cap-no').textContent).toBe('capacity: none: busy')
    let opened: any = null
    document.body.addEventListener('open-pane', (e: any) => { opened = e.detail })
    tr[0].querySelector('td')!.dispatchEvent(new MouseEvent('click', {bubbles: true, composed: true}))
    expect(opened).toEqual({pane: '%7', label: 'mn-7'})
  })

  it('polls the shown screen over HTTP while the link is down, and stops when it is live', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn(async () => ({json: async () => ({ok: true, generated_at: 1, events: [ev({key: 'p'})]})}))
    vi.stubGlobal('fetch', fetchMock)
    const link = {live: false, send: vi.fn()}
    const el = make(link)
    expect(fetchMock).toHaveBeenCalledWith('/status/api/events', {cache: 'no-store'})
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    link.live = true
    el.live = true
    expect(link.send).toHaveBeenCalledWith({type: 'events', on: true})
    await vi.advanceTimersByTimeAsync(15000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    vi.unstubAllGlobals()
  })
})
