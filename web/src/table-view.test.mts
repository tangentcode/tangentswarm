// @vitest-environment node
// tangentswarm #629: the Table view: one row per open issue, a narrow Kanban grid on the left.
import {describe, expect, it} from 'vitest'
import {buildTable, markTip, tableHtml, tableRows, type Row} from './table-view.ts'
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
  it('uses the union of the loaded board columns, without Done and Canceled, and marks the ones a board lacks', () => {
    const t = buildTable([P4, P6], 'all', true)
    expect(t.columns).toEqual(['Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Staging'])
    expect(t.only).toEqual(['Active', 'Auto Review', 'Staging'])
  })

  it('makes one group per board with swimlanes on', () => {
    const t = buildTable([P4, P6], 'all', true)
    expect(t.groups.map((g) => [g.tag!.label, g.rows.map((r) => r.number)])).toEqual([['mn', [881]], ['meth', [629, 627, 640]]])
    expect([t.issues, t.prs]).toEqual([3, 5])
  })

  it('makes one group sorted by column with swimlanes off', () => {
    const t = buildTable([P4, P6], 'all', false)
    expect(t.groups).toHaveLength(1)
    expect(t.groups[0].tag).toBeNull()
    expect(t.groups[0].rows.map((r) => r.number)).toEqual([629, 627, 881, 640])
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
    expect(t.groups[0].rows.map((r) => r.number)).toEqual([629, 627, 640])
    expect(t.columns).toEqual(['Triage', 'Backlog', 'Active', 'In Progress', 'Auto Review', 'Staging'])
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
    expect(heads).toEqual([...t.columns, '#', 'Board', 'Ticket'])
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
