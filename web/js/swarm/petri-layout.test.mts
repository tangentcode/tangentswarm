// Tests for the swarm board layout: shape kinds, nesting, rows top to bottom, side routes, limits and panel state.
import {describe, it, expect} from 'vitest'
import {emptyPanelState, gsdFile, isExpanded, lanes, layoutBoard, rows, toggled} from './petri-layout.mjs'
import {fixtureSnapshot} from './swarm-fixture.mjs'
import type {Board} from './swarm-api.mjs'

const parse = (html: string) => new DOMParser().parseFromString(`<body>${html}</body>`, 'text/html').body
const shape = (b: HTMLElement, kind: string, ref: string) => b.querySelector(`[swarm-kind="${kind}"][swarm-ref="${ref}"]`)!

describe('layoutBoard', () => {
  const snap = fixtureSnapshot()

  it('draws human-focus places as round boxes with nested cards and the others as circles with a count', () => {
    const b = parse(layoutBoard(snap).html)
    for (const id of ['triage', 'needs-input', 'human-review']) {
      const p = shape(b, 'place', id)
      expect(p.getAttribute('shape-type')).toBe('roundRect')
      const nested = [...p.querySelectorAll(':scope > [swarm-kind="card"]')].map(c => c.getAttribute('swarm-ref'))
      expect(nested).toEqual(snap.cards.filter(c => c.place === id).map(c => c.id))}
    const backlog = shape(b, 'place', 'backlog')
    expect(backlog.getAttribute('shape-type')).toBe('ellipse')
    expect(backlog.getAttribute('text')).toBe('Backlog: 2')
    expect(backlog.querySelector('[swarm-kind="card"]')).toBeNull()})

  it('shows the Staging limit, marks a place over its limit, and counts worker slots as tokens', () => {
    const at = parse(layoutBoard(snap).html)
    expect(shape(at, 'place', 'staging').getAttribute('text')).toBe('Merging: 1/1')
    expect(shape(at, 'place', 'worker-slot').getAttribute('text')).toBe('Worker slot: 2')
    const over = structuredClone(snap)
    over.cards.push({id: 'x1', title: 'a', place: 'staging'})
    const p = shape(parse(layoutBoard(over).html), 'place', 'staging')
    expect(p.getAttribute('text')).toBe('Merging: 2/1')
    expect(p.getAttribute('sc')).toBe('#c0392b')})

  it('draws every step with an edge from each input place and to each output place', () => {
    const {html, ids} = layoutBoard(snap)
    const b = parse(html)
    for (const t of snap.transitions) {
      const s = ids.get(`step:${t.id}`)!
      expect(shape(b, 'step', t.id).id).toBe(s)
      for (const f of t.from) expect(b.querySelector(`gs-edge[src="${ids.get(`place:${f}`)}"][dst="${s}"]`)).not.toBeNull()
      for (const o of t.to) expect(b.querySelector(`gs-edge[src="${s}"][dst="${ids.get(`place:${o}`)}"]`)
        ?? b.querySelector(`gs-edge[swarm-ref="${t.id}"][swarm-to="${o}"][arrow-state="2"]`)).not.toBeNull()}})

  it('maps every shape id back to its place, card or step', () => {
    const {html, refs} = layoutBoard(snap)
    const b = parse(html)
    for (const el of b.querySelectorAll('[swarm-kind]'))
      expect(refs.get(el.id)).toEqual({kind: el.getAttribute('swarm-kind'), id: el.getAttribute('swarm-ref')})})

  it('escapes card text and keeps odd ids valid', () => {
    const board: Board = {places: [{id: 'a b', name: 'A "x" <y>'}], transitions: [],
      cards: [{id: 'c&1', title: '<b>"hi"</b>', place: 'a b'}]}
    const st = {open: ['a b'], shut: []}
    const {html, ids} = layoutBoard(board, st)
    const b = parse(html)
    expect(ids.get('place:a b')).toBe('place-a_b')
    expect(b.querySelector('#place-a_b')!.getAttribute('text')).toBe('A "x" <y> (1)')
    expect(b.querySelector('#card-c_1')!.getAttribute('text')).toBe('<b>"hi"</b>')
    expect(b.querySelector('b')).toBeNull()})

  it('wraps the drawing as a .gsd file', () => {
    const f = gsdFile(layoutBoard(snap).html)
    expect(f).toMatch(/^<!DOCTYPE html>/)
    expect(parse(f).querySelector('gs-deck > gs-card > gs-sketch')).not.toBeNull()})})

