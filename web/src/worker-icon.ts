// The worker status icon of a Table row and of a board card (tangentswarm #639).
//
// Each row that is not done has a small round button. Its look says the state of the swarm
// worker of the ticket: no worker yet, working, idle, at its usage limit, blocked on a menu,
// needs input, parked, or a window with no Claude. The tooltip says that state. The shape is the
// life of the agent (#894, style.css): a disk is a live agent, a ring is an agent that ran before
// and does not run now, and a thin gray X is a ticket that never had an agent. The color of a disk
// or a ring is the workflow status of the ticket (#917, status-tone.ts): of its PR, else its own.
// A click opens the worker popup of the Windows view (main.ts: the same modal, the same /status/api/pane and parked-screen
// endpoints, the same WebSocket pane push). With no worker the popup says so, and it shows the
// live screen as soon as a worker starts.
//
// The worker of a ticket comes from the windows snapshot (the windows push) through the same
// index as the worker badge of the board cards (server/worker-index.mts). A row is the issue
// and its linked PRs: the best worker of any of them is the worker of the row.
// This file is plain data and strings, so it is tested in node.
import { statusTone } from './status-tone.ts';
import { beats, isInteractive, workerIndex, type Worker } from '../server/worker-index.mts';

export type Index = Map<string, Worker>;
export type IconState = { cls: string; label: string };
export type Target = { mode: 'pane' | 'parked'; id: string } | null;

const NEEDS_INPUT = 'needs input';
const PANE_RE = /^%\d+$/;

// The worker index of a windows snapshot ('owner/repo#n' in lower case -> worker).
export const workersOf = (windows: unknown): Index => workerIndex(windows);

// The ref of a ticket, the key of the index: 'owner/repo#n' in lower case ('' with no number).
export const refOf = (repo: string | undefined, n: number | null | undefined): string =>
  (repo && n ? `${repo}#${n}`.toLowerCase() : '');

// The best worker of the refs: live, then parked, then found, then dead. A tie keeps the first.
export function bestWorker(idx: Index | null | undefined, refs: string[]): Worker | null {
  let best: Worker | null = null;
  for (const r of refs) {
    const w = idx ? idx.get(r.toLowerCase()) : undefined;
    if (w && (!best || beats(w, best))) best = w;
  }
  return best;
}

// An interactive session (#895): a disk while its agent runs, a ring when none runs. It is blue
// when it has no ticket (#917).
const LIVE_WORDS: Record<string, string> = {
  working: 'working', idle: 'idle at prompt', limit: 'waits for its usage limit to reset',
  blocked: 'blocked on a screen that needs attention',
};

// The state of the icon. idx null: the windows snapshot is not loaded yet, so the state is not
// known. needsInput: the ticket's card (or a linked PR) is in Needs Input; a live Claude still
// shows its own state, because that is what the screen shows.
export function iconState(idx: Index | null | undefined, refs: string[], needsInput = false): IconState {
  if (!idx) return { cls: 'unknown', label: 'worker: state not loaded yet' };
  const w = bestWorker(idx, refs);
  if (w && w.kind === 'live') {
    const s = w.state;
    if (isInteractive(w)) return { cls: 'user', label: `interactive session: ${LIVE_WORDS[s] || 'live'} (${w.window})` };
    if (s === 'working') return { cls: 'working', label: `worker: working (${w.window})` };
    if (s === 'idle') return { cls: 'idle', label: `worker: idle at prompt (${w.window})` };
    if (s === 'limit') return { cls: 'limit', label: `worker: waits for its usage limit to reset (${w.window})` };
    if (s === 'blocked') return { cls: 'blocked', label: `worker: blocked on a screen that needs attention (${w.window})` };
    return { cls: 'idle', label: `worker: live (${w.window})` };
  }
  // A ring, also with no worker in the snapshot: an agent ran before, because it asked the question.
  if (needsInput) return { cls: 'input', label: `worker: needs input${w ? ` (${w.window})` : ''}` };
  if (!w) return { cls: 'none', label: 'worker: no worker yet' };
  if (w.kind === 'parked') return { cls: 'parked', label: `worker: parked (${w.window})` };
  if (isInteractive(w)) return { cls: 'user-off', label: `interactive session: no agent runs now (${w.window})` };
  if (w.kind === 'found') return { cls: 'parked', label: `worker: parked, found from its transcript (${w.window})` };
  return { cls: 'dead', label: `worker: no Claude runs in its window (${w.window})` };
}

