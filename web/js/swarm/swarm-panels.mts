// Right-pane panels for the swarm app: detail (place / card / step + human actions) and event log.
import {actionsFor, actionTarget, type Card} from './swarm-api.mjs'
import {isExpanded} from './petri-layout.mjs'
import {CHANGE, type SwarmController} from './swarm-controller.mjs'

const esc = (s: unknown) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;')
const cardName = (c: Card) => (c.number != null ? `#${c.number} ` : '') + c.title

const CSS = `<style>
  :host { display:block; font: 13px system-ui, sans-serif; color:#222; padding:8px; overflow:auto; max-height:100% }
  h3 { margin:4px 0 6px; font-size:15px } h4 { margin:10px 0 4px; font-size:13px }
  .banner { background:#fff3cd; border:1px solid #e0c36a; padding:6px; border-radius:4px; margin-bottom:6px }
  .flag { color:#a1131f; font-weight:600 }
  .err { background:#f8d7da; border:1px solid #e3a1a8; padding:6px; border-radius:4px; margin-bottom:6px }
  .muted { color:#666 } .row { display:flex; gap:6px; flex-wrap:wrap; margin:4px 0 }
  button { font:inherit; padding:3px 8px; border:1px solid #888; border-radius:4px; background:#fff; cursor:pointer }
  button.act { background:#b9770e; color:#fff; border-color:#8a5a0a }
  button.link { border:none; background:none; color:#1f5fa8; padding:0; text-align:left }
  ul { margin:0; padding-left:16px } textarea { width:100%; box-sizing:border-box }
  .ev { padding:3px 4px; border-bottom:1px solid #eee } .ev.unhandled { background:#fdecea }
  .tag { font-size:11px; padding:0 4px; border-radius:3px; margin-right:4px }
  .tag.ok { background:#d4edda; color:#155724 } .tag.no { background:#c0392b; color:#fff }
</style>`

const keyOf = (el: Element) => el.tagName + JSON.stringify({...(el as HTMLElement).dataset})

abstract class SwarmPanel extends HTMLElement {
  protected ctl: SwarmController | null = null
  private _app: any = null
  private last = ''
  /** Unsent text per input key (textarea data-for = card id); it survives redraws. */
  protected drafts = new Map<string, string>()
  constructor() {
    super()
    this.attachShadow({mode: 'open'})
    this.shadowRoot!.addEventListener('click', e => this.onClick(e))
    this.shadowRoot!.addEventListener('input', e => {
      const t = e.target as HTMLTextAreaElement
      if (t.dataset?.for) this.drafts.set(t.dataset.for, t.value)})}

  /** Replace the panel's content only when it differs, and keep drafts, focus, caret and scroll. */
  protected paint(html: string) {
    const root = this.shadowRoot!
    if (html === this.last) return
    this.last = html
    const focus = root.activeElement, key = focus && keyOf(focus)
    const caret = focus instanceof HTMLTextAreaElement ? [focus.selectionStart, focus.selectionEnd] : null
    const top = this.scrollTop
    root.innerHTML = html
    for (const ta of root.querySelectorAll<HTMLTextAreaElement>('textarea[data-for]'))
      ta.value = this.drafts.get(ta.dataset.for!) ?? ''
    const again = key ? [...root.querySelectorAll('*')].find(el => keyOf(el) === key) as HTMLElement | undefined : undefined
    again?.focus()
    if (caret && again instanceof HTMLTextAreaElement) again.setSelectionRange(caret[0], caret[1])
    this.scrollTop = top}
  set app(app: any) {
    this._app = app
    this.ctl = app.swarm ?? null
    app.addEventListener(CHANGE, (e: CustomEvent) => { this.ctl = e.detail; this.draw() })
    this.draw()}
  get app(): any { return this._app }
  connectedCallback() { this.draw() }
  protected abstract draw(): void
  protected onClick(e: Event) {
    const b = (e.target as HTMLElement).closest('[data-kind]') as HTMLElement | null
    if (b && this.ctl) this.ctl.select({kind: b.dataset.kind as any, id: b.dataset.id!})}}

