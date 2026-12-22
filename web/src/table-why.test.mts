// @vitest-environment node
// tangentswarm #788: the row popover and the mark tooltips of the Table view show why a card
// waits: the Needs Input question, or what blocks a Blocked card. Other rows do not change.
import {describe, expect, it, vi} from 'vitest'
import {buildTable, markTip, popoverHtml, rowWaits, tableHtml, whyHtml, whyKey, whyRefs, whyTip, type Row, type Why, type WhyState} from './table-view.ts'
import {createWhyCache} from './why-cache.ts'
import type {Board} from './board-lanes.ts'

const R = 'tangentcode/platform'
const issue = (n: number, status: string, extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo: R, number: n, status, title: `issue ${n}`, url: `https://github.com/${R}/issues/${n}`, state: 'OPEN', labels: [], ...extra})
const pr = (n: number, status: string, closes: string[], extra: Record<string, unknown> = {}) =>
  ({kind: 'pr', repo: R, number: n, status, title: `pr ${n}`, url: `https://github.com/${R}/pull/${n}`, state: 'OPEN', draft: false, labels: [], closes, ...extra})
const NOW = Date.parse('2026-12-20T20:00:00Z')
const B: Board = {number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', title: 'Platform',
  columns: ['Backlog', 'Blocked', 'In Progress', 'Needs Input', 'Ready', 'Done'],
  cards: [
    issue(1064, 'Active'), pr(1081, 'Needs Input', [`${R}#1064`]),        // a PR in Needs Input
    issue(810, 'Active'), pr(819, 'Blocked', [`${R}#810`]),               // a PR in Blocked
    issue(900, 'Blocked'),                                                 // an issue in Blocked
    issue(700, 'Backlog'), pr(701, 'In Progress', [`${R}#700`]),           // a normal row
  ]}
const t = buildTable([B], 'all', false, {now: NOW})
const rows = t.groups.flatMap((g) => g.rows)
const row = (n: number): Row => rows.find((r) => r.number === n)!
const at = NOW / 1000 - 3 * 3600
const Q: Why = {question: {text: 'Option A or <b>B</b>?\nSecond line', at, on: `${R}#1081`, url: `https://github.com/${R}/pull/1081#issuecomment-1`, answered: false, blocker: false},
  blocked: {by: [], source: '', reason: '', at: 0, url: ''}}
const BL: Why = {question: null, blocked: {by: [{ref: `${R}#806`, title: 'Scene <editor>', url: `https://github.com/${R}/issues/806`}], source: 'native', reason: '', at: 0, url: ''}}

describe('which rows wait (#788)', () => {
  it('a row waits when its card or one of its PRs is in Needs Input or Blocked', () => {
    expect(rowWaits(row(1064))).toEqual({input: true, blocked: false})
    expect(rowWaits(row(810))).toEqual({input: false, blocked: true})
    expect(rowWaits(row(900))).toEqual({input: false, blocked: true})
    expect(rowWaits(row(700))).toEqual({input: false, blocked: false})
  })
  it('reads the waiting cards and the row issue, lower case and sorted; nothing for a normal row', () => {
    expect(whyRefs(row(1064))).toEqual([`${R}#1064`, `${R}#1081`])
    expect(whyKey(row(810))).toBe(`${R}#810,${R}#819`)
    expect(whyRefs(row(900))).toEqual([`${R}#900`])
    expect(whyRefs(row(700))).toEqual([])
    expect(whyKey(row(700))).toBe('')
  })
})

