// The list of the merged PRs by board, opened from the merged-PRs chart (tangentswarm #1074).
import {readFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {afterEach, beforeEach, describe, expect, it} from 'vitest'
import {createMergedHistory, type HistoryData, type MergedPr} from './merged-history.ts'
import type {MergedChart} from './merged-chart.ts'
import './merged-chart.ts'
import {SHELL_HTML} from './shell.ts'

const NOW = Date.UTC(2027, 0, 2, 19) / 1000   // Jan 2, 2027, 2:00 PM ET
const DAY = 86400
const boards = [{key: 'o/4', label: 'mn', name: 'Platform Work'}, {key: 'o/6', label: 'meth', name: 'Methodology'}]
const pr = (n: number, ago: number, board: string | null, more: Partial<MergedPr> = {}): MergedPr =>
  ({repo: 'o/app', n, at: NOW - ago, title: `PR ${n}`, board, closes: [], ...more})
const answer = (prs: MergedPr[], at = NOW): HistoryData => ({ok: true, generated_at: at, boards, prs})

const src = (f: string) => readFileSync(resolve(import.meta.dirname, f), 'utf8')
const $ = (q: string) => document.querySelector(q) as HTMLElement
const text = (q: string) => $(q).textContent!.replace(/\s+/g, ' ').trim()
const tick = () => new Promise((r) => setTimeout(r, 0))
const escape = () => document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))

let days: number
let covered: boolean
let reply: () => unknown
let reads: number
let head: Element | null
let list: ReturnType<typeof createMergedHistory>
let chart: MergedChart

beforeEach(() => {
  localStorage.clear()
  days = 7; covered = false; reads = 0; head = null
  document.body.innerHTML = `<div id="app">${SHELL_HTML}</div>`
  chart = $('#merged-chart') as MergedChart
  chart.update({ok: true, generated_at: NOW, since: NOW - 90 * DAY, merges: [{repo: 'o/app', n: 1, at: NOW - 60}]})
  list = createMergedHistory($('#app'), {
    fetch: async () => { reads++; return new Response(JSON.stringify(reply())) },
    days: () => days,
    covered: () => covered,
    below: () => head,
    onToggle: (open) => chart.setHistoryOpen(open),
    opener: () => chart.querySelector('[data-act="history"]'),
  })
  chart.addEventListener('merged-history', () => list.toggle())
})
afterEach(() => { list.close() })

const total = () => chart.querySelector('.mc-total') as HTMLElement
async function openWith(prs: MergedPr[]) {
  reply = () => answer(prs)
  total().click()
  await tick()
}

