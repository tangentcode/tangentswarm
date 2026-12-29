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

// interactive (#895): Michal works in the window himself; dump_status.py says which windows are.
// about: only on the entry of the window itself (windowKey), not on the entries of its ticket.
// at: its last activity; started: the start of its running Claude (unix s, 0: not known) (#919).
export type About = { repo: string; branch: string; at: number; started: number };
type Session = { interactive?: true; about?: About };
export type Worker =
  | ({ kind: 'live' | 'dead'; state: string; window: string; pane: string } & Session)
  | ({ kind: 'found'; state: string; window: string; pane: string; session: string } & Session)
  | { kind: 'parked'; window: string; key: string; parked_at: number | null };

// A parked row stays the first source: it wins over a session found from a transcript.
// The Table view's worker icon (#639, src/worker-icon.ts) uses the same order.
export const RANK: Record<Worker['kind'], number> = { live: 4, parked: 3, found: 2, dead: 1 };
const SESSION_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

// The key of an interactive window in the index (#895). It has no '#', so it is never a ticket.
export const WINDOW_PREFIX = 'window:';
export const windowKey = (pane: string): string => `${WINDOW_PREFIX}${pane}`;
export const isInteractive = (w: Worker | null | undefined): boolean => !!w && w.kind !== 'parked' && w.interactive === true;
// Whether marker v takes the place of marker old: a higher rank, or the same rank when only old
// is interactive. So the worker of the swarm keeps the icon of its ticket.
export const beats = (v: Worker, old: Worker): boolean =>
  RANK[v.kind] > RANK[old.kind] || (RANK[v.kind] === RANK[old.kind] && isInteractive(old) && !isInteractive(v));

// 'owner/repo#number' (lower case) -> the worker marker, from the windows snapshot with its
// ticket lookups (ticket_info on each window and parked row). The best marker of a card
// wins: live, then parked, then found, then dead. Of two of the same kind, the first one stays,
// but a swarm worker goes before an interactive session. Each interactive window also has an entry
// of its own (windowKey), so the Table view can show it with no ticket (#895).
export function workerIndex(data: any): Map<string, Worker> {
  const idx = new Map<string, Worker>();
  const add = (repo: string, n: number, v: Worker) => {
    if (!repo || !n) return;
    const k = `${repo.toLowerCase()}#${n}`;
    const old = idx.get(k);
    if (!old || beats(v, old)) idx.set(k, v);
  };
  for (const w of (data && data.windows) || []) {
    const t = w.ticket_info || {};
    const session = typeof w.found_session === 'string' && SESSION_RE.test(w.found_session) ? w.found_session : '';
    const v: Worker = CLAUDE_STATES.includes(w.state)
      ? { kind: 'live', state: w.state, window: w.name, pane: w.pane }
      : session
        ? { kind: 'found', state: w.state, window: w.name, pane: w.pane, session }
        : { kind: 'dead', state: w.state, window: w.name, pane: w.pane };
    if (w.interactive === true && v.kind !== 'dead' && w.pane) {
      v.interactive = true;
      idx.set(windowKey(w.pane), { ...v, about: { repo: w.repo || '', branch: w.branch || '', at: Number(w.last_activity_at) || 0, started: Number(w.started_at) || 0 } });
    }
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
