// @vitest-environment node
// tangentswarm #554: the cookie login of the site (site-auth.mts). The server here listens on
// the loopback only, with a PIN file and a secret file in a temp directory.
import {afterEach, describe, expect, it} from 'vitest'
import {spawnSync} from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
import type {AddressInfo} from 'node:net'
import {
  COOKIE, GATE_PATH, LOGIN_PATH, LOGOUT_PATH, REFERRER_POLICY, cookieValues, createSiteAuth, hashPin, loadSecret,
  loginPage, makeToken, readToken, safeGoal, verifyPin,
} from './site-auth.mts'
import type {SiteAuthOptions} from './site-auth.mts'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const PIN = '4711'
const SESSION = 1000          // seconds, set here and read back below
const REFRESH = 100
const MAX_FAILS = 3
const WINDOW = 60
// Cheap scrypt costs keep the tests fast. The server reads the costs from the PIN line.
const pinLine = (pin: string) => hashPin(pin, undefined, 16, 1, 1)

const HOST = 'swarm.example'
const ORIGIN = `https://${HOST}`

// The headers that Chrome and Firefox send with a form POST to the same site, from a page that
// was served with this Referrer-Policy (the Fetch spec, "serializing a request origin"). With
// "no-referrer" the Origin is "null" (#596). No header means the default policy.
function browserPost(policy: string | undefined, page: string): Record<string, string> {
  const p = (policy || 'strict-origin-when-cross-origin').split(',').map((x) => x.trim()).pop()
  if (p === 'no-referrer') return {Host: HOST, Origin: 'null'}
  return {Host: HOST, Origin: ORIGIN, Referer: `${ORIGIN}${page}`}
}

const cleanups: (() => void)[] = []
afterEach(() => { for (const c of cleanups.splice(0)) c() })

interface Site {
  dir: string; pinFile: string; secretFile: string; clock: {ms: number}
  auth: ReturnType<typeof createSiteAuth>
  req: (method: string, url: string, o?: {cookie?: string; body?: string; headers?: Record<string, string>}) =>
    Promise<{status: number; headers: http.IncomingHttpHeaders; body: string; setCookie: string}>
  login: (pin?: string, o?: {goal?: string; headers?: Record<string, string>}) => ReturnType<Site['req']>
  cookieOf: (setCookie: string) => string
}

async function site(over: Partial<SiteAuthOptions> = {}, {pin = PIN as string | null} = {}): Promise<Site> {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'site-auth-'))
  const pinFile = path.join(dir, 'pin')
  const secretFile = path.join(dir, 'secret')
  if (pin !== null) fs.writeFileSync(pinFile, `${pinLine(pin)}\n`)
  const clock = {ms: 1_800_000_000_000}
  const auth = createSiteAuth({
    pinFile, secretFile, sessionSec: SESSION, refreshSec: REFRESH, maxFails: MAX_FAILS,
    maxFailsTotal: 1000, failWindowSec: WINDOW, now: () => clock.ms, ...over,
  })
  const server = http.createServer(async (q, s) => {
    if (!(await auth.handle(q, s))) { s.writeHead(418); s.end('other') }
  })
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r))
  const port = (server.address() as AddressInfo).port
  cleanups.push(() => { server.close(); fs.rmSync(dir, {recursive: true, force: true}) })
  const req: Site['req'] = (method, url, o = {}) => new Promise((resolve, reject) => {
    const headers: Record<string, string> = {...(o.headers || {})}
    if (o.cookie) headers.Cookie = o.cookie
    if (o.body !== undefined) {
      headers['Content-Type'] = 'application/x-www-form-urlencoded'
      headers['Content-Length'] = String(Buffer.byteLength(o.body))
    }
    const r = http.request({host: '127.0.0.1', port, method, path: url, headers, agent: false}, (res) => {
      let body = ''
      res.on('data', (d) => { body += d })
      res.on('end', () => resolve({
        status: res.statusCode || 0, headers: res.headers, body,
        setCookie: (res.headers['set-cookie'] || []).join('\n'),
      }))
    })
    r.on('error', reject)
    r.end(o.body)
  })
  const login: Site['login'] = (p = PIN, o = {}) => {
    const form = new URLSearchParams({pin: p})
    if (o.goal !== undefined) form.set('goal', o.goal)
    return req('POST', LOGIN_PATH, {body: form.toString(), headers: o.headers})
  }
  const cookieOf = (setCookie: string) => setCookie.split(';')[0]
  return {dir, pinFile, secretFile, clock, auth, req, login, cookieOf}
}

