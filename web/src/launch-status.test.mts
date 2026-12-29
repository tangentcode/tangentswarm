// The launcher status at the top of the page (tangentswarm #904).
import {readFileSync} from 'node:fs'
import {afterEach, describe, expect, it} from 'vitest'
import {DEFAULT_TZ, setDisplayTz} from './display-tz.ts'
import {heldHtml, launchIndicator, type HeldLaunch, type Launcher} from './launch-status.ts'
import {SHELL_HTML} from './shell.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')
const LOAD_WHY = 'load 5.5 on 4 cores (holds at 6.0)'
const room = (o = {}) => ({free: 3, why: '', live: 2, cap: 10, queued: 0, load: 1.25, cpus: 4, load_max: 6, ...o})
const row = (o: Partial<HeldLaunch> = {}): HeldLaunch => ({repo: 'acme/tool', issue: 7, title: 'Fix it', kind: 'issue',
  state: 'gate', reason: LOAD_WHY, why: LOAD_WHY, not_before: null, held_at: 1_800_000_000, ...o})
const draw = (l: Launcher | null | undefined) => {
  const el = document.createElement('div')
  el.innerHTML = heldHtml(l)
  return el
}
afterEach(() => setDisplayTz(DEFAULT_TZ))

describe('launchIndicator', () => {
  const cap = {free: 1, claudes: 7, max_claudes: 10}

  it('is only the active count when the launcher can start workers', () => {
    const s = launchIndicator({headroom: room(), held: [], error: ''}, cap)!
    expect(s.text).toBe('7/10 active')
    expect(s.cls).toBe('ls-ok')
    expect(s.title).toBe('The launcher can start 3 more workers now; 2 of 10 workers live; load 1.3 on 4 cores, holds at 6.0')
  })

  it('says in a word why no worker can start, with the reason in the tooltip', () => {
    const s = launchIndicator({headroom: room({free: 0, why: LOAD_WHY, queued: 1}), held: [row()], error: ''}, cap)!
    expect(s.text).toBe('7/10 active (load-limited)')
    expect(s.cls).toBe('ls-no')
    expect(s.title).toContain(`cannot start a worker now: ${LOAD_WHY}`)
    expect(s.title).toContain('1 queued to start')
    const word = (o: object) => launchIndicator({headroom: room({free: 0, ...o}), held: []}, cap)!.text
    expect(word({why: '5-minute load 6.1 on 4 cores (holds at 6.0)'})).toBe('7/10 active (load-limited)')
    expect(word({why: '9 live and 1 queued', live: 9, queued: 1})).toBe('7/10 active (full)')
    // the memory holds this one (launchstatus.short_why): it must not say load
    expect(word({why: 'worker memory or 5-minute load over the limit'})).toBe('7/10 active (no free start)')
    expect(word({why: 'cannot read the host memory and load (OSError: x)'})).toBe('7/10 active (no free start)')
  })

  it('takes the live workers of the launcher when the capacity has no count, else says unknown', () => {
    expect(launchIndicator({headroom: room(), held: []})!.text).toBe('2/10 active')
    expect(launchIndicator({headroom: room({live: null}), held: []})!.text).toBe('active: unknown')
  })

  it('says unknown for a part that could not be read, and never "nothing held"', () => {
    const s = launchIndicator({headroom: null, held: null, error: 'headroom: OSError: x'})!
    expect(s.text).toBe('active: unknown (launcher: unknown) (held launches: unknown)')
    expect(s.cls).toBe('ls-unknown')
    expect(s.title).toBe('headroom: OSError: x')
  })

  it('shows nothing with no data (an older server)', () => {
    expect(launchIndicator(undefined)).toBeNull()
    expect(launchIndicator(null)).toBeNull()
    expect(launchIndicator(undefined, cap)).toMatchObject({text: '7/10 active', cls: 'ls-unknown'})   // no color with no headroom
  })
})

describe('heldHtml', () => {
  it('is empty when nothing is held', () => {
    for (const l of [undefined, null, {}, {held: null}, {held: []}]) expect(heldHtml(l)).toBe('')
  })

  it('puts the launches with one reason in one group, each with its link', () => {
    const el = draw({held: [row(), row({issue: 9, kind: 'pr'}), row({repo: 'acme/other', reason: 'starts at the next retry'})]})
    const groups = [...el.querySelectorAll('.lh-group')].map((g) => g.textContent)
    expect(groups).toEqual([`Held: tool#7, tool#9 ${LOAD_WHY}`, 'Held: other#7 starts at the next retry'])
    expect([...el.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual([
      'https://github.com/acme/tool/issues/7', 'https://github.com/acme/tool/pull/9', 'https://github.com/acme/other/issues/7'])
  })

  it('shows the end of a backoff in the display time zone', () => {
    const l = {held: [row({state: 'backoff', reason: 'rate limit backoff', not_before: Date.UTC(2026, 11, 17, 21, 15) / 1000})]}
    expect(draw(l).textContent).toBe('Held: tool#7 rate limit backoff until Dec 17, 4:15 PM ET')
    setDisplayTz('America/Los_Angeles')
    expect(draw(l).textContent).toBe('Held: tool#7 rate limit backoff until Dec 17, 1:15 PM PT')
  })

  it('escapes the text of an issue and of an error', () => {
    const bad = '"><img src=x onerror=alert(1)>'
    const el = draw({held: [row({title: bad, why: bad, reason: bad})]})
    expect(el.querySelector('img')).toBeNull()
    expect(el.querySelector('a')!.title).toContain(bad)
    expect(el.textContent).toContain(bad)
  })
})

describe('the page', () => {
  it('has the held launches on the status line below the header, hidden until a launch is held', () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    expect(app.querySelector('#launch-status')).toBeNull()   // #962: no separate red or green line
    const line = app.querySelector('header')!.nextElementSibling as HTMLElement
    expect(line.id).toBe('status-line')
    const held = line.querySelector('#launch-held') as HTMLElement
    expect(held.hidden).toBe(true)
  })

  it('is painted on each snapshot and on a change of the time zone', () => {
    const main = src('./main.ts')
    expect(main).toMatch(/mqChanged\(\);\n\s*paintLaunch\(\);/)
    expect(main).toMatch(/onDisplayTz\(\(\) => \{[^}]*paintLaunch\(\);/)
  })
})
