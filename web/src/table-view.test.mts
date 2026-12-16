// @vitest-environment node
// tangentswarm #629: the Table view: one row per open issue, a narrow Kanban grid on the left.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {DEFAULT_OPTS, DONE_DAYS, SORTS, TABLE_KEY, buildTable, colLabel, controlsHtml, clickSort, markTip, matchRow, readTableOpts, sortRows, tableHtml, tableRows, toggleHidden, writeTableOpts, type Row, type TableOpts} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const issue = (repo: string, number: number, status: string, extra: Record<string, unknown> = {}) =>
  ({kind: 'issue', repo, number, status, title: `issue ${number}`, url: `https://github.com/${repo}/issues/${number}`, state: 'OPEN', labels: [], ...extra})
const pr = (repo: string, number: number, status: string, closes: string[], extra: Record<string, unknown> = {}) =>
  ({kind: 'pr', repo, number, status, title: `pr ${number}`, url: `https://github.com/${repo}/pull/${number}`, state: 'OPEN', draft: false, labels: [], closes, ...extra})

const P4: Board = {number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', title: 'Platform',
  columns: ['Triage', 'Backlog', 'In Progress', 'Staging', 'Done'],
  cards: [issue('tangentcode/minnow', 881, 'In Progress'), pr('tangentcode/minnow', 883, 'Staging', ['tangentcode/minnow#881']),
    issue('tangentcode/minnow', 900, 'Done', {state: 'CLOSED'})]}
const P6: Board = {number: 6, key: 'tangentcode/6', owner: 'tangentcode', label: 'meth', title: 'Methodology',
  columns: ['Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Done', 'Canceled'],
  cards: [
    issue('tangentcode/tangentswarm', 629, 'Triage'),
    issue('tangentcode/tangentswarm', 627, 'Active', {labels: ['fast-track']}),
    pr('tangentcode/tangentswarm', 628, 'In Progress', ['tangentcode/tangentswarm#627']),
    pr('tangentcode/tangentswarm', 631, 'Auto Review', ['tangentcode/tangentswarm#627'], {draft: true}),
    pr('tangentcode/tangentswarm', 632, 'Backlog', ['tangentcode/tangentswarm#627']),
    pr('tangentcode/tangentswarm', 640, 'Auto Review', []),
    issue('tangentcode/tangentswarm', 500, 'Done'),
    issue('tangentcode/tangentswarm', 501, 'Canceled'),
    pr('tangentcode/tangentswarm', 502, 'Auto Review', [], {state: 'MERGED'}),
  ]}

const byNum = (rows: Row[], n: number) => rows.filter((r) => r.number === n)

describe('table rows', () => {
  it('gives one row per open issue and leaves out Done, Canceled and closed items', () => {
    const rows = tableRows([P4, P6])
    expect(rows.map((r) => r.number)).toEqual([881, 629, 627, 640])
  })

  it('puts 1 issue square and 1 PR square per linked PR on the issue row, each in its own column', () => {
    const r = byNum(tableRows([P6]), 627)[0]
    expect(r.prs).toBe(3)
    expect(r.marks.map((m) => [m.kind, m.number, m.column, m.draft])).toEqual([
      ['issue', 627, 'Active', false],
      ['pr', 628, 'In Progress', false],
      ['pr', 631, 'Auto Review', true],
      ['pr', 632, 'Backlog', false],
    ])
  })

  it('gives a PR with no closing issue its own row with only a PR square', () => {
    const r = byNum(tableRows([P6]), 640)[0]
    expect(r.kind).toBe('pr')
    expect(r.marks).toEqual([{kind: 'pr', column: 'Auto Review', repo: 'tangentcode/tangentswarm', number: 640, title: 'pr 640', draft: false}])
  })

  it('gives a PR whose issue is closed or not on a loaded board its own row', () => {
    const b: Board = {...P6, cards: [pr('tangentcode/tangentswarm', 700, 'Auto Review', ['tangentcode/tangentswarm#500']), issue('tangentcode/tangentswarm', 500, 'Done')]}
    expect(tableRows([b]).map((r) => [r.kind, r.number])).toEqual([['pr', 700]])
  })

  it('links a PR by repo and number: the same number in another repo is another issue', () => {
    const b: Board = {...P6, cards: [issue('tangentcode/a', 5, 'Triage'), issue('tangentcode/b', 5, 'Backlog'), pr('tangentcode/b', 9, 'Active', ['tangentcode/b#5'])]}
    const rows = tableRows([b])
    expect(rows.find((r) => r.repo === 'tangentcode/a')!.prs).toBe(0)
    expect(rows.find((r) => r.repo === 'tangentcode/b')!.prs).toBe(1)
  })

  it('links a PR to its issue on another board, and matches the repo name in any case', () => {
    const other: Board = {...P4, cards: [pr('TangentCode/TangentSwarm', 650, 'Staging', ['TangentCode/TangentSwarm#629'])]}
    const r = byNum(tableRows([other, P6]), 629)[0]
    expect(r.marks.map((m) => [m.kind, m.column])).toEqual([['issue', 'Triage'], ['pr', 'Staging']])
  })

  it('counts a PR once when it is on two boards and closes the same issue', () => {
    const a: Board = {...P6, cards: [issue('tangentcode/tangentswarm', 1, 'Active'), pr('tangentcode/tangentswarm', 2, 'Auto Review', ['tangentcode/tangentswarm#1'])]}
    const b: Board = {...P4, cards: [pr('tangentcode/tangentswarm', 2, 'Auto Review', ['tangentcode/tangentswarm#1'])]}
    const r = tableRows([a, b])[0]
    expect(r.prs).toBe(1)
    expect(r.marks.filter((m) => m.kind === 'pr')).toHaveLength(1)
  })

  it('gives a card with no status the No status column, and keeps a draft item as a note row', () => {
    const b: Board = {...P6, cards: [{kind: 'draft', title: 'idea', id: 'PVTI_1'}]}
    const r = tableRows([b])[0]
    expect([r.kind, r.column, r.number]).toEqual(['note', 'No status', null])
  })
})

