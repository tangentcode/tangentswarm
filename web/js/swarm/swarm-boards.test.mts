// Tests for the board switcher and the choice of boards (tangentswarm #216).
import {describe, it, expect} from 'vitest'
import {boardName, boardsSearch, listSwarms, nextBoards, parseBoards, pickBoards, switcherHtml} from './swarm-boards.mjs'
import {SwarmClient} from './swarm-api.mjs'
import {SwarmStore, storePaths, BOARD_PATH, PANEL_PATH} from './swarm-store.mjs'
import type {IFs} from '/js/fs/IFs.mjs'

const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), {status, headers: {'Content-Type': 'application/json'}})
const ALL = [{board: 4, name: 'platform', path: '/api/swarms/4'},
  {board: 6, name: 'tangentswarm + methodology', path: '/api/swarms/6'}]

describe('the boards the page shows', () => {
  it('lists the boards of GET /api/swarms and fails when it does not answer', async () => {
    const seen: string[] = []
    const got = await listSwarms(async u => { seen.push(u); return json({swarms: [...ALL, {board: 'x'}]}) })
    expect(seen).toEqual(['/api/swarms'])
    expect(got.map(s => s.board)).toEqual([4, 6])
    await expect(listSwarms(async () => json({error: 'no'}, 502))).rejects.toThrow('GET /api/swarms: 502')})

  it('reads one or more board numbers from ?board=, once each, in order', () => {
    expect(parseBoards(null)).toEqual([])
    expect(parseBoards('6')).toEqual([6])
    expect(parseBoards('6,4,6, x ,')).toEqual([6, 4])
    expect(parseBoards('main')).toEqual([])})

  it('shows the asked boards the swarm runs, else the first one, and names the ones it does not run', () => {
    expect(pickBoards(ALL, [])).toEqual({boards: [4], missing: []})
    expect(pickBoards(ALL, [6, 4])).toEqual({boards: [6, 4], missing: []})
    expect(pickBoards(ALL, [9, 6])).toEqual({boards: [6], missing: [9]})
    expect(pickBoards(ALL, [9])).toEqual({boards: [4], missing: [9]})
    expect(pickBoards([], [9])).toEqual({boards: [], missing: [9]})})

  it('switches to one board, or adds and takes away a board beside the others, never the last one', () => {
    expect(nextBoards(ALL, [4], 6, 'only')).toEqual([6])
    expect(nextBoards(ALL, [6], 4, 'toggle')).toEqual([4, 6])   // swarm-api order
    expect(nextBoards(ALL, [4, 6], 4, 'toggle')).toEqual([6])
    expect(nextBoards(ALL, [6], 6, 'toggle')).toEqual([6])})

  it('keeps the choice in the URL with the other parameters', () => {
    expect(boardsSearch('?fixture&board=4', [4, 6])).toBe('?fixture=&board=4,6')
    expect(boardsSearch('', [6])).toBe('?board=6')
    expect(boardsSearch('?board=4', [])).toBe('')})

  it('labels each board with its swarm-api name and its number', () => {
    expect(boardName(ALL, 6)).toBe('tangentswarm + methodology (Project 6)')
    expect(boardName(ALL, 9)).toBe('Project 9')
    const h = switcherHtml([...ALL, {board: 7, name: '<b>"x"'}], [6], 'No swarm runs board 9.')
    expect(h).toContain('data-only-board="4"')
    expect(h).toMatch(/<span class="sw on"><input type="checkbox" data-toggle-board="6"[^>]* checked disabled>/)
    expect(h).toContain('&lt;b>&quot;x&quot; (Project 7)')
    expect(h).toContain('No swarm runs board 9.')})})

describe('each board keeps its own data', () => {
  it('two clients on one page read only their own board routes', async () => {
    const seen: string[] = []
    const f = async (u: string) => { seen.push(u); return u === '/api/swarms' ? json({swarms: ALL}) : json({}) }
    await Promise.all([new SwarmClient(f, '/api', 4).load(), new SwarmClient(f, '/api', 6).load()])
    const reads = seen.filter(u => u !== '/api/swarms')
    expect(reads.filter(u => u.startsWith('/api/swarms/4/')).length).toBe(4)
    expect(reads.filter(u => u.startsWith('/api/swarms/6/')).length).toBe(4)
    expect(reads.length).toBe(8)})

  it('two boards save their drawing and panel state in their own VFS files', async () => {
    const files: Record<string, string> = {}
    const fs = {exists: async (p: string) => p in files || Object.keys(files).some(k => k.startsWith(p + '/')),
      rdFile: async (p: string) => files[p], wrFile: async (p: string, c: string) => { files[p] = String(c) },
      mkDir: async () => {}} as unknown as IFs
    const s4 = new SwarmStore(fs, 4), s6 = new SwarmStore(fs, 6)
    await s4.savePanelState({open: ['Ready'], shut: []})
    await s6.savePanelState({open: [], shut: ['Done']})
    await s4.saveBoard('<b4/>'); await s6.saveBoard('<b6/>')
    expect(await s4.panelState()).toEqual({open: ['Ready'], shut: []})
    expect(await s6.panelState()).toEqual({open: [], shut: ['Done']})
    expect(Object.keys(files).sort()).toEqual(['swarm/board-4.gsd', 'swarm/board-6.gsd', 'swarm/panel-4.json', 'swarm/panel-6.json'])
    expect(files['swarm/board-6.gsd']).toContain('<b6/>')
    expect(storePaths()).toEqual({board: BOARD_PATH, panel: PANEL_PATH})})})
