// The hourly full CI runs in the header (tangentswarm #918, #1071): the data of a button, its details,
// and <ci-badges>.
import {readFileSync} from 'node:fs'
import {afterEach, describe, expect, it, vi} from 'vitest'
import './ci-badges.ts'
import {DEFAULT_TZ, setDisplayTz} from './display-tz.ts'
import {ciBadge, fmtSeconds, fullCiHtml, type FullCi} from './full-ci.ts'
import {SHELL_HTML} from './shell.ts'

const src = (name: string) => readFileSync(new URL(name, import.meta.url), 'utf8')
const SHA = 'fd4117c2e70d17ab5a7d23ed3de2daf3421124f5'
const run = (o: Partial<FullCi> = {}): FullCi => ({repo: 'acme/tool', status: 'pass', sha: SHA, subject: 'Merge x',
  finished: Date.UTC(2026, 11, 29, 5, 19) / 1000, total_s: 1137.8, slot_wait_s: 155.7, error: '', log: '/x/y.log',
  suites: [{name: 'vitest', status: 'pass', seconds: 355.2}, {name: 'mna-app', status: 'pass', seconds: 3.4}], ...o})
const draw = (r: FullCi | null | undefined) => {
  const el = document.createElement('div')
  el.innerHTML = fullCiHtml(r)
  return el
}
const GOING = {sha: 'b'.repeat(40), subject: 'Merge y', range: 'a..b', started: Date.UTC(2026, 11, 29, 6) / 1000, log: '/x/z.log'}
afterEach(() => { setDisplayTz(DEFAULT_TZ); document.body.innerHTML = ''; vi.restoreAllMocks() })

describe('ciBadge', () => {
  it('has only the label and the state, with the result in the tooltip', () => {
    expect(ciBadge(run(), 'MN')).toEqual({label: 'MN', state: 'pass', title: 'MN tests: pass'})
  })

  it('takes the label of the server, and its own only without one', () => {
    expect(ciBadge(run({label: 'plat'}), 'MN')).toMatchObject({label: 'plat', title: 'plat tests: pass'})
    expect(ciBadge(run({label: ''}), 'swarm')!.label).toBe('swarm')
  })

  it('names the red suites, a timeout too', () => {
    const s = ciBadge(run({status: 'fail', suites: [{name: 'vitest', status: 'pass'},
      {name: 'svc/rs', status: 'fail'}, {name: 'mna', status: 'timeout'}]}), 'MN')
    expect(s).toMatchObject({state: 'fail', title: 'MN tests: fail (svc/rs, mna)'})
  })

  it('does not call a reused suite red: the runner took its earlier pass', () => {
    const r = run({suites: [{name: 'mna-release', status: 'reused', seconds: 0}]})
    expect(ciBadge(r, 'MN')!.title).toBe('MN tests: pass')
    const el = draw(r)
    expect(el.textContent).not.toContain('Not passed')
    expect(el.querySelector('.fc-bad')).toBeNull()
  })

  it('shows a setup error as red, and a record that cannot be read as unknown, never as a pass', () => {
    expect(ciBadge(run({status: 'error', suites: []}), 'MN')).toMatchObject({state: 'fail', title: 'MN tests: error'})
    expect(ciBadge({status: 'unknown', error: 'ValueError: x', suites: []}, 'MN')).toMatchObject({state: 'unknown', title: 'MN tests: unknown'})
  })

  it('shows a run that goes on now, with the last result in the tooltip', () => {
    expect(ciBadge(run({running: GOING}), 'MN')).toMatchObject({state: 'running', title: 'MN tests: running, last result pass'})
    expect(ciBadge({status: 'none', suites: [], running: GOING}, 'MN')).toMatchObject({state: 'running', title: 'MN tests: running'})
    expect(ciBadge(run({running: null}), 'MN')!.state).toBe('pass')
  })

  it('shows nothing with no run or an older server', () => {
    for (const r of [null, undefined]) {
      expect(ciBadge(r, 'MN')).toBeNull()
      expect(fullCiHtml(r)).toBe('')
    }
  })
})