describe('the table', () => {
  // #631: Done is the last column (it holds only recent items); Canceled is left out.
  it('uses the union of the loaded board columns, without Canceled and with Done last, and marks the ones a board lacks', () => {
    const t = buildTable([P4, P6], 'all', true)
    expect(t.columns).toEqual(['Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Staging', 'Done'])
    expect(t.only).toEqual(['Active', 'Auto Review', 'Staging'])
  })

  it('makes one group per board with swimlanes on', () => {
    const t = buildTable([P4, P6], 'all', true)
    // no creation times in the fixture: the newest created sort falls back to the highest number
    expect(t.groups.map((g) => [g.tag!.label, g.rows.map((r) => r.number)])).toEqual([['mn', [881]], ['meth', [640, 629, 627]]])
    expect([t.issues, t.prs]).toEqual([3, 5])
  })

  // #631: the default order is the newest created first, also with swimlanes off.
  it('makes one group sorted newest created first with swimlanes off', () => {
    const t = buildTable([P4, P6], 'all', false)
    expect(t.groups).toHaveLength(1)
    expect(t.groups[0].tag).toBeNull()
    expect(t.groups[0].rows.map((r) => r.number)).toEqual([881, 640, 629, 627])
  })

  // #630 Codex: a PR on the picked board whose issue is only on another board keeps its own row.
  describe('a pick of one board, with an issue and its PR on different boards', () => {
    const ISSUE = 'tangentcode/tangentswarm#629'
    const prBoard: Board = {...P4, cards: [pr('tangentcode/tangentswarm', 650, 'Staging', [ISSUE])]}
    const issueBoard: Board = {...P6, cards: [issue('tangentcode/tangentswarm', 629, 'Triage')]}
    const both: Board = {...P6, key: 'tangentcode/7', number: 7, label: 'imp', cards: [issue('tangentcode/tangentswarm', 629, 'Backlog')]}
    const rowsOf = (t: ReturnType<typeof buildTable>) => t.groups.flatMap((g) => g.rows)
    const CASES: [string, Board[], string, [string, number | null, string[]][], number][] = [
      // name, boards, pick, rows as [kind, number, the columns of its marks], linked PR count
      ['the PR board picked: the PR has its own row', [prBoard, issueBoard], 'tangentcode/4',
        [['pr', 650, ['Staging']]], 1],
      ['the issue board picked: the PR is a mark on the issue row', [prBoard, issueBoard], 'tangentcode/6',
        [['issue', 629, ['Triage', 'Staging']]], 1],
      ['all boards: one issue row with the PR mark, no own PR row', [prBoard, issueBoard], 'all',
        [['issue', 629, ['Triage', 'Staging']]], 1],
      ['the issue on two boards, one picked: the mark is on the shown row only', [prBoard, issueBoard, both], 'tangentcode/7',
        [['issue', 629, ['Backlog', 'Staging']]], 1],
      ['a board with neither picked: no rows', [prBoard, issueBoard, {...both, cards: []}], 'tangentcode/7', [], 0],
    ]
    it.each(CASES)('%s', (_name, boards, pick, want, prs) => {
      const t = buildTable(boards, pick, true)
      expect(rowsOf(t).map((r) => [r.kind, r.number, r.marks.map((m) => m.column)])).toEqual(want)
      expect(t.prs).toBe(prs)
    })
  })

  it('shows only the picked board, with its columns and the columns its PR squares use', () => {
    const other: Board = {...P4, cards: [pr('tangentcode/tangentswarm', 650, 'Staging', ['tangentcode/tangentswarm#629'])]}
    const t = buildTable([other, P6], 'tangentcode/6', true)
    expect(t.groups).toHaveLength(1)
    expect(t.groups[0].tag).toBeNull()
    expect(t.groups[0].rows.map((r) => r.number)).toEqual([640, 629, 627])
    expect(t.columns).toEqual(['Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Staging', 'Done'])
    expect(t.only).toEqual(['Staging'])
  })
})

