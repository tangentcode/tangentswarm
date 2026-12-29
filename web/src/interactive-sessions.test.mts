// tangentswarm #895: interactive user-driven sessions: the blue icon, and the outer join of the
// Table rows with the interactive windows of the windows snapshot. #919: the rows show only with
// "Show interactive windows" on, so build() turns it on.
import {describe, expect, it} from 'vitest'
import {iconState, paintIcons, retarget, workersOf} from './worker-icon.ts'
import {ageCell, buildTable, cleanOpts, createdCell, DEFAULT_OPTS, readTableOpts, refreshSessions, rowId, rowKeys, TABLE_KEY, writeTableOpts, sessionsStale, sortRows, sortStale, tableHtml, type Row, type Table} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const R = 'tangentcode/dol'
const SID = '0123abcd-0123-4567-89ab-0123456789ab'
const NOW = Date.parse('2026-12-28T12:00:00Z')
const user = (name: string, state: string, pane: string, extra: Record<string, unknown> = {}) =>
  ({name, state, pane, interactive: true, repo: R, branch: `b-${name}`, last_activity_at: 1000, ticket_info: {repo: R, number: null, pr: null},
    ...(state === 'shell' ? {found_session: SID} : {}), ...extra})
const onPr = (n: number) => ({ticket_info: {repo: R, number: null, pr: {number: n}}})
const worker = (name: string, state: string, pane: string, number: number) => ({name, state, pane, interactive: false, ticket_info: {repo: R, number}})
const snap = (windows: object[], parked: object[] = []) => workersOf({ok: true, windows, parked})
const card = (number: number, status = 'In Progress', extra: object = {}) =>
  ({id: `I${number}`, kind: 'issue', repo: R, number, title: `ticket ${number}`, status, state: 'OPEN', labels: [], created: '2026-12-01T00:00:00Z', ...extra})
const board = (number: number, cards: object[]): Board =>
  ({key: `t/${number}`, number, label: `p${number}`, title: `P${number}`, columns: ['Backlog', 'In Progress', 'Needs Input', 'Done'], cards}) as unknown as Board
const build = (boards: Board[], workers: ReturnType<typeof snap> | null, opts: object = {}, pick: string | string[] = 'all', lanes = false): Table =>
  buildTable(boards, pick, lanes, {now: NOW, workers, showInteractive: true, ...opts})
const rows = (t: Table): Row[] => t.groups.flatMap((g) => g.rows)
const sessions = (t: Table): string[] => rows(t).filter((r) => r.kind === 'session').map((r) => r.title)
const ref = (n: number) => `${R}#${n}`

describe('the icon of a session', () => {
  it('is a disk while the agent runs and a ring when none runs', () => {
    const idx = snap([user('a', 'working', '%1'), user('b', 'idle', '%2'), user('c', 'blocked', '%3'), user('d', 'limit', '%4'), user('e', 'shell', '%5')])
    expect([1, 2, 3, 4, 5].map((n) => iconState(idx, [`window:%${n}`]).cls)).toEqual(['user', 'user', 'user', 'user', 'user-off'])
  })
  it('shows on a ticket row through the PR of its branch; Needs Input shows with no agent', () => {
    expect(iconState(snap([user('a', 'working', '%1', onPr(5))]), [ref(5)], true).cls).toBe('user')
    expect(iconState(snap([user('a', 'shell', '%1', onPr(5))]), [ref(5)]).cls).toBe('user-off')
    expect(iconState(snap([user('a', 'shell', '%1', onPr(5))]), [ref(5)], true).cls).toBe('input')
  })
  it('a swarm worker of the same rank goes first, in each window order', () => {
    const u = user('a', 'working', '%1', onPr(5)), w = worker('dol-5-x', 'working', '%2', 5)
    expect(iconState(snap([u, w]), [ref(5)]).cls).toBe('working')
    expect(iconState(snap([w, u]), [ref(5)]).cls).toBe('working')
    expect(iconState(snap([user('a', 'working', '%1', onPr(6)), w]), [ref(6), ref(5)]).cls).toBe('working')   // over two refs
  })
  it('a snapshot of an older server has no interactive window', () => {
    const old = {...user('a', 'working', '%1', onPr(5)), interactive: undefined}
    expect(iconState(snap([old]), [ref(5)]).cls).toBe('working')
    expect(sessions(build([board(1, [])], snap([old])))).toEqual([])
  })
})