// What the popup shows for a worker: its live pane, the saved screen of a parked worker, or
// nothing (null: no worker yet). A window with no Claude still has a pane to show.
export function workerTarget(w: Worker | null | undefined): Target {
  if (!w) return null;
  if (w.kind === 'parked') return w.key ? { mode: 'parked', id: w.key } : null;
  return PANE_RE.test(w.pane || '') ? { mode: 'pane', id: w.pane } : null;
}
export const targetKey = (t: Target): string => (t ? `${t.mode}:${t.id}` : '');

// The target of a worker popup for a ticket (refs, space-separated as the view id holds them)
// on a new snapshot, and whether it differs from the target the popup shows now. It changes
// when a worker starts (none -> its pane), parks (pane -> saved screen) or moves to a new pane.
export function retarget(idx: Index | null | undefined, refs: string, shown: Target): { target: Target; changed: boolean } {
  const target = workerTarget(bestWorker(idx, refs.split(' ').filter(Boolean)));
  return { target, changed: targetKey(target) !== targetKey(shown) };
}

export const isNeedsInput = (column: string | undefined): boolean => (column || '').trim().toLowerCase() === NEEDS_INPUT;

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

// The icon button. refs: the ticket and its linked PRs. label: the title of the popup.
// main.ts paints it again in place on each windows push (paintIcons), so it stays live
// between two board pushes. status: the workflow status of the ticket (#917), its color; null when
// there is no ticket. A status with no tone (Backlog, Inbox, ...) gives data-tone="": muted.
export function iconHtml(refs: string[], label: string, needsInput: boolean, idx: Index | null | undefined, status: string | null): string {
  const s = iconState(idx, refs, needsInput);
  const tip = `${s.label}. Click to see its screen.`;
  return `<button type="button" class="wicon w-${esc(s.cls)}" data-wrefs="${esc(refs.join(' '))}"${status === null ? '' : ` data-tone="${statusTone(status)}"`}`
    + `${needsInput ? ' data-winput="1"' : ''} data-wlabel="${esc(label)}" title="${esc(tip)}" aria-label="${esc(tip)}"></button>`;
}

// The refs of an icon button.
export const iconRefs = (el: { dataset: Record<string, string | undefined> }): string[] =>
  (el.dataset.wrefs || '').split(' ').filter(Boolean);

// Paint every icon under root with the state of idx. The color (data-tone) is of the board data, so
// it stays until the next board push draws the icon again.
export function paintIcons(root: ParentNode, idx: Index | null | undefined): void {
  for (const el of Array.from(root.querySelectorAll<HTMLElement>('button.wicon'))) {
    const s = iconState(idx, iconRefs(el), el.dataset.winput === '1');
    const tip = `${s.label}. Click to see its screen.`;
    el.className = `wicon w-${s.cls}`;
    el.title = tip;
    el.setAttribute('aria-label', tip);
  }
}

const key = (cls: string, tone?: string): string => `<span class="wicon w-${cls}"${tone ? ` data-tone="${tone}"` : ''}></span>`;
export const ICON_LEGEND = `<span class="k">worker, in the color of the PR's column, else the issue's: ${key('working', 'active')} its agent runs (click for its screen) ${key('parked', 'active')} it ran before, and does not run now</span>`
  + `<span class="k">${key('none')} worker never started</span>`
  + `<span class="k">${key('user')}${key('user-off')} interactive session with no ticket: agent runs, no agent runs now</span>`;
