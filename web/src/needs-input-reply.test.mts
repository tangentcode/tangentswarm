// @vitest-environment node
// tangentswarm #832: the reply box under a Needs Input question in the row popover.
import {describe, expect, it, vi} from 'vitest'
import {buildTable, popoverHtml, type Row, type Why} from './table-view.ts'
import {createReplies, newId, replyTarget, REPLY_API, targetKey, type Target} from './needs-input-reply.ts'
import type {Board} from './board-lanes.ts'

const R = 'tangentcode/platform'
const card = (kind: string, number: number, status: string, closes: string[] = []) =>
  ({kind, repo: R, number, status, title: `${kind} ${number}`, url: `https://github.com/${R}/issues/${number}`, state: 'OPEN', draft: false, labels: [], closes})
const B: Board = {number: 4, key: 'tangentcode/4', owner: 'tangentcode', label: 'mn', title: 'Platform',
  columns: ['Backlog', 'Blocked', 'In Progress', 'Needs Input', 'Human Review'], ticket_columns: ['Backlog', 'Ide<as'],
  cards: [
    card('issue', 1, 'Active'), card('pr', 11, 'Needs Input', [`${R}#1`]),
    card('issue', 2, 'Needs Input'),
    card('issue', 3, 'Active'), card('pr', 31, 'Blocked', [`${R}#3`]),
    card('issue', 4, 'Active'), card('pr', 41, 'Needs Input', [`${R}#4`]), card('pr', 42, 'Needs Input', [`${R}#4`]),
    card('issue', 5, 'Active'), card('pr', 51, 'Needs Input', [`${R}#5`]), card('pr', 52, 'Blocked', [`${R}#5`]),
  ]}
const NOW = Date.parse('2026-12-22T12:00:00Z')
const row = (n: number): Row => buildTable([B], 'all', false, {now: NOW}).groups.flatMap((g) => g.rows).find((r) => r.number === n)!
const why = (on: number, at = 1000, blocker = false): Why => ({
  question: {text: 'A or B?', at, on: `${R}#${on}`, url: `https://github.com/${R}/pull/${on}#c`, answered: false, blocker},
  blocked: {by: [], source: '', reason: '', at: 0, url: ''}})
const PR: Target = {repo: R, number: 11, kind: 'pr', columns: []}
const ISSUE: Target = {repo: R, number: 2, kind: 'issue', columns: ['Backlog', 'Ide<as']}

function memory() {
  const m = new Map<string, string>()
  return {m, getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }, removeItem: (k: string) => { m.delete(k) }}
}
// answers: [status, body] of each request in turn, or 'lost' for a request with no answer
function setup(answers: ([number, object] | 'lost')[], store = memory()) {
  const sent: any[] = []
  let n = 0
  const changed = vi.fn(), settled = vi.fn()
  const c = createReplies({store, changed, settled, makeId: () => `id${++n}`, fetch: async (url, init) => {
    expect(url).toBe(REPLY_API)
    expect(init.method).toBe('POST')
    sent.push(JSON.parse(String(init.body)))
    const a = answers.shift()!
    if (a === 'lost') throw new Error('network')
    return new Response(JSON.stringify(a[1]), {status: a[0]})
  }})
  const html = (r: Row, w: Why) => popoverHtml(r, w, NOW, c.get)
  return {c, sent, store, changed, settled, html}
}
const OK: [number, object] = [200, {ok: true, url: `https://github.com/${R}/pull/11#r`, moved: null, move_error: null}]

