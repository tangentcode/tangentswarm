// tangentswarm #719: the label filter pills of the Table view, above Ticket. A click hides or
// shows the rows of a label, a Ctrl-click or a long press solos it, an off pill is a hollow
// outline, and a reload keeps the state.
import {readFileSync} from 'node:fs'
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest'
import {DEFAULT_OPTS, LEGEND_HTML, TABLE_KEY, buildTable, clickLabel, cleanOpts, headbarHtml, labelOut, labelPillsHtml, readTableOpts, soloLabel, tableHtml, writeTableOpts, type TableOpts} from './table-view.ts'
import {LONG_PRESS_MS, wireLongPress, type LongPress} from './long-press.ts'
import type {Board} from './board-lanes.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')
const R = 'tangentcode/tangentswarm'
const issue = (number: number, labels: string[], extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo: R, number, status: 'Active', title: `issue ${number}`, url: `https://github.com/${R}/issues/${number}`, state: 'OPEN', labels, ...extra})
const board = (key: string, label: string, cards: unknown[]): Board =>
  ({number: 6, key, owner: 'tangentcode', label, title: label, columns: ['Triage', 'Active', 'Deferred', 'Done'], cards} as unknown as Board)

const B = board('tangentcode/6', 'meth', [
  issue(1, []),
  issue(2, ['slow-track']),
  issue(3, ['blocked']),
  issue(4, ['blocked', 'slow-track']),
  issue(5, ['Fast-Track']),
])
const opts = (o: Partial<TableOpts> = {}): TableOpts => ({...DEFAULT_OPTS, hidden: [], ...o})
const nums = (t: ReturnType<typeof buildTable>) => t.groups.flatMap((g) => g.rows.map((r) => r.number)).sort()
const lit = (t: ReturnType<typeof buildTable>) => t.groups.flatMap((g) => g.rows.filter((r) => !r.dim).map((r) => r.number)).sort()

describe('the label filter rules (#719)', () => {
  it('shows every row, the unlabeled ones too, when all labels are on', () => {
    const t = buildTable([B], 'all', false, opts())
    expect(nums(t)).toEqual([1, 2, 3, 4, 5])
    expect(t.labelRows).toBe(0)
  })

  it('hides the rows of a hidden label, also those with another label that is on', () => {
    const t = buildTable([B], 'all', false, opts({hiddenLabels: ['slow-track']}))
    expect(nums(t)).toEqual([1, 3, 5])
    expect(t.labelRows).toBe(2)
  })

  it('solo: only the rows with that label, the unlabeled rows filtered out', () => {
    const t = buildTable([B], 'all', false, opts({labelSolo: 'blocked'}))
    expect(nums(t)).toEqual([3, 4])
    expect(t.labelSolo).toBe('blocked')
    expect(t.labelRows).toBe(3)
  })

  it('a solo wins over the hidden labels: a soloed label that is also hidden shows its rows', () => {
    const t = buildTable([B], 'all', false, opts({labelSolo: 'slow-track', hiddenLabels: ['slow-track', 'blocked']}))
    expect(nums(t)).toEqual([2, 4])
  })

  it('matches a label in any case', () => {
    expect(nums(buildTable([B], 'all', false, opts({hiddenLabels: ['fast-track']})))).toEqual([1, 2, 3, 4])
    expect(nums(buildTable([B], 'all', false, opts({labelSolo: 'fast-track'})))).toEqual([5])
    expect(labelOut({labels: ['Blocked']}, new Set(['blocked']), '')).toBe(true)
  })

  it('does not count the rows of a hidden column as label-hidden', () => {
    const b = board('tangentcode/6', 'meth', [issue(1, ['blocked'], {status: 'Deferred'}), issue(2, ['blocked'])])
    const t = buildTable([b], 'all', false, opts({hidden: ['deferred'], hiddenLabels: ['blocked']}))
    expect([t.hiddenRows, t.labelRows, nums(t)]).toEqual([1, 1, []])
  })

  it('a search finds the label-hidden rows dimmed, and says why', () => {
    const t = buildTable([B], 'all', false, opts({hiddenLabels: ['slow-track'], query: 'issue'}))
    expect(nums(t)).toEqual([1, 2, 3, 4, 5])
    expect(lit(t)).toEqual([1, 3, 5])
    const r2 = t.groups[0].rows.find((r) => r.number === 2)!
    expect(r2.dim).toBe('hidden label: slow-track')
    const s = buildTable([B], 'all', false, opts({labelSolo: 'blocked', query: 'issue'}))
    expect(s.groups[0].rows.find((r) => r.number === 1)!.dim).toBe('the label blocked is in focus')
  })

  it('a column solo and a label solo together keep only the rows of both', () => {
    const b = board('tangentcode/6', 'meth', [issue(1, ['blocked'], {status: 'Triage'}), issue(2, ['blocked']), issue(3, [])])
    const t = buildTable([b], 'all', false, opts({solo: ['Active'], labelSolo: 'blocked'}))
    expect(lit(t)).toEqual([2])
  })
})

