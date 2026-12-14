// The worker badge of a board card (tangentswarm #547). The server gives the marker
// (web/server/worker-index.mts): live while Claude runs in the card's window, parked when a
// parked session is recorded, "parked (found)" when nothing is recorded but the worktree has a
// Claude transcript (tangentswarm #592: it can be resumed; the tooltip gives the session id),
// dead when the window runs no Claude, nothing is recorded and there is no transcript.
// A window is never shown as live because it exists.

export interface WorkerMark { kind?: string; state?: string; window?: string; session?: string }
export interface Badge { cls: string; label: string; title: string }

export function workerBadge(w: WorkerMark | null | undefined): Badge | null {
  if (!w) return null;
  const window = w.window || '';
  if (w.kind === 'live') {
    const state = w.state || '';
    // tangentswarm #611: a Claude at its usage limit continues by itself at the reset
    const label = state === 'working' || state === 'idle' ? state : state === 'limit' ? 'usage limit' : 'live';
    return { cls: state, label, title: window };
  }
  if (w.kind === 'parked') return { cls: 'parked', label: 'parked', title: window };
  if (w.kind === 'found') {
    return {
      cls: 'parked', label: 'parked (found)',
      title: `${window}: no parked session is recorded; resume with: claude --resume ${w.session || ''}`.trim(),
    };
  }
  if (w.kind === 'dead') return { cls: 'dead', label: 'dead', title: `${window}: no Claude runs in this window, and its worktree has no transcript` };
  return null;
}
