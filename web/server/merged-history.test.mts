// The history of merged PRs: the board and the closed tickets of each merge (tangentswarm #1074).
import {describe, expect, it} from 'vitest'
import {chartAnswer, historyAnswer} from './merged-history.mts'
import {DONE_DAYS} from '../src/table-view.ts'

const NOW = 1_800_000_000
const DAY = 86400
const PL = 'o/platform'
const cfg = {
  boards: [{owner: 'o', number: 4, repos: [PL]}, {owner: 'o', number: 6, repos: [PL]}],
  labels: {'o/4': 'mn', 'o/6': 'meth'},
}
const pr = (number: number, closes: string[] = [], repo = PL) => ({kind: 'pr', repo, number, title: `card ${number}`, closes})
const issue = (number: number, repo = PL) => ({kind: 'issue', repo, number, title: `ticket ${number}`})
const cache = (four: object[], six: object[] = []) => new Map([
  ['o/6', {board: {owner: 'o', number: 6, title: 'Methodology', cards: six}}],
  ['o/4', {board: {owner: 'o', number: 4, title: 'Platform Work', cards: four}}],
])
const body = (merges: object[]) => JSON.stringify({ok: true, generated_at: NOW, since: NOW - 90 * DAY, merges})
const m = (n: number, more: object = {}) => ({repo: PL, n, at: NOW - n, title: `pr ${n}`, ...more})
const run = (merges: object[], c = cache([]), snap: {cards: object[]} | null = null) => JSON.parse(historyAnswer(body(merges), cfg, c, snap))

describe('historyAnswer', () => {
  it('groups by the board of the card, not by the repo, and names the boards in tab order', () => {
    const d = run([m(1), m(2)], cache([pr(2)], [pr(1)]))
    expect(d.prs.map((p: any) => [p.n, p.board])).toEqual([[1, 'o/6'], [2, 'o/4']])
    expect(d.boards).toEqual([{key: 'o/4', label: 'mn', name: 'Platform Work'}, {key: 'o/6', label: 'meth', name: 'Methodology'}])
  })

  it('uses the board of a closed ticket when the PR has no card, else no board', () => {
    const d = run([m(1, {closes: [`${PL}#9`]}), m(2)], cache([], [issue(9)]))
    expect(d.prs.map((p: any) => p.board)).toEqual(['o/6', null])
    expect(d.prs[0].closes).toEqual([{ref: `${PL}#9`, title: 'ticket 9'}])
    expect(d.prs[1].closes).toEqual([])
  })

  it('takes the first board in tab order, whatever the order of the tickets (Codex on PR #1075)', () => {
    const c = cache([issue(9), issue(7), pr(3)], [issue(8), issue(7), pr(2), pr(3)])
    const board = (n: number, ...closes: number[]) => run([m(n, {closes: closes.map((x) => `${PL}#${x}`)})], c).prs[0].board
    expect(board(1, 8, 9)).toBe('o/4')    // tickets on two boards, the later board named first
    expect(board(1, 9, 8)).toBe('o/4')
    expect(board(1, 99, 8)).toBe('o/6')   // a ticket with no card does not count
    expect(board(1, 7)).toBe('o/4')       // one ticket on two boards
    expect(board(2, 9)).toBe('o/6')       // the PR's own card wins over an earlier board of its ticket
    expect(board(3)).toBe('o/4')          // the PR's card on two boards
  })

  it('does not match the same number in another repo', () => {
    expect(run([m(1)], cache([pr(1, [], 'o/other')])).prs[0].board).toBeNull()
  })

  it('takes the tickets of the card over the body, and adds the body when the card list can be cut', () => {
    const five = [11, 12, 13, 14, 15].map((n) => `${PL}#${n}`)
    const d = run([m(1, {closes: [`${PL}#8`]}), m(2, {closes: [`${PL}#15`, `${PL}#16`]})], cache([pr(1, [`${PL}#9`]), pr(2, five)]))
    expect(d.prs[0].closes.map((t: any) => t.ref)).toEqual([`${PL}#9`])
    expect(d.prs[1].closes.map((t: any) => t.ref)).toEqual([...five, `${PL}#16`])
  })

  it('reads the swarm snapshot for the first configured board', () => {
    expect(run([m(1)], new Map(), {cards: [pr(1)]}).prs[0].board).toBe('o/4')
  })

  it('gives no merge older than the widest Done window', () => {
    const max = Math.max(...DONE_DAYS)
    const d = run([m(1, {at: NOW - max * DAY - 1}), m(2, {at: NOW - max * DAY})])
    expect(d.prs.map((p: any) => p.n)).toEqual([2])
  })

  it('passes a failed read on, and works with no config', () => {
    const bad = '{"ok":false,"error":"events DB: locked"}'
    expect(historyAnswer(bad, cfg, cache([]), null)).toBe(bad)
    expect(historyAnswer('', cfg, cache([]), null)).toBe('')
    expect(JSON.parse(historyAnswer(body([m(1)]), {}, cache([pr(1)]), null)).prs[0].board).toBe('o/4')
  })
})

describe('chartAnswer', () => {
  it('leaves out what the chart does not use, and keeps the rest', () => {
    expect(JSON.parse(chartAnswer(body([m(1, {closes: ['o/a#1']})]))))
      .toEqual({ok: true, generated_at: NOW, since: NOW - 90 * DAY, merges: [{repo: PL, n: 1, at: NOW - 1}]})
    expect(chartAnswer('not json')).toBe('not json')
  })
})
