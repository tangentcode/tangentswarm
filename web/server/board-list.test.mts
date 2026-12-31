// @vitest-environment node
// tangentswarm #512: the Boards view lists every open project of the org under a short label.
// No GitHub here: fetchProjects is a fake.
import {describe, expect, it} from 'vitest'
import {cleanPrefixes, columnIndex, createProjectLists, defaultLabel, inboxColumns, mergeBoards, pickBoards, swarmKeysOf, type Project} from './board-list.mts'

const CONFIGURED = [
  {number: 4, owner: 'tangentcode', repos: ['tangentcode/platform'], columns: ['Backlog', 'Done'], name: 'platform'},
  {number: 6, owner: 'tangentcode', repos: ['tangentcode/tangentswarm'], columns: ['Backlog', 'Done'], name: 'tangentswarm'},
]
const PROJECTS: Project[] = [
  {owner: 'tangentcode', number: 9, title: 'BEX', url: 'https://github.com/orgs/tangentcode/projects/9'},
  {owner: 'tangentcode', number: 4, title: 'Platform Work', url: 'https://github.com/orgs/tangentcode/projects/4'},
  {owner: 'tangentcode', number: 5, title: 'implish'},
  {owner: 'tangentcode', number: 6, title: 'Methodology'},
  {owner: 'tangentcode', number: 7, title: 'Old plans', closed: true},
  {owner: 'tangentcode', number: 8, title: 'B4 & Tanco'},
]
const LABELS = {'tangentcode/4': 'mn', 'tangentcode/5': 'imp', 'tangentcode/6': 'meth', 'tangentcode/8': 'tcode', 'tangentcode/9': 'bex'}

describe('mergeBoards', () => {
  it('shows every open org project by its label: the configured boards first, then the rest by number', () => {
    const out = mergeBoards(CONFIGURED, PROJECTS, LABELS)
    expect(out.map((b) => b.label)).toEqual(['mn', 'meth', 'imp', 'tcode', 'bex'])
    expect(out.map((b) => b.name)).toEqual(['Platform Work', 'Methodology', 'implish', 'B4 & Tanco', 'BEX'])
    expect(out.map((b) => b.key)).toEqual(['tangentcode/4', 'tangentcode/6', 'tangentcode/5', 'tangentcode/8', 'tangentcode/9'])
  })

  it('marks a board the swarm does not run as read-only (swarm: false)', () => {
    const out = mergeBoards(CONFIGURED, PROJECTS, LABELS)
    expect(out.filter((b) => b.swarm).map((b) => b.number)).toEqual([4, 6])
    expect(out.filter((b) => !b.swarm).map((b) => b.number)).toEqual([5, 8, 9])
    expect(out[0].repos).toEqual(['tangentcode/platform'])
    expect(out[2].repos).toEqual([])
  })

  it('passes the tracking-only flag and the card icon on (#1017)', () => {
    const vid = {number: 9, owner: 'tangentcode', repos: ['tangentcode/avo-demos'], tracking_only: true, card_icon: 'triangle'}
    const out = mergeBoards([...CONFIGURED, vid], PROJECTS, LABELS)
    expect(out.map((b) => [b.number, b.trackingOnly, b.cardIcon])).toEqual([
      [4, false, 'square'], [6, false, 'square'], [9, true, 'triangle'], [5, false, 'square'], [8, false, 'square']])
  })

  it('leaves out a closed project, but keeps a configured board that GitHub says is closed', () => {
    const closed = PROJECTS.map((p) => ({...p, closed: p.number === 6 || p.closed}))
    expect(mergeBoards(CONFIGURED, closed, LABELS).map((b) => b.number)).toEqual([4, 6, 5, 8, 9])
  })

  it('shows a new project with no code or config change, under a slug of its title', () => {
    const out = mergeBoards(CONFIGURED, [...PROJECTS, {owner: 'tangentcode', number: 12, title: 'New Thing!'}], LABELS)
    expect(out[out.length - 1]).toMatchObject({number: 12, label: 'new-thing', name: 'New Thing!', swarm: false})
  })

  it('still shows the configured boards when the project list could not be read', () => {
    const out = mergeBoards(CONFIGURED, [], LABELS)
    expect(out.map((b) => [b.label, b.swarm])).toEqual([['mn', true], ['meth', true]])
  })

  it('keys a label by owner and number: the same number of another owner gets no label of the first', () => {
    const out = mergeBoards([...CONFIGURED, {number: 4, owner: 'other-org'}],
      [...PROJECTS, {owner: 'other-org', number: 4, title: 'Their plan'}, {owner: 'Other-Org', number: 5, title: 'Their five'}], LABELS)
    const by = new Map(out.map((b) => [b.key, b.label]))
    expect(by.get('tangentcode/4')).toBe('mn')
    expect(by.get('other-org/4')).toBe('their-plan')
    expect(by.get('tangentcode/5')).toBe('imp')
    expect(by.get('other-org/5')).toBe('their-five')
  })

  it('matches a label key without regard to the owner case', () => {
    expect(mergeBoards([{number: 4, owner: 'TangentCode'}], [], {'tangentcode/4': 'mn'})[0].label).toBe('mn')
  })
})

