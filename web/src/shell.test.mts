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

  // tangentswarm #629: the table of the Table tab is in the section of the Boards view, so it
  // shares the board tabs, All boards, Swimlanes and Reload. tangentswarm #778: the view tabs are
  // Table, Boards, Windows; the search box and Events stay after them.
  it('has the view tabs Table, Boards, Windows, then Events; the table is inside the boards section', () => {
    const app = mount()
    const tabs = [...app.querySelectorAll('.views > .vtab')].map((b) => b.textContent)
    expect(tabs.slice(0, 4)).toEqual(['Table', 'Boards', 'Windows', 'Events'])
    expect([...app.querySelectorAll('.views > .vtab')].slice(0, 3).map((b) => (b as HTMLElement).dataset.view))
      .toEqual(['table', 'boards', 'windows'])
    expect([...app.querySelector('.views')!.children].map((e) => e.id || (e as HTMLElement).dataset.view))
      .toEqual(['table', 'boards', 'windows', 'table-search', 'events-toggle', 'mq-open', 'mq-status', 'launch-status', 'full-ci'])
    const section = app.querySelector('#view-boards')!
    for (const id of ['table-view', 'board-tabs', 'swimlanes', 'boards-reload']) expect(section.querySelector(`#${id}`), id).not.toBeNull()
    expect(src('./main.ts')).toContain('showView(startView(location.hash))')
    expect(startView('#table')).toBe('table')
  })

  // tangentswarm #665: "Show empty columns" is next to Swimlanes, off by default, shown only in the Table view.
  it('has a Show empty columns toggle next to Swimlanes, hidden until the Table view', () => {
    const bar = mount().querySelector('#view-boards .boards-bar')!
    const wrap = bar.querySelector('#show-empty-wrap') as HTMLElement
    expect(wrap.previousElementSibling?.id).toBe('swimlanes-wrap')
    expect(wrap.hidden).toBe(true)
    expect(wrap.textContent!.trim()).toBe('Show empty columns')
    expect((wrap.querySelector('input#show-empty') as HTMLInputElement).checked).toBe(false)
    const main = src('./main.ts')
    expect(main).toContain(`showEmptyWrapEl.hidden = v !== 'table'`)
    expect(main).toContain('showEmptyEl.checked = tableOpts.showEmpty')
    expect(main).toContain('setTableOpts({ ...tableOpts, showEmpty: showEmptyEl.checked })')
  })

  // tangentswarm #919: "Show interactive windows" is next to "Show empty columns", off by default.
  it('has a Show interactive windows toggle with a tooltip, hidden until the Table view', () => {
    const wrap = mount().querySelector('#view-boards .boards-bar #show-interactive-wrap') as HTMLElement
    expect(wrap.previousElementSibling?.id).toBe('show-empty-wrap')
    expect(wrap.hidden).toBe(true)
    expect(wrap.textContent!.trim()).toBe('Show interactive windows')
    expect((wrap.querySelector('input#show-interactive') as HTMLInputElement).checked).toBe(false)
    for (const s of ['tmux', 'someone drives by hand', 'not tied to a ticket or PR', 'shows them as rows']) expect(wrap.title).toContain(s)
    const main = src('./main.ts')
    expect(main).toContain(`showInteractiveWrapEl.hidden = v !== 'table'`)
    expect(main).toContain('showInteractiveEl.checked = tableOpts.showInteractive')
    expect(main).toContain('setTableOpts({ ...tableOpts, showInteractive: showInteractiveEl.checked })')
  })

  // tangentswarm #634: the search box is in the top nav line, hidden until the Table view.
  it('has a search box in the nav line, hidden until the Table view', () => {
    const nav = mount().querySelector('.views')!
    const box = nav.querySelector('input#table-search') as HTMLInputElement
    expect(box.type).toBe('search')
    expect(box.hidden).toBe(true)
    const main = src('./main.ts')
    expect(main).toContain(`tableSearchEl.hidden = v !== 'table'`)
    expect(main).toContain('{ ...tableOpts, query: tableQuery, solo: tableSolo, workers: workersNow(), touched }')
    expect(main).not.toMatch(/writeTableOpts\([^)]*tableQuery/)
  })

  // tangentswarm #666: a Ctrl-click or Cmd-click on a column label solos it, and more
  // labels add their columns (#882); a plain click still
  // hides its rows. Escape and the End focus button clear all of them. The solo is never stored.
  it('solos a column on Ctrl-click or Cmd-click and ends it on Escape', () => {
    const main = src('./main.ts')
    expect(main).toContain("if (col && (e.ctrlKey || e.metaKey)) { tableSolo = clickSolo(tableSolo, col.dataset.col); renderBoards(); return; }")
    expect(main).toContain('if (col) { setTableOpts(toggleHidden(tableOpts, col.dataset.col)); return; }')
    expect(main.indexOf('e.ctrlKey || e.metaKey)) { tableSolo')).toBeLessThan(main.indexOf('if (col) { setTableOpts(toggleHidden'))
    expect(main).toContain("if (e.target.closest('.tv-unsolo')) { tableSolo = []; renderBoards(); return; }")
    expect(main).toMatch(/if \(e\.key !== 'Escape' \|\| !tableSolo\.length[\s\S]*?tableSolo = \[\];\s*renderBoards\(\);\s*\}, true\);/)
    expect(main).not.toMatch(/writeTableOpts\([^)]*tableSolo/)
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

  // #633: the summary of the Table view is short, so the line never wraps. #663: it is "<N> shown",
  // and "<N>/<M> active" from the windows snapshot is next to it.
  it('keeps the Table summary to the number of rows shown and the active agents', () => {
    const main = src('./main.ts')
    expect(main).toContain('boardsStatusEl.textContent = `${t.shown} shown${paused}`')
    expect(main).toContain('agentsActiveEl.textContent = agentsLine(data.capacity)')
    for (const gone of ['linked PRs', ' hidden`', 'columns ·', 'open issues ·', "'issue' : 'issues'"]) expect(main, gone).not.toContain(gone)
  })

  // #663: line 1 is the usage strip; line 2 is the title, the view tabs, the server load and
  // Log out at the far right, after the load.
  it('puts Log out at the far right of the header, after the server load', () => {
    const app = mount()
    const header = app.querySelector('header')!
    expect(app.firstElementChild!.tagName.toLowerCase()).toBe('usage-strip')
    expect(header.querySelector('.views form.logout')).toBeNull()
    const end = header.lastElementChild!
    expect(end.className).toBe('head-end')
    expect([...end.children].map((e) => e.tagName.toLowerCase() + (e.id ? `#${e.id}` : `.${e.className}`)))
      .toEqual(['server-clock#uptime', 'form.logout'])
    // tangentswarm #778: the header and the browser tab both say tangentswarm.
    expect(header.firstElementChild!.querySelector('h1')!.textContent).toBe('tangentswarm')
    expect(src('../index.html')).toContain('<title>tangentswarm</title>')
    const css = src('./style.css')
    expect(css).toMatch(/\.head-end\s*\{[^}]*margin-left:\s*auto/)
    expect(css).not.toMatch(/\.uptime\s*\{[^}]*position:\s*absolute/)
  })

  // #663: the All tab, and the tools that the Table view moves into its head as one group.
  it('names the all-boards tab All, and groups Swimlanes, the icon Reload and the status', () => {
    const main = src('./main.ts')
    expect(main).toContain("[ALL_PICK, 'All', 'Every board']")
    expect(main).not.toContain("'All boards'")
    const app = mount()
    const tools = app.querySelector('.boards-bar > #boards-tools')!
    for (const id of ['swimlanes-wrap', 'boards-reload', 'boards-status', 'agents-active', 'table-help-wrap']) {
      expect(tools.querySelector(`#${id}`), id).not.toBeNull()
    }
    const reload = app.querySelector('#boards-reload') as HTMLButtonElement
    expect(reload.textContent).toBe('\u21bb')
    expect(reload.getAttribute('aria-label')).toBe('Reload the boards')
    expect(reload.title).toBe('Reload the boards')
    expect((app.querySelector('#agents-active') as HTMLElement).hidden).toBe(true)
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

describe('the Merge Queue button (#779)', () => {
  const mount = () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    return app
  }

  it('is on the top header line right after Events, with its status indicator next to it', () => {
    const nav = mount().querySelector('header .title-row nav.views')!
    const kids = Array.from(nav.children)
    const events = kids.findIndex((el) => el.id === 'events-toggle')
    expect(events).toBeGreaterThan(-1)
    expect(kids[events + 1].id).toBe('mq-open')
    expect(kids[events + 1].textContent).toBe('Merge Queue')
    expect(kids[events + 1].tagName).toBe('BUTTON')
    expect(kids[events + 2].id).toBe('mq-status')
  })

  it('opens the merge-queue window in the live pane modal (main.ts)', () => {
    const main = src('main.ts')
    expect(main).toMatch(/mqOpenEl\.addEventListener\('click', openMq\)/)
    expect(main).toMatch(/openView\(\{ mode: 'mq'/)
    expect(main).toMatch(/v\.mode === 'mq'\) v = \{ \.\.\.v, target: mqTarget\(mqNow\(\)\) \}/)
    expect(main).toMatch(/if \(v\.mode === 'worker' \|\| v\.mode === 'mq'\) return v\.target/)
  })
})
