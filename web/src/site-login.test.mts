// tangentswarm #554: a 401 of the page's API opens the login page.
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest'
import {LOGIN_PATH, apiFetch, loginUrl, resetLeaving} from './site-login.ts'

beforeEach(() => resetLeaving())
afterEach(() => vi.unstubAllGlobals())

describe('apiFetch', () => {
  it('passes the call to fetch and gives the answer back', async () => {
    const res = {status: 200, ok: true}
    const fetchMock = vi.fn(async () => res)
    vi.stubGlobal('fetch', fetchMock)
    const go = vi.fn()
    expect(await apiFetch('/status/api/windows', {cache: 'no-store'}, go)).toBe(res)
    expect(fetchMock).toHaveBeenCalledWith('/status/api/windows', {cache: 'no-store'})
    expect(go).not.toHaveBeenCalled()
  })

  it('opens the login page one time on a 401, with the page address as the goal', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({status: 401, ok: false})))
    const go = vi.fn()
    const res = await apiFetch('/status/api/windows', undefined, go)
    await apiFetch('/status/api/limits', undefined, go)       // the second 401 does not navigate again
    expect(res.status).toBe(401)
    expect(go).toHaveBeenCalledTimes(1)
    expect(go).toHaveBeenCalledWith(loginUrl())
  })

  it('does not open the login page for another error', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({status: 503, ok: false})))
    const go = vi.fn()
    await apiFetch('/status/api/windows', undefined, go)
    expect(go).not.toHaveBeenCalled()
  })
})

describe('loginUrl', () => {
  it('keeps the path and the query of the page as the goal', () => {
    expect(loginUrl({pathname: '/', search: '?view=boards&x=1'})).toBe(`${LOGIN_PATH}?goal=%2F%3Fview%3Dboards%26x%3D1`)
  })
})