describe('repo prefixes (#770)', () => {
  it('gives every board the ticket prefix of each repo, and keeps the board label', () => {
    const out = mergeBoards(CONFIGURED, PROJECTS, LABELS, {'tangentcode/minbot': 'mb'})
    expect(out.map((b) => b.label)).toEqual(['mn', 'meth', 'imp', 'tcode', 'bex'])
    for (const b of out) expect(b.prefixes).toEqual({'tangentcode/minbot': 'mb'})
    out[0].prefixes['tangentcode/x'] = 'x'                       // each board has its own copy
    expect(out[1].prefixes).toEqual({'tangentcode/minbot': 'mb'})
  })

  it('has no prefixes when the config has none (an older dump without the key)', () => {
    expect(mergeBoards(CONFIGURED, PROJECTS, LABELS).every((b) => Object.keys(b.prefixes).length === 0)).toBe(true)
  })

  it('cleans the keys and values: lower case, trimmed, owner/repo only, no empty prefix', () => {
    expect(cleanPrefixes({'TangentCode/MinBot': ' mb ', 'nobody': 'x', 'a/b/c': 'y', 'o/r': '', 'o/s': 5 as unknown as string}))
      .toEqual({'tangentcode/minbot': 'mb'})
    expect(cleanPrefixes(null)).toEqual({})
  })
})

describe('defaultLabel', () => {
  it('is a slug of the name, or p<number> with no name', () => {
    expect(defaultLabel('B4 & Tanco', 8)).toBe('b4-tanco')
    expect(defaultLabel('', 8)).toBe('p8')
    expect(defaultLabel('???', 8)).toBe('p8')
  })
})

describe('pickBoards', () => {
  const boards = mergeBoards([...CONFIGURED, {number: 4, owner: 'other-org'}], PROJECTS, LABELS)
  it('gives all boards for no value and for "all"', () => {
    expect(pickBoards(boards, null)).toHaveLength(boards.length)
    expect(pickBoards(boards, 'all')).toHaveLength(boards.length)
  })
  it('gives one board for an owner/number key, and every owner\'s board for a bare number', () => {
    expect(pickBoards(boards, 'tangentcode/4').map((b) => b.key)).toEqual(['tangentcode/4'])
    expect(pickBoards(boards, 'TangentCode/4').map((b) => b.key)).toEqual(['tangentcode/4'])
    expect(pickBoards(boards, '4').map((b) => b.key).sort()).toEqual(['other-org/4', 'tangentcode/4'])
    expect(pickBoards(boards, '99')).toEqual([])
  })
})

