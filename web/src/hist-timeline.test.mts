// @vitest-environment node
// tangentswarm #675: the time breakdown bar at the top of the event history popup: the spans
// from the phase signals, the totals, the click filter and the HTML.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {PHASES, clickFilter, clockMarks, filterEvents, fmtClock, fmtDur, phaseTotals, selected, spanAt, timeSpans, timelineHtml, type TimedEvent} from './hist-timeline.ts'
import {historyHtml, tableRows, type HistEvent, type Row} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const MIN = 60000
const T0 = Date.parse('2026-12-17T21:15:00Z')   // 4:15 PM ET
const at = (m: number) => (T0 + m * MIN) / 1000  // epoch seconds, as the server sends them
const ev = (m: number, phase = '', what = `e${m}`): TimedEvent => ({t: at(m), phase, what})
const shape = (evs: TimedEvent[], done = true, now = T0 + 600 * MIN) =>
  timeSpans(evs, done, now).map((s) => [s.phase, (s.start - T0) / MIN, (s.end - T0) / MIN])

describe('timeSpans', () => {
  it('turns the signals of a merged PR into the five phases', () => {
    const evs = [
      ev(0, 'wait', 'board move Triage'), ev(5, 'dev', 'launcher worker-start'),
      ev(15, 'review?', 'gh pr ready'), ev(15, 'review', 'codex round 1'), ev(15, 'stop', 'stop-hook'),
      ev(17, 'wait', 'findings'), ev(18, 'dev', 'slots resume done'), ev(25, 'review', 'codex round 2'),
      ev(27, 'wait', 'Codex clean'), ev(60, 'tests', 'place: tests started'), ev(65),
      ev(72, 'ci', 'place: tests green'), ev(80, 'wait', 'Staging -> Ready'), ev(81, 'end', 'merged'),
      ev(82, 'end', 'board move Done'), ev(90, '', 'label removed after the merge'),
    ]
    expect(shape(evs)).toEqual([
      ['wait', 0, 5], ['dev', 5, 15], ['review', 15, 17], ['wait', 17, 18], ['dev', 18, 25],
      ['review', 25, 27], ['wait', 27, 60], ['tests', 60, 72], ['ci', 72, 80], ['wait', 80, 82],
    ])
  })

  it('keeps a held resume in Waiting: In Progress is not dev until a worker starts', () => {
    const evs = [ev(0, 'review'), ev(10, 'wait'), ev(11, 'held', 'held: the 3 rework slots are in use'),
      ev(12, 'dev?', 'board move In Progress'), ev(40, 'held'), ev(50, 'dev', 'slots resume done'), ev(60, 'dev?'), ev(70, 'end')]
    expect(shape(evs)).toEqual([['review', 0, 10], ['wait', 10, 50], ['dev', 50, 70]])
    const noHold = [ev(0, 'wait'), ev(10, 'dev?'), ev(20, 'end')]
    expect(shape(noHold)).toEqual([['wait', 0, 10], ['dev', 10, 20]])
  })

  // tangentswarm #718: platform #1144 showed Active dev 16h: the worker was parked overnight, then a
  // move to Active and the colsweep move Active -> In Progress flipped the bar back to dev.
  it('keeps a parked worker in Waiting through moves to Active and In Progress until it starts again', () => {
    const evs = [ev(0, 'dev?', 'board move In Progress'), ev(1, 'dev', 'launcher worker-start'),
      ev(40, 'wait', 'board move Needs Input'), ev(45, 'stop', 'stop-hook stop'), ev(60, 'stop', 'parking park'),
      ev(170, 'held', 'slots resume held'), ev(171, 'dev?', 'board move In Progress'), ev(171, 'dev?', 'board move Active'),
      ev(190, 'dev?', 'watch colsweep: Active -> In Progress')]
    expect(shape(evs, false, T0 + 1150 * MIN)).toEqual([['dev', 0, 40], ['wait', 40, 1150]])
    // the worker resumes: dev again, and a later stop or park ends it
    const resumed = [...evs, ev(900, 'dev', 'parking resume'), ev(930, 'stop', 'parking park'), ev(940, 'dev?', 'board move In Progress')]
    expect(shape(resumed, false, T0 + 1150 * MIN)).toEqual([['dev', 0, 40], ['wait', 40, 900], ['dev', 900, 930], ['wait', 930, 1150]])
  })

  it('a stop in another phase still makes the worker idle for a later move to In Progress', () => {
    expect(shape([ev(0, 'dev'), ev(10, 'review'), ev(11, 'stop'), ev(20, 'wait'), ev(30, 'dev?'), ev(40, 'end')]))
      .toEqual([['dev', 0, 10], ['review', 10, 20], ['wait', 20, 40]])
    // a review alone does not start a worker either
    expect(shape([ev(0, 'held'), ev(10, 'review'), ev(20, 'dev?'), ev(30, 'end')]))
      .toEqual([['wait', 0, 10], ['review', 10, 30]])
  })

  it('ends dev on stop and ready for review only; in other phases they are ticks', () => {
    expect(shape([ev(0, 'dev'), ev(10, 'stop'), ev(20, 'end')])).toEqual([['dev', 0, 10], ['wait', 10, 20]])
    expect(shape([ev(0, 'dev'), ev(10, 'review?'), ev(20, 'end')])).toEqual([['dev', 0, 10], ['review', 10, 20]])
    expect(shape([ev(0, 'tests'), ev(10, 'stop'), ev(12, 'review?'), ev(20, 'end')])).toEqual([['tests', 0, 20]])
  })

  it('leaves events with no signal as ticks, and merges adjacent spans of one phase', () => {
    const spans = timeSpans([ev(0, 'wait', 'first'), ev(5, '', 'tick'), ev(10, 'wait', 'second'), ev(20, 'dev'), ev(30, 'end')], true, 0)
    expect(spans.map((s) => [s.phase, s.events])).toEqual([['wait', 3], ['dev', 2]])
    expect(spans[0].reasons).toEqual(['first', 'second'])
  })

  it('runs an open item to now, and a done item to its last end signal', () => {
    const now = T0 + 100 * MIN
    expect(shape([ev(0, 'dev'), ev(30, 'wait')], false, now)).toEqual([['dev', 0, 30], ['wait', 30, 100]])
    // a closed PR that went on: the first end is waiting, the bar ends at the last end
    expect(shape([ev(0, 'dev'), ev(10, 'end'), ev(20, 'dev'), ev(30, 'end'), ev(40)], true)).toEqual(
      [['dev', 0, 10], ['wait', 10, 20], ['dev', 20, 30]])
    // a done row with no end signal ends at its last event
    expect(shape([ev(0, 'dev'), ev(30)], true)).toEqual([['dev', 0, 30]])
    // an open row with an end signal (a PR closed unmerged): waiting since
    expect(shape([ev(0, 'dev'), ev(30, 'end')], false, now)).toEqual([['dev', 0, 30], ['wait', 30, 100]])
  })

  it('sorts the events, skips those with no time and gives no span for no events', () => {
    expect(shape([ev(20, 'end'), ev(10, 'dev'), {phase: 'tests'}, ev(0, 'wait')])).toEqual([['wait', 0, 10], ['dev', 10, 20]])
    expect(timeSpans([], false, T0)).toEqual([])
    expect(timeSpans([{what: 'x'}], false, T0)).toEqual([])
  })
})