describe('the PIN', () => {
  it('verifies only the PIN of the line', async () => {
    const line = pinLine(PIN)
    expect(await verifyPin(PIN, line)).toBe(true)
    expect(await verifyPin(`${PIN}0`, line)).toBe(false)
    expect(await verifyPin('', line)).toBe(false)
  })

  it('a bad line matches nothing', async () => {
    for (const line of ['', PIN, 'scrypt$16$1$1$$', 'scrypt$999999999$8$1$AAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAA']) {
      expect(await verifyPin(PIN, line)).toBe(false)
    }
  })

  it('verifies the line that set_site_pin.py writes', async () => {
    const r = spawnSync('python3', ['-c', 'import sys, set_site_pin as s; print(s.hash_pin(sys.argv[1]))', PIN],
      {cwd: HERE, encoding: 'utf8'})
    expect(r.status, r.stderr).toBe(0)
    expect(await verifyPin(PIN, r.stdout)).toBe(true)
    expect(await verifyPin('0000', r.stdout)).toBe(false)
  })
})

describe('the secret file', () => {
  it('is made one time, with mode 0600', async () => {
    const s = await site()
    const a = loadSecret(s.secretFile)
    expect(a.length).toBeGreaterThanOrEqual(32)
    expect(fs.statSync(s.secretFile).mode & 0o777).toBe(0o600)
    expect(loadSecret(s.secretFile)).toBe(a)
    expect(fs.readdirSync(s.dir).filter((f) => f.endsWith('.tmp'))).toEqual([])
  })

  it('a secret that another server wrote first is kept', async () => {
    const s = await site()
    // The other server makes the file between this server's read and its link.
    const link = fs.linkSync
    fs.linkSync = ((from: fs.PathLike, to: fs.PathLike) => {
      fs.writeFileSync(s.secretFile, 'the-secret-of-the-other-server\n')
      return link(from, to)
    }) as typeof fs.linkSync
    try {
      expect(loadSecret(s.secretFile)).toBe('the-secret-of-the-other-server')
    } finally {
      fs.linkSync = link
    }
    expect(fs.readdirSync(s.dir).filter((f) => f.endsWith('.tmp'))).toEqual([])
  })
})

describe('the token', () => {
  const key = Buffer.from('k'.repeat(32))
  it('is good until it expires, and only with the same key and times', () => {
    const t = makeToken(key, 100, 200)
    expect(readToken(key, t, 150)).toEqual({issued: 100, expires: 200})
    expect(readToken(key, t, 200)).toBeNull()
    expect(readToken(Buffer.from('x'.repeat(32)), t, 150)).toBeNull()
    expect(readToken(key, t.replace('.200.', '.900.'), 150)).toBeNull()
    expect(readToken(key, makeToken(key, 5000, 9000), 150)).toBeNull()      // issued in the future
    expect(readToken(key, 'v1.100.200.', 150)).toBeNull()
    expect(readToken(key, '', 150)).toBeNull()
  })

  it('reads each value of the cookie from the header', () => {
    expect(cookieValues(`a=1; ${COOKIE}=x.y; b=2; ${COOKIE}=z`)).toEqual(['x.y', 'z'])
    expect(cookieValues(`not${COOKIE}=1`)).toEqual([])
    expect(cookieValues(undefined)).toEqual([])
  })
})

describe('the goal', () => {
  it('is a path of this site, else /', () => {
    expect(safeGoal('/?view=boards')).toBe('/?view=boards')
    expect(safeGoal('/a/b?x=1#y')).toBe('/a/b?x=1#y')
    for (const bad of [null, '', 'https://evil.example/', '//evil.example/', '/\\evil.example', 'a/b',
      '/a\nb', LOGIN_PATH, `${LOGOUT_PATH}?x=1`, GATE_PATH, `/${'a'.repeat(3000)}`]) {
      expect(safeGoal(bad)).toBe('/')
    }
  })

  it('is escaped in the login page', () => {
    const html = loginPage('/?a="><script>x</script>', '<b>')
    expect(html).not.toContain('<script>')
    expect(html).not.toContain('<b>')
  })
})

