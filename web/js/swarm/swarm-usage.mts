// The AI account usage strip at the top of the swarm page (tangentswarm #248).
// Data: GET /api/usage, refresh: POST /api/usage/refresh (tangentswarm #232). Until that API
// answers, the strip shows labelled demo data, like the board does.
// A row with an error, or with no numbers, shows "unknown" and the reason: never a made-up number.

/** One provider row, in the shape the swarm-usage collector writes (tangentswarm #232). */
export interface UsageRow {provider: string, plan?: string | null, used?: number | null, limit?: number | null,
  unit?: string | null, resets_at?: string | null, fetched_at?: string | null, source?: string | null, error?: string | null}
export interface UsageReport {rows: UsageRow[], nextRefreshAt?: string}
export interface RefreshResult {nextRefreshAt?: string}

export interface UsageSource {
  readonly live: boolean
  load(): Promise<UsageReport>
  refresh(): Promise<RefreshResult>}

type Fetch = (url: string, init?: RequestInit) => Promise<Response>

/** Data older than this is marked stale. */
export const STALE_MS = 30 * 60 * 1000
/** The server's default debounce (#232): one real fetch per 3 minutes, when the API does not say. */
export const DEBOUNCE_MS = 3 * 60 * 1000
/** Fill ratio from which a bar is marked near the limit. */
export const NEAR = 0.8
/** How long GET /api/usage may take before it counts as failed. */
export const LOAD_TIMEOUT_MS = 10000

const num = (v: unknown): number | null => typeof v === 'number' && Number.isFinite(v) ? v : null
const ms = (iso: string | null | undefined): number | null => {
  if (!iso) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : t}

/** The rows of a GET /api/usage body: a list, or {providers|usage|results: list or {name: row}}. */
export function adaptUsage(body: any): UsageReport {
  const raw = Array.isArray(body) ? body : body?.providers ?? body?.usage ?? body?.results ?? []
  const list: any[] = Array.isArray(raw) ? raw
    : raw && typeof raw === 'object' ? Object.entries(raw).map(([k, v]) => ({provider: k, ...(v as object)})) : []
  const rows = list.filter(r => r && typeof r === 'object' && r.provider).map(r => ({...r, provider: String(r.provider)}))
  const next = Array.isArray(body) ? undefined : nextAt(body)
  return next ? {rows, nextRefreshAt: next} : {rows}}

function nextAt(body: any): string | undefined {
  const v = body?.next_refresh_at ?? body?.next_allowed_at
  return typeof v === 'string' && ms(v) != null ? v : undefined}

/** When the next real refresh is allowed: the API's own time, else the newest fetch plus the debounce. */
export function nextRefreshMs(report: UsageReport | null): number | null {
  const own = ms(report?.nextRefreshAt)
  if (own != null) return own
  const times = (report?.rows ?? []).map(r => ms(r.fetched_at)).filter((t): t is number => t != null)
  return times.length ? Math.max(...times) + DEBOUNCE_MS : null}

export class UsageClient implements UsageSource {
  readonly live = true
  /** timeoutMs: a GET that takes longer fails, so a stalled API falls back to demo data or shows an error. */
  constructor(private fetchFn: Fetch = (u, i) => fetch(u, i), readonly root = '/api', readonly timeoutMs = LOAD_TIMEOUT_MS) {}

  async load(): Promise<UsageReport> {
    const url = `${this.root}/usage`, ctl = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const late = new Promise<never>((_, no) => { timer = setTimeout(() => {
      ctl.abort(); no(new Error(`GET ${url}: no answer in ${this.timeoutMs / 1000} s`))}, this.timeoutMs) })
    try {
      return await Promise.race([late, (async () => {
        const r = await this.fetchFn(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}, signal: ctl.signal})
        if (!r.ok) throw new Error(`GET ${url}: ${r.status}`)
        return adaptUsage(await r.json())})()])}
    finally { clearTimeout(timer) }}

  /** A debounced refresh (429) is not an error: it says when the next real one is allowed. */
  async refresh(): Promise<RefreshResult> {
    const url = `${this.root}/usage/refresh`
    const r = await this.fetchFn(url, {method: 'POST', credentials: 'same-origin', headers: {Accept: 'application/json'}})
    let body: any = null
    try { body = await r.json() } catch { body = null }
    if (!r.ok && r.status !== 429) throw new Error(`POST ${url}: ${r.status}`)
    let next = nextAt(body)
    const retry = Number(r.headers.get('Retry-After'))
    if (!next && r.status === 429 && Number.isFinite(retry) && retry > 0) next = new Date(Date.now() + retry * 1000).toISOString()
    return next ? {nextRefreshAt: next} : {}}}