describe('createProjectLists', () => {
  function lists(fetchProjects: (owner: string) => Promise<Project[]>, ttlMs = 1000) {
    const clock = {t: 10_000}
    const l = createProjectLists({fetchProjects, ttlMs, now: () => clock.t})
    return {l, clock}
  }

  it('reads each owner once, also for concurrent callers and another letter case', async () => {
    const calls: string[] = []
    const {l} = lists(async (o) => { calls.push(o); return [{owner: o, number: 1, title: 't'}] })
    const [a, b] = await Promise.all([l.list(['tangentcode', 'TangentCode']), l.list(['tangentcode'])])
    expect(calls).toEqual(['tangentcode'])
    expect(a).toEqual(b)
    expect(a.map((p) => p.number)).toEqual([1])
  })

  it('keeps the list for the TTL, then reads it again in the background', async () => {
    let n = 0
    let release = () => {}
    const {l, clock} = lists(async (o) => {
      n += 1
      if (n > 1) await new Promise<void>((r) => { release = r })   // the second read is slow
      return [{owner: o, number: n}]
    }, 1000)
    expect((await l.list(['org'])).map((p) => p.number)).toEqual([1])
    clock.t += 999
    await l.list(['org'])
    expect(n).toBe(1)
    clock.t += 2
    expect((await l.list(['org'])).map((p) => p.number)).toEqual([1])   // the old list, with no wait
    await l.list(['org'])
    expect(n).toBe(2)                                                   // one flight for both callers
    release()
    await new Promise((r) => setTimeout(r, 0))
    expect((await l.list(['org'])).map((p) => p.number)).toEqual([2])   // the new list after the read
  })

  it('tries a failed read again after retryMs, not after the slow TTL (#901)', async () => {
    let n = 0
    const clock = {t: 10_000}
    const l = createProjectLists({ttlMs: 9000, retryMs: 500, now: () => clock.t,
      fetchProjects: async (o) => { n += 1; if (n === 1) throw new Error('GitHub is down'); return [{owner: o, number: 5}] }})
    await l.list(['org'])
    clock.t += 499
    await l.list(['org'])
    expect(n).toBe(1)
    clock.t += 1
    await l.list(['org'])
    expect(n).toBe(2)
    clock.t += 501
    await l.list(['org'])
    expect(n).toBe(2)   // a good read is kept for the TTL
  })

  it('reads on demand before the TTL, waits for it, and at most once in the gap (#901)', async () => {
    let n = 0
    const {l, clock} = lists(async (o) => { n += 1; return [{owner: o, number: n}] }, 9000)
    await l.list(['org'])
    clock.t += 99
    expect((await l.list(['org'], 100)).map((p) => p.number)).toEqual([1])
    clock.t += 1
    expect((await l.list(['org'], 100)).map((p) => p.number)).toEqual([2])
    expect(n).toBe(2)
  })

  it('keeps the last good list when a read fails, and does not read again before the TTL', async () => {
    let n = 0
    const {l, clock} = lists(async (o) => {
      n += 1
      if (n > 1) throw new Error('GitHub is down')
      return [{owner: o, number: 5, title: 'implish'}]
    }, 1000)
    await l.list(['org'])
    clock.t += 1001
    await l.list(['org'])
    await new Promise((r) => setTimeout(r, 0))
    expect(n).toBe(2)
    expect((await l.list(['org'])).map((p) => p.title)).toEqual(['implish'])
    expect(n).toBe(2)                       // the failure is not tried again at once
    clock.t += 1001
    await l.list(['org'])
    await new Promise((r) => setTimeout(r, 0))
    expect(n).toBe(3)
  })

  it('gives no project when the first read fails, so the page shows the configured boards', async () => {
    const {l} = lists(async () => { throw new Error('no token') })
    expect(await l.list(['org'])).toEqual([])
  })

  it('keeps the projects of two owners apart', async () => {
    const {l} = lists(async (o) => [{owner: o, number: 6, title: `six of ${o}`}])
    const out = await l.list(['org-one', 'org-two'])
    expect(out.map((p) => `${p.owner}/${p.number}`)).toEqual(['org-one/6', 'org-two/6'])
  })
})