describe('the gate', () => {
  it('refuses a request with no cookie and lets a logged-in one pass', async () => {
    const s = await site()
    expect((await s.req('GET', GATE_PATH)).status).toBe(401)
    const r = await s.login()
    expect(r.status).toBe(303)
    const ok = await s.req('GET', GATE_PATH, {cookie: `other=1; ${s.cookieOf(r.setCookie)}`})
    expect(ok.status).toBe(204)
    expect(ok.setCookie).toBe('')            // a fresh cookie is not sent again
  })

  it('the cookie is HttpOnly, Secure, SameSite=Lax, host-only and lasts the session time', async () => {
    const s = await site()
    const c = (await s.login()).setCookie
    expect(c.startsWith(`${COOKIE}=v1.`)).toBe(true)
    const attrs = c.split('; ').slice(1)
    expect(attrs).toContain('HttpOnly')
    expect(attrs).toContain('Secure')
    expect(attrs).toContain('SameSite=Lax')
    expect(attrs).toContain('Path=/')
    expect(attrs).toContain(`Max-Age=${SESSION}`)
    expect(c).not.toMatch(/domain=/i)         // no Domain: only this host gets the cookie
    expect(COOKIE.startsWith('__Host-')).toBe(true)
  })

  it('sends a new, later cookie when the old one is past the refresh age', async () => {
    const s = await site()
    const first = s.cookieOf((await s.login()).setCookie)
    s.clock.ms += (REFRESH - 1) * 1000
    expect((await s.req('GET', GATE_PATH, {cookie: first})).setCookie).toBe('')
    s.clock.ms += 1000
    const r = await s.req('GET', GATE_PATH, {cookie: first})
    expect(r.status).toBe(204)
    expect(r.setCookie).toContain(`Max-Age=${SESSION}`)
    const second = s.cookieOf(r.setCookie)
    expect(second).not.toBe(first)
    // The first cookie ends at its own time. The second one still works after that.
    s.clock.ms += (SESSION - REFRESH) * 1000
    expect((await s.req('GET', GATE_PATH, {cookie: first})).status).toBe(401)
    expect((await s.req('GET', GATE_PATH, {cookie: second})).status).toBe(204)
    // The browser can hold both for a moment: the good one wins.
    expect((await s.req('GET', GATE_PATH, {cookie: `${first}; ${second}`})).status).toBe(204)
  })

  it('refuses an expired cookie and a changed cookie', async () => {
    const s = await site()
    const c = s.cookieOf((await s.login()).setCookie)
    const parts = c.split('.')
    parts[2] = String(Number(parts[2]) + 999999)
    expect((await s.req('GET', GATE_PATH, {cookie: parts.join('.')})).status).toBe(401)
    expect((await s.req('GET', GATE_PATH, {cookie: `${COOKIE}=`})).status).toBe(401)
    s.clock.ms += SESSION * 1000
    const r = await s.req('GET', GATE_PATH, {cookie: c})
    expect(r.status).toBe(401)
    expect(r.setCookie).toBe('')
  })

  it('a new PIN ends the old sessions', async () => {
    const s = await site()
    const c = s.cookieOf((await s.login()).setCookie)
    fs.writeFileSync(s.pinFile, `${pinLine('9999')}\n`)
    expect((await s.req('GET', GATE_PATH, {cookie: c})).status).toBe(401)
    expect((await s.login(PIN)).status).toBe(401)
    expect((await s.login('9999')).status).toBe(303)
  })

  it('a new secret ends the old sessions', async () => {
    const s = await site()
    const c = s.cookieOf((await s.login()).setCookie)
    fs.rmSync(s.secretFile)
    expect((await s.req('GET', GATE_PATH, {cookie: c})).status).toBe(401)
  })

  // Codex P2 on PR #559: the PIN or the secret changes right after the gate checked the old
  // cookie. The refreshed cookie must not be good under the new PIN or the new secret.
  for (const what of ['PIN', 'secret'] as const) {
    it(`a ${what} that changes during a refresh still ends the session`, async () => {
      const s = await site()
      const old = s.cookieOf((await s.login()).setCookie)
      s.clock.ms += REFRESH * 1000
      const file = what === 'PIN' ? s.pinFile : s.secretFile
      const read = fs.readFileSync
      let changed = false
      fs.readFileSync = ((f: fs.PathOrFileDescriptor, ...rest: any[]) => {
        const out = (read as any)(f, ...rest)
        if (f === file && !changed) {          // right after the first read of the gate
          changed = true
          fs.writeFileSync(file, what === 'PIN' ? `${pinLine('9999')}\n` : 'a-new-secret-of-the-admin\n')
        }
        return out
      }) as typeof fs.readFileSync
      let r
      try {
        r = await s.req('GET', GATE_PATH, {cookie: old})
      } finally {
        fs.readFileSync = read
      }
      expect(changed).toBe(true)
      expect(r.status).toBe(204)               // the old cookie was good when it was checked
      expect((await s.req('GET', GATE_PATH, {cookie: old})).status).toBe(401)
      if (r.setCookie) expect((await s.req('GET', GATE_PATH, {cookie: s.cookieOf(r.setCookie)})).status).toBe(401)
    })
  }

  it('a cookie of another server (another secret) is refused', async () => {
    const a = await site()
    const b = await site()
    const c = a.cookieOf((await a.login()).setCookie)
    expect((await b.req('GET', GATE_PATH, {cookie: c})).status).toBe(401)
  })

  it('with no PIN file the gate refuses everything and the login says so', async () => {
    const s = await site({}, {pin: null})
    expect((await s.req('GET', GATE_PATH)).status).toBe(401)
    expect((await s.req('GET', LOGIN_PATH)).status).toBe(503)
    const r = await s.login(PIN)
    expect(r.status).toBe(503)
    expect(r.setCookie).toBe('')
  })

  it('takes only GET and HEAD', async () => {
    const s = await site()
    expect((await s.req('POST', GATE_PATH, {body: ''})).status).toBe(405)
    expect((await s.req('HEAD', GATE_PATH)).status).toBe(401)
  })

  it('leaves every other path to the server', async () => {
    const s = await site()
    expect((await s.req('GET', '/status/api/health')).status).toBe(418)
    expect((await s.req('GET', '/login')).status).toBe(418)       // the OAuth login is not ours
    expect((await s.req('POST', '/token', {body: ''})).status).toBe(418)
  })
})

