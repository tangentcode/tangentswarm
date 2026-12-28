// tangentswarm #896: the Live / Transcript toggle of the worker popup: the rules (view-tabs.ts),
// and the page itself (main.ts) with a fake fetch and a fake WebSocket.
import {beforeAll, beforeEach, describe, expect, it, vi} from 'vitest'
import {fromLegacy, nextTab, pickTab, toggleState, transcriptQuery} from './view-tabs.ts'
import {cleanState} from './page-state.ts'

const SID = '0123abcd-0123-4567-89ab-0123456789ab'
const R = 'tangentcode/tangentswarm'
const win = (state: string, transcript = true, pane = '%1') => ({
  index: 1, name: 'w1', state, pane, worktree: '/v/x', transcript_cwd: transcript ? '/v/x' : '',
  transcript_session: transcript ? SID : '', ticket_info: {repo: R, number: 1, title: 'one'}})
const parkedRow = (transcript = true) => ({
  key: 'k1', name: 'w1', worktree: '/v/x', session: SID, has_screen: true, parked_at: 1,
  transcript_session: transcript ? SID : '', ticket_info: {repo: R, number: 1, title: 'one'}})
const snap = (windows: object[] = [], parked: object[] = []) => ({ok: true, session: 'agents', windows, parked})
const P = {mode: 'pane', id: '%1'} as const
const K = {mode: 'parked', id: 'k1'} as const

describe('the side that a popup opens on', () => {
  it('is the transcript for a parked worker and a window at a prompt, else the screen', () => {
    for (const s of ['working', 'idle', 'limit', 'blocked', 'program']) expect(pickTab(undefined, snap([win(s)]), P)).toBe('screen')
    expect(pickTab(undefined, snap([win('shell')]), P)).toBe('transcript')
    expect(pickTab(undefined, snap([], [parkedRow()]), K)).toBe('transcript')
  })

  it('is the screen when there is no transcript, no worker or no snapshot', () => {
    expect(pickTab('transcript', snap([win('shell', false)]), P)).toBe('screen')
    expect(pickTab(undefined, snap([], [parkedRow(false)]), K)).toBe('screen')
    expect(pickTab('transcript', snap(), null)).toBe('screen')
    expect(pickTab(undefined, null, P)).toBe('screen')
  })

  it('is the choice of the user when there is one', () => {
    expect(pickTab('screen', snap([win('shell')]), P)).toBe('screen')
    expect(pickTab('transcript', snap([win('working')]), P)).toBe('transcript')
    expect(pickTab('transcript', null, P)).toBe('transcript')   // after a reload, before the snapshot
  })

  it('stays on a transcript that is on screen when its row is gone', () => {
    expect(nextTab(undefined, 'transcript', snap(), P)).toBe('transcript')
    expect(nextTab(undefined, 'transcript', snap([win('working')]), P)).toBe('screen')
    expect(toggleState('transcript', snap(), P).hidden).toBe(false)
  })
})

describe('the toggle', () => {
  it('shows only with a transcript, and says Live only while Claude runs', () => {
    expect(toggleState('screen', snap([win('idle')]), P)).toEqual({hidden: false, screen: 'Live'})
    expect(toggleState('screen', snap([win('shell')]), P)).toEqual({hidden: false, screen: 'Screen'})
    expect(toggleState('screen', snap([], [parkedRow()]), K)).toEqual({hidden: false, screen: 'Screen'})
    expect(toggleState('screen', snap([win('idle', false)]), P).hidden).toBe(true)
    expect(toggleState('screen', snap(), null).hidden).toBe(true)
  })

  it('builds the query from the target', () => {
    expect(transcriptQuery(P)).toBe('pane=%251')
    expect(transcriptQuery(K)).toBe('parked=k1')
  })

  it('keeps the choice across a reload, and reads the view of an older build', () => {
    expect(cleanState({view: {mode: 'pane', id: '%1', tab: 'transcript', shown: 'transcript'}}).view).toEqual({mode: 'pane', id: '%1', tab: 'transcript'})
    expect(cleanState({view: {mode: 'pane', id: '%1', tab: 'x'}}).view).toEqual({mode: 'pane', id: '%1'})
    expect(fromLegacy({mode: 'transcript', id: '%1', query: 'pane=%251', label: 'a'})).toEqual({mode: 'pane', id: '%1', label: 'a', tab: 'transcript'})
    expect(fromLegacy({mode: 'transcript', id: 'k1', query: 'parked=k1'})).toEqual({mode: 'parked', id: 'k1', tab: 'transcript'})
  })
})

