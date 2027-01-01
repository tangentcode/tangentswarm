// @vitest-environment node
// tangentswarm #554: the login settings of the web/ server config (config.mts).
import {describe, expect, it} from 'vitest'
import {loadConfig} from './config.mts'

const BASE = {ok: true, host: '127.0.0.1', port: 8781, claude_projects: '/cp', board_snapshot: '/b', boards_cache: '/c'}
const run = (cfg: object) => (() => ({stdout: JSON.stringify(cfg), stderr: '', status: 0})) as any

describe('loadConfig: the site login', () => {
  it('takes the files and the session time from the config', () => {
    const c = loadConfig({}, run({...BASE, site_pin_file: '/p', site_secret_file: '/s', site_session_days: 45}))
    expect(c.sitePinFile).toBe('/p')
    expect(c.siteSecretFile).toBe('/s')
    expect(c.siteSessionSec).toBe(45 * 86400)
  })

  it('the environment names other files', () => {
    const c = loadConfig({STATUS_SITE_PIN_FILE: '/ep', STATUS_SITE_SECRET_FILE: '/es'},
      run({...BASE, site_pin_file: '/p', site_secret_file: '/s', site_session_days: 45}))
    expect(c.sitePinFile).toBe('/ep')
    expect(c.siteSecretFile).toBe('/es')
  })

  it('refuses a session time under one day', () => {
    expect(() => loadConfig({}, run({...BASE, site_session_days: 0}))).toThrow(/site_session_days/)
    expect(() => loadConfig({}, run({...BASE, site_session_days: 'x'}))).toThrow(/site_session_days/)
  })
})

// tangentswarm #903
describe('loadConfig: the GraphQL log', () => {
  it('takes the file from the config; the environment names another file', () => {
    expect(loadConfig({}, run({...BASE, gql_log: '/g'})).gqlLog).toBe('/g')
    expect(loadConfig({SWARM_GQL_LOG: '/other'}, run({...BASE, gql_log: '/g'})).gqlLog).toBe('/other')
    expect(loadConfig({}, run(BASE)).gqlLog).toBe('')
  })
})

// tangentswarm #854
describe('loadConfig: the header load', () => {
  it('takes the sample file and the load per CPU from the config; the environment names another file', () => {
    const cfg = {...BASE, load_history: '/lh', load_per_cpu: 2.5}
    expect(loadConfig({}, run(cfg))).toMatchObject({loadHistory: '/lh', loadPerCpu: 2.5})
    expect(loadConfig({STATUS_LOAD_HISTORY: '/other'}, run(cfg)).loadHistory).toBe('/other')
    expect(loadConfig({}, run(BASE))).toMatchObject({loadHistory: '', loadPerCpu: 0})
  })
})

// tangentswarm #1044
describe('loadConfig: the RAM and disk samples', () => {
  it('takes the file from the config; the environment names another file', () => {
    const cfg = {...BASE, host_history: '/hh'}
    expect(loadConfig({}, run(cfg)).hostHistory).toBe('/hh')
    expect(loadConfig({STATUS_HOST_HISTORY: '/other'}, run(cfg)).hostHistory).toBe('/other')
    expect(loadConfig({}, run(BASE)).hostHistory).toBe('')
  })
})

// tangentswarm #855: the time zone that the uptime answer gives to the page.
describe('loadConfig: the display time zone', () => {
  it('takes the zone of the config', () => {
    expect(loadConfig({}, run({...BASE, display_timezone: 'Europe/London'})).displayTimezone).toBe('Europe/London')
  })

  it('is Eastern Time when the zone is missing or unknown', () => {
    expect(loadConfig({}, run(BASE)).displayTimezone).toBe('America/New_York')
    expect(loadConfig({}, run({...BASE, display_timezone: 'Mars/Olympus'})).displayTimezone).toBe('America/New_York')
  })
})