// tangentswarm #845: waiting on input and Blocked are phases of their own
describe('the input and blocked phases', () => {
  const mv = (m: number, phase: string): TimedEvent => ({...ev(m, phase), moved: true})
  for (const p of ['input', 'blocked']) {
    it(`${p}: lasts until the card moves, through a stop, a Codex result and a held resume`, () => {
      expect(shape([ev(0, 'dev'), mv(10, p), ev(11, 'stop'), ev(20, 'wait'), ev(30, 'held'), mv(40, 'wait'), ev(50, 'end')]))
        .toEqual([['dev', 0, 10], [p, 10, 40], ['wait', 40, 50]])
      // a review or a worker that runs meanwhile shows, then the card still waits for the same
      expect(shape([mv(0, p), ev(10, 'review'), ev(20, 'wait'), ev(30, 'dev'), ev(40, 'stop'), ev(50, 'end')]))
        .toEqual([[p, 0, 10], ['review', 10, 20], [p, 20, 30], ['dev', 30, 40], [p, 40, 50]])
    })

    // Codex on PR #856: each signal that a column move can give also comes from an event that moves no card
    it(`${p}: ready for review, a test run and a closed PR do not end it when the card does not move`, () => {
      expect(shape([mv(0, p), ev(10, 'review?'), ev(20, 'end')])).toEqual([[p, 0, 20]])
      expect(shape([mv(0, p), ev(10, 'review?'), ev(20, 'review'), ev(30, 'wait'), ev(40, 'held'), ev(50, 'end')]))
        .toEqual([[p, 0, 20], ['review', 20, 30], [p, 30, 50]])
      for (const sig of ['tests', 'ci']) {
        expect(shape([mv(0, p), ev(10, sig), ev(20, 'wait'), ev(30, 'end')])).toEqual([[p, 0, 10], [sig, 10, 20], [p, 20, 30]])
      }
      expect(shape([mv(0, p), ev(10, 'end')], false, T0 + 30 * MIN)).toEqual([[p, 0, 30]])
    })

    it(`${p}: a move to any other column ends it, in Waiting when nothing runs`, () => {
      expect(shape([mv(0, p), ev(5, 'stop'), mv(10, 'dev?'), ev(20, 'dev'), ev(30, 'stop'), ev(40, 'end')]))
        .toEqual([[p, 0, 10], ['wait', 10, 20], ['dev', 20, 30], ['wait', 30, 40]])
      expect(shape([mv(0, p), mv(10, 'review?'), ev(20, 'review'), ev(30, 'wait'), ev(40, 'end')]))
        .toEqual([[p, 0, 10], ['wait', 10, 20], ['review', 20, 30], ['wait', 30, 40]])
      expect(shape([mv(0, p), mv(10, 'dev?'), ev(20, 'end')])).toEqual([[p, 0, 10], ['dev', 10, 20]])
      expect(shape([mv(0, p), mv(10, 'tests'), ev(20, 'wait'), ev(30, 'end')])).toEqual([[p, 0, 10], ['tests', 10, 20], ['wait', 20, 30]])
      expect(shape([mv(0, p), mv(10, ''), ev(20, 'end')])).toEqual([[p, 0, 10], ['wait', 10, 20]])   // a column with no signal
      expect(shape([mv(0, p), mv(10, 'end')], false, T0 + 30 * MIN)).toEqual([[p, 0, 10], ['wait', 10, 30]])
    })

    it(`${p}: the same move twice is one span`, () => {
      expect(shape([mv(0, p), mv(1, p), ev(10, 'end')])).toEqual([[p, 0, 10]])
    })
  }
})

