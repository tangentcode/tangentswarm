// Lays out a swarm board as a GameSketchLib drawing: places, steps and nested cards.
// Each shape carries swarm-kind / swarm-ref so the document stays semantic.
import type {Board, Place} from './swarm-api.mjs'

export type Ref = {kind: 'place' | 'card' | 'step', id: string}
export interface PanelState {open: string[], shut: string[]}
export const emptyPanelState = (): PanelState => ({open: [], shut: []})

const HUMAN_FOCUS = new Set(['triage', 'discuss', 'needs input', 'human review'])
export const isHumanFocus = (p: Place) => p.human ?? HUMAN_FOCUS.has(p.name.toLowerCase())

/** Human-focus places start expanded; the panel state can open or shut any place. */
export function isExpanded(p: Place, st: PanelState): boolean {
  if (st.shut.includes(p.id)) return false
  return st.open.includes(p.id) || isHumanFocus(p)}

export function toggled(p: Place, st: PanelState): PanelState {
  const open = st.open.filter(id => id !== p.id), shut = st.shut.filter(id => id !== p.id)
  if (isExpanded(p, st)) shut.push(p.id)
  else open.push(p.id)
  return {open, shut}}

interface Walk {row: Map<string, number>, parent: Map<string, string>}

/** First-visit row of each place by steps from the source places, so loops do not move a place.
 *  A place no source reaches starts its own walk at row 0. */
function walk(board: Board): Walk {
  const row = new Map<string, number>(), parent = new Map<string, string>()
  const known = new Set(board.places.map(p => p.id))
  const go = (roots: string[]) => {
    const queue = roots.filter(id => !row.has(id))
    for (const id of queue) row.set(id, 0)
    for (let i = 0; i < queue.length; i++) {
      const r = row.get(queue[i])!
      for (const t of board.transitions) if (t.from.includes(queue[i]))
        for (const n of t.to) if (!row.has(n) && known.has(n)) { row.set(n, r + 1); parent.set(n, queue[i]); queue.push(n) }}}
  const targets = new Set(board.transitions.flatMap(t => t.to))
  go(board.places.filter(p => !targets.has(p.id)).map(p => p.id))
  for (const p of board.places) go([p.id])
  return {row, parent}}

/** The steps a place feeds and the steps that feed it. */
const outsOf = (board: Board, id: string) => board.transitions.filter(t => t.from.includes(id))
const insOf = (board: Board, id: string) => board.transitions.filter(t => t.to.includes(id))

/** Places a token can reach from the outputs of step t. */
function reach(board: Board, t: Board['transitions'][number]): Set<string> {
  const seen = new Set<string>(t.to)
  for (const id of seen) for (const s of outsOf(board, id)) for (const n of s.to) seen.add(n)
  return seen}

/** Row of each place, top to bottom. Sources are in row 0 and sinks in the last row.
 *  An arc that closes a loop never pushes a place down. A side loop (such as Needs Input) sits
 *  beside the place it leaves from, and a place that only gets its tokens back from later steps
 *  (a worker slot) sits beside the step it feeds. Empty rows close up. */
export function rows(board: Board): Map<string, number> {
  const {row: first, parent} = walk(board)
  const ancestor = (a: string, of: string) => {
    for (let id: string | undefined = of; id != null; id = parent.get(id)) if (id === a) return true
    return false}
  const row = new Map<string, number>(), open = new Set<string>()
  const depth = (id: string): number => {
    if (row.has(id)) return row.get(id)!
    open.add(id)
    let d = 0
    for (const t of insOf(board, id)) for (const f of t.from)
      if (first.has(f) && !open.has(f) && !ancestor(id, f)) d = Math.max(d, depth(f) + 1)
    open.delete(id); row.set(id, d); return d}
  for (const p of board.places) depth(p.id)
  const r = (id: string) => row.get(id) ?? 0
  for (const t of board.transitions) {
    if (t.from.length < 2) continue
    const top = Math.min(...t.from.map(r))
    const back = reach(board, t)
    for (const f of t.from) if (r(f) > top && insOf(board, f).every(s => s.from.every(x => back.has(x)))) row.set(f, top)}
  for (const p of board.places) {
    const q = parent.get(p.id), outs = outsOf(board, p.id)
    if (q == null || !outs.length || !outs.every(t => t.to.every(n => r(n) < r(p.id)))) continue
    if (outsOf(board, q).some(t => t.to.some(n => n !== p.id && r(n) > r(q)))) row.set(p.id, r(q))}
  const last = Math.max(0, ...row.values())
  for (const p of board.places)
    if (insOf(board, p.id).length && !outsOf(board, p.id).length) row.set(p.id, last)
  const used = [...new Set(row.values())].sort((a, b) => a - b)
  for (const [id, v] of row) row.set(id, used.indexOf(v))
  return row}

