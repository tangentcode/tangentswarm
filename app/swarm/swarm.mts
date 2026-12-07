// Entry for APP=swarm: the Petri-net swarm control panel on GameSketchLib and the VFS.
import '/js/swarm/swarm-panels.mjs'
import {FixtureUsage, pickUsage, UsageClient, type SwarmUsageStrip} from '/js/swarm/swarm-usage.mjs'
import '/gs/main'
import {createFs} from '/js/fs/WebDavFs.mjs'
import {SwarmClient} from '/js/swarm/swarm-api.mjs'
import {FixtureSwarm} from '/js/swarm/swarm-fixture.mjs'
import {SwarmController} from '/js/swarm/swarm-controller.mjs'
import {SwarmStore} from '/js/swarm/swarm-store.mjs'
import {pickSource} from '/js/swarm/swarm-source.mjs'

async function userFs() {
  try {
    const r = await fetch('/au', {credentials: 'same-origin'})
    const uid = r.ok ? (await r.json())?.uid : null
    return uid ? createFs(`/fs/${encodeURIComponent(uid)}`) : null}
  catch { return null }}

const app = document.createElement('gs-tool-app') as any
app.id = 'app'
app.setAttribute('bg', '#e8e8e8')
app.innerHTML = '<gs-panel title="Detail" at="right" tag="swarm-detail-panel"></gs-panel>'
  + '<gs-panel title="Event log" at="right" tag="swarm-log-panel"></gs-panel>'
const usage = document.createElement('swarm-usage-strip') as SwarmUsageStrip
document.body.append(usage, app)
const q = new URLSearchParams(location.search), want = q.get('board')
const board = want && /^\d+$/.test(want) ? Number(want) : undefined   // else the first board of GET /api/swarms
const [fs, picked, usagePick] = await Promise.all([userFs(),
  pickSource(new SwarmClient(undefined, '/api', board), () => new FixtureSwarm(), q.has('fixture')),
  pickUsage(new UsageClient(undefined, '/api'), () => new FixtureUsage(), q.has('fixture'))])
usage.demo = usagePick.demo
usage.source = usagePick.source
const ctl = new SwarmController(app, picked.source, new SwarmStore(fs), picked.demo)
await ctl.start()
requestAnimationFrame(() => requestAnimationFrame(() =>
  (app.shadowRoot?.querySelector('gs-toolbar')?.shadowRoot?.querySelector('[data-tool="select"]') as HTMLElement | null)?.click()))
setInterval(() => { if (!document.hidden && !ctl.busy) void ctl.refresh() }, 15000)
setInterval(() => { if (!document.hidden && !usage.busy) void usage.load() }, 60000)
