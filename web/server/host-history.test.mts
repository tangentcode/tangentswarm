// @vitest-environment node
// tangentswarm #1044: the RAM and disk use now, and the samples of the past six hours.
import {afterEach, describe, expect, it} from 'vitest'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {createHostHistory, HOST_KEEP_S, hostSample, parseMeminfo, readHost} from './host-history.mts'
import type {HostNow} from './host-history.mts'
import {uptimeBody} from './load-history.mts'
import {SAMPLE_EVERY_S} from './sample-history.mts'

const T0 = 1_800_000_000
const MEMINFO = 'MemTotal:        8000 kB\nMemFree:          100 kB\nMemAvailable:    2000 kB\nSwapCached: 5 kB\nSwapTotal:       4000 kB\nSwapFree:        1000 kB\n'
const RAM = {total: 8000 * 1024, available: 2000 * 1024, swap_total: 4000 * 1024, swap_free: 1000 * 1024}
const statfs = () => ({bsize: 4096, blocks: 1000, bfree: 400, bavail: 200})
const host = (ram: number, disk: number): HostNow => ({
  ram: {total: 100, available: 100 - ram, swap_total: 0, swap_free: 0}, disk: {path: '/home', used: disk, free: 100 - disk}})
const fail = () => { throw new Error('no') }

const dirs: string[] = []
const tmpFile = () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'host-history-'))
  dirs.push(d)
  return path.join(d, 'web', 'host-history.json')
}
afterEach(() => { for (const d of dirs.splice(0)) fs.rmSync(d, {recursive: true, force: true}) })

describe('readHost', () => {
  it('reads MemAvailable, not MemFree, with the swap; and the disk as df counts it', () => {
    expect(readHost({meminfo: () => MEMINFO, statfs, home: '/home/x'}))
      .toEqual({ram: RAM, disk: {path: '/home', used: 600 * 4096, free: 200 * 4096}})
  })

  it('asks for the filesystem of the home directory', () => {
    const asked: string[] = []
    readHost({meminfo: () => MEMINFO, statfs: (d) => { asked.push(d); return statfs() }, home: '/home/x'})
    expect(asked).toEqual(['/home/x'])
  })

  it('keeps one number when the other source fails', () => {
    expect(readHost({meminfo: fail, statfs, home: '/home/x'})).toMatchObject({ram: null, disk: {path: '/home'}})
    expect(readHost({meminfo: () => MEMINFO, statfs: fail, home: '/home/x'})).toEqual({ram: RAM, disk: null})
  })

  it('knows no RAM without the two needed lines, and takes a host with no swap', () => {
    expect(parseMeminfo('MemTotal: 8000 kB\n')).toBeNull()
    expect(parseMeminfo('MemAvailable: 8000 kB\n')).toBeNull()
    expect(parseMeminfo('MemTotal: 8 kB\nMemAvailable: 2 kB\n')).toMatchObject({swap_total: 0, swap_free: 0})
  })
})

describe('hostSample', () => {
  it('has the two used shares; the disk share leaves out the blocks of root', () => {
    expect(hostSample(T0, readHost({meminfo: () => MEMINFO, statfs, home: '/home/x'}))).toEqual([T0, 75, 75])
    expect(hostSample(T0, {ram: null, disk: {path: '/home', used: 1, free: 2}})).toEqual([T0, null, 33.3])
    expect(hostSample(T0, {ram: null, disk: null})).toBeNull()
  })
})

describe('createHostHistory', () => {
  it('keeps six hours of samples, one a minute', () => {
    let t = T0
    const h = createHostHistory({now: () => t, read: () => host(40, 88)})
    const n = HOST_KEEP_S / SAMPLE_EVERY_S
    for (let i = 0; i < n + 30; i += 1) { t = T0 + i * SAMPLE_EVERY_S; h.sample() }
    const got = h.history()
    expect(HOST_KEEP_S).toBe(6 * 3600)
    expect(got).toHaveLength(n)
    expect(got[n - 1]).toEqual([t, 40, 88])
    expect(got[0][0]).toBeGreaterThan(t - HOST_KEEP_S)
  })

  it('keeps the samples over a restart, and drops the bad entries of the file', () => {
    const file = tmpFile()
    let t = T0
    const run = () => { const h = createHostHistory({file, now: () => t, read: () => host(40, 88)}); h.start(); h.stop(); return h.history() }
    expect(run()).toEqual([[T0, 40, 88]])
    t += SAMPLE_EVERY_S
    expect(run()).toEqual([[T0, 40, 88], [t, 40, 88]])
    const bad = [[t - 1], [t - 1, 'x', 1], [t - 1, 1, 101], [t - 1, 1], null, [t + 99, 1, 1]]
    fs.writeFileSync(file, JSON.stringify([...bad, [t - 90, null, 5]]))
    expect(run()).toEqual([[t - 90, null, 5], [t, 40, 88]])
  })

  it('adds no sample when nothing can be read, and goes on later', () => {
    let t = T0
    let now: HostNow = {ram: null, disk: null}
    const h = createHostHistory({now: () => t, read: () => now})
    h.sample()
    expect(h.history()).toEqual([])
    t += SAMPLE_EVERY_S; now = host(1, 2)
    h.sample()
    expect(h.history()).toEqual([[t, 1, 2]])
  })
})

describe('the uptime answer', () => {
  it('has the numbers now and the samples', () => {
    const now = host(40, 88)
    const body = JSON.parse(uptimeBody({now: T0, displayTimezone: 'UTC', load: [1], uptimeS: 1, cpus: 4, loadPerCpu: 0,
      history: [], host: now, hostHistory: [[T0 - 60, 39.5, null], [T0, 40, 88]]}))
    expect(body.host).toEqual(now)
    expect(body.host_history).toEqual([[T0 - 60, 39.5, null], [T0, 40, 88]])
  })

  it('is what the server sends, with the sampler running from the start', () => {
    const src = fs.readFileSync(new URL('./server.mts', import.meta.url), 'utf8')
    expect(src).toContain('createHostHistory({ file: CONFIG.hostHistory })')
    expect(src).toContain('hostHistory.start()')
    expect(src).toContain('host: readHost()')
    expect(src).toContain('hostHistory: hostHistory.history()')
  })
})
