// @vitest-environment node
// tangentswarm #512: the Boards view lists every open project of the org under a short label.
// No GitHub here: fetchProjects is a fake.
import {describe, expect, it} from 'vitest'
import {createProjectLists, defaultLabel, mergeBoards, pickBoards, type Project} from './board-list.mts'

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
