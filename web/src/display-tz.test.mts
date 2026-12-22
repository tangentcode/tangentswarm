// The display time zone of the status page (tangentswarm #855).
import {afterEach, describe, expect, it, vi} from 'vitest'
import {DEFAULT_TZ, displayTz, fmtDayTime, fmtStamp, fmtTime, fmtTime24, onDisplayTz, setDisplayTz, tzLabel, tzOffset, validTz} from './display-tz.ts'
import {binsOf, binStart, HOUR, tipHtml, zoneKey} from './merged-chart.ts'
import {clockMarks, fmtClock, timelineHtml, timeSpans} from './hist-timeline.ts'
import {eventRowHtml, groupRowHtml, type EventRow} from './swarm-events.ts'
import {detailHtml} from './usage-strip.ts'
import {indicator} from './merge-queue.ts'
import './server-clock.ts'

const WINTER = Date.parse('2026-12-17T21:15:00Z')   // 4:15 PM in New York (EST)
const SUMMER = Date.parse('2026-07-01T20:15:00Z')   // 4:15 PM in New York (EDT)
afterEach(() => setDisplayTz(DEFAULT_TZ))

describe('the display time zone', () => {
  it('formats in Eastern Time with the label ET, in winter and in summer', () => {
    expect(fmtStamp(WINTER)).toBe('Dec 17, 2026, 4:15:00 PM ET')
    expect(fmtStamp(SUMMER)).toBe('Jul 1, 2026, 4:15:00 PM ET')
    expect(fmtDayTime(WINTER)).toBe('Dec 17, 4:15 PM ET')
    expect(fmtTime(WINTER)).toBe('4:15:00 PM ET')
    expect(fmtTime24(WINTER)).toBe('16:15:00')
    expect(fmtTime24(Date.parse('2026-12-17T05:00:00Z'))).toBe('00:00:00')   // not 24:00:00
    expect(fmtStamp(NaN)).toBe('')
  })

  it('formats in another configured zone with its label', () => {
    setDisplayTz('America/Los_Angeles')
    expect(fmtStamp(WINTER)).toBe('Dec 17, 2026, 1:15:00 PM PT')
    setDisplayTz('UTC')
    expect(fmtTime(WINTER)).toBe('9:15:00 PM UTC')
    setDisplayTz('Asia/Kolkata')
    expect(fmtDayTime(WINTER)).toBe('Dec 18, 2:45 AM GMT+5:30')
    expect(tzOffset(WINTER)).toBe(5.5 * 3600 * 1000)
  })

  it('falls back to the default for a missing or unknown zone', () => {
    for (const bad of [undefined, null, '', ' ', 5, 'Mars/Olympus']) {
      expect(validTz(bad)).toBe(DEFAULT_TZ)
      setDisplayTz('UTC')
      setDisplayTz(bad)
      expect(displayTz()).toBe(DEFAULT_TZ)
    }
  })

  it('calls the listeners only on a change, until they stop', () => {
    const f = vi.fn()
    const off = onDisplayTz(f)
    setDisplayTz(DEFAULT_TZ)
    expect(f).toHaveBeenCalledTimes(0)
    setDisplayTz('UTC')
    setDisplayTz('UTC')
    expect(f).toHaveBeenCalledTimes(1)
    off()
    setDisplayTz(DEFAULT_TZ)
    expect(f).toHaveBeenCalledTimes(1)
  })
})

describe('the header clock', () => {
  it('sets the zone of the page from the uptime answer, and not from an older one', () => {
    const el = document.createElement('server-clock') as any
    document.body.append(el)
    el.update({ok: true, now: WINTER / 1000, load: [1, 2, 3]})   // an older server: no zone
    expect(el.textContent).toMatch(/^16:15:0\d ET · load 1\.00/)
    el.update({ok: true, now: WINTER / 1000 + 5, display_timezone: 'America/Los_Angeles', load: []})
    expect(el.textContent).toMatch(/^13:15:0\d PT/)
    el.update({ok: true, now: WINTER / 1000, display_timezone: 'UTC', load: []})
    expect(displayTz()).toBe('America/Los_Angeles')
    el.remove()
  })
})

