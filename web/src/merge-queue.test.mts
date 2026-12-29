// tangentswarm #779: the Merge Queue indicator next to its header button, and the modal target.
import {describe, expect, it} from 'vitest'
import {indicator, indicatorHtml, missingText, mqTarget} from './merge-queue.ts'
import {HEAT} from './table-view.ts'

const NOW = Date.UTC(2026, 11, 20, 18, 0, 0)
const S = NOW / 1000
const MIN = 60

describe('the Merge Queue indicator', () => {
  it('shows a green check mark and "empty" for an empty place and queue, never a warning color', () => {
    const mq = {state: 'empty', icon: 'ok', text: 'empty', note: 'the Staging place is empty', since: S - 5 * 3600}
    const s = indicator(mq, NOW)!
    expect([s.icon, s.text, s.heat, s.age]).toEqual(['ok', 'empty', '', '5h'])
    const html = indicatorHtml(mq, NOW)
    expect(html).toContain('class="mq-ok"')
    expect(html).toContain('\u2713')
    expect(html).toContain('>empty<')
    expect(html).not.toContain('age-stuck')
  })

  it('shows the PR and step of a running place with the worker icon colors', () => {
    const mq = {state: 'running', icon: 'working', text: '#1163 tests', note: 'place: #1163 local tests still running', since: S - 2 * MIN}
    const s = indicator(mq, NOW)!
    expect([s.icon, s.text, s.age, s.heat]).toEqual(['working', '#1163 tests', '2m', 'fresh'])
    expect(s.title).toContain('place: #1163 local tests still running')
    expect(indicatorHtml(mq, NOW)).toContain('class="wicon w-working" data-tone="queue"')   // the purple of Merging (#917)
    // a failed run is not a workflow status: it stays red, with no tone
    expect(indicatorHtml({...mq, icon: 'error'}, NOW)).toContain('class="wicon w-error" aria-hidden')
  })

  it('colors the age with the Table heat: fresh, warm, slow, stuck', () => {
    const at = (ms: number) => indicator({state: 'running', icon: 'working', text: '#1 deploy', since: (NOW - ms) / 1000}, NOW)!
    expect(at(HEAT.fresh).heat).toBe('fresh')
    expect(at(HEAT.fresh + 60000).heat).toBe('warm')
    expect(at(HEAT.warm + 60000).heat).toBe('slow')
    const stuck = at(HEAT.stuck)
    expect([stuck.heat, stuck.age]).toEqual(['stuck', '2h'])
    expect(indicatorHtml({state: 'running', icon: 'working', text: '#1 deploy', since: (NOW - HEAT.stuck) / 1000}, NOW))
      .toContain('mq-age age-stuck')
  })

  it('shows waiting PRs with an empty place as waiting, with the age, so a stuck queue shows', () => {
    const mq = {state: 'waiting', icon: 'idle', text: '2 waiting', since: S - 3 * 3600}
    const s = indicator(mq, NOW)!
    expect([s.icon, s.text, s.heat]).toEqual(['idle', '2 waiting', 'stuck'])
    expect(indicatorHtml(mq, NOW)).toContain('class="wicon w-idle" data-tone="queue"')   // the Merge Queue column (#917)
  })

  it('shows nothing for an older server, and no age when no change time is known', () => {
    expect(indicator(null, NOW)).toBeNull()
    expect(indicator({}, NOW)).toBeNull()
    expect(indicatorHtml(undefined, NOW)).toBe('')
    const s = indicator({state: 'empty', icon: 'ok', text: 'empty', since: null}, NOW)!
    expect([s.age, s.heat]).toEqual(['', ''])
    expect(indicator({state: 'running', icon: '<x>', text: '#1 tests'}, NOW)!.icon).toBe('none')
  })

  it('shows a state that is not known as the dashed ring, not as the X of a ticket with no agent (#894)', () => {
    const html = indicatorHtml({state: 'unknown', icon: 'none', text: 'unknown'}, NOW)
    expect(html).toContain('class="wicon w-unknown"')
    expect(html).not.toContain('w-none')
  })

  it('escapes the text', () => {
    expect(indicatorHtml({state: 'running', icon: 'working', text: '<b>x</b>'}, NOW)).not.toContain('<b>')
  })
})

describe('the Merge Queue modal target', () => {
  it('opens the pane of the merge-queue window', () => {
    expect(mqTarget({state: 'empty', pane: '%42', window: 'merge-queue'})).toEqual({mode: 'pane', id: '%42'})
  })

  it('has no target when the window is not there, and says so', () => {
    expect(mqTarget({state: 'empty', pane: ''})).toBeNull()
    expect(mqTarget({state: 'empty', pane: 'x;rm'})).toBeNull()
    expect(mqTarget(null)).toBeNull()
    expect(missingText({window: 'merge-queue'}, true)).toContain('The merge-queue tmux window is not there')
    expect(missingText(null, false)).toContain('Loading')
  })
})

// tangentswarm #799: the indicator shows the total time in Staging, not the age of the step.
describe('the total time in Staging', () => {
  it('a running place shows the time since the PR entered Staging, with the heat of its last progress', () => {
    const mq = {state: 'running', icon: 'working', text: '#1104 tests 2/4 suites', note: 'n', since: S - 1 * MIN, entered: S - 23 * MIN}
    const s = indicator(mq, NOW)!
    expect([s.text, s.age, s.heat]).toEqual(['#1104 tests 2/4 suites', '23m', 'fresh'])
    expect(s.title).toContain('in Merging 23m')
    expect(s.title).toContain('changed 1m ago')
    // a step change moves since, never the headline time
    expect(indicator({...mq, since: S}, NOW)!.age).toBe('23m')
  })

  it('no entry time (an older server): the age of the last change, as before', () => {
    const s = indicator({state: 'running', icon: 'working', text: '#1 tests', since: S - 2 * MIN}, NOW)!
    expect(s.age).toBe('2m')
    expect(s.title).not.toContain('in Merging')
  })

  it('a change of 99 days ago or more: the age is old, and the tooltip has the real days (#932)', () => {
    const s = indicator({state: 'empty', icon: 'ok', text: 'empty', since: S - 120 * 24 * 60 * MIN}, NOW)!
    expect(s.age).toBe('old')
    expect(s.title).toContain('changed 120d ago')
  })
})