describe('fullCiHtml', () => {
  const text = (r: FullCi) => [...draw(r).children].map((c) => c.textContent)

  it('lists the result, the commit, the times, each suite and the log', () => {
    const el = draw(run())
    expect([...el.children].map((c) => c.textContent)).toEqual(['Hourly full tests of main of acme/tool',
      'Result: pass, finished Dec 29, 12:19 AM ET', 'Tested fd4117c2 Merge x',
      'Total 18m58s, of which 2m36s waiting for the test slot', 'vitest pass 5m55s', 'mna-app pass 3s', 'log: /x/y.log'])
    expect(el.querySelector('a')!.getAttribute('href')).toBe(`https://github.com/acme/tool/commit/${SHA}`)
  })

  it('gives the end in the display time zone', () => {
    setDisplayTz('America/Los_Angeles')
    expect(text(run())[1]).toBe('Result: pass, finished Dec 28, 9:19 PM PT')
  })

  it('names the red suites and the error', () => {
    const t = text(run({status: 'fail', error: 'boom', suites: [{name: 'a', status: 'pass'}, {name: 'b', status: 'fail'}, {name: 'c', status: 'timeout'}]}))
    expect(t).toContain('Not passed: b, c')
    expect(t).toContain('boom')
  })

  it('gives the run that goes on now before the last result', () => {
    const el = draw(run({running: GOING}))
    expect([...el.children].slice(1, 5).map((c) => c.textContent)).toEqual(['Running now, started Dec 29, 1:00 AM ET',
      'Testing bbbbbbbb Merge y', 'log: /x/z.log', 'Last result: pass, finished Dec 29, 12:19 AM ET'])
    expect([...el.querySelectorAll('a')].map((a) => a.getAttribute('href')!.slice(-40))).toEqual([GOING.sha, SHA])
    expect(text({status: 'none', suites: [], running: GOING}).at(-1)).toBe('No earlier result')
  })

  it('escapes the text of the record', () => {
    const bad = '"><img src=x onerror=alert(1)>'
    const el = draw(run({subject: bad, error: bad, log: bad, sha: bad, suites: [{name: bad, status: bad}],
      repo: bad, label: bad, running: {sha: bad, subject: bad, log: bad}}))
    expect(el.querySelector('img')).toBeNull()
  })

  it('rounds the seconds before it splits them', () => {
    expect([0, 59.4, 59.6, 119.7, 3600].map(fmtSeconds)).toEqual(['0s', '59s', '1m00s', '2m00s', '60m00s'])
  })
})