describe('the login', () => {
  it('shows the page with the goal, and goes to the goal after the PIN', async () => {
    const s = await site()
    const page = await s.req('GET', `${LOGIN_PATH}?goal=${encodeURIComponent('/?view=boards')}`)
    expect(page.status).toBe(200)
    expect(page.headers['cache-control']).toBe('no-store')
    expect(page.body).toContain('name="pin"')
    expect(page.body).toContain('value="/?view=boards"')
    const r = await s.login(PIN, {goal: '/?view=boards'})
    expect(r.status).toBe(303)
    expect(r.headers.location).toBe('/?view=boards')
    // With the cookie the login page is not shown again.
    const again = await s.req('GET', `${LOGIN_PATH}?goal=%2Fx`, {cookie: s.cookieOf(r.setCookie)})
    expect(again.status).toBe(303)
    expect(again.headers.location).toBe('/x')
  })

  it('never redirects to another site', async () => {
    const s = await site()
    expect((await s.login(PIN, {goal: '//evil.example/x'})).headers.location).toBe('/')
    expect((await s.login(PIN, {goal: 'https://evil.example/'})).headers.location).toBe('/')
  })

  it('a wrong PIN gives no cookie', async () => {
    const s = await site()
    const r = await s.login('0000')
    expect(r.status).toBe(401)
    expect(r.setCookie).toBe('')
    expect(r.body).toContain('Wrong PIN')
    expect((await s.login('')).status).toBe(401)
  })

  it('refuses a POST from a page of another site', async () => {
    const s = await site()
    const bad = await s.login(PIN, {headers: {Origin: 'https://evil.example', Host: 'swarm.example'}})
    expect(bad.status).toBe(403)
    expect(bad.setCookie).toBe('')
    const good = await s.login(PIN, {headers: {Origin: 'https://swarm.example', Host: 'swarm.example'}})
    expect(good.status).toBe(303)
  })

  it('the login page makes a browser send the real Origin with its POST (#596)', async () => {
    const s = await site()
    const pageUrl = `${LOGIN_PATH}?goal=%2Fx`
    const got = await s.req('GET', pageUrl, {headers: {Host: HOST}})
    expect(got.status).toBe(200)
    expect(got.headers['referrer-policy']).toBe(REFERRER_POLICY)
    const headers = browserPost(got.headers['referrer-policy'] as string, pageUrl)
    expect(headers.Origin).toBe(ORIGIN)
    const r = await s.login(PIN, {goal: '/x', headers})
    expect(r.status).toBe(303)
    expect(r.headers.location).toBe('/x')
    expect(r.setCookie).toContain(`${COOKIE}=`)
  })

  it('each login page (wrong PIN, lockout, not set up) keeps the policy', async () => {
    const s = await site()
    for (const r of [await s.login('0000'), await s.req('HEAD', LOGIN_PATH), await s.req('GET', GATE_PATH)]) {
      expect(r.headers['referrer-policy']).toBe(REFERRER_POLICY)
    }
    const off = await site({}, {pin: null})
    expect((await off.req('GET', LOGIN_PATH)).headers['referrer-policy']).toBe(REFERRER_POLICY)
  })

  it('still refuses "Origin: null", which a no-referrer page would send', async () => {
    const s = await site()
    const r = await s.login(PIN, {headers: browserPost('no-referrer', LOGIN_PATH)})
    expect(r.status).toBe(403)
    expect(r.setCookie).toBe('')
  })

  it('refuses a body that is too large', async () => {
    const s = await site()
    const r = await s.req('POST', LOGIN_PATH, {body: `pin=${'1'.repeat(5000)}`})
    expect(r.status).toBe(413)
    expect(r.setCookie).toBe('')
  })

  it('stops after too many wrong PINs, and opens again after the window', async () => {
    const s = await site()
    for (let i = 0; i < MAX_FAILS; i += 1) expect((await s.login('0000')).status).toBe(401)
    const locked = await s.login(PIN)                     // even the right PIN waits now
    expect(locked.status).toBe(429)
    expect(locked.setCookie).toBe('')
    expect(Number(locked.headers['retry-after'])).toBeGreaterThan(0)
    expect(Number(locked.headers['retry-after'])).toBeLessThanOrEqual(WINDOW)
    s.clock.ms += WINDOW * 1000 + 1
    expect((await s.login(PIN)).status).toBe(303)
  })

  it('counts each address by itself, and all addresses up to the total', async () => {
    const total = MAX_FAILS + 1
    const s = await site({maxFailsTotal: total})
    const from = (ip: string) => ({headers: {'X-Real-IP': ip}})
    for (let i = 0; i < MAX_FAILS; i += 1) expect((await s.login('0000', from('10.0.0.1'))).status).toBe(401)
    expect((await s.login(PIN, from('10.0.0.1'))).status).toBe(429)
    expect((await s.login(PIN, from('10.0.0.2'))).status).toBe(303)     // a good login is not counted
    expect((await s.login('0000', from('10.0.0.2'))).status).toBe(401)  // wrong PIN number `total`
    expect((await s.login(PIN, from('10.0.0.3'))).status).toBe(429)     // the total is reached
  })

  it('wrong PINs that arrive at the same time do not pass the limit', async () => {
    const s = await site()
    const all = await Promise.all(Array.from({length: MAX_FAILS + 4}, () => s.login('0000')))
    expect(all.filter((r) => r.status === 401).length).toBe(MAX_FAILS)
    expect(all.filter((r) => r.status === 429).length).toBe(4)
  })

  it('a good login does not use up the tries', async () => {
    const s = await site()
    for (let i = 0; i < MAX_FAILS * 2; i += 1) expect((await s.login(PIN)).status).toBe(303)
  })
})

