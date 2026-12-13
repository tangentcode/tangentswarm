// @vitest-environment node
// Tests of the lazy child feed (feed.mts) of the events panel (#508): it starts on the first
// read, gives the newest line, stops when no page reads it, and restarts slowly after a crash.
import {afterEach, describe, expect, it, vi} from 'vitest'
import {EventEmitter} from 'node:events'
import {PassThrough} from 'node:stream'
import {createFeed} from './feed.mts'

class FakeChild extends EventEmitter {
  stdout = new PassThrough()
  stderr = new PassThrough()
  exitCode: number | null = null
  signalCode: string | null = null
  killed: string[] = []
  kill(sig: string) { this.killed.push(sig); this.signalCode = sig; this.emit('close', null); return true }
  say(obj: unknown) { this.stdout.write(JSON.stringify(obj) + '\n') }
}

function fakeSpawn() {
  const children: FakeChild[] = []
  const spawn = vi.fn(() => { const c = new FakeChild(); children.push(c); return c as any })
  return {spawn, children}
}

const tick = () => new Promise((r) => setTimeout(r, 0))
afterEach(() => { vi.useRealTimers() })

describe('createFeed', () => {
  it('starts on the first read, waits for the first line, then gives the newest line', async () => {
    const {spawn, children} = fakeSpawn()
    const feed = createFeed({command: 'py', args: ['f.py', 'events'], spawn, log: () => {}})
    expect(spawn).not.toHaveBeenCalled()
    const first = feed.read()
    expect(spawn).toHaveBeenCalledTimes(1)
    children[0].stdout.write('{"ok":true,"n":')   // a line in two chunks
    await tick()
    children[0].stdout.write('1}\n')
    expect(JSON.parse(await first).n).toBe(1)
    children[0].say({ok: true, n: 2})
    children[0].say({ok: true, n: 3})
    await tick()
    expect(JSON.parse(await feed.read()).n).toBe(3)
    expect(spawn).toHaveBeenCalledTimes(1)   // one child for many reads
    feed.stop()
  })

  it('stops the child when no read came for idleMs', async () => {
    vi.useFakeTimers()
    let now = 0
    const {spawn, children} = fakeSpawn()
    const feed = createFeed({command: 'py', args: ['f.py', 'agents'], spawn, idleMs: 30000, now: () => now, log: () => {}})
    feed.read()
    children[0].say({ok: true})
    now = 20000; vi.advanceTimersByTime(20000)
    expect(feed.running).toBe(true)
    now = 31000; vi.advanceTimersByTime(11000)
    expect(feed.running).toBe(false)
    expect(children[0].killed).toEqual(['SIGTERM'])
    now = 40000
    feed.read()                                  // a page reads again: a new child
    expect(spawn).toHaveBeenCalledTimes(2)
    feed.stop()
  })

  it('answers an error after a crash, and starts again only after restartMs', async () => {
    let now = 1000
    const {spawn, children} = fakeSpawn()
    const feed = createFeed({command: 'py', args: ['f.py', 'events'], spawn, restartMs: 5000, now: () => now, log: () => {}})
    const first = feed.read()
    children[0].stderr.write('Traceback\nsqlite3.DatabaseError: bad\n')
    await tick()
    children[0].exitCode = 1
    children[0].emit('close', 1)
    const body = JSON.parse(await first)
    expect(body.ok).toBe(false)
    expect(body.error).toContain('exit 1')
    expect(body.error).toContain('sqlite3.DatabaseError')
    now = 3000
    expect(JSON.parse(await feed.read()).ok).toBe(false)   // too soon: no new child
    expect(spawn).toHaveBeenCalledTimes(1)
    now = 7000
    const again = feed.read()
    expect(spawn).toHaveBeenCalledTimes(2)
    children[1].say({ok: true, n: 1})
    expect(JSON.parse(await again).ok).toBe(true)
    feed.stop()
  })

  it('a late line of a stopped child is never given out', async () => {
    let now = 0
    const {spawn, children} = fakeSpawn()
    const feed = createFeed({command: 'py', args: ['f.py', 'events'], spawn, restartMs: 0, now: () => now, log: () => {}})
    feed.read()
    children[0].say({ok: true, n: 'old'})
    await tick()
    feed.stop()
    children[0].say({ok: true, n: 'late'})        // the old child still flushes a line
    now = 10
    const next = feed.read()
    children[1].say({ok: true, n: 'new'})
    expect(JSON.parse(await next).n).toBe('new')
    feed.stop()
  })

  it('gives an error when the first line does not come in time', async () => {
    vi.useFakeTimers()
    const {spawn} = fakeSpawn()
    const feed = createFeed({command: 'py', args: ['f.py', 'events'], spawn, firstWaitMs: 1000, log: () => {}})
    const r = feed.read()
    vi.advanceTimersByTime(1001)
    expect(JSON.parse(await r).error).toContain('no data yet')
    feed.stop()
  })
})
