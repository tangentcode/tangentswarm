// The worker badge of a board card (tangentswarm #547). The server gives the marker
// (web/server/worker-index.mts): live while Claude runs in the card's window, parked when a
// parked session is recorded, dead when the window runs no Claude and nothing is recorded.
// A window is never shown as live because it exists.

export interface WorkerMark { kind?: string; state?: string; window?: string }
export interface Badge { cls: string; label: string; title: string }

export function workerBadge(w: WorkerMark | null | undefined): Badge | null {
  if (!w) return null;
  const window = w.window || '';
  if (w.kind === 'live') {
    const state = w.state || '';
    return { cls: state, label: state === 'working' || state === 'idle' ? state : 'live', title: window };
  }
  if (w.kind === 'parked') return { cls: 'parked', label: 'parked', title: window };
  if (w.kind === 'dead') return { cls: 'dead', label: 'dead', title: `${window}: no Claude runs in this window` };
  return null;
}
