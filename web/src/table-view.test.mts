// @vitest-environment node
// tangentswarm #629: the Table view: one row per open issue, a narrow Kanban grid on the left.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {DEFAULT_OPTS, DONE_DAYS, SORTS, TABLE_KEY, buildTable, cleanOpts, clickSolo, colLabel, controlsHtml, clickSort, headbarHtml, labelPillsHtml, TABS_SLOT, TOOLS_SLOT, markTip, matchRow, popoverHtml, readTableOpts, rowByKey, rowId, sortRows, tableHtml, tableRows, toggleHidden, writeTableOpts, type Row, type TableOpts} from './table-view.ts'
import {columnOrder, sharedColumns, type Board} from './board-lanes.ts'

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
    expect(r.marks).toEqual([{kind: 'pr', column: 'Auto Review', repo: 'tangentcode/tangentswarm', number: 640, title: 'pr 640', draft: false,
      url: 'https://github.com/tangentcode/tangentswarm/pull/640', tag: 'meth'}])
    expect(r.noIssue).toBe('none')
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

  it('gives a card with no status the Inbox column (#671), and keeps a draft item as a note row', () => {
    const b: Board = {...P6, cards: [{kind: 'draft', title: 'idea', id: 'PVTI_1'}]}
    const r = tableRows([b])[0]
    expect([r.kind, r.column, r.number]).toEqual(['note', 'Inbox', null])
  })

  it('puts a "No status" card and an Inbox card in the one Inbox column (#671)', () => {
    const b: Board = {...P6, cards: [{kind: 'draft', title: 'a', id: 'PVTI_1', status: 'No status'}, {kind: 'draft', title: 'b', id: 'PVTI_2', status: 'Inbox'}]}
    expect(tableRows([b]).map((r) => r.column)).toEqual(['Inbox', 'Inbox'])
  })
})