describe('the popup in the page', () => {
  let data: any = snap()
  let socket: any
  const urls: string[] = []
  const q = (s: string) => document.querySelector(s) as HTMLElement
  const flush = () => new Promise((r) => setTimeout(r, 5))
  const push = async (d: object) => { data = d; socket.onmessage({data: JSON.stringify({type: 'windows', data: d})}); await flush() }
  const shown = () => (q('#transcript').hidden ? 'screen' : 'transcript')
  const tab = (t: string) => q(`#pane-tabs [data-tab="${t}"]`)

  beforeAll(async () => {
    vi.stubGlobal('fetch', async (u: string) => {
      const url = String(u)
      urls.push(url)
      const body = url.includes('/windows') ? data
        : url.includes('/transcript') ? {ok: true, session: SID, start: 0, total: 1, size: 10, modified_at: 1, entries: [{kind: 'user', ts: '', text: 'hello chat'}]}
        : url.includes('/pane') || url.includes('/parked-screen') ? {ok: true, html: 'the screen'} : {ok: false, error: 'fake'}
      return new Response(JSON.stringify(body), {status: 200})
    })
    vi.stubGlobal('WebSocket', class { sent: string[] = []; constructor() { socket = this } send(s: string) { this.sent.push(s) } close() {} })
    document.body.innerHTML = '<div id="app"></div>'
    await import('./main.ts')
    socket.onopen()
    await flush()
  })
  beforeEach(async () => { if (!q('#pane-modal').hidden) q('#pane-close').click(); await flush(); urls.length = 0; socket.sent.length = 0 })

  it('switches a live pane to its transcript and back, in the same popup', async () => {
    await push(snap([win('working')]))
    q('#rows tr').click()
    await flush()
    expect(shown()).toBe('screen')
    expect(tab('screen').textContent).toBe('Live')
    tab('transcript').click()
    await flush()
    expect(shown()).toBe('transcript')
    expect(q('#transcript').textContent).toContain('hello chat')
    expect(urls.some((u) => u.includes('/transcript?pane=%251'))).toBe(true)
    expect(JSON.parse(socket.sent.at(-1))).toEqual({type: 'pane', id: null})   // no screen pushes meanwhile
    await push(snap([win('idle')]))
    expect(shown()).toBe('transcript')   // the choice stays on a new snapshot
    tab('screen').click()
    await flush()
    expect(q('#pane-screen').textContent).toBe('the screen')
    expect(JSON.parse(socket.sent.at(-1))).toEqual({type: 'pane', id: '%1'})
    expect(q('#pane-modal').hidden).toBe(false)
  })

  it('opens a parked worker on its transcript, with the saved screen one click away', async () => {
    await push(snap([], [parkedRow()]))
    q('#parked-rows tr').click()
    await flush()
    expect(shown()).toBe('transcript')
    expect(urls.some((u) => u.includes('/transcript?parked=k1'))).toBe(true)
    tab('screen').click()
    await flush()
    expect(shown()).toBe('screen')
    expect(urls.some((u) => u.includes('/parked-screen?key=k1'))).toBe(true)
  })

  it('opens the transcript of a live window from the button of its row', async () => {
    await push(snap([win('working')]))
    q('#rows .tbtn').click()
    await flush()
    expect(shown()).toBe('transcript')
    tab('screen').click()
    await flush()
    expect(shown()).toBe('screen')
  })

  it('follows a window that exits and starts again, until the user picks a side', async () => {
    await push(snap([win('working')]))
    q('#rows tr').click()
    await push(snap([win('shell')]))
    expect(shown()).toBe('transcript')
    await push(snap([win('working')]))
    expect(shown()).toBe('screen')
    tab('screen').click()   // a click on the side that is on screen is a choice too
    await push(snap([win('shell')]))
    expect(shown()).toBe('screen')
  })

  it('has no toggle for a worker with no transcript', async () => {
    await push(snap([win('shell', false)]))
    q('#rows tr').click()
    await flush()
    expect(shown()).toBe('screen')
    expect(q('#pane-tabs').hidden).toBe(true)
    expect(q('#rows .tbtn')).toBeNull()   // the button of the row has the same rule
  })

  it('keeps the choice in the popup of a ticket when its worker parks', async () => {
    await push(snap([win('working')]))
    const b = document.createElement('button')
    b.className = 'wicon'
    b.dataset.wrefs = `${R}#1`
    q('#table-view').append(b)
    b.click()
    await flush()
    expect(shown()).toBe('screen')
    tab('transcript').click()
    await push(snap([], [parkedRow()]))
    expect(shown()).toBe('transcript')
    expect(urls.some((u) => u.includes('/transcript?parked=k1'))).toBe(true)
    tab('screen').click()
    await push(snap([win('shell')]))
    expect(shown()).toBe('screen')
  })
})
