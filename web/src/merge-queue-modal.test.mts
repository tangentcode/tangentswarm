// tangentswarm #781: the Merge Queue modal (merge-queue-modal.ts).
import {describe, expect, it, vi} from 'vitest'
import {SHELL_HTML} from './shell.ts'
import {
  columnHtml, confirmFor, createMergeQueue, dropAt, dropBefore, moveTo, MQ_API, MQ_CANCEL_API, MQ_ORDER_API,
  runnerPane, tabBadge, tabsHtml, type Place,
} from './merge-queue-modal.ts'

const H = 'a'.repeat(40)
const NOW = 1_800_000_000_000

function place(over: Partial<Place> = {}): Place {
  return {
    board: 4, owner: 'tangentcode', name: 'platform', repo: 'tangentcode/platform', queue_col: 'Merge Queue',
    current: {pr: 4, head: H, step: 'tests', started: NOW / 1000 - 600, changed: NOW / 1000 - 120, note: 'tests running', title: 'A long title <b>that wraps</b>'},
    waiting: [
      {pr: 5, head: H, since: NOW / 1000 - 3600, title: 'five', fast_track: true},
      {pr: 6, head: H, since: NOW / 1000 - 60, title: 'six', canceled: NOW / 1000 - 60},
      {pr: 7, head: H, since: NOW / 1000 - 30, title: 'seven'},
    ],
    manual: false, cancel: null, ...over,
  }
}

describe('reorder helpers', () => {
  it('move to top, up and down', () => {
    expect(moveTo([5, 6, 7], 7, 'top')).toEqual([7, 5, 6])
    expect(moveTo([5, 6, 7], 7, 'up')).toEqual([5, 7, 6])
    expect(moveTo([5, 6, 7], 5, 'down')).toEqual([6, 5, 7])
    expect(moveTo([5, 6, 7], 5, 'up')).toEqual([5, 6, 7])
    expect(moveTo([5, 6, 7], 7, 'down')).toEqual([5, 6, 7])
    expect(moveTo([5, 6, 7], 9, 'top')).toEqual([5, 6, 7])
  })

  it('a drop puts the card before the target, or at the end', () => {
    expect(dropAt([5, 6, 7], 7, 5)).toEqual([7, 5, 6])
    expect(dropAt([5, 6, 7], 5, null)).toEqual([6, 7, 5])
    expect(dropAt([5, 6, 7], 6, 6)).toEqual([5, 6, 7])
    expect(dropAt([5, 6, 7], 9, 5)).toEqual([5, 6, 7])
  })

  it('the top half of a card drops before it, the bottom half after it', () => {
    expect(dropBefore([5, 6, 7], 5, 6, false)).toBe(6)
    expect(dropBefore([5, 6, 7], 5, 6, true)).toBe(7)
    expect(dropBefore([5, 6, 7], 5, 7, true)).toBeNull()
    expect(dropAt([5, 6, 7], 5, dropBefore([5, 6, 7], 5, 6, true))).toEqual([6, 5, 7])
  })
})

describe('the tab badge', () => {
  it('an empty place is OK: a check mark and "empty"', () => {
    expect(tabBadge(place({current: null, waiting: []}))).toEqual({text: '\u2713 empty', cls: 'mqm-ok'})
  })
  it('shows the PR in Staging and the count that waits', () => {
    expect(tabBadge(place())).toEqual({text: '#4 \u00b7 3 queued', cls: 'mqm-active'})
  })
  it('PRs that wait with nothing in Staging is not empty', () => {
    expect(tabBadge(place({current: null}))).toEqual({text: '3 queued', cls: 'mqm-waiting'})
  })
  it('one tab per place, the picked one on', () => {
    const html = tabsHtml([place(), place({name: 'B4', repo: 'tangentcode/b4', current: null, waiting: []})], 1)
    const el = document.createElement('div')
    el.innerHTML = html
    const tabs = [...el.querySelectorAll('.mqm-tab')]
    expect(tabs.map((t) => t.classList.contains('on'))).toEqual([false, true])
    expect(tabs[1].textContent).toContain('\u2713 empty')
  })
})

describe('the runner window', () => {
  it('a window of the place first, then the shared merge-queue window', () => {
    const wins = [{name: 'merge-queue', pane: '%1'}, {name: 'merge-queue-platform', pane: '%2'}, {name: 'mn-1', pane: '%3'}]
    expect(runnerPane(place(), wins)).toBe('%2')
    expect(runnerPane(place({repo: 'tangentcode/b4'}), wins)).toBe('%1')
    expect(runnerPane(place(), [{name: 'mn-1', pane: '%3'}])).toBeNull()
    expect(runnerPane(place(), [{name: 'merge-queue', pane: 'bad'}])).toBeNull()
  })
})