/** Lane (left to right) of each place in its row. The main line, from the source to the
 *  deepest place along first visits, keeps lane 0 so it draws as one straight column. */
export function lanes(board: Board, row: Map<string, number>): Map<string, number> {
  const {parent} = walk(board)
  const r = (id: string) => row.get(id) ?? 0
  const sinks = board.places.filter(p => insOf(board, p.id).length && !outsOf(board, p.id).length)
  const pool = sinks.length ? sinks : board.places
  const end = pool.reduce<Place | undefined>((a, p) => !a || r(p.id) > r(a.id) ? p : a, undefined)
  const spine = new Set<string>()
  const taken = new Set<number>()
  for (let id = end?.id; id != null && !spine.has(id); id = parent.get(id))
    if (!taken.has(r(id))) { spine.add(id); taken.add(r(id)) }
  const lane = new Map<string, number>(), next = new Map<number, number>()
  for (const p of board.places) if (spine.has(p.id)) lane.set(p.id, 0)
  for (const p of board.places) if (!spine.has(p.id)) {
    const n = next.get(r(p.id)) ?? 1
    lane.set(p.id, n); next.set(r(p.id), n + 1)}
  return lane}

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;')
const sid = (kind: string, id: string) => `${kind}-${id.replace(/[^A-Za-z0-9_-]/g, '_')}`
const clip = (s: string, n: number) => s.length > n ? s.slice(0, n - 3) + '...' : s

const CIRCLE = 100, BOX_W = 220, CARD_H = 28, GAP_X = 90, GAP_Y = 90, TOP = 40, LEFT = 20, GUTTER = 100, LABEL = 120
const BAR_W = 56, BAR_H = 12, POST_W = 12, POST_H = 36

type Box = {x: number, y: number, w: number, h: number}
const overlaps = (a: Box, b: Box) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
const midX = (b: Box) => b.x + b.w / 2, midY = (b: Box) => b.y + b.h / 2
const r1 = (n: number) => Math.round(n)

export interface Layout {html: string, refs: Map<string, Ref>, ids: Map<string, string>}

