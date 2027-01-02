// @vitest-environment node
// tangentswarm #664: the stopwatch column of the Table view (the time since the last real touch,
// in a flow heat color) and the event history popup of a row.
import {describe, expect, it} from 'vitest'
import {fmtStamp} from './display-tz.ts'
import {AGE_TIP, CREATED_TIP, HEAT, ageCell, buildTable, clickSort, createdCell, DEFAULT_OPTS, sortRows, fmtAge, fmtAgo, heatOf, historyHtml, lastTouch, latestRequest, rowKeys, rowEvents, tableHtml, tableRows, type HistEvent, type Row} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const MIN = 60000
const HOUR = 60 * MIN
const DAY = 24 * HOUR
const NOW = Date.parse('2026-12-17T12:00:00Z')
const R = 'tangentcode/tangentswarm'

const issue = (repo: string, number: number, status: string, extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo, number, status, title: `issue ${number}`, url: `https://github.com/${repo}/issues/${number}`, state: 'OPEN', labels: [], ...extra})
const pr = (repo: string, number: number, status: string, closes: string[], extra: Record<string, unknown> = {}) =>
  ({kind: 'pr', repo, number, status, title: `pr ${number}`, url: `https://github.com/${repo}/pull/${number}`, state: 'OPEN', draft: false, labels: [], closes, ...extra})
const board = (cards: unknown[]): Board => ({number: 6, key: 'tangentcode/6', owner: 'tangentcode', label: 'meth', title: 'Methodology',
  columns: ['Backlog', 'In Progress', 'Auto Review', 'Done'], cards} as Board)
const rowOf = (cards: unknown[], n: number): Row => tableRows([board(cards)], () => true, 7, NOW).find((r) => r.number === n)!
const s = (ms: number) => ms / 1000   // epoch seconds, as the server sends them

describe('fmtAge', () => {
  it('gives a compact age of at most 3 characters', () => {
    const cases: [number, string][] = [
      [0, '<1m'], [59 * 1000, '<1m'], [MIN, '1m'], [12 * MIN + 30000, '12m'], [59 * MIN, '59m'],
      [HOUR, '1h'], [5 * HOUR + 59 * MIN, '5h'], [23 * HOUR, '23h'], [DAY, '1d'], [3 * DAY + HOUR, '3d'],
      [98 * DAY, '98d'], [99 * DAY - 1, '98d'], [99 * DAY, 'old'], [400 * DAY, 'old'], [Infinity, 'old'], [-5000, '<1m'], [NaN, '<1m'],
    ]
    for (const [ms, want] of cases) {
      expect(fmtAge(ms), String(ms)).toBe(want)
      expect(fmtAge(ms).length).toBeLessThanOrEqual(3)
    }
  })
})

describe('fmtAgo', () => {
  it('gives the real number of days, also when the label is old (#932)', () => {
    const cases: [number, string][] = [[-5000, '<1m ago'], [5 * HOUR, '5h ago'], [98 * DAY, '98d ago'], [99 * DAY, '99d ago'], [400 * DAY, '400d ago']]
    for (const [ms, want] of cases) expect(fmtAgo(ms), String(ms)).toBe(want)
  })
})

// tangentswarm #932: the label is old from 99 days, and the sorts use the real times.
describe('rows of 99 days and older', () => {
  const ago = (ms: number) => new Date(NOW - ms).toISOString()
  // The ID order (1, 2, 3, 4) is not the age order, so a tie on the label gives a wrong order.
  const ages: Record<number, number> = {1: 200 * DAY, 2: 400 * DAY, 3: 100 * DAY, 4: 3 * DAY}
  const cards = Object.entries(ages).map(([n, ms]) => issue(R, Number(n), 'Backlog', {created: ago(ms)}))
  const touched = Object.fromEntries(Object.entries(ages).map(([n, ms]) => [`${R}#${n}`, s(NOW - ms)]))
  const nums = (sort: 'created' | 'age', rev: boolean) =>
    buildTable([board(cards)], 'all', false, {now: NOW, sort, rev, touched}).groups.flatMap((g) => g.rows.map((r) => r.number))

  it('shows old in both age cells, with the real age in the tooltip', () => {
    const r = rowOf(cards, 2)
    expect(createdCell(r, NOW)).toMatch(/^<span class="cage age-stuck" title="created 400d ago \([^"]*">old<\/span>$/)
    expect(ageCell(r, touched, NOW)).toMatch(/title="last real touch 400d ago \([^"]*">old<\/span>$/)
  })

  it('shows the real age of an old event in the history', () => {
    const h = historyHtml(rowOf(cards, 2), [{ref: `${R}#2`, t: s(NOW - 400 * DAY), what: 'opened', touch: true}], NOW)
    expect(h).toContain('400d ago')
    expect(h).not.toContain('old ago')
  })

  it.each(['created', 'age'] as const)('sorts by %s with the real time, in both directions', (sort) => {
    expect(nums(sort, false)).toEqual([4, 3, 1, 2])
    expect(nums(sort, true)).toEqual([2, 1, 3, 4])
  })
})

