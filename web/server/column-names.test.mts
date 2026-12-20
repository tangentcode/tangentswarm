// @vitest-environment node
// tangentswarm #690: the status page shows a blocked card in "Blocked", never in a "Parked"
// column. The swarm's own names of a column ("Parked", "Pending") come from the Project 4
// snapshot, from swarm move rows and from the configured columns; they map to the live names.
import {describe, expect, it} from 'vitest'
import {liveColumn, liveColumns} from './column-names.mts'
import {inboxColumns} from './board-list.mts'
import {createBoardStore, type Board} from './board-store.mts'

// The Status options of Project 4 on GitHub, as the board query gives them.
const P4_OPTIONS = ['Inbox', 'Deferred', 'Discuss', 'Triage', 'Backlog', 'Active', 'Blocked', 'In Progress',
  'Auto Review', 'Needs Input', 'Human Review', 'Ready', 'Staging', 'Done', 'Canceled']

describe('liveColumn', () => {
  it('maps the legacy "Parked" name to "Blocked"', () => {
    expect(liveColumn('Parked', P4_OPTIONS)).toBe('Blocked')
    expect(liveColumn('Parked', [])).toBe('Blocked')
    expect(liveColumn('Parked', undefined)).toBe('Blocked')
  })

  it('maps the internal "Pending" key to the live "Staging" option', () => {
    expect(liveColumn('Pending', P4_OPTIONS)).toBe('Staging')
    expect(liveColumn('Pending', null)).toBe('Merging')  // tangentswarm #795: the new name with no options
  })

  it('maps "Pending" and "Staging" to "Merging" on a board whose option is renamed (tangentswarm #795)', () => {
    const opts = P4_OPTIONS.map((o) => (o === 'Staging' ? 'Merging' : o))
    expect(liveColumn('Pending', opts)).toBe('Merging')
    expect(liveColumn('Staging', opts)).toBe('Merging')
    expect(liveColumn('Merging', P4_OPTIONS)).toBe('Staging')  // before the rename: the live name
  })

  it('keeps a name that is a live option, and any other name', () => {
    expect(liveColumn('Blocked', P4_OPTIONS)).toBe('Blocked')
    expect(liveColumn('In Progress', P4_OPTIONS)).toBe('In Progress')
    expect(liveColumn('Deferred', ['Backlog'])).toBe('Deferred')
    expect(liveColumn('', P4_OPTIONS)).toBe('')
  })

  it('keeps an old name that the board still has as an option', () => {
    expect(liveColumn('Pending', ['Backlog', 'Pending', 'Done'])).toBe('Pending')
    expect(liveColumn('Parked', ['Backlog', 'Parked'])).toBe('Parked')
  })
})

describe('liveColumns', () => {
  it('gives the configured columns (internal keys) as live names, each once', () => {
    expect(liveColumns(['Backlog', 'Pending', 'Parked', 'Blocked', 'Done'])).toEqual(['Backlog', 'Merging', 'Blocked', 'Done'])
    expect(liveColumns(undefined)).toEqual([])
  })
})

describe('the Project 4 snapshot on the board', () => {
  it('puts the blocked-labeled cards of the snapshot in Blocked, with no Parked column', () => {
    // the snapshot names the blocked cards "Parked" (hr-gate, active-gate)
    const snap = [120, 819, 823].map((n) => ({status: 'Parked', number: n, labels: ['blocked']}))
    const cards = snap.map((s) => ({...s, status: liveColumn(s.status, P4_OPTIONS)}))
    const columns = inboxColumns(P4_OPTIONS, cards)
    expect(columns).not.toContain('Parked')
    expect(columns.filter((c) => c === 'Blocked')).toHaveLength(1)
    expect(cards.every((c) => c.status === 'Blocked')).toBe(true)
  })
})

describe('board store', () => {
  const p4 = (status: string): Board => ({owner: 'tangentcode', number: 4, options: P4_OPTIONS,
    cards: [{id: 'I1', status, repo: 'tangentcode/platform', number: 120, moved: '2026-12-18T00:00:00.000Z'}]})
  const store = (b: Board) => {
    const s = createBoardStore({ttlMs: 60000, fetchBoard: async () => b})
    return s
  }

  it('a swarm move to "Parked" puts the card in Blocked', async () => {
    const s = store(p4('Active'))
    await s.entry({owner: 'tangentcode', number: 4})
    expect(s.applyMove('I1', 'Parked', '2026-12-18T01:00:00.000Z')).toBe('moved')
    expect(s.get({owner: 'tangentcode', number: 4})!.board!.cards![0].status).toBe('Blocked')
  })

  it('a swarm move to the internal "Pending" key puts the card in Staging', async () => {
    const s = store(p4('Active'))
    await s.entry({owner: 'tangentcode', number: 4})
    s.applyMove('I1', 'Pending', '2026-12-18T01:00:00.000Z')
    expect(s.get({owner: 'tangentcode', number: 4})!.board!.cards![0].status).toBe('Staging')
  })

  it('a repeated legacy move onto a Blocked card is the same column, not a move', async () => {
    let changes = 0
    const s = createBoardStore({ttlMs: 60000, fetchBoard: async () => p4('Blocked'), onChange: () => { changes += 1 }})
    await s.entry({owner: 'tangentcode', number: 4})
    const before = changes
    expect(s.applyMove('I1', 'Parked', '2026-12-18T01:00:00.000Z')).toBe('same')
    expect(changes).toBe(before)
  })

  it('a persisted cache with a "Parked" card loads it as Blocked', () => {
    const s = createBoardStore({ttlMs: 60000, fetchBoard: async () => { throw new Error('no fetch') }})
    s.load({boards: [{number: 4, owner: 'tangentcode', at: Date.now(), board: p4('Parked')}]})
    expect(s.get({owner: 'tangentcode', number: 4})!.board!.cards![0].status).toBe('Blocked')
  })
})