const num = (el: Element, a: string) => Number(el.getAttribute(a))
const boxOf = (el: Element) => ({x: num(el, 'x'), y: num(el, 'y'), w: num(el, 'w'), h: num(el, 'h')})
const t = (id: string, from: string[], to: string[]) => ({id, name: id, from, to, doc: ''})
const places = (...ids: string[]) => ids.map(id => ({id, name: id}))

describe('rows', () => {
  it('draws the demo net top to bottom as in the mockup', () => {
    const r = rows(fixtureSnapshot())
    expect(Object.fromEntries(r)).toEqual({triage: 0, backlog: 1, 'worker-slot': 1, 'in-progress': 2, 'needs-input': 2,
      'auto-review': 3, 'pre-merge': 4, 'merge-queue': 5, staging: 6, 'human-review': 7, ready: 8, done: 9, cancelled: 9})})

  it('puts the sources in the top row and the sinks in the bottom row', () => {
    for (const b of [fixtureSnapshot(), {places: places('a', 's', 'x', 'y', 'end', 'early'), cards: [],
      transitions: [t('1', ['a'], ['x']), t('2', ['x'], ['y']), t('3', ['y'], ['end']), t('4', ['s'], ['y']), t('5', ['a'], ['early'])]}]) {
      const r = rows(b), last = Math.max(...r.values())
      for (const p of b.places) {
        if (!b.transitions.some(s => s.to.includes(p.id))) expect([p.id, r.get(p.id)]).toEqual([p.id, 0])
        else if (!b.transitions.some(s => s.from.includes(p.id))) expect([p.id, r.get(p.id)]).toEqual([p.id, last])}}})

  it('puts a place reached two ways below both ways in', () => {
    const r = rows({places: places('s', 'h', 'r'), cards: [], transitions: [t('1', ['s'], ['h']), t('2', ['s'], ['r']), t('3', ['h'], ['r'])]})
    expect([r.get('s'), r.get('h'), r.get('r')]).toEqual([0, 1, 2])})

  it('starts a loop that no source reaches at row 0, and copes with a board that is all loop', () => {
    const c = rows({places: places('a', 'b', 'z'), cards: [], transitions: [t('t', ['a'], ['b']), t('u', ['b'], ['a'])]})
    expect([c.get('a'), c.get('b'), c.get('z')]).toEqual([0, 1, 0])
    const loop = rows({places: places('a', 'b'), cards: [], transitions: [t('t', ['a'], ['b']), t('u', ['b'], ['a'])]})
    expect([loop.get('a'), loop.get('b')]).toEqual([0, 1])})

  it('lifts only a recycled place to the step it feeds, not a plain join', () => {
    const join = rows({places: places('s', 'x', 'y', 'e'), cards: [], transitions: [t('1', ['s'], ['x']), t('2', ['x'], ['y']), t('j', ['y', 's'], ['e'])]})
    expect([join.get('s'), join.get('y'), join.get('e')]).toEqual([0, 2, 3])
    const slot = rows({places: places('q', 'slot', 'w', 'e'), cards: [], transitions: [t('go', ['q', 'slot'], ['w']), t('end', ['w'], ['e', 'slot'])]})
    expect([slot.get('q'), slot.get('slot'), slot.get('w'), slot.get('e')]).toEqual([0, 0, 1, 2])})

  it('closes up empty rows and never puts two places of one row in the same lane', () => {
    const b = {places: places('a', 'slot', 'w', 'x', 'e'), cards: [],
      transitions: [t('go', ['a', 'slot'], ['w']), t('on', ['w'], ['x']), t('end', ['x'], ['e', 'slot'])]}
    const r = rows(b), l = lanes(b, r)
    expect([...new Set(r.values())].sort()).toEqual([0, 1, 2, 3])
    const seen = new Set(b.places.map(p => `${r.get(p.id)}:${l.get(p.id)}`))
    expect(seen.size).toBe(b.places.length)})

  it('keeps the main line in lane 0 and spreads the other places of a row to the right', () => {
    const b = fixtureSnapshot(), l = lanes(b, rows(b))
    for (const id of ['triage', 'backlog', 'in-progress', 'auto-review', 'merge-queue', 'staging', 'ready', 'done']) expect([id, l.get(id)]).toEqual([id, 0])
    for (const id of ['worker-slot', 'needs-input', 'human-review', 'cancelled']) expect(l.get(id)).toBeGreaterThan(0)})})

