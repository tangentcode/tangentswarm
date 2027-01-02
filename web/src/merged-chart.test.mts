// The merged-PRs chart at the top of the status page (tangentswarm #723).
import {describe, expect, it, beforeEach} from 'vitest'
import {
  binsOf, binStart, dayHours, defaultView, zoneKey, follow, isLive, panView, readPrefs, repoColors, shortRepo,
  tipHtml, writePrefs, zoomView, barsSvg, DAY, HOUR, MAX_SPAN, MIN_SPAN, DEFAULT_SPAN, STORE_KEY,
  type Merge, type MergedChart, type View,
} from './merged-chart.ts'
import {SHELL_HTML} from './shell.ts'

// 2026-12-19 12:00 ET (EST, UTC-5) = 17:00 UTC
const NOON = Date.UTC(2026, 11, 19, 17) / 1000
const SW = 'tangentcode/tangentswarm'
const PL = 'tangentcode/platform'

function m(repo: string, n: number, at: number): Merge { return {repo, n, at} }

describe('ET bins', () => {
  it('keys a time by its ET day and ET hour, not by UTC', () => {
    // 2026-12-20 01:30 UTC is 2026-12-19 20:30 ET
    const t = Date.UTC(2026, 11, 20, 1, 30) / 1000
    expect(zoneKey(t, 'day')).toBe('2026-12-19')
    expect(zoneKey(t, 'hour')).toBe('2026-12-19 20')
  })

  it('starts a day bin at ET midnight', () => {
    expect(zoneKey(binStart(NOON, 'day'), 'hour')).toBe('2026-12-19 00')
    expect(binStart(NOON, 'day')).toBe(NOON - 12 * HOUR)
    expect(binStart(NOON + 1800, 'hour')).toBe(NOON)
  })

  it('makes a 23 hour bin on the spring DST day and a 25 hour bin on the fall one', () => {
    const spring = Date.UTC(2026, 2, 8, 17) / 1000     // 2026-03-08 noon EDT
    const fall = Date.UTC(2026, 10, 1, 17) / 1000      // 2026-11-01 noon EST
    const [a] = binsOf([], {unit: 'day', from: spring, to: spring + 1})
    const [b] = binsOf([], {unit: 'day', from: fall, to: fall + 1})
    expect((a.end - a.start) / HOUR).toBe(23)
    expect((b.end - b.start) / HOUR).toBe(25)
  })

  it('keeps the two 01:00 hours of the fall-back day in two bars (Codex P2 on PR #729)', () => {
    // 2026-11-01: 04:00-08:00 UTC is 00:00 EDT, 01:00 EDT, 01:00 EST, 02:00 EST
    const from = Date.UTC(2026, 10, 1, 4) / 1000
    const bins = binsOf([m(SW, 1, from + 1.5 * HOUR), m(PL, 2, from + 2.5 * HOUR)], {unit: 'hour', from, to: from + 4 * HOUR})
    expect(bins.length).toBe(4)
    expect(bins.map((b) => b.label)).toEqual(['Nov 1 00:00', 'Nov 1 01:00', 'Nov 1 01:00 (2nd)', 'Nov 1 02:00'])
    expect(bins.map((b) => b.total)).toEqual([0, 1, 1, 0])
    expect(bins[1].by).toEqual({[SW]: 1})
    expect(bins[2].by).toEqual({[PL]: 1})
    expect(new Set(bins.map((b) => b.key)).size).toBe(4)
  })

  it('has no bar for the missing 02:00 hour of the spring-forward day, and loses no merge', () => {
    // 2026-03-08: 06:00-09:00 UTC is 01:00 EST, 03:00 EDT, 04:00 EDT
    const from = Date.UTC(2026, 2, 8, 6) / 1000
    const bins = binsOf([m(SW, 1, from + 30), m(SW, 2, from + HOUR + 30), m(SW, 3, from + 2 * HOUR + 30)],
      {unit: 'hour', from, to: from + 3 * HOUR})
    expect(bins.map((b) => b.label)).toEqual(['Mar 8 01:00', 'Mar 8 03:00', 'Mar 8 04:00'])
    expect(bins.map((b) => b.total)).toEqual([1, 1, 1])
  })

  it('counts every merge of the 25 hour fall-back day in its one day bar', () => {
    const fall = Date.UTC(2026, 10, 1, 4) / 1000            // 00:00 EDT
    const merges = [m(SW, 1, fall + 30), m(SW, 2, fall + 1.5 * HOUR), m(SW, 3, fall + 2.5 * HOUR), m(SW, 4, fall + 24.5 * HOUR)]
    const [b] = binsOf(merges, {unit: 'day', from: fall + 60, to: fall + 120})
    expect(b.total).toBe(4)
  })

  it('counts each merge in its bar, by repo, and leaves out merges outside the view', () => {
    const view: View = {unit: 'day', from: NOON - 2 * DAY, to: NOON + 1}
    const merges = [
      m(SW, 1, NOON - 2 * DAY - 13 * HOUR),   // the ET day before the first bar
      m(SW, 2, NOON - DAY), m(PL, 3, NOON - DAY + 60), m(SW, 4, NOON - DAY + 120),
      m(PL, 5, NOON),
      m(SW, 6, NOON + DAY),                   // after the view
    ]
    const bins = binsOf(merges, view)
    expect(bins.map((b) => b.key)).toEqual(['2026-12-17', '2026-12-18', '2026-12-19'])
    expect(bins.map((b) => b.total)).toEqual([0, 3, 1])
    expect(bins[1].by).toEqual({[SW]: 2, [PL]: 1})
    expect(bins[2].by).toEqual({[PL]: 1})
    expect(bins[1].label).toBe('Dec 18')
  })

  it('makes one bar per ET hour in the hour view', () => {
    const view: View = {unit: 'hour', from: NOON - 3 * HOUR, to: NOON + HOUR}
    const bins = binsOf([m(SW, 1, NOON + 59), m(SW, 2, NOON - HOUR + 5)], view)
    expect(bins.map((b) => b.label)).toEqual(['Dec 19 09:00', 'Dec 19 10:00', 'Dec 19 11:00', 'Dec 19 12:00'])
    expect(bins.map((b) => b.total)).toEqual([0, 0, 1, 1])
  })
})