/** The sketch markup for a board, drawn top to bottom; `ids` maps "kind:id" to the shape id. */
export function layoutBoard(board: Board, st: PanelState = emptyPanelState()): Layout {
  const refs = new Map<string, Ref>(), ids = new Map<string, string>()
  const name = (kind: Ref['kind'], id: string) => {
    const s = sid(kind, id); refs.set(s, {kind, id}); ids.set(`${kind}:${id}`, s); return s}
  const row = rows(board), lane = lanes(board, row)
  const nrow = Math.max(0, ...row.values()) + 1, nlane = Math.max(0, ...lane.values()) + 1
  const size = (p: Place) => {
    const n = board.cards.filter(c => c.place === p.id).length
    return isExpanded(p, st) ? {w: BOX_W, h: 32 + Math.max(1, n) * (CARD_H + 5)} : {w: CIRCLE, h: CIRCLE}}
  const laneW = Array.from({length: nlane}, (_, l) =>
    Math.max(CIRCLE, ...board.places.filter(p => lane.get(p.id) === l).map(p => size(p).w)))
  const rowH = Array.from({length: nrow}, (_, r) =>
    Math.max(CIRCLE, ...board.places.filter(p => row.get(p.id) === r).map(p => size(p).h)))
  const laneX = laneW.map((_, l) => LEFT + LABEL + GUTTER + laneW.slice(0, l).reduce((a, w) => a + w + GAP_X, 0))
  const rowY = rowH.map((_, r) => TOP + rowH.slice(0, r).reduce((a, h) => a + h + GAP_Y, 0))
  const gutL = LEFT + LABEL + GUTTER / 2, gutR = laneX[nlane - 1] + laneW[nlane - 1] + GUTTER / 2
  const box = new Map<string, Box>()
  for (const p of board.places) {
    const r = row.get(p.id)!, l = lane.get(p.id)!, s = size(p)
    box.set(p.id, {x: laneX[l] + (laneW[l] - s.w) / 2, y: rowY[r] + (rowH[r] - s.h) / 2, ...s})}

  const out: string[] = []
  for (const p of board.places) {
    const b = box.get(p.id)!, cards = board.cards.filter(c => c.place === p.id)
    const held = p.tokens ?? cards.length
    const over = p.limit != null && held > p.limit
    const count = p.limit != null ? `${held}/${p.limit}` : `${held}`
    const human = isHumanFocus(p)
    const common = `swarm-kind="place" swarm-ref="${esc(p.id)}" x="${b.x}" y="${b.y}" w="${b.w}" h="${b.h}"`
      + ` sc="${over ? '#c0392b' : human ? '#b9770e' : '#34495e'}" stroke-width="${over ? 3 : 1.5}"`
    if (!isExpanded(p, st)) {
      out.push(`<gs-node id="${name('place', p.id)}" ${common} shape-type="ellipse" fc="${human ? '#fdf2e0' : '#eef2f7'}"`
        + ` font-size="13" text="${esc(p.name)}: ${count}"></gs-node>`)
      continue}
    const kids = cards.map((c, i) => `<gs-node id="${name('card', c.id)}" swarm-kind="card" swarm-ref="${esc(c.id)}"`
      + ` x="${b.x + 4}" y="${b.y + 32 + i * (CARD_H + 5)}" w="${BOX_W - 8}" h="${CARD_H}" br="4" fc="#ffffff" sc="#7f8c8d" font-size="12"`
      + ` text="${esc(clip((c.number != null ? `#${c.number} ` : '') + c.title, 30))}"></gs-node>`)
    out.push(`<gs-node id="${name('place', p.id)}" ${common} shape-type="roundRect" br="14"`
      + ` fc="${human ? '#fdf2e0' : '#eef2f7'}" font-size="14" bold="1" text="${esc(p.name)} (${count})">${kids.join('')}</gs-node>`)}

  type Side = 'l' | 'r'
  type Route = {to: string, up: boolean, side: Side}
  type Plan = {t: Board['transitions'][number], ins: string[], rin: number, kind: 'down' | 'level' | 'side', cx: number,
    plain: string[], routes: Route[]}
  const sideOf = (id: string): Side => lane.get(id) === 0 ? 'l' : 'r'
  const avgX = (ids: string[]) => ids.reduce((a, id) => a + midX(box.get(id)!), 0) / ids.length
  const blocked = (cx: number, rin: number, id: string) => {
    const b = box.get(id)!, lo = Math.min(cx, midX(b)) - 6, hi = Math.max(cx, midX(b)) + 6
    const band = {x: lo, y: rowY[rin] + rowH[rin], w: hi - lo, h: b.y - (rowY[rin] + rowH[rin])}
    return board.places.some(p => p.id !== id && overlaps(box.get(p.id)!, band))}
  const plans: Plan[] = []
  for (const t of board.transitions) {
    const ins = t.from.filter(id => box.has(id)), outs = t.to.filter(id => box.has(id))
    if (!ins.length || !outs.length) continue
    const rin = Math.max(...ins.map(id => row.get(id)!))
    const down = outs.filter(id => row.get(id)! > rin), level = outs.filter(id => row.get(id) === rin)
    const kind = down.length ? 'down' : level.length ? 'level' : 'side'
    const cx = kind === 'side' ? 0 : avgX(kind === 'down' ? [...ins, ...down] : [...ins, ...level])
    const side: Side = ins.some(id => lane.get(id) === 0) ? 'l' : 'r'
    const plain: string[] = [], routes: Route[] = []
    for (const id of outs) {
      const r = row.get(id)!
      if (kind === 'side') routes.push({to: id, up: true, side})
      else if (r < rin) routes.push({to: id, up: true, side: sideOf(id)})
      else if (r > rin && blocked(cx, rin, id)) routes.push({to: id, up: false, side: sideOf(id)})
      else plain.push(id)}
    plans.push({t, ins, rin, kind, cx, plain, routes})}

  const trunk = new Map<string, number>(), count = {l: 0, r: 0}
  for (const outer of [false, true]) for (const pl of plans) if ((pl.kind === 'side') === outer) for (const rt of pl.routes) {
    const k = `${rt.side}:${rt.to}`
    if (!trunk.has(k)) trunk.set(k, count[rt.side]++)}
  const step = (sd: Side) => Math.min(14, (GUTTER / 2 - 8) / Math.max(1, count[sd] - 1))
  const trunkX = (rt: Route) => {
    const k = trunk.get(`${rt.side}:${rt.to}`)! * step(rt.side)
    return rt.side === 'l' ? gutL - k : gutR + k}

  const used: Box[] = []
  const free = (b: Box, dx: number, dy: number) => {
    while (used.some(u => overlaps(u, b)) || [...box.values()].some(u => overlaps(u, b))) { b.x += dx; b.y += dy }
    used.push(b); return b}
  const anchor = (p: Place, sd: Side, under: boolean) => isExpanded(p, st)
    ? {x: sd === 'l' ? 0.2 : 0.8, y: under ? 1 : 0}
    : {x: sd === 'l' ? 0.25 : 0.75, y: under ? 0.933 : 0.067}
  for (const {t, ins, rin, kind, cx, plain, routes} of plans) {
    const in0 = box.get(ins[0])!
    const bar = kind === 'down'
      ? free({x: r1(cx - BAR_W / 2), y: r1(rowY[rin] + rowH[rin] + GAP_Y / 2 - BAR_H / 2), w: BAR_W, h: BAR_H}, BAR_W + 12, 0)
      : kind === 'level'
        ? free({x: r1(cx - POST_W / 2), y: r1(midY(in0) - POST_H - 4), w: POST_W, h: POST_H}, 0, POST_H + 8)
        : free({x: r1(trunkX(routes[0]) - POST_W / 2), y: r1(midY(in0) - POST_H / 2), w: POST_W, h: POST_H}, 0, POST_H + 8)
    const s = name('step', t.id)
    let n = 0
    const edge = (attrs: string, arrow = true) => {
      const e = `${s}-e${n++}`; refs.set(e, {kind: 'step', id: t.id})
      out.push(`<gs-edge id="${e}" swarm-kind="step" swarm-ref="${esc(t.id)}" ${attrs} sc="#7f8c8d" arrow-state="${arrow ? 2 : 0}"></gs-edge>`)}
    out.push(`<gs-node id="${s}" swarm-kind="step" swarm-ref="${esc(t.id)}" x="${bar.x}" y="${bar.y}" w="${bar.w}" h="${bar.h}"`
      + ` fc="${t.human ? '#b9770e' : '#2c3e50'}" sc="#2c3e50"></gs-node>`)
    const spine = kind === 'down' && midX(bar) <= midX(box.get(ins[0])!) + 1 && lane.get(ins[0]) === 0
    const crossed = (sd: Side) => routes.some(rt => rt.side === sd) ? 14 : 0
    const [lx, ly, anchorAt] = kind === 'down'
      ? spine ? [bar.x - 8, midY(bar) + crossed('l'), 'end'] : [bar.x + bar.w + 8, midY(bar) + crossed('r'), 'start']
      : kind === 'level' ? [midX(bar), midY(bar) < midY(in0) ? bar.y - 8 : bar.y + bar.h + 12, 'middle']
      : trunkX(routes[0]) < gutL + 1 ? [bar.x - 8, midY(bar), 'end'] : [bar.x + bar.w + 8, midY(bar), 'start']
    const label = `${s}-label`
    refs.set(label, {kind: 'step', id: t.id})
    out.push(`<gs-text id="${label}" swarm-kind="step" swarm-ref="${esc(t.id)}" x="${r1(lx)}" y="${r1(ly)}" text="${esc(t.name)}"`
      + ` size="11" text-anchor="${anchorAt}" dominant-baseline="middle" fc="${t.human ? '#8a5a00' : '#1b1f24'}"></gs-text>`)
    for (const id of t.from) if (ids.has(`place:${id}`)) edge(`src="${ids.get(`place:${id}`)}" dst="${s}"`)
    for (const id of plain) edge(`src="${s}" dst="${ids.get(`place:${id}`)}"`)
    for (const rt of routes) {
      const p = board.places.find(x => x.id === rt.to)!, b = box.get(rt.to)!, r = row.get(rt.to)!, gx = trunkX(rt)
      const a = anchor(p, rt.side, rt.up), ex = b.x + a.x * b.w, ey = b.y + a.y * b.h
      const turn = rt.up ? rowY[r] + rowH[r] + GAP_Y / 4 : rowY[r] - GAP_Y / 4
      const pts: [number, number][] = kind === 'side'
        ? [[midX(bar), rt.up ? bar.y : bar.y + bar.h]]
        : [[rt.side === 'r' ? bar.x + bar.w : bar.x, midY(bar)]]
      if (pts[0][0] !== gx) pts.push([gx, pts[0][1]])
      pts.push([gx, turn], [ex, turn], [ex, ey])
      for (let i = 1; i < pts.length; i++) {
        const [x1, y1] = pts[i - 1], [x2, y2] = pts[i], last = i === pts.length - 1
        edge(`x1="${r1(x1)}" y1="${r1(y1)}" x2="${r1(x2)}" y2="${r1(y2)}"` + (last ? ` swarm-to="${esc(rt.to)}"` : ''), last)}}}
  const width = gutR + GUTTER / 2 + LABEL + LEFT, height = rowY[nrow - 1] + rowH[nrow - 1] + TOP
  const html = `<gs-deck><gs-card name="board"><gs-sketch name="swarm" bg="#ffffff" width="${r1(width)}" height="${r1(height)}">`
    + out.join('\n') + `</gs-sketch></gs-card></gs-deck>`
  return {html, refs, ids}}

/** The whole .gsd file for the drawing, as the VFS stores it. */
export const gsdFile = (body: string) =>
  `<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8">\n<title>swarm board</title>\n`
  + `<script type="module" src="gamesketchlib"></script>\n</head>\n<body>\n${body}\n</body>\n</html>\n`