describe('ci-badges', () => {
  const mount = (data: unknown = {full_ci: run({label: 'MN'}), swarm_ci: run({label: 'swarm', repo: 'acme/swarm', status: 'fail'})}) => {
    const el = document.createElement('ci-badges') as any
    document.body.append(el)
    el.update(data)
    return el
  }
  const btn = (el: Element, id = 'full-ci') => el.querySelector(`#${id}`) as HTMLButtonElement
  const pop = (el: Element, id = 'full-ci') => el.querySelector(`#${id}-detail`) as HTMLElement
  const shown = (el: Element) => ['full-ci', 'swarm-ci'].filter((id) => !pop(el, id).hidden)
  const escape = () => document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))

  it('shows one button for each repo: its label, an icon, and the status as tooltip and name', () => {
    const el = mount()
    expect(['full-ci', 'swarm-ci'].map((id) => [btn(el, id).textContent, btn(el, id).dataset.state])).toEqual([['MN', 'pass'], ['swarm', 'fail']])
    expect(btn(el).title).toBe('MN tests: pass')
    expect(btn(el).getAttribute('aria-label')).toBe('MN tests: pass')
    expect(btn(el).querySelectorAll('svg')).toHaveLength(1)
    expect(shown(el)).toEqual([])
  })

  it('has another icon of the same size for each state', () => {
    const el = mount()
    const icons = [run(), run({status: 'error'}), run({running: GOING}), run({status: 'unknown'})].map((r) => {
      el.update({full_ci: r})
      return btn(el).querySelector('.ci-icon')!.innerHTML
    })
    expect(new Set(icons).size).toBe(4)
    expect(icons.every((i) => i.includes('width="14" height="14"'))).toBe(true)
    const css = src('./style.css')
    for (const [state, color] of [['pass', 'working'], ['fail', 'error'], ['running', 'program']]) {
      expect(css).toContain(`.ci-btn[data-state="${state}"] .ci-icon { color: var(--${color});`)
    }
  })

  it('hides the button of a repo with no run, and closes its details', () => {
    const el = mount()
    btn(el).click()
    el.update({full_ci: null, swarm_ci: run()})
    expect((btn(el).parentElement as HTMLElement).hidden).toBe(true)
    expect((btn(el, 'swarm-ci').parentElement as HTMLElement).hidden).toBe(false)
    expect(shown(el)).toEqual([])
    el.update(null)   // no snapshot yet
    expect((btn(el, 'swarm-ci').parentElement as HTMLElement).hidden).toBe(true)
  })

  it('opens the details on a click, one at a time, and closes them on a second click', () => {
    const el = mount()
    btn(el).click()
    expect(shown(el)).toEqual(['full-ci'])
    expect(btn(el).getAttribute('aria-expanded')).toBe('true')
    expect(btn(el).getAttribute('aria-controls')).toBe(pop(el).id)
    expect(pop(el).textContent).toContain('Tested fd4117c2 Merge x')
    btn(el, 'swarm-ci').click()
    expect(shown(el)).toEqual(['swarm-ci'])
    expect(btn(el).getAttribute('aria-expanded')).toBe('false')
    btn(el, 'swarm-ci').click()
    expect(shown(el)).toEqual([])
  })

  it('closes on a click outside or Escape, not on a click in the details', () => {
    const el = mount()
    btn(el).click()
    pop(el).querySelector('b')!.dispatchEvent(new MouseEvent('click', {bubbles: true, composed: true}))
    expect(shown(el)).toEqual(['full-ci'])
    document.body.click()
    expect(shown(el)).toEqual([])
    btn(el).click()
    pop(el).querySelector('a')!.focus()
    escape()
    expect(shown(el)).toEqual([])
    expect(document.activeElement).toBe(btn(el))
  })

  it('keeps the open details and their links through a push with the same run, and draws a new one', () => {
    const el = mount()
    btn(el).click()
    const link = pop(el).querySelector('a')
    el.update({full_ci: run({label: 'MN'})})
    expect(pop(el).querySelector('a')).toBe(link)
    el.update({full_ci: run({label: 'MN', running: GOING})})
    expect(shown(el)).toEqual(['full-ci'])
    expect(pop(el).textContent).toContain('Running now')
  })

  it('keeps the details inside the screen', () => {
    const el = mount()
    vi.spyOn(btn(el), 'getBoundingClientRect').mockReturnValue({left: window.innerWidth - 50, bottom: 40} as DOMRect)
    Object.defineProperty(pop(el), 'offsetWidth', {value: 300})
    btn(el).click()
    expect(pop(el).style.left).toBe('-258px')   // 300 wide, 8 from the right edge
    expect(pop(el).style.maxHeight).toBe(`${window.innerHeight - 48}px`)
  })

  it('escapes a configured label', () => {
    const el = mount({full_ci: run({label: '<img src=x>'})})
    expect(el.querySelector('img')).toBeNull()
    expect(btn(el).textContent).toBe('<img src=x>')
  })
})

describe('the page', () => {
  it('has the buttons in the header, right after the RAM and disk bars, and none on the status line', () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    expect(app.querySelector('header > #host-bars + #ci-badges')).not.toBeNull()
    expect(app.querySelector('#status-line #full-ci, #status-line #swarm-ci')).toBeNull()
  })

  it('is painted on each snapshot and on a change of the time zone', () => {
    const main = src('./main.ts')
    expect(main).toContain('ciBadgesEl.update(last)')
    expect(main).toMatch(/paintLaunch\(\);\n\s*paintFullCi\(\);\n\}/)
    expect(main).toMatch(/onDisplayTz\(\(\) => \{[^}]*paintFullCi\(\);/)
  })
})