describe('the table HTML', () => {
  const html = (boards: Board[], pick = 'all', lanes = true) => {
    const t = buildTable(boards, pick, lanes)
    return {t, html: tableHtml(t)}
  }

  it('puts the matrix columns first, with rotated labels, then the number, board and title', () => {
    const {t, html: h} = html([P4, P6])
    const heads = [...h.matchAll(/<th class="([^"]*)"[^>]*>(?:<div class="rot">([^<]*)<\/div>|([^<]*))<\/th>/g)].map((m) => m[2] ?? m[3])
    expect(heads).toEqual([...t.columns.map((c) => colLabel(t, c)), '#', 'Board'])
    expect(h).toMatch(/<th class="t ttl"><div class="tv-controls">.*<\/div>Ticket<\/th><\/tr><\/thead>/)
    // each matrix head is above the next one, so a leaning label is not hidden under it
    const z = [...h.matchAll(/z-index:(\d+)/g)].map((m) => Number(m[1]))
    expect(z).toHaveLength(t.columns.length)
    for (let i = 1; i < z.length; i += 1) expect(z[i]).toBeLessThan(z[i - 1])
    expect(Math.min(...z)).toBeGreaterThan(2)   // above the text heads (z-index 2)
  })

  it('draws 1 issue square and 3 PR diamonds, one of them hollow, for an issue with 3 PRs', () => {
    const {html: h} = html([P6], 'tangentcode/6')
    const row = h.split('<tr').find((x) => x.includes('#627'))!
    expect(row.match(/class="sq issue"/g)).toHaveLength(1)
    expect(row.match(/class="sq pr( draft)?"/g)).toHaveLength(3)
    expect(row.match(/class="sq pr draft"/g)).toHaveLength(1)
    expect(row).toContain('3 PRs')
    expect(row).toContain('data-url="https://github.com/tangentcode/tangentswarm/issues/627"')
  })

  it('hatches the cells of a column that the row board does not have', () => {
    const {t, html: h} = html([P4, P6])
    const row = h.split('<tr').find((x) => x.includes('#881'))!
    const cells = [...row.matchAll(/<td class="cell([^"]*)"/g)].map((m) => m[1].includes('dimcell'))
    expect(cells).toEqual(t.columns.map((c) => !P4.columns!.includes(c)))
  })

  it('adds a lane row per board only with swimlanes on', () => {
    expect(html([P4, P6]).html.match(/class="tv-lane"/g)).toHaveLength(2)
    expect(html([P4, P6], 'all', false).html).not.toContain('class="tv-lane"')
  })

  it('escapes titles and refuses a link that is not on github.com', () => {
    const b: Board = {...P6, cards: [issue('tangentcode/tangentswarm', 1, 'Triage', {title: '<b>x</b>', url: 'javascript:alert(1)'})]}
    const h = html([b]).html
    expect(h).toContain('&lt;b&gt;x&lt;/b&gt;')
    expect(h).not.toContain('javascript:')
    expect(h).not.toContain('data-url')
  })

  it('says so when there is no open item', () => {
    expect(html([{...P6, cards: []}]).html).toContain('No open items.')
  })

  it('names the number and column in the tooltip of a square', () => {
    expect(markTip({kind: 'pr', column: 'In Progress', repo: 'tangentcode/tangentswarm', number: 628, title: '', draft: false})).toBe('PR tangentswarm#628 - In Progress')
    expect(markTip({kind: 'pr', column: 'Auto Review', repo: 'o/r', number: 2, title: 't', draft: true})).toBe('PR r#2 - Auto Review (draft): t')
  })
})


// ---- tangentswarm #631: sort, hidden columns, recent Done, PR links, solid head ------------
const NOW = Date.parse('2026-12-15T20:00:00Z')
const ago = (days: number) => new Date(NOW - days * 86400000).toISOString()
const rowsOf = (t: ReturnType<typeof buildTable>) => t.groups.flatMap((g) => g.rows)
const nums = (t: ReturnType<typeof buildTable>) => rowsOf(t).map((r) => r.number)
const BOARD: Board = {number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', title: 'Platform',
  columns: ['Deferred', 'Discuss', 'Triage', 'Active', 'In Progress', 'Auto Review', 'Done', 'Canceled'], cards: []}
const R = 'tangentcode/platform'