describe('the popover (#788)', () => {
  it('a Needs Input row: the question under the unchanged list, escaped, with when and where', () => {
    const r = row(1064)
    const h = popoverHtml(r, Q, NOW)
    const plain = popoverHtml(r)
    // the list of links is the one of #638
    expect(h.split('<div class="pwhy')[0]).toBe(plain.split('<div class="pwhy')[0])
    expect(h).toContain('Needs Input: the question asked')
    expect(h).toContain('3h ago')
    expect(h).toContain(`href="https://github.com/${R}/pull/1081#issuecomment-1"`)
    expect(h).toContain('Option A or &lt;b&gt;B&lt;/b&gt;?\nSecond line')
    expect(h).not.toContain('<b>B</b>')
    expect(h).not.toContain('answered since')
    expect(popoverHtml(r, {...Q, question: {...Q.question!, answered: true}}, NOW)).toContain('answered since')
  })
  it('a Needs Input row with no question says so', () => {
    expect(popoverHtml(row(1064), {...Q, question: null}, NOW)).toContain('Needs Input: no question found')
  })
  it('a Blocked row: the blockers, each a link, with the title escaped', () => {
    const h = popoverHtml(row(810), BL, NOW)
    expect(h).toContain('Blocked by')
    expect(h).toContain(`<a href="https://github.com/${R}/issues/806" target="_blank" rel="noopener noreferrer">platform#806</a> Scene &lt;editor&gt;`)
    // an old question of a card that now is Blocked is not shown as the reason
    expect(popoverHtml(row(810), {...BL, question: Q.question}, NOW)).not.toContain('Option A')
  })
  it('a Blocked row with the fallback comment: its blockers, its reason and a link to it', () => {
    const w: Why = {question: null, blocked: {by: [{ref: 'tangentcode/implish#3', url: 'https://github.com/tangentcode/implish/issues/3'}], source: 'comment',
      reason: 'needs the <new> parser', at, url: 'https://github.com/tangentcode/implish/pull/25#issuecomment-9'}}
    const h = popoverHtml(row(900), w, NOW)
    expect(h).toContain('href="https://github.com/tangentcode/implish/pull/25#issuecomment-9"')
    expect(h).toContain('>implish#3</a>')
    expect(h).toContain('Reason: needs the &lt;new&gt; parser')
  })
  it('a Blocked row with only a worker blocker report shows it; with nothing: no blocker recorded', () => {
    const rep: Why = {question: {...Q.question!, text: 'cannot build', blocker: true}, blocked: {by: [], source: '', reason: '', at: 0, url: ''}}
    expect(popoverHtml(row(900), rep, NOW)).toContain('Blocked: the blocker reported')
    expect(popoverHtml(row(900), rep, NOW)).toContain('cannot build')
    expect(popoverHtml(row(900), {...rep, question: null}, NOW)).toContain('Blocked: no blocker recorded')
  })
  it('links only to github.com', () => {
    const bad: Why = {question: {...Q.question!, url: 'javascript:alert(1)'}, blocked: {by: [{ref: `${R}#5`, url: 'https://evil.example/x'}], source: 'native', reason: '', at: 0, url: ''}}
    expect(whyHtml(row(1064), bad, NOW)).not.toContain('javascript:')
    expect(whyHtml(row(810), bad, NOW)).not.toContain('evil.example')
    expect(whyHtml(row(810), bad, NOW)).toContain('platform#5')
  })
  it('shows loading, an error, and a partial read', () => {
    expect(popoverHtml(row(1064), undefined, NOW)).toContain('Reading why it waits')
    expect(popoverHtml(row(1064), 'loading', NOW)).toContain('Reading why it waits')
    expect(popoverHtml(row(1064), {error: 'HTTP <503>'}, NOW)).toContain('Could not read why it waits: HTTP &lt;503&gt;')
    expect(popoverHtml(row(1064), {...Q, errors: [`${R}#1064: boom`]}, NOW)).toContain('Not all of it could be read')
  })
  it('a normal row: the popover is exactly as before, whatever answer is passed', () => {
    const r = row(700)
    expect(popoverHtml(r, Q, NOW)).toBe(popoverHtml(r))
    expect(popoverHtml(r, 'loading', NOW)).not.toContain('pwhy')
  })
})

