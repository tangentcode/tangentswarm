// The Merge Queue button and its status indicator on the top header line (tangentswarm #779).
//
// The local Merge Queue / Merging runner shows its live output in one tmux window of the swarm
// (tangentswarm/mergequeue.py, default name 'merge-queue'). The button opens that window in the
// live pane modal (main.ts, #pane-modal, /status/api/pane). Next to it, the indicator says what
// the runner does and how long ago that changed: the worker icon (.wicon) for the icon, in the
// color of the column of its PRs (#917: Merging or Merge Queue; red for a failed run),
// and the stopwatch age and heat of the Table view (fmtAge, heatOf) for the age.
//
// The data is `merge_queue` of the windows snapshot (web/server/dump_status.py):
//   {state: 'empty'|'running'|'waiting'|'unknown', icon, text, note, since (unix s), pane, window,
//    entered (unix s: when the PR in Merging entered it), suites ({done, total, failed} or null)}
// tangentswarm #799: for a PR in Merging the age is the total time in Merging (from entered),
// which no step or group change resets; the heat still comes from since (the last progress),
// so a run that stopped moving still shows red.
// This file is plain data and strings, so it is tested in node.
import { fmtStamp } from './display-tz.ts';
import { statusTone } from './status-tone.ts';
import { fmtAge, fmtAgo, heatOf } from './table-view.ts';

export interface MergeQueue {
  state?: string;
  icon?: string;
  text?: string;
  note?: string;
  since?: number | null;
  pane?: string;
  window?: string;
  waiting?: number[];
  entered?: number | null;
  suites?: { done: number; total: number; failed: number } | null;
}

// The column of the PRs that a state is about (#917): the color of the icon.
const COLUMN: Record<string, string> = { running: 'Merging', waiting: 'Merge Queue' };

export interface Indicator {
  icon: string;   // the class of the icon: 'ok' (a check mark) or a worker icon class (w-<icon>)
  text: string;
  age: string;    // '' when no change time is known
  heat: string;   // 'fresh' | 'warm' | 'slow' | 'stuck' | ''
  title: string;
}

const PANE_RE = /^%\d+$/;
const ICONS = new Set(['ok', 'working', 'idle', 'error', 'none']);

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

// The indicator of a snapshot's merge_queue at now (ms). null mq: an older server, or no
// snapshot yet: nothing is shown.
export function indicator(mq: MergeQueue | null | undefined, now: number): Indicator | null {
  if (!mq || typeof mq !== 'object' || !mq.state) return null;
  const icon = ICONS.has(mq.icon || '') ? (mq.icon as string) : 'none';
  const secs = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v * 1000 : null);
  const since = secs(mq.since);
  const entered = mq.state === 'running' ? secs(mq.entered) : null;
  const ms = since === null ? null : Math.max(0, now - since);
  // The empty queue is the OK state: its age is only a fact, never a warning color.
  const heat = ms === null || mq.state === 'empty' ? '' : heatOf(ms);
  const stepAge = ms === null ? '' : fmtAge(ms);
  const age = entered !== null ? fmtAge(Math.max(0, now - entered)) : stepAge;
  const when = since === null || ms === null ? '' : `; changed ${fmtAgo(ms)} (${fmtStamp(since)})`;
  const inMerging = entered === null ? '' : `; in Merging ${age} (since ${fmtStamp(entered)})`;
  const title = `Merge Queue: ${mq.note || mq.text || mq.state}${inMerging}${when}`;
  return { icon, text: mq.text || mq.state, age, heat, title };
}

// The HTML of the indicator (in #mq-status, next to the button).
export function indicatorHtml(mq: MergeQueue | null | undefined, now: number): string {
  const s = indicator(mq, now);
  if (!s) return '';
  const tone = s.icon === 'error' ? '' : statusTone(COLUMN[mq?.state || '']);
  const icon = s.icon === 'ok'
    ? '<span class="mq-ok" aria-hidden="true">\u2713</span>'
    // 'none' is a state that is not known. The X of w-none says "never started" (#894).
    : `<span class="wicon w-${esc(s.icon === 'none' ? 'unknown' : s.icon)}"${tone ? ` data-tone="${tone}"` : ''} aria-hidden="true"></span>`;
  const age = s.age ? ` <span class="mq-age${s.heat ? ` age-${esc(s.heat)}` : ''}">${esc(s.age)}</span>` : '';
  return `${icon} <span class="mq-text">${esc(s.text)}</span>${age}`;
}

// The pane that the button opens, or null when the window is not there.
export function mqTarget(mq: MergeQueue | null | undefined): { mode: 'pane'; id: string } | null {
  const pane = mq && typeof mq === 'object' ? mq.pane || '' : '';
  return PANE_RE.test(pane) ? { mode: 'pane', id: pane } : null;
}

// What the modal says when the window is not there (instead of an error from the pane endpoint).
export function missingText(mq: MergeQueue | null | undefined, loaded: boolean): string {
  if (!loaded) return 'Loading the windows…';
  const name = (mq && mq.window) || 'merge-queue';
  return `The ${name} tmux window is not there.\n\n`
    + 'swarm-promoted makes it again after its next pass. This popup shows its live screen as soon\n'
    + 'as it is there.';
}