describe('the table', () => {
  // #631: Done is the last column (it holds only recent items); Canceled is left out.
  it('uses the union of the loaded board columns, without Canceled and with Done last, and marks the ones a board lacks', () => {
    const t = buildTable([P4, P6], 'all', true, {showEmpty: true})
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

  // #637: a Ctrl-click pick of many boards, and a pick of none.
  describe('a pick of many boards', () => {
    const P9: Board = {number: 9, key: 'tangentcode/9', owner: 'tangentcode', label: 'bex', title: 'BEX',
      columns: ['Todo', 'Review', 'Done'], cards: [issue('tangentcode/bex', 70, 'Review')]}
    it('shows the rows of the picked boards together, one group each with swimlanes on', () => {
      const t = buildTable([P4, P6, P9], ['tangentcode/9', 'tangentcode/4'], true)
      expect(t.groups.map((g) => [g.tag!.label, g.rows.map((r) => r.number)])).toEqual([['mn', [881]], ['bex', [70]]])
      expect(t.only).toContain('Active')   // only the board not picked has it; it keeps its place (#1070)
    })
    it('shows them in one group with swimlanes off', () => {
      const t = buildTable([P4, P6, P9], ['tangentcode/4', 'tangentcode/6'], false)
      expect(t.groups).toHaveLength(1)
      expect(t.groups[0].rows.map((r) => r.number)).toEqual([881, 640, 629, 627])
    })
    it('a list of one board is the same as the single key', () => {
      expect(buildTable([P4, P6], ['tangentcode/6'], true)).toEqual(buildTable([P4, P6], 'tangentcode/6', true))
    })
    // #640 rebase on #634: a search row of a board not picked keeps a group with swimlanes on.
    it('a search with many boards picked and swimlanes on keeps the found row of a board not picked', () => {
      const t = buildTable([P4, P6, P9], ['tangentcode/4', 'tangentcode/9'], true, {query: 'issue 629'})
      // the picked boards keep their (empty) groups, as with All boards; the found row gets its board's group
      expect(t.groups.map((g) => [g.tag!.label, g.rows.map((r) => [r.number, !!r.dim])])).toEqual([['mn', []], ['meth', [[629, true]]], ['bex', []]])
      const off = buildTable([P4, P6, P9], ['tangentcode/4', 'tangentcode/9'], false, {query: 'issue 629'})
      expect(off.groups.flatMap((g) => g.rows).map((r) => r.number)).toEqual([629])
    })
    it('a search with many boards picked and swimlanes on keeps the picked rows in their groups', () => {
      const t = buildTable([P4, P6, P9], ['tangentcode/4', 'tangentcode/9'], true, {query: 'issue'})
      const got = t.groups.map((g) => [g.tag!.label, g.rows.map((r) => r.number)])
      const lit = t.groups.map((g) => [g.tag!.label, g.rows.filter((r) => !r.dim).map((r) => r.number)])
      expect(lit.find(([l]) => l === 'mn')).toEqual(['mn', [881]])
      expect(lit.find(([l]) => l === 'bex')).toEqual(['bex', [70]])
      expect(got.map(([l]) => l)).toEqual(['mn', 'meth', 'bex'])   // meth: its found rows, dimmed
    })
    it('a pick of no board: an empty table, and its HTML builds', () => {
      for (const lanes of [true, false]) {
        const t = buildTable([P4, P6, P9], [], lanes)
        expect(t.groups.flatMap((g) => g.rows)).toEqual([])
        expect([t.shown, t.issues, t.prs]).toEqual([0, 0, 0])
        expect(() => tableHtml(t)).not.toThrow()
      }
    })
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
    const t = buildTable([other, P6], 'tangentcode/6', true, {showEmpty: true})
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

  it('puts the matrix columns first, with rotated labels, then the ID, the hourglass, the stopwatch and the worker icon, each a column (#1070), then the title', () => {
    const {t, html: h} = html([P4, P6])
    const heads = [...h.matchAll(/<th class="col[^"]*"[^>]*><div class="rot">([^<]*)<\/div><\/th>/g)].map((m) => m[1])
    expect(heads).toEqual(t.columns.map((c) => colLabel(t, c)))
    expect(h.match(/<th /g)).toHaveLength(t.columns.length + 6)   // ID, the toolbar over the other four, and those four
    // the column labels and ID span both head rows; the toolbar is above the other four (#1070)
    for (const m of h.match(/<th class="col[^>]*>/g)!) expect(m).toContain('rowspan="2"')
    expect(h).toMatch(/<th class="t tid" rowspan="2"><span class="id sortable[^>]*>ID<\/span><\/th><th class="t tv-bar" colspan="4"><div class="tv-headbar">.*<div class="tv-controls">/)
    const head = h.slice(h.indexOf('<tr class="tv-sorts">'), h.indexOf('</thead>'))
    expect([...head.matchAll(/<th class="t tn"><span class="\w+ sortable[^"]*" data-sort="(\w+)" title="[^"]*">(.*?)<\/span><\/th>/g)].map((m) => [m[1], m[2]]))
      .toEqual([['created', '\u23f3'], ['age', '\u23f1'], ['worker', '<span class="wicon w-working" data-tone="active"></span>']])
    expect(head).toMatch(/<th class="t ttl">Ticket<\/th><\/tr>$/)
    const rows = h.split('<tr class="row').slice(1)
    expect(rows.length).toBeGreaterThan(0)
    for (const r of rows) expect(r).toMatch(/<td class="t tid"><span class="id mono">.*?<\/td><td class="t tn"><span class="cage .*?<\/td><td class="t tn"><span class="age .*?<\/td><td class="t tn"><span class="wk">.*?<\/td><td class="t ttl">/)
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
    expect(row).toContain('href="https://github.com/tangentcode/tangentswarm/issues/627"')
    expect(row).toContain('data-key="tangentcode/6:tangentcode/tangentswarm#627"')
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
    expect(h).not.toContain('href=')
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

  it('id: by board tag, then by number as a number (#638)', () => {
    expect(sorted({sort: 'id'})).toEqual([10, 11, 12, 13])
    // meth before mn
    expect(sorted({sort: 'id'}, [b, other])).toEqual([1, 10, 11, 12, 13])
  })

  it('reverses each sort with rev', () => {
    for (const sort of ['created', 'furthest', 'recent', 'id'] as const) {
      expect(sorted({sort, rev: true}), sort).toEqual(sorted({sort}).reverse())
    }
  })

  it('sorts each lane on its own with swimlanes on', () => {
    const t = buildTable([b, other], 'all', true, {now: NOW, sort: 'id', rev: true})
    expect(t.groups.map((g) => g.rows.map((r) => r.number))).toEqual([[13, 12, 11, 10], [1]])
  })

  it('sortRows does not change its input', () => {
    const rows = tableRows([b], () => true, 7, NOW)
    const before = rows.map((r) => r.number)
    sortRows(rows, ['Triage', 'Active'], 'id', true)
    expect(rows.map((r) => r.number)).toEqual(before)
  })

  it('a click on ID sorts by it, and a second click reverses it', () => {
    let o = {...DEFAULT_OPTS}
    o = clickSort(o, 'id')
    expect([o.sort, o.rev]).toEqual(['id', false])
    o = clickSort(o, 'id')
    expect([o.sort, o.rev]).toEqual(['id', true])
    o = clickSort(o, 'recent')
    expect([o.sort, o.rev]).toEqual(['recent', false])
  })

  it('marks the sorted head in the HTML, and the reversed order', () => {
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW, sort: 'id', rev: true}))
    expect(h).toMatch(/<span class="id sortable on rev" data-sort="id"/)
    expect(tableHtml(buildTable([b], 'all', false, {now: NOW}))).toMatch(/<span class="id sortable" data-sort="id"/)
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
    expect(r.marks[1]).toEqual({kind: 'pr', column: 'In Progress', repo: 'tangentcode/Other', number: 7, title: 'pr tangentcode/Other#7', draft: true, url: '', tag: '', offboard: true})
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
    const o: TableOpts = {sort: 'furthest', rev: true, hidden: ['Triage'], doneDays: 14, showEmpty: false, showInteractive: false, hiddenLabels: [], labelSolo: ''}
    writeTableOpts(s, o)
    expect(readTableOpts(s)).toEqual({sort: 'furthest', rev: true, hidden: ['triage'], doneDays: 14, showEmpty: false, showInteractive: false, hiddenLabels: [], labelSolo: ''})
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
    // the cell under the slanted bands (#962) is opaque too
    expect(headRules.some(([sel, body]) => sel.endsWith('.tv-table thead th') && /background: var\(--head\)/.test(body))).toBe(true)
    // the odd band of the head has its own solid color, not the see-through one of the cells
    expect(headRules.some(([sel, body]) => /th\.col\.odd/.test(sel) && /background-color:\s*#[0-9a-f]{6}\b/i.test(body))).toBe(true)
  })
})

// tangentswarm #645: the angled labels drew over the worker popup. The heads take z-index 3 + N - i,
// so many columns go past the modal; the table must be its own stacking context to hold them in.
describe('the head stays under the popups (#645)', () => {
  const css = readFileSync(new URL('./style.css', import.meta.url), 'utf8')
  const rules = [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^}]*)\}/g)].map((m) => [m[1].trim(), m[2]] as const)
  const zOf = (sel: string) => {
    const r = rules.find(([s]) => s.split(',').map((x) => x.trim()).includes(sel))
    const m = r?.[1].match(/z-index\s*:\s*(\d+)/)
    return m ? Number(m[1]) : null
  }

  it('isolates the table, so no head z-index is compared with the popups', () => {
    const r = rules.find(([s]) => s === 'table.tv-table')
    expect(r?.[1]).toMatch(/isolation\s*:\s*isolate/)
    // the table itself and its wrapper stay at z-index auto: they put no layer above the popups
    for (const [sel, body] of rules) {
      if (/^(table\.tv-table|\.tv|#table-view)$/.test(sel)) expect(body, sel).not.toMatch(/z-index/)
    }
  })

  it('has heads above the modal z-index with many columns, so the isolation is what keeps them under it', () => {
    const cols = Array.from({length: 20}, (_, i) => `C${i}`)
    const {html: h} = {html: tableHtml(buildTable([{...P6, columns: cols, cards: [issue('tangentcode/tangentswarm', 1, 'C0')]}], 'all', true, {showEmpty: true}))}
    const z = [...h.matchAll(/z-index:(\d+)/g)].map((m) => Number(m[1]))
    const modal = zOf('.modal'), pop = zOf('.tv-pop'), dock = zOf('.events-dock')
    expect(modal).not.toBeNull(); expect(pop).not.toBeNull(); expect(dock).not.toBeNull()
    expect(Math.max(...z)).toBeGreaterThan(modal!)
    for (const v of [modal!, pop!, dock!]) expect(v).toBeGreaterThan(0)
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
    const h = tableHtml(buildTable([B], 'all', false, {...DEFAULT_OPTS, hidden: [], showEmpty: true}))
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

  it('draws the Done window and Sort by menus in the toolbar above Ticket, with the current choices selected', () => {
    for (const doneDays of DONE_DAYS) for (const [sort] of SORTS) {
      const t = buildTable([B], 'all', false, {...DEFAULT_OPTS, doneDays, sort})
      const h = tableHtml(t)
      const head = h.slice(h.indexOf('<th class="t tv-bar"'), h.indexOf('</thead>'))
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

// tangentswarm #663: the board tabs and the boards tools go into the head above ID and Ticket.
describe('the head bar of the Table view (#663)', () => {
  const R = 'tangentcode/tangentswarm'
  const B: Board = {...P6, columns: ['Triage', 'Active', 'Done'], cards: [issue(R, 1, 'Triage'), issue(R, 2, 'Active')]}
  it('has the menus and the tools slot on the top line, then the tabs slot, then the pills (#1070)', () => {
    const t = buildTable([B], 'all', false, DEFAULT_OPTS)
    const bar = headbarHtml(t)
    expect(bar).toBe(`<div class="tv-headbar"><div class="tv-headtop">${controlsHtml(t)}<div class="${TOOLS_SLOT}"></div></div>`
      + `<div class="${TABS_SLOT}"></div>${labelPillsHtml(t)}</div>`)
    const h = tableHtml(t)
    expect(h).toContain(`<th class="t tv-bar" colspan="4">${bar}</th>`)
    expect(h.split(TABS_SLOT)).toHaveLength(2)
    expect(h.split(TOOLS_SLOT)).toHaveLength(2)
  })

  it('keeps the slots when no item or no search match shows, so the tabs and Reload stay', () => {
    const empty = buildTable([{...B, cards: []}], 'all', false, DEFAULT_OPTS)
    const none = buildTable([B], 'all', false, {...DEFAULT_OPTS, query: 'zzz-no-such-ticket'})
    for (const t of [empty, none]) expect(tableHtml(t)).toContain(`<th class="t tv-bar" colspan="4">${headbarHtml(t)}</th>`)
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
    expect(h).toMatch(/<tr class="row clickable dim" data-key="[^"]+#4" title="normally filtered out: only in hidden columns: Deferred">/)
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
    for (const [pick, lanes, o] of [['all', true, {}], ['tangentcode/4', false, {hidden: ['triage'], sort: 'id' as const}]] as const) {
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

// ---- tangentswarm #638: one ID column with a natural sort, no type badge, the row popover ----
describe('the ID column (#638)', () => {
  const tagged = (label: string, key: string, cards: unknown[]): Board =>
    ({...BOARD, key, number: Number(key.split('/')[1]), label, cards: cards as Board['cards']})
  const imp = tagged('imp', 'tangentcode/7', [issue(R, 10, 'Triage'), issue(R, 2, 'Triage'), issue(R, 1, 'Active'), {kind: 'draft', title: 'idea', id: 'PVTI_1', status: 'Triage'}])
  const meth = tagged('meth', 'tangentcode/6', [issue('tangentcode/tangentswarm', 634, 'Active')])
  const mn = tagged('mn', 'tangentcode/4', [issue('tangentcode/minnow', 913, 'Triage'), issue('tangentcode/minnow', 99, 'Triage')])
  const ids = (opts: Partial<TableOpts>, lanes = false) =>
    buildTable([mn, meth, imp], 'all', lanes, {now: NOW, ...opts}).groups.flatMap((g) => g.rows.map(rowId))

  it('names a row by its board tag and number', () => {
    expect(ids({sort: 'id'})).toContain('meth-634')
    expect(ids({sort: 'id'})).toContain('imp-draft')
  })

  it('sorts by tag, then by number as a number, never as a string', () => {
    expect(ids({sort: 'id'})).toEqual(['imp-1', 'imp-2', 'imp-10', 'imp-draft', 'meth-634', 'mn-99', 'mn-913'])
    // a plain string sort would put imp-10 before imp-2 and mn-913 before mn-99
    expect(ids({sort: 'id', rev: true})).toEqual(['mn-913', 'mn-99', 'meth-634', 'imp-draft', 'imp-10', 'imp-2', 'imp-1'])
  })

  it('has one ID head, a click on it sorts by ID, a second click reverses it', () => {
    const h = tableHtml(buildTable([imp], 'all', false, {now: NOW}))
    // ID, since #717 the stopwatch and the worker icon heads, and since #812 the hourglass head
    expect(h.match(/data-sort="/g)).toHaveLength(4)
    expect(h.match(/data-sort="id"/g)).toHaveLength(1)
    expect(h).not.toMatch(/>#<\/th>|>Board<\/th>/)
    let o = clickSort({...DEFAULT_OPTS}, 'id')
    expect([o.sort, o.rev]).toEqual(['id', false])
    o = clickSort(o, 'id')
    expect([o.sort, o.rev]).toEqual(['id', true])
  })

  it('has ID in the Sort by menu in place of Number and Board, and reads a stored old sort as ID', () => {
    expect(SORTS.map(([k]) => k)).toEqual(['created', 'furthest', 'recent', 'id', 'worker', 'age'])
    const menu = controlsHtml(buildTable([imp], 'all', false, {now: NOW, sort: 'id'}))
    expect(menu).toContain('<option value="id" selected>ID</option>')
    expect(menu).not.toMatch(/>Number<|>Board</)
    expect(cleanOpts({sort: 'number'}).sort).toBe('id')
    expect(cleanOpts({sort: 'board'}).sort).toBe('id')
    expect(cleanOpts({sort: 'toString'}).sort).toBe(DEFAULT_OPTS.sort)
  })

  it('draws the ID as a link to the ticket, with the board and repo in the tooltip', () => {
    const h = tableHtml(buildTable([meth], 'all', false, {now: NOW}))
    expect(h).toMatch(/<span class="id mono"><a class="tnum" href="https:\/\/github.com\/tangentcode\/tangentswarm\/issues\/634"[^>]*title="[^"]*tangentcode\/tangentswarm#634">meth-634<\/a><\/span>/)
  })

  it('has no issue, PR or note badge, and keeps the N PRs count at the end of the row', () => {
    const b: Board = {...P6, cards: [...P6.cards!, {kind: 'draft', title: 'idea', id: 'PVTI_1', status: 'Triage'}]}
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW}))
    expect(h).not.toContain('class="type')
    const row = h.split('<tr').find((x) => x.includes('meth-627'))!
    expect(row).toMatch(/<span class="lbl">3 PRs<\/span><\/td><\/tr>$/)
  })
})

describe('the row popover (#638)', () => {
  const R6 = 'tangentcode/tangentswarm'
  const other: Board = {...P4, cards: [pr(R6, 628, 'Staging', [`${R6}#627`])]}
  const by = (ref: string, extra: Record<string, unknown> = {}) => ({ref, title: `pr ${ref}`, url: `https://github.com/${ref.replace('#', '/pull/')}`, draft: false, ...extra})
  const b: Board = {...P6, cards: [
    issue(R6, 627, 'Active', {closedBy: [by('tangentcode/Other#7', {draft: true})]}),
    pr(R6, 628, 'In Progress', [`${R6}#627`]),
    pr(R6, 631, 'Auto Review', [`${R6}#627`], {draft: true, title: '<i>x</i>'}),
  ]}
  const t = buildTable([b, other], 'all', false, {now: NOW})
  const row = rowByKey(t, 'tangentcode/6:tangentcode/tangentswarm#627')!
  const pop = popoverHtml(row)
  const items = pop.split('<li').slice(1)

  it('finds the row by its key', () => {
    expect(row.number).toBe(627)
    expect(rowByKey(t, 'nope')).toBeUndefined()
  })

  it('lists the issue and each PR once, with column, draft state, ID and title, each a link', () => {
    expect(items).toHaveLength(4)
    expect(items[0]).toContain('class="pitem issue"')
    expect(items[0]).toContain('<span class="pcol">Active</span>')
    expect(items[0]).toContain('href="https://github.com/tangentcode/tangentswarm/issues/627"')
    expect(items[0]).toContain('>meth-627</span> issue 627')
    // 628 is on two boards: one item with both columns, the ID of the first board that has it
    expect(items[1]).toContain('<span class="pcol">In Progress, Staging</span>')
    expect(items[1]).toContain('>meth-628<')
    expect(items[1]).not.toContain('pdraft')
    expect(items[1]).toContain('href="https://github.com/tangentcode/tangentswarm/pull/628"')
    expect(items[2]).toContain('<span class="pdraft">draft</span>')
    expect(items[2]).toContain('&lt;i&gt;x&lt;/i&gt;')
    // a PR on no loaded board: its repo ref, its own link from closedBy
    expect(items[3]).toContain('on no loaded board')
    expect(items[3]).toContain('>Other#7<')
    expect(items[3]).toContain('href="https://github.com/tangentcode/Other/pull/7"')
  })

  it('links only to github.com', () => {
    const bad: Board = {...P6, cards: [issue(R6, 1, 'Triage', {url: 'javascript:alert(1)'})]}
    const r = rowsOf(buildTable([bad], 'all', false, {now: NOW}))[0]
    expect(popoverHtml(r)).not.toContain('href=')
  })

  it('makes every row a popover target, also a row with no link', () => {
    const bad: Board = {...P6, cards: [issue(R6, 1, 'Triage', {url: ''})]}
    expect(tableHtml(buildTable([bad], 'all', false, {now: NOW}))).toContain('<tr class="row clickable" data-key="tangentcode/6:tangentcode/tangentswarm#1">')
  })
})

describe('one row per issue, whatever the card order (#631 item 7, #638)', () => {
  const R6 = 'tangentcode/tangentswarm'
  // PRs before and after their issue, on the same board and on another board
  const CARDS = [
    pr(R6, 701, 'In Progress', [`${R6}#700`]),
    pr(R6, 705, 'Auto Review', []),
    issue(R6, 700, 'Active'),
    pr(R6, 702, 'Auto Review', [`${R6}#700`]),
    pr(R6, 711, 'Active', [`${R6}#710`]),
    issue(R6, 710, 'Triage', {closedBy: [{ref: `${R6}#712`}]}),
    pr(R6, 712, 'Active', []),
  ]
  const later: Board = {...P4, cards: [pr(R6, 703, 'Staging', [`${R6}#700`])]}
  const earlier: Board = {...P4, key: 'tangentcode/9', number: 9, label: 'imp', cards: [pr(R6, 704, 'Staging', [`${R6}#710`])]}
  const orders: [string, Board['cards']][] = [
    ['as listed', CARDS],
    ['reversed', CARDS.slice().reverse()],
    ['issues last', [...CARDS.filter((c) => c.kind === 'pr'), ...CARDS.filter((c) => c.kind === 'issue')]],
    ['issues first', [...CARDS.filter((c) => c.kind === 'issue'), ...CARDS.filter((c) => c.kind === 'pr')]],
  ]
  for (const [name, cards] of orders) {
    it(`gives one row per issue and a PR row only for a PR with no issue: ${name}`, () => {
      const t = buildTable([earlier, {...P6, cards}, later], 'all', false, {now: NOW, sort: 'id'})
      const rows = rowsOf(t)
      expect(rows.map((r) => [rowId(r), r.kind, r.prs])).toEqual([
        ['meth-700', 'issue', 3], ['meth-705', 'pr', 1], ['meth-710', 'issue', 3]])
      expect(rows.find((r) => r.number === 705)!.noIssue).toBe('none')
      const h = tableHtml(t)
      expect(h.match(/no linked issue/g)).toHaveLength(1)
      expect(h.split('<tr').find((x) => x.includes('meth-705'))).toContain('no linked issue')
    })
  }

  it('says "issue not shown", not "no linked issue", for a PR whose issue is on another board', () => {
    const issueBoard: Board = {...P6, cards: [issue(R6, 700, 'Active', {closedBy: [{ref: `${R6}#702`}]})]}
    const prBoard: Board = {...P4, cards: [pr(R6, 701, 'Staging', [`${R6}#700`]), pr(R6, 702, 'Staging', [])]}
    const t = buildTable([issueBoard, prBoard], 'tangentcode/4', false, {now: NOW})
    expect(rowsOf(t).map((r) => [r.number, r.noIssue])).toEqual([[702, 'hidden'], [701, 'hidden']])
    const h = tableHtml(t)
    expect(h).not.toContain('no linked issue')
    expect(h.match(/issue not shown/g)).toHaveLength(2)
  })

  it('gives a search row of a closed PR no linked-issue label: its dim tooltip says why', () => {
    const b: Board = {...P6, cards: [issue(R6, 700, 'Active'),
      pr(R6, 701, 'Auto Review', [`${R6}#700`], {state: 'CLOSED', title: 'abandoned'}),
      pr(R6, 702, 'Auto Review', [], {state: 'CLOSED', title: 'abandoned too'})]}
    const t = buildTable([b], 'all', false, {now: NOW, query: 'abandoned'})
    expect(rowsOf(t).map((r) => [r.number, r.noIssue, r.dim])).toEqual([
      [702, undefined, 'closed without a merge'], [701, undefined, 'closed without a merge']])
    const h = tableHtml(t)
    expect(h).not.toContain('no linked issue')
    expect(h).not.toContain('issue not shown')
  })
})

// tangentswarm #666: a Ctrl-click or Cmd-click on a column label solos that column.
describe('the column solo (#666)', () => {
  const b: Board = {...BOARD, columns: ['Triage', 'Active', 'Auto Review', 'Deferred', 'Done', 'Canceled'], cards: [
    issue(R, 1, 'Triage', {title: 'Fix the login page', created: ago(1)}),
    issue(R, 2, 'Active', {title: 'Status page search', created: ago(2)}),
    pr(R, 3, 'Auto Review', [`${R}#2`], {title: 'Add a live search box', created: ago(2)}),
    issue(R, 4, 'Deferred', {title: 'Old idea', created: ago(3)}),                   // hidden column
    issue(R, 5, 'Done', {state: 'CLOSED', closed: ago(30), title: 'Old done'}),      // before the Done window
    issue(R, 8, 'Done', {state: 'CLOSED', closed: ago(1), title: 'Recent done'}),    // in the Done window
    issue(R, 6, 'Canceled', {title: 'Gone'}),
    pr(R, 9, 'Triage', [], {title: 'Lone triage PR'}),
  ]}
  const other: Board = {...BOARD, key: 'tangentcode/6', number: 6, label: 'imp', title: 'Implish',
    cards: [issue('tangentcode/implish', 2, 'Triage', {title: 'Parser idea'})]}
  const opts = {now: NOW}
  const dimOf = (t: ReturnType<typeof buildTable>) => Object.fromEntries(rowsOf(t).map((r) => [`${r.board.label}-${r.number}`, r.dim || '']))

  it('toggles: a Ctrl-click adds a column, a second one on it takes it out, the last one out ends the solo (#882)', () => {
    expect(clickSolo([], 'Active')).toEqual(['Active'])
    expect(clickSolo(['Active'], 'Active')).toEqual([])
    expect(clickSolo(['active'], 'Active')).toEqual([])
    const one = ['Active']
    expect(clickSolo(one, 'Triage')).toEqual(['Active', 'Triage'])
    expect(one).toEqual(['Active'])                              // the old list is not changed
    expect(clickSolo(['Active', 'Triage', 'Done'], 'triage')).toEqual(['Active', 'Done'])
  })

  it('shows the union of the soloed columns, each row once (#882)', () => {
    const t = buildTable([b], 'all', false, {...opts, solo: ['Auto Review', 'Triage']})
    expect(nums(t).sort()).toEqual([1, 2, 9])
    expect(t.solo).toEqual(['Triage', 'Auto Review'])            // in table order, not click order
    expect(t.soloRows).toBe(3)
    // #2 has a mark in both columns: one row
    expect(nums(buildTable([b], 'all', false, {...opts, solo: ['Active', 'Auto Review']}))).toEqual([2])
    // the same column twice, in another case, is one column
    expect(buildTable([b], 'all', false, {...opts, solo: ['Triage', 'triage', ' ']}).solo).toEqual(['Triage'])
  })

  it('the union shows the rows that the filters hide dimmed, and a search narrows it (#882)', () => {
    const t = buildTable([b, other], 'tangentcode/4', false, {...opts, solo: ['Triage', 'Deferred']})
    expect(dimOf(t)).toEqual({'mn-1': '', 'mn-9': '', 'mn-4': 'only in hidden columns: Deferred', 'imp-2': 'on board imp, which is not picked'})
    expect(nums(buildTable([b], 'all', false, {...opts, solo: ['Triage', 'Active'], query: 'search'}))).toEqual([2])
  })

  it('marks each soloed head and names all of them in the note (#882)', () => {
    const h = tableHtml(buildTable([b], 'all', false, {...opts, solo: ['Active', 'Triage']}))
    const heads = [...h.matchAll(/<th class="col([^"]*)"[^>]*data-col="([^"]*)" title="([^"]*)"/g)]
    expect(heads.filter((m) => m[1].includes(' solo')).map((m) => m[2])).toEqual(['Triage', 'Active'])
    for (const m of heads) expect(m[3]).toContain(m[1].includes(' solo') ? 'to take it out of the focus' : 'to add this column to the focus')
    expect(h).toContain('Focus: Triage, Active. 3 rows')
    expect((h.match(/class="tv-unsolo"/g) || []).length).toBe(1)
    expect(h.replace(/class="[^"]*"/g, '')).not.toMatch(/solo/i)   // the page text says "focus"
  })

  it('keeps a soloed column that no board has any more in the note, so the button can clear it (#882)', () => {
    const t = buildTable([b], 'all', false, {...opts, solo: ['Gone', 'Triage']})
    expect(t.solo).toEqual(['Triage', 'Gone'])
    expect(nums(t).sort()).toEqual([1, 9])
    const h = tableHtml(buildTable([b], 'all', false, {...opts, solo: ['Gone']}))
    expect(h).toContain('Focus: Gone. 0 rows')
    expect(h).toContain('class="tv-unsolo"')
  })

  it('keeps only the rows with a mark in the soloed column, the PR marks included', () => {
    const t = buildTable([b], 'all', false, {...opts, solo: ['Auto Review']})
    expect(nums(t)).toEqual([2])                                 // the issue row of the PR in Auto Review
    expect(t.solo).toEqual(['Auto Review'])
    expect(t.soloRows).toBe(1)
    expect(t.dimmed).toBe(0)
    expect(nums(buildTable([b], 'all', false, {...opts, solo: ['Triage']})).sort()).toEqual([1, 9])
  })

  it('shows dimmed the rows of the column that the filters hide: the board pick and hidden columns', () => {
    const t = buildTable([b, other], 'tangentcode/4', false, {...opts, solo: ['Triage']})
    expect(dimOf(t)).toEqual({'mn-1': '', 'mn-9': '', 'imp-2': 'on board imp, which is not picked'})
    expect(t.dimmed).toBe(1)
    expect(t.issues).toBe(1)                                     // the counts are of the lit rows
    const h = buildTable([b], 'all', false, {...opts, solo: ['Deferred']})
    expect(dimOf(h)).toEqual({'mn-4': 'only in hidden columns: Deferred'})
  })

  it('shows dimmed the Done items before the Done window, and lit the ones in it', () => {
    const t = buildTable([b], 'all', false, {...opts, solo: ['Done']})
    expect(dimOf(t)).toEqual({'mn-5': 'closed before the Done window', 'mn-8': ''})
  })

  it('draws the dimmed rows with the dim class of the search, marks the soloed head and tells how to end it', () => {
    const h = tableHtml(buildTable([b, other], 'tangentcode/4', false, {...opts, solo: ['triage']}))
    expect(h).toMatch(/<tr class="row clickable dim" data-key="[^"]+#2" title="normally filtered out: on board imp, which is not picked">/)
    expect(h).toMatch(/<th class="col solo" [^>]*data-col="Triage" title="[^"]*Ctrl-click or Escape to end the focus"/)
    expect((h.match(/<th class="col[^"]* solo"/g) || []).length).toBe(1)          // only the soloed head
    expect(h).toContain('Focus: Triage. 3 rows; 1 dimmed')
    expect(h).toContain('class="tv-unsolo"')
  })

  it('keeps the heads when the soloed column has no row, so a Ctrl-click can end it', () => {
    const h = tableHtml(buildTable([b], 'all', false, {...opts, solo: ['Active'], query: 'zzz'}))
    expect(h).toContain('data-col="Active"')
    expect(h).toContain('Focus: Active. 0 rows match "zzz"')
  })

  it('keeps only the rows that match both the solo and the search', () => {
    const t = buildTable([b, other], 'all', false, {...opts, solo: ['Triage'], query: 'login'})
    expect(nums(t)).toEqual([1])
  })

  it('gives back exactly the prior view when the solo ends', () => {
    for (const [pick, lanes, o] of [['all', true, {}], ['tangentcode/4', false, {hidden: ['triage'], sort: 'id' as const}]] as const) {
      const before = buildTable([b, other], pick, lanes, {...opts, ...o})
      buildTable([b, other], pick, lanes, {...opts, ...o, solo: ['Triage']})
      for (const s of [[], ['  '], undefined]) {
        const after = buildTable([b, other], pick, lanes, {...opts, ...o, solo: s})
        expect(after).toEqual(before)
        expect(tableHtml(after)).toBe(tableHtml(before))
      }
    }
  })

  it('never stores the solo', () => {
    const m = new Map<string, string>()
    const s = {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }}
    writeTableOpts(s, {...DEFAULT_OPTS, solo: ['Triage']})
    expect(m.get(TABLE_KEY)).not.toContain('Triage')
  })
})

// tangentswarm #665: a column with no item is left out by default; "Show empty columns" shows it.
describe('empty columns (#665)', () => {
  const R = 'tangentcode/tangentswarm'
  const B: Board = {...P6, columns: ['Triage', 'Backlog', 'Active', 'Deferred', 'Auto Review', 'Done'], cards: [
    issue(R, 1, 'Triage'), issue(R, 2, 'Deferred'), pr(R, 10, 'Auto Review', [`${R}#1`]),
  ]}
  const store = () => {
    const m = new Map<string, string>()
    return {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }}
  }
  const heads = (h: string) => [...h.matchAll(/data-col="([^"]*)"/g)].map((m) => m[1])

  it('is off by default, so an empty column is hidden', () => {
    expect(DEFAULT_OPTS.showEmpty).toBe(false)
    const t = buildTable([B], 'all', false)
    expect(t.columns).toEqual(['Triage', 'Deferred', 'Auto Review'])
    expect(heads(tableHtml(t))).toEqual(['Triage', 'Deferred', 'Auto Review'])
  })

  it('shows all columns, the empty ones too, when on; off hides them again', () => {
    const on = buildTable([B], 'all', false, {showEmpty: true})
    expect(on.columns).toEqual(['Triage', 'Backlog', 'Active', 'Deferred', 'Auto Review', 'Done'])
    expect(on.counts).toMatchObject({Backlog: 0, Active: 0, Done: 0})
    expect(heads(tableHtml(on))).toEqual(on.columns)
    expect(buildTable([B], 'all', false, {showEmpty: false}).columns).toEqual(['Triage', 'Deferred', 'Auto Review'])
  })

  it('keeps a hidden (struck-out) column that has rows, so it can be shown again', () => {
    const t = buildTable([B], 'all', false, {hidden: ['deferred']})
    expect(t.columns).toContain('Deferred')
    expect(t.hidden).toEqual(['Deferred'])
    expect(t.hiddenRows).toBe(1)
  })

  it('keeps the column of a search row that the filters hide', () => {
    const C: Board = {...B, cards: [...B.cards, issue(R, 3, 'Canceled')]}
    expect(buildTable([C], 'all', false).columns).not.toContain('Canceled')
    const t = buildTable([C], 'all', false, {query: '#3'})
    expect(t.groups[0].rows.map((r) => r.number)).toContain(3)
    for (const r of t.groups[0].rows) for (const m of r.marks) expect(t.columns).toContain(m.column)
  })

  it('keeps the head of a soloed empty column, so a Ctrl-click can end the solo', () => {
    const t = buildTable([B], 'all', false, {solo: ['Backlog']})
    expect(t.columns).toContain('Backlog')
    expect(t.solo).toEqual(['Backlog'])
    expect(tableHtml(t)).toMatch(/<th class="col[^"]* solo"[^>]*data-col="Backlog"/)
    expect(t.columns).not.toContain('Active')
  })

  it('stores the choice with the other Table options, so a reload keeps it', () => {
    const s = store()
    expect(readTableOpts(s).showEmpty).toBe(false)
    writeTableOpts(s, {...DEFAULT_OPTS, showEmpty: true})
    expect(JSON.parse(s.getItem(TABLE_KEY)!).showEmpty).toBe(true)
    expect(readTableOpts(s).showEmpty).toBe(true)
    writeTableOpts(s, {...readTableOpts(s), showEmpty: false})
    expect(readTableOpts(s).showEmpty).toBe(false)
    expect(cleanOpts({showEmpty: 'yes'}).showEmpty).toBe(false)
  })
})

// ---- tangentswarm #770: a repo can have its own ID prefix (mb for tangentcode/minbot) -----------
describe('the ID prefix of a repo (#770)', () => {
  const MB = 'tangentcode/minbot', TS = 'tangentcode/tangentswarm'
  const PREFIXES = {'tangentcode/minbot': 'mb'}
  const board = (cards: unknown[], prefixes: Record<string, string> | undefined = PREFIXES): Board =>
    ({...P6, prefixes, cards: cards as Board['cards']})
  const rows = (b: Board, opts: Partial<TableOpts> = {}) =>
    buildTable([b], 'all', false, {now: NOW, sort: 'id', ...opts}).groups.flatMap((g) => g.rows)

  it('names a minbot row mb-<N>, and the other repos of the board keep the board label', () => {
    const b = board([issue(MB, 8, 'Triage'), pr(MB, 5, 'Active', []), issue(TS, 634, 'Active')])
    expect(rows(b).map(rowId)).toEqual(['mb-5', 'mb-8', 'meth-634'])
  })

  it('keeps the board label for every row when the server sends no prefixes (an older server)', () => {
    const b: Board = {...P6, cards: [issue(MB, 8, 'Triage'), issue(TS, 634, 'Active')] as Board['cards']}
    expect(rows(b).map(rowId).sort()).toEqual(['meth-634', 'meth-8'])
  })

  it('matches the repo key in any letter case', () => {
    const b = board([issue('TangentCode/MinBot', 8, 'Triage')])
    expect(rows(b).map(rowId)).toEqual(['mb-8'])
  })

  it('sorts by the ID prefix: mb rows before meth rows, numbers in natural order', () => {
    const b = board([issue(TS, 2, 'Triage'), issue(MB, 10, 'Triage'), issue(MB, 9, 'Triage')])
    expect(rows(b).map(rowId)).toEqual(['mb-9', 'mb-10', 'meth-2'])
  })

  it('finds a minbot row by mb-<N> and not by meth-<N>; a linked minbot PR by its mb ID too', () => {
    const b = board([issue(MB, 8, 'Triage'), pr(MB, 9, 'Active', [`${MB}#8`])])
    const r = rows(b).find((x) => x.number === 8)!
    expect(matchRow(r, 'mb-8')).toBe(true)
    expect(matchRow(r, 'meth-8')).toBe(false)
    expect(matchRow(r, 'mb-9')).toBe(true)
    expect(rows(b, {query: 'mb-8'}).map(rowId)).toEqual(['mb-8'])
  })

  it('shows the mb ID in the popover, for the row and for its linked PR', () => {
    const b = board([issue(MB, 8, 'Triage'), pr(MB, 9, 'Active', [`${MB}#8`])])
    const h = popoverHtml(rows(b).find((x) => x.number === 8)!)
    expect(h).toContain('mb-8')
    expect(h).toContain('mb-9')
    expect(h).not.toContain('meth-')
  })

  it('shows the mb ID in the table cell', () => {
    const b = board([issue(MB, 8, 'Triage'), issue(TS, 634, 'Active')])
    const h = tableHtml(buildTable([b], 'all', false, {now: NOW}))
    expect(h).toContain('>mb-8<')
    expect(h).toContain('>meth-634<')
    expect(h).not.toContain('meth-8')
  })
})

describe('Merge Queue right before Staging (#776)', () => {
  // The Status options of the live boards, in the order the server sends them (Project 4 first).
  const P4COLS = ['Inbox', 'Deferred', 'Discuss', 'Triage', 'Backlog', 'Active', 'Blocked', 'In Progress', 'Auto Review',
    'Merge Queue', 'Needs Input', 'Human Review', 'Ready', 'Staging', 'Done', 'Canceled']
  const P6COLS = ['Inbox', 'Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Needs Input', 'Staging',
    'Human Review', 'Ready', 'Done', 'Canceled', 'Blocked']
  const P8COLS = ['Inbox', 'Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Needs Input', 'Ready',
    'Staging', 'Human Review', 'Done', 'Canceled', 'Blocked']
  const WANT = ['Inbox', 'Deferred', 'Discuss', 'Triage', 'Backlog', 'Active', 'Blocked', 'In Progress', 'Auto Review',
    'Needs Input', 'Human Review', 'Merge Queue', 'Staging', 'Ready', 'Done']
  const R4 = 'tangentcode/minnow'
  const statuses = ['Auto Review', 'Merge Queue', 'Needs Input', 'Human Review', 'Ready', 'Staging']
  const cards = statuses.map((st, i) => issue(R4, 100 + i, st, {created: ago(i + 1), moved: ago(i + 1)}))
  const boards = (): Board[] => [
    {number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', columns: P4COLS, cards},
    {number: 6, key: 'tangentcode/6', owner: 'tangentcode', label: 'meth', columns: P6COLS, cards: []},
    {number: 8, key: 'tangentcode/8', owner: 'tangentcode', label: 'tcode', columns: P8COLS, cards: []},
  ]

  it('orders the Table columns with Merge Queue right before Staging', () => {
    const t = buildTable(boards(), 'all', false, {now: NOW, showEmpty: true})
    expect(t.columns).toEqual(WANT)
  })

  it('keeps the order when empty columns are hidden', () => {
    const t = buildTable(boards().slice(0, 1), 'all', false, {now: NOW, showEmpty: false})   // no empty board (#1070)
    expect(t.columns).toEqual(['Auto Review', 'Needs Input', 'Human Review', 'Merge Queue', 'Staging', 'Ready'])
  })

  it('furthest along: Ready, then Staging, then Merge Queue, then Human Review (#892)', () => {
    const t = buildTable(boards(), 'all', false, {now: NOW, sort: 'furthest'})
    // Ready (104), Staging (105), Merge Queue (101), Human Review (103), Needs Input (102), Auto Review (100)
    expect(nums(t)).toEqual([104, 105, 101, 103, 102, 100])
  })

  it('columnOrder: moves only Merge Queue and Ready, case-insensitively', () => {
    expect(columnOrder(['A', 'merge queue', 'Needs Input', 'Ready', 'STAGING', 'Done']))
      .toEqual(['A', 'Needs Input', 'merge queue', 'STAGING', 'Ready', 'Done'])
  })

  it('columnOrder: without Staging, after the last of Needs Input and Human Review', () => {
    expect(columnOrder(['A', 'Merge Queue', 'Human Review', 'Needs Input', 'Done']))
      .toEqual(['A', 'Human Review', 'Needs Input', 'Merge Queue', 'Done'])
    // nothing to place it after: no change
    expect(columnOrder(['A', 'Merge Queue', 'Done'])).toEqual(['A', 'Merge Queue', 'Done'])
  })

  it('columnOrder: Pre-Merge goes right before Merge Queue, before Merging (tangentswarm #795)', () => {
    expect(columnOrder(['A', 'Auto Review', 'Pre-Merge', 'Merge Queue', 'Needs Input', 'Ready', 'Merging', 'Done']))
      .toEqual(['A', 'Auto Review', 'Needs Input', 'Pre-Merge', 'Merge Queue', 'Merging', 'Ready', 'Done'])
    expect(columnOrder(['Pre-Merge', 'Merge Queue', 'Ready', 'Staging']))
      .toEqual(['Pre-Merge', 'Merge Queue', 'Staging', 'Ready'])
  })

  it('columnOrder: never before Human Review when a Staging comes earlier (tangentswarm #814)', () => {
    // Project 4 (mn): Merging after Human Review and Ready. Project 6 (meth): Staging before Human Review.
    const mn: Board = {number: 4, columns: ['Todo', 'In Progress', 'Auto Review', 'Human Review', 'Ready', 'Pre-Merge', 'Merge Queue', 'Merging', 'Done']}
    const meth: Board = {number: 6, columns: ['Todo', 'In Progress', 'Staging', 'Human Review', 'Done']}
    const cols = sharedColumns([meth, mn])
    expect(cols.indexOf('Staging')).toBeLessThan(cols.indexOf('Human Review'))
    const order = columnOrder(cols)
    expect(order.indexOf('Pre-Merge')).toBeGreaterThan(order.indexOf('Human Review'))
    expect(order.slice(order.indexOf('Pre-Merge'))).toEqual(['Pre-Merge', 'Merge Queue', 'Merging', 'Ready', 'Done'])
    // the other columns keep their order
    const others = (l: string[]) => l.filter((c) => !['Pre-Merge', 'Merge Queue', 'Ready'].includes(c))
    expect(others(order)).toEqual(others(cols))
  })

  it('columnOrder: only a Staging before Human Review: right after the last of them (tangentswarm #814)', () => {
    expect(columnOrder(['A', 'Staging', 'Human Review', 'Ready', 'Merge Queue', 'Done']))
      .toEqual(['A', 'Staging', 'Human Review', 'Merge Queue', 'Ready', 'Done'])
    expect(columnOrder(['Merge Queue', 'Pre-Merge', 'Staging', 'Needs Input', 'Done']))
      .toEqual(['Staging', 'Needs Input', 'Pre-Merge', 'Merge Queue', 'Done'])
    // a Staging before and a Merging after: the later one
    expect(columnOrder(['Merge Queue', 'STAGING', 'human review', 'merging', 'Done']))
      .toEqual(['STAGING', 'human review', 'Merge Queue', 'merging', 'Done'])
  })

  it('columnOrder: no Merge Queue: only Ready moves, and the input is not changed', () => {
    const cols = ['A', 'Ready', 'Staging']
    expect(columnOrder(cols)).toEqual(['A', 'Staging', 'Ready'])
    expect(cols).toEqual(['A', 'Ready', 'Staging'])
    const mq = ['Staging', 'Merge Queue']
    expect(columnOrder(mq)).toEqual(['Merge Queue', 'Staging'])
    expect(mq).toEqual(['Staging', 'Merge Queue'])
  })
})

describe('Ready between Merging and Done (#892)', () => {
  const RAW = ['Auto Review', 'Pre-Merge', 'Merge Queue', 'Human Review', 'Ready', 'Merging', 'Done']
  const WANT = ['Auto Review', 'Human Review', 'Pre-Merge', 'Merge Queue', 'Merging', 'Ready', 'Done']
  const R = 'tangentcode/minnow'

  it('the Table shows the lifecycle order', () => {
    const t = buildTable([{number: 4, columns: RAW, cards: [issue(R, 1, 'Ready')]}], 'all', false, {now: NOW, showEmpty: true})
    expect(t.columns).toEqual(WANT)
  })

  it('a Merging that only a card has: Ready still goes between it and Done', () => {
    const b: Board = {number: 4, columns: ['Human Review', 'Ready', 'Done', 'Canceled'], cards: [issue(R, 1, 'Merging'), issue(R, 2, 'Ready')]}
    const t = buildTable([b], 'all', false, {now: NOW, showEmpty: true})
    expect(t.columns).toEqual(['Human Review', 'Merging', 'Ready', 'Done'])
  })
})

describe('the shape of an issue mark (#1017)', () => {
  const VID = 'tangentcode/avo-demos'
  const vid = (extra: Partial<Board> = {}): Board => ({number: 13, key: 'tangentcode/13', owner: 'tangentcode', label: 'vid', title: 'Videos',
    columns: ['Triage', 'Backlog', 'Active', 'In Progress', 'Done'], tracking_only: true, card_icon: 'triangle',
    cards: [issue(VID, 1, 'Active'), issue(VID, 2, 'Active', {labels: ['swarm']}), pr(VID, 3, 'In Progress', [`${VID}#2`])], ...extra})
  const icons = (b: Board) => tableRows([b]).flatMap((r) => r.marks.map((m) => [m.kind, m.number, m.icon || '']))
  const html = (b: Board) => tableHtml(buildTable([b], 'all', false, {now: NOW}))

  it('is a triangle on a tracking-only board, and a square and a diamond for an opted-in ticket', () => {
    expect(icons(vid())).toEqual([['issue', 1, 'triangle'], ['issue', 2, ''], ['pr', 3, '']])
  })

  it('stays a square on every other board, also for a ticket with the label', () => {
    expect(icons(vid({tracking_only: false, card_icon: 'square'})).every((m) => m[2] === '')).toBe(true)
    expect(icons(P6).every((m) => m[2] === '')).toBe(true)
  })

  it('can be another shape per board, and an unknown shape is a square', () => {
    expect(icons(vid({card_icon: 'play'}))[0]).toEqual(['issue', 1, 'play'])
    expect(icons(vid({card_icon: 'constructor'}))[0]).toEqual(['issue', 1, ''])
  })

  it('draws the triangle as an SVG path in the color of its column', () => {
    const h = html(vid())
    expect(h.match(/<span class="sq issue triangle" data-tone="active"[^>]*><svg [^>]*><path d="[^"]+"\/><\/svg><\/span>/g)).toHaveLength(1)
    expect(h.match(/<span class="sq issue" data-tone="active"[^>]*><\/span>/g)).toHaveLength(1)
    const css = readFileSync(new URL('./style.css', import.meta.url), 'utf8')
    expect(css).toMatch(/\.sq\.issue svg \{[^}]*stroke-linejoin: round/)
  })
})
