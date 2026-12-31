// The last hourly full CI run at the top of the page (tangentswarm #918).
import {readFileSync} from 'node:fs'
import {afterEach, describe, expect, it} from 'vitest'
import {DEFAULT_TZ, setDisplayTz} from './display-tz.ts'
import {fmtSeconds, fullCiHtml, fullCiIndicator, type FullCi} from './full-ci.ts'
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
afterEach(() => setDisplayTz(DEFAULT_TZ))

describe('fullCiIndicator', () => {
  it('gives the result, the commit and the end in the display time zone', () => {
    expect(fullCiIndicator(run())).toMatchObject({text: 'full CI: pass fd4117c2 Dec 29, 12:19 AM ET', cls: 'fc-ok'})
    setDisplayTz('America/Los_Angeles')
    expect(fullCiIndicator(run())!.text).toBe('full CI: pass fd4117c2 Dec 28, 9:19 PM PT')
  })

  it('has its own label for the tests of the swarm', () => {
    const s = fullCiIndicator(run({repo: 'acme/swarm'}), 'swarm tests')!
    expect(s.text).toBe('swarm tests: pass fd4117c2 Dec 29, 12:19 AM ET')
    expect(s.title).toContain('acme/swarm')
  })

  it('names the red suites, a timeout too', () => {
    const s = fullCiIndicator(run({status: 'fail', suites: [{name: 'vitest', status: 'pass'},
      {name: 'svc/rs', status: 'fail'}, {name: 'mna', status: 'timeout'}]}))!
    expect(s.text).toContain('full CI: fail (svc/rs, mna) fd4117c2')
    expect(s.cls).toBe('fc-bad')
  })

  it('shows a setup error and a record that cannot be read, never as a pass', () => {
    const e = fullCiIndicator(run({status: 'error', error: 'setup npm ci failed', suites: []}))!
    expect(e.cls).toBe('fc-bad')
    expect(e.title).toContain('setup npm ci failed')
    expect(fullCiIndicator({status: 'unknown', error: 'ValueError: x', suites: []}))
      .toMatchObject({text: 'full CI: unknown', cls: 'fc-muted'})
  })

  it('shows nothing with no run or an older server', () => {
    for (const r of [null, undefined]) {
      expect(fullCiIndicator(r)).toBeNull()
      expect(fullCiHtml(r)).toBe('')
    }
  })
})

describe('fullCiHtml', () => {
  it('lists the commit, each suite with its time, the total and the log', () => {
    const el = draw(run())
    expect([...el.children].map((c) => c.textContent)).toEqual(['Tested fd4117c2 Merge x', 'vitest pass 5m55s',
      'mna-app pass 3s', 'total 18m58s, of which 2m36s waiting for the test slot', 'log: /x/y.log'])
    expect(el.querySelector('a')!.getAttribute('href')).toBe(`https://github.com/acme/tool/commit/${SHA}`)
  })

  it('escapes the text of the record', () => {
    const bad = '"><img src=x onerror=alert(1)>'
    const el = draw(run({subject: bad, error: bad, log: bad, sha: bad, suites: [{name: bad, status: bad}]}))
    expect(el.querySelector('img')).toBeNull()
  })

  it('rounds the seconds before it splits them', () => {
    expect([0, 59.4, 59.6, 119.7, 3600].map(fmtSeconds)).toEqual(['0s', '59s', '1m00s', '2m00s', '60m00s'])
  })
})

describe('the page', () => {
  it('has the detail line below the header, hidden until a click', () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    expect(app.querySelector('header + #status-line #full-ci')!.getAttribute('aria-controls')).toBe('full-ci-detail')
    expect((app.querySelector('header ~ #full-ci-detail') as HTMLElement).hidden).toBe(true)
  })

  it('has the same two parts for the tests of the swarm', () => {
    const app = document.createElement('div')
    app.innerHTML = SHELL_HTML
    const b = app.querySelector('#status-line #swarm-ci') as HTMLElement
    expect(b.hidden && b.getAttribute('aria-controls')).toBe('swarm-ci-detail')
    expect((app.querySelector('header ~ #swarm-ci-detail') as HTMLElement).hidden).toBe(true)
    expect(src('./main.ts')).toContain("{ id: 'swarm-ci', key: 'swarm_ci', label: 'swarm tests' }")
  })

  it('is painted on each snapshot and on a change of the time zone', () => {
    const main = src('./main.ts')
    expect(main).toMatch(/paintLaunch\(\);\n\s*paintFullCi\(\);\n\}/)
    expect(main).toMatch(/onDisplayTz\(\(\) => \{[^}]*paintFullCi\(\);/)
  })
})