describe('the outer join', () => {
  it('gives a window with no ticket a row with a blue icon that opens its pane', () => {
    const idx = snap([user('dol-cert-caller', 'shell', '%612')])
    const t = build([board(1, [card(1)])], idx)
    expect(sessions(t)).toEqual(['dol-cert-caller'])
    const html = tableHtml(t, undefined, idx, null, NOW)
    expect(html).toContain('dol-cert-caller')
    expect(html).toContain('class="wicon w-user-off" data-wrefs="window:%612" data-wlabel=')   // no data-tone: blue (#917)
    expect(retarget(idx, 'window:%612', null).target).toEqual({mode: 'pane', id: '%612'})
    expect(t.shown).toBe(1)    // the counts are of tickets
    expect(t.issues).toBe(1)
    const only = build([board(1, [])], idx)
    expect(tableHtml(only, undefined, idx, null, NOW)).toContain('dol-cert-caller')
  })
  it('gives no second row to a window that its ticket row shows', () => {
    const t = build([board(1, [card(5)])], snap([user('a', 'working', '%1', onPr(5))]))
    expect(rows(t).map((r) => r.kind)).toEqual(['issue'])
  })
  it('keeps the row when the ticket row shows another worker, or is done', () => {
    const u = user('a', 'working', '%1', onPr(5))
    expect(sessions(build([board(1, [card(5)])], snap([u, worker('dol-5-x', 'idle', '%2', 5)])))).toEqual(['a'])
    const done = card(5, 'Done', {state: 'CLOSED', closed: '2026-12-28T00:00:00Z'})
    expect(sessions(build([board(1, [done])], snap([u])))).toEqual(['a'])
  })
  it('joins with the tickets of all boards, and shows the other windows for each pick', () => {
    const boards = [board(1, [card(1)]), board(2, [card(5)])]
    const idx = snap([user('a', 'working', '%1', onPr(5)), user('b', 'working', '%2')])
    expect(sessions(build(boards, idx, {}, 't/1'))).toEqual(['b'])
  })
  it('keeps a row whose ticket has the same number in another repo', () => {
    const other = {...card(5), repo: 'tangentcode/other'}
    expect(sessions(build([board(1, [other])], snap([user('a', 'working', '%1', onPr(5))])))).toEqual(['a'])
  })
  it('has a lane of its own', () => {
    const t = build([board(1, [card(1)]), board(2, [])], snap([user('a', 'working', '%1')]), {}, 'all', true)
    expect(t.groups.map((g) => g.tag?.label)).toEqual(['p1', 'p2', 'tmux'])
    expect(tableHtml(t)).toContain('1 session<')
  })
  it('is found by a search, and is out of a column or label focus', () => {
    const idx = snap([user('dol-cert-caller', 'idle', '%1')])
    const b = [board(1, [card(1)])]
    expect(rows(build(b, idx, {query: 'cert'})).map((r) => r.title)).toEqual(['dol-cert-caller'])
    expect(sessions(build(b, idx, {query: 'ticket'}))).toEqual([])
    expect(sessions(build(b, idx, {solo: ['In Progress']}))).toEqual([])
    expect(sessions(build(b, idx, {labelSolo: 'bug'}))).toEqual([])
  })
  it('sorts with no NaN, and has no ticket events', () => {
    const idx = snap([user('a', 'shell', '%1'), user('b', 'working', '%2')])
    const t = build([board(1, [card(1)])], idx)
    for (const sort of ['created', 'furthest', 'id', 'age'] as const) expect(sortRows(rows(t), t.columns, sort)).toHaveLength(3)
    expect(sortRows(rows(t), t.columns, 'furthest')[0].kind).toBe('issue')
    expect(sortRows(rows(t), t.columns, 'worker', false, {workers: idx}).map((r) => r.title)).toEqual(['b', 'a', 'ticket 1'])
    const s = rows(t).find((r) => r.kind === 'session')!
    expect(rowKeys(s)).toEqual([])
    expect(ageCell(s, {}, NOW)).not.toContain('clickable')
  })
  it('escapes the names', () => {
    const idx = snap([user('<b>x', 'idle', '%1', {branch: '<i>y'})])
    const html = tableHtml(build([board(1, [])], idx), undefined, idx)
    expect(html).not.toContain('<b>x')
    expect(html).not.toContain('<i>y')
  })
})