describe('the sort of the rows (#631)', () => {
  const cards = [
    issue(R, 10, 'Triage', {created: ago(1), moved: ago(9), updated: ago(9)}),
    issue(R, 11, 'Active', {created: ago(2), moved: ago(4), updated: ago(4)}),
    issue(R, 12, 'Active', {created: ago(3), moved: ago(2), updated: ago(2)}),
    issue(R, 13, 'Triage', {created: ago(8), moved: ago(7), updated: ago(0.5)}),
    pr(R, 20, 'Auto Review', [`${R}#13`], {created: ago(6), moved: ago(6), updated: ago(6)}),
  ]
  const b: Board = {...BOARD, cards}
  const other: Board = {...BOARD, key: 'tangentcode/6', number: 6, label: 'meth', cards: [issue('tangentcode/tangentswarm', 1, 'Triage', {created: ago(0.1)})]}
  const sorted = (opts: Partial<TableOpts>, boards = [b]) => nums(buildTable(boards, 'all', false, {now: NOW, ...opts}))

  it('puts the newest created first by default, so an update does not move a row', () => {
    expect(DEFAULT_OPTS.sort).toBe('created')
    expect(sorted({})).toEqual([10, 11, 12, 13])
  })

  it('furthest along: the rightmost mark first, a tie broken by the most recent move', () => {
    // 13 has its PR in Auto Review; 11 and 12 are both Active: 12 moved later, 11 is newer
    expect(sorted({sort: 'furthest'})).toEqual([13, 12, 11, 10])
  })

  it('recently moved or updated: the latest move or update of the card or a linked PR first', () => {
    expect(sorted({sort: 'recent'})).toEqual([13, 12, 11, 10])
    // the PR moves now: 13 is first also when its issue did not change
    const moved = cards.map((c) => (c.number === 13 ? {...c, updated: ago(9)} : c.number === 20 ? {...c, moved: ago(0.01)} : c))
    expect(sorted({sort: 'recent'}, [{...b, cards: moved}])).toEqual([13, 12, 11, 10])
  })

  it('number: the highest number first; board: by label, then newest created', () => {
    expect(sorted({sort: 'number'})).toEqual([13, 12, 11, 10])
    expect(sorted({sort: 'board'}, [b, other])).toEqual([1, 10, 11, 12, 13])
  })

  it('reverses each sort with rev', () => {
    for (const sort of ['created', 'furthest', 'recent', 'number'] as const) {
      expect(sorted({sort, rev: true}), sort).toEqual(sorted({sort}).reverse())
    }
  })

  it('sorts each lane on its own with swimlanes on', () => {
    const t = buildTable([b, other], 'all', true, {now: NOW, sort: 'number'})
    expect(t.groups.map((g) => g.rows.map((r) => r.number))).toEqual([[13, 12, 11, 10], [1]])
  })

  it('sortRows does not change its input', () => {
    const rows = tableRows([b], () => true, 7, NOW)
    const before = rows.map((r) => r.number)
    sortRows(rows, ['Triage', 'Active'], 'number', true)
    expect(rows.map((r) => r.number)).toEqual(before)
  })

  it('a click on # or Board sorts by it, and a second click reverses it', () => {
    let o = {...DEFAULT_OPTS}
    o = clickSort(o, 'number')
    expect([o.sort, o.rev]).toEqual(['number', false])
    o = clickSort(o, 'number')
    expect([o.sort, o.rev]).toEqual(['number', true])
    o = clickSort(o, 'board')
    expect([o.sort, o.rev]).toEqual(['board', false])
  })

  it('marks the sorted head in the HTML, and the reversed order', () => {
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW, sort: 'number', rev: true}))
    expect(h).toMatch(/<th class="t num sortable on rev" data-sort="number"/)
    expect(h).toMatch(/<th class="t bd sortable" data-sort="board"/)
  })
})

describe('hidden columns (#631)', () => {
  const b: Board = {...BOARD, cards: [
    issue(R, 1, 'Deferred'),
    issue(R, 2, 'Discuss'),
    issue(R, 3, 'Deferred'),
    pr(R, 4, 'In Progress', [`${R}#3`]),    // 3 has a mark outside Deferred: it stays
    issue(R, 5, 'Triage'),
  ]}

  it('hides Deferred and Discuss by default: only rows whose marks are all in them', () => {
    expect(DEFAULT_OPTS.hidden).toEqual(['deferred', 'discuss'])
    const t = buildTable([b], 'all', false, {now: NOW})
    expect(nums(t)).toEqual([5, 3])
    expect([t.hiddenRows, t.hidden]).toEqual([2, ['Deferred', 'Discuss']])
    expect(t.columns).toContain('Deferred')   // the label stays, so a click can show the rows again
  })

  it('a click on a label shows its rows again, and a second click hides them', () => {
    let o = toggleHidden({...DEFAULT_OPTS}, 'Discuss')
    expect(nums(buildTable([b], 'all', false, {now: NOW, ...o}))).toEqual([5, 3, 2])
    o = toggleHidden(o, 'Triage')
    expect(nums(buildTable([b], 'all', false, {now: NOW, ...o}))).toEqual([3, 2])
    o = toggleHidden(toggleHidden(o, 'Triage'), 'Discuss')
    expect(o.hidden).toEqual(['deferred', 'discuss'])
  })

  it('shows the hidden state on the label and says how many rows are hidden', () => {
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW}))
    const heads = [...h.matchAll(/<th class="col([^"]*)"[^>]*data-col="([^"]*)"/g)].map((m) => [m[2], m[1].includes(' off')])
    expect(heads.filter(([, off]) => off).map(([c]) => c)).toEqual(['Deferred', 'Discuss'])
    expect(h).toContain('2 rows are hidden: only in Deferred, Discuss.')
  })

  it('still draws the head when every row is hidden, so a click can show them', () => {
    const h = tableHtml(buildTable([{...b, cards: [issue(R, 1, 'Deferred')]}], 'all', false, {now: NOW}))
    expect(h).toContain('data-col="Deferred"')
    expect(h).not.toContain('No open items.')
  })
})

