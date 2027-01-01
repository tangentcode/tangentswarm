// The display dropdown of the header (tangentswarm #962), and the page around it (main.ts).
import {beforeAll, beforeEach, describe, expect, it, vi} from 'vitest'
import {VIEW_MENU_HTML, wireViewMenu} from './view-menu.ts'

const q = (s: string) => document.querySelector(s) as HTMLElement
const key = (el: Element, k: string) => el.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true, cancelable: true}))

describe('the display dropdown', () => {
  let picked: string[]
  let menu: ReturnType<typeof wireViewMenu>
  beforeEach(() => {
    document.body.innerHTML = `${VIEW_MENU_HTML}<p id="other"></p>`
    picked = []
    menu = wireViewMenu(document, (v) => picked.push(v))
    menu.setView('windows')
  })

  it('shows the icon and the name of the current view, and checks its item', () => {
    for (const [v, name] of [['windows', 'Windows'], ['table', 'Table'], ['boards', 'Boards']] as const) {
      menu.setView(v)
      expect(q('#view-menu-btn').querySelector('svg.hicon')).not.toBeNull()
      expect(q('#view-menu-btn').getAttribute('aria-label')).toBe(`Display: ${name}`)
      expect([...document.querySelectorAll<HTMLElement>('[aria-checked="true"]')].map((b) => b.dataset.view)).toEqual([v])
    }
  })

  it('opens on a click, gives the choice, and closes', () => {
    expect(menu.isOpen).toBe(false)
    q('#view-menu-btn').click()
    expect(menu.isOpen).toBe(true)
    expect(q('#view-menu-btn').getAttribute('aria-expanded')).toBe('true')
    q('[data-view="boards"]').click()
    expect(picked).toEqual(['boards'])
    expect(menu.isOpen).toBe(false)
  })

  it('closes with no choice on a second click, a click outside and Escape', () => {
    for (const close of [() => q('#view-menu-btn').click(), () => q('#other').click(), () => key(document.body, 'Escape')]) {
      q('#view-menu-btn').click()
      expect(menu.isOpen).toBe(true)
      close()
      expect(menu.isOpen).toBe(false)
    }
    expect(picked).toEqual([])
  })

  it('moves with the arrow keys from the checked item, around the ends', () => {
    q('#view-menu-btn').click()
    const at = () => (document.activeElement as HTMLElement).dataset.view
    expect(at()).toBe('windows')
    key(document.activeElement!, 'ArrowDown')
    expect(at()).toBe('table')
    key(document.activeElement!, 'ArrowUp')
    expect(at()).toBe('windows')
  })
})

describe('the page', () => {
  const NOW = Date.now() / 1000
  const card = {kind: 'issue', repo: 'acme/tool', number: 7, status: 'Active', title: 'one', state: 'OPEN', labels: [],
    url: 'https://github.com/acme/tool/issues/7', created: new Date((NOW - 7200) * 1000).toISOString()}
  const boards = {ok: true, generated_at: NOW, ttl_s: 300, boards: [{number: 1, key: 'acme/1', owner: 'acme', label: 'tool', title: 'Tool', columns: ['Active', 'Done'], cards: [card]}]}
  const windows = {ok: true, session: 'agents', generated_at: NOW, windows: [], parked: [], capacity: {free: 0, why: 'x', claudes: 7, max_claudes: 10},
    launcher: {headroom: {free: 0, why: 'load 6.4 on 4 cores', live: 7, cap: 10}, held: []}}
  const urls: string[] = []
  const flush = () => new Promise((r) => setTimeout(r, 20))
  const pick = (v: string) => { q('#view-menu-btn').click(); q(`#view-menu-list [data-view="${v}"]`).click() }

  beforeAll(async () => {
    vi.stubGlobal('fetch', async (u: string) => {
      const url = String(u)
      urls.push(url)
      const body = url.includes('/windows') ? windows : url.includes('/boards') ? boards
        : url.includes('/touched') ? {ok: true, touched: {'acme/tool#7': NOW - 600}}
        : url.includes('/uptime') ? {ok: true, now: NOW, load: [6.4], load_hold: 6,
          host: {ram: {total: 100, available: 20, swap_total: 0, swap_free: 0}, disk: null}} : {ok: false, error: 'fake'}
      return new Response(JSON.stringify(body), {status: 200})
    })
    vi.stubGlobal('WebSocket', class { send() {} close() {} })
    document.body.innerHTML = '<div id="app"></div>'
    await import('./main.ts')
    await flush()
  })

  it('starts on Windows, with the active count in the color of the launcher and no shown count', () => {
    expect(q('#view-windows').hidden).toBe(false)
    expect(q('#view-menu-btn').textContent).toContain('Windows')
    expect(q('#agents-active').textContent).toBe('7/10 active (load-limited)')
    expect(q('#agents-active').className).toBe('launch-status ls-no')
    expect(q('#boards-status').hidden).toBe(true)
    expect(q('#load').textContent).toBe('load 6.40')
    expect(q('#load').classList.contains('over')).toBe(true)
    expect(q('#host-bars [data-key="ram"]').dataset.level).toBe('orange')   // #1044
  })

  it('goes to the Table, which adds the shown count, and back', async () => {
    pick('table')
    await flush()
    expect(q('#table-view').hidden).toBe(false)
    expect(q('#view-windows').hidden).toBe(true)
    expect(q('#boards-status').hidden).toBe(false)
    expect(q('#boards-status').textContent).toBe('1 shown')
    pick('windows')
    expect(q('#view-windows').hidden).toBe(false)
    expect(q('#boards-status').hidden).toBe(true)
  })

  it('keeps the Events toggle on through a change of the view', () => {
    q('#events-toggle').click()
    pick('table')
    expect(q('#events-toggle').getAttribute('aria-pressed')).toBe('true')
    q('#events-toggle').click()
    expect(q('#events-toggle').getAttribute('aria-pressed')).toBe('false')
  })

  it('sorts by each part of the ticket column, and the stopwatch still opens the events of the row', async () => {
    pick('table')
    await flush()
    for (const k of ['id', 'age', 'worker', 'created']) {
      q(`thead .tkrow [data-sort="${k}"]`).click()
      expect([...document.querySelectorAll<HTMLElement>('thead .sortable.on')].map((e) => e.dataset.sort), k).toEqual([k])
    }
    q('tr[data-key] .tkrow > .age').click()
    await flush()
    expect(urls.some((u) => u.includes('/issue-events?refs='))).toBe(true)
    expect(document.querySelector('.tv-pop')).toBeNull()
  })
})
