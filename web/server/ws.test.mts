// @vitest-environment node
// Tests of the WebSocket push hub (ws.mjs): frames, change detection, subscriptions,
// a pane switch during a read, duplicate requests, the Origin check and the idle timer.
import {afterEach, describe, expect, it} from 'vitest'
import http from 'node:http'
import crypto from 'node:crypto'
import type {AddressInfo} from 'node:net'
import {acceptKey, createPushHub, DEFAULT_EVERY, parseFrames, stableKey, SUBSCRIPTIONS, wsFrame} from './ws.mts'

function clientFrame(text: string, {op = 0x1, fin = true, mask = true} = {}): Buffer {
  const p = Buffer.from(text)
  const len = p.length
  const head = len < 126 ? Buffer.from([0, len]) : Buffer.from([0, 126, len >> 8, len & 0xff])
  head[0] = (fin ? 0x80 : 0) | op
  if (!mask) return Buffer.concat([head, p])
  head[1] |= 0x80
  const m = crypto.randomBytes(4)
  const b = Buffer.from(p)
  for (let i = 0; i < b.length; i += 1) b[i] ^= m[i & 3]
  return Buffer.concat([head, m, b])
}

// Server frames are unmasked: reuse parseFrames by masking them with a zero mask.
function serverMessages(buf: Buffer): {msgs: any[], rest: Buffer, ops: number[]} {
  const msgs: any[] = []
  const ops: number[] = []
  let b = buf
  for (;;) {
    if (b.length < 2) break
    let len = b[1] & 0x7f
    let off = 2
    if (len === 126) { if (b.length < 4) break; len = b.readUInt16BE(2); off = 4 }
    else if (len === 127) { if (b.length < 10) break; len = Number(b.readBigUInt64BE(2)); off = 10 }
    if (b.length < off + len) break
    const op = b[0] & 0x0f
    ops.push(op)
    if (op === 0x1) msgs.push(JSON.parse(b.subarray(off, off + len).toString()))
    b = b.subarray(off + len)
  }
  return {msgs, rest: b, ops}
}

type Conn = {sock: any, msgs: any[], ops: number[], send: (o: any) => void, status?: number}

const cleanups: Array<() => void> = []
afterEach(() => { while (cleanups.length) cleanups.pop()!() })

async function startHub(topics: Record<string, any>, opts: Record<string, any> = {}) {
  const hub = createPushHub({topics, tickMs: 20, every: {uptime: 1, windows: 1, limits: 1, pane: 1, boards: 1}, log: () => {}, ...opts})
  const server = http.createServer((_q, r) => { r.statusCode = 404; r.end() })
  server.on('upgrade', (req, sock) => hub.handleUpgrade(req, sock))
  await new Promise<void>((ok) => server.listen(0, '127.0.0.1', ok))
  const port = (server.address() as AddressInfo).port
  cleanups.push(() => { hub.shutdown(); server.close() })
  return {hub, port}
}

function connect(port: number, headers: Record<string, string> = {}): Promise<Conn> {
  return new Promise((resolve, reject) => {
    const key = crypto.randomBytes(16).toString('base64')
    const req = http.request({host: '127.0.0.1', port, path: '/status/api/ws', headers: {
      Connection: 'Upgrade', Upgrade: 'websocket', 'Sec-WebSocket-Version': '13', 'Sec-WebSocket-Key': key, ...headers}})
    req.on('response', (res) => resolve({sock: null, msgs: [], ops: [], send: () => {}, status: res.statusCode}))
    req.on('error', reject)
    req.on('upgrade', (res, sock, head) => {
      expect(res.headers['sec-websocket-accept']).toBe(acceptKey(key))
      const c: Conn = {sock, msgs: [], ops: [], send: (o) => sock.write(clientFrame(JSON.stringify(o))), status: 101}
      let buf = Buffer.alloc(0)
      sock.on('data', (d: Buffer) => {
        const r = serverMessages(Buffer.concat([buf, d]))
        buf = r.rest
        c.msgs.push(...r.msgs)
        c.ops.push(...r.ops)
      })
      cleanups.push(() => sock.destroy())
      if (head && head.length) sock.emit('data', head)   // bytes that came with the 101
      resolve(c)
    })
    req.end()
  })
}

const sleep = (ms: number) => new Promise((ok) => setTimeout(ok, ms))
const ofType = (c: Conn, t: string) => c.msgs.filter((m) => m.type === t)