describe('the tooltip preview (#788)', () => {
  const titles = (h: string, n: number) => {
    const tr = h.split('<tr').find((x) => x.includes(`data-key="tangentcode/4:${R}#${n}"`))!
    return [...tr.matchAll(/class="sq [^"]*"[^>]*? title="([^"]*)"/g)].map((m) => m[1])
  }
  it('whyTip: the question, the blockers, or nothing while not loaded', () => {
    expect(whyTip(Q, 'Needs Input')).toBe('question: Option A or <b>B</b>? Second line')
    expect(whyTip(BL, 'Blocked')).toBe('blocked by platform#806')
    expect(whyTip({...BL, blocked: {...BL.blocked, by: []}}, 'Blocked')).toBe('no blocker recorded')
    expect(whyTip(undefined, 'Needs Input')).toBe('')
    expect(whyTip('loading', 'Needs Input')).toBe('')
    expect(whyTip({error: 'x'}, 'Blocked')).toBe('')
    expect(whyTip(Q, 'In Progress')).toBe('')
    const long = whyTip({...Q, question: {...Q.question!, text: 'x'.repeat(500)}}, 'Needs Input')
    expect(long.length).toBeLessThanOrEqual('question: '.length + 120)
    expect(long.endsWith('...')).toBe(true)
  })
  it('the mark in Needs Input or Blocked gets the preview; the others keep their tooltip', () => {
    const why = (r: Row): WhyState | undefined => (r.number === 1064 ? Q : r.number === 810 ? BL : r.number === 700 ? Q : undefined)
    const h = tableHtml(t, undefined, null, null, NOW, why)
    const ni = titles(h, 1064)
    expect(ni).toContain(`${markTip(row(1064).marks.find((m) => m.number === 1081)!)} - question: Option A or &lt;b&gt;B&lt;/b&gt;? Second line`)
    // the issue square (not in Needs Input) keeps its tooltip
    expect(ni).toContain(markTip(row(1064).marks.find((m) => m.number === 1064)!))
    expect(titles(h, 810)).toContain(`${markTip(row(810).marks.find((m) => m.number === 819)!)} - blocked by platform#806`)
    // a normal row: the same table as with no answers at all
    expect(titles(h, 700)).toEqual(titles(tableHtml(t, undefined, null, null, NOW), 700))
    // nothing loaded: the tooltips of #629
    expect(tableHtml(t, undefined, null, null, NOW, () => undefined)).toBe(tableHtml(t, undefined, null, null, NOW))
  })
})

describe('the page cache of /status/api/why (#788)', () => {
  const ok = (text: string): Why => ({...Q, question: {...Q.question!, text}})
  const flush = () => new Promise((r) => setTimeout(r, 0))
  it('reads a key once while it runs and keeps a good answer for ttl', async () => {
    let clock = 0
    const fetchWhy = vi.fn(async (k: string) => ok(k))
    const c = createWhyCache({fetchWhy, ttl: 1000, now: () => clock})
    const a = c.load('k1'); const b = c.load('k1')
    expect(c.get('k1')).toBe('loading')
    await Promise.all([a, b])
    expect(fetchWhy).toHaveBeenCalledTimes(1)
    expect((c.get('k1') as Why).question!.text).toBe('k1')
    clock = 500; await c.load('k1')
    expect(fetchWhy).toHaveBeenCalledTimes(1)
    clock = 1000; await c.load('k1')
    expect(fetchWhy).toHaveBeenCalledTimes(2)
    expect(c.get('')).toBeUndefined()
  })
  it('a failed read keeps the good answer and tries again after retryMs; with none it shows the error', async () => {
    let clock = 0
    let fail = false
    const fetchWhy = vi.fn(async () => { if (fail) throw new Error('HTTP 503'); return ok('first') })
    const c = createWhyCache({fetchWhy, ttl: 100, retryMs: 50, now: () => clock})
    await c.load('k')
    fail = true; clock = 200; await c.load('k')
    expect((c.get('k') as Why).question!.text).toBe('first')
    clock = 220; await c.load('k')
    expect(fetchWhy).toHaveBeenCalledTimes(2)       // not again before retryMs
    clock = 260; await c.load('k')
    expect(fetchWhy).toHaveBeenCalledTimes(3)
    await c.load('other')
    expect(c.get('other')).toEqual({error: 'HTTP 503'})
    fail = false; clock = 320; await c.load('other')
    expect((c.get('other') as Why).question!.text).toBe('first')
  })
  it('prefetches one key at a time, only the newest list, and skips fresh keys', async () => {
    const started: string[] = []
    const done: Record<string, () => void> = {}
    const fetchWhy = (k: string) => new Promise<Why>((res) => { started.push(k); done[k] = () => res(ok(k)) })
    const changed = vi.fn()
    const c = createWhyCache({fetchWhy, changed})
    c.prefetch(['a', '', 'b', 'a', 'c'])
    expect(started).toEqual(['a'])
    c.prefetch(['c'])                                // the table changed: b is no longer shown
    done.a(); await flush()
    expect(started).toEqual(['a', 'c'])
    done.c(); await flush()
    c.prefetch(['a', 'c'])                           // both fresh
    expect(started).toEqual(['a', 'c'])
    expect(changed).toHaveBeenCalled()
  })
  it('reload reads a fresh key again and keeps the old answer shown (#832)', async () => {
    const res: ((w: Why) => void)[] = []
    const c = createWhyCache({fetchWhy: () => new Promise<Why>((r) => { res.push(r) })})
    const first = c.load('k')
    void c.reload('k')                                // while a read runs: once more after it
    res[0](ok('old')); await first; await flush()
    expect(res).toHaveLength(2)
    expect((c.get('k') as Why).question!.text).toBe('old')
    res[1](ok('new')); await flush()
    expect((c.get('k') as Why).question!.text).toBe('new')
    const p = c.reload('k')
    expect(res).toHaveLength(3)
    res[2](ok('newer')); await p
    expect((c.get('k') as Why).question!.text).toBe('newer')
  })
})
