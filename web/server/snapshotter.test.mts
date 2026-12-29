// @vitest-environment node
// Tests of the long-running snapshot reader (snapshotter.mts, #966): one child for many reads, no
// request with no read, a stop when idle, and a new child after a crash or a timeout.
import {afterEach, describe, expect, it, vi} from 'vitest'
import {EventEmitter} from 'node:events'
import {PassThrough} from 'node:stream'
import {createSnapshotter} from './snapshotter.mts'

class FakeChild extends EventEmitter {
  stdin = new PassThrough()
  stdout = new PassThrough()
  stderr = new PassThrough()
  exitCode: number | null = null
  signalCode: string | null = null
  requests = 0
  constructor() { super(); this.stdin.on('data', (d) => { this.requests += String(d).split('\n').length - 1 }) }
  kill(sig: string) { this.signalCode = sig; this.emit('close', null); return true }
  say(obj: unknown) { this.stdout.write(JSON.stringify(obj) + '\n') }
}

function setup(opts = {}) {
  const children: FakeChild[] = []
  const spawn = vi.fn(() => { const c = new FakeChild(); children.push(c); return c as any })
  return {spawn, children, snap: createSnapshotter({command: 'py', args: ['d.py', '--serve'], spawn, ...opts})}
}

const tick = () => new Promise((r) => setImmediate(r))
afterEach(() => { vi.useRealTimers() })

describe('createSnapshotter', () => {
  it('uses one child for many reads, with one request for each', async () => {
    const {spawn, children, snap} = setup()
    expect(spawn).not.toHaveBeenCalled()
    for (let n = 1; n <= 3; n += 1) {
      const r = snap.read()
      await tick()
      expect(children[0].requests).toBe(n)
      children[0].say({ok: true, n})
      expect(await r).toEqual({status: 200, body: JSON.stringify({ok: true, n})})
    }
    expect(spawn).toHaveBeenCalledTimes(1)
    await tick()
    expect(children[0].requests).toBe(3)      // no read: no request
    snap.stop()
  })

  it('shares one request between reads at the same time, and joins a line in chunks', async () => {
    const {children, snap} = setup()
    const both = Promise.all([snap.read(), snap.read()])
    children[0].stdout.write('{"ok": true, "generated_at": ')
    await tick()
    children[0].stdout.write('5}\n')
    const [a, b] = await both
    expect(a).toBe(b)
    expect(a.body).toBe('{"ok":true,"generated_at":5}')   // compact: ws.mts stableKey reads it
    expect(children[0].requests).toBe(1)
    snap.stop()
  })

  it('gives 503 for an answer that is not ok, and keeps the child', async () => {
    const {spawn, children, snap} = setup()
    const r = snap.read()
    children[0].say({ok: false, error: 'no session'})
    expect((await r).status).toBe(503)
    snap.read()
    expect(spawn).toHaveBeenCalledTimes(1)
    snap.stop()
  })

  it('stops the child when no read came for idleMs, and a later read starts a new one', async () => {
    vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']})
    const {spawn, children, snap} = setup({idleMs: 1000})
    for (let i = 0; i < 2; i += 1) {          // a read starts the idle time again
      const r = snap.read()
      children[0].say({ok: true})
      await r
      vi.advanceTimersByTime(900)
      expect(snap.running).toBe(true)
    }
    vi.advanceTimersByTime(200)
    expect(snap.running).toBe(false)
    expect(children[0].signalCode).toBe('SIGTERM')
    snap.read()
    expect(spawn).toHaveBeenCalledTimes(2)
    snap.stop()
  })

  it('answers an error when the child ends, and the next read starts a new child', async () => {
    const {children, snap} = setup()
    const r = snap.read()
    children[0].stderr.write('Traceback\nImportError: bad\n')
    await tick()
    children[0].exitCode = 1
    children[0].emit('close', 1)
    const a = await r
    expect(a.status).toBe(500)
    expect(JSON.parse(a.body)).toMatchObject({ok: false, error: 'dump failed (exit 1)'})
    expect(JSON.parse(a.body).detail).toContain('ImportError')
    const next = snap.read()
    children[1].say({ok: true})
    expect((await next).status).toBe(200)
    snap.stop()
  })

  it('kills a child that does not answer, and never gives out its late answer', async () => {
    vi.useFakeTimers({toFake: ['setTimeout', 'clearTimeout']})
    const {children, snap} = setup({timeoutMs: 1000})
    const r = snap.read()
    vi.advanceTimersByTime(1001)
    expect((await r).status).toBe(500)
    expect(children[0].signalCode).toBe('SIGKILL')
    const next = snap.read()
    children[0].say({ok: true, n: 'late'})
    await tick()
    children[1].say({ok: true, n: 'new'})
    expect(JSON.parse((await next).body).n).toBe('new')
    snap.stop()
  })

  it('replaces a child that prints no JSON', async () => {
    const {spawn, children, snap} = setup()
    const r = snap.read()
    children[0].stdout.write('hello\n')
    expect((await r).status).toBe(500)
    expect(snap.running).toBe(false)
    snap.read()
    expect(spawn).toHaveBeenCalledTimes(2)
    snap.stop()
  })

  it('a spawn that throws gives an error each time and does not block later reads', async () => {
    const spawn = vi.fn(() => { throw new Error('EAGAIN') })
    const snap = createSnapshotter({command: 'py', args: [], spawn: spawn as any})
    for (let n = 1; n <= 2; n += 1) {
      expect(JSON.parse((await snap.read()).body).error).toContain('EAGAIN')
      expect(spawn).toHaveBeenCalledTimes(n)
    }
  })
})