describe('recent Done (#631)', () => {
  const b: Board = {...BOARD, cards: [
    issue(R, 1, 'Done', {state: 'CLOSED', closed: ago(2)}),
    issue(R, 2, 'Done', {state: 'CLOSED', closed: ago(10)}),
    issue(R, 3, 'Active', {state: 'CLOSED', closed: ago(1)}),     // closed, but its card did not move
    issue(R, 4, 'Canceled', {state: 'CLOSED', closed: ago(1)}),
    pr(R, 5, 'Done', [], {state: 'CLOSED', closed: ago(1)}),      // closed without a merge
    pr(R, 6, 'Done', [], {state: 'MERGED', closed: ago(3)}),
    issue(R, 7, 'Done', {state: 'OPEN', moved: ago(1)}),          // moved to Done, not closed yet
    issue(R, 8, 'Done', {state: 'CLOSED'}),                       // no time: not known to be recent
    issue(R, 9, 'In Progress'),
    pr(R, 10, 'Done', [`${R}#9`], {state: 'MERGED', closed: ago(1)}),
  ]}

  it('shows only the items closed or merged in the window, in the Done column', () => {
    const t = buildTable([b], 'all', false, {now: NOW})
    const done = rowsOf(t).filter((r) => r.done)
    expect(done.map((r) => [r.number, r.column]).sort()).toEqual([[1, 'Done'], [3, 'Done'], [6, 'Done'], [7, 'Done']])
    expect(t.done).toBe(4)
    expect(t.columns[t.columns.length - 1]).toBe('Done')
  })

  it('takes the window from the setting', () => {
    expect(rowsOf(buildTable([b], 'all', false, {now: NOW, doneDays: 14})).filter((r) => r.done).map((r) => r.number)).toContain(2)
    expect(rowsOf(buildTable([b], 'all', false, {now: NOW, doneDays: 1})).filter((r) => r.done).map((r) => r.number).sort()).toEqual([3, 7])
  })

  it('puts a recently merged PR of an open issue on the issue row, in Done', () => {
    const r = rowsOf(buildTable([b], 'all', false, {now: NOW})).find((x) => x.number === 9)!
    expect(r.marks.map((m) => [m.kind, m.number, m.column])).toEqual([['issue', 9, 'In Progress'], ['pr', 10, 'Done']])
  })

  it('does not count done rows as open issues', () => {
    const t = buildTable([b], 'all', false, {now: NOW})
    expect(t.issues).toBe(1)
  })

  it('hides the Done rows when Done is hidden', () => {
    const t = buildTable([b], 'all', false, {now: NOW, hidden: ['done']})
    expect(rowsOf(t).some((r) => r.done)).toBe(false)
  })
})

describe('PR links from the issue side (#631)', () => {
  const by = (ref: string, extra: Record<string, unknown> = {}) => ({ref, title: `pr ${ref}`, url: '', draft: false, ...extra})

  it('links a PR card that has no closing references through the issue closedBy list', () => {
    const b: Board = {...BOARD, cards: [issue(R, 1, 'Active', {closedBy: [by(`${R}#2`)]}), pr(R, 2, 'Auto Review', [])]}
    const rows = tableRows([b], () => true, 7, NOW)
    expect(rows.map((r) => [r.number, r.prs, r.marks.map((m) => m.column)])).toEqual([[1, 1, ['Active', 'Auto Review']]])
  })

  it('draws a PR that is on no loaded board as a dashed mark in the issue column', () => {
    const b: Board = {...BOARD, cards: [issue(R, 1, 'In Progress', {closedBy: [by('tangentcode/Other#7', {draft: true})]})]}
    const t = buildTable([b], 'all', false, {now: NOW})
    const r = rowsOf(t)[0]
    expect(r.prs).toBe(1)
    expect(r.marks[1]).toEqual({kind: 'pr', column: 'In Progress', repo: 'tangentcode/Other', number: 7, title: 'pr tangentcode/Other#7', draft: true, offboard: true})
    expect(t.prs).toBe(1)
    const h = tableHtml(t)
    expect(h).toContain('class="sq pr draft offboard"')
    expect(markTip(r.marks[1])).toBe('PR Other#7 - on no loaded board (draft): pr tangentcode/Other#7')
  })

  it('adds no dashed mark for a PR that is a card on a loaded board, also a card that is left out', () => {
    const b: Board = {...BOARD, cards: [issue(R, 1, 'Active', {closedBy: [by(`${R}#2`), by(`${R}#3`)]}),
      pr(R, 2, 'In Progress', [`${R}#1`]), pr(R, 3, 'Canceled', [])]}
    const r = tableRows([b], () => true, 7, NOW)[0]
    expect(r.prs).toBe(1)
    expect(r.marks.filter((m) => m.offboard)).toEqual([])
  })

  it('counts a PR once when both sides name it', () => {
    const b: Board = {...BOARD, cards: [issue(R, 1, 'Active', {closedBy: [by(`${R}#2`)]}), pr(R, 2, 'In Progress', [`${R}#1`])]}
    const r = tableRows([b], () => true, 7, NOW)[0]
    expect([r.prs, r.marks.length]).toEqual([1, 2])
  })

  it('ignores a closedBy entry that is not owner/repo#n', () => {
    const b: Board = {...BOARD, cards: [issue(R, 1, 'Active', {closedBy: [by('#2'), by('x'), null, {ref: 5}]})]}
    expect(tableRows([b], () => true, 7, NOW)[0].prs).toBe(0)
  })

  it('keeps the closedBy link to an issue on a hidden board out of the shown rows (#630)', () => {
    const issueBoard: Board = {...BOARD, cards: [issue(R, 1, 'Active', {closedBy: [by(`${R}#2`)]})]}
    const prBoard: Board = {...BOARD, key: 'tangentcode/6', number: 6, label: 'meth', cards: [pr(R, 2, 'In Progress', [])]}
    const t = buildTable([issueBoard, prBoard], 'tangentcode/6', true, {now: NOW})
    expect(rowsOf(t).map((r) => [r.kind, r.number])).toEqual([['pr', 2]])
  })
})

