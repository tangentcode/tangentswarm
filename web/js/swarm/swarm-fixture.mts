// In-memory stand-in for the Swarm status API, used until tangentswarm#24 answers.
// It mirrors the board places and the methodology steps; it adds no rules of its own.
import {actionsFor, actionTarget, type ActionRequest, type Snapshot, type SwarmSource} from './swarm-api.mjs'

export function fixtureSnapshot(): Snapshot {
  const places = [
    {id: 'triage', name: 'Triage', human: true},
    {id: 'backlog', name: 'Backlog'},
    {id: 'worker-slot', name: 'Worker slot', tokens: 2},
    {id: 'in-progress', name: 'In Progress'},
    {id: 'needs-input', name: 'Needs Input', human: true},
    {id: 'auto-review', name: 'Auto Review'},
    {id: 'pre-merge', name: 'Pre-Merge'},
    {id: 'merge-queue', name: 'Merge Queue'},
    {id: 'staging', name: 'Merging', limit: 1},
    {id: 'human-review', name: 'Human Review', human: true},
    {id: 'ready', name: 'Ready'},
    {id: 'done', name: 'Done'},
    {id: 'cancelled', name: 'Cancelled'}]
  const back = 'The card goes back to In Progress and the PR back to draft.'
  const transitions = [
    {id: 'approve', name: 'Triage: approve', from: ['triage'], to: ['backlog'], human: true,
      actions: [{id: 'approve', label: 'Approve', to: 'backlog'}], doc: 'A human, or the manager agent, approves the issue for the Backlog.'},
    {id: 'close', name: 'Close: not planned', from: ['triage'], to: ['cancelled'], human: true,
      actions: [{id: 'close', label: 'Close: not planned', to: 'cancelled'}], doc: 'The issue is closed as not planned.'},
    {id: 'launch', name: 'Launch', from: ['backlog', 'worker-slot'], to: ['in-progress'],
      doc: 'When a worker slot is free, the swarm starts a worker on the card, in its own worktree and draft PR.'},
    {id: 'ask', name: 'Ask', from: ['in-progress'], to: ['needs-input'], doc: 'The worker is blocked on a decision that only a human can make.'},
    {id: 'answer', name: 'Answer', from: ['needs-input'], to: ['in-progress'], human: true,
      actions: [{id: 'answer', label: 'Answer', to: 'in-progress'}], doc: 'A human answers the question and the worker continues.'},
    {id: 'mark-ready', name: 'Push, mark ready', from: ['in-progress'], to: ['auto-review'], doc: 'The worker pushes and marks the PR ready; that starts the Codex review.'},
    {id: 'codex-finding', name: 'Codex finding', from: ['auto-review'], to: ['in-progress'], doc: `Codex found a problem. ${back}`},
    {id: 'clean', name: 'Clean + post-check', from: ['auto-review'], to: ['pre-merge'],
      doc: 'The review is clean and the post-check passes. The Pre-Merge checks run on the PR.'},
    {id: 'pre-merge-pass', name: 'Pre-Merge checks pass', from: ['pre-merge'], to: ['merge-queue'],
      doc: 'Every check that needs no staging deploy passed, on many PRs at once. The PR waits in the Merge Queue for Merging.'},
    {id: 'pre-merge-fail', name: 'Pre-Merge fails', from: ['pre-merge'], to: ['in-progress'], doc: `A Pre-Merge check failed. ${back}`},
    {id: 'next-in-line', name: 'Next in line', from: ['merge-queue'], to: ['staging'],
      doc: 'Merging is free. The next PR in the Merge Queue goes to Merging, one at a time: fast-track first, then the earliest.'},
    {id: 'pre-merge-new-head', name: 'New head in Pre-Merge', from: ['pre-merge'], to: ['auto-review'],
      doc: 'A new commit on a PR in Pre-Merge. Codex and the post-check must see it again.'},
    {id: 'new-head', name: 'New head', from: ['merge-queue'], to: ['auto-review'],
      doc: 'A new commit on a waiting PR. Codex and the post-check must see it again.'},
    {id: 'gate-fail', name: 'Tests or gate fail', from: ['staging'], to: ['in-progress'], doc: `The tests or the staging gate failed. ${back}`},
    {id: 'gate-pass', name: 'Gate passes, no label', from: ['staging'], to: ['ready'], doc: 'The staging gate passes and the PR has no human-review label.'},
    {id: 'gate-pass-review', name: 'Gate passes, human-review label', from: ['staging'], to: ['human-review'],
      doc: 'The staging gate passes and the PR has the human-review label, so a human looks at it first.'},
    {id: 'human-approve', name: 'Human approves', from: ['human-review'], to: ['ready'], human: true, doc: 'The human moves the card to Ready.'},
    {id: 'human-reject', name: 'Human rejects', from: ['human-review'], to: ['in-progress'], human: true,
      doc: `The human comments and moves the card back. ${back}`},
    {id: 'send-back', name: 'Sent back', from: ['ready'], to: ['in-progress'], doc: `The manager agent sends the PR back. ${back}`},
    {id: 'merge', name: 'Merge', from: ['ready'], to: ['done', 'worker-slot'], doc: 'The manager agent merges the PR to main. The worker slot is free again.'}]
  const cards = [
    {id: 'c498', number: 498, title: 'Timeline zoom keys', place: 'triage', summary: 'Keyboard zoom for the timeline.'},
    {id: 'c497', number: 497, title: 'Audio ducking', place: 'triage', summary: 'Lower music under speech.'},
    {id: 'c480', number: 480, title: 'Renders retry', place: 'backlog'},
    {id: 'c479', number: 479, title: 'Outline search', place: 'backlog'},
    {id: 'c471', number: 471, title: 'swarm app: Petri-net control panel', place: 'in-progress'},
    {id: 'c483', number: 483, title: 'Select-open new', place: 'in-progress'},
    {id: 'c482', number: 482, title: 'Scratch New', place: 'needs-input', question: 'Keep the scratch file after Save As?'},
    {id: 'c481', number: 481, title: 'File tree search', place: 'auto-review'},
    {id: 'c490', number: 490, title: 'Card templates', place: 'staging'},
    {id: 'c477', number: 477, title: 'Reopen after waveform edit', place: 'human-review'},
    {id: 'c476', number: 476, title: 'Special type colors', place: 'ready'},
    {id: 'c470', number: 470, title: 'Anim line', place: 'done'},
    {id: 'c492', number: 492, title: 'Theme tokens', place: 'cancelled'}]
  const events = [
    {id: 'e1', at: '2026-11-14T14:02:00Z', kind: 'issue.opened', text: '#498 opened', handled: true, card: 'c498'},
    {id: 'e2', at: '2026-11-14T14:05:00Z', kind: 'agent.question', text: '#482 asks: keep the scratch file?', handled: true, card: 'c482'},
    {id: 'e3', at: '2026-11-14T14:09:00Z', kind: 'pr.review', text: 'Codex reviewed #481', handled: true, card: 'c481'},
    {id: 'e4', at: '2026-11-14T14:12:00Z', kind: 'agent.status', text: 'worker for #483 sent a status no rule handles', handled: false, card: 'c483'}]
  return {places, transitions, cards, events, lease: {holder: 'swarmbot', kind: 'bot', expires: '2026-11-14T15:00:00Z'}}}

export class FixtureSwarm implements SwarmSource {
  readonly live = false
  private seq = 0
  constructor(private snap: Snapshot = fixtureSnapshot(), private now = () => new Date().toISOString()) {}

  async load(): Promise<Snapshot> { return structuredClone(this.snap) }

  async act(req: ActionRequest): Promise<void> {
    const card = this.snap.cards.find(c => c.id === req.card)
    if (!card) throw new Error(`no card ${req.card}`)
    const hit = actionsFor(this.snap, card).find(a => a.action.id === req.action)
    if (!hit) throw new Error(`${req.action} is not allowed in ${card.place}`)
    const to = actionTarget(hit.action, card)
    if (!to) throw new Error(`${req.action}: card ${card.id} has no proposed place`)
    card.place = to
    delete card.proposed
    if (req.action === 'answer') delete card.question
    this.snap.events.push({id: `h${++this.seq}`, at: this.now(), kind: 'human.' + req.action,
      text: `${hit.action.label}: #${card.number ?? card.id}` + (req.answer ? ` - ${req.answer}` : ''), handled: true, card: card.id})}}
