// @vitest-environment node
// tangentswarm #854: the past hour of the host load, for the sparkline of the header.
import {afterEach, describe, expect, it, vi} from 'vitest'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {createLoadHistory, LOAD_EVERY_S, LOAD_KEEP_S, uptimeBody} from './load-history.mts'

const T0 = 1_800_000_000
const dirs: string[] = []
const tmpFile = () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), 'load-history-'))
  dirs.push(d)
  return path.join(d, 'web', 'load-history.json')   // the directory does not exist yet
}
afterEach(() => {
  vi.useRealTimers()
  for (const d of dirs.splice(0)) fs.rmSync(d, {recursive: true, force: true})
})

function world(file = '') {
  const w = {t: T0, load: 1, logs: [] as string[]}
  const make = () => createLoadHistory({file, now: () => w.t, read: () => w.load, log: (m) => w.logs.push(m)})
  return {w, make}
}

describe('createLoadHistory', () => {
  it('keeps one hour of samples and drops the older ones', () => {
    const {w, make} = world()
    const h = make()
    const n = LOAD_KEEP_S / LOAD_EVERY_S
    for (let i = 0; i < n + 30; i += 1) { w.t = T0 + i * LOAD_EVERY_S; w.load = i; h.sample() }
    const got = h.history()
    expect(got).toHaveLength(n)
    expect(got[got.length - 1]).toEqual([w.t, n + 29])
    expect(got[0][0]).toBeGreaterThan(w.t - LOAD_KEEP_S)
  })

  it('drops old samples on a read too, when no new sample came', () => {
    const {w, make} = world()
    const h = make()
    h.sample()
    w.t += LOAD_KEEP_S + 1
    expect(h.history()).toEqual([])
  })

  it('shows a sample at once, also late in a second', () => {
    const {w, make} = world()
    w.t = T0 + 0.7
    const h = make()
    h.sample()
    expect(h.history()).toEqual([[T0, 1]])
  })

  it('samples on its own timer from the start, and stops', () => {
    vi.useFakeTimers()
    const {w, make} = world()
    const h = make()
    h.start()
    h.start()   // a second start adds no second timer
    expect(h.history()).toEqual([[T0, 1]])
    w.t += LOAD_EVERY_S; w.load = 2.345
    vi.advanceTimersByTime(LOAD_EVERY_S * 1000)
    expect(h.history()).toEqual([[T0, 1], [T0 + LOAD_EVERY_S, 2.35]])
    h.stop()
    w.t += LOAD_EVERY_S
    vi.advanceTimersByTime(LOAD_EVERY_S * 5000)
    expect(h.history()).toHaveLength(2)
  })

  it('keeps the hour over a restart, and a quick restart adds no extra sample', () => {
    const {w, make} = world(tmpFile())
    const a = make(); a.start(); a.stop()
    w.t += 5; w.load = 9
    const b = make(); b.start(); b.stop()
    expect(b.history()).toEqual([[T0, 1]])
    w.t += LOAD_EVERY_S
    const c = make(); c.start(); c.stop()
    expect(c.history()).toEqual([[T0, 1], [w.t, 9]])
    w.t += LOAD_KEEP_S * 2   // a long stop: the old samples are gone
    const d = make(); d.start(); d.stop()
    expect(d.history()).toEqual([[w.t, 9]])
  })

  it('starts empty from a bad file, and keeps only the valid samples', () => {
    const file = tmpFile()
    fs.mkdirSync(path.dirname(file))
    for (const [text, want] of [
      ['not json', []], ['{"a": 1}', []],
      [JSON.stringify([[T0 - 60, 2], [T0 - 120, 3], ['x', 1], [T0 - 30], null, [T0 - 90, -1], [T0 + 500, 4]]), [[T0 - 120, 3], [T0 - 60, 2]]],
    ] as [string, number[][]][]) {
      fs.writeFileSync(file, text)
      const {make} = world(file)
      const h = make(); h.start(); h.stop()
      expect(h.history()).toEqual([...want, [T0, 1]])
    }
  })

  it('goes on after the clock went back: a future sample is dropped', () => {
    const {w, make} = world()
    const h = make()
    h.sample()
    w.t = T0 - 1000; w.load = 5
    h.sample()
    expect(h.history()).toEqual([[T0 - 1000, 5]])
  })

  it('keeps the samples in memory when the write fails, logs it once, and writes again later', () => {
    const file = tmpFile()
    const dir = path.dirname(file)
    fs.writeFileSync(dir, 'a file where the directory must be')
    const {w, make} = world(file)
    const h = make()
    h.sample()
    w.t += LOAD_EVERY_S; h.sample()
    expect(h.history()).toHaveLength(2)
    expect(w.logs).toHaveLength(1)
    fs.rmSync(dir)
    w.t += LOAD_EVERY_S; h.sample()
    expect(JSON.parse(fs.readFileSync(file, 'utf8'))).toHaveLength(3)
    expect(fs.readdirSync(dir)).toEqual([path.basename(file)])   // no temp file is left
  })
})

describe('uptimeBody', () => {
  const base = {now: T0, displayTimezone: 'UTC', load: [1.234, 2, 3], uptimeS: 9.6, cpus: 4, history: [[T0 - 60, 1]] as [number, number][],
    host: {ram: null, disk: null}, hostHistory: []}

  it('has the samples, and the hold limit from the load per CPU', () => {
    expect(JSON.parse(uptimeBody({...base, loadPerCpu: 2.5}))).toEqual({
      ok: true, now: T0, display_timezone: 'UTC', load: [1.23, 2, 3], load_hold: 10, load_history: [[T0 - 60, 1]], uptime_s: 10, cpus: 4,
      host: {ram: null, disk: null}, host_history: []})
  })

  it('gives no limit when it is not known', () => {
    expect(JSON.parse(uptimeBody({...base, loadPerCpu: 0})).load_hold).toBeNull()
  })

  it('is what the server sends, with the sampler running from the start', () => {
    const src = fs.readFileSync(new URL('./server.mts', import.meta.url), 'utf8')
    expect(src).toContain('createLoadHistory({ file: CONFIG.loadHistory })')
    expect(src).toContain('loadHistory.start()')
    expect(src).toContain('history: loadHistory.history()')
  })
})