describe('the parts of the page follow the zone', () => {
  const row = {key: 'k', t: WINTER / 1000, at: '', time: '16:15:00', status: '', event: 'push', where: '', actor: '',
    outcome: '', sig_bad: false, error: ''} as EventRow

  it('event log: the time cell, its tooltip and the noise group', () => {
    expect(eventRowHtml(row)).toContain('<td class="tm" title="Dec 17, 2026, 4:15:00 PM ET">16:15:00</td>')
    setDisplayTz('UTC')
    expect(eventRowHtml(row)).toContain('<td class="tm" title="Dec 17, 2026, 9:15:00 PM UTC">21:15:00</td>')
    expect(groupRowHtml([row, row])).toContain('>21:15:00</td>')
    expect(eventRowHtml({...row, t: 0})).toContain('<td class="tm">16:15:00</td>')   // no epoch: the server's text
  })

  it('event log: a shown panel draws again when the zone comes late', () => {
    const el = document.createElement('swarm-events') as any
    el.link = {live: true, send() {}}
    document.body.append(el)
    el.update('events', {ok: true, generated_at: 1, events: [row]})
    expect(el.shadowRoot.textContent).toContain('time ET')
    setDisplayTz('UTC')
    expect(el.shadowRoot.textContent).toContain('time UTC')
    expect(el.shadowRoot.textContent).toContain('21:15:00')
    el.remove()
  })

  it('timeline: the clock, the marks and the label', () => {
    setDisplayTz('America/Los_Angeles')
    expect(fmtClock(WINTER)).toBe('1:15 PM')
    const days = clockMarks(WINTER, WINTER + 3 * 86400000)
    expect(days.map((t) => fmtClock(t))).toEqual(['12:00 AM', '12:00 AM', '12:00 AM'])
    const evs = [{t: WINTER / 1000, phase: 'dev'}, {t: WINTER / 1000 + 3600, phase: 'end'}]
    const html = timelineHtml(timeSpans(evs, true, WINTER + 7200000), evs, null, true)
    expect(html).toContain('times in PT')
    expect(html).toContain('1:15 PM - 2:15 PM PT')
  })

  it('usage strip and merge queue tooltips', () => {
    const a = {name: 'x', windows: [{label: 'w', remaining: 1, unit: '%', reset_at: WINTER / 1000}]} as any
    expect(detailHtml(a)).toContain('resets Thu, Dec 17, 4:15 PM ET')
    setDisplayTz('UTC')
    expect(detailHtml(a)).toContain('9:15 PM UTC')
    expect(indicator({state: 'running', since: WINTER / 1000}, WINTER)?.title).toContain('(Dec 17, 2026, 9:15:00 PM UTC)')
  })

  it('merged chart: the bins and the tooltip', () => {
    const t = Date.UTC(2026, 11, 20, 1, 30) / 1000
    setDisplayTz('UTC')
    expect(zoneKey(t, 'day')).toBe('2026-12-20')
    const [b] = binsOf([], {unit: 'hour', from: t, to: t + 1})
    expect(tipHtml(b, new Map(), [])).toContain('Dec 20 01:00 UTC (none)')
  })

  it('merged chart: a zone with a half-hour offset has bins on its own hours and days', () => {
    setDisplayTz('Asia/Kolkata')
    const t = Date.UTC(2026, 11, 19, 19) / 1000   // Dec 20 00:30 in India
    expect(binStart(t, 'day')).toBe(t - HOUR / 2)
    expect(binStart(t, 'hour')).toBe(t - HOUR / 2)
    const merges = [{repo: 'a/b', n: 1, at: t - HOUR / 2 - 1}, {repo: 'a/b', n: 2, at: t}]
    const hours = binsOf(merges, {unit: 'hour', from: t - HOUR, to: t + HOUR})
    expect(hours.map((b) => [b.label, b.end - b.start, b.total])).toEqual(
      [['Dec 19 23:00', HOUR, 1], ['Dec 20 00:00', HOUR, 1], ['Dec 20 01:00', HOUR, 0]])
    const days = binsOf(merges, {unit: 'day', from: t - HOUR, to: t})
    expect(days.map((b) => [b.label, b.end - b.start, b.total])).toEqual([['Dec 19', 24 * HOUR, 1], ['Dec 20', 24 * HOUR, 1]])
  })

  it('labels a zone by its own short name', () => {
    expect(tzLabel(WINTER)).toBe('ET')
    setDisplayTz('Europe/London')
    expect([tzLabel(WINTER), tzLabel(SUMMER)]).toEqual(['GMT', 'GMT+1'])
  })
})