/** Demo rows: one normal, one near the limit, one with no source, one stale. Times are relative to now. */
export function fixtureUsage(now = Date.now()): UsageRow[] {
  const iso = (dt: number) => new Date(now + dt).toISOString(), min = 60 * 1000, h = 60 * min
  return [
    {provider: 'Claude', plan: 'Max 20x', used: 41, limit: 100, unit: '%', resets_at: iso(3 * h), fetched_at: iso(-2 * min), source: 'demo'},
    {provider: 'Codex', plan: 'Pro', used: 92, limit: 100, unit: '%', resets_at: iso(26 * h), fetched_at: iso(-4 * min), source: 'demo'},
    {provider: 'Muse', plan: null, used: null, limit: null, unit: null, resets_at: null, fetched_at: iso(-4 * min), source: null, error: 'no source'},
    {provider: 'Gemini', plan: 'AI Pro', used: 310, limit: 1000, unit: 'requests', resets_at: iso(9 * h), fetched_at: iso(-50 * min), source: 'demo'}]}

export class FixtureUsage implements UsageSource {
  readonly live = false
  private at = Date.now()
  async load(): Promise<UsageReport> { return {rows: fixtureUsage(this.at)} }
  async refresh(): Promise<RefreshResult> { this.at = Date.now(); return {} }}

/** Live usage, or the demo rows when GET /api/usage does not answer. */
export async function pickUsage(live: UsageSource, demo: () => UsageSource, forceDemo = false):
    Promise<{source: UsageSource, demo: string}> {
  if (forceDemo) return {source: demo(), demo: 'Demo usage (?fixture is set).'}
  try { await live.load(); return {source: live, demo: ''} }
  catch (e) { return {source: demo(), demo: `Demo usage: GET /api/usage (tangentswarm#232) did not answer: ${(e as Error).message ?? e}`}}}

/** Start the strip on its own: the caller does not wait, so a slow usage API never holds up the board. */
export async function startUsage(strip: SwarmUsageStrip, live: UsageSource, demo: () => UsageSource, forceDemo = false): Promise<void> {
  const p = await pickUsage(live, demo, forceDemo)
  strip.demo = p.demo
  strip.source = p.source}

/** A time in US Eastern time, for example "Dec 7, 3:05 PM ET". */
export function fmtET(t: number): string {
  return new Intl.DateTimeFormat('en-US', {timeZone: 'America/New_York', month: 'short', day: 'numeric',
    hour: 'numeric', minute: '2-digit'}).format(new Date(t)) + ' ET'}

export function fmtAge(dt: number): string {
  const m = Math.max(0, Math.floor(dt / 60000))
  if (m < 1) return 'just now'
  if (m < 60) return `${m} min ago`
  const h = Math.floor(m / 60)
  return h < 48 ? `${h} h ago` : `${Math.floor(h / 24)} d ago`}

/** What one tile shows. state: ok, near (>= NEAR of the limit) or unknown (error, or no numbers). */
export interface TileView {provider: string, plan: string, state: 'ok' | 'near' | 'unknown', reason: string,
  amount: string, pct: number | null, resets: string, fetched: string, stale: boolean}

export function tileView(r: UsageRow, now: number): TileView {
  const used = num(r.used), limit = num(r.limit), unit = r.unit ? String(r.unit) : ''
  const fetchedMs = ms(r.fetched_at), reset = ms(r.resets_at)
  const stale = fetchedMs == null || now - fetchedMs > STALE_MS
  const base = {provider: r.provider, plan: r.plan ? String(r.plan) : '', resets: reset != null ? `resets ${fmtET(reset)}` : '',
    fetched: fetchedMs != null ? `fetched ${fmtAge(now - fetchedMs)}` : 'never fetched', stale}
  const reason = r.error ? String(r.error) : used == null ? 'no data' : ''
  if (reason) return {...base, state: 'unknown', reason, amount: 'unknown', pct: null}
  const amt = (v: number) => unit === '%' ? `${v}%` : `${v}${unit ? ' ' + unit : ''}`
  if (limit == null || limit <= 0) return {...base, state: 'ok', reason: '', amount: `${amt(used!)} used, limit unknown`, pct: null}
  const ratio = used! / limit
  return {...base, state: ratio >= NEAR ? 'near' : 'ok', reason: '', pct: Math.min(100, Math.max(0, ratio * 100)),
    amount: unit === '%' ? `${used}% of ${limit}%` : `${used} / ${limit}${unit ? ' ' + unit : ''}`}}

const esc = (s: unknown) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;')