export class SwarmDetailPanel extends SwarmPanel {
  protected onClick(e: Event) {
    const t = e.target as HTMLElement, ctl = this.ctl
    if (!ctl) return
    const act = t.closest('[data-act]') as HTMLElement | null
    if (act) {
      const answer = (this.shadowRoot!.querySelector(`textarea[data-for="${act.dataset.card}"]`) as HTMLTextAreaElement | null)?.value
      if (act.dataset.act === 'answer' && !answer?.trim()) return
      void ctl.act({action: act.dataset.act as any, card: act.dataset.card!, ...(answer ? {answer} : {})})
      return}
    if (t.closest('[data-toggle]')) { void ctl.toggle((t.closest('[data-toggle]') as HTMLElement).dataset.toggle!); return }
    if (t.closest('[data-refresh]')) { void ctl.refresh(); return }
    super.onClick(e)}

  private actions(card: Card): string {
    const s = this.ctl!.snap!
    const acts = actionsFor(s, card)
    if (!acts.length) return ''
    const dis = this.ctl!.busy ? ' disabled' : ''
    const answer = acts.some(a => a.action.id === 'answer')
      ? `<textarea data-for="${esc(card.id)}" rows="3" placeholder="Your answer"></textarea>` : ''
    return answer + `<div class="row">` + acts.map(({action}) => {
      const to = actionTarget(action, card), place = s.places.find(p => p.id === to)
      const tip = place ? ` title="to ${esc(place.name)}"` : ''
      return `<button class="act" data-act="${esc(action.id)}" data-card="${esc(card.id)}"${tip}${dis}>${esc(action.label)}</button>`}).join('') + `</div>`}