describe('repo colors and names', () => {
  it('gives a repo the same color whatever the view shows', () => {
    const all = [m(SW, 1, 1), m(PL, 2, 2), m('tangentstorm/b4', 3, 3)]
    const a = repoColors(all)
    const b = repoColors([...all].reverse())
    expect([...a.entries()]).toEqual([...b.entries()])
    expect(new Set(a.values()).size).toBe(3)
  })

  it('drops the owner unless two owners share a repo name', () => {
    const all = [SW, PL, 'tangentstorm/platform']
    expect(shortRepo(SW, all)).toBe('tangentswarm')
    expect(shortRepo(PL, all)).toBe(PL)
  })
})

describe('zoom and pan', () => {
  const bounds = {since: NOON - 90 * DAY, now: NOON}

  it('starts with the default window of each bar size, ending now', () => {
    for (const unit of ['day', 'hour'] as const) {
      const v = defaultView(unit, bounds)
      expect(v.to).toBe(NOON)
      expect(v.to - v.from).toBe(DEFAULT_SPAN[unit])
    }
  })

  it('zooms in around the pointer, and never narrower than MIN_SPAN', () => {
    const v = defaultView('day', bounds)
    const at = 0.25
    const pivot = v.from + (v.to - v.from) * at
    const z = zoomView(v, 0.5, at, bounds)
    expect(z.to - z.from).toBe((v.to - v.from) / 2)
    expect(z.from + (z.to - z.from) * at).toBeCloseTo(pivot)
    let w = v
    for (let i = 0; i < 20; i++) w = zoomView(w, 0.5, 0.5, bounds)
    expect(w.to - w.from).toBe(MIN_SPAN.day)
  })

  it('zooms out no wider than the data or MAX_SPAN, inside since..now', () => {
    let v = defaultView('hour', bounds)
    for (let i = 0; i < 20; i++) v = zoomView(v, 2, 0.9, bounds)
    expect(v.to - v.from).toBe(MAX_SPAN.hour)
    expect(v.to).toBeLessThanOrEqual(NOON)
    const short = {since: NOON - 5 * DAY, now: NOON}
    let d = defaultView('day', short)
    expect(d.from).toBe(short.since)
    for (let i = 0; i < 5; i++) d = zoomView(d, 2, 0.5, short)
    expect(d).toEqual({unit: 'day', from: short.since, to: NOON})
  })

  it('pans and stops at the ends of the data', () => {
    const v = defaultView('day', bounds)
    expect(panView(v, DAY, bounds)).toEqual(v)               // already at now
    const back = panView(v, -3 * DAY, bounds)
    expect(back.to).toBe(NOON - 3 * DAY)
    expect(back.to - back.from).toBe(v.to - v.from)
    expect(panView(v, -1000 * DAY, bounds).from).toBe(bounds.since)
  })

  it('a click on a day bar shows the hours of that day', () => {
    const [b] = binsOf([], {unit: 'day', from: NOON - DAY, to: NOON - DAY + 1})
    const h = dayHours(b, bounds)
    expect(h.unit).toBe('hour')
    expect(h.from).toBe(b.start)
    expect(h.to).toBe(b.start + 24 * HOUR)
  })

  it('a view at now follows the clock; a view panned back stays put', () => {
    const v = defaultView('day', bounds)
    const later = {since: bounds.since + 600, now: NOON + 600}
    expect(isLive(v, bounds)).toBe(true)
    expect(follow(v, later).to).toBe(NOON + 600)
    const old = panView(v, -2 * DAY, bounds)
    expect(isLive(old, bounds)).toBe(false)
  })
})