describe('portrait drawing', () => {
  const snap = fixtureSnapshot()
  const b = parse(layoutBoard(snap).html)
  const step = (id: string) => boxOf(shape(b, 'step', id))
  const place = (id: string) => boxOf(shape(b, 'place', id))
  const cx = (x: {x: number, w: number}) => x.x + x.w / 2

  it('has no step above all of its input places', () => {
    for (const s of snap.transitions)
      expect([s.id, step(s.id).y >= Math.min(...s.from.map(id => place(id).y))]).toEqual([s.id, true])})

  it('draws the main line as one straight column of horizontal bars', () => {
    const spine = cx(place('triage'))
    for (const id of ['backlog', 'in-progress', 'auto-review', 'staging', 'ready', 'done']) expect(cx(place(id))).toBe(spine)
    for (const id of ['mark-ready', 'clean', 'gate-pass', 'merge']) {
      const s = step(id)
      expect(s.w).toBeGreaterThan(s.h)
      expect([id, cx(s)]).toEqual([id, spine])}
    for (const [a, z] of [['triage', 'backlog'], ['backlog', 'in-progress'], ['in-progress', 'auto-review'], ['auto-review', 'staging'], ['human-review', 'ready'], ['ready', 'done']])
      expect(place(z).y).toBeGreaterThan(place(a).y + place(a).h)})

  it('sends the steps back to In Progress down the side, not up through the middle', () => {
    const all = snap.places.map(p => place(p.id))
    const left = Math.min(...all.map(p => p.x)), right = Math.max(...all.map(p => p.x + p.w))
    for (const id of ['codex-finding', 'gate-fail', 'human-reject', 'send-back']) {
      const s = step(id)
      expect([id, s.x + s.w <= left || s.x >= right]).toEqual([id, true])
      expect(b.querySelector(`gs-edge[swarm-ref="${id}"][swarm-to="in-progress"][arrow-state="2"]`)).not.toBeNull()
      const up = [...b.querySelectorAll(`gs-edge[swarm-ref="${id}"][x1]`)].find(e => num(e, 'x1') === num(e, 'x2') && num(e, 'y2') < num(e, 'y1'))!
      expect(num(up, 'x1')).toBe(cx(s))}
    expect(step('codex-finding').x).toBeLessThan(left)
    expect(step('human-reject').x).toBeGreaterThan(right)})

  it('routes a long arc around the places in its way, and keeps a clear one straight', () => {
    expect(b.querySelector('gs-edge[swarm-ref="close"][swarm-to="cancelled"]')).not.toBeNull()
    expect(b.querySelector('gs-edge[swarm-ref="merge"][swarm-to="worker-slot"]')).not.toBeNull()
    expect(b.querySelector('gs-edge[src="step-gate-pass"][dst="place-ready"]')).not.toBeNull()
    expect(b.querySelector('gs-edge[src="step-ask"][dst="place-needs-input"]')).not.toBeNull()
    expect(b.querySelector('gs-edge[src="step-merge"][dst="place-done"]')).not.toBeNull()})

  it('runs no routed segment through a place, keeps a trunk for each target, and puts side steps outermost so their names cross no trunk', () => {
    for (const e of b.querySelectorAll('gs-edge[x1]')) {
      const x1 = num(e, 'x1'), x2 = num(e, 'x2'), y1 = num(e, 'y1'), y2 = num(e, 'y2')
      const seg = {x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1), h: Math.abs(y2 - y1)}
      for (const p of snap.places) {
        if (e.getAttribute('swarm-to') === p.id) continue
        const q = place(p.id)
        const hit = seg.x < q.x + q.w && q.x < seg.x + seg.w && seg.y < q.y + q.h && q.y < seg.y + seg.h
        expect([e.id, p.id, hit]).toEqual([e.id, p.id, false])}}
    const xs = (id: string, to: string) => {
      const e = b.querySelector(`gs-edge[swarm-ref="${id}"][swarm-to="${to}"]`)!
      return [...b.querySelectorAll(`gs-edge[swarm-ref="${id}"][x1]`)].filter(s => num(s, 'x1') === num(s, 'x2') && s !== e).map(s => num(s, 'x1'))[0]}
    expect(xs('codex-finding', 'in-progress')).toBe(xs('send-back', 'in-progress'))
    expect(new Set([xs('close', 'cancelled'), xs('human-reject', 'in-progress'), xs('merge', 'worker-slot')]).size).toBe(3)
    expect(xs('human-reject', 'in-progress')).toBeGreaterThan(Math.max(xs('close', 'cancelled'), xs('merge', 'worker-slot')))})

  it('names every step beside its bar, and a click on the name selects the step', () => {
    const {html, refs} = layoutBoard(snap)
    const d = parse(html)
    for (const s of snap.transitions) {
      const l = d.querySelector(`gs-text#step-${s.id}-label`)!
      expect(l.getAttribute('text')).toBe(s.name)
      expect(refs.get(l.id)).toEqual({kind: 'step', id: s.id})
      const bar = step(s.id), x = num(l, 'x'), y = num(l, 'y')
      expect(Math.abs(y - (bar.y + bar.h / 2))).toBeLessThan(40)
      expect(Math.min(Math.abs(x - bar.x), Math.abs(x - bar.x - bar.w), Math.abs(x - cx(bar)))).toBeLessThan(10)}})

  it('gives each step its own spot', () => {
    const ss = snap.transitions.map(s => step(s.id))
    for (let i = 0; i < ss.length; i++) for (let j = i + 1; j < ss.length; j++) {
      const p = ss[i], q = ss[j]
      expect(p.x < q.x + q.w && q.x < p.x + p.w && p.y < q.y + q.h && q.y < p.y + p.h).toBe(false)}})

  it('pushes the rows below down when a place expands', () => {
    const big = structuredClone(snap)
    for (let i = 0; i < 6; i++) big.cards.push({id: `b${i}`, title: `b${i}`, place: 'backlog'})
    const open = parse(layoutBoard(big, {open: ['backlog'], shut: []}).html)
    const bl = boxOf(shape(open, 'place', 'backlog')), ip = boxOf(shape(open, 'place', 'in-progress'))
    expect(bl.h).toBeGreaterThan(200)
    expect(ip.y).toBeGreaterThan(bl.y + bl.h)
    expect(ip.y - place('in-progress').y).toBeGreaterThan(100)})})

