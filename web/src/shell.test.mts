// tangentswarm #548: the status page has no account limits side panel. The limits show only
// as the usage strip at the top, and the windows table has the full width.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {SHELL_HTML} from './shell.ts'
import {startView} from './modal-history.ts'
import './usage-strip.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')

describe('the status page shell', () => {
  const mount = () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    return app
  }

  it('has no limits side panel', () => {
    const app = mount()
    expect(app.querySelector('aside')).toBeNull()
    expect(app.querySelector('.limits')).toBeNull()
    for (const id of ['limit-rows', 'limits-updated', 'limits-error', 'waiting']) {
      expect(app.querySelector(`#${id}`), id).toBeNull()
    }
    expect(app.textContent).not.toContain('Account limits')
    expect(app.textContent).not.toContain('All account details')
  })

  it('keeps the usage strip as the first thing on the page', () => {
    const app = mount()
    expect(app.firstElementChild!.tagName.toLowerCase()).toBe('usage-strip')
    expect(app.querySelectorAll('usage-strip')).toHaveLength(1)
  })

  it('keeps the Log out form of the cookie login (#554)', () => {
    const form = mount().querySelector('form.logout') as HTMLFormElement
    expect(form.getAttribute('action')).toBe('/site-logout')
    expect(form.getAttribute('method')).toBe('post')
  })

  it('keeps the windows view with one panel: the windows and the parked tables', () => {
    const view = mount().querySelector('#view-windows')!
    expect(view.children).toHaveLength(1)
    expect(view.querySelector('#rows')).not.toBeNull()
    expect(view.querySelector('#parked-rows')).not.toBeNull()
  })

  it('has no style of the panel left, and no two-column layout at any width', () => {
    const css = src('./style.css')
    for (const sel of ['.limits', '.lcard', '.lw', '.limit-cards', '.queue']) {
      expect(css, sel).not.toMatch(new RegExp(`\\${sel}(?![\\w-])`))
    }
    expect(css).not.toMatch(/\.layout\s*\{[^}]*grid/)
  })

  it('keeps a badge style for every window state that is a Claude', async () => {
    const {CLAUDE_STATES} = await import('../server/worker-index.mts')
    const css = src('./style.css')
    for (const state of CLAUDE_STATES) expect(css, state).toContain(`.badge.${state}`)
  })

  // The shell is a file of its own, so a change of main.ts can ask for an id that the shell
  // does not have (for example after a rebase).
  it('has every element that main.ts looks up by id at load', () => {
    const app = mount()
    const ids = [...src('./main.ts').matchAll(/^const \w+ = document\.querySelector\('#([\w-]+)'\)/gm)].map((m) => m[1])
      .filter((id) => id !== 'app')   // the mount point, in index.html
    expect(ids.length).toBeGreaterThan(10)
    for (const id of ids) expect(app.querySelector(`#${id}`), id).not.toBeNull()
  })

  // tangentswarm #629: the Table tab sits between Boards and Events, and its table is in the
  // section of the Boards view, so it shares the board tabs, All boards, Swimlanes and Reload.
  it('has a Table tab between Boards and Events, inside the boards section', () => {
    const app = mount()
    const tabs = [...app.querySelectorAll('.views > .vtab')].map((b) => b.textContent)
    expect(tabs.slice(0, 4)).toEqual(['Windows', 'Boards', 'Table', 'Events'])
    const section = app.querySelector('#view-boards')!
    for (const id of ['table-view', 'board-tabs', 'swimlanes', 'boards-reload']) expect(section.querySelector(`#${id}`), id).not.toBeNull()
    expect(src('./main.ts')).toContain('showView(startView(location.hash))')
    expect(startView('#table')).toBe('table')
  })

  // tangentswarm #634: the search box is in the top nav line, hidden until the Table view.
  it('has a search box in the nav line, hidden until the Table view', () => {
    const nav = mount().querySelector('.views')!
    const box = nav.querySelector('input#table-search') as HTMLInputElement
    expect(box.type).toBe('search')
    expect(box.hidden).toBe(true)
    const main = src('./main.ts')
    expect(main).toContain(`tableSearchEl.hidden = v !== 'table'`)
    expect(main).toContain('{ ...tableOpts, query: tableQuery }')
    expect(main).not.toMatch(/writeTableOpts\([^)]*tableQuery/)
  })

  // tangentswarm #631 put the Sort by menu and the Done window in the boards bar; #633 moved them
  // into the table head, so they take no line of their own.
  it('has no Sort by menu or Done window in the boards bar: they are in the table head', () => {
    const app = mount()
    for (const id of ['table-controls', 'table-sort', 'table-done']) expect(app.querySelector(`#${id}`), id).toBeNull()
    const main = src('./main.ts')
    expect(main).toContain(`tableEl.addEventListener('change'`)
    expect(main).toContain('writeTableOpts(tableStore, o)')
  })

  // #633: the summary of the Table view is only the number of issues shown, so the bar never wraps.
  it('keeps the Table summary to the number of issues', () => {
    const main = src('./main.ts')
    expect(main).toContain("boardsStatusEl.textContent = `${t.shown} ${t.shown === 1 ? 'issue' : 'issues'}${paused}`")
    for (const gone of ['linked PRs', ' hidden`', 'columns ·', 'open issues ·']) expect(main, gone).not.toContain(gone)
  })

  it('main.ts still reads /status/api/limits and feeds only the strip', () => {
    const main = src('./main.ts')
    expect(main).toContain('"/status/api/limits"')
    expect(main).toContain('usageStripEl.update(data)')
    for (const gone of ['renderLimits', 'limit-rows', 'limits-error', 'waitingEl']) {
      expect(main, gone).not.toContain(gone)
    }
  })
})

describe('<usage-strip> with no side panel', () => {
  const answer = {ok: true, generated_at: 100, accounts: [
    {name: 'Claude (max)', short: 'Claude', source: 'x',
      windows: [{label: '5-hour', remaining: 58, limit: 100, unit: '%', reset_at: null, blocked: null}]}]}

  it('shows a failed load while there are no bars', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.fail('HTTP 502 <b>')
    expect(el.textContent).toContain('limits: HTTP 502 <b>')
    expect(el.querySelector('b')).toBeNull()
    el.update(answer)
    expect(el.querySelectorAll('button.ubar')).toHaveLength(1)
    expect(el.textContent).not.toContain('HTTP 502')
    el.remove()
  })

  it('keeps the bars on screen when a later load fails', () => {
    const el = document.createElement('usage-strip') as any
    document.body.append(el)
    el.update(answer)
    el.fail('timeout')
    expect(el.querySelectorAll('button.ubar')).toHaveLength(1)
    expect(el.textContent).not.toContain('timeout')
    el.remove()
  })
})
