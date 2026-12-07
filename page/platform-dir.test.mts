// Tests for finding the platform checkout and the import aliases built from it.
import {describe, it, expect} from 'vitest'
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join, resolve} from 'node:path'
import {MARKERS, platformDir, webAliases} from './platform-dir.mjs'

function fakePlatform(files: string[]) {
  const dir = mkdtempSync(join(tmpdir(), 'platform-'))
  for (const f of files) { mkdirSync(join(dir, f, '..'), {recursive: true}); writeFileSync(join(dir, f), '') }
  return dir}

describe('platformDir', () => {
  it('takes $PLATFORM_DIR when it has GameSketchLib and the VFS', () => {
    const dir = fakePlatform(MARKERS)
    try { expect(platformDir('/repo', {PLATFORM_DIR: dir})).toBe(dir) }
    finally { rmSync(dir, {recursive: true, force: true}) }})

  it('defaults to ../platform next to the repo', () => {
    const parent = mkdtempSync(join(tmpdir(), 'ver-'))
    try {
      const plat = join(parent, 'platform')
      for (const f of MARKERS) { mkdirSync(join(plat, f, '..'), {recursive: true}); writeFileSync(join(plat, f), '') }
      expect(platformDir(join(parent, 'tangentswarm'), {})).toBe(plat)}
    finally { rmSync(parent, {recursive: true, force: true}) }})

  it('names each missing file when the checkout is not usable', () => {
    const dir = fakePlatform([MARKERS[0]])
    try { expect(() => platformDir('/repo', {PLATFORM_DIR: dir})).toThrow(/missing web\/js\/fs\/IFs\.mts\).*PLATFORM_DIR/) }
    finally { rmSync(dir, {recursive: true, force: true}) }})})

describe('webAliases', () => {
  const map = (id: string) => {
    const a = webAliases('/repo', '/plat').find(a => a.find.test(id))
    return a ? id.replace(a.find, a.replacement) : id}

  it('keeps /js/swarm in this repo', () => expect(map('/js/swarm/swarm-api.mjs')).toBe(resolve('/repo/web/js/swarm/swarm-api.mjs')))
  it('takes /gs and /js/fs from the platform', () => {
    expect(map('/gs/main')).toBe(resolve('/plat/web/gs/main'))
    expect(map('/js/fs/WebDavFs.mjs')).toBe(resolve('/plat/web/js/fs/WebDavFs.mjs'))})
  it('leaves relative and package imports alone', () => {
    expect(map('./swarm-api.mjs')).toBe('./swarm-api.mjs')
    expect(map('@tangentstorm/b4')).toBe('@tangentstorm/b4')})})