describe('heatOf', () => {
  it('steps from green to red at the thresholds', () => {
    const cases: [number, string][] = [
      [0, 'fresh'], [HEAT.fresh, 'fresh'], [HEAT.fresh + 1, 'warm'], [HEAT.warm, 'warm'], [HEAT.warm + 1, 'slow'],
      [HOUR, 'slow'], [HEAT.stuck - 1, 'slow'], [HEAT.stuck, 'stuck'], [3 * DAY, 'stuck'],
    ]
    for (const [ms, want] of cases) expect(heatOf(ms), String(ms)).toBe(want)
  })

  it('keeps the thresholds in order: fresh < warm < stuck', () => {
    expect(HEAT.fresh).toBeLessThan(HEAT.warm)
    expect(HEAT.warm).toBeLessThan(HEAT.stuck)
  })
})

describe('lastTouch', () => {
  const cards = [issue(R, 664, 'In Progress', {moved: new Date(NOW - 3 * HOUR).toISOString()}),
    pr(R, 668, 'Auto Review', [`${R}#664`], {moved: new Date(NOW - 2 * HOUR).toISOString()})]

  it('takes the newest touch of the issue and its linked PRs', () => {
    const r = rowOf(cards, 664)
    expect(lastTouch(r, {[`${R}#664`]: s(NOW - HOUR), [`${R}#668`]: s(NOW - 10 * MIN)})).toBe(NOW - 10 * MIN)
  })

  it('does not use the card moved time: it is the item updatedAt, which a field edit changes (Codex P2)', () => {
    const r = rowOf(cards, 664)
    expect(r.moved).toBe(NOW - 2 * HOUR)
    expect(lastTouch(r, {})).toBe(0)
    expect(lastTouch(r, null)).toBe(0)
    expect(lastTouch(r, {[`${R}#664`]: s(NOW - 5 * HOUR)})).toBe(NOW - 5 * HOUR)
  })

  it('does not take the touch of the same number in another repo', () => {
    const r = rowOf([issue(R, 664, 'In Progress')], 664)
    expect(lastTouch(r, {'tangentcode/platform#664': s(NOW - MIN)})).toBe(0)
  })

  it('ignores a bad value and a key of the prototype', () => {
    const r = rowOf([issue(R, 664, 'In Progress')], 664)
    expect(lastTouch(r, {[`${R}#664`]: 'x' as unknown as number})).toBe(0)
    expect(lastTouch(r, Object.create({[`${R}#664`]: s(NOW)}))).toBe(0)
  })

  it('does not take the card update time: an edit by a bot is not a touch', () => {
    const r = rowOf([issue(R, 664, 'In Progress', {updated: new Date(NOW - MIN).toISOString()})], 664)
    expect(lastTouch(r, {})).toBe(0)
  })
})

describe('ageCell', () => {
  it('shows the age in its heat class and a tooltip', () => {
    const r = rowOf([issue(R, 1, 'In Progress')], 1)
    const at = (ms: number) => ageCell(r, {[`${R}#1`]: s(NOW - ms)}, NOW)
    expect(at(2 * MIN)).toMatch(/^<span class="age age-fresh clickable" title="last real touch 2m ago[^"]*">2m<\/span>$/)
    expect(at(20 * MIN)).toContain('age-warm')
    expect(at(HOUR)).toContain('age-slow')
    expect(at(3 * HOUR)).toMatch(/age-stuck[^>]*>3h</)
  })

  it('shows a check mark on a done row, in a muted color', () => {
    const r = rowOf([issue(R, 2, 'Done', {state: 'CLOSED', closed: new Date(NOW - DAY).toISOString()})], 2)
    expect(r.done).toBe(true)
    expect(ageCell(r, {[`${R}#2`]: s(NOW - MIN)}, NOW)).toBe('<span class="age age-done" title="done">\u2713</span>')
  })

  it('shows - when no touch is known', () => {
    const r = rowOf([issue(R, 3, 'In Progress')], 3)
    expect(ageCell(r, {}, NOW)).toMatch(/class="age age-none clickable"[^>]*>-</)
    expect(ageCell(r, null, NOW)).toContain('loading')
  })
})