describe('the colors of the phases (#845)', () => {
  const css = readFileSync(new URL('./style.css', import.meta.url), 'utf8')
  // the value of a declaration, with one var(--x) looked up in :root
  const color = (selector: string, prop: string): string => {
    const at = css.indexOf(`${selector} {`)
    expect(at, selector).toBeGreaterThan(-1)
    const v = new RegExp(`${prop}: ([^;]+);`).exec(css.slice(at, css.indexOf('}', at)))![1]
    const name = /^var\((--[a-z]+)\)$/.exec(v)
    return name ? new RegExp(`${name[1]}: ([^;]+);`).exec(css)![1] : v
  }
  const ph = (p: string) => color(`.tv-hist .ph-${p}`, '--ph')
  const tone = (t: string) => color(`.sq[data-tone="${t}"]`, '--mk')

  it('are the colors of the board: green, gold, red, gray and the purple of Merging', () => {
    expect(ph('dev')).toBe(tone('active'))
    expect(ph('input')).toBe(tone('human'))
    expect(ph('blocked')).toBe(tone('blocked'))
    for (const p of ['review', 'tests', 'ci']) expect(ph(p)).toBe(tone('queue'))
    expect([ph('dev'), ph('input'), ph('blocked'), ph('wait'), ph('ci')]).toEqual(['#3fb950', '#d29922', '#f85149', '#6e7681', '#a371f7'])
  })

  it('every phase has a block and a pill of its class', () => {
    const evs = [...PHASES.map((p, i) => ev(i * 10, p)), ev(PHASES.length * 10, 'end')]
    const h = timelineHtml(timeSpans(evs, true, 0), evs, null, true)
    for (const p of PHASES) {
      expect(h).toContain(`tl-block ph-${p}"`)
      expect(h).toContain(`tl-pill ph-${p}"`)
    }
    expect(h).toContain('Waiting on input 10m')
    expect(h).toContain('Blocked 10m')
  })
})