const CSS = `<style>
  :host { display:block; font: 12px system-ui, sans-serif; color:#222; background:#f6f6f6; border-bottom:1px solid #ccc; padding:4px 6px }
  .strip { display:grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap:4px }
  .tile { background:#fff; border:1px solid #ddd; border-radius:4px; padding:3px 6px; min-width:0 }
  .tile.near { border-color:#d68910 } .tile.unknown { border-color:#bbb; background:#f0f0f0 }
  .tile.stale { opacity:.8; border-style:dashed }
  .head { display:flex; gap:4px; align-items:baseline; white-space:nowrap; overflow:hidden }
  .name { font-weight:600 } .muted { color:#666 } .small { font-size:11px }
  .bar { height:5px; background:#e3e3e3; border-radius:3px; margin:2px 0; overflow:hidden }
  .fill { height:100%; background:#2e86c1 } .near .fill { background:#d68910 }
  .tag { font-size:10px; padding:0 3px; border-radius:3px; background:#fff3cd; color:#7a5c00 }
  .tag.err { background:#f8d7da; color:#842029 }
  .bar-row { display:flex; gap:6px; align-items:center; justify-content:space-between; margin-top:3px }
  .note { color:#7a5c00 } .error { color:#842029 }
  button { font:inherit; padding:1px 8px; border:1px solid #888; border-radius:4px; background:#fff; cursor:pointer }
  button[disabled] { cursor:default; opacity:.6 }
</style>`

/** The strip element. Set .source to start it; .now is the clock (tests set it). */
export class SwarmUsageStrip extends HTMLElement {
  now: () => number = () => Date.now()
  demo = ''
  report: UsageReport | null = null
  error = ''
  busy = false
  private _source: UsageSource | null = null
  private seq = 0
  private last = ''
  constructor() {
    super()
    this.attachShadow({mode: 'open'})
    this.shadowRoot!.addEventListener('click', e => {
      if ((e.target as HTMLElement).closest('[data-usage-refresh]')) void this.refreshNow()})}

  set source(s: UsageSource | null) { this._source = s; void this.load() }
  get source() { return this._source }

  /** Load the cached report. Only the newest load is shown: a slow, older answer is dropped. */
  async load(): Promise<void> {
    const src = this._source
    if (!src) return
    const my = ++this.seq
    try {
      const rep = await src.load()
      if (my !== this.seq || src !== this._source) return
      this.report = rep; this.error = ''}
    catch (e) {
      if (my !== this.seq || src !== this._source) return
      this.error = String((e as Error).message ?? e)}
    this.draw()}

  /** The next allowed time from the last refresh answer. */
  private held: number | null = null

  /** When the next real refresh is allowed, from the newest report and the last refresh answer. */
  allowedAt(): number | null {
    const a = nextRefreshMs(this.report), b = this.held
    return a == null ? b : b == null ? a : Math.max(a, b)}

  /** POST a refresh, then load. The debounce is checked again at click time; a failed POST changes no times. */
  async refreshNow(): Promise<void> {
    const src = this._source, at = this.allowedAt()
    if (!src || this.busy || (at != null && this.now() < at)) return
    this.busy = true; this.draw()
    try {
      const res = await src.refresh()
      const next = ms(res.nextRefreshAt)
      if (next != null) this.held = next
      this.busy = false
      await this.load()}
    catch (e) {
      this.busy = false
      this.error = String((e as Error).message ?? e)
      this.draw()}}

  connectedCallback() { this.draw() }

  draw() {
    const now = this.now()
    let h = CSS + '<div class="strip">'
    for (const r of this.report?.rows ?? []) {
      const v = tileView(r, now)
      const cls = ['tile', v.state, v.stale ? 'stale' : ''].filter(Boolean).join(' ')
      h += `<div class="${cls}" data-provider="${esc(v.provider)}">`
        + `<div class="head"><span class="name">${esc(v.provider)}</span>`
        + (v.plan ? `<span class="muted small">${esc(v.plan)}</span>` : '')
        + (v.stale ? `<span class="tag" data-stale>stale</span>` : '')
        + (v.state === 'unknown' ? `<span class="tag err">unknown</span>` : '') + `</div>`
        + (v.state === 'unknown'
          ? `<div class="reason">unknown: ${esc(v.reason)}</div>`
          : `<div class="amount">${esc(v.amount)}</div>`
            + (v.pct != null ? `<div class="bar"><div class="fill" style="width:${v.pct.toFixed(1)}%"></div></div>` : ''))
        + `<div class="muted small">${esc([v.resets, v.fetched].filter(Boolean).join(', '))}</div></div>`}
    if (!this.report?.rows.length) h += `<div class="tile unknown muted">${this.report ? 'No usage rows' : 'Loading usage...'}</div>`
    const at = this.allowedAt(), wait = !this.busy && at != null && now < at
    const label = this.busy ? 'Refreshing...' : 'Refresh usage'
    h += `</div><div class="bar-row"><span>`
      + (this.demo ? `<span class="note">${esc(this.demo)}</span> ` : '')
      + (this.error ? `<span class="error">${esc(this.error)}</span>` : '') + `</span>`
      + `<span><span class="muted small" data-next>${wait ? `next refresh at ${esc(fmtET(at!))}` : ''}</span> `
      + `<button data-usage-refresh${this.busy || wait ? ' disabled' : ''}>${label}</button></span></div>`
    if (h === this.last) return
    this.last = h
    this.shadowRoot!.innerHTML = h}}

if (!customElements.get('swarm-usage-strip')) customElements.define('swarm-usage-strip', SwarmUsageStrip)