describe('where the box shows', () => {
  const {html} = setup([])
  it('a PR in Needs Input: one text box and one Send, no menu and no checkbox', () => {
    const h = html(row(1), why(1))
    expect(h).toContain(`data-reply="${R}#11"`)
    expect(h.match(/<textarea/g)).toHaveLength(1)
    expect(h.match(/preply-send/g)).toHaveLength(1)
    expect(h).not.toMatch(/<select|checkbox/)
  })
  it('an issue with no PR: Leave as-is, then the ticket columns of its board', () => {
    const h = html(row(2), why(2))
    expect([...h.matchAll(/<option value="([^"]*)"[^>]*>([^<]*)/g)].map((m) => [m[1], m[2]]))
      .toEqual([['', 'Leave as-is'], ['Backlog', 'Move to Backlog'], ['Ide&lt;as', 'Move to Ide&lt;as']])
  })
  it('no box on a Blocked row, with no question, or while it loads', () => {
    expect(html(row(3), why(31, 1000, true))).not.toContain('preply')
    expect(html(row(1), {...why(1), question: null})).not.toContain('preply')
    expect(popoverHtml(row(1), 'loading', NOW, setup([]).c.get)).not.toContain('preply')
  })
  it('a row with a Blocked PR too replies to the one in Needs Input', () => {
    expect(html(row(5), why(52))).toContain(`data-reply="${R}#51"`)
  })
  it('two PRs wait: the one with the question, else no box', () => {
    expect(html(row(4), why(42))).toContain(`data-reply="${R}#42"`)
    expect(html(row(4), why(4))).toContain('More than one card')
    expect(html(row(4), why(4))).not.toContain('<textarea')
    expect(replyTarget([], why(4).question!, [])).toBeNull()
  })
})

describe('Send', () => {
  it('turns the button off, sends one request, then shows the link and closes the box', async () => {
    const {c, sent, html, settled, store} = setup([OK])
    c.edit(PR, {text: ' Take B. '})
    const p = c.send(PR, 1000)
    expect(html(row(1), why(1))).toMatch(/<textarea[^>]* disabled>/)
    expect(html(row(1), why(1))).toMatch(/preply-send" disabled>/)
    expect(html(row(1), why(1))).toContain('Sending...')
    await c.send(PR, 1000)            // a double click
    await p
    expect(sent).toEqual([{repo: R, pr: 11, question_at: '1970-01-01T00:16:40.000Z', text: 'Take B.', id: 'id1'}])
    const h = html(row(1), why(1))
    expect(h).toContain('Posted on #11')
    expect(h).toContain(`href="https://github.com/${R}/pull/11#r"`)
    expect(h).not.toContain('<textarea')
    expect(settled).toHaveBeenCalledWith(PR)
    expect(store.m.size).toBe(0)
    expect(html(row(1), why(1, 2000))).toContain('<textarea')   // a new question opens the box again
  })
  it('sends nothing for an empty text', async () => {
    const {c, sent, html} = setup([])
    await c.send(PR, 1000)
    expect(sent).toEqual([])
    expect(html(row(1), why(1))).toContain('Type a reply first.')
  })
  it.each([
    [409, {error: 'A new question came in. Read it <first>.'}, 'A new question came in. Read it &lt;first&gt;.'],
    [401, {error: 'sign in first'}, 'Sign in again. <a href="/site-login">'],
    [403, {error: 'cross-origin request'}, 'Sign in again. <a href="/site-login">'],
    [502, {error: 'boom'}, 'Not posted. Try again. boom'],
  ])('%i keeps the text and says why', async (status, body, text) => {
    const {c, html} = setup([[status, body]])
    c.edit(PR, {text: 'Take B.'})
    await c.send(PR, 1000)
    expect(html(row(1), why(1))).toContain(text)
    expect(html(row(1), why(1))).toMatch(/preply-send">Send/)
    expect(c.get(PR).text).toBe('Take B.')
  })
  it('a retry of the same text has the same id, also after a reload', async () => {
    const store = memory()
    const a = setup(['lost'], store)
    a.c.edit(PR, {text: 'Take B.'})
    await a.c.send(PR, 1000)
    expect(a.html(row(1), why(1))).toContain('Not posted. Try again.')
    const b = setup([OK], store)
    expect(b.c.get(PR).text).toBe('Take B.')
    await b.c.send(PR, 1000)
    expect(b.sent).toEqual(a.sent)
  })
  it('a changed text after a failed send gets a new id', async () => {
    const {c, sent} = setup(['lost', OK])
    c.edit(PR, {text: 'one'})
    await c.send(PR, 1000)
    c.edit(PR, {text: 'two'})
    await c.send(PR, 1000)
    expect(sent.map((s) => s.id)).toEqual(['id1', 'id2'])
  })
  it('the same text for a newer question is another reply', async () => {
    const {c, sent} = setup(['lost', OK])
    c.edit(PR, {text: 'yes'})
    await c.send(PR, 1000)
    await c.send(PR, 1001)
    expect(sent.map((s) => [s.text, s.id])).toEqual([['yes', 'id1'], ['yes', 'id2']])
  })
  it('works with no storage', async () => {
    const c = createReplies({fetch: async () => new Response(JSON.stringify(OK[1])), store: null})
    c.edit(PR, {text: 'x'})
    await c.send(PR, 1000)
    expect(c.get(PR).phase).toBe('posted')
  })
})

describe('an issue with no PR', () => {
  it('sends the chosen column, and none for Leave as-is', async () => {
    const {c, sent, html} = setup([[200, {ok: true, url: '', moved: null}], [200, {ok: true, url: '', moved: 'Backlog'}]])
    c.edit(ISSUE, {text: 'x'})
    await c.send(ISSUE, 1000)
    expect(sent[0]).toMatchObject({issue: 2})
    expect(sent[0]).not.toHaveProperty('to')
    expect(html(row(2), why(2))).toContain('Posted on issue #2.')
    c.edit(ISSUE, {text: 'y', to: 'Backlog'})
    await c.send(ISSUE, 2000)
    expect(sent[1].to).toBe('Backlog')
    expect(html(row(2), why(2, 2000))).toContain('Moved the card to Backlog.')
  })
  it('a failed move is told, and the retry has the same id', async () => {
    const {c, sent, html} = setup([[200, {ok: true, url: '', moved: null, move_error: 'HTTP 500'}], [200, {ok: true, url: '', moved: 'Backlog', move_error: null}]])
    c.edit(ISSUE, {text: 'x', to: 'Backlog'})
    await c.send(ISSUE, 1000)
    const h = html(row(2), why(2))
    expect(h).toContain('did not move to Backlog: HTTP 500')
    expect(h).toContain('Try the move again')
    expect(h).not.toContain('<textarea')
    await c.send(ISSUE, 1000)
    expect(sent[1]).toEqual(sent[0])
    expect(html(row(2), why(2))).toContain('Moved the card to Backlog.')
  })
  it('a newer question ends the move retry: an empty box, and a new id', async () => {
    const {c, sent, html, store} = setup([[200, {ok: true, url: '', moved: null, move_error: 'HTTP 500'}], [200, {ok: true, url: '', moved: null}]])
    c.edit(ISSUE, {text: 'x', to: 'Backlog'})
    await c.send(ISSUE, 1000)
    const h = html(row(2), why(2, 1001))
    expect(h).toContain('<textarea')
    expect(h).not.toContain('Try the move again')
    expect(h).toContain('a new question came in')
    expect(c.get(ISSUE)).toMatchObject({text: '', to: ''})
    expect(store.m.size).toBe(0)
    c.edit(ISSUE, {text: 'x'})
    await c.send(ISSUE, 1001)
    expect(sent[1].id).not.toBe(sent[0].id)
    expect(sent[1]).not.toHaveProperty('to')
  })
  it('drops a kept column that the board no longer has', () => {
    const store = memory()
    store.setItem(`swarm-status:reply:${targetKey(ISSUE)}`, JSON.stringify({text: 'x', to: 'Gone'}))
    expect(setup([], store).c.get(ISSUE)).toMatchObject({text: 'x', to: ''})
  })
})

it('newId is a UUID, also with no crypto.randomUUID (plain http)', () => {
  const re = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
  expect(newId()).toMatch(re)
  vi.stubGlobal('crypto', {getRandomValues: (a: Uint8Array) => a.fill(171)})
  expect(newId()).toMatch(re)
  vi.unstubAllGlobals()
})