describe('demo fixture', () => {
  it('has every place and step of the staging-first flow, and no Inbox, Discuss or Active', () => {
    const s = fixtureSnapshot()
    expect(s.places.map(p => p.name).sort()).toEqual(['Auto Review', 'Backlog', 'Cancelled', 'Done', 'Human Review',
      'In Progress', 'Merge Queue', 'Merging', 'Needs Input', 'Pre-Merge', 'Ready', 'Triage', 'Worker slot'])
    const arcs = s.transitions.map(x => `${x.id}: ${x.from.join('+')} -> ${x.to.join('+')}`)
    expect(arcs).toEqual([
      'approve: triage -> backlog',
      'close: triage -> cancelled',
      'launch: backlog+worker-slot -> in-progress',
      'ask: in-progress -> needs-input',
      'answer: needs-input -> in-progress',
      'mark-ready: in-progress -> auto-review',
      'codex-finding: auto-review -> in-progress',
      'clean: auto-review -> pre-merge',
      'pre-merge-pass: pre-merge -> merge-queue',
      'pre-merge-fail: pre-merge -> in-progress',
      'next-in-line: merge-queue -> staging',
      'pre-merge-new-head: pre-merge -> auto-review',
      'new-head: merge-queue -> auto-review',
      'gate-fail: staging -> in-progress',
      'gate-pass: staging -> ready',
      'gate-pass-review: staging -> human-review',
      'human-approve: human-review -> ready',
      'human-reject: human-review -> in-progress',
      'send-back: ready -> in-progress',
      'merge: ready -> done+worker-slot'])
    expect(s.places.find(p => p.id === 'staging')!.limit).toBe(1)
    expect(s.places.find(p => p.id === 'human-review')!.limit).toBeUndefined()
    for (const c of s.cards) expect(s.places.some(p => p.id === c.place)).toBe(true)})})

describe('panel state', () => {
  const triage = {id: 'triage', name: 'Triage', human: true}, backlog = {id: 'backlog', name: 'Backlog'}
  it('expands human-focus places by default, also by name when the API sends no flag', () => {
    const st = emptyPanelState()
    expect(isExpanded(triage, st)).toBe(true)
    expect(isExpanded({id: 'n', name: 'Needs Input'}, st)).toBe(true)
    expect(isExpanded(backlog, st)).toBe(false)})
  it('toggles either way and back', () => {
    let st = toggled(backlog, emptyPanelState())
    expect(isExpanded(backlog, st)).toBe(true)
    st = toggled(backlog, st)
    expect(st).toEqual({open: [], shut: ['backlog']})
    st = toggled(triage, st)
    expect(isExpanded(triage, st)).toBe(false)
    expect(isExpanded(triage, toggled(triage, st))).toBe(true)})})
