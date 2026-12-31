// The last hourly full CI run of main at the top of the page (tangentswarm #918).
//
// The data is `full_ci` (and `swarm_ci`, the swarm's own tests, #1026) of the windows snapshot
// (tangentswarm/fullci.py), or null with no run:
//   {repo, status: pass|fail|error|unknown, sha, subject, range, started, finished (unix s), total_s,
//    slot_wait_s, error, log, suites: [{name, status: pass|fail|timeout, seconds}]}
// This file is plain data and strings, so it is tested in node.
import { fmtDayTime } from './display-tz.ts';

export interface FullCiSuite {
  name: string;
  status: string;
  seconds?: number | null;
}
export interface FullCi {
  repo?: string;
  status: string;
  sha?: string;
  subject?: string;
  range?: string;
  started?: number | null;
  finished?: number | null;
  total_s?: number | null;
  slot_wait_s?: number | null;
  error?: string;
  log?: string;
  suites?: FullCiSuite[];
}
type Cls = 'fc-ok' | 'fc-bad' | 'fc-muted';
export interface FullCiIndicator {
  text: string;
  cls: Cls;
  title: string;
}

const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const clsOf = (status: string): Cls => (status === 'pass' ? 'fc-ok' : status === 'unknown' ? 'fc-muted' : 'fc-bad');

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

export function fmtSeconds(s: number): string {
  const n = Math.round(s);
  return n < 60 ? `${n}s` : `${Math.floor(n / 60)}m${String(n % 60).padStart(2, '0')}s`;
}

// The header indicator. null: an older server, or no run yet: nothing is shown.
export function fullCiIndicator(r: FullCi | null | undefined, label = 'full CI'): FullCiIndicator | null {
  if (!r || typeof r !== 'object') return null;
  const red = (r.suites || []).filter((s) => s.status !== 'pass').map((s) => s.name);
  const text = [`${label}: ${r.status}${red.length ? ` (${red.join(', ')})` : ''}`, r.sha && r.sha.slice(0, 8),
    num(r.finished) && fmtDayTime(r.finished * 1000)].filter(Boolean).join(' ');
  const title = [`The last hourly full run of main${r.repo ? ` of ${r.repo}` : ''}. Click for its suites.`, r.subject, r.error].filter(Boolean).join('\n');
  return { text, cls: clsOf(r.status), title };
}

// The line below the header: the commit, each suite with its result and time, the error and the log.
export function fullCiHtml(r: FullCi | null | undefined): string {
  if (!r || typeof r !== 'object') return '';
  const parts: string[] = [];
  if (r.sha) {
    const short = esc(r.sha.slice(0, 8));
    const link = r.repo ? `<a href="https://github.com/${esc(r.repo)}/commit/${esc(r.sha)}" target="_blank" rel="noopener">${short}</a>` : short;
    parts.push(`Tested ${link} ${esc(r.subject)}`);
  }
  for (const s of r.suites || []) {
    parts.push(`${esc(s.name)} <span class="${clsOf(s.status)}">${esc(s.status)}</span>${num(s.seconds) ? ` ${fmtSeconds(s.seconds)}` : ''}`);
  }
  if (num(r.total_s)) {
    parts.push(`total ${fmtSeconds(r.total_s)}${r.slot_wait_s ? `, of which ${fmtSeconds(r.slot_wait_s)} waiting for the test slot` : ''}`);
  }
  if (r.error) parts.push(`<span class="fc-bad">${esc(r.error)}</span>`);
  if (r.log) parts.push(`<span class="fc-muted">log: ${esc(r.log)}</span>`);
  return parts.map((p) => `<span>${p}</span>`).join('');
}
