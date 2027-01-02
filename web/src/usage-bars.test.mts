// tangentswarm #434: the bar math of the usage strip, and the <usage-strip> element.
import {describe, expect, it} from 'vitest'
import {barOf, clampPct, shortCount, usedPct} from './usage-bars.ts'
import './usage-strip.ts'

const pctWin = (label: string, remaining: number | null, extra = {}) =>
  ({label, remaining, limit: 100, unit: '%', reset_at: null, blocked: null, ...extra})
const ghWin = (key: string, remaining: number | null, limit: number | null) =>
  ({label: key === 'core' ? 'REST core' : 'GraphQL', key, remaining, limit, unit: 'calls', reset_at: 2000, blocked: null})

describe('usedPct', () => {
  it('is the used share of the limit', () => {
    expect(usedPct(pctWin('5-hour', 58))).toBe(42)
    expect(usedPct(ghWin('core', 1250, 5000))).toBe(75)
    expect(usedPct(ghWin('graphql', 4000, 5000))).toBeCloseTo(20)
  })
  it('counts a % window with no limit against 100', () => {
    expect(usedPct({...pctWin('x', 30), limit: null})).toBe(70)
  })
  it('is null when a number is missing: no guess', () => {
    expect(usedPct(pctWin('x', null))).toBeNull()
    expect(usedPct(ghWin('graphql', 3000, null))).toBeNull()   // the stale minbot reading has no limit
    expect(usedPct(ghWin('core', 10, 0))).toBeNull()
  })
  it('keeps an over-quota share, and the width is clamped', () => {
    expect(usedPct(pctWin('x', -20))).toBe(120)
    expect(clampPct(120)).toBe(100)
    expect(clampPct(-5)).toBe(0)
  })
})

describe('barOf', () => {
  it('shows the window nearest its limit as one line', () => {
    const b = barOf({name: 'Claude Code (swarm Claudes)', short: 'Claude', windows: [pctWin('5-hour', 80), pctWin('weekly', 35)]})
    expect(b.label).toBe('Claude')
    expect(b.lines).toHaveLength(1)
    expect(b.lines[0]).toMatchObject({label: 'weekly', pct: 65, used: 65, shade: 'main'})
    expect(b.text).toBe('65%')
    expect(b.unknown).toBe(false)
  })

  it('normalizes the two GitHub limits to 100% each, the smaller one in front', () => {
    // REST core 1,000 of 5,000 used (20%), GraphQL 4,500 of 5,000 used (90%)
    const b = barOf({name: 'GitHub: gh login', short: 'GitHub', windows: [ghWin('core', 4000, 5000), ghWin('graphql', 500, 5000)]})
    expect(b.lines.map((l) => [l.shade, l.pct])).toEqual([['graphql', 90], ['core', 20]])
    // the last line is drawn last, so on top: it is the smaller one
    expect(b.lines[b.lines.length - 1].pct).toBeLessThan(b.lines[0].pct)
    expect(b.text).toBe('20% / 90%')
  })

  it('normalizes each GitHub line to its own limit', () => {
    // same calls used (2,500), different limits: 50% and 25%
    const b = barOf({name: 'GitHub: app', windows: [ghWin('core', 2500, 5000), ghWin('graphql', 7500, 10000)]})
    expect(b.lines.map((l) => [l.shade, l.pct])).toEqual([['core', 50], ['graphql', 25]])
  })

  it('keeps one GitHub line when the other has no number', () => {
    const b = barOf({name: 'GitHub: app', windows: [ghWin('graphql', 1000, 5000), ghWin('core', null, 5000)]})
    expect(b.lines.map((l) => l.shade)).toEqual(['graphql'])
    expect(b.text).toBe('80%')
  })

  it('is an unknown outline when no window has a number', () => {
    for (const a of [
      {name: 'Grok', short: 'Grok', status: 'unknown', windows: []},
      {name: 'Muse', windows: [pctWin('x', null)]},
      {name: 'GitHub: app', windows: [ghWin('graphql', 3000, null)]},
    ]) {
      const b = barOf(a)
      expect(b.unknown).toBe(true)
      expect(b.lines).toEqual([])
      expect(b.text).toBe('unknown')
    }
  })

  it('marks a bar at or over its limit blocked', () => {
    expect(barOf({name: 'x', windows: [pctWin('w', 0)]}).blocked).toBe(true)
    expect(barOf({name: 'x', windows: [pctWin('w', 1)]}).blocked).toBe(false)
    expect(barOf({name: 'x', blocked: true, windows: []}).blocked).toBe(true)
  })
})

