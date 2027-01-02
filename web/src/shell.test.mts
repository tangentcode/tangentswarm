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

  it('keeps the usage strip at the very top of the page, in the app bar (#962)', () => {
    const app = mount()
    expect(app.firstElementChild!.id).toBe('app-bar')
    expect(app.firstElementChild!.querySelector('usage-strip')).not.toBeNull()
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

  // tangentswarm #629: the table of the Table view is in the section of the Boards view, so it
  // shares the board tabs, All boards, Swimlanes and Reload. tangentswarm #962: the header is the
  // display dropdown, the Events and Merge Queue icons, the merge status, the search box, the load.
  it('has the header controls in the order of #962; the table is inside the boards section', () => {
    const app = mount()
    const header = app.querySelector('header')!
    expect([...header.children].map((e) => e.id)).toEqual(['view-menu', 'events-toggle', 'mq-open', 'mq-status', 'table-search', 'load', 'host-bars', 'ci-badges'])
    for (const id of ['events-toggle', 'mq-open']) {
      const b = header.querySelector(`#${id}`) as HTMLElement
      expect(b.textContent, id).toBe('')   // an icon only, with a name and a tooltip
      expect(b.querySelector('svg.hicon'), id).not.toBeNull()
      expect(b.title.startsWith(b.getAttribute('aria-label')!), id).toBe(true)
    }
    const section = app.querySelector('#view-boards')!
    for (const id of ['table-view', 'board-tabs', 'swimlanes', 'boards-reload']) expect(section.querySelector(`#${id}`), id).not.toBeNull()
    expect(src('./main.ts')).toContain('showView(startView(location.hash))')
    expect(startView('#table')).toBe('table')
    expect(startView('')).toBe('windows')   // #962
  })

  // tangentswarm #962: each toggle is a small icon with its explanation as the tooltip.
  it('has the three Table toggles as icons, in order, each with a tooltip', () => {
    const wraps = [...mount().querySelectorAll<HTMLElement>('#boards-tools > .itoggle')]
    expect(wraps.map((w) => w.id)).toEqual(['show-interactive-wrap', 'show-empty-wrap', 'swimlanes-wrap'])
    for (const w of wraps) {
      expect(w.querySelector('svg.hicon'), w.id).not.toBeNull()
      const name = w.textContent!.trim()
      expect(w.querySelector('span.vh')!.textContent, w.id).toBe(name)   // the name is for a screen reader
      expect(w.title, w.id).toMatch(new RegExp(`^${name}\\. .*On: .*Off: `))
    }
    expect(src('./style.css')).toMatch(/\.itoggle:has\(input:checked\)/)
  })

  // tangentswarm #665: "Show empty columns" is next to Swimlanes, off by default, shown only in the Table view.
  it('has a Show empty columns toggle next to Swimlanes, hidden until the Table view', () => {
    const bar = mount().querySelector('#view-boards .boards-bar')!
    const wrap = bar.querySelector('#show-empty-wrap') as HTMLElement
    expect(wrap.nextElementSibling?.id).toBe('swimlanes-wrap')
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
    expect(wrap.nextElementSibling?.id).toBe('show-empty-wrap')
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
    const nav = mount().querySelector('header')!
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
    expect(main).toContain('launchIndicator(last && last.launcher, last && last.capacity)')
    for (const gone of ['linked PRs', ' hidden`', 'columns ·', 'open issues ·', "'issue' : 'issues'"]) expect(main, gone).not.toContain(gone)
  })

  // #962: the app bar is the title, the usage strip, the server time and Log out at the far right.
  it('puts Log out at the far right of the app bar, after the server time', () => {
    const app = mount()
    const bar = app.querySelector('#app-bar')!
    expect([...bar.children].map((e) => e.tagName.toLowerCase())).toEqual(['h1', 'usage-strip', 'server-clock', 'form'])
    expect(app.querySelectorAll('form.logout')).toHaveLength(1)
    // tangentswarm #778: the page and the browser tab both say tangentswarm.
    expect(bar.querySelector('h1')!.textContent).toBe('tangentswarm')
    expect(src('../index.html')).toContain('<title>tangentswarm</title>')
    const css = src('./style.css')
    expect(css).toMatch(/\.app-bar \.uptime\s*\{[^}]*margin-left:\s*auto/)
    expect(css).not.toMatch(/\.uptime\s*\{[^}]*position:\s*absolute/)
  })

  // #962: the active workers and the shown tickets are at the right end of the status line.
  it('has one status line below the header, with the active and shown counts at the right', () => {
    const line = mount().querySelector('header + #status-line')!
    expect([...line.children].map((e) => e.id || e.className)).toEqual(['launch-held', 'status-end'])
    expect([...line.lastElementChild!.children].map((e) => e.id)).toEqual(['agents-active', 'boards-status'])
    expect(src('./style.css')).toMatch(/\.status-end \{[^}]*margin-left: auto/)
    expect(src('./main.ts')).toContain('boardsStatusEl.hidden = !boards')
  })

  // #962: only a phone lets the header wrap.
  it('keeps the header on one row: it does not wrap, and the search box and merge status shrink', () => {
    const css = src('./style.css')
    expect(css.match(/^header \{[^}]*\}/m)![0]).not.toContain('wrap')
    expect(css).toMatch(/^\.tv-search \{ flex: 0 1 /m)
    expect(css).toMatch(/^\.mq-status \{ flex: 0 1 auto/m)
  })

  // #663: the All tab, and the tools that the Table view moves into its head as one group.
  it('names the all-boards tab All, and groups Swimlanes, the icon Reload and the help', () => {
    const main = src('./main.ts')
    expect(main).toContain("[ALL_PICK, 'All', 'Every board']")
    expect(main).not.toContain("'All boards'")
    const app = mount()
    const tools = app.querySelector('.boards-bar > #boards-tools')!
    for (const id of ['swimlanes-wrap', 'boards-reload', 'table-help-wrap']) {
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

  it('is in the header right after Events, with its status indicator next to it', () => {
    const nav = mount().querySelector('header')!
    const kids = Array.from(nav.children)
    const events = kids.findIndex((el) => el.id === 'events-toggle')
    expect(events).toBeGreaterThan(-1)
    expect(kids[events + 1].id).toBe('mq-open')
    expect(kids[events + 1].getAttribute('aria-label')).toBe('Merge Queue')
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