describe('frames', () => {
  it('reads masked client frames, short and 16-bit lengths, and keeps a partial frame', () => {
    const long = 'x'.repeat(300)
    const buf = Buffer.concat([clientFrame('{"a":1}'), clientFrame(long)])
    const part = buf.subarray(0, buf.length - 5)
    const r1 = parseFrames(part, 4096)
    expect(r1.error).toBeNull()
    expect(r1.frames.map((f) => f.payload.toString())).toEqual(['{"a":1}'])
    const r2 = parseFrames(Buffer.concat([r1.rest, buf.subarray(buf.length - 5)]), 4096)
    expect(r2.frames[0].payload.toString()).toBe(long)
    expect(r2.rest.length).toBe(0)
  })

  it('refuses an unmasked frame (1002) and a frame over the size cap (1009)', () => {
    expect(parseFrames(clientFrame('hi', {mask: false}), 4096).error).toBe(1002)
    expect(parseFrames(clientFrame('x'.repeat(200)), 100).error).toBe(1009)
  })

  it('writes server frames with the right length header', () => {
    expect(wsFrame(1, Buffer.alloc(10)).length).toBe(12)
    expect(wsFrame(1, Buffer.alloc(1000)).length).toBe(1004)
    expect(wsFrame(1, Buffer.alloc(70000)).length).toBe(70010)
  })

  it('ignores generated_at for every topic, and snapshot_at only for boards', () => {
    expect(stableKey('{"ok":true,"generated_at":1,"x":2}', 'windows')).toBe(stableKey('{"ok":true,"generated_at":9,"x":2}', 'windows'))
    expect(stableKey('{"snapshot_at":1}', 'boards')).toBe(stableKey('{"snapshot_at":2}', 'boards'))
    expect(stableKey('{"snapshot_at":1}', 'limits')).not.toBe(stableKey('{"snapshot_at":2}', 'limits'))
  })
})

