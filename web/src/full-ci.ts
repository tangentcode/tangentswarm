// The last hourly full CI run of main as a small button of the header and its details (tangentswarm
// #918, #1071). ci-badges.ts draws them.
//
// The data is `full_ci` (and `swarm_ci`, the swarm's own tests, #1026) of the windows snapshot
// (tangentswarm/fullci.py), or null with no run:
//   {repo, label, status: pass|fail|error|unknown|none, sha, subject, range, started, finished (unix s),
//    total_s, slot_wait_s, error, log, suites: [{name, status: pass|reused|fail|timeout, seconds}],
//    running: {sha, subject, range, started, log} | null}
// running is the run that goes on now; the rest is the last result ("none": there is none yet).
// This file is plain data and strings, so it is tested in node.
import { fmtDayTime } from './display-tz.ts';

export interface FullCiSuite {
  name: string;
  status: string;
  seconds?: number | null;
}
export interface FullCiRunning {
  sha?: string;
  subject?: string;
  range?: string;
  started?: number | null;
  log?: string;
}
export interface FullCi {
  repo?: string;
  label?: string;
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
  running?: FullCiRunning | null;
}
type Cls = 'fc-ok' | 'fc-bad' | 'fc-muted';
export type CiState = 'pass' | 'fail' | 'running' | 'unknown';
export interface CiBadge {
  label: string;
  state: CiState;
  title: string;   // the tooltip and the accessible name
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

// reused: the runner took the earlier pass of a suite whose inputs did not change.
const suiteOk = (s: FullCiSuite): boolean => s.status === 'pass' || s.status === 'reused';
const redSuites = (r: FullCi): string[] => (r.suites || []).filter((s) => !suiteOk(s)).map((s) => s.name);

// The header button. null: an older server, or no run yet: nothing is shown. label: when the server sends none.
export function ciBadge(r: FullCi | null | undefined, label: string): CiBadge | null {
  if (!r || typeof r !== 'object') return null;
  const name = r.label || label;
  const state: CiState = r.running ? 'running' : r.status === 'pass' ? 'pass' : r.status === 'unknown' ? 'unknown' : 'fail';
  const red = redSuites(r);
  const result = `${r.status}${red.length ? ` (${red.join(', ')})` : ''}`;
  const now = !r.running ? result : r.status === 'none' ? 'running' : `running, last result ${result}`;
  return { label: name, state, title: `${name} tests: ${now}` };
}

function commit(r: FullCi, c: { sha?: string; subject?: string }): string {
  const short = esc((c.sha || '').slice(0, 8));
  const link = r.repo ? `<a href="https://github.com/${esc(r.repo)}/commit/${esc(c.sha)}" target="_blank" rel="noopener">${short}</a>` : short;
  return `${link} ${esc(c.subject)}`.trim();
}

const logLine = (log: string): string => `<span class="fc-muted">log: ${esc(log)}</span>`;

// The details, one line each: the run that goes on now, then the last result with its commit, times,
// suites, error and log.
export function fullCiHtml(r: FullCi | null | undefined): string {
  if (!r || typeof r !== 'object') return '';
  const parts: string[] = [`<b>Hourly full tests of main${r.repo ? ` of ${esc(r.repo)}` : ''}</b>`];
  const now = r.running;
  if (now) {
    parts.push(`<span class="fc-run">Running now</span>${num(now.started) ? `, started ${esc(fmtDayTime(now.started * 1000))}` : ''}`);
    if (now.sha) parts.push(`Testing ${commit(r, now)}`);
    if (now.log) parts.push(logLine(now.log));
  }
  if (r.status === 'none') {
    parts.push('No earlier result');
    return lines(parts);
  }
  parts.push(`${now ? 'Last result' : 'Result'}: <span class="${clsOf(r.status)}">${esc(r.status)}</span>`
    + (num(r.finished) ? `, finished ${esc(fmtDayTime(r.finished * 1000))}` : ''));
  if (r.sha) parts.push(`Tested ${commit(r, r)}`);
  if (num(r.total_s)) {
    parts.push(`Total ${fmtSeconds(r.total_s)}${r.slot_wait_s ? `, of which ${fmtSeconds(r.slot_wait_s)} waiting for the test slot` : ''}`);
  }
  const red = redSuites(r);
  if (red.length) parts.push(`<span class="fc-bad">Not passed: ${esc(red.join(', '))}</span>`);
  for (const s of r.suites || []) {
    parts.push(`${esc(s.name)} <span class="${suiteOk(s) ? 'fc-ok' : clsOf(s.status)}">${esc(s.status)}</span>${num(s.seconds) ? ` ${fmtSeconds(s.seconds)}` : ''}`);
  }
  if (r.error) parts.push(`<span class="fc-bad">${esc(r.error)}</span>`);
  if (r.log) parts.push(logLine(r.log));
  return lines(parts);
}

const lines = (parts: string[]): string => parts.map((p) => `<div>${p}</div>`).join('');
