// tangentswarm #1070: the Table view keeps one layout. The head (the column labels, ID, the sort
// heads, Ticket and the toolbar) always renders, and it does not depend on the picked board or on
// the rows. Only the words of the head change (the counts, the pills).
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {DEFAULT_OPTS, TABS_SLOT, TOOLS_SLOT, buildTable, tableHtml, type TableOpts} from './table-view.ts'
import type {Board} from './board-lanes.ts'

const src = (p: string) => readFileSync(new URL(p, import.meta.url), 'utf8')
const NOW = Date.parse('2027-01-02T12:00:00Z')
const card = (repo: string, number: number, status: string, labels: string[] = []) =>
  ({kind: 'issue', repo, number, status, title: `issue ${number}`, url: `https://github.com/${repo}/issues/${number}`, state: 'OPEN', labels,
    created: new Date(NOW - 60000).toISOString()})
const board = (number: number, label: string, columns: string[], cards: unknown[]): Board =>
  ({number, key: `acme/${number}`, owner: 'acme', label, title: label, columns, cards} as Board)

const FULL = board(1, 'full', ['Triage', 'Backlog', 'Active', 'Review', 'Done', 'Canceled'],
  [card('acme/a', 1, 'Triage', ['bug', 'ui']), card('acme/a', 2, 'Active'), card('acme/a', 3, 'Review')])
const EMPTY = board(2, 'empty', ['Triage', 'Active', 'Waiting', 'Done'], [])
const SMALL = board(3, 'small', ['Triage', 'Parked', 'Done'], [card('acme/c', 1, 'Triage')])
const ALL = [FULL, EMPTY, SMALL]
const PICKS: (string | string[])[] = ['all', 'acme/1', 'acme/2', 'acme/3', ['acme/1', 'acme/2'], []]

const dom = (boards: Board[], pick: string | string[], o: Partial<TableOpts> = {}, notes = '') => {
  const div = document.createElement('div')
  div.innerHTML = tableHtml(buildTable(boards, pick, true, {...DEFAULT_OPTS, now: NOW, ...o}), undefined, null, null, NOW, undefined, notes)
  return div
}
const cols = (d: HTMLElement) => [...d.querySelectorAll<HTMLElement>('thead th.col[data-col]')].map((e) => e.dataset.col)
function expectHead(d: HTMLElement) {
  expect(d.querySelectorAll('table.tv-table')).toHaveLength(1)
  expect(cols(d).length).toBeGreaterThan(0)
  expect(d.querySelectorAll('thead th.col > div.rot')).toHaveLength(cols(d).length)
  expect([...d.querySelectorAll<HTMLElement>('thead [data-sort]')].map((e) => e.dataset.sort)).toEqual(['id', 'created', 'age', 'worker'])
  expect(d.querySelector('thead th.ttl')!.textContent).toBe('Ticket')
  for (const s of ['#table-done', '#table-sort', `.${TOOLS_SLOT}`, `.${TABS_SLOT}`, '.tv-labels']) expect(d.querySelectorAll(`thead .tv-bar ${s}`), s).toHaveLength(1)
}
function expectMessage(d: HTMLElement, text: string) {
  const rows = d.querySelectorAll('tbody tr')
  expect(rows).toHaveLength(1)
  expect(rows[0].textContent).toBe(text)
  expect((rows[0].firstElementChild as HTMLTableCellElement).colSpan).toBe(d.querySelectorAll('colgroup col').length)
}