// Codex on PR #515: the Boards view puts read-only boards in the cache that the worker column
// badge reads. A card on a swarm board and on a read-only board must keep the swarm column.
describe('columnIndex', () => {
  const c = (repo: string, number: number, status: string) => ({repo, number, status})
  const cacheOf = (boards: [string, number, unknown[]][]) =>
    new Map(boards.map(([key, number, cards]) => [key, {board: {number, cards}}]))
  const KEYS = swarmKeysOf(CONFIGURED)

  it('takes the column of the swarm board, whatever the cache order of a read-only board', () => {
    const swarm: [string, number, unknown[]] = ['tangentcode/6', 6, [c('tangentcode/tangentswarm', 512, 'In Progress')]]
    const readOnly: [string, number, unknown[]] = ['tangentcode/9', 9, [c('tangentcode/tangentswarm', 512, 'Backlog'), c('tangentcode/bex', 1, 'Todo')]]
    for (const order of [[swarm, readOnly], [readOnly, swarm]]) {
      const index = columnIndex(cacheOf(order), KEYS)
      expect(index.get('tangentcode/tangentswarm#512')).toEqual({status: 'In Progress', board: 6})
      expect(index.has('tangentcode/bex#1')).toBe(false)     // a card only on a read-only board: no worker column
    }
  })

  it('ignores a cached board that is no longer in the config', () => {
    const index = columnIndex(cacheOf([['tangentcode/3', 3, [c('tangentcode/platform', 7, 'Done')]]]), KEYS)
    expect(index.size).toBe(0)
  })

  it('gives the first configured board that has the card, in config order', () => {
    const cache = cacheOf([
      ['tangentcode/6', 6, [c('tangentcode/platform', 7, 'Ready')]],
      ['tangentcode/4', 4, [c('tangentcode/platform', 7, 'Staging')]],
    ])
    expect(columnIndex(cache, KEYS).get('tangentcode/platform#7')).toEqual({status: 'Staging', board: 4})
  })

  it('keeps the same number of two repos, and of two owners\' boards, apart', () => {
    const cache = cacheOf([
      ['tangentcode/4', 4, [c('tangentcode/platform', 7, 'Staging')]],
      ['tangentcode/6', 6, [c('tangentcode/tangentswarm', 7, 'Backlog')]],
      ['other-org/4', 4, [c('tangentcode/platform', 7, 'Done')]],
    ])
    const index = columnIndex(cache, KEYS)
    expect(index.get('tangentcode/platform#7')!.status).toBe('Staging')
    expect(index.get('tangentcode/tangentswarm#7')!.status).toBe('Backlog')
  })

  it('has no column before the config is read, and skips a card with no status', () => {
    expect(columnIndex(cacheOf([['tangentcode/4', 4, [c('tangentcode/platform', 7, 'Staging')]]]), []).size).toBe(0)
    expect(columnIndex(cacheOf([['tangentcode/4', 4, [c('tangentcode/platform', 7, '')]]]), KEYS).size).toBe(0)
  })
})

describe('swarmKeysOf', () => {
  it('is the owner/number keys of the configured boards, in config order, each once', () => {
    expect(swarmKeysOf([...CONFIGURED, {number: 4, owner: 'TangentCode'}, {number: 1.5, owner: 'x'}])).toEqual(['tangentcode/4', 'tangentcode/6'])
  })
})

// tangentswarm #671: no status and the Inbox option are one column, "Inbox", at the far left.
describe('inboxColumns', () => {
  it('drops the Inbox option and puts Inbox first', () => {
    expect(inboxColumns(['Triage', 'Inbox', 'Backlog', 'Done'], [])).toEqual(['Inbox', 'Triage', 'Backlog', 'Done'])
  })
  it('puts a card with no status, or with the Inbox status in any case, in the Inbox column', () => {
    const cards: {status?: string; n: number}[] = [{n: 1}, {status: '', n: 2}, {status: 'Inbox', n: 3}, {status: 'INBOX', n: 4}, {status: 'Backlog', n: 5}]
    const cols = inboxColumns(['Backlog', 'Inbox'], cards)
    expect(cols).toEqual(['Inbox', 'Backlog'])
    expect(cards.map((c) => c.status)).toEqual(['Inbox', 'Inbox', 'Inbox', 'Inbox', 'Backlog'])
  })
  it('shows Inbox first also on a board that has no Inbox option, and adds an unknown card status after the options', () => {
    const cards = [{status: 'Odd'}, {status: undefined}]
    expect(inboxColumns(['Backlog', 'Done'], cards)).toEqual(['Inbox', 'Backlog', 'Done', 'Odd'])
    expect(cards.map((c) => c.status)).toEqual(['Odd', 'Inbox'])
  })
  it('does not change the option list it was given', () => {
    const options = ['Inbox', 'Done']
    inboxColumns(options, [])
    expect(options).toEqual(['Inbox', 'Done'])
  })
})