describe('the card column', () => {
  const mount = (p: Place, confirm = false) => {
    const el = document.createElement('div')
    el.innerHTML = columnHtml(p, NOW, confirm)
    return el
  }

  it('pins the Staging card on top, not draggable, with Cancel', () => {
    const el = mount(place())
    const cards = [...el.querySelectorAll('.mqm-card')]
    expect(cards[0].classList.contains('mqm-staging')).toBe(true)
    expect(cards[0].getAttribute('draggable')).toBeNull()
    expect(cards[0].querySelector('.mqm-cancel')).not.toBeNull()
    expect(cards[0].querySelector('.mqm-title')!.innerHTML).toBe('A long title &lt;b&gt;that wraps&lt;/b&gt;')
    expect(cards[0].textContent).toContain('tests')
    expect(cards[0].querySelector('.age-fresh')!.textContent).toBe('2m')
  })

  it('lists the waiting PRs in merge order, draggable, with their marks and wait time', () => {
    const el = mount(place())
    const waits = [...el.querySelectorAll('.mqm-wait')] as HTMLElement[]
    expect(waits.map((w) => w.dataset.pr)).toEqual(['5', '6', '7'])
    expect(waits.every((w) => w.getAttribute('draggable') === 'true')).toBe(true)
    expect(waits[0].querySelector('.mqm-ft')).not.toBeNull()
    expect(waits[1].querySelector('.mqm-canceled')).not.toBeNull()
    expect(waits[0].querySelector('.age-slow')!.textContent).toBe('1h')
    // the first card cannot go up, the last cannot go down
    expect((waits[0].querySelector('[data-move="up"]') as HTMLButtonElement).disabled).toBe(true)
    expect((waits[2].querySelector('[data-move="down"]') as HTMLButtonElement).disabled).toBe(true)
  })

  it('the inline confirm, and a Cancel that is already asked', () => {
    expect(mount(place(), true).querySelector('.mqm-cancel-yes')).not.toBeNull()
    const asked = mount(place({cancel: {pr: 4, head: H}}))
    expect(asked.querySelector('.mqm-cancel')).toBeNull()
    expect(asked.textContent).toContain('Cancel asked')
  })

  it('an empty place says so', () => {
    const el = mount(place({current: null, waiting: []}))
    expect(el.textContent).toContain('Staging is empty.')
    expect(el.textContent).toContain('No PR waits.')
  })
})

describe('the Cancel confirm is bound to its PR and head (Codex P1 on PR #784)', () => {
  const t = {repo: 'tangentcode/platform', pr: 4, head: H}
  it('matches only the same repo, PR and head', () => {
    expect(confirmFor(place(), t)).toBe(true)
    expect(confirmFor(place(), {...t, head: 'b'.repeat(40)})).toBe(false)
    expect(confirmFor(place(), {...t, pr: 8})).toBe(false)
    expect(confirmFor(place(), {...t, repo: 'tangentcode/b4'})).toBe(false)
    expect(confirmFor(place({current: null}), t)).toBe(false)
    expect(confirmFor(place(), null)).toBe(false)
  })

  async function confirmThenChange(next: Place) {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    let now = [place()]
    const posts: string[] = []
    const fetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (init && init.method === 'POST') posts.push(url)
      if (url === MQ_API) return new Response(JSON.stringify({ok: true, places: now}), {status: 200})
      return new Response(JSON.stringify({ok: true, html: ''}), {status: 200})
    })
    const mq = createMergeQueue(app, {fetch, windows: () => [], now: () => NOW})
    const settle = () => new Promise((r) => setTimeout(r, 0))
    mq.open()
    await settle(); await settle()
    ;(app.querySelector('.mqm-cancel') as HTMLElement).click()
    expect(app.querySelector('.mqm-cancel-yes')).not.toBeNull()
    now = [next]
    mq.open()   // one more read, as the 2 s poll does
    await settle(); await settle()
    return {app, mq, posts}
  }

  it.each([
    ['another PR took the place', place({current: {pr: 8, head: H, step: 'tests', title: 'eight'}})],
    ['the same PR on a new head', place({current: {pr: 4, head: 'b'.repeat(40), step: 'tests'}})],
    ['the place is empty', place({current: null})],
  ])('%s: the confirm is dismissed and nothing is posted', async (_name, next) => {
    const {app, mq, posts} = await confirmThenChange(next)
    expect(app.querySelector('.mqm-cancel-yes')).toBeNull()
    expect(app.querySelector('#mqm-error')!.textContent).toContain('Cancel dismissed')
    expect(posts).toEqual([])
    expect(mq.state().target).toBeNull()
    mq.close()
  })

  it('a new read of the same PR and head keeps the confirm open', async () => {
    const {app, mq} = await confirmThenChange(place())
    expect(app.querySelector('.mqm-cancel-yes')).not.toBeNull()
    mq.close()
  })
})

