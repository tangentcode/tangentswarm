// @vitest-environment node
// tangentswarm #528: the "version" push topic reads the served sha from <web root>/version.json.
import {afterEach, describe, expect, it} from 'vitest'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {NO_VERSION, readVersion} from './version.mts'

const A = 'a'.repeat(40)
const B = 'b'.repeat(40)
const dirs: string[] = []

function release(sha: unknown): string {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'web-version-'))
  dirs.push(d)
  fs.writeFileSync(path.join(d, 'version.json'), JSON.stringify({sha, tree: 't', built_at: 'now'}))
  return d
}

afterEach(() => { for (const d of dirs.splice(0)) fs.rmSync(d, {recursive: true, force: true}) })

describe('readVersion', () => {
  it('gives the sha of version.json', async () => {
    expect(JSON.parse(await readVersion(release(A)))).toEqual({ok: true, sha: A})
  })

  it('reads the file again on each call: a new release behind the root symlink shows at once', async () => {
    const top = fs.mkdtempSync(path.join(os.tmpdir(), 'web-root-'))
    dirs.push(top)
    const root = path.join(top, 'dist-root')
    fs.symlinkSync(release(A), root)
    expect(JSON.parse(await readVersion(root)).sha).toBe(A)
    fs.symlinkSync(release(B), `${root}.swap`)
    fs.renameSync(`${root}.swap`, root)   // the swap of the deploy
    expect(JSON.parse(await readVersion(root)).sha).toBe(B)
  })

  it('gives no sha when there is no root, no file, or no valid sha in it', async () => {
    const empty = fs.mkdtempSync(path.join(os.tmpdir(), 'web-version-'))
    dirs.push(empty)
    expect(await readVersion('')).toBe(NO_VERSION)
    expect(await readVersion(empty)).toBe(NO_VERSION)
    expect(await readVersion(release('<script>'))).toBe(NO_VERSION)
    expect(await readVersion(release(7))).toBe(NO_VERSION)
    expect(await readVersion('/x', async () => 'not json')).toBe(NO_VERSION)
    expect(JSON.parse(NO_VERSION)).toEqual({ok: false, sha: ''})
  })
})