  protected draw() {
    const ctl = this.ctl
    if (!ctl?.snap) { this.paint(CSS + `<div class="muted">${esc(ctl?.error || 'Loading the swarm...')}</div>`); return }
    for (const id of [...this.drafts.keys()]) {
      const c = ctl.snap.cards.find(c => c.id === id)
      if (!c || !actionsFor(ctl.snap, c).some(a => a.action.id === 'answer')) this.drafts.delete(id)}
    const s = ctl.snap, sel = ctl.sel
    const lease = s.lease ? `Coordinator: <b>${esc(s.lease.holder)}</b> (${esc(s.lease.kind)})`
      + (s.lease.expires ? `, lease until ${esc(new Date(s.lease.expires).toLocaleTimeString())}` : '') : 'No coordinator lease'
    let h = CSS
    if (ctl.demo) h += `<div class="banner">${esc(ctl.demo)}</div>`
    if (ctl.error) h += `<div class="err">${esc(ctl.error)}</div>`
    h += `<div class="row"><span>${lease}</span><button data-refresh>Refresh</button></div>`
    const flag = (c: Card) => c.roundFlag ? ` <span class="flag">${c.rounds} Codex rounds</span>` : ''
    const cardLink = (c: Card) => `<li><button class="link" data-kind="card" data-id="${esc(c.id)}">${esc(cardName(c))}</button>${flag(c)}</li>`
    if (sel?.kind === 'place') {
      const p = s.places.find(p => p.id === sel.id)
      const cards = s.cards.filter(c => c.place === sel.id)
      if (p) h += `<h3>${esc(p.name)}</h3><div class="muted">${p.tokens != null ? `${p.tokens} free` : `${cards.length} card(s)`}`
        + (p.limit != null ? `, limit ${p.limit}` : '') + `</div>`
        + `<div class="row"><button data-toggle="${esc(p.id)}">${isExpanded(p, ctl.st) ? 'Collapse in diagram' : 'Expand in diagram'}</button></div>`
        + `<h4>Queue</h4>` + (cards.length ? `<ul>${cards.map(cardLink).join('')}</ul>` : `<div class="muted">Empty</div>`)}
    else if (sel?.kind === 'card') {
      const c = s.cards.find(c => c.id === sel.id)
      const p = c && s.places.find(p => p.id === c.place)
      if (c) h += `<h3>${esc(cardName(c))}</h3>`
        + `<div>In <button class="link" data-kind="place" data-id="${esc(c.place)}">${esc(p?.name ?? c.place)}</button></div>`
        + (c.rounds != null ? `<div${c.roundFlag ? ' class="flag"' : ''}>Codex review rounds: ${c.rounds}`
          + (c.roundFlag ? '. Many rounds: review the brief of this PR.' : '') + `</div>` : '')
        + (c.proposed ? `<div class="muted">Proposed place: ${esc(s.places.find(p => p.id === c.proposed)?.name ?? c.proposed)}</div>` : '')
        + (c.summary ? `<p>${esc(c.summary)}</p>` : '')
        + (c.question ? `<h4>Question</h4><p>${esc(c.question)}</p>` : '')
        + (c.url ? `<div><a href="${esc(c.url)}" target="_blank" rel="noopener">Open on GitHub</a></div>` : '')
        + this.actions(c)}
    else if (sel?.kind === 'step') {
      const t = s.transitions.find(t => t.id === sel.id)
      const names = (ids: string[]) => ids.map(id =>
        `<button class="link" data-kind="place" data-id="${esc(id)}">${esc(s.places.find(p => p.id === id)?.name ?? id)}</button>`).join(', ')
      if (t) {
        h += `<h3>${esc(t.name)}</h3><div class="muted">${t.human ? 'Human step' : 'Automatic step'}</div>`
          + `<p>${esc(t.doc)}</p><div>From: ${names(t.from)}</div><div>To: ${names(t.to)}</div>`
        const waiting = s.cards.filter(c => t.from.includes(c.place))
        if (t.human && t.actions?.length) h += `<h4>Waiting cards</h4>` + (waiting.length
          ? waiting.map(c => `<div><button class="link" data-kind="card" data-id="${esc(c.id)}">${esc(cardName(c))}</button>${this.actions(c)}</div>`).join('')
          : `<div class="muted">No cards wait here</div>`)}}
    else h += `<h3>Board</h3><div class="muted">Click a place, card or step in the diagram.</div><ul>`
      + s.places.map(p => `<li><button class="link" data-kind="place" data-id="${esc(p.id)}">${esc(p.name)}</button>: `
        + `${p.tokens ?? s.cards.filter(c => c.place === p.id).length}${p.limit != null ? '/' + p.limit : ''}</li>`).join('') + `</ul>`
      + (s.cards.some(c => c.roundFlag)
        ? `<h4>Many Codex rounds</h4><ul>${s.cards.filter(c => c.roundFlag).map(cardLink).join('')}</ul>` : '')
    this.paint(h)}}

export class SwarmLogPanel extends SwarmPanel {
  protected draw() {
    const ctl = this.ctl
    const evs = [...(ctl?.snap?.events ?? [])].reverse()
    const open = evs.filter(e => !e.handled).length
    this.paint(CSS + `<div class="muted">${evs.length} event(s), <b>${open} unhandled</b></div>`
      + evs.map(e => `<div class="ev${e.handled ? '' : ' unhandled'}"${e.card ? ` data-kind="card" data-id="${esc(e.card)}"` : ''}>`
        + `<span class="tag ${e.handled ? 'ok">handled' : 'no">UNHANDLED'}</span>`
        + `<span class="muted">${esc(new Date(e.at).toLocaleTimeString())} ${esc(e.kind)}</span><div>${esc(e.text)}</div></div>`).join(''))}}

if (!customElements.get('swarm-detail-panel')) customElements.define('swarm-detail-panel', SwarmDetailPanel)
if (!customElements.get('swarm-log-panel')) customElements.define('swarm-log-panel', SwarmLogPanel)