describe('the head always renders (#1070)', () => {
  for (const showEmpty of [false, true]) {
    it(`an empty board has its defined columns and the toolbar, with Show empty columns ${showEmpty ? 'on' : 'off'}`, () => {
      const alone = dom([EMPTY], 'acme/2', {showEmpty})
      expectHead(alone)
      expect(cols(alone)).toEqual(EMPTY.columns)
      expectMessage(alone, 'No open items.')
      const d = dom(ALL, 'acme/2', {showEmpty})
      expectHead(d)
      for (const c of EMPTY.columns!) expect(cols(d)).toContain(c)
      expectMessage(d, 'No open items.')
    })

    it(`a search with no match keeps the same head, with Show empty columns ${showEmpty ? 'on' : 'off'}`, () => {
      for (const pick of PICKS) {
        const d = dom(ALL, pick, {showEmpty, query: 'zzz<b>'})
        expectHead(d)
        expect(cols(d)).toEqual(cols(dom(ALL, pick, {showEmpty})))
        expectMessage(d, 'No ticket matches "zzz<b>".')
      }
    })
  }

  it('filters that hide every row keep the head, and the note names only the columns that hide a row', () => {
    const d = dom(ALL, 'acme/3', {hidden: ['triage', 'active']})
    expectHead(d)
    expect(d.querySelectorAll('tr.row')).toHaveLength(0)
    expect(d.querySelector('tbody')!.textContent).toContain('1 row is hidden: only in Triage. ')
    expectHead(dom(ALL, 'acme/1', {labelSolo: 'gone'}))
  })
})

describe('the layout does not depend on the board (#1070)', () => {
  for (const showEmpty of [false, true]) {
    it(`every pick has the same columns and widths, with Show empty columns ${showEmpty ? 'on' : 'off'}`, () => {
      const shape = (pick: string | string[]) => {
        const d = dom(ALL, pick, {showEmpty})
        return [cols(d), d.querySelector('colgroup')!.outerHTML, d.querySelector('table')!.getAttribute('style')]
      }
      for (const pick of PICKS) expect(shape(pick), String(pick)).toEqual(shape('all'))
    })
  }

  it('off leaves out a column with no item on any board, and the item of a board not picked keeps its column', () => {
    const got = cols(dom([FULL, SMALL], 'acme/3'))
    expect(got).toEqual(['Triage', 'Active', 'Review'])
    expect(cols(dom([FULL, SMALL], 'acme/3', {showEmpty: true}))).toEqual(expect.arrayContaining(['Backlog', 'Parked', 'Done']))
  })

  it('marks a column that the picked board lacks', () => {
    const only = (pick: string) => [...dom(ALL, pick).querySelectorAll<HTMLElement>('th.col.only')].map((e) => e.dataset.col)
    expect(only('acme/2')).toContain('Review')
    expect(only('acme/2')).not.toContain('Waiting')
  })

  it('shows the note of a board that could not be read as a row under the head, not above the table', () => {
    const d = dom(ALL, 'acme/2', {}, '<div class="bnotes">read failed</div>')
    expect(d.firstElementChild!.tagName).toBe('TABLE')
    expect(d.querySelector('tbody tr:first-child .bnotes')!.textContent).toBe('read failed')
    expect(src('./main.ts')).toMatch(/tableEl\.innerHTML = tableHtml\([^\n]*boardNotes\(shown\)\);/)
  })

  it('has fixed widths, a sticky two-row head, and a place for the scroll bar and the Swimlanes icon', () => {
    const css = src('./style.css')
    expect(css).toMatch(/^table\.tv-table \{[^}]*table-layout: fixed;/m)
    for (const c of ['c-k', 'c-id', 'c-n']) expect(css).toMatch(new RegExp(`^\\.tv-table col\\.${c} \\{ width: `, 'm'))
    expect(css).toMatch(/^\.tv-table thead \{ position: sticky; top: 0;/m)
    expect(css).toMatch(/^html \{ scrollbar-gutter: stable; \}/m)
    expect(css).toMatch(/^\.tv-tools-slot \.unused \{ visibility: hidden; \}/m)
    const main = src('./main.ts')
    expect(main).toContain("swimlanesWrapEl.hidden = !many && boardsMode !== 'table';")
    expect(main).toContain("swimlanesWrapEl.classList.toggle('unused', !many);")
  })
})