describe('push hub', () => {
  it('pushes the first topics at once, then only on change', async () => {
    let windows = '{"ok":true,"generated_at":1,"rows":1}'
    let reads = 0
    const {port} = await startHub({
      windows: async () => { reads += 1; return windows },
      limits: async () => '{"ok":true}',
    })
    const c = await connect(port)
    await sleep(150)
    expect(reads).toBeGreaterThan(2)                  // read on each tick ...
    expect(ofType(c, 'windows')).toHaveLength(1)      // ... but sent once
    expect(ofType(c, 'limits')).toHaveLength(1)
    windows = '{"ok":true,"generated_at":5,"rows":1}'  // only the time changed
    await sleep(100)
    expect(ofType(c, 'windows')).toHaveLength(1)
    windows = '{"ok":true,"generated_at":6,"rows":2}'
    await sleep(100)
    expect(ofType(c, 'windows')).toHaveLength(2)
    expect(ofType(c, 'windows')[1].data.rows).toBe(2)
  })

  it('pushes the served build sha to each client at once, and again only when it changed (#528)', async () => {
    let sha = 'a'.repeat(40)
    const {port} = await startHub({version: async () => JSON.stringify({ok: true, sha})},
      {every: {version: 1}})
    const a = await connect(port)
    const b = await connect(port)
    await sleep(120)
    expect(ofType(a, 'version').map((m) => m.data.sha)).toEqual([sha])   // unchanged: sent once
    expect(ofType(b, 'version')).toHaveLength(1)
    const old = sha
    sha = 'b'.repeat(40)                                                  // a deploy
    await sleep(120)
    expect(ofType(a, 'version').map((m) => m.data.sha)).toEqual([old, sha])
    expect(ofType(b, 'version').map((m) => m.data.sha)).toEqual([old, sha])
    const late = await connect(port)                                      // a page that opens later
    await sleep(60)
    expect(ofType(late, 'version').map((m) => m.data.sha)).toEqual([sha])
  })

  it('sends a pane only to the client that asked for it, and once for a repeated request', async () => {
    const {port} = await startHub({pane: async (id: string) => JSON.stringify({ok: true, id, html: `screen ${id}`})})
    const a = await connect(port)
    const b = await connect(port)
    a.send({type: 'pane', id: '%12'})
    await sleep(100)
    a.send({type: 'pane', id: '%12'})                 // duplicate request
    await sleep(100)
    expect(ofType(a, 'pane').map((m) => m.id)).toEqual(['%12'])
    expect(ofType(b, 'pane')).toHaveLength(0)
    a.send({type: 'pane', id: 'rm -rf'})              // not a pane id: unsubscribes
    a.send({type: 'pane', id: '%13'})
    await sleep(100)
    expect(ofType(a, 'pane').map((m) => m.id)).toEqual(['%12', '%13'])
  })

  it('does not send the old pane when the client switched panes during the read', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((ok) => { release = ok })
    const {port} = await startHub({
      pane: async (id: string) => { if (id === '%1') await gate; return JSON.stringify({ok: true, id}) },
    }, {every: {pane: 1000}})                          // no tick reads: only the requests
    const c = await connect(port)
    c.send({type: 'pane', id: '%1'})                   // the read of %1 waits on the gate
    await sleep(50)
    c.send({type: 'pane', id: '%2'})
    await sleep(50)
    release()
    await sleep(50)
    expect(ofType(c, 'pane').map((m) => m.id)).toEqual(['%2'])
  })

  it('sends boards only while the client has them on', async () => {
    let n = 0
    const {port} = await startHub({boards: async () => { n += 1; return `{"ok":true,"v":${n}}` }})
    const c = await connect(port)
    await sleep(80)
    expect(ofType(c, 'boards')).toHaveLength(0)
    c.send({type: 'boards', on: true})
    await sleep(80)
    const seen = ofType(c, 'boards').length
    expect(seen).toBeGreaterThan(0)
    c.send({type: 'boards', on: false})
    await sleep(60)
    const after = ofType(c, 'boards').length
    await sleep(100)
    expect(ofType(c, 'boards').length).toBe(after)
  })

  it('nudge pushes the boards at once, not at their period, and only to clients that have them on (#642)', async () => {
    let v = 1
    const {hub, port} = await startHub({boards: async () => `{"ok":true,"v":${v}}`}, {every: {boards: 100000}})
    const on = await connect(port)
    const off = await connect(port)
    on.send({type: 'boards', on: true})
    await sleep(60)
    expect(ofType(on, 'boards').map((m) => m.data.v)).toEqual([1])
    v = 2
    hub.nudge('boards')
    await sleep(40)
    expect(ofType(on, 'boards').map((m) => m.data.v)).toEqual([1, 2])
    expect(ofType(off, 'boards')).toHaveLength(0)
    hub.nudge('boards')                                   // no change: nothing sent
    await sleep(40)
    expect(ofType(on, 'boards')).toHaveLength(2)
  })

  it('a nudge during a read reads the topic once more after it, so no change is lost (#642)', async () => {
    let v = 1
    let reads = 0
    let release: () => void = () => {}
    const {hub, port} = await startHub({boards: async () => {
      reads += 1
      const mine = v
      if (reads === 2) await new Promise<void>((ok) => { release = ok })
      return `{"ok":true,"v":${mine}}`
    }}, {every: {boards: 100000}})
    const c = await connect(port)
    c.send({type: 'boards', on: true})
    await sleep(40)
    v = 2
    hub.nudge('boards')                                   // read 2 starts and waits
    await sleep(20)
    v = 3
    hub.nudge('boards')                                   // during read 2: one more read after it
    hub.nudge('boards')
    release()
    await sleep(60)
    expect(reads).toBe(3)
    expect(ofType(c, 'boards').map((m) => m.data.v)).toEqual([1, 2, 3])
  })

  it('sends events only to the clients that turned them on (#508), and has no agents topic (#553)', async () => {
    let n = 0
    const {port} = await startHub({
      events: async () => { n += 1; return `{"ok":true,"generated_at":${n},"events":[1]}` },
    }, {every: {events: 1}})
    const a = await connect(port)
    const b = await connect(port)
    a.send({type: 'events', on: true})
    a.send({type: 'events', on: true})                // duplicate: no second push
    b.send({type: 'agents', on: true})                // an older page: ignored
    await sleep(150)
    expect(n).toBeGreaterThan(2)                       // read on each tick ...
    expect(ofType(a, 'events')).toHaveLength(1)        // ... but sent once: only generated_at changed
    expect(ofType(a, 'agents')).toHaveLength(0)
    expect(ofType(b, 'events')).toHaveLength(0)
    expect(ofType(b, 'agents')).toHaveLength(0)
    expect(SUBSCRIPTIONS.has('agents')).toBe(false)
    expect(DEFAULT_EVERY.agents).toBeUndefined()
    a.send({type: 'events', on: false})
    a.send({type: 'events', on: true})                 // on again: the client gets the data again
    await sleep(80)
    expect(ofType(a, 'events')).toHaveLength(2)
  })

  it('does not send events to a client that turned them off during the read', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((ok) => { release = ok })
    const {port} = await startHub({events: async () => { await gate; return '{"ok":true}' }}, {every: {events: 1000}})
    const c = await connect(port)
    c.send({type: 'events', on: true})                 // the read waits on the gate
    await sleep(50)
    c.send({type: 'events', on: false})
    await sleep(50)
    release()
    await sleep(50)
    expect(ofType(c, 'events')).toHaveLength(0)
  })

  it('refuses another site, accepts its own site, and closes on an unmasked frame', async () => {
    const {port} = await startHub({windows: async () => '{"ok":true}'})
    expect((await connect(port, {Origin: 'https://evil.example'})).status).toBe(403)
    const ok = await connect(port, {Origin: `http://127.0.0.1:${port}`})
    expect(ok.status).toBe(101)
    ok.sock.write(clientFrame('{}', {mask: false}))
    await sleep(80)
    expect(ok.ops).toContain(0x8)
  })

  it('runs its timer only while a client is connected', async () => {
    const {hub, port} = await startHub({windows: async () => '{"ok":true}'})
    expect(hub.running).toBe(false)
    const c = await connect(port)
    await sleep(30)
    expect(hub.running).toBe(true)
    c.sock.destroy()
    await sleep(60)
    expect(hub.running).toBe(false)
  })
})
