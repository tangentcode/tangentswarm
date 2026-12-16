// The worker marker of each board card (tangentswarm #547).
//
// A tmux window is not a worker. Platform #735, #736, #782, #821 and #915 showed "live" on
// the board for 5 days while their windows ran a plain bash: the index called every window
// live. A worker is live only while Claude runs in its pane. The windows snapshot
// (dump_status.py) gives the class of each window: working, blocked, limit and idle are a Claude;
// shell and program are not.
//
//   live    Claude runs in the window of the card
//   parked  no Claude runs, and a parked session is recorded (it can be resumed)
//   found   no Claude runs and no parked session is recorded, but the worktree of the window
//           has a Claude transcript (tangentswarm #592): `claude --resume <session>` works
//           there, so the card can be resumed. dump_status.py gives the newest session of
//           each window with no Claude as found_session.
//   dead    no Claude runs in the window, no parked session is recorded, and the worktree
//           has no transcript: nothing can be resumed

export const CLAUDE_STATES = ['working', 'blocked', 'limit', 'idle'];  // limit: waits for its usage limit (#611)

export type Worker =
  | { kind: 'live' | 'dead'; state: string; window: string; pane: string }
  | { kind: 'found'; state: string; window: string; pane: string; session: string }
  | { kind: 'parked'; window: string; key: string; parked_at: number | null };

// A parked row stays the first source: it wins over a session found from a transcript.
// The Table view's worker icon (#639, src/worker-icon.ts) uses the same order.
export const RANK: Record<Worker['kind'], number> = { live: 4, parked: 3, found: 2, dead: 1 };
const SESSION_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// 'owner/repo#number' (lower case) -> the worker marker, from the windows snapshot with its
// ticket lookups (ticket_info on each window and parked row). The best marker of a card
// wins: live, then parked, then found, then dead. Of two of the same kind, the first one stays.
export function workerIndex(data: any): Map<string, Worker> {
  const idx = new Map<string, Worker>();
  const add = (repo: string, n: number, v: Worker) => {
    if (!repo || !n) return;
    const k = `${repo.toLowerCase()}#${n}`;
    const old = idx.get(k);
    if (!old || RANK[v.kind] > RANK[old.kind]) idx.set(k, v);
  };
  for (const w of (data && data.windows) || []) {
    const t = w.ticket_info || {};
    const session = typeof w.found_session === 'string' && SESSION_RE.test(w.found_session) ? w.found_session : '';
    const v: Worker = CLAUDE_STATES.includes(w.state)
      ? { kind: 'live', state: w.state, window: w.name, pane: w.pane }
      : session
        ? { kind: 'found', state: w.state, window: w.name, pane: w.pane, session }
        : { kind: 'dead', state: w.state, window: w.name, pane: w.pane };
    add(t.repo, t.number, v);
    if (t.pr) add(t.repo, t.pr.number, v);
  }
  for (const r of (data && data.parked) || []) {
    const t = r.ticket_info || {};
    const v: Worker = { kind: 'parked', window: r.name, key: r.key, parked_at: r.parked_at };
    add(t.repo, t.number, v);
    if (t.pr) add(t.repo, t.pr.number, v);
  }
  return idx;
}