describe('the tooltip and the bars', () => {
  it('lists each repo of a bar, the largest first, and the total; repo names are escaped', () => {
    const evil = 'x/<img src=a onerror=alert(1)>'
    const [b] = binsOf([m(SW, 1, NOON), m(PL, 2, NOON), m(PL, 3, NOON), m(evil, 4, NOON)],
      {unit: 'day', from: NOON, to: NOON + 1})
    const colors = repoColors([m(SW, 1, 0), m(PL, 2, 0), m(evil, 4, 0)])
    const html = tipHtml(b, colors, [...colors.keys()])
    expect(html.indexOf('platform')).toBeLessThan(html.indexOf('tangentswarm'))
    expect(html).toContain('<span class="mc-n">4</span>')
    expect(html).not.toContain('<img')
  })

  it('stacks one rect per repo with a count, scaled to the tallest bar', () => {
    const bins = binsOf([m(SW, 1, NOON), m(PL, 2, NOON), m(SW, 3, NOON - DAY)], {unit: 'day', from: NOON - DAY, to: NOON + 1})
    const svg = barsSvg(bins, repoColors([m(SW, 1, 0), m(PL, 2, 0)]), 200, 20)
    expect(svg.match(/<rect data-i/g)?.length).toBe(3)
    expect(svg.match(/class="mc-hit"/g)?.length).toBe(2)
    expect(svg).toContain('height="10.00"')
  })
})

describe('prefs', () => {
  it('keeps the bar size and Expand, and reads a bad value as the default', () => {
    const map = new Map<string, string>()
    const store = {getItem: (k: string) => map.get(k) ?? null, setItem: (k: string, v: string) => { map.set(k, v) }}
    expect(readPrefs(store)).toEqual({unit: 'day', expanded: false})
    writePrefs(store, {unit: 'hour', expanded: true})
    expect(readPrefs(store)).toEqual({unit: 'hour', expanded: true})
    map.set(STORE_KEY, '{bad')
    expect(readPrefs(store)).toEqual({unit: 'day', expanded: false})
  })
})

