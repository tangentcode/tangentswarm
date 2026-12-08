// Entry for APP=swarm: the Petri-net swarm control panel on GameSketchLib and the VFS.
// tangentswarm #216: a switcher over the boards GET /api/swarms lists, and one panel per chosen
// board side by side (/?board=4,6). Each panel has its own client, controller and VFS files,
// so a board's data and actions stay on that board.
import '/js/swarm/swarm-panels.mjs'
import {FixtureUsage, startUsage, UsageClient, type SwarmUsageStrip} from '/js/swarm/swarm-usage.mjs'
import '/gs/main'
import {createFs} from '/js/fs/WebDavFs.mjs'
import type {IFs} from '/js/fs/IFs.mjs'
import {SwarmClient, type ApiSwarm} from '/js/swarm/swarm-api.mjs'
import {boardName, boardsSearch, listSwarms, nextBoards, parseBoards, pickBoards, switcherHtml} from '/js/swarm/swarm-boards.mjs'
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

const q = new URLSearchParams(location.search), forceDemo = q.has('fixture')
const want = parseBoards(q.get('board'))
// One usage strip for the page, above the boards. Not awaited: the boards never wait for usage.
const usage = document.createElement('swarm-usage-strip') as SwarmUsageStrip
document.body.append(usage)
void startUsage(usage, new UsageClient(undefined, '/api'), () => new FixtureUsage(), forceDemo)
setInterval(() => { if (!document.hidden && !usage.busy) void usage.load() }, 60000)
const [fs, listed] = await Promise.all([userFs(),
  forceDemo ? Promise.resolve([] as ApiSwarm[]) : listSwarms().catch(() => [] as ApiSwarm[])])
// Without the list (the API is down, or ?fixture), show the asked boards, else one: each falls back to the demo.
const {boards, missing} = listed.length ? pickBoards(listed, want) : {boards: want, missing: [] as number[]}
const shown: (number | undefined)[] = boards.length ? boards : [undefined]

const bar = document.createElement('nav')
bar.id = 'boards-bar'
bar.innerHTML = switcherHtml(listed, boards, missing.length ? `No swarm runs board ${missing.join(', ')}.` : '')
bar.hidden = listed.length < 2 && !missing.length
bar.addEventListener('click', e => {
  const t = e.target as HTMLElement, only = t.closest('[data-only-board]') as HTMLElement | null
  const tog = t.closest('[data-toggle-board]') as HTMLInputElement | null
  const b = Number((only ?? tog)?.dataset.onlyBoard ?? (only ?? tog)?.dataset.toggleBoard)
  if (!only && !tog || !Number.isInteger(b)) return
  const next = nextBoards(listed, boards, b, only ? 'only' : 'toggle')
  if (next.join(',') !== boards.join(',')) location.search = boardsSearch(location.search, next)
  else if (tog) tog.checked = true})
const row = document.createElement('main')
row.id = 'boards'
document.body.append(bar, row)

async function mount(b: number | undefined, fs: IFs | null) {
  const box = document.createElement('section')
  box.className = 'board'
  if (b != null && shown.length > 1) {
    const h = document.createElement('div')
    h.className = 'board-title'
    h.textContent = boardName(listed, b)
    box.append(h)}
  const host = document.createElement('div')
  host.className = 'board-host'
  const app = document.createElement('gs-tool-app') as any
  app.id = b != null ? `app-${b}` : 'app'
  app.setAttribute('bg', '#e8e8e8')
  app.innerHTML = '<gs-panel title="Detail" at="right" tag="swarm-detail-panel"></gs-panel>'
    + '<gs-panel title="Event log" at="right" tag="swarm-log-panel"></gs-panel>'
  host.append(app)
  box.append(host)
  row.append(box)
  const picked = await pickSource(new SwarmClient(undefined, '/api', b), () => new FixtureSwarm(), forceDemo)
  const ctl = new SwarmController(app, picked.source, new SwarmStore(fs, b), picked.demo)
  await ctl.start()
  requestAnimationFrame(() => requestAnimationFrame(() =>
    (app.shadowRoot?.querySelector('gs-toolbar')?.shadowRoot?.querySelector('[data-tool="select"]') as HTMLElement | null)?.click()))
  setInterval(() => { if (!document.hidden && !ctl.busy) void ctl.refresh() }, 15000)}

await Promise.all(shown.map(b => mount(b, fs)))
