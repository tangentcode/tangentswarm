// The launcher status at the top of the page (tangentswarm #904): can the launcher start a worker
// now, and which launches does it hold, and why. It is one short text, "<N>/<M> active", in the
// color of the headroom (#962); the tooltip has the numbers behind it.
//
// The data is `launcher` of the windows snapshot (tangentswarm/launchstatus.py):
//   {headroom: {free, why, live, cap, queued, load, cpus, load_max} or null,
//    held: [{repo, issue, title, kind, state, reason, why, not_before (unix s), held_at}] or null,
//    error}
// headroom or held is null when the server could not read it: the page says "unknown" then.
// This file is plain data and strings, so it is tested in node.
import { agentsLine, type Capacity } from './capacity.ts';
import { fmtDayTime } from './display-tz.ts';

export interface Headroom {
  free: number;
  why?: string;
  live?: number | null;
  cap?: number | null;
  queued?: number | null;
  load?: number | null;
  cpus?: number | null;
  load_max?: number | null;
}
export interface HeldLaunch {
  repo: string;
  issue: number;
  title?: string;
  kind?: string;                // 'issue' | 'pr'
  state?: string;               // 'backoff' | 'gate' | 'starting' | 'next'
  reason?: string;              // what holds it now
  why?: string;                 // the reason of its last hold
  not_before?: number | null;
  held_at?: number | null;
}
export interface Launcher {
  headroom?: Headroom | null;
  held?: HeldLaunch[] | null;
  error?: string;
}
export interface LaunchIndicator {
  text: string;
  cls: 'ls-ok' | 'ls-no' | 'ls-unknown';
  title: string;
}

const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

// Why no worker can start, in one or two words. The tooltip has the full reason of the gate.
function limitWord(h: Headroom): string {
  if (num(h.live) && num(h.cap) && h.live + (h.queued || 0) >= h.cap) return 'full';
  // launchstatus.short_why: a hold of the load starts so; "worker memory or 5-minute load" is the memory.
  return /^(5-minute )?load /.test(h.why || '') ? 'load-limited' : 'no free start';
}

// The active workers and their cap (capacity.ts), in the color of the launcher headroom.
// null: an older server, or no snapshot yet: nothing is shown.
export function launchIndicator(l: Launcher | null | undefined, cap?: Capacity | null): LaunchIndicator | null {
  const has = !!l && typeof l === 'object';
  const active = agentsLine(cap);
  if (!has) return active ? { text: active, cls: 'ls-unknown', title: 'the counted Claudes of the swarm and their cap' } : null;
  const h = l.headroom;
  let text = active || (h && num(h.live) && num(h.cap) ? `${h.live}/${h.cap} active` : 'active: unknown');
  let cls: LaunchIndicator['cls'] = 'ls-unknown';
  const tip: string[] = [];
  if (h && num(h.free)) {
    const free = h.free > 0;
    if (!free) text += ` (${limitWord(h)})`;
    cls = free ? 'ls-ok' : 'ls-no';
    tip.push(free ? `The launcher can start ${h.free} more ${h.free === 1 ? 'worker' : 'workers'} now`
      : `The launcher cannot start a worker now${h.why ? `: ${h.why}` : ''}`);
    if (num(h.live) && num(h.cap)) tip.push(`${h.live} of ${h.cap} workers live`);
    if (h.queued) tip.push(`${h.queued} queued to start`);
    if (num(h.load) && num(h.load_max)) {
      tip.push(`load ${h.load.toFixed(1)}${num(h.cpus) ? ` on ${h.cpus} cores` : ''}, holds at ${h.load_max.toFixed(1)}`);
    }
  } else {
    text += ' (launcher: unknown)';
  }
  if (!Array.isArray(l.held)) text += ' (held launches: unknown)';
  if (l.error) tip.push(l.error);
  return { text, cls, title: tip.join('; ') };
}

// The reason of a held launch, with the end of its backoff in the display time zone.
export function heldReason(r: HeldLaunch): string {
  const reason = r.reason || r.why || 'held';
  return num(r.not_before) ? `${reason} until ${fmtDayTime(r.not_before * 1000)}` : reason;
}

function refHtml(r: HeldLaunch): string {
  const name = `${r.repo.split('/').pop()}#${r.issue}`;
  const tip = [r.title, r.why && `last hold: ${r.why}`, num(r.held_at) && `held since ${fmtDayTime(r.held_at * 1000)}`]
    .filter(Boolean).join('\n');
  const path = r.kind === 'pr' ? 'pull' : 'issues';
  return `<a href="https://github.com/${esc(r.repo)}/${path}/${esc(r.issue)}" target="_blank" rel="noopener" title="${esc(tip)}">${esc(name)}</a>`;
}

// The line below the header: the held launches, one group for each reason. '' when none is held.
export function heldHtml(l: Launcher | null | undefined): string {
  const held = l && typeof l === 'object' && Array.isArray(l.held) ? l.held : [];
  const groups = new Map<string, HeldLaunch[]>();
  for (const r of held) {
    const key = heldReason(r);
    groups.set(key, [...(groups.get(key) || []), r]);
  }
  return [...groups].map(([reason, rows]) =>
    `<span class="lh-group">Held: ${rows.map(refHtml).join(', ')} <span class="lh-reason">${esc(reason)}</span></span>`).join('');
}