describe('<merged-chart>', () => {
  beforeEach(() => { localStorage.clear(); document.body.innerHTML = '' })

  function chart(): MergedChart {
    document.body.innerHTML = '<merged-chart></merged-chart>'
    return document.querySelector('merged-chart') as MergedChart
  }

  it('sits right under the usage strip, at the top of the page', () => {
    expect(SHELL_HTML.indexOf('<merged-chart')).toBeGreaterThan(SHELL_HTML.indexOf('<usage-strip'))
    expect(SHELL_HTML.indexOf('<merged-chart')).toBeLessThan(SHELL_HTML.indexOf('<header'))
  })

  it('shows the total of the view, compact by default', () => {
    const c = chart()
    c.update({ok: true, generated_at: NOON, since: NOON - 90 * DAY, merges: [m(SW, 1, NOON - DAY), m(PL, 2, NOON - 100 * DAY)]})
    expect(c.querySelector('.mc-total')?.textContent).toBe('1 in 14d')
    expect(c.classList.contains('expanded')).toBe(false)
    expect(c.querySelector('.mc-legend')).toBeNull()
  })

  it('Expand shows the legend with each repo total, and is kept', () => {
    const c = chart()
    c.update({ok: true, generated_at: NOON, since: NOON - 90 * DAY, merges: [m(SW, 1, NOON - DAY), m(SW, 2, NOON)]})
    ;(c.querySelector('[data-act="expand"]') as HTMLElement).click()
    expect(c.classList.contains('expanded')).toBe(true)
    expect(c.querySelector('.mc-legend')?.textContent).toContain('tangentswarm 2')
    expect(readPrefs(localStorage).expanded).toBe(true)
  })

  it('the total is a button that asks for the list of merged PRs and does not change the chart (#1074)', () => {
    const c = chart()
    const data = {ok: true, generated_at: NOON, since: NOON - 90 * DAY, merges: [m(SW, 1, NOON - DAY)]}
    c.update(data)
    let asked = 0
    c.addEventListener('merged-history', () => { asked++ })
    const button = () => c.querySelector('.mc-total') as HTMLButtonElement
    const view = c.currentView
    expect(button().tagName).toBe('BUTTON')
    button().click()
    button().dispatchEvent(new MouseEvent('dblclick', {bubbles: true}))
    expect(asked).toBe(1)
    expect(c.currentView).toEqual(view)
    c.setHistoryOpen(true)
    button().focus()
    c.update({...data, generated_at: NOON + 60})   // the refresh of each minute draws a new button
    expect(document.activeElement).toBe(button())
    expect(button().getAttribute('aria-expanded')).toBe('true')
  })

  it('Hour switches to the hour bars of the last 48 hours', () => {
    const c = chart()
    c.update({ok: true, generated_at: NOON, since: NOON - 90 * DAY, merges: [m(SW, 1, NOON - 50 * HOUR), m(SW, 2, NOON - HOUR)]})
    ;(c.querySelector('[data-act="hour"]') as HTMLElement).click()
    expect(c.currentView?.unit).toBe('hour')
    expect(c.querySelector('.mc-total')?.textContent).toBe('1 in 2d')
    expect(readPrefs(localStorage).unit).toBe('hour')
  })

  it('ignores an older answer that comes after a newer one', () => {
    const c = chart()
    c.update({ok: true, generated_at: NOON, since: NOON - 90 * DAY, merges: [m(SW, 1, NOON - DAY), m(SW, 2, NOON - DAY)]})
    c.update({ok: true, generated_at: NOON - 60, since: NOON - 90 * DAY, merges: []})
    expect(c.querySelector('.mc-total')?.textContent).toBe('2 in 14d')
  })

  it('keeps a zoomed-back view on a refresh, and moves a view at now with the clock', () => {
    const c = chart()
    const since = NOON - 90 * DAY
    c.update({ok: true, generated_at: NOON, since, merges: []})
    const live = c.currentView as View
    c.update({ok: true, generated_at: NOON + 600, since: since + 600, merges: []})
    expect(c.currentView?.to).toBe(NOON + 600)
    c.setView(panView(c.currentView as View, -5 * DAY, {since, now: NOON + 600}))
    const back = c.currentView as View
    c.update({ok: true, generated_at: NOON + 1200, since: since + 1200, merges: []})
    expect(c.currentView).toEqual(back)
    expect(live.to).toBe(NOON)
  })

  it('shows a failed load only while it has no data', () => {
    const c = chart()
    c.update({ok: false, error: 'events DB: locked'})
    expect(c.querySelector('.mc-err')?.textContent).toBe('events DB: locked')
    c.update({ok: true, generated_at: NOON, since: NOON - 90 * DAY, merges: [m(SW, 1, NOON)]})
    c.fail('network down')
    expect(c.querySelector('.mc-err')).toBeNull()
    expect(c.querySelector('.mc-total')?.textContent).toBe('1 in 14d')
  })
})