describe('the list of the merged PRs', () => {
  it('opens from the merged count, by board, with the title, the link, the ET time and the ticket', async () => {
    expect($('#merged-history').hidden).toBe(true)
    await openWith([
      pr(1, 3600, 'o/6', {title: 'Fix <b>it</b>', closes: [{ref: 'o/app#9', title: 'The bug'}, {ref: 'o/lib#3'}]}),
      pr(2, 2 * 3600, 'o/4'), pr(3, 60, 'o/4'), pr(4, 60, null),
    ])
    expect($('#merged-history').hidden).toBe(false)
    expect(total().getAttribute('aria-expanded')).toBe('true')
    expect([...document.querySelectorAll('.mh-board h3')].map((h) => h.textContent)).toEqual(['mn Platform Work 2', 'meth Methodology 1', 'No board 1'])
    const [four, six] = [...document.querySelectorAll('.mh-board')]
    expect([...four.querySelectorAll('li > div:first-child')].map((x) => x.textContent)).toEqual(['PR 3', 'PR 2'])   // newest first
    expect(six.querySelector('b')).toBeNull()
    expect(six.querySelector('li')!.textContent).toBe('Fix <b>it</b>app#1 \u00b7 merged Jan 2, 1:00 PM ET \u00b7 closed app#9, lib#3')
    expect([...six.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual([
      'https://github.com/o/app/pull/1', 'https://github.com/o/app/issues/9', 'https://github.com/o/lib/issues/3'])
    expect(four.querySelector('li')!.textContent).toContain('closed no ticket')
  })

  it('follows the day dropdown and names its own range, with no new read', async () => {
    await openWith([pr(1, 3600, 'o/4'), pr(2, 2 * DAY, 'o/4'), pr(3, 10 * DAY, 'o/6')])
    expect(text('#mh-count')).toBe('2 PRs merged in the last 7 days')
    expect(text('#mh-range')).toBe('Dec 26, 2:00 PM ET to Jan 2, 2:00 PM ET')
    days = 14
    list.draw()
    expect(text('#mh-count')).toBe('3 PRs merged in the last 14 days')
    days = 1
    list.draw()
    expect(text('#mh-count')).toBe('1 PR merged in the last day')
    expect(document.querySelectorAll('.mh-board')).toHaveLength(1)
    expect(reads).toBe(1)
    // main.ts gives it the Done window, and draws it on each change, here or in another tab
    const main = src('main.ts')
    expect(main).toContain('days: () => tableOpts.doneDays,')
    expect(main.match(/mergedHistory\.draw\(\);/g)).toHaveLength(2)
  })

  it('says so when nothing was merged in the range', async () => {
    await openWith([pr(1, 10 * DAY, 'o/4')])
    expect(text('#mh-count')).toBe('0 PRs merged in the last 7 days')
    expect(text('#mh-body')).toBe('No PRs merged in the last 7 days.')
  })

  it('closes with a second click, the close button and Escape, and gives the focus back', async () => {
    await openWith([pr(1, 60, 'o/4')])
    total().click()
    expect(list.isOpen()).toBe(false)
    for (const close of [() => $('#mh-close').click(), escape]) {
      total().click()
      expect($('#merged-history').contains(document.activeElement)).toBe(true)
      close()
      expect(list.isOpen()).toBe(false)
      expect(document.activeElement).toBe(total())
      expect(total().getAttribute('aria-expanded')).toBe('false')
    }
  })

  it('leaves Escape to what is over it, and takes it from no one while closed', async () => {
    let others = 0
    const count = (e: Event) => { if ((e as KeyboardEvent).key === 'Escape') others++ }
    document.addEventListener('keydown', count)
    escape()
    await openWith([])
    covered = true
    escape()
    expect([others, list.isOpen()]).toEqual([2, true])
    covered = false
    escape()
    expect([others, list.isOpen()]).toEqual([2, false])
    document.removeEventListener('keydown', count)
  })

  it('reads only while open, keeps the list on a failed read, and ignores an older answer', async () => {
    await list.refresh()
    expect(reads).toBe(0)
    await openWith([pr(1, 60, 'o/4')])
    reply = () => ({ok: false, error: 'events DB: locked'})
    await list.refresh()
    expect(text('#mh-count')).toContain('1 PR ')
    expect(text('#mh-range')).toContain('could not refresh: events DB: locked')
    reply = () => answer([], NOW - 60)
    await list.refresh()
    expect(text('#mh-count')).toContain('1 PR ')
    expect(text('#mh-range')).not.toContain('could not refresh')
    reply = () => answer([pr(1, 60, 'o/4'), pr(2, 0, 'o/4')], NOW + 60)
    await list.refresh()
    expect(text('#mh-count')).toContain('2 PRs ')
  })

  it('shows a failed first read', async () => {
    reply = () => ({ok: false, error: 'events DB: locked'})
    total().click()
    await tick()
    expect(text('#mh-body')).toBe('Could not load the merged PRs: events DB: locked')
  })

  it('starts under the table head, so it does not cover the day dropdown (#1070)', async () => {
    const box = (e: Element, r: object) => { e.getBoundingClientRect = () => r as DOMRect }
    head = document.createElement('div')
    box(head, {bottom: 242})
    box($('.mh-anchor'), {top: 129})
    await openWith([])
    expect($('#merged-history').style.getPropertyValue('--mh-top')).toBe('113px')
    head = null   // another view
    list.place()
    expect($('#merged-history').style.getPropertyValue('--mh-top')).toBe('0px')
  })

  it('takes no room in the page, and the button has the box of the plain text', () => {
    const css = src('style.css')
    expect(css).toMatch(/\.mh-anchor \{ position: relative; height: 0; \}/)
    expect(css).toMatch(/\.mh-panel \{ position: absolute;/)
    expect(css).toMatch(/button\.mc-total \{ margin: 0; padding: 0; border: 0; background: none; font: inherit;/)
  })
})
