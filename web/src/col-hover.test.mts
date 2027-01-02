// tangentswarm #777: hovering a grid cell or a slanted column head of the Table view highlights
// its column, from the head down through every row.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {HOVER_CLASS, colOf, markCol, wireColHover} from './col-hover.ts'
import {DEFAULT_OPTS, buildTable, clickSolo, tableHtml, toggleHidden, type TableOpts} from './table-view.ts'
import {wireLongPress} from './long-press.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')

const issue = (number: number, status: string) =>
  ({kind: 'issue', repo: 'o/r', number, status, title: `issue ${number}`, url: `https://github.com/o/r/issues/${number}`, state: 'OPEN', labels: []})
const board = (columns: string[]) => ({number: 6, key: 'o/6', owner: 'o', label: 'b', title: 'B', columns,
  cards: [issue(1, 'Triage'), issue(2, 'Active'), issue(3, 'Review')]})

const draw = (root: HTMLElement, columns = ['Triage', 'Active', 'Review'], opts: Partial<TableOpts> = {}) => {
  root.innerHTML = tableHtml(buildTable([board(columns) as any], 'all', false, {...DEFAULT_OPTS, ...opts}))
}
function mount() {
  document.body.innerHTML = '<div id="table-view"></div>'
  const root = document.querySelector('#table-view') as HTMLElement
  draw(root)
  return root
}
const head = (root: Element, c: string) => root.querySelector(`th.col[data-col="${c}"]`) as HTMLElement
const cellsOf = (root: Element, c: string) => {
  const ci = head(root, c).dataset.ci
  return Array.from(root.querySelectorAll<HTMLElement>(`td.cell[data-ci="${ci}"]`))
}
const marked = (root: Element) => Array.from(root.querySelectorAll<HTMLElement>(`.${HOVER_CLASS}`))
const hover = (el: Element, pointerType = 'mouse') =>
  el.dispatchEvent(new PointerEvent('pointerover', {bubbles: true, pointerType}))

describe('tableHtml column index', () => {
  it('puts data-ci on each head and on each grid cell, by the column index', () => {
    const root = mount()
    expect(['Triage', 'Active', 'Review'].map((c) => head(root, c).dataset.ci)).toEqual(['0', '1', '2'])
    for (const tr of root.querySelectorAll('tr.row'))
      expect(Array.from(tr.querySelectorAll<HTMLElement>('td.cell')).map((td) => td.dataset.ci)).toEqual(['0', '1', '2'])
  })
})

describe('colOf', () => {
  it('names the column of a cell, of a head and of the label in a head; nothing else', () => {
    const root = mount()
    expect(colOf(cellsOf(root, 'Active')[0])).toBe('Active')
    expect(colOf(head(root, 'Review'))).toBe('Review')
    expect(colOf(head(root, 'Triage').querySelector('.rot'))).toBe('Triage')
    expect(colOf(root.querySelector('td.tid'))).toBe('')
    expect(colOf(root.querySelector('th[data-sort]'))).toBe('')
    expect(colOf(null)).toBe('')
  })
})