describe('the stopwatch column in the table', () => {
  it('has a stopwatch head with a tooltip and one age cell per row, after the ID', () => {
    const b = board([issue(R, 1, 'In Progress'), issue(R, 2, 'Backlog')])
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW}), undefined, null, {[`${R}#1`]: s(NOW - 40 * MIN)}, NOW)
    // a sort head since #717: its tooltip says the sort, then AGE_TIP
    expect(h).toMatch(/<span class="age sortable" data-sort="age" title="sort by [^"]*">\u23f1<\/span>/)
    expect(h).toContain(`. ${AGE_TIP}">\u23f1</span>`)
    expect(h.match(/<span class="age age-/g)).toHaveLength(2)
    expect(h).toMatch(/<td class="t tid"><span class="id mono">.*?<\/span><\/td><td class="t tn"><span class="cage [^>]*>[^<]*<\/span><\/td><td class="t tn"><span class="age age-slow clickable"[^>]*>40m<\/span><\/td><td class="t tn"><span class="wk">/)
  })

  it('makes the lane and note rows span the new column too', () => {
    const b = board([issue(R, 1, 'In Progress')])
    const t = buildTable([b], 'all', true, {now: NOW})
    const h = tableHtml(t)
    expect(h).toContain(`<td colspan="${t.columns.length + 5}">`)   // + ID, hourglass, stopwatch, worker icon, title (#1070)
  })
})

describe('rowEvents and historyHtml', () => {
  const cards = [issue(R, 664, 'In Progress'), pr(R, 668, 'Auto Review', [`${R}#664`])]
  const ev = (ref: string, t: number, extra: Partial<HistEvent> = {}): HistEvent =>
    ({ref, t: s(t), at: new Date(t).toISOString(), what: `event of ${ref}`, response: 'handled', touch: true, ...extra})

  it('keeps only the events of the issue and its linked PRs, oldest first', () => {
    const r = rowOf(cards, 664)
    const evs = [ev(`${R}#668`, NOW - MIN), ev('tangentcode/platform#664', NOW - 2 * MIN), ev(`${R}#664`, NOW - HOUR),
      ev(`${R}#669`, NOW - 3 * MIN), ev(`TangentCode/TangentSwarm#664`, NOW - 5 * MIN)]
    expect(rowEvents(r, evs).map((e) => [e.ref, e.t])).toEqual([
      [`${R}#664`, s(NOW - HOUR)], ['TangentCode/TangentSwarm#664', s(NOW - 5 * MIN)], [`${R}#668`, s(NOW - MIN)]])
  })

  it('lists the events newest first and mutes the ones that do not reset the stopwatch', () => {
    const r = rowOf(cards, 664)
    const h = historyHtml(r, [ev(`${R}#664`, NOW - HOUR), ev(`${R}#668`, NOW - MIN, {touch: false, what: 'check run'})], NOW)
    expect(h).toContain('role="dialog"')
    expect(h).toContain('meth-664')
    const items = [...h.matchAll(/<li class="([^"]*)"/g)].map((m) => m[1])
    expect(items).toEqual(['hitem noise', 'hitem'])
    expect(h.indexOf('check run')).toBeLessThan(h.indexOf(`event of ${R}#664`))
    expect(h).toContain('1h ago')
  })

  it('escapes the event text and links only to GitHub', () => {
    const r = rowOf(cards, 664)
    const h = historyHtml(r, [ev(`${R}#664`, NOW, {what: '<b>x</b>', text: '<script>', url: 'javascript:alert(1)'}),
      ev(`${R}#668`, NOW, {what: 'ok', url: 'https://github.com/tangentcode/tangentswarm/pull/668'})], NOW)
    expect(h).not.toContain('<b>x</b>')
    expect(h).not.toContain('<script>')
    expect(h).not.toContain('javascript:')
    expect(h).toContain('href="https://github.com/tangentcode/tangentswarm/pull/668"')
  })

  it('shows loading, an error, and an empty list', () => {
    const r = rowOf(cards, 664)
    expect(historyHtml(r, 'loading')).toContain('loading')
    expect(historyHtml(r, {error: 'busy <x>'})).toContain('busy &lt;x&gt;')
    expect(historyHtml(r, [ev('tangentcode/platform#664', NOW)])).toContain('No events')
  })
})