// Muse with no subscription data (tangentswarm #1077)
const tok = (input: number, cached: number, output: number) => ({input, cached, output, total: input + output})
const museTokens = (week = tok(0, 0, 0)) => ({
  last_activity_at: Date.UTC(2026, 11, 22, 22, 21) / 1000, windows: [
    {label: '5-hour', ...tok(0, 0, 0), models: []},
    {label: '7-day', ...week, models: []},
    {label: '30-day', ...tok(34196898, 31700000, 123000), models: [{model: 'muse-wonder-1.0', ...tok(34000000, 31700000, 120000)}, {model: null, ...tok(196898, 0, 3000)}]},
  ]})
const museAccount = (extra = {}) => ({name: 'Muse (muse CLI)', short: 'Muse', windows: [], tokens: museTokens(),
  reason: 'subscription percentage unavailable; no usage data (server_sent_no_usage)', ...extra})

describe('Muse token counts (#1077)', () => {
  it('is the 7-day count, with no line and not unknown', () => {
    expect(barOf(museAccount())).toMatchObject({text: '0 tokens / 7d', tokens: true, unknown: false, blocked: false, lines: []})
    expect(barOf(museAccount({tokens: museTokens(tok(1200000, 0, 34000))})).text).toBe('1.2M tokens / 7d')
    expect([0, 950, 12345].map(shortCount)).toEqual(['0', '950', '12.3K'])
  })
  it('gives way to a percentage, and is unknown with no 7-day count', () => {
    expect(barOf(museAccount({windows: [pctWin('5-hour', 88), pctWin('7-day', 45)]}))).toMatchObject({text: '55%', tokens: false})
    expect(barOf(museAccount({tokens: undefined}))).toMatchObject({text: 'unknown', unknown: true, tokens: false})
  })
  it('draws no bar, and its detail has the windows, the models, the last activity in ET and the note', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update({ok: true, generated_at: 1, accounts: [museAccount()]})
    const b = el.querySelector('button.ubar')
    expect(b.textContent).toBe('Muse0 tokens / 7d')
    expect(b.querySelector('.utrack')).toBeNull()
    expect(b.classList.contains('unknown')).toBe(false)
    b.click()
    const rows = [...el.querySelectorAll('.udw')].map((d: any) => d.textContent)
    expect(rows.slice(0, 2)).toEqual(['5-hour0 tokensinput 0 (cached 0), output 0', '7-day0 tokensinput 0 (cached 0), output 0'])
    expect(rows[2]).toBe('30-day34,319,898 tokensinput 34,196,898 (cached 31,700,000), output 123,000')
    expect(rows[3]).toContain('muse-wonder-1.0')
    expect(rows[4]).toContain('model not recorded')
    const text = el.querySelector('.udetail').textContent
    expect(text).toMatch(/last activity: Tue, Dec 22.*5:21.PM (ET|EST)/)
    expect(text).toContain('subscription percentage unavailable')
    expect(text).not.toContain('too low')
    el.update({ok: true, generated_at: 2, accounts: [museAccount({tokens: {...museTokens(), unreadable: 2, last_activity_at: null}})]})
    expect(el.querySelector('.udetail').textContent).toContain('could not read 2 logs')
    expect(el.querySelector('.udetail').textContent).toContain('last activity: none recorded')
    el.remove()
  })
})