describe('the stored table options (#631)', () => {
  const store = () => {
    const m = new Map<string, string>()
    return {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }}
  }

  it('gives the defaults with nothing stored, no storage or a bad value', () => {
    expect(readTableOpts(null)).toEqual(DEFAULT_OPTS)
    expect(readTableOpts(store())).toEqual(DEFAULT_OPTS)
    const s = store()
    s.setItem(TABLE_KEY, '{bad json')
    expect(readTableOpts(s)).toEqual(DEFAULT_OPTS)
    s.setItem(TABLE_KEY, JSON.stringify({sort: 'nope', rev: 'yes', hidden: 'x', doneDays: 5}))
    expect(readTableOpts(s)).toEqual(DEFAULT_OPTS)
  })

  it('keeps the sort, the reverse, the hidden columns and the Done window across a reload', () => {
    const s = store()
    const o: TableOpts = {sort: 'furthest', rev: true, hidden: ['Triage'], doneDays: 14}
    writeTableOpts(s, o)
    expect(readTableOpts(s)).toEqual({sort: 'furthest', rev: true, hidden: ['triage'], doneDays: 14})
    writeTableOpts(s, {...o, hidden: []})
    expect(readTableOpts(s).hidden).toEqual([])   // all shown stays all shown
  })

  it('does not throw when the storage throws', () => {
    const bad = {getItem: () => { throw new Error('private') }, setItem: () => { throw new Error('private') }}
    expect(readTableOpts(bad)).toEqual(DEFAULT_OPTS)
    expect(() => writeTableOpts(bad, DEFAULT_OPTS)).not.toThrow()
  })
})

describe('the sticky head (#631)', () => {
  // A see-through head lets the squares show through while the rows scroll under it.
  it('gives every head cell of the table an opaque background', () => {
    const css = readFileSync(new URL('./style.css', import.meta.url), 'utf8')
    const rules = [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)].map((m) => [m[1].trim(), m[2]])
    const headRules = rules.filter(([sel]) => sel.split(',').some((x) => /\.tv-table\b.*\bth\b/.test(x) && !/\btd\b/.test(x)))
    expect(headRules.length).toBeGreaterThan(0)
    for (const [sel, body] of headRules) {
      const bg = body.match(/background(?:-color)?\s*:\s*([^;]+)/)
      if (!bg) continue
      expect(bg[1], sel).not.toMatch(/rgba|transparent|hsla|#[0-9a-f]{8}\b/i)
    }
    // the odd band of the head has its own solid color, not the see-through one of the cells
    expect(headRules.some(([sel, body]) => /th\.col\.odd/.test(sel) && /background-color:\s*#[0-9a-f]{6}\b/i.test(body))).toBe(true)
  })
})

// tangentswarm #633: a short summary, the controls in the head, and a count on each column label.
describe('compact head (#633)', () => {
  const R = 'tangentcode/tangentswarm'
  const B: Board = {...P6, columns: ['Triage', 'Deferred', 'Active', 'Auto Review', 'Done'], cards: [
    issue(R, 1, 'Triage'), issue(R, 2, 'Triage'), issue(R, 3, 'Deferred'), issue(R, 4, 'Active'),
    issue(R, 5, 'Active'),
    // one PR that closes two issues: one item in its column, not two
    pr(R, 10, 'Auto Review', [`${R}#4`, `${R}#5`]),
    pr(R, 11, 'Auto Review', []),
  ]}
  const labels = (h: string) => [...h.matchAll(/data-col="([^"]*)"[^>]*><div class="rot">([^<]*)<\/div>/g)].map((m) => [m[1], m[2]])

  it('puts the count of items in parentheses after a column label, and only the name on an empty column', () => {
    const h = tableHtml(buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: []}))
    expect(labels(h)).toEqual([['Triage', 'Triage (2)'], ['Deferred', 'Deferred (1)'], ['Active', 'Active (2)'], ['Auto Review', 'Auto Review (2)'], ['Done', 'Done']])
  })

  it('counts the items of a hidden column too, so its struck-out label says what it hides', () => {
    const t = buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: ['deferred', 'triage']})
    expect(t.hiddenRows).toBe(3)
    expect(t.counts).toMatchObject({Triage: 2, Deferred: 1})
    expect(labels(tableHtml(t)).slice(0, 2)).toEqual([['Triage', 'Triage (2)'], ['Deferred', 'Deferred (1)']])
  })

  it('counts the shown issues only: no PR rows and no hidden rows', () => {
    expect(buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: []}).shown).toBe(5)
    expect(buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: ['deferred']}).shown).toBe(4)
    expect(buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: ['deferred', 'triage', 'active']}).shown).toBe(2)   // 4 and 5 have a PR in Auto Review
    expect(buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: ['deferred', 'triage', 'active', 'auto review']}).shown).toBe(0)
  })

  it('draws the Done window and Sort by menus in the Ticket head, with the current choices selected', () => {
    for (const doneDays of DONE_DAYS) for (const [sort] of SORTS) {
      const t = buildTable([B], 'all', false, {...DEFAULT_OPTS, doneDays, sort})
      const h = tableHtml(t)
      const head = h.slice(h.indexOf('<th class="t ttl">'), h.indexOf('</thead>'))
      expect(head).toContain(controlsHtml(t))
      expect(h.split('id="table-done"')).toHaveLength(2)
      expect(h.split('id="table-sort"')).toHaveLength(2)
      expect(head.match(/<option value="([^"]*)" selected>/g)).toEqual([`<option value="${doneDays}" selected>`, `<option value="${sort}" selected>`])
    }
  })

  it('keeps the menus when the table has no items, so the Done window can still change', () => {
    const t = buildTable([{...B, cards: []}], 'all', false, DEFAULT_OPTS)
    const h = tableHtml(t)
    expect(h).toContain('No open items.')
    expect(h).toContain(controlsHtml(t))
  })
})

