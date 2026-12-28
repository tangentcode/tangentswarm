// The Live / Transcript toggle in the head of the worker popup (tangentswarm #896).
//
// The popup shows a pane or a saved screen (the target). When the row of the target in the
// windows snapshot has a Claude transcript, the toggle switches between the two.
//
// view.tab is the choice of the user; with no choice the popup shows the transcript of a
// parked worker or of a window at a shell prompt, and the screen of everything else. A window
// that runs another program (a dev server, another agent) shows its screen.
// This file is plain data, so it is tested without the page.
import { CLAUDE_STATES } from '../server/worker-index.mts';

export type Tab = 'screen' | 'transcript';
export type Screen = { mode: 'pane' | 'parked'; id: string } | null;

const isTab = (t: unknown): t is Tab => t === 'screen' || t === 'transcript';

function rowOf(data: any, s: Screen): any {
  if (!data || !s) return null;
  return s.mode === 'pane'
    ? (data.windows || []).find((w: any) => w.pane === s.id) || null
    : (data.parked || []).find((r: any) => r.key === s.id) || null;
}

export const hasTranscript = (data: any, s: Screen): boolean => !!rowOf(data, s)?.transcript_session;

// The query of /status/api/transcript for a target.
export const transcriptQuery = (s: Screen): string =>
  (s ? `${s.mode === 'pane' ? 'pane' : 'parked'}=${encodeURIComponent(s.id)}` : '');

// The tab that a view opens on. data null: no snapshot yet, so only the user's choice counts.
export function pickTab(tab: unknown, data: any, s: Screen): Tab {
  if (!s) return 'screen';
  if (isTab(tab) && (tab === 'screen' || !data)) return tab;
  if (!hasTranscript(data, s)) return 'screen';
  if (tab === 'transcript') return tab;
  return s.mode === 'parked' || rowOf(data, s).state === 'shell' ? 'transcript' : 'screen';
}

// The tab of an open view on a new snapshot. A transcript on screen stays when its row is gone
// for now: the text that is read must not go away.
export function nextTab(tab: unknown, shown: Tab, data: any, s: Screen): Tab {
  if (shown === 'transcript' && s && !hasTranscript(data, s)) return shown;
  return pickTab(tab, data, s);
}

// The toggle: hidden with no transcript, and the name of the screen side.
export function toggleState(shown: Tab, data: any, s: Screen): { hidden: boolean; screen: 'Live' | 'Screen' } {
  const live = !!s && s.mode === 'pane' && CLAUDE_STATES.includes(rowOf(data, s)?.state);
  return { hidden: !s || (shown !== 'transcript' && !hasTranscript(data, s)), screen: live ? 'Live' : 'Screen' };
}

// The view of a page of an older build (page-state.ts keeps it across the reload) had the mode
// 'transcript' with a query. It is now the pane or parked view with the transcript tab.
export function fromLegacy<V extends { mode: string; id: string; query?: string; tab?: Tab }>(v: V): V {
  if (v.mode !== 'transcript') return v;
  const { query, ...rest } = v;
  return { ...rest, mode: /^parked=/.test(query || '') ? 'parked' : 'pane', tab: 'transcript' } as unknown as V;
}