describe('a new snapshot', () => {
  const b = [board(1, [card(5)])]
  it('draws again when a session comes, goes or joins a ticket, not when its state changes', () => {
    const none = build(b, null)
    expect(sessionsStale(none, null)).toBe(false)
    const one = snap([user('a', 'working', '%1')])
    expect(sessionsStale(none, one)).toBe(true)
    const t = build(b, one)
    expect(sortStale(t, {workers: one})).toBe(false)
    expect(sessionsStale(t, one)).toBe(false)
    expect(sessionsStale(t, snap([user('a', 'shell', '%1', {last_activity_at: 2000})]))).toBe(false)
    expect(sessionsStale(t, snap([]))).toBe(true)
    expect(sessionsStale(t, snap([user('a', 'working', '%1', onPr(5))]))).toBe(true)
  })
  it('draws again when new activity changes the order of a sort by time, and only then', () => {
    const at = (a: number, c: number) => snap([user('a', 'working', '%1', {last_activity_at: a}), user('c', 'working', '%2', {last_activity_at: c})])
    for (const sort of ['recent', 'furthest', 'age', 'created'] as const)   // created: no agent start is known (#919)
      for (const rev of [false, true]) for (const lanes of [false, true]) {
      const boards = [...b, board(2, [])]
      const t = build(boards, at(100, 200), {sort, rev}, 'all', lanes)
      expect(sessions(t)).toEqual(rev ? ['a', 'c'] : ['c', 'a'])
      expect(sessionsStale(t, at(150, 250))).toBe(false)    // newer times, the same order
      expect(sessionsStale(t, at(300, 200))).toBe(true)
      expect(sessions(build(boards, at(300, 200), {sort, rev}, 'all', lanes))).toEqual(rev ? ['c', 'a'] : ['a', 'c'])
    }
    for (const sort of ['id', 'worker'] as const) {
      const t = build(b, at(100, 200), {sort})
      expect(sessionsStale(t, at(300, 200))).toBe(false)    // the time is no part of these sorts
      expect(sessions(build(b, at(300, 200), {sort}))).toEqual(sessions(t))
    }
    // Created with a known agent start: a fixed order, so new activity moves no row (#919).
    const from = (x: number) => snap([user('a', 'working', '%1', {started_at: 50, last_activity_at: x}), user('c', 'working', '%2', {started_at: 60, last_activity_at: 200})])
    const t = build(b, from(100), {sort: 'created'})
    expect(sessions(t)).toEqual(['c', 'a'])
    expect(sessionsStale(t, from(300))).toBe(false)
  })
  it('draws again when a session moves past a ticket row', () => {
    const cards = [board(1, [card(5, 'In Progress', {updated: '2026-12-28T11:00:00Z'})])]
    const s = (iso: string) => snap([user('a', 'working', '%1', {last_activity_at: Date.parse(iso) / 1000})])
    const t = build(cards, s('2026-12-28T10:00:00Z'), {sort: 'recent'})
    expect(rows(t).map((r) => r.kind)).toEqual(['issue', 'session'])
    expect(sessionsStale(t, s('2026-12-28T11:30:00Z'))).toBe(true)
    expect(sessionsStale(t, s('2026-12-28T10:30:00Z'))).toBe(false)
  })
  it('paints the icon of a session row in place', () => {
    const el = {dataset: {wrefs: 'window:%1'}, className: '', title: '', setAttribute() {}}
    paintIcons({querySelectorAll: () => [el]} as unknown as ParentNode, snap([user('a', 'shell', '%1')]))
    expect(el.className).toBe('wicon w-user-off')
  })
})

