// <swarm-events> (#508): the port of the swarm-events terminal view to a web component.
import {afterEach, describe, expect, it, vi} from 'vitest'
import {
  atBottom, AUTOSCROLL_KEY, BOTTOM_SLACK_PX, type EventRow, eventRowHtml, footerText, gray256, GRAY_END, GRAY_START,
  groupRowHtml, listItems, readAutoScroll, safeUrl, shade, writeAutoScroll,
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

// The list box with a fake layout (happy-dom has none): `content` px of rows in a `view` px box.
function layout(el: any, content: number, view: number) {
  const body = el.shadowRoot.querySelector('#body') as HTMLElement
  const size = {content, view}
  let top = 0
  Object.defineProperty(body, 'scrollHeight', {configurable: true, get: () => size.content})
  Object.defineProperty(body, 'clientHeight', {configurable: true, get: () => size.view})
  Object.defineProperty(body, 'scrollTop', {configurable: true, get: () => top,
    set: (v: number) => { top = Math.max(0, Math.min(v, size.content - size.view)) }})
  const scrollTo = (v: number) => { body.scrollTop = v; body.dispatchEvent(new Event('scroll')) }   // the user's scroll
  const end = () => size.content - size.view
  return {body, size, scrollTo, end}
}

const autoBox = (el: any) => el.shadowRoot.querySelector('#autoscroll') as HTMLInputElement
const click = (box: HTMLInputElement, on: boolean) => { box.checked = on; box.dispatchEvent(new Event('change')) }
let gen = 100
const push = (el: any, keys: string[]) => el.update('events', {ok: true, generated_at: gen += 1,
  events: keys.map((key) => ev({key}))})

afterEach(() => {
  document.body.innerHTML = ''
  localStorage.clear()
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

  // tangentswarm #584: every event is in the list; only runs of bot noise are collapsed
  const keysOf = (ans: any, expand: boolean) => listItems(ans, expand).map(
    (it) => ('group' in it ? it.group.map((e) => e.key) : it.row.key))

  it('lists an event with no action by default, and collapses only runs of bot noise', () => {
    const ans = {ok: true, n_events: 2, n_noise: 3, limit: 200, events: [
      ev({key: 'a'}), ev({key: 'c', status: 'skipped'}),              // a comment with no action: shown
      ev({key: 'n1', status: 'skipped', noise: true, event: 'workflow_run/completed'}),
      ev({key: 'n2', status: 'skipped', noise: true, event: 'check_suite/completed'}),
      ev({key: 'b'}),
      ev({key: 'n3', status: 'skipped', noise: true})]}                // one alone: its own row
    expect(keysOf(ans, false)).toEqual(['a', 'c', ['n1', 'n2'], 'b', 'n3'])
    expect(keysOf(ans, true)).toEqual(['a', 'c', 'n1', 'n2', 'b', 'n3'])   // nothing is dropped
    expect(footerText(ans, false)).toBe('5 events, 3 of them bot noise (collapsed)')
    expect(footerText(ans, true)).toBe('5 events, 3 of them bot noise (shown)')
    expect(footerText({...ans, n_events: 900}, false)).toContain('the newest 200')
  })

  it('names the count and the events of a collapsed run', () => {
    const html = groupRowHtml([
      ev({key: 'n1', noise: true, event: 'workflow_run/completed', time: '12:00:01'}),
      ev({key: 'n2', noise: true, event: 'workflow_run/requested', time: '12:00:02'}),
      ev({key: 'n3', noise: true, event: 'issue_comment/created', outcome: 'redelivery', time: '12:00:03'})])
    expect(html).toContain('3 bot noise events: 2 workflow_run, 1 redelivery')
    expect(html).toContain('class="ev noise group"')
    expect(html).toContain('>12:00:03<')
    expect(html).toContain('no action')
  })

  it('shows what happened with its link and excerpt, then what the swarm did', () => {
    const html = eventRowHtml(ev({kind: 'github', status: 'skipped', what: 'tangentstorm commented on tangentswarm #583',
      text: 'please <b>look</b>', url: 'https://github.com/tangentcode/tangentswarm/issues/583#issuecomment-1',
      response: 'no action'}))
    expect(html).toContain('<a href="https://github.com/tangentcode/tangentswarm/issues/583#issuecomment-1" target="_blank"')
    expect(html).toContain('>tangentstorm commented on tangentswarm #583</a>: <span class="txt">please &lt;b&gt;look&lt;/b&gt;</span>')
    expect(html).toContain('<td class="out" title="no action">no action</td>')
    expect(html).toContain('class="ev"')            // no action is not dim: it is an event on the work
    const act = eventRowHtml(ev({kind: 'swarm', status: '', what: 'webhook board move tangentswarm#7', actor: 'mn-7',
      url: '', response: 'moved #7 to Done'}))
    expect(act).toContain('webhook board move tangentswarm#7 <span class="by">mn-7</span>')
    expect(act).toContain('>moved #7 to Done</td>')
    expect(act).not.toContain('<a ')
  })

  it('links only to GitHub over https', () => {
    expect(safeUrl('https://github.com/o/r/pull/1')).toBe('https://github.com/o/r/pull/1')
    for (const bad of ['javascript:alert(1)', 'http://github.com/o/r', 'https://github.com.evil.example/x',
      'https://evil.example/', 'https://github.com/o/r" onclick="x', undefined, 7]) expect(safeUrl(bad)).toBe('')
    const html = eventRowHtml(ev({kind: 'github', what: 'x opened issue r #1', url: 'javascript:alert(1)', response: ''}))
    expect(html).not.toContain('<a ')
    expect(html).not.toContain('javascript:')
  })

  it('draws an answer of an older server from its columns', () => {
    const html = eventRowHtml(ev({}))
    expect(html).toContain('>pull_request/closed #1 x</td>')
    expect(html).toContain('>handled: moved #1 to Done</td>')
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
  it('subscribes the events over a live link, and unsubscribes on removal', () => {
    const sent: any[] = []
    const el = make({live: true, send: (o: any) => sent.push(o)})
    expect(sent.at(-1)).toEqual({type: 'events', on: true})
    expect(sent.every((m) => m.type === 'events')).toBe(true)
    sent.length = 0
    el.remove()
    expect(sent).toEqual([{type: 'events', on: false}])
  })

  it('has no Agents view: no tab, no a key, no agents subscription, no agents data (#553)', () => {
    const sent: any[] = []
    const el = make({live: true, send: (o: any) => sent.push(o)})
    el.update('events', {ok: true, generated_at: 1, events: [ev({key: 'only'})]})
    sent.length = 0
    expect(el.shadowRoot.querySelector('[data-screen]')).toBeNull()
    expect(el.shadowRoot.querySelector('.bar').textContent).not.toMatch(/agents/i)
    expect(el.shadowRoot.querySelector('#foot').textContent).not.toMatch(/agents/i)
    const key = new KeyboardEvent('keydown', {key: 'a', cancelable: true})
    el.dispatchEvent(key)
    expect(key.defaultPrevented).toBe(false)
    el.setAttribute('screen', 'agents')               // a page state saved by an older build
    el.update('agents', {ok: true, generated_at: 9, agents: [{pane: '%7', window: 'mn-7'}]})
    expect(sent).toEqual([])
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['only'])
    expect(el.shadowRoot.querySelector('tr.ag')).toBeNull()
  })

  it('subscribes again when the page has a new socket', () => {
    const sent: any[] = []
    const link = {live: true, send: (o: any) => sent.push(o)}
    const el = make(link)
    sent.length = 0
    el.resubscribe()
    expect(sent).toContainEqual({type: 'events', on: true})
  })

  it('shows every event, expands the bot noise with s, and keeps the newest answer only', () => {
    const el = make({live: true, send: () => {}})
    const now = Date.now() / 1000
    el.update('events', {ok: true, generated_at: 20, n_events: 3, n_noise: 2, limit: 200, events: [
      ev({key: 'old', t: now - 600}), ev({key: 'skip', status: 'skipped', t: now - 9}),
      ev({key: 'n1', status: 'skipped', noise: true, t: now - 8}), ev({key: 'n2', status: 'skipped', noise: true, t: now - 7}),
      ev({key: 'new', t: now - 5})]})
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['old', 'skip', 'n1+2', 'new'])   // #584: no action still shows
    expect(rows(el)[0].classList.contains('fresh')).toBe(false)
    expect(rows(el)[0].style.color).toBe(gray256(shade(600)!))
    expect(rows(el)[1].classList.contains('fresh')).toBe(true)
    expect(rows(el)[2].classList.contains('noise')).toBe(true)
    expect(rows(el)[3].classList.contains('fresh')).toBe(true)
    el.dispatchEvent(new KeyboardEvent('keydown', {key: 's'}))
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['old', 'skip', 'n1', 'n2', 'new'])
    expect(el.shadowRoot.querySelector('#foot').textContent).toContain('2 of them bot noise (shown)')
    el.update('events', {ok: true, generated_at: 10, events: [ev({key: 'stale'})]})   // a late HTTP answer
    expect(rows(el).map((r) => r.dataset.key)).toEqual(['old', 'skip', 'n1', 'n2', 'new'])
    el.update('events', {ok: false, generated_at: 30, error: 'events DB: locked'})
    expect(el.shadowRoot.querySelector('#error').textContent).toContain('locked')
  })

  it('polls the events over HTTP while the link is down, and stops when it is live', async () => {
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

describe('Auto-scroll (#553)', () => {
  it('knows the bottom of a box, with some slack', () => {
    expect(atBottom(1000, 800, 200)).toBe(true)
    expect(atBottom(1000, 800 - BOTTOM_SLACK_PX + 1, 200)).toBe(true)
    expect(atBottom(1000, 800 - BOTTOM_SLACK_PX, 200)).toBe(false)
    expect(atBottom(100, 0, 200)).toBe(true)            // all rows fit
  })

  it('is on by default, and reads and writes the choice', () => {
    const data: Record<string, string> = {}
    const store = {getItem: (k: string) => (k in data ? data[k] : null), setItem: (k: string, v: string) => { data[k] = v }}
    expect(readAutoScroll(store)).toBe(true)
    writeAutoScroll(store, false)
    expect(data[AUTOSCROLL_KEY]).toBe('0')
    expect(readAutoScroll(store)).toBe(false)
    writeAutoScroll(store, true)
    expect(readAutoScroll(store)).toBe(true)
    expect(readAutoScroll(null)).toBe(true)
    const broken = {getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('denied') }}
    expect(readAutoScroll(broken)).toBe(true)
    expect(() => writeAutoScroll(broken, false)).not.toThrow()
  })

  it('has a checked Auto-scroll box and stays at the newest event while new ones come in', () => {
    const el = make({live: true, send: () => {}})
    const box = autoBox(el)
    expect(box.checked).toBe(true)
    expect(box.parentElement!.textContent).toContain('Auto-scroll')
    const l = layout(el, 400, 200)
    push(el, ['a', 'b'])
    expect(l.body.scrollTop).toBe(l.end())
    l.size.content = 900                                  // the next answer has more rows
    push(el, ['a', 'b', 'c'])
    expect(l.body.scrollTop).toBe(700)
    expect(el.following).toBe(true)
  })

  it('pauses on a scroll up, keeps the place while events come in, and follows again at the bottom', () => {
    const el = make({live: true, send: () => {}})
    const l = layout(el, 900, 200)
    push(el, ['a'])
    l.scrollTo(300)                                       // the user scrolls up
    expect(el.following).toBe(false)
    expect(autoBox(el).checked).toBe(false)
    l.size.content = 1500
    push(el, ['a', 'b'])
    expect(l.body.scrollTop).toBe(300)                    // the place is kept
    expect(localStorage.getItem(AUTOSCROLL_KEY)).toBeNull()   // a pause is not the user's choice
    l.scrollTo(l.end() - 5)                               // back at the bottom
    expect(el.following).toBe(true)
    expect(autoBox(el).checked).toBe(true)
    l.size.content = 2000
    push(el, ['a', 'b', 'c'])
    expect(l.body.scrollTop).toBe(l.end())
  })

  it('does not follow with the box cleared, not even at the bottom, and remembers the choice', () => {
    const el = make({live: true, send: () => {}})
    const l = layout(el, 900, 200)
    push(el, ['a'])
    click(autoBox(el), false)
    expect(localStorage.getItem(AUTOSCROLL_KEY)).toBe('0')
    l.size.content = 1500
    push(el, ['a', 'b'])
    expect(l.body.scrollTop).toBe(700)                    // where it was: no following
    l.scrollTo(l.end())                                   // a scroll to the bottom does not turn it on
    expect(autoBox(el).checked).toBe(false)
    expect(el.following).toBe(false)
    el.remove()

    const again = make({live: true, send: () => {}})      // the next page load
    expect(autoBox(again).checked).toBe(false)
    const l2 = layout(again, 900, 200)
    push(again, ['a'])
    expect(l2.body.scrollTop).toBe(0)
    click(autoBox(again), true)                           // on again: to the newest event at once
    expect(localStorage.getItem(AUTOSCROLL_KEY)).toBe('1')
    expect(l2.body.scrollTop).toBe(l2.end())
    expect(again.following).toBe(true)
  })

  it('ends a pause when the user sets the box', () => {
    const el = make({live: true, send: () => {}})
    const l = layout(el, 900, 200)
    push(el, ['a'])
    l.scrollTo(100)
    expect(autoBox(el).checked).toBe(false)
    click(autoBox(el), true)
    expect(el.following).toBe(true)
    expect(l.body.scrollTop).toBe(l.end())
    expect(localStorage.getItem(AUTOSCROLL_KEY)).toBe('1')
  })
})