describe('the modal', () => {
  function setup(places: Place[], answers: Record<string, any> = {}) {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    document.body.appendChild(app)
    const calls: {url: string; init?: RequestInit}[] = []
    const fetch = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({url, init})
      if (url === MQ_API) return new Response(JSON.stringify({ok: true, places}), {status: 200})
      if (url.startsWith('/status/api/pane')) return new Response(JSON.stringify({ok: true, html: 'screen'}), {status: 200})
      const a = answers[url] || {status: 200, body: {ok: true}}
      return new Response(JSON.stringify(a.body), {status: a.status})
    })
    const mq = createMergeQueue(app, {fetch, windows: () => [{name: 'merge-queue', pane: '%9'}], now: () => NOW})
    return {app, mq, calls}
  }
  const settle = () => new Promise((r) => setTimeout(r, 0))

  it('the shell has the modal, and one Merge Queue button (#779) right after Events', () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    expect(app.querySelector('#events-toggle')!.nextElementSibling!.id).toBe('mq-open')
    expect(app.querySelectorAll('#mqm-modal').length).toBe(1)
    expect([...app.querySelectorAll('button')].filter((b) => b.textContent === 'Merge Queue').length).toBe(1)
  })

  it('with no window of the place, the pane of the snapshot runner is shown', async () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    const urls: string[] = []
    const fetch = vi.fn(async (url: string) => {
      urls.push(url)
      return new Response(JSON.stringify(url === MQ_API ? {ok: true, places: [place()]} : {ok: true, html: 'runner'}), {status: 200})
    })
    const mq = createMergeQueue(app, {fetch, windows: () => [], runner: () => '%7', now: () => NOW})
    mq.open()
    await settle(); await settle()
    expect(urls).toContain('/status/api/pane?id=%257')
    expect(app.querySelector('#mqm-screen')!.innerHTML).toBe('runner')
    mq.close()
  })

  it('opens, shows the column and the runner pane, and closes', async () => {
    const {app, mq, calls} = setup([place()])
    mq.open()
    await settle(); await settle()
    expect((app.querySelector('#mqm-modal') as HTMLElement).hidden).toBe(false)
    expect(app.querySelectorAll('.mqm-wait').length).toBe(3)
    expect(calls.some((c) => c.url === '/status/api/pane?id=%259')).toBe(true)
    expect(app.querySelector('#mqm-screen')!.innerHTML).toBe('screen')
    mq.close()
    expect((app.querySelector('#mqm-modal') as HTMLElement).hidden).toBe(true)
    app.remove()
  })

  it('a hover button posts the whole new order', async () => {
    const {app, mq, calls} = setup([place()])
    mq.open()
    await settle(); await settle()
    ;(app.querySelector('.mqm-wait[data-pr="7"] [data-move="top"]') as HTMLElement).click()
    await settle()
    const post = calls.find((c) => c.url === MQ_ORDER_API)!
    expect(post.init!.method).toBe('POST')
    expect(JSON.parse(post.init!.body as string)).toEqual({repo: 'tangentcode/platform', order: [7, 5, 6]})
    expect((post.init!.headers as any)['Content-Type']).toBe('application/json')
    mq.close(); app.remove()
  })

  it('Cancel asks first, then posts the PR and its head', async () => {
    const {app, mq, calls} = setup([place()])
    mq.open()
    await settle(); await settle()
    ;(app.querySelector('.mqm-cancel') as HTMLElement).click()
    expect(calls.some((c) => c.url === MQ_CANCEL_API)).toBe(false)
    ;(app.querySelector('.mqm-cancel-no') as HTMLElement).click()
    expect(app.querySelector('.mqm-cancel-yes')).toBeNull()
    ;(app.querySelector('.mqm-cancel') as HTMLElement).click()
    ;(app.querySelector('.mqm-cancel-yes') as HTMLElement).click()
    await settle()
    const post = calls.find((c) => c.url === MQ_CANCEL_API)!
    expect(JSON.parse(post.init!.body as string)).toEqual({repo: 'tangentcode/platform', pr: 4, head: H})
    mq.close(); app.remove()
  })

  it('a refused write shows the error and reads the queue again', async () => {
    const {app, mq, calls} = setup([place()], {[MQ_ORDER_API]: {status: 409, body: {ok: false, error: 'the queue changed'}}})
    mq.open()
    await settle(); await settle()
    const reads = calls.filter((c) => c.url === MQ_API).length
    ;(app.querySelector('.mqm-wait[data-pr="6"] [data-move="up"]') as HTMLElement).click()
    await settle(); await settle(); await settle()
    expect(app.querySelector('#mqm-error')!.textContent).toBe('the queue changed')
    expect(calls.filter((c) => c.url === MQ_API).length).toBeGreaterThan(reads)
    mq.close(); app.remove()
  })

  it('no runner window: the pane says so', async () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    const fetch = vi.fn(async () => new Response(JSON.stringify({ok: true, places: [place()]}), {status: 200}))
    const mq = createMergeQueue(app, {fetch, windows: () => [], now: () => NOW})
    mq.open()
    await settle(); await settle()
    expect(app.querySelector('#mqm-screen')!.textContent).toContain('No merge queue runner window')
    mq.close()
  })

  it('a tab switch shows the other place', async () => {
    const {app, mq} = setup([place(), place({name: 'B4', repo: 'tangentcode/b4', current: null, waiting: []})])
    mq.open()
    await settle(); await settle()
    ;(app.querySelectorAll('.mqm-tab')[1] as HTMLElement).click()
    expect(app.querySelector('#mqm-column')!.textContent).toContain('Staging is empty.')
    expect(mq.state().sel).toBe(1)
    mq.close(); app.remove()
  })
})
