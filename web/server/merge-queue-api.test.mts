// @vitest-environment node
// tangentswarm #781: the write checks of the Merge Queue modal (merge-queue-api.mts).
import {describe, expect, it} from 'vitest'
import {answerStatus, MQ_CANCEL, MQ_MAX_ORDER, MQ_ORDER, refuseWrite, writeArgs} from './merge-queue-api.mts'

const H = 'a'.repeat(40)
const ok = {method: 'POST', headers: {origin: 'https://swarm.example', host: 'swarm.example', 'content-type': 'application/json'}}

describe('refuseWrite', () => {
  it('lets a same-origin JSON POST with a login through', () => {
    expect(refuseWrite(ok, true)).toBeNull()
  })
  it('needs the login cookie', () => {
    expect(refuseWrite(ok, false)).toEqual({status: 401, error: 'sign in first'})
  })
  it('refuses another origin, no origin and an opaque origin', () => {
    for (const origin of ['https://evil.example', undefined, 'null']) {
      expect(refuseWrite({...ok, headers: {...ok.headers, origin}}, true)!.status).toBe(403)
    }
  })
  it('needs JSON', () => {
    expect(refuseWrite({...ok, headers: {...ok.headers, 'content-type': 'text/plain'}}, true)!.status).toBe(415)
  })
  it('POST only', () => {
    expect(refuseWrite({...ok, method: 'GET'}, true)!.status).toBe(405)
  })
})

describe('writeArgs', () => {
  it('an order', () => {
    expect(writeArgs(MQ_ORDER, JSON.stringify({repo: 'tangentcode/platform', order: [7, 5]}), 'site'))
      .toEqual(['order', 'tangentcode/platform', '7,5', 'site'])
  })
  it('a cancel', () => {
    expect(writeArgs(MQ_CANCEL, JSON.stringify({repo: 'tangentcode/platform', pr: 4, head: H}), 'site'))
      .toEqual(['cancel', 'tangentcode/platform', '4', H, 'site'])
  })
  it.each([
    ['not json', '{'],
    ['an array', '[]'],
    ['no repo', JSON.stringify({order: [1]})],
    ['a dot repo', JSON.stringify({repo: '../x', order: [1]})],
    ['a flag in the repo', JSON.stringify({repo: '--x/y', order: [1]})],
    ['a string number', JSON.stringify({repo: 'a/b', order: ['1']})],
    ['zero', JSON.stringify({repo: 'a/b', order: [0]})],
    ['a fraction', JSON.stringify({repo: 'a/b', order: [1.5]})],
    ['a PR twice', JSON.stringify({repo: 'a/b', order: [1, 1]})],
    ['too long', JSON.stringify({repo: 'a/b', order: Array.from({length: MQ_MAX_ORDER + 1}, (_, i) => i + 1)})],
  ])('refuses an order with %s', (_name, body) => {
    expect((writeArgs(MQ_ORDER, body, 'site') as any).status).toBe(400)
  })
  it.each([
    ['no pr', {repo: 'a/b', head: H}],
    ['a bad head', {repo: 'a/b', pr: 4, head: 'main'}],
    ['an option as head', {repo: 'a/b', pr: 4, head: '--x'}],
  ])('refuses a cancel with %s', (_name, body) => {
    expect((writeArgs(MQ_CANCEL, JSON.stringify(body), 'site') as any).status).toBe(400)
  })
  it('a strange caller name becomes "site"', () => {
    expect(writeArgs(MQ_ORDER, JSON.stringify({repo: 'a/b', order: [1]}), 'x y')).toEqual(['order', 'a/b', '1', 'site'])
  })
})

describe('answerStatus', () => {
  it('ok is 200; a refusal keeps its status; anything else is 502', () => {
    expect(answerStatus('{"ok": true}')).toBe(200)
    expect(answerStatus('{"ok": false, "status": 409}')).toBe(409)
    expect(answerStatus('{"ok": false}')).toBe(502)
    expect(answerStatus('{"ok": false, "status": 200}')).toBe(502)
    expect(answerStatus('nope')).toBe(502)
  })
})
