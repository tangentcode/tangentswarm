// The worker marker of each board card (tangentswarm #547).
//
// A tmux window is not a worker. Platform #735, #736, #782, #821 and #915 showed "live" on
// the board for 5 days while their windows ran a plain bash: the index called every window
// live. A worker is live only while Claude runs in its pane. The windows snapshot
// (dump_status.py) gives the class of each window: working, blocked and idle are a Claude;
// shell and program are not.
//
//   live    Claude runs in the window of the card
//   parked  no Claude runs, and a parked session is recorded (it can be resumed)
//   dead    no Claude runs in the window, and no parked session is recorded

export const CLAUDE_STATES = ['working', 'blocked', 'idle'];

export type Worker =
  | { kind: 'live' | 'dead'; state: string; window: string; pane: string }
  | { kind: 'parked'; window: string; key: string; parked_at: number | null };

const RANK = { live: 3, parked: 2, dead: 1 };

// 'owner/repo#number' (lower case) -> the worker marker, from the windows snapshot with its
// ticket lookups (ticket_info on each window and parked row). The best marker of a card
// wins: live, then parked, then dead. Of two of the same kind, the first one stays.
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
    const kind = CLAUDE_STATES.includes(w.state) ? 'live' : 'dead';
    const v: Worker = { kind, state: w.state, window: w.name, pane: w.pane };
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
