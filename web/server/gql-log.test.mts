// @vitest-environment node
// tangentswarm #903: the board queries of the web server are in the swarm gql.log.
import {mkdtempSync, readFileSync, rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import path from 'node:path'
import {describe, expect, it} from 'vitest'
import {gqlLine, logGql, usedUp} from './gql-log.mts'

const AT = Date.UTC(2026, 11, 28, 20, 30, 0, 123)
const RL = {cost: 3, remaining: 3719, resetAt: '2026-12-28T20:35:00Z'}
const headers = (h: Record<string, string>) => ({get: (k: string) => h[k] ?? null})

describe('gql-log', () => {
  it('writes the nine fields of gqlmeter.py, with the gh login as the credential', () => {
    expect(gqlLine('boards', RL, AT, 7)).toBe('2026-12-28T20:30:00Z\tswarm-web\tboards\t3\t3719\t2026-12-28T20:35:00Z\t7\t\tuser\n')
  })

  it('names the used-up counter from the headers of a rate-limit answer', () => {
    const reset = String(Date.UTC(2026, 11, 28, 20, 15) / 1000)
    expect(usedUp(headers({'x-ratelimit-remaining': '0', 'x-ratelimit-reset': reset, 'x-ratelimit-resource': 'graphql'})))
      .toEqual({cost: 0, remaining: 0, resetAt: '2026-12-28T20:15:00Z'})
    expect(usedUp(headers({'x-ratelimit-remaining': '12', 'x-ratelimit-reset': reset}))).toBeNull()
    expect(usedUp(headers({'x-ratelimit-remaining': '0', 'x-ratelimit-reset': reset, 'x-ratelimit-resource': 'core'}))).toBeNull()
    expect(usedUp(headers({}))).toBeNull()
  })

  it('appends, and never throws', () => {
    const dir = mkdtempSync(path.join(tmpdir(), 'gql-log-'))
    try {
      const file = path.join(dir, 'state', 'gql.log')
      logGql(file, 'boards', RL)
      logGql(file, 'items', RL)
      logGql(file, 'items', null)
      expect(readFileSync(file, 'utf8').trim().split('\n').map((l) => l.split('\t')[2])).toEqual(['boards', 'items'])
      expect(() => logGql(path.join(file, 'x'), 'boards', RL)).not.toThrow()
    } finally {
      rmSync(dir, {recursive: true, force: true})
    }
  })
})