describe('spanAt, totals and the filter', () => {
  const evs = [ev(0, 'wait'), ev(10, 'dev'), ev(20, 'wait'), ev(25), ev(30, 'dev'), ev(40, 'end'), ev(45)]
  const spans = timeSpans(evs, true, 0)

  it('finds the span of a time; after the end it is the last span', () => {
    expect(spanAt(spans, T0 - 1)).toBeNull()
    expect(spanAt(spans, T0 + 10 * MIN)!.phase).toBe('dev')
    expect(spanAt(spans, T0 + 25 * MIN)!.phase).toBe('wait')
    expect(spanAt(spans, T0 + 45 * MIN)).toBe(spans[spans.length - 1])
  })

  it('sums the time of each phase', () => {
    const tot = phaseTotals(spans)
    expect(tot).toEqual({dev: 20 * MIN, review: 0, tests: 0, ci: 0, input: 0, blocked: 0, wait: 20 * MIN})
    expect(Object.keys(tot).sort()).toEqual([...PHASES].sort())
  })

  it('filters the list to a phase or to one span', () => {
    const t = (xs: TimedEvent[]) => xs.map((e) => (Number(e.t) * 1000 - T0) / MIN)
    expect(t(filterEvents(evs, spans, null))).toEqual([0, 10, 20, 25, 30, 40, 45])
    expect(t(filterEvents(evs, spans, {phase: 'wait'}))).toEqual([0, 20, 25])
    expect(t(filterEvents(evs, spans, {phase: 'dev'}))).toEqual([10, 30, 40, 45])
    expect(t(filterEvents(evs, spans, {phase: 'wait', span: 2}))).toEqual([20, 25])
    expect(t(filterEvents(evs, spans, {phase: 'dev', span: 2}))).toEqual([])   // a stale index
    expect(selected(spans, {phase: 'ci'})).toEqual([])
  })

  it('toggles the filter: a second click on the same block or pill clears it', () => {
    expect(clickFilter(null, 'wait')).toEqual({phase: 'wait'})
    expect(clickFilter({phase: 'wait'}, 'wait')).toBeNull()
    expect(clickFilter({phase: 'wait'}, 'wait', 2)).toEqual({phase: 'wait', span: 2})
    expect(clickFilter({phase: 'wait', span: 2}, 'wait', 2)).toBeNull()
    expect(clickFilter({phase: 'wait', span: 2}, 'wait')).toEqual({phase: 'wait'})
    expect(clickFilter({phase: 'wait'}, 'dev')).toEqual({phase: 'dev'})
  })
})

describe('fmtDur, fmtClock and clockMarks', () => {
  it('formats durations', () => {
    expect([0, 45000, MIN, 59 * MIN, 60 * MIN, 151 * MIN, 24 * 60 * MIN, 28 * 60 * MIN].map(fmtDur))
      .toEqual(['0s', '45s', '1m', '59m', '1h', '2h 31m', '1d', '1d 4h'])
  })

  it('gives clock times in ET', () => {
    expect(fmtClock(T0)).toBe('4:15 PM')
    expect(fmtClock(T0, true)).toBe('Dec 17 4:15 PM')
  })

  it('puts at most about 5 marks on round ET times inside the bar', () => {
    const marks = clockMarks(T0, T0 + 151 * MIN)   // 4:15 to 6:46 PM: 5:00 and 6:00
    expect(marks.map((t) => fmtClock(t))).toEqual(['5:00 PM', '6:00 PM'])
    const days = clockMarks(T0, T0 + 3 * 24 * 60 * MIN)
    expect(days.map((t) => fmtClock(t))).toEqual(['12:00 AM', '12:00 AM', '12:00 AM'])
    expect(clockMarks(T0, T0)).toEqual([])
  })
})