describe('latestRequest', () => {
  it('draws only the answer of the newest request: a slow answer of an earlier row is stale', () => {
    const h = latestRequest()
    const a = h.start('row-a')
    const b = h.start('row-b')
    expect(h.isCurrent(a, 'row-a')).toBe(false)   // row A's answer comes in after the click on row B
    expect(h.isCurrent(b, 'row-b')).toBe(true)
    expect(h.key).toBe('row-b')
  })

  it('makes every answer stale after a close, also a second click on the same row', () => {
    const h = latestRequest()
    const a = h.start('row-a')
    h.stop()
    expect(h.isCurrent(a, 'row-a')).toBe(false)
    expect(h.key).toBeNull()
    const a2 = h.start('row-a')
    expect(h.isCurrent(a, 'row-a')).toBe(false)
    expect(h.isCurrent(a2, 'row-a')).toBe(true)
  })
})

describe('board item keys (a Status move by hand, Codex P2)', () => {
  const cards = [issue(R, 664, 'In Progress', {id: 'PVTI_issue'}), pr(R, 668, 'Auto Review', [`${R}#664`], {id: 'PVTI_pr'}),
    issue(R, 700, 'Backlog', {id: 'PVTI_other'})]

  it('gives a row the item ids of its card and its linked PR cards', () => {
    const r = rowOf(cards, 664)
    expect(r.items).toEqual(['PVTI_issue', 'PVTI_pr'])
    expect(rowKeys(r)).toEqual([`${R}#664`, `${R}#668`, 'item:PVTI_issue', 'item:PVTI_pr'])
  })

  it('takes the touch of a board item move of the issue or a linked PR', () => {
    const r = rowOf(cards, 664)
    expect(lastTouch(r, {[`${R}#664`]: s(NOW - HOUR), 'item:PVTI_pr': s(NOW - 2 * MIN)})).toBe(NOW - 2 * MIN)
    expect(lastTouch(r, {[`${R}#664`]: s(NOW - HOUR), 'item:PVTI_other': s(NOW - MIN)})).toBe(NOW - HOUR)
  })

  it('matches an item id only in its own case', () => {
    const r = rowOf(cards, 664)
    expect(lastTouch(r, {'item:pvti_issue': s(NOW - MIN)})).toBe(0)
    const evs: HistEvent[] = [{ref: 'item:PVTI_issue', t: s(NOW - MIN), what: 'moved a board card to Active', touch: true},
      {ref: 'item:pvti_issue', t: s(NOW), touch: true}, {ref: 'item:PVTI_other', t: s(NOW), touch: true}]
    expect(rowEvents(r, evs).map((e) => e.ref)).toEqual(['item:PVTI_issue'])
    expect(historyHtml(r, evs, NOW)).toContain('<span class="href mono">card</span>')
  })
})