describe('<usage-strip>', () => {
  const answer = (t: number, grokLeft: number | null) => ({
    ok: true, generated_at: t, accounts: [
      {name: 'Grok (Grok Bot account)', short: 'Grok', plan: 'SuperGrok', source: 'pushed', windows: grokLeft === null ? [] : [pctWin('usage', grokLeft, {reset_at: 2000})]},
      {name: 'GitHub: gh login', short: 'GitHub', source: 'gh', windows: [ghWin('core', 4000, 5000), ghWin('graphql', 500, 5000)]},
      {name: 'Muse (muse CLI)', short: 'Muse', reason: 'no usage data (server_sent_no_usage)', source: 'muse', windows: []},
    ]})

  it('draws one tiny bar per account, the fills from numbers, and the unknown outline', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update(answer(100, 70))
    const bars = el.querySelectorAll('button.ubar')
    expect(bars).toHaveLength(3)
    expect(bars[0].textContent).toContain('Grok')
    expect((bars[0].querySelector('.ufill') as HTMLElement).style.width).toBe('30.0%')
    const gh = [...bars[1].querySelectorAll('.ufill')].map((f: any) => [f.className, f.style.width])
    expect(gh).toEqual([['ufill u-graphql', '90.0%'], ['ufill u-core', '20.0%']])
    expect(bars[2].classList.contains('unknown')).toBe(true)
    expect(bars[2].querySelectorAll('.ufill')).toHaveLength(0)
    expect(bars[2].textContent).toContain('unknown')
    el.remove()
  })

  it('hides the strip when no account is configured, and shows it again for a newer answer (#659)', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update({ok: true, generated_at: 100, accounts: []})
    expect(el.querySelectorAll('button.ubar')).toHaveLength(0)
    expect(el.style.display).toBe('none')
    el.fail('HTTP 502')
    expect(el.style.display).toBe('')
    expect(el.textContent).toContain('HTTP 502')
    el.update(answer(200, 70))
    expect(el.style.display).toBe('')
    expect(el.querySelectorAll('button.ubar')).toHaveLength(3)
    el.remove()
  })

  it('opens the detail on a click, closes it on a second click, and drops an older answer', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update(answer(100, 70))
    expect(el.querySelector('.udetail')).toBeNull()
    el.querySelector('button.ubar[data-i="0"]').click()
    expect(el.openAccount).toBe('Grok (Grok Bot account)')
    expect(el.querySelector('.udetail').textContent).toContain('plan SuperGrok')
    expect(el.querySelector('.udetail').textContent).toContain('source: pushed')
    el.update(answer(50, 10))   // a late HTTP answer after a newer push
    expect((el.querySelector('.ufill') as HTMLElement).style.width).toBe('30.0%')
    el.update(answer(200, null))  // the detail stays open across a live update
    expect(el.querySelector('.udetail')).not.toBeNull()
    expect(el.querySelector('button.ubar').classList.contains('unknown')).toBe(true)
    el.querySelector('button.ubar[data-i="0"]').click()
    expect(el.querySelector('.udetail')).toBeNull()
    el.querySelector('button.ubar[data-i="2"]').click()
    expect(el.querySelector('.udetail').textContent).toContain('server_sent_no_usage')
    el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))
    expect(el.querySelector('.udetail')).toBeNull()
    el.remove()
  })

  it('keeps the focus on the bar across a click, a live update and Escape (Codex on #438)', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update(answer(100, 70))
    const focused = () => (document.activeElement as HTMLElement | null)?.dataset?.name
    el.querySelector('button.ubar[data-i="1"]').focus()
    el.querySelector('button.ubar[data-i="1"]').click()             // open: the buttons are new
    expect(el.openAccount).toBe('GitHub: gh login')
    expect(focused()).toBe('GitHub: gh login')
    el.update(answer(200, 50))                                       // a live push redraws
    expect(focused()).toBe('GitHub: gh login')
    document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))
    expect(el.querySelector('.udetail')).toBeNull()
    expect(focused()).toBe('GitHub: gh login')
    el.remove()
  })

  it('closes the detail on Escape when the focus is elsewhere on the page', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update(answer(100, 70))
    el.querySelector('button.ubar[data-i="0"]').click()
    ;(document.activeElement as HTMLElement | null)?.blur()
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))
    expect(el.querySelector('.udetail')).toBeNull()
    el.remove()
  })

  it('shows the used share, the reset in ET and the read time of each Codex window (#1076)', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    const reset = Date.UTC(2027, 0, 8, 1, 7) / 1000
    el.update({ok: true, generated_at: 1, accounts: [{name: 'Codex CLI (local)', short: 'Codex', plan: 'prolite', source: 'wham/usage',
      as_of: Date.UTC(2027, 0, 2, 18, 45) / 1000, reason: 'the 5-hour window reset after the last reading',
      windows: [pctWin('5-hour', null), pctWin('weekly', 94, {reset_at: reset})]}]})
    expect(el.querySelector('.upct').textContent).toBe('6%')
    el.querySelector('button.ubar').click()
    const rows = [...el.querySelectorAll('.udw')].map((d: any) => d.textContent)
    expect(rows[0]).toBe('5-hourunknown')
    expect(rows[1]).toContain('weekly6% used, 94% left')
    expect(rows[1]).toMatch(/resets Thu, Jan 7.*8:07.PM (ET|EST)/)
    const text = el.querySelector('.udetail').textContent
    expect(text).toContain('plan prolite')
    expect(text).toMatch(/source: wham\/usage · as of Sat, Jan 2.*1:45.PM (ET|EST)/)
    el.remove()
  })

  it('escapes the text of an answer', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update({ok: true, generated_at: 1, accounts: [{name: '<img src=x>', short: '<b>x</b>', windows: []}]})
    expect(el.querySelector('img')).toBeNull()
    expect(el.querySelector('b')).toBeNull()
    el.remove()
  })
})