describe('the pills (#719)', () => {
  it('lists each label of the shown boards once, with its rows count, in natural order', () => {
    const other = board('tangentcode/4', 'mn', [issue(9, ['only-on-mn'])])
    const t = buildTable([B, other], ['tangentcode/6'], false, opts())
    expect(t.labels.map((p) => [p.name, p.n, p.off, p.solo])).toEqual([
      ['blocked', 2, false, false], ['Fast-Track', 1, false, false], ['slow-track', 2, false, false]])
  })

  it('a hidden label is an off pill; a solo makes every other pill off', () => {
    const t = buildTable([B], 'all', false, opts({hiddenLabels: ['slow-track']}))
    expect(t.labels.filter((p) => p.off).map((p) => p.name)).toEqual(['slow-track'])
    const s = buildTable([B], 'all', false, opts({labelSolo: 'blocked', hiddenLabels: ['slow-track']}))
    expect(s.labels.map((p) => [p.name, p.off, p.solo])).toEqual([
      ['blocked', false, true], ['Fast-Track', true, false], ['slow-track', true, false]])
  })

  it('keeps a hidden or soloed label that no row has any more, so a click can clear it', () => {
    const t = buildTable([B], 'all', false, opts({hiddenLabels: ['gone'], labelSolo: 'old'}))
    expect(t.labels.filter((p) => p.n === 0).map((p) => [p.name, p.off, p.solo])).toEqual([['gone', true, false], ['old', false, true]])
    expect(nums(t)).toEqual([])
    // The empty table still draws the head with the pills and says why, not "No open items".
    const h = tableHtml(t)
    expect(h).toContain('data-label="old"')
    expect(h).not.toContain('No open items')
    expect(h).toContain('5 rows are hidden by the label filter (focus: old)')
  })

  it('draws an off pill as a hollow outline, and the pills sit in the head above Ticket', () => {
    const t = buildTable([B], 'all', false, opts({hiddenLabels: ['slow-track']}))
    const h = labelPillsHtml(t)
    expect(h).toMatch(/<button type="button" class="lbl lbl-slow-track tv-lpill off" data-label="slow-track" aria-pressed="false"/)
    expect(h).toMatch(/<button type="button" class="lbl lbl-blocked tv-lpill" data-label="blocked" aria-pressed="true"/)
    expect(headbarHtml(t)).toContain('<div class="tv-labels"')
    expect(tableHtml(t)).toMatch(/<th class="t tv-bar" colspan="4"><div class="tv-headbar">.*<div class="tv-labels".*<\/div><\/th><\/tr>.*<th class="t ttl">Ticket<\/th>/)
    expect(tableHtml(t)).toContain('2 rows are hidden by the label filter. Click a label pill above Ticket to change it.')
    const css = src('./style.css')
    expect(css).toMatch(/\.tv-labels \.tv-lpill\.off \{[^}]*background: transparent;/)
    expect(css).toMatch(/\.tv-labels \.tv-lpill \{[^}]*user-select: none;[^}]*-webkit-touch-callout: none;/)
  })

  // Codex on #730: many board tabs or tools (or a narrow window) wrap onto more lines. The
  // head bar must be in the flow of the head cell, so the head grows; an absolute head bar in a
  // head of fixed height would cover "Ticket" and the first rows. Neighbors: the board tabs and
  // the tools slot wrap in the same head bar, so the same rule covers them.
  it('the head bar is in the flow, so wrapped tabs or tools make the head taller; the pill box has one height (#1070)', () => {
    const css = src('./style.css')
    const rule = css.match(/^\.tv-headbar \{[^}]*\}/m)![0]
    expect(rule).toContain('position: static;')
    expect(rule).not.toMatch(/position: (absolute|fixed)/)
    expect(css).toMatch(/\.tv-labels \{[^}]*flex-wrap: wrap;/)
    expect(css).not.toMatch(/\.tv-table thead th \{[^}]*max-height/)
    // #1070: the number of labels does not change the height of the head; more lines scroll
    expect(css).toMatch(/^\.tv-labels \{[^}]*[^-]height: \d+px;[^}]*overflow-y: auto;/m)
  })

  // #731: in a narrow Ticket column the tabs and pills shrank to about 90px beside the controls,
  // and the pills stacked one per line. Since #1070 the controls, the tabs and the pills each have
  // the full width of the bar; the top line wraps, and no pill or tab text breaks inside the pill.
  it('the head bar stacks its lines instead of crushing the pills (#731)', () => {
    const css = src('./style.css')
    const rule = (sel: string) => {
      const esc = sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      const m = css.match(new RegExp(`^${esc} \\{[^}]*\\}`, 'm'))
      expect(m, sel).not.toBeNull()
      return m![0]
    }
    expect(rule('.tv-headbar')).toContain('flex-direction: column;')
    expect(rule('.tv-headtop')).toContain('flex-wrap: wrap;')
    expect(rule('.tv-controls')).toContain('flex-wrap: wrap;')
    expect(rule('.tv-labels .tv-lpill')).toContain('white-space: nowrap;')
    expect(rule('.tv-tabs-slot .vtab')).toContain('white-space: nowrap;')
  })

  it('escapes a label in the pill', () => {
    const b = board('tangentcode/6', 'meth', [issue(1, ['<x>"'])])
    const h = labelPillsHtml(buildTable([b], 'all', false, opts()))
    expect(h).not.toContain('<x>')
    expect(h).toContain('data-label="&lt;x&gt;&quot;"')
  })

  it('draws an empty pill box when no row has a label, so the head keeps its height (#1070)', () => {
    const b = board('tangentcode/6', 'meth', [issue(1, [])])
    expect(labelPillsHtml(buildTable([b], 'all', false, opts()))).toBe('<div class="tv-labels" role="group" aria-label="label filter"></div>')
  })
})