describe('timelineHtml', () => {
  const evs = [ev(0, 'wait'), ev(10, 'dev', '<b>launch</b>'), ev(40, 'review'), ev(50, 'end')]
  const spans = timeSpans(evs, true, 0)

  it('draws a block per span, a tick per event and seven legend pills with time and percent', () => {
    const h = timelineHtml(spans, evs, null, true)
    expect(h.match(/class="tl-block /g)).toHaveLength(3)
    expect(h).toContain('data-phase="dev" data-span="1"')
    expect(h.match(/<i style=/g)).toHaveLength(evs.length * 2)   // the ticks on the bar and the dots under it
    expect(h.match(/class="tl-pill /g)).toHaveLength(7)
    expect(h).toContain('Active dev 30m 60%')
    expect(h).toContain('Waiting 10m 20%')
    expect(h).toMatch(/tl-pill ph-tests none/)
    expect(h).toContain('4:15 PM')
    expect(h).toContain('5:05 PM')
    expect(h).not.toContain('<b>')   // a reason is escaped in the tooltip
    expect(h).toContain('&lt;b&gt;launch')
    expect(h).not.toContain('tl-filter')
    expect(h).toContain('tl-all on')
  })

  it('outlines the selected blocks, dims the others and says what the list shows', () => {
    const one = timelineHtml(spans, evs, {phase: 'dev', span: 1}, true)
    expect(one).toMatch(/tl-block ph-dev on one/)
    expect(one).toMatch(/tl-block ph-wait dim/)
    expect(one).toContain('Showing one Active dev span')
    expect(one).toContain('clear filter')
    const all = timelineHtml(spans, evs, {phase: 'wait'}, true)
    expect(all).toContain('Showing Waiting only \u00b7 1 span, 10m')
    expect(all).toMatch(/tl-pill ph-wait on/)
  })

  it('says now at the end of an open item, and nothing for no span', () => {
    expect(timelineHtml(timeSpans(evs.slice(0, 2), false, T0 + 30 * MIN), evs, null, false)).toContain('>now<')
    expect(timelineHtml([], [], null, false)).toBe('')
  })
})

describe('historyHtml with the timeline', () => {
  const R = 'tangentcode/platform'
  const board = (cards: unknown[]): Board => ({number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', title: 'Platform',
    columns: ['Backlog', 'In Progress', 'Auto Review', 'Done'], cards} as Board)
  const NOW = T0 + 120 * MIN
  const row: Row = tableRows([board([{kind: 'issue', repo: R, number: 1060, status: 'In Progress', title: 'back and forward',
    url: `https://github.com/${R}/issues/1060`, state: 'OPEN', labels: []}])], () => true, 7, NOW).find((r) => r.number === 1060)!
  const h = (m: number, phase: string, what: string): HistEvent => ({t: at(m), ref: `${R}#1060`, phase, what, touch: true})
  const evs = [h(0, 'wait', 'opened'), h(10, 'dev', 'worker start'), h(20, '', 'pushed'), h(30, 'wait', 'Codex clean')]

  it('draws the timeline above the list and a phase square on each line', () => {
    const out = historyHtml(row, evs, NOW)
    expect(out.indexOf('tv-timeline')).toBeGreaterThan(-1)
    expect(out.indexOf('tv-timeline')).toBeLessThan(out.indexOf('<ul>'))
    expect(out.match(/<li class="hitem/g)).toHaveLength(4)
    expect(out).toContain('<span class="hph ph-dev" title="Active dev">')
    expect(out).toContain('so far')
  })

  it('lists only the events of the filter, and ignores a filter of a phase with no span', () => {
    const f = historyHtml(row, evs, NOW, {phase: 'dev'})
    expect(f.match(/<li class="hitem/g)).toHaveLength(2)
    expect(f).toContain('worker start')
    expect(f).not.toContain('Codex clean</')
    const none = historyHtml(row, evs, NOW, {phase: 'ci'})
    expect(none.match(/<li class="hitem/g)).toHaveLength(4)
    expect(none).not.toContain('tl-filter')
  })
})
