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