describe('the logout', () => {
  it('deletes the cookie and goes to the login page', async () => {
    const s = await site()
    const r = await s.req('POST', LOGOUT_PATH, {body: ''})
    expect(r.status).toBe(303)
    expect(r.headers.location).toBe(LOGIN_PATH)
    expect(r.setCookie).toContain(`${COOKIE}=;`)
    expect(r.setCookie).toContain('Max-Age=0')
    expect(r.setCookie).toContain('Secure')
  })

  it('takes only a POST of this site', async () => {
    const s = await site()
    expect((await s.req('GET', LOGOUT_PATH)).status).toBe(405)
    const r = await s.req('POST', LOGOUT_PATH, {body: '', headers: {Origin: 'https://evil.example', Host: 'swarm.example'}})
    expect(r.status).toBe(403)
    expect(r.setCookie).toBe('')
  })

  // The status page sends no Referrer-Policy, so the browser uses its default (#596).
  it('takes the POST that a browser sends from the status page, and refuses "Origin: null"', async () => {
    const s = await site()
    const ok = await s.req('POST', LOGOUT_PATH, {body: '', headers: browserPost(undefined, '/')})
    expect(ok.status).toBe(303)
    expect(ok.setCookie).toContain('Max-Age=0')
    const bad = await s.req('POST', LOGOUT_PATH, {body: '', headers: browserPost('no-referrer', '/')})
    expect(bad.status).toBe(403)
    expect(bad.setCookie).toBe('')
  })
})