describe('the search box (#634)', () => {
  const b: Board = {...BOARD, cards: [
    issue(R, 1, 'Triage', {title: 'Fix the login page', created: ago(1)}),
    issue(R, 2, 'Active', {title: 'Status page search', created: ago(2)}),
    pr(R, 3, 'Auto Review', [`${R}#2`], {title: 'Add a live search box', created: ago(2)}),
    issue(R, 4, 'Deferred', {title: 'Old search idea', created: ago(3)}),          // hidden column
    issue(R, 5, 'Done', {state: 'CLOSED', closed: ago(30), title: 'Search v1'}),     // before the Done window
    issue(R, 6, 'Canceled', {title: 'Search v0'}),
    pr(R, 7, 'Auto Review', [], {state: 'CLOSED', title: 'Search spike'}),          // closed without a merge
  ]}
  const other: Board = {...BOARD, key: 'tangentcode/6', number: 6, label: 'imp', title: 'Implish',
    cards: [issue('tangentcode/implish', 2, 'Triage', {title: 'Parser search'})]}
  const opts = {now: NOW}
  const dimOf = (t: ReturnType<typeof buildTable>) => Object.fromEntries(rowsOf(t).map((r) => [`${r.board.label}-${r.number}`, r.dim || '']))

  it('matches the ID, the number, the title, the labels and the linked PRs', () => {
    const rows = rowsOf(buildTable([b, other], 'all', false, opts))
    const row = (label: string, n: number) => rows.find((r) => r.board.label === label && r.number === n)!
    expect(matchRow(row('imp', 2), 'imp-2')).toBe(true)
    expect(matchRow(row('imp', 2), 'IMP-2')).toBe(true)
    expect(matchRow(row('mn', 2), 'imp-2')).toBe(false)
    expect(matchRow(row('mn', 2), 'platform#2')).toBe(true)
    expect(matchRow(row('mn', 2), '#3')).toBe(true)            // the number of a linked PR
    expect(matchRow(row('mn', 2), 'live box')).toBe(true)      // the title of a linked PR, every word
    expect(matchRow(row('mn', 2), 'live login')).toBe(false)
    expect(matchRow(row('mn', 1), 'LOGIN')).toBe(true)
    expect(matchRow({...row('mn', 1), labels: ['fast-track']}, 'fast-track')).toBe(true)
    expect(matchRow(row('mn', 1), '   ')).toBe(true)           // an empty query matches all
  })

  it('keeps only the matching rows while it searches', () => {
    const t = buildTable([b], 'all', false, {...opts, query: 'login'})
    expect(nums(t)).toEqual([1])
    expect(t.matches).toBe(1)
    expect(t.dimmed).toBe(0)
  })

  it('shows dimmed the matches that the filters hide, with the reason', () => {
    const t = buildTable([b, other], 'tangentcode/4', false, {...opts, query: 'search'})
    const dim = dimOf(t)
    expect(Object.keys(dim).sort()).toEqual(['imp-2', 'mn-2', 'mn-4', 'mn-5', 'mn-6', 'mn-7'])
    expect(dim['mn-2']).toBe('')                                // shown normally: not dimmed
    expect(dim['mn-4']).toMatch(/hidden columns: Deferred/)
    expect(dim['mn-5']).toBe('closed before the Done window')
    expect(dim['mn-6']).toBe('canceled')
    expect(dim['mn-7']).toBe('closed without a merge')
    expect(dim['imp-2']).toMatch(/board imp/)
    expect(t.matches).toBe(6)
    expect(t.dimmed).toBe(5)
    expect(t.issues).toBe(1)                                    // the counts are of the lit rows
  })

  it('finds a ticket of a hidden column by its ID and draws it dimmed', () => {
    const h = tableHtml(buildTable([b], 'all', false, {...opts, query: 'mn-4'}))
    expect(h).toMatch(/<tr class="row clickable dim" data-url="[^"]+issues\/4" title="normally filtered out: only in hidden columns: Deferred">/)
    expect(h).toContain('1 row matches "mn-4"; 1 dimmed')
    expect(h).not.toContain('issues/1"')
  })

  it('gives a dimmed row of a board lane its lane', () => {
    const t = buildTable([b, other], 'all', true, {...opts, query: 'imp-2'})
    expect(t.groups.map((g) => [g.tag!.label, g.rows.map((r) => r.number)])).toEqual([['mn', []], ['imp', [2]]])
    expect(t.dimmed).toBe(0)                                     // on a shown board, in a shown column
  })

  // #636, Codex: a PR that the normal view leaves out is found by its own number and title, also
  // when the issue it closes is a row of the normal view. The neighbors: closed without a merge,
  // canceled, merged before the Done window, and the issue on a hidden column or another board.
  it('finds a hidden PR of a shown issue by its own number and title', () => {
    const I = 'tangentcode/x'
    const bb: Board = {...BOARD, cards: [
      issue(I, 1, 'Active', {title: 'Open issue'}),
      pr(I, 2, 'Auto Review', [`${I}#1`], {state: 'CLOSED', title: 'Abandoned attempt'}),
      pr(I, 3, 'Canceled', [`${I}#1`], {title: 'Canceled attempt'}),
      pr(I, 4, 'Done', [`${I}#1`], {state: 'MERGED', closed: ago(40), title: 'Old merge'}),
      pr(I, 5, 'Done', [`${I}#1`], {state: 'MERGED', closed: ago(1), title: 'Recent merge'}),
      issue(I, 6, 'Deferred', {title: 'Hidden issue'}),
      pr(I, 7, 'Auto Review', [`${I}#6`], {state: 'CLOSED', title: 'Closed PR of hidden issue'}),
    ]}
    const find = (q: string, pick = 'all', boards = [bb]) => rowsOf(buildTable(boards, pick, false, {...opts, query: q})).map((r) => [r.number, r.dim || ''])
    expect(find('#2')).toEqual([[2, 'closed without a merge']])
    expect(find('abandoned')).toEqual([[2, 'closed without a merge']])
    expect(find('#3')).toEqual([[3, 'canceled']])
    expect(find('old merge')).toEqual([[4, 'closed before the Done window']])
    // a PR that the normal view shows stays on its issue row, which is not dimmed
    expect(find('recent merge')).toEqual([[1, '']])
    expect(find('#7')).toEqual([[7, 'closed without a merge']])
    // the issue on a board that is not picked: the PR is still found, by its own row
    const moved: Board = {...BOARD, key: 'tangentcode/6', number: 6, label: 'imp', cards: bb.cards!.slice(1, 2)}
    const home: Board = {...BOARD, cards: bb.cards!.slice(0, 1)}
    expect(find('abandoned', 'tangentcode/4', [home, moved])).toEqual([[2, 'closed without a merge']])
    // with no search, none of them is a row
    expect(nums(buildTable([bb], 'all', false, opts)).sort()).toEqual([1])
  })

  it('says so when nothing matches', () => {
    expect(tableHtml(buildTable([b], 'all', false, {...opts, query: 'zzz'}))).toContain('No ticket matches "zzz"')
  })

  it('gives back exactly the prior view when the search is cleared', () => {
    for (const [pick, lanes, o] of [['all', true, {}], ['tangentcode/4', false, {hidden: ['triage'], sort: 'number' as const}]] as const) {
      const before = buildTable([b, other], pick, lanes, {...opts, ...o})
      buildTable([b, other], pick, lanes, {...opts, ...o, query: 'search'})
      for (const q of ['', '   ', undefined]) {
        const after = buildTable([b, other], pick, lanes, {...opts, ...o, query: q})
        expect(after).toEqual(before)
        expect(tableHtml(after)).toBe(tableHtml(before))
        expect(rowsOf(after).some((r) => r.dim)).toBe(false)
      }
    }
  })

  it('never stores the search text', () => {
    const m = new Map<string, string>()
    const s = {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }}
    writeTableOpts(s, {...DEFAULT_OPTS, query: 'imp-2'})
    expect(m.get(TABLE_KEY)).not.toContain('imp-2')
    expect(readTableOpts(s).query).toBeUndefined()
  })
})