describe('wireColHover', () => {
  it('hovering a cell marks the head and every cell of its column, and nothing else', () => {
    const root = mount()
    wireColHover(root)
    hover(cellsOf(root, 'Active')[1])
    const want = [head(root, 'Active'), ...cellsOf(root, 'Active')]
    expect(want.length).toBe(1 + root.querySelectorAll('tr.row').length)
    expect(marked(root)).toEqual(want)
  })

  it('hovering a slanted head (its label) marks that column', () => {
    const root = mount()
    wireColHover(root)
    hover(head(root, 'Review').querySelector('.rot')!)
    expect(marked(root)).toEqual([head(root, 'Review'), ...cellsOf(root, 'Review')])
  })

  it('moves the mark to the next column, and clears it outside the grid and on leave', () => {
    const root = mount()
    const h = wireColHover(root)
    hover(cellsOf(root, 'Triage')[0])
    hover(cellsOf(root, 'Review')[0])
    expect(h.col).toBe('Review')
    expect(marked(root).every((el) => el.dataset.ci === head(root, 'Review').dataset.ci)).toBe(true)
    hover(root.querySelector('td.tid')!)
    expect(marked(root)).toEqual([])
    hover(cellsOf(root, 'Active')[0])
    root.dispatchEvent(new PointerEvent('pointerleave', {pointerType: 'mouse'}))
    expect(marked(root)).toEqual([])
    expect(h.col).toBe('')
  })

  it('does not mark on touch', () => {
    const root = mount()
    wireColHover(root)
    hover(cellsOf(root, 'Active')[0], 'touch')
    expect(marked(root)).toEqual([])
  })

  it('marks the same column again after a new draw, by name, also when the columns moved', () => {
    const root = mount()
    const h = wireColHover(root)
    hover(cellsOf(root, 'Review')[0])
    draw(root, ['Review', 'Triage', 'Active'])   // a push draws the table again
    expect(marked(root)).toEqual([])
    h.refresh()
    expect(head(root, 'Review').dataset.ci).toBe('0')
    expect(marked(root)).toEqual([head(root, 'Review'), ...cellsOf(root, 'Review')])
  })

  it('marks nothing after a new draw when the hovered column is gone', () => {
    const root = mount()
    const h = wireColHover(root)
    hover(cellsOf(root, 'Review')[0])
    const gone = {...board(['Triage', 'Active']), cards: [issue(1, 'Triage'), issue(2, 'Active')]}
    root.innerHTML = tableHtml(buildTable([gone as any], 'all', false, DEFAULT_OPTS))
    expect(head(root, 'Review')).toBeNull()
    h.refresh()
    expect(marked(root)).toEqual([])
  })

  it('keeps the odd, hidden and solo classes of the head', () => {
    const root = mount()
    draw(root, ['Triage', 'Active', 'Review'], {hidden: ['Active']})
    wireColHover(root)
    hover(head(root, 'Active'))
    expect(head(root, 'Active').className.split(' ')).toEqual(expect.arrayContaining(['col', 'odd', 'off', HOVER_CLASS]))
    root.innerHTML = tableHtml(buildTable([board(['Triage', 'Active', 'Review']) as any], 'all', false, {...DEFAULT_OPTS, solo: ['Review']}))
    markCol(root, 'Review')
    expect(head(root, 'Review').className.split(' ')).toEqual(expect.arrayContaining(['col', 'solo', HOVER_CLASS]))
  })

  it('does not change a head click (hide), a Ctrl-click (solo), a long press or a row click', () => {
    const root = mount()
    const st = {solo: [] as string[], opts: {...DEFAULT_OPTS, hidden: []} as TableOpts, row: ''}
    wireColHover(root)
    wireLongPress(root, 'th[data-col]', (th) => { st.solo = clickSolo(st.solo, th.dataset.col!) })
    root.addEventListener('click', (e) => {   // the same order as main.ts
      const col = (e.target as Element).closest('th[data-col]') as HTMLElement | null
      if (col && (e.ctrlKey || e.metaKey)) { st.solo = clickSolo(st.solo, col.dataset.col!); return }
      if (col) { st.opts = toggleHidden(st.opts, col.dataset.col!); return }
      const tr = (e.target as Element).closest('tr[data-key]') as HTMLElement | null
      if (tr) st.row = tr.dataset.key!
    })
    const rot = head(root, 'Active').querySelector('.rot') as HTMLElement
    hover(rot)
    rot.click()
    expect(st.opts.hidden).toEqual(['active'])
    rot.dispatchEvent(new MouseEvent('click', {bubbles: true, ctrlKey: true}))
    expect(st.solo).toEqual(['Active'])
    const cell = cellsOf(root, 'Triage')[0]
    hover(cell)
    cell.click()
    expect(st.row).toBe((cell.closest('tr') as HTMLElement).dataset.key)
    expect(head(root, 'Triage').classList.contains(HOVER_CLASS)).toBe(true)
  })
})

describe('the page', () => {
  it('main.ts wires the hover on the Table view and marks the column again after each draw', () => {
    const main = src('./main.ts')
    expect(main).toMatch(/const colHover = wireColHover\(tableEl\)/)
    expect(main).toMatch(/tableEl\.innerHTML = [^\n]*tableHtml\([^\n]*\n[^\n]*pillScroll[^\n]*\n\s*colHover\.refresh\(\)/)
  })

  it('style.css highlights the marked cells and the slanted head, and keeps the solo color', () => {
    const css = src('./style.css')
    expect(css).toMatch(/\.tv-table td\.cell\.col-hover \{ background-color:/)
    expect(css).toMatch(/\.tv-table thead th\.col\.col-hover:not\(\.solo\)::before \{ background-color:/)
    expect(css).toMatch(/\.tv-table thead th\.col\.solo::before \{ background-color:/)
    // #962: the band has the angle of the label, so the background follows the text
    const label = Number(css.match(/\.tv-table th\.col \.rot \{[^}]*rotate\(-(\d+)deg\)/)![1])
    const band = css.match(/\.tv-table thead th\.col::before \{[^}]*\}/)![0]
    // the label is inside its band: its foot is not over the band of the column before, which is on top
    const rot = css.match(/\.tv-table th\.col \.rot \{[^}]*\}/)![0]
    const px = (k: string) => Number(rot.match(new RegExp(`${k}: (\\d+)px`))![1])
    const rad = label * Math.PI / 180
    expect(px('left') - px('line-height') / Math.sin(rad)).toBeGreaterThanOrEqual(px('bottom') / Math.tan(rad))
    expect(Number(band.match(/skewX\(-(\d+)deg\)/)![1])).toBe(90 - label)
    expect(css).not.toMatch(/th\.col\.(odd|solo|col-hover)[^,:{]*\{[^}]*background/)   // no straight rectangle is left
    // the mark comes after the odd band, so it wins on an odd column
    expect(css.indexOf('td.cell.col-hover')).toBeGreaterThan(css.indexOf('td.cell.odd'))
    expect(css.indexOf('th.col.col-hover:not')).toBeGreaterThan(css.indexOf('thead th.col.odd'))
  })
})