describe('the clicks (#719)', () => {
  it('a click hides the label, a second click shows it again', () => {
    let o = clickLabel(opts(), 'Slow-Track')
    expect(o.hiddenLabels).toEqual(['slow-track'])
    o = clickLabel(o, 'slow-track')
    expect(o.hiddenLabels).toEqual([])
  })

  it('a Ctrl-click solos, a second one ends the solo, one on another label moves it', () => {
    let o = soloLabel(opts(), 'Blocked')
    expect(o.labelSolo).toBe('blocked')
    expect(soloLabel(o, 'blocked').labelSolo).toBe('')
    o = soloLabel(o, 'slow-track')
    expect(o.labelSolo).toBe('slow-track')
  })

  it('a plain click while soloed ends the solo and keeps the hidden labels', () => {
    const o = clickLabel(opts({labelSolo: 'blocked', hiddenLabels: ['slow-track']}), 'fast-track')
    expect([o.labelSolo, o.hiddenLabels]).toEqual(['', ['slow-track']])
  })
})

describe('the stored label filter (#719)', () => {
  const store = () => {
    const m = new Map<string, string>()
    return {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }}
  }

  it('keeps the hidden labels and the solo across a reload', () => {
    const s = store()
    writeTableOpts(s, opts({hiddenLabels: ['Slow-Track', 'slow-track', 'blocked'], labelSolo: 'Blocked'}))
    const o = readTableOpts(s)
    expect([o.hiddenLabels, o.labelSolo]).toEqual([['slow-track', 'blocked'], 'blocked'])
  })

  it('reads a state stored before #719 (no label fields) as no label filter', () => {
    const s = store()
    s.setItem(TABLE_KEY, JSON.stringify({sort: 'id', rev: false, hidden: ['triage'], doneDays: 3, showEmpty: true}))
    const o = readTableOpts(s)
    expect([o.sort, o.hidden, o.hiddenLabels, o.labelSolo]).toEqual(['id', ['triage'], [], ''])
  })

  // Two tabs share the store. Each keeps its options in memory and writes them whole. Without the
  // reload on the storage event, tab B writes back its old state and drops the label of tab A.
  it('two tabs: a change in one tab is not lost by a later click in the other', () => {
    const s = store()
    const tab = () => {
      const t = {opts: readTableOpts(s)}
      return {t, click: (l: string) => { t.opts = clickLabel(t.opts, l); writeTableOpts(s, t.opts) },
        onStorage: (key: string | null) => { if (key === TABLE_KEY || key === null) t.opts = readTableOpts(s) }}
    }
    const a = tab(), b = tab()
    a.click('blocked')
    b.onStorage(TABLE_KEY)   // the browser sends it to the other tab
    b.click('slow-track')
    expect(readTableOpts(s).hiddenLabels).toEqual(['blocked', 'slow-track'])
    const main = src('./main.ts')
    expect(main).toMatch(/window\.addEventListener\('storage', \(e\) => \{\n  if \(e\.key !== TABLE_KEY && e\.key !== null\) return;\n  tableOpts = readTableOpts\(tableStore\);/)
  })

  it('drops bad label values', () => {
    expect(cleanOpts({hiddenLabels: 'x', labelSolo: 5})).toMatchObject({hiddenLabels: [], labelSolo: ''})
    expect(cleanOpts({hiddenLabels: ['ok', 3, '', 'y'.repeat(101)], labelSolo: 'z'.repeat(101)})).toMatchObject({hiddenLabels: ['ok'], labelSolo: ''})
  })
})

// A small copy of the head and the handlers of main.ts: a click, a Ctrl-click and a long press.
describe('the pill handlers (#719)', () => {
  let lp: LongPress | null = null
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { lp?.dispose(); lp = null; vi.useRealTimers() })

  function setup() {
    const root = document.createElement('div')
    document.body.innerHTML = ''
    document.body.append(root)
    const st = {opts: opts()}
    const draw = () => { root.innerHTML = tableHtml(buildTable([B], 'all', false, st.opts)) }
    const set = (o: TableOpts) => { st.opts = o; draw() }
    lp = wireLongPress(root, '[data-label]', (el) => set(soloLabel(st.opts, el.dataset.label!)))
    root.addEventListener('click', (e) => {
      const pill = (e.target as Element).closest('[data-label]') as HTMLElement | null
      if (pill) set(e.ctrlKey || e.metaKey ? soloLabel(st.opts, pill.dataset.label!) : clickLabel(st.opts, pill.dataset.label!))
    })
    draw()
    const pill = (l: string) => root.querySelector(`[data-label="${l}"]`) as HTMLElement
    return {root, st, pill}
  }
  const click = (el: Element, init: MouseEventInit = {}) =>
    el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, ...init}))

  it('a click hides, a Ctrl-click solos, and the drawn pill shows it', () => {
    const {st, pill} = setup()
    click(pill('slow-track'))
    expect(st.opts.hiddenLabels).toEqual(['slow-track'])
    expect(pill('slow-track').classList.contains('off')).toBe(true)
    click(pill('blocked'), {ctrlKey: true})
    expect(st.opts.labelSolo).toBe('blocked')
    expect(pill('blocked').classList.contains('solo')).toBe(true)
    expect(pill('Fast-Track').classList.contains('off')).toBe(true)
  })

  it('a long press solos the label, and the click after it does not also hide it', () => {
    const {st, pill} = setup()
    ptr(pill('blocked'), 'pointerdown', {pointerId: 7, clientX: 5, clientY: 5})
    vi.advanceTimersByTime(LONG_PRESS_MS + 10)
    ptr(pill('blocked'), 'pointerup', {pointerId: 7, clientX: 5, clientY: 5})
    click(pill('blocked'))
    expect([st.opts.labelSolo, st.opts.hiddenLabels]).toEqual(['blocked', []])
  })
})
const ptr = (el: Element, type: string, init: PointerEventInit = {}) =>
  el.dispatchEvent(new PointerEvent(type, {bubbles: true, cancelable: true, pointerType: 'touch', ...init}))

describe('the wiring of the page (#719)', () => {
  it('main.ts handles a click, a Ctrl-click and a long press on a pill, and stores the state', () => {
    const main = src('./main.ts')
    expect(main).toContain("setTableOpts(e.ctrlKey || e.metaKey ? soloLabel(tableOpts, pill.dataset.label) : clickLabel(tableOpts, pill.dataset.label))")
    expect(main).toContain("wireLongPress(tableEl, '[data-label]', (el) => setTableOpts(soloLabel(tableOpts, el.dataset.label)));")
  })

  it('the help tells about the pills', () => {
    expect(LEGEND_HTML).toContain('click a label pill above Ticket to hide or show its rows; Ctrl-click it (long-press) to show only that label')
  })
})