// tangentswarm #812: the hourglass column, the age of the ticket (now - created), left of the stopwatch.
describe('createdCell', () => {
  const made = (ms: number) => ({created: new Date(NOW - ms).toISOString()})

  it('shows the age since creation in the heat colors of the stopwatch', () => {
    const cases: [number, string, string][] = [
      [2 * MIN, 'fresh', '2m'], [20 * MIN, 'warm', '20m'], [HOUR, 'slow', '1h'], [3 * DAY, 'stuck', '3d'],
    ]
    for (const [ms, heat, txt] of cases) {
      const r = rowOf([issue(R, 1, 'In Progress', made(ms))], 1)
      expect(r.created).toBe(NOW - ms)
      const c = createdCell(r, NOW)
      expect(c, txt).toContain(`<span class="cage age-${heat}" `)
      expect(c).toContain(`>${txt}</span>`)
      expect(heatOf(ms)).toBe(heat)
    }
  })

  it('has a tooltip with the age and the creation time', () => {
    const r = rowOf([issue(R, 1, 'In Progress', made(5 * HOUR))], 1)
    const tip = `created 5h ago (${fmtStamp(NOW - 5 * HOUR)})`
    expect(createdCell(r, NOW)).toContain(`title="${tip}"`)
  })

  it('shows - when the creation time is not known', () => {
    const r = rowOf([issue(R, 1, 'In Progress')], 1)
    for (const created of [0, NaN, -1]) expect(createdCell({...r, created}, NOW)).toBe('<span class="cage age-none" title="creation time not known">-</span>')
  })

  it('shows a check mark on a done row, as the stopwatch does', () => {
    const r = rowOf([issue(R, 2, 'Done', {state: 'CLOSED', closed: new Date(NOW - DAY).toISOString(), ...made(3 * DAY)})], 2)
    expect(r.done).toBe(true)
    expect(createdCell(r, NOW)).toBe('<span class="cage age-done" title="done">\u2713</span>')
  })

  it('shows <1m for a creation time in the future, not a negative age', () => {
    const r = rowOf([issue(R, 1, 'In Progress')], 1)
    expect(createdCell({...r, created: NOW + HOUR}, NOW)).toContain('class="cage age-fresh"')
    expect(createdCell({...r, created: NOW + HOUR}, NOW)).toContain('>&lt;1m</span>')
  })
})

describe('the hourglass column in the table', () => {
  it('has an hourglass head that sorts by created, right before the stopwatch head', () => {
    const b = board([issue(R, 1, 'In Progress')])
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW, sort: 'age'}), undefined, null, {}, NOW)
    expect(h).toMatch(/<span class="cage sortable" data-sort="created" title="sort by [^"]*">\u23f3<\/span><\/th><th class="t tn"><span class="age sortable/)
    expect(h).toContain(`. ${CREATED_TIP}">\u23f3</span>`)
  })

  it('marks the hourglass head as the sort when the table sorts by created', () => {
    const b = board([issue(R, 1, 'In Progress')])
    const on = tableHtml(buildTable([b], 'all', false, {now: NOW, sort: 'created'}), undefined, null, {}, NOW)
    expect(on).toContain('<span class="cage sortable on" data-sort="created"')
    const rev = tableHtml(buildTable([b], 'all', false, {now: NOW, sort: 'created', rev: true}), undefined, null, {}, NOW)
    expect(rev).toContain('<span class="cage sortable on rev" data-sort="created"')
  })

  it('puts one hourglass cell per row between the ID and the stopwatch cells', () => {
    const b = board([issue(R, 1, 'In Progress', {created: new Date(NOW - 3 * DAY).toISOString()}), issue(R, 2, 'Backlog')])
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW}), undefined, null, {[`${R}#1`]: s(NOW - 40 * MIN)}, NOW)
    expect(h.match(/<span class="cage age-/g)).toHaveLength(2)
    expect(h).toMatch(/<span class="id mono">[^]*?<\/span><\/td><td class="t tn"><span class="cage age-stuck"[^>]*>3d<\/span><\/td><td class="t tn"><span class="age age-slow clickable"/)
  })

  it('a click on the hourglass head sorts by created, and a second click reverses it', () => {
    const o = clickSort({...DEFAULT_OPTS, sort: 'age'}, 'created')
    expect(o).toMatchObject({sort: 'created', rev: false})
    expect(clickSort(o, 'created')).toMatchObject({sort: 'created', rev: true})
  })

  it('sorts by created: the newest ticket first, and the oldest first when reversed', () => {
    const cards = [issue(R, 1, 'In Progress', {created: new Date(NOW - DAY).toISOString()}),
      issue(R, 2, 'In Progress', {created: new Date(NOW - HOUR).toISOString()}),
      issue(R, 3, 'In Progress', {created: new Date(NOW - 3 * DAY).toISOString()})]
    const rows = tableRows([board(cards)], () => true, 7, NOW)
    const cols = board(cards).columns
    expect(sortRows(rows, cols, 'created').map((r) => r.number)).toEqual([2, 1, 3])
    expect(sortRows(rows, cols, 'created', true).map((r) => r.number)).toEqual([3, 1, 2])
  })
})