// tangentswarm #919: the rows of the interactive windows are hidden by default.
describe('Show interactive windows', () => {
  const b = [board(1, [card(1), card(5)]), board(2, [])]
  const iso = (s: string) => Date.parse(s) / 1000
  const table = (workers: ReturnType<typeof snap>, opts: object = {}, lanes = false) => buildTable(b, 'all', lanes, {now: NOW, workers, ...opts})

  it('is off by default: no session row and no session lane, also in a search', () => {
    expect(DEFAULT_OPTS.showInteractive).toBe(false)
    const idx = snap([user('dol-cert-caller', 'working', '%1')])
    expect(sessions(table(idx))).toEqual([])
    expect(table(idx, {}, true).groups.map((g) => g.tag?.label)).toEqual(['p1', 'p2'])
    expect(sessions(table(idx, {query: 'cert'}))).toEqual([])
    expect(sessions(table(idx, {showInteractive: true}))).toEqual(['dol-cert-caller'])
  })
  it('is stored with the other Table options; a state stored before #919 reads as off', () => {
    const m = new Map<string, string>()
    const s = {getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }}
    expect(readTableOpts(s).showInteractive).toBe(false)
    writeTableOpts(s, {...DEFAULT_OPTS, showInteractive: true})
    expect(readTableOpts(s).showInteractive).toBe(true)
    writeTableOpts(s, {...readTableOpts(s), showInteractive: false})
    expect(readTableOpts(s).showInteractive).toBe(false)
    m.set(TABLE_KEY, JSON.stringify({sort: 'id', showEmpty: true}))
    expect(readTableOpts(s)).toMatchObject({sort: 'id', showEmpty: true, showInteractive: false})
    expect(cleanOpts({showInteractive: 'yes'}).showInteractive).toBe(false)
  })
  it('shows a dash as the ID, and "tmux" still finds the row', () => {
    const idx = snap([user('a', 'working', '%1')])
    const t = table(idx, {showInteractive: true})
    expect(rowId(rows(t).find((r) => r.kind === 'session')!)).toBe('-')
    expect(tableHtml(t, undefined, idx, null, NOW)).toMatch(/<span class="id mono"><span class="muted"[^>]*>-<\/span><\/span>/)
    expect(sessions(table(idx, {showInteractive: true, query: 'tmux'}))).toEqual(['a'])
    expect(rows(table(idx, {showInteractive: true, sort: 'id'})).map((r) => r.kind)).toEqual(['issue', 'issue', 'session'])
  })
  it('does not change the ticket rows or their icons', () => {
    const idx = snap([user('a', 'working', '%1', onPr(5)), user('c', 'idle', '%3'), worker('dol-1-x', 'working', '%2', 1)])
    const off = table(idx), on = table(idx, {showInteractive: true})
    const tickets = (t: Table) => rows(t).filter((r) => r.kind !== 'session')
    expect(tickets(off)).toEqual(tickets(on))
    expect(rows(off)).toHaveLength(2)
    expect([off.shown, off.issues, off.counts]).toEqual([on.shown, on.issues, on.counts])
    const html = tableHtml(off, undefined, idx, null, NOW)
    expect(html).toContain('wicon w-working')
    expect(html).toMatch(/wicon w-user"[^>]*data-tone="active"/)   // the ticket of the session keeps its icon, in its status color (#917)
  })
  it('sorts by the start of the agent and by the last activity, among the ticket rows', () => {
    // The tickets were created on 2026-12-01.
    const idx = snap([
      user('old', 'working', '%1', {started_at: iso('2026-11-01T00:00:00Z'), last_activity_at: iso('2026-12-28T11:59:00Z')}),
      user('new', 'idle', '%2', {started_at: iso('2026-12-20T00:00:00Z'), last_activity_at: iso('2026-12-28T09:00:00Z')}),
    ])
    const titles = (sort: string, touched = {}) => rows(table(idx, {showInteractive: true, sort, touched})).map((r) => r.title)
    expect(titles('created')).toEqual(['new', 'ticket 5', 'ticket 1', 'old'])
    expect(titles('age', {[ref(1)]: iso('2026-12-28T10:00:00Z')})).toEqual(['old', 'ticket 1', 'new', 'ticket 5'])
    const [old] = rows(table(idx, {showInteractive: true})).filter((r) => r.title === 'old')
    expect(createdCell(old, NOW)).toContain('>57d<')
    expect(ageCell(old, {}, NOW)).toContain('>1m<')
  })
  it('with no agent start, the hourglass is a dash and the last activity gives the order', () => {
    const idx = snap([user('a', 'shell', '%1', {last_activity_at: iso('2026-12-20T00:00:00Z')})])
    const t = table(idx, {showInteractive: true})
    expect(rows(t)[0].title).toBe('a')
    expect(createdCell(rows(t)[0], NOW)).toContain('>-<')
  })
  it('a new snapshot draws nothing again while off, and gives new times to the drawn rows while on', () => {
    const at = (n: number) => snap([user('a', 'working', '%1', {last_activity_at: iso('2026-12-28T11:00:00Z') + n})])
    const off = table(snap([]))
    expect(sessionsStale(off, at(0))).toBe(false)
    expect(refreshSessions(off, at(0))).toBe(false)
    const touched = {[ref(1)]: iso('2026-12-28T10:00:00Z'), [ref(5)]: iso('2026-12-28T09:00:00Z')}
    const on = table(at(0), {showInteractive: true, sort: 'age', touched})
    expect(sessionsStale(on, at(1800), touched)).toBe(false)
    expect(refreshSessions(on, at(0))).toBe(false)
    expect(refreshSessions(on, at(1800))).toBe(true)
    expect(ageCell(rows(on)[0], touched, NOW)).toContain('>30m<')
  })
})
