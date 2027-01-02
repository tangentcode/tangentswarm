// web/server: read-only JSON API (and live push) for the swarm status page, served under /status/.
// Settings: config.mts ([web] table of the tangentswarm config). How to run: web/README.md.
//
// Serves ONLY GET/HEAD on /status/api/{windows,limits,pane,parked-screen,transcript,boards,touched,issue-events,merged,merged/history,why} (and health).
// The one exception is the login of the site (below): /site-login and /site-logout take a POST.
// tangentswarm #781: the Merge Queue modal's two writes, /status/api/merge-queue/order and
// /status/api/merge-queue/cancel, take a POST too: login cookie, same origin, JSON
// (merge-queue-api.mts). They change only the order and the Cancel request of the Merging place
// (tangentswarm.queueorder); the place itself moves the cards.
// tangentswarm #832: /status/api/needs-input/reply takes a POST with the same checks. It posts
// Michal's reply to a Needs Input question on GitHub (needs-input-api.mts, needs_input_reply.py).
// It runs fixed commands only. The two dumps run under the swarm venv python:
//   dump_status.py --serve  reads the tmux windows the same way `swarm-tmux-status` does. One
//                   process answers every read; it stops when no read comes (snapshotter.mts, #966)
//   dump_limits.py  reads AI-account and GitHub token limits (see its docstring)
// No request input reaches either command, and there is no endpoint that writes to or
// controls tmux.
//
// /status/api/windows also carries a `ticket_info` per row: the ticket title and the PR of
// the window's branch, read from the GitHub REST API (no GraphQL) with the gh token. Results
// are cached (titles 10 min, PR lists 5 min) and refreshed with ETags, so a repeat read is a
// 304 that does not count against the REST quota. Lookups run one at a time in the
// background; a rate-limit answer pauses all lookups until the reset time.
//
// /status/api/pane?id=%NNN returns one pane's screen in color as escaped HTML. The id must
// be one of the pane ids in the current windows snapshot. It runs one fixed command with no
// shell: tmux capture-pane -e -p -t <id>, and caps the output at PANE_MAX_BYTES.
//
// Parked workers (read-only, no tmux, no GitHub beyond the cached ticket lookup):
//   /status/api/windows lists them under `parked` (from the parked_dir, *.meta; default parking.SCREENS).
//   /status/api/parked-screen?key=<meta name>  the saved .ansi screen as escaped HTML.
//   /status/api/transcript?parked=<key> | ?pane=%NNN [&before=N&limit=N]  one page of the
//   Claude transcript (<claude_projects>/<worktree>/<session>.jsonl). Keys and panes must
//   be in the current snapshot; file paths are built from the snapshot, never the request.
//
// /status/api/boards[?board=N|owner/N|all]: every open project board of the org as columns and
// cards, each with its short label (see the boards section below for its sources and its
// GitHub budget). Read-only: no card moves.
//
// /status/api/uptime: server time, display time zone and load averages (the numbers `uptime` shows),
// read from the kernel through os.loadavg(); no command runs. Also the past hour of the
// 1-minute load and the load that holds worker starts (load-history.mts, #854), and the RAM, swap
// and disk use with their past six hours (host-history.mts, #1044).
//
// /status/api/ws: a WebSocket (RFC 6455, no library) that pushes the same JSON as the HTTP
// endpoints while the page is open: windows, limits, uptime, the screen of the one pane the
// client asks for, and boards when the client has the Boards view open. It also pushes
// "version": the sha of the served build (<web root>/version.json), so an open page reloads
// itself after a deploy (#528). Each topic is sent
// only when it changed. The push timers run only while at least one client is connected.
// The HTTP endpoints stay as the fallback. Client messages (text, at most WS_MAX_IN bytes):
//   {"type":"pane","id":"%NNN"|null}   {"type":"boards","on":true|false}
// The board data keeps its own TTL (BOARDS_TTL_MS), so a push never adds GitHub calls. A board
// change from the events DB (board-events.mts, #642) pushes the boards at once (hub.nudge).
//
// /site-auth/gate, /site-login, /site-logout: the cookie login of the site (#554,
// site-auth.mts). nginx asks the gate before it serves the page, /status/api/ and the
// WebSocket upgrade. These are the only paths that take a POST.
//
// The /status prefix is handled here, so nginx can proxy_pass without a rewrite:
//   location ^~ /status/api/ { proxy_pass http://127.0.0.1:8781; }
import http from 'node:http';
import { projectName, transcriptRef } from './transcript-ref.mts';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import os from 'node:os';
import fs from 'node:fs';
import readline from 'node:readline';
import { createPushHub } from './ws.mts';
import { readVersion } from './version.mts';
import { createFeed } from './feed.mts';
import { createSnapshotter } from './snapshotter.mts';
import { snapshotCovers } from './board-local.mts';
import { boardKey, createBoardStore } from './board-store.mts';
import { createBoardEvents } from './board-events.mts';
import { columnIndex, createProjectLists, inboxColumns, mergeBoards, pickBoards, swarmKeysOf } from './board-list.mts';
import { loadConfig, PYTHON } from './config.mts';
import { createSiteAuth } from './site-auth.mts';
import { workerIndex } from './worker-index.mts';
import { liveColumn, liveColumns } from './column-names.mts';
import { closedByOf, closesOf } from './card-closes.mts';
import { CACHE_LABELS, expireFiltered, labelsOf } from './card-labels.mts';
import { MAX_REFS, parseRefs } from './issue-events.mts';
import { answerStatus, MQ_MAX_BODY, MQ_READ, MQ_WRITES, refuseWrite, writeArgs } from './merge-queue-api.mts';
import { NIR_MAX_BODY, NIR_REPLY, NIR_TIMEOUT_MS, replyInput } from './needs-input-api.mts';
import { createWhy } from './why.mts';
import { chartAnswer, historyAnswer } from './merged-history.mts';
import { logGql, usedUp } from './gql-log.mts';
import { createLoadHistory, uptimeBody } from './load-history.mts';
import { createHostHistory, readHost } from './host-history.mts';

// The Python readers live in web/server. This file runs from web/server (vitest) or bundled
// from web/dist-server (npm run build:server), so resolve them from the parent of either.
const HERE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'server');
const CONFIG = loadConfig();
const HOST = CONFIG.host;
const PORT = CONFIG.port;
const DUMP = path.join(HERE, 'dump_status.py');
const LIMITS = path.join(HERE, 'dump_limits.py');
const CACHE_MS = Number(process.env.STATUS_CACHE_MS || 2000);
const LIMITS_CACHE_MS = Math.max(60000, Number(process.env.STATUS_LIMITS_CACHE_MS || 60000));
const DUMP_TIMEOUT_MS = 20000;
// dump_limits.py reads its sources in parallel; the slowest chain (gh user, then minbot) can
// take 40 s and agy usage 30 s, so its deadline must outlast them (Codex P2 on PR #387).
const LIMITS_TIMEOUT_MS = 75000;

const ROUTES = new Set([
  '/status/api/windows', '/status/api/limits', '/status/api/health', '/status/api/pane',
  '/status/api/parked-screen', '/status/api/transcript', '/status/api/boards', '/status/api/uptime',
  '/status/api/events', '/status/api/touched', '/status/api/issue-events', '/status/api/merged', '/status/api/merged/history',
  MQ_READ,
  '/status/api/why',
]);

// input: the text for the command's stdin (none: no stdin).
function runDump(script: string, timeoutMs = DUMP_TIMEOUT_MS, args: string[] = [], input: string | null = null) {
  return new Promise((resolve) => {
    const child = spawn(PYTHON, [script, ...args], {
      stdio: [input === null ? 'ignore' : 'pipe', 'pipe', 'pipe'],
      env: { ...process.env },
    });
    if (input !== null) {
      child.stdin.on('error', () => { /* it ended before it read all: its exit tells */ });
      child.stdin.end(input);
    }
    let out = '';
    let err = '';
    const timer = setTimeout(() => child.kill('SIGKILL'), timeoutMs);
    child.stdout.on('data', (d) => { out += d; });
    child.stderr.on('data', (d) => { err += d; });
    child.on('error', (e) => {
      clearTimeout(timer);
      resolve({ status: 500, body: JSON.stringify({ ok: false, error: `spawn: ${e.message}` }) });
    });
    child.on('close', (code) => {
      clearTimeout(timer);
      try {
        const data = JSON.parse(out);
        resolve({ status: data.ok ? 200 : 503, body: JSON.stringify(data) });
      } catch {
        resolve({
          status: 500,
          body: JSON.stringify({ ok: false, error: `dump failed (exit ${code})`, detail: err.slice(-500) }),
        });
      }
    });
  });
}

function makeCache(script, ttl, timeoutMs = DUMP_TIMEOUT_MS, args: string[] = []) {
  return cached(() => runDump(script, timeoutMs, args), ttl);
}

function cached(run, ttl) {
  let cache = null;      // {at, status, body}
  let inflight = null;   // Promise shared by concurrent requests
  return function get() {
    if (cache && Date.now() - cache.at < ttl) return Promise.resolve(cache);
    if (inflight) return inflight;
    inflight = run().then((r) => {
      cache = { at: Date.now(), ...r };
      inflight = null;
      return cache;
    });
    return inflight;
  };
}

// tangentswarm #966: one long-running reader. It works only when a read asks for a snapshot.
const snapshotter = createSnapshotter({ command: PYTHON, args: [DUMP, '--serve'], timeoutMs: DUMP_TIMEOUT_MS });
const getSnapshot = cached(() => snapshotter.read(), CACHE_MS);
const getLimits = makeCache(LIMITS, LIMITS_CACHE_MS, LIMITS_TIMEOUT_MS);

// ---- the stopwatch column of the Table view (#664): issue_events.py reads the events DB ------
// /status/api/touched: {touched: {"owner/repo#n": epoch s}}, the newest real touch of each issue
// and PR (no noise, no skipped event). Cached, so many pages make one read.
// /status/api/issue-events?refs=owner/repo#n,...: the event history of one row (parseRefs).
// No GitHub call: only the local events DB.
const ISSUE_EVENTS = path.join(HERE, 'issue_events.py');
const TOUCHED_CACHE_MS = Math.max(10000, Number(process.env.STATUS_TOUCHED_CACHE_MS || 30000));
const getTouched = makeCache(ISSUE_EVENTS, TOUCHED_CACHE_MS, DUMP_TIMEOUT_MS, ['touched']);
const historyRuns = new Map();   // refs key -> the running read, shared by the same requests
function getIssueEvents(q) {
  const refs = parseRefs(q);
  if (!refs) return Promise.resolve({ status: 400, body: JSON.stringify({ ok: false, error: `refs must be 1 to ${MAX_REFS} owner/repo#n, comma separated` }) });
  const k = refs.join(',');
  if (historyRuns.has(k)) return historyRuns.get(k);
  if (historyRuns.size >= 4) return Promise.resolve({ status: 503, body: JSON.stringify({ ok: false, error: 'busy: try again' }) });
  const run = runDump(ISSUE_EVENTS, DUMP_TIMEOUT_MS, ['history', ...refs]).finally(() => historyRuns.delete(k));
  historyRuns.set(k, run);
  return run;
}

// ---- why a card waits (#788): why_card.py reads GitHub REST ------------------------------
// /status/api/why?refs=owner/repo#n,...: the Needs Input question and the Blocked reason of one
// Table row, for its popover and the tooltip of its marks. Cached per refs (why.mts), so a page
// that asks again, or many pages, make one read. REST only: no GraphQL quota.
const WHY_CARD = path.join(HERE, 'why_card.py');
const getWhy = createWhy((refs) => runDump(WHY_CARD, DUMP_TIMEOUT_MS, refs) as Promise<{ status: number; body: string }>);

// ---- the merged-PRs chart at the top of the page (#723): merged_prs.py reads the events DB --
// /status/api/merged: {merges: [{repo, n, at}]}, the PRs merged to the default branch in the
// last 90 days, from the stored pull_request webhooks. Cached, so many pages make one read.
// No GitHub call: a page load never spends API quota.
const MERGED_PRS = path.join(HERE, 'merged_prs.py');
const MERGED_CACHE_MS = Math.max(10000, Number(process.env.STATUS_MERGED_CACHE_MS || 60000));
const getMerged = makeCache(MERGED_PRS, MERGED_CACHE_MS);
// /status/api/merged/history (#1074): the same merges with the title, the board and the closed
// tickets, read when the history is open. The boards come from the board cache and the swarm
// snapshot as they are: this never starts a board read, so it spends no GitHub quota.
async function getMergedHistory() {
  const [r, list] = await Promise.all([getMerged(), getBoardList()]);
  let cfg: any = {};
  try { cfg = JSON.parse(list.body); } catch { /* the cached boards still show, with default labels */ }
  return { status: r.status, body: historyAnswer(r.body, cfg, boardCache, readP4Snapshot()) };
}

// ---- ticket titles and PRs (GitHub REST, cached) ---------------------------------------
const GH_API = 'https://api.github.com';
const TITLE_TTL_MS = Math.max(300000, Number(process.env.STATUS_TITLE_TTL_MS || 600000));
const PRS_TTL_MS = Math.max(300000, Number(process.env.STATUS_PRS_TTL_MS || 300000));
const GH_GAP_MS = 250;            // pause between two GitHub calls
const GH_MAX_ENTRIES = 5000;
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const TICKET_NAME_RE = /^[a-z][a-z0-9]*-(\d{1,7})(?:-|$)/i;

let ghToken = null;               // {value, at}
let ghPausedUntil = 0;
const ghCache = new Map();        // api path -> {at, etag, data}
const ghQueue = [];               // [path, ttl] waiting for a fetch
const ghQueued = new Set();
let ghRunning = false;

function readToken() {
  if (process.env.GH_TOKEN) return Promise.resolve(process.env.GH_TOKEN);
  if (ghToken && Date.now() - ghToken.at < 3600000) return Promise.resolve(ghToken.value);
  return new Promise((resolve) => {
    // fixed argv, no shell
    const child = spawn('gh', ['auth', 'token'], { stdio: ['ignore', 'pipe', 'ignore'] });
    let out = '';
    const timer = setTimeout(() => child.kill('SIGKILL'), 10000);
    child.stdout.on('data', (d) => { out += d; });
    child.on('error', () => { clearTimeout(timer); resolve(''); });
    child.on('close', () => {
      clearTimeout(timer);
      const value = out.trim();
      if (value) ghToken = { value, at: Date.now() };
      resolve(value);
    });
  });
}

// Cached value for an API path (undefined when never read). Queues a refresh when stale.
function ghCached(apiPath, ttl) {
  const e = ghCache.get(apiPath);
  if ((!e || Date.now() - e.at >= ttl) && !ghQueued.has(apiPath)) {
    ghQueued.add(apiPath);
    ghQueue.push(apiPath);
    if (!ghRunning) runQueue();
  }
  return e ? e.data : undefined;
}

async function runQueue() {
  ghRunning = true;
  try {
    while (ghQueue.length) {
      const wait = ghPausedUntil - Date.now();
      if (wait > 0) await new Promise((r) => setTimeout(r, Math.min(wait, 60000)));
      if (Date.now() < ghPausedUntil) continue;
      const apiPath = ghQueue.shift();
      let retry = false;
      try {
        retry = await ghFetch(apiPath);
      } catch (e) {
        console.error(`github ${apiPath}: ${e.message}`);
      }
      if (retry) ghQueue.push(apiPath);   // stays in ghQueued: try again after the pause
      else ghQueued.delete(apiPath);
      await new Promise((r) => setTimeout(r, GH_GAP_MS));
    }
  } finally {
    ghRunning = false;
  }
}

async function ghFetch(apiPath) {
  const token = await readToken();
  const old = ghCache.get(apiPath);
  const headers = {
    Accept: 'application/vnd.github+json',
    'X-GitHub-Api-Version': '2022-11-28',
    'User-Agent': 'swarm-status-page',
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (old && old.etag) headers['If-None-Match'] = old.etag;
  const res = await fetch(GH_API + apiPath, { headers, signal: AbortSignal.timeout(15000) });
  if (res.status === 304 && old) {
    old.at = Date.now();
    return;
  }
  if (res.status === 200) {
    const data = await res.json();
    if (ghCache.size >= GH_MAX_ENTRIES && !old) ghCache.delete(ghCache.keys().next().value);
    ghCache.set(apiPath, { at: Date.now(), etag: res.headers.get('etag') || '', data });
    return;
  }
  const limited = res.status === 429 || (res.status === 403 && (
    res.headers.get('retry-after') || res.headers.get('x-ratelimit-remaining') === '0'
    || /rate limit/i.test(await res.text().catch(() => ''))));
  if (limited) {
    // primary or secondary rate limit: back off, keep the old value
    const retry = Number(res.headers.get('retry-after'));
    const reset = Number(res.headers.get('x-ratelimit-reset'));
    let until = Date.now() + 60000;
    if (retry > 0) until = Math.max(until, Date.now() + retry * 1000);
    else if (res.headers.get('x-ratelimit-remaining') === '0' && reset > 0) until = Math.max(until, reset * 1000);
    ghPausedUntil = Math.max(ghPausedUntil, until);
    console.error(`github rate limit (${res.status}) on ${apiPath}; pause until ${new Date(ghPausedUntil).toISOString()}`);
    return true;
  }
  if (res.status === 404 || res.status === 410 || res.status === 403) {
    ghCache.set(apiPath, { at: Date.now(), etag: '', data: null });
    return;
  }
  throw new Error(`HTTP ${res.status}`);
}

function prSummary(p) {
  if (!p) return null;
  return {
    number: p.number,
    title: p.title || '',
    url: p.html_url || '',
    state: p.merged_at ? 'merged' : (p.state || ''),
    draft: !!p.draft,
  };
}

// The open PRs of a repo (up to 300), or undefined while not read yet.
function openPrs(repo) {
  const all = [];
  for (let page = 1; page <= 3; page += 1) {
    const data = ghCached(`/repos/${repo}/pulls?state=open&per_page=100&page=${page}`, PRS_TTL_MS);
    if (data === undefined) return page === 1 ? undefined : all;
    if (!Array.isArray(data)) return all;
    all.push(...data);
    if (data.length < 100) break;
  }
  return all;
}

function ticketInfo(w) {
  const repo = REPO_RE.test(w.repo || '') ? w.repo : '';
  const m = TICKET_NAME_RE.exec(w.name || '');
  const number = m ? Number(m[1]) : null;
  const branch = w.branch || '';
  const info = { repo, number, title: '', url: '', pr: null, loading: false };
  if (!repo) return info;
  if (number) {
    const issue = ghCached(`/repos/${repo}/issues/${number}`, TITLE_TTL_MS);
    if (issue === undefined) info.loading = true;
    if (issue) {
      info.title = issue.title || '';
      info.url = issue.html_url || '';
      info.state = issue.state || '';
    }
  }
  if (branch) {
    const prs = openPrs(repo);
    if (prs === undefined) info.loading = true;
    const owner = repo.split('/')[0];
    const hit = (prs || []).find((p) => p.head && p.head.ref === branch
      && (!p.head.repo || (p.head.repo.full_name || '').toLowerCase() === repo.toLowerCase()));
    if (hit) {
      info.pr = prSummary(hit);
    } else if (prs !== undefined) {
      // no open PR: the newest closed or merged PR of the branch, if any
      const q = `/repos/${repo}/pulls?state=all&per_page=5&head=${encodeURIComponent(`${owner}:${branch}`)}`;
      const list = ghCached(q, TITLE_TTL_MS);
      if (list === undefined) info.loading = true;
      if (Array.isArray(list) && list.length) info.pr = prSummary(list[0]);
    }
  }
  if (!info.pr && number) {
    // the ticket number can itself be a PR
    const issue = ghCache.get(`/repos/${repo}/issues/${number}`);
    if (issue && issue.data && issue.data.pull_request) {
      info.pr = { number, title: issue.data.title || '', url: issue.data.html_url || '', state: issue.data.state || '', draft: !!issue.data.draft };
    }
  }
  return info;
}

function withTickets(snap) {
  if (snap.status !== 200) return snap.body;
  try {
    const data = JSON.parse(snap.body);
    // repo of a row whose worktree is gone: the repo of other rows with the same name prefix
    const prefixRepo = new Map();
    for (const r of [...(data.windows || []), ...(data.parked || [])]) {
      const m = TICKET_NAME_RE.exec(r.name || '');
      if (m && REPO_RE.test(r.repo || '')) prefixRepo.set(r.name.split('-')[0].toLowerCase(), r.repo);
    }
    const withRepo = (r) => {
      if (r.repo || !TICKET_NAME_RE.test(r.name || '')) return r;
      return { ...r, repo: prefixRepo.get(r.name.split('-')[0].toLowerCase()) || '' };
    };
    for (const w of data.windows || []) w.ticket_info = ticketInfo(withRepo(w));
    for (const r of data.parked || []) r.ticket_info = ticketInfo(withRepo(r));
    try {
      const index = boardColumnIndex();
      for (const r of [...(data.windows || []), ...(data.parked || [])]) r.board_column = boardColumnOf(r, index);
    } catch (e) {
      console.error(`board columns: ${e.message}`);
    }
    data.github_paused_until = ghPausedUntil > Date.now() ? Math.round(ghPausedUntil / 1000) : null;
    return JSON.stringify(data);
  } catch {
    return snap.body;
  }
}

// ---- one pane in color ---------------------------------------------------------------------
const PANE_ID_RE = /^%\d{1,7}$/;
const PANE_MAX_BYTES = 256 * 1024;
const PANE_CACHE_MS = 1000;
const paneCache = new Map();      // pane id -> {at, promise}

function capturePane(id) {
  return new Promise((resolve) => {
    // fixed argv, no shell; the id is checked against the snapshot first
    const child = spawn('tmux', ['capture-pane', '-e', '-p', '-t', id], { stdio: ['ignore', 'pipe', 'pipe'] });
    const chunks = [];
    let size = 0;
    let truncated = false;
    let err = '';
    const timer = setTimeout(() => child.kill('SIGKILL'), 5000);
    child.stdout.on('data', (d) => {
      if (truncated) return;
      if (size + d.length > PANE_MAX_BYTES) {
        chunks.push(d.subarray(0, PANE_MAX_BYTES - size));
        size = PANE_MAX_BYTES;
        truncated = true;
        child.kill('SIGKILL');
        return;
      }
      chunks.push(d);
      size += d.length;
    });
    child.stderr.on('data', (d) => { if (err.length < 2000) err += d; });
    child.on('error', (e) => { clearTimeout(timer); resolve({ ok: false, error: `spawn: ${e.message}` }); });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (code !== 0 && !truncated) return resolve({ ok: false, error: `tmux exit ${code}`, detail: err.slice(-300) });
      resolve({ ok: true, text: Buffer.concat(chunks).toString('utf8'), truncated });
    });
  });
}

async function getPane(id) {
  if (!id || !PANE_ID_RE.test(id)) {
    return { status: 400, body: JSON.stringify({ ok: false, error: 'bad pane id' }) };
  }
  const snap = await getSnapshot();
  let ids = new Set();
  try {
    const data = JSON.parse(snap.body);
    ids = new Set((data.windows || []).map((w) => w.pane).filter(Boolean));
  } catch { /* no snapshot: no pane is allowed */ }
  if (!ids.has(id)) {
    return { status: 404, body: JSON.stringify({ ok: false, error: 'unknown pane' }) };
  }
  const hit = paneCache.get(id);
  if (hit && Date.now() - hit.at < PANE_CACHE_MS) return hit.promise;
  const promise = capturePane(id).then((r) => {
    if (!r.ok) return { status: 503, body: JSON.stringify(r) };
    return {
      status: 200,
      body: JSON.stringify({ ok: true, id, html: ansiToHtml(r.text), truncated: r.truncated, generated_at: Math.round(Date.now() / 1000) }),
    };
  });
  for (const [k, v] of paneCache) if (Date.now() - v.at >= PANE_CACHE_MS) paneCache.delete(k);
  paneCache.set(id, { at: Date.now(), promise });
  return promise;
}

// ---- ANSI SGR to escaped HTML ---------------------------------------------------------------
const BASE16 = [
  '#1e1e1e', '#cd3131', '#0dbc79', '#e5e510', '#2472c8', '#bc3fbc', '#11a8cd', '#e5e5e5',
  '#666666', '#f14c4c', '#23d18b', '#f5f543', '#3b8eea', '#d670d6', '#29b8db', '#ffffff',
];
const DEFAULT_FG = '#e6e6e6';
const DEFAULT_BG = '#0b0d10';

function hex2(n) { return Math.max(0, Math.min(255, n | 0)).toString(16).padStart(2, '0'); }
function rgb(r, g, b) { return `#${hex2(r)}${hex2(g)}${hex2(b)}`; }
function xterm256(n) {
  if (n < 16) return BASE16[n];
  if (n < 232) {
    const v = [0, 95, 135, 175, 215, 255];
    const k = n - 16;
    return rgb(v[Math.floor(k / 36)], v[Math.floor(k / 6) % 6], v[k % 6]);
  }
  const g = 8 + (n - 232) * 10;
  return rgb(g, g, g);
}

export function escHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// Reads an extended color (38/48/58) from params at i. Returns [color or null, next index].
function extColor(params, i) {
  const mode = params[i + 1];
  if (mode === 5 && params.length > i + 2) return [xterm256(params[i + 2] & 255), i + 3];
  if (mode === 2 && params.length > i + 4) return [rgb(params[i + 2], params[i + 3], params[i + 4]), i + 5];
  return [null, params.length];
}

function applySgr(st, raw) {
  // "38:2::r:g:b" (colon form) -> same as "38;2;r;g;b"
  const params = [];
  for (const part of (raw === '' ? '0' : raw).split(';')) {
    if (part.includes(':')) {
      const sub = part.split(':').map((x) => (x === '' ? null : Number(x)));
      if ((sub[0] === 38 || sub[0] === 48 || sub[0] === 58) && sub[1] === 2 && sub.length >= 6) {
        params.push(sub[0], 2, sub[3], sub[4], sub[5]);
      } else {
        params.push(...sub.filter((x) => x !== null));
      }
    } else {
      params.push(part === '' ? 0 : Number(part));
    }
  }
  for (let i = 0; i < params.length;) {
    const p = params[i];
    if (p === 38 || p === 48 || p === 58) {
      const [c, next] = extColor(params, i);
      if (c && p === 38) st.fg = c;
      if (c && p === 48) st.bg = c;
      i = next;
      continue;
    }
    if (p === 0) Object.assign(st, { fg: null, bg: null, bold: false, dim: false, italic: false, under: false, inverse: false, strike: false, hidden: false });
    else if (p === 1) st.bold = true;
    else if (p === 2) st.dim = true;
    else if (p === 3) st.italic = true;
    else if (p === 4) st.under = true;
    else if (p === 7) st.inverse = true;
    else if (p === 8) st.hidden = true;
    else if (p === 9) st.strike = true;
    else if (p === 21 || p === 24) st.under = false;
    else if (p === 22) { st.bold = false; st.dim = false; }
    else if (p === 23) st.italic = false;
    else if (p === 27) st.inverse = false;
    else if (p === 28) st.hidden = false;
    else if (p === 29) st.strike = false;
    else if (p >= 30 && p <= 37) st.fg = BASE16[p - 30];
    else if (p === 39) st.fg = null;
    else if (p >= 40 && p <= 47) st.bg = BASE16[p - 40];
    else if (p === 49) st.bg = null;
    else if (p >= 90 && p <= 97) st.fg = BASE16[p - 90 + 8];
    else if (p >= 100 && p <= 107) st.bg = BASE16[p - 100 + 8];
    i += 1;
  }
}

function styleOf(st) {
  let fg = st.fg;
  let bg = st.bg;
  if (st.inverse) { [fg, bg] = [bg || DEFAULT_BG, fg || DEFAULT_FG]; }
  if (st.hidden) fg = bg || DEFAULT_BG;
  const css = [];
  if (fg) css.push(`color:${fg}`);
  if (bg) css.push(`background:${bg}`);
  if (st.bold) css.push('font-weight:bold');
  if (st.dim) css.push('opacity:.6');
  if (st.italic) css.push('font-style:italic');
  const deco = [st.under && 'underline', st.strike && 'line-through'].filter(Boolean).join(' ');
  if (deco) css.push(`text-decoration:${deco}`);
  return css.join(';');
}

// Every character of the text is escaped. Only SGR sequences become styles (colors are
// built from numbers, never copied from the input); all other escape sequences and
// control characters are dropped.
export function ansiToHtml(text) {
  const st = { fg: null, bg: null };
  const re = /\x1b\[([0-9;:?<=>]*)([ -\/]*[@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[PX^_][^\x1b]*(?:\x1b\\)?|\x1b[ -\/]*[0-~]?|[\x00-\x08\x0b-\x1f\x7f]/g;
  let out = '';
  let open = '';
  let last = 0;
  const emit = (chunk) => {
    if (!chunk) return;
    const style = styleOf(st);
    if (style !== open) {
      if (open) out += '</span>';
      if (style) out += `<span style="${style}">`;
      open = style;
    }
    out += escHtml(chunk);
  };
  let m;
  while ((m = re.exec(text))) {
    emit(text.slice(last, m.index));
    last = re.lastIndex;
    if (m[2] === 'm' && /^[0-9;:]*$/.test(m[1])) applySgr(st, m[1]);
  }
  emit(text.slice(last));
  if (open) out += '</span>';
  return out;
}

// ---- parked workers: saved screens and Claude transcripts (read-only) ------------------

const PARKED_DIR = CONFIG.parkedDir;          // [web] parked_dir, else parking.SCREENS (#510)
const PROJECTS_DIR = CONFIG.claudeProjects;
const PARKED_KEY_RE = /^[A-Za-z0-9_.-]{1,200}$/;
const SESSION_ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const SCREEN_MAX_BYTES = 512 * 1024;
const TRANSCRIPT_MAX_BYTES = 200 * 1024 * 1024;
const ENTRY_MAX_CHARS = 20000;
const PAGE_DEFAULT = 300;
const PAGE_MAX = 1000;
const transcriptCache = new Map();   // file -> {size, mtimeMs, entries}

async function snapshotData() {
  const snap = await getSnapshot();
  try { return JSON.parse(snap.body); } catch { return {}; }
}

function jsonReply(status, obj) {
  return { status, body: JSON.stringify(obj) };
}

// The saved screen of a parked worker. The key must be one the snapshot lists.
async function getParkedScreen(key) {
  if (!key || !PARKED_KEY_RE.test(key)) return jsonReply(400, { ok: false, error: 'bad key' });
  if (!path.isAbsolute(PARKED_DIR)) return jsonReply(404, { ok: false, error: 'no parked_dir configured' });
  const data = await snapshotData();
  const row = (data.parked || []).find((r) => r.key === key);
  if (!row) return jsonReply(404, { ok: false, error: 'unknown parked session' });
  const file = path.join(PARKED_DIR, `${key}.ansi`);
  let fh;
  try {
    fh = await fs.promises.open(file, 'r');
    const { size } = await fh.stat();
    const len = Math.min(size, SCREEN_MAX_BYTES);
    const buf = Buffer.alloc(len);
    await fh.read(buf, 0, len, size - len);   // the tail: the newest lines
    let text = buf.toString('utf8');
    if (size > len) text = text.slice(text.indexOf('\n') + 1);
    return jsonReply(200, {
      ok: true, key, html: ansiToHtml(text), truncated: size > len, parked_at: row.parked_at,
    });
  } catch (e) {
    return jsonReply(404, { ok: false, error: e.code === 'ENOENT' ? 'no saved screen' : 'cannot read screen' });
  } finally {
    if (fh) await fh.close();
  }
}

function projectDir(worktree) {
  if (!worktree || !worktree.startsWith('/')) return null;
  if (!path.isAbsolute(PROJECTS_DIR || '')) return null;
  const dir = path.join(PROJECTS_DIR, projectName(worktree));
  return path.dirname(dir) === PROJECTS_DIR ? dir : null;
}

async function newestSession(dir) {
  let best = null;
  let names = [];
  try { names = await fs.promises.readdir(dir); } catch { return null; }
  for (const n of names) {
    if (!n.endsWith('.jsonl') || !SESSION_ID_RE.test(n.slice(0, -6))) continue;
    try {
      const st = await fs.promises.stat(path.join(dir, n));
      if (st.isFile() && (!best || st.mtimeMs > best.mtimeMs)) best = { id: n.slice(0, -6), mtimeMs: st.mtimeMs };
    } catch { /* gone */ }
  }
  return best ? best.id : null;
}

function cut(text) {
  const s = String(text ?? '');
  return s.length > ENTRY_MAX_CHARS
    ? { text: s.slice(0, ENTRY_MAX_CHARS), cut: s.length - ENTRY_MAX_CHARS }
    : { text: s, cut: 0 };
}

function resultText(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return JSON.stringify(content ?? '');
  return content.map((c) => {
    if (c && c.type === 'text') return c.text || '';
    if (c && c.type === 'image') return '[image]';
    return `[${(c && c.type) || 'item'}]`;
  }).join('\n');
}

// One transcript line -> zero or more display entries.
function entriesOf(d) {
  if (!d || d.isSidechain || (d.type !== 'user' && d.type !== 'assistant')) return [];
  const m = d.message || {};
  const ts = d.timestamp || '';
  const out = [];
  const add = (kind, text, extra = {}) => out.push({ kind, ts, ...cut(text), ...extra });
  if (typeof m.content === 'string') {
    add(d.isMeta ? 'meta' : d.type, m.content);
    return out;
  }
  for (const c of Array.isArray(m.content) ? m.content : []) {
    if (!c) continue;
    if (c.type === 'text' && c.text) add(d.isMeta ? 'meta' : d.type, c.text);
    else if (c.type === 'tool_use') add('tool_use', JSON.stringify(c.input ?? {}, null, 2), { name: c.name || 'tool', id: c.id || '' });
    else if (c.type === 'tool_result') add('tool_result', resultText(c.content), { id: c.tool_use_id || '', error: !!c.is_error });
  }
  return out;
}

async function readTranscript(file) {
  const st = await fs.promises.stat(file);
  if (!st.isFile()) throw Object.assign(new Error('not a file'), { code: 'ENOENT' });
  const hit = transcriptCache.get(file);
  if (hit && hit.size === st.size && hit.mtimeMs === st.mtimeMs) return hit;
  const entries = [];
  const stream = fs.createReadStream(file, { encoding: 'utf8', end: TRANSCRIPT_MAX_BYTES - 1 });
  const rl = readline.createInterface({ input: stream, crlfDelay: Infinity });
  for await (const line of rl) {
    if (!line || (line.indexOf('"type":"user"') < 0 && line.indexOf('"type":"assistant"') < 0)) continue;
    let d;
    try { d = JSON.parse(line); } catch { continue; }
    entries.push(...entriesOf(d));
  }
  const value = { size: st.size, mtimeMs: st.mtimeMs, entries, capped: st.size > TRANSCRIPT_MAX_BYTES };
  transcriptCache.delete(file);
  transcriptCache.set(file, value);
  while (transcriptCache.size > 6) transcriptCache.delete(transcriptCache.keys().next().value);
  return value;
}

// ?parked=<key> or ?pane=%NNN; &before=<entry index>&limit=<n>. Only sessions of rows in
// the snapshot can be read, and the path is built from them, never from the request.
async function getTranscript(params) {
  const data = await snapshotData();
  let worktree = '';
  let session = '';
  let label = '';
  const key = params.get('parked');
  const pane = params.get('pane');
  if (key) {
    if (!PARKED_KEY_RE.test(key)) return jsonReply(400, { ok: false, error: 'bad key' });
    const row = (data.parked || []).find((r) => r.key === key);
    if (!row) return jsonReply(404, { ok: false, error: 'unknown parked session' });
    ({ worktree, session } = transcriptRef(row));
    label = row.name;
  } else if (pane) {
    if (!PANE_ID_RE.test(pane)) return jsonReply(400, { ok: false, error: 'bad pane id' });
    const row = (data.windows || []).find((w) => w.pane === pane);
    if (!row) return jsonReply(404, { ok: false, error: 'unknown pane' });
    ({ worktree, session } = transcriptRef(row));
    label = row.name;
  } else {
    return jsonReply(400, { ok: false, error: 'parked or pane is required' });
  }
  const dir = projectDir(worktree);
  if (!dir) return jsonReply(404, { ok: false, error: 'no Claude project for this worktree' });
  if (!session) session = await newestSession(dir);
  if (!session || !SESSION_ID_RE.test(session)) return jsonReply(404, { ok: false, error: 'no transcript found' });
  let t;
  try {
    t = await readTranscript(path.join(dir, `${session}.jsonl`));
  } catch (e) {
    return jsonReply(404, { ok: false, error: e.code === 'ENOENT' ? 'no transcript found' : 'cannot read transcript' });
  }
  const total = t.entries.length;
  let before = Number.parseInt(params.get('before') ?? '', 10);
  if (!Number.isFinite(before) || before < 0 || before > total) before = total;
  let limit = Number.parseInt(params.get('limit') ?? '', 10);
  if (!Number.isFinite(limit) || limit < 1) limit = PAGE_DEFAULT;
  limit = Math.min(limit, PAGE_MAX);
  const start = Math.max(0, before - limit);
  return jsonReply(200, {
    ok: true, label, session, total, start, end: before, capped: t.capped,
    size: t.size, modified_at: Math.round(t.mtimeMs / 1000),
    entries: t.entries.slice(start, before),
  });
}

// ---- boards: kanban view of every open project board of the org (read-only) ---------------
// The boards (tangentswarm #512): the boards of config.toml, plus every other open project of
// their owners (one projectsV2 query per owner, kept BOARDS_TTL_MS; board-list.mts). Each has a
// short label ([web] board_labels, webconfig.py) and its GitHub title as the full name.
// Sources of the cards, cheapest first:
//   1. Project 4's own snapshot (tangentswarm.boardcache.PATH). The
//      swarm keeps it current from webhook events, but it holds only OPEN items. While it is
//      current, its board is not read on the TTL (#901, board-local.mts).
//   2. One paginated ProjectV2 items query per board (100 items a page), with the gh token.
//      The answer is cached in memory and on disk (BOARDS_CACHE) for BOARDS_TTL_MS, so a
//      restart does not read the boards again. The query also reads rateLimit{cost}.
//      A rate-limit answer pauses all board queries until the reset; the old cache is kept.
//      The quota is shared with every tool of that login, so the TTL is slow (6 h, #901). A
//      failed read is not tried again for BOARDS_RETRY_MS, or until the reset when that is
//      later. The Reload button (?refresh=1) reads at most once in BOARDS_REFRESH_GAP_MS.
//   3. The board events (#642, board-events.mts): a swarm move or a Status webhook patches the
//      cached card at once; other webhooks read only the changed items. The TTL read is the
//      fallback for missed events.
// The browser reads /status/api/boards only when the Boards view is opened or its Reload
// button is pressed: no polling. There is no mutation anywhere: no card moves.
const BOARDS_SCRIPT = path.join(HERE, 'dump_boards.py');
const BOARDS_TTL_MS = Math.max(300000, Number(process.env.STATUS_BOARDS_TTL_MS || 21600000));
const BOARDS_RETRY_MS = Math.max(60000, Number(process.env.STATUS_BOARDS_RETRY_MS || 900000));
const BOARDS_REFRESH_GAP_MS = Math.max(60000, Number(process.env.STATUS_BOARDS_REFRESH_GAP_MS || 300000));
// The swarm syncs its snapshot every 30 min (boardcache.SYNC_EVERY): older than this, it is not current.
const P4_MAX_AGE_MS = Math.max(300000, Number(process.env.STATUS_BOARD_SNAPSHOT_MAX_AGE_MS || 7200000));
const BOARDS_CACHE = CONFIG.boardsCache;
const P4_SNAPSHOT = CONFIG.boardSnapshot;
const BOARD_MAX_PAGES = 30;
const OWNER_RE = /^[A-Za-z0-9-]{1,39}$/;

// The fields of one project item: the same for a board read and an item read (#642).
const ITEM_FIELDS = `id updatedAt
   fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name}}
   content{__typename
    ...on Issue{number title url state createdAt updatedAt closedAt repository{nameWithOwner} labels(first:100){nodes{name}}
     closedByPullRequestsReferences(first:5, includeClosedPrs:false){nodes{number title url isDraft repository{nameWithOwner}}}}
    ...on PullRequest{number title url state isDraft createdAt updatedAt closedAt mergedAt repository{nameWithOwner} labels(first:100){nodes{name}}
     closingIssuesReferences(first:5){nodes{number repository{nameWithOwner}}}}
    ...on DraftIssue{title}}`;

const BOARD_Q = `query($org:String!,$n:Int!,$c:String){
 rateLimit{cost remaining resetAt}
 organization(login:$org){projectV2(number:$n){title url
  field(name:"Status"){...on ProjectV2SingleSelectField{options{name}}}
  items(first:100, after:$c){pageInfo{hasNextPage endCursor} nodes{${ITEM_FIELDS}}}}}}`;

// The items that the board events ask for (#642): one query for a batch of item ids, about 1 point.
const ITEMS_Q = `query($ids:[ID!]!){
 rateLimit{cost remaining resetAt}
 nodes(ids:$ids){...on ProjectV2Item{isArchived project{number owner{...on Organization{login} ...on User{login}}} ${ITEM_FIELDS}}}}`;

let gqlPausedUntil = 0;
const getBoardList = makeCache(BOARDS_SCRIPT, 60000);
// The push of the boards to the open pages: set when the WebSocket hub is made (below).
let pushBoards = () => {};
// One entry per owner/number (board-store.mts): two owners can both have a project 6.
const boards = createBoardStore({
  fetchBoard: (b) => fetchBoard(b),
  ttlMs: BOARDS_TTL_MS,
  retryMs: BOARDS_RETRY_MS,
  refreshGapMs: BOARDS_REFRESH_GAP_MS,
  pausedUntil: () => gqlPausedUntil,
  current: (b) => snapshotCovers(boardKey(b.owner, b.number), swarmKeys[0], readP4Snapshot(), Date.now(), P4_MAX_AGE_MS),
  save: saveBoardsCache,
  log: (m) => console.error(m),
  onChange: () => pushBoards(),   // a board change goes to the open pages now (#642)
});
const boardCache = boards.cache;
const boardEntry = boards.entry;

(function loadBoardsCache() {
  try {
    const saved = JSON.parse(fs.readFileSync(BOARDS_CACHE, 'utf8'));
    boards.load(saved);
    expireFiltered(saved, boards.expire);   // a cache of an older server has only some labels (#871)
  } catch { /* no cache yet */ }
}());

function saveBoardsCache(list, cursor) {
  try {
    fs.mkdirSync(path.dirname(BOARDS_CACHE), { recursive: true });
    const tmp = `${BOARDS_CACHE}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify({ boards: list, events_after: cursor, labels: CACHE_LABELS }));
    fs.renameSync(tmp, BOARDS_CACHE);   // atomic: a reader sees the old or the new file
  } catch (e) {
    console.error(`boards cache write: ${e.message}`);
  }
}

const str = (v) => (typeof v === 'string' ? v : '');

function cardOf(it) {
  const c = it.content || {};
  const status = (it.fieldValueByName && it.fieldValueByName.name) || '';
  const kind = c.__typename === 'PullRequest' ? 'pr' : c.__typename === 'Issue' ? 'issue' : 'draft';
  return {
    id: it.id || '',
    status,
    kind,
    repo: (c.repository && c.repository.nameWithOwner) || '',
    number: c.number || null,
    title: c.title || '',
    url: /^https:\/\/github\.com\//.test(c.url || '') ? c.url : '',
    state: c.state || '',
    draft: !!c.isDraft,
    labels: labelsOf(c),   // every GitHub label (#871)
    closes: closesOf(c),   // the issues a PR closes, "owner/repo#n" (the Table view, #629)
    closedBy: closedByOf(c),   // the open PRs that close an issue (the Table view, #631)
    // ISO times for the sorts and the Done window of the Table view (#631). "moved" is the
    // last change of the board item (a move between columns changes it).
    created: str(c.createdAt),
    updated: str(c.updatedAt),
    moved: str(it.updatedAt),
    closed: str(c.mergedAt) || str(c.closedAt),
  };
}

const PROJECTS_Q = `query($org:String!,$c:String){
 rateLimit{cost remaining resetAt}
 organization(login:$org){projectsV2(first:100, after:$c){pageInfo{hasNextPage endCursor}
  nodes{number title url closed}}}}`;
const PROJECTS_MAX_PAGES = 5;

async function fetchProjects(owner) {
  if (Date.now() < gqlPausedUntil) {
    throw new Error(`GitHub GraphQL rate limit: board queries paused until ${new Date(gqlPausedUntil).toISOString()}`);
  }
  const token = await readToken();
  if (!token) throw new Error('no GitHub token (gh auth token)');
  const out = [];
  let cursor = null;
  for (let page = 0; page < PROJECTS_MAX_PAGES; page += 1) {
    const d = await gqlPost(token, { org: owner, c: cursor }, PROJECTS_Q);
    const ps = d.organization && d.organization.projectsV2;
    if (!ps) throw new Error(`organization ${owner} not found`);
    for (const p of ps.nodes || []) {
      if (!p || !Number.isInteger(p.number)) continue;
      out.push({ owner, number: p.number, title: p.title || '', closed: !!p.closed,
        url: /^https:\/\/github\.com\//.test(p.url || '') ? p.url : '' });
    }
    if (!ps.pageInfo.hasNextPage) break;
    cursor = ps.pageInfo.endCursor;
  }
  return out;
}

const projectLists = createProjectLists({
  fetchProjects,
  ttlMs: BOARDS_TTL_MS,
  retryMs: BOARDS_RETRY_MS,
  log: (m) => console.error(m),
});

// Every board to show, from the config dump and the project lists of its owners.
async function listedBoards(cfg, gapMs = undefined) {
  const configured = (cfg.boards || []).filter((b) => Number.isInteger(b.number) && OWNER_RE.test(b.owner || ''));
  swarmKeys = swarmKeysOf(configured);
  const projects = await projectLists.list(configured.map((b) => b.owner), gapMs);
  return mergeBoards(configured, projects, cfg.labels || {}, cfg.prefixes || {});
}

const QUERY_NAMES = new Map([[BOARD_Q, 'boards'], [ITEMS_Q, 'board-items'], [PROJECTS_Q, 'project-list']]);

async function gqlPost(token, variables, query = BOARD_Q) {
  const name = QUERY_NAMES.get(query) || 'query';
  const res = await fetch(`${GH_API}/graphql`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      'User-Agent': 'swarm-status-page',
    },
    body: JSON.stringify({ query, variables }),
    signal: AbortSignal.timeout(30000),
  });
  const text = await res.text();
  let body = {};
  try { body = JSON.parse(text); } catch { /* not JSON */ }
  const limited = res.status === 429 || (res.status === 403 && /rate limit/i.test(text))
    || (body.errors || []).some((e) => e.type === 'RATE_LIMITED' || /rate limit/i.test(e.message || ''));
  if (limited) {
    logGql(CONFIG.gqlLog, name, usedUp(res.headers));   // #903: the used-up counter, by its own reset
    const reset = Number(res.headers.get('x-ratelimit-reset'));
    const retry = Number(res.headers.get('retry-after'));
    let until = Date.now() + 120000;
    if (retry > 0) until = Math.max(until, Date.now() + retry * 1000);
    if (reset > 0) until = Math.max(until, reset * 1000);
    gqlPausedUntil = Math.max(gqlPausedUntil, until);
    throw new Error(`GitHub GraphQL rate limit: board queries paused until ${new Date(gqlPausedUntil).toISOString()}`);
  }
  logGql(CONFIG.gqlLog, name, body.data && body.data.rateLimit);
  if (!res.ok) throw new Error(`GitHub GraphQL HTTP ${res.status}`);
  if (body.errors && body.errors.length && !body.data) throw new Error(`GitHub GraphQL: ${body.errors[0].message}`);
  return body.data;
}

async function fetchBoard(b) {
  if (Date.now() < gqlPausedUntil) {
    throw new Error(`GitHub GraphQL rate limit: board queries paused until ${new Date(gqlPausedUntil).toISOString()}`);
  }
  const token = await readToken();
  if (!token) throw new Error('no GitHub token (gh auth token)');
  const cards = [];
  let options = [];
  let title = '';
  let url = '';
  let cost = 0;
  let cursor = null;
  for (let page = 0; page < BOARD_MAX_PAGES; page += 1) {
    const d = await gqlPost(token, { org: b.owner, n: b.number, c: cursor });
    cost += (d.rateLimit && d.rateLimit.cost) || 0;
    const p = d.organization && d.organization.projectV2;
    if (!p) throw new Error(`project ${b.owner}/${b.number} not found`);
    if (page === 0) {
      title = p.title || '';
      url = /^https:\/\/github\.com\//.test(p.url || '') ? p.url : '';
      options = ((p.field && p.field.options) || []).map((o) => o.name);
    }
    for (const it of p.items.nodes || []) cards.push(cardOf(it));
    if (!p.items.pageInfo.hasNextPage) break;
    cursor = p.items.pageInfo.endCursor;
  }
  console.log(`board ${b.number}: ${cards.length} items, GraphQL cost ${cost}`);
  return { number: b.number, owner: b.owner, repos: b.repos, title, url, options, cards, cost };
}

// Read a batch of project items (#642). A null node, or an archived item, is gone from its board.
async function fetchItems(ids) {
  if (Date.now() < gqlPausedUntil) {
    throw new Error(`GitHub GraphQL rate limit: board queries paused until ${new Date(gqlPausedUntil).toISOString()}`);
  }
  const token = await readToken();
  if (!token) throw new Error('no GitHub token (gh auth token)');
  const d = await gqlPost(token, { ids }, ITEMS_Q);
  const nodes = (d && d.nodes) || [];
  const items = ids.map((id, i) => {
    const it = nodes[i];
    if (!it || it.isArchived || !it.project) return { id, card: null };
    const owner = it.project.owner && it.project.owner.login;
    if (!owner) return { id, card: null };
    return { id, board: { owner, number: it.project.number }, card: cardOf(it) };
  });
  const cost = (d && d.rateLimit && d.rateLimit.cost) || 1;
  console.log(`board items: ${ids.length} read, GraphQL cost ${cost}`);
  return { items, cost };
}

// ---- live board changes (#642): board_events.py follows the events DB (board-events.mts) ----
// A swarm move sets the card's column at once; a webhook asks for the changed items only. The
// board cache then pushes the boards to the open pages (hub.nudge). It runs while a page reads
// the boards (getBoards touches it), and stops BOARD_EVENTS_IDLE_MS after the last read.
const BOARD_EVENTS = path.join(HERE, 'board_events.py');
const envMs = (name, dflt, min) => Math.max(min, Number(process.env[name]) || dflt);
const boardEvents = createBoardEvents({
  store: boards,
  fetchItems,
  command: PYTHON,
  args: (after) => (Number.isInteger(after) ? [BOARD_EVENTS, '--after', String(after)] : [BOARD_EVENTS]),
  debounceMs: envMs('STATUS_BOARD_EVENTS_DEBOUNCE_MS', 1500, 200),
  minGapMs: envMs('STATUS_BOARD_EVENTS_GAP_MS', 4000, 1000),
  budget: envMs('STATUS_BOARD_ITEMS_BUDGET', 600, 10),   // GraphQL points per hour for item reads
  idleMs: envMs('STATUS_BOARD_EVENTS_IDLE_MS', 300000, 30000),
});
const BOARD_SETTLE_MS = 8000;   // a boards read waits at most this long for the events to be in

let p4Memo = null;   // {mtimeMs, size, value}: the snapshot is parsed again only when it changes
function readP4Snapshot() {
  try {
    const st = fs.statSync(P4_SNAPSHOT);
    if (p4Memo && p4Memo.mtimeMs === st.mtimeMs && p4Memo.size === st.size) return p4Memo.value;
    const d = JSON.parse(fs.readFileSync(P4_SNAPSHOT, 'utf8'));
    const items = [...(d.prs || []), ...(d.issues || [])];
    const value = { at: Math.round(Number(d.at) || 0), cards: items.map(cardOf) };
    p4Memo = { mtimeMs: st.mtimeMs, size: st.size, value };
    return value;
  } catch {
    return null;
  }
}

// Job 4: the board column of each worker's card, from the same cached board data as the
// Boards view (boardCache, plus the Project 4 snapshot, which wins for the open items it
// holds). A stale board is read again in the background under the same TTL and single
// flight as the Boards view; there is never a GitHub call per worker.
// Only the boards the swarm runs give a worker its column: the cache also holds the read-only
// boards of the Boards view (board-list.mts columnIndex). Empty until the config is read.
let colMemo = null;  // {key, index}
let swarmKeys = [];  // owner/number of the configured boards, in config order
function boardColumnIndex() {
  boardEvents.touch();   // #901: the TTL read is slow, so the events must run for this reader too
  getBoardList().then((list) => {
    let cfg = {};
    try { cfg = JSON.parse(list.body); } catch { /* no config: no refresh */ }
    const configured = (cfg.boards || []).filter((b) => Number.isInteger(b.number) && OWNER_RE.test(b.owner || ''));
    if (cfg.ok) swarmKeys = swarmKeysOf(configured);
    for (const b of configured) boardEntry(b);
  }).catch(() => {});
  const p4 = readP4Snapshot();
  const key = `${swarmKeys.map((n) => `${n}:${(boardCache.get(n) || {}).at}`).join(',')}|${boards.rev}|${p4Memo ? p4Memo.mtimeMs : 0}`;
  if (colMemo && colMemo.key === key) return colMemo.index;
  const index = columnIndex(boardCache, swarmKeys);   // 'owner/repo#n' (lower case) -> {status, board}
  // #690: the snapshot names a column by the swarm's name ("Parked", "Pending"): show the live one
  // The snapshot is of the first configured board, the [project] entry (#874).
  const p4Key = swarmKeys[0] || '';
  const p4Number = Number(p4Key.split('/')[1]) || 0;
  const p4Options = ((boardCache.get(p4Key) || {}).board || {}).options;
  for (const c of (p4 && p4.cards) || []) {
    if (c.repo && c.number && c.status) index.set(`${c.repo.toLowerCase()}#${c.number}`, { status: liveColumn(c.status, p4Options), board: p4Number });
  }
  colMemo = { key, index };
  return index;
}

// The card of a row: its PR first, then the ticket number of its window name, both in its repo.
function boardColumnOf(r, index) {
  const t = r.ticket_info || {};
  if (!t.repo) return null;
  for (const n of [t.pr && t.pr.number, t.number]) {
    if (!n) continue;
    const hit = index.get(`${t.repo.toLowerCase()}#${n}`);
    if (hit) return { ...hit, repo: t.repo, number: n };
  }
  return null;
}

// wait: a page read (also a reload) waits for the events that came in (#642). The WebSocket
// push does not wait: each change nudges it again, so a fast move is not held up by an item read.
async function getBoards(params, wait = true) {
  const list = await getBoardList();
  let cfg;
  try { cfg = JSON.parse(list.body); } catch { cfg = {}; }
  if (!cfg.ok) return jsonReply(503, { ok: false, error: cfg.error || 'cannot read the board config' });
  const onDemand = params.get('refresh') === '1';   // the Reload button (#901)
  const pick = pickBoards(await listedBoards(cfg, onDemand ? BOARDS_REFRESH_GAP_MS : undefined), params.get('board'));
  if (!pick.length) return jsonReply(404, { ok: false, error: 'unknown board' });
  // the newest events first (#642): a reload shows the cards that the events changed
  boardEvents.touch();
  if (wait) await boardEvents.settled(BOARD_SETTLE_MS);
  if (onDemand) for (const b of pick) boards.refresh(b);   // in the background: a push brings the result
  await Promise.all(pick.map(boardEntry));
  const snap = await getSnapshot();
  let windows = {};
  try { windows = JSON.parse(withTickets(snap)); } catch { /* no markers */ }
  const workers = workerIndex(windows);
  const p4 = readP4Snapshot();
  const out = pick.map((b) => {
    const hit = boardCache.get(boardKey(b.owner, b.number)) || {};
    const g = hit.board;
    let cards = g ? g.cards.map((c) => ({ ...c })) : [];
    let snapshotAt = null;
    // #690: the live Status options; the configured columns (internal keys) only without a read
    const options = g && g.options.length ? g.options : liveColumns(b.columns);
    if (p4 && boardKey(b.owner, b.number) === swarmKeys[0]) {   // the board of the snapshot (#874)
      // the event-patched snapshot is newer than our query for the open items it holds
      const byId = new Map(cards.map((c) => [c.id, c]));
      for (const snap of p4.cards) {
        // #690: the snapshot names a column by the swarm's name ("Parked", "Pending")
        const s = { ...snap, status: liveColumn(snap.status, options) };
        const c = byId.get(s.id);
        if (c) {
          Object.assign(c, { status: s.status, title: s.title || c.title, state: s.state || c.state, draft: s.draft, labels: s.labels, closes: s.closes });
          if (s.updated > (c.updated || '')) c.updated = s.updated;   // ISO times: a string compare
        }
        else cards.push({ ...s, url: s.url || (s.repo && s.number ? `https://github.com/${s.repo}/${s.kind === 'pr' ? 'pull' : 'issues'}/${s.number}` : '') });
      }
      snapshotAt = p4.at;
    }
    for (const c of cards) {
      const w = c.repo && c.number ? workers.get(`${c.repo.toLowerCase()}#${c.number}`) : null;
      if (w) c.worker = w;
    }
    // #832: the columns of this board that accept a ticket, from its live options
    const ticketColumns = b.swarm && Array.isArray(cfg.no_ticket_columns)
      ? options.filter((o) => !cfg.no_ticket_columns.includes(o)) : [];
    const columns = inboxColumns(options, cards);   // #671
    return {
      number: b.number,
      owner: b.owner,
      key: b.key,
      label: b.label,
      prefixes: b.prefixes || {},   // #770: the ticket prefix of a repo (mb for minbot)
      swarm: b.swarm,
      repos: b.repos.length ? b.repos : [...new Set(cards.map((c) => c.repo).filter(Boolean))].sort(),
      title: (g && g.title) || b.name || `Project ${b.number}`,
      url: (g && g.url) || b.url || '',
      columns,
      ticket_columns: ticketColumns,
      tracking_only: b.trackingOnly,   // #1017
      card_icon: b.cardIcon,
      cards,
      fetched_at: hit.at ? Math.round(hit.at / 1000) : null,
      snapshot_at: snapshotAt,
      error: hit.error || '',
      source: g ? (snapshotAt ? 'board query + swarm snapshot (open items)' : 'board query') : (snapshotAt ? 'swarm snapshot only (open items)' : 'none'),
    };
  });
  return jsonReply(200, {
    ok: true,
    generated_at: Math.round(Date.now() / 1000),
    ttl_s: Math.round(BOARDS_TTL_MS / 1000),
    paused_until: gqlPausedUntil > Date.now() ? Math.round(gqlPausedUntil / 1000) : null,
    boards: out,
  });
}

// ---- uptime -----------------------------------------------------------------------------------
const loadHistory = createLoadHistory({ file: CONFIG.loadHistory });
loadHistory.start();
const hostHistory = createHostHistory({ file: CONFIG.hostHistory });   // RAM and disk (#1044)
hostHistory.start();
function getUptime() {
  return {
    status: 200,
    body: uptimeBody({
      now: Date.now() / 1000,
      displayTimezone: CONFIG.displayTimezone,
      load: os.loadavg(),
      uptimeS: os.uptime(),
      cpus: os.cpus().length,
      loadPerCpu: CONFIG.loadPerCpu,
      history: loadHistory.history(),
      host: readHost(),
      hostHistory: hostHistory.history(),
    }),
  };
}

// ---- events panel (#508): events_feed.py runs only while a page reads it (feed.mts) ----------
const FEED = path.join(HERE, 'events_feed.py');
const eventsFeed = createFeed({ command: PYTHON, args: [FEED, 'events'] });

async function feedReply(feed) {
  const body = await feed.read();
  let ok = false;
  try { ok = JSON.parse(body).ok === true; } catch { /* not JSON */ }
  return { status: ok ? 200 : 503, body };
}

// ---- the Merge Queue modal (tangentswarm #781, merge-queue-api.mts) -----------------------
// GET: the Merging place and its ordered queue (merge_queue.py read, no GitHub call), cached
// for a short time. POST order / cancel: merge_queue.py writes them (its own lock, atomic);
// a write drops the cache, so the next read shows it.
const MERGE_QUEUE = path.join(HERE, 'merge_queue.py');
const MQ_CACHE_MS = 1500;
let mqCache = null;      // {at, status, body}
let mqInflight = null;
function getMergeQueue() {
  if (mqCache && Date.now() - mqCache.at < MQ_CACHE_MS) return Promise.resolve(mqCache);
  if (mqInflight) return mqInflight;
  mqInflight = runDump(MERGE_QUEUE, DUMP_TIMEOUT_MS, ['read']).then((r) => {
    mqCache = { at: Date.now(), ...r };
    mqInflight = null;
    return mqCache;
  });
  return mqInflight;
}

function readJsonBody(req, max) {
  return new Promise((resolve) => {
    let size = 0;
    const parts = [];
    let done = false;
    const end = (v) => { if (!done) { done = true; resolve(v); } };
    req.on('data', (d) => {
      size += d.length;
      if (size > max) { end(null); req.resume(); return; }
      parts.push(d);
    });
    req.on('end', () => end(Buffer.concat(parts).toString('utf8')));
    req.on('error', () => end(null));
  });
}

// ---- the reply to a Needs Input question (tangentswarm #832, needs-input-api.mts) ----------
const NEEDS_INPUT_REPLY = path.join(HERE, 'needs_input_reply.py');
let replies = 0;   // at most a few run at a time; the script serializes one reply by its claim
async function writeReply(req) {
  const no = refuseWrite(req, !!siteAuth.session(req.headers.cookie));
  if (no) { req.resume(); return jsonReply(no.status, { ok: false, error: no.error }); }
  const text = await readJsonBody(req, NIR_MAX_BODY);
  if (text === null) return jsonReply(413, { ok: false, error: 'body too large' });
  const input = replyInput(text);
  if ('error' in input) return jsonReply(input.status, { ok: false, error: input.error });
  if (replies >= 4) return jsonReply(503, { ok: false, error: 'busy: try again' });
  replies += 1;
  try {
    const r = await runDump(NEEDS_INPUT_REPLY, NIR_TIMEOUT_MS, [], input.json) as { body: string };
    getWhy.drop(input.ref);   // the popover reads the question again
    return { status: answerStatus(r.body), body: r.body };
  } finally {
    replies -= 1;
  }
}

let mqWrites = 0;   // at most a few writes run at a time; the script serializes them by its lock
async function writeMergeQueue(req, p) {
  const no = refuseWrite(req, !!siteAuth.session(req.headers.cookie));
  if (no) { req.resume(); return { status: no.status, body: JSON.stringify({ ok: false, error: no.error }) }; }
  const text = await readJsonBody(req, MQ_MAX_BODY);
  if (text === null) return { status: 413, body: JSON.stringify({ ok: false, error: 'body too large' }) };
  const args = writeArgs(p, text, 'site');
  if (!Array.isArray(args)) return { status: args.status, body: JSON.stringify({ ok: false, error: args.error }) };
  if (mqWrites >= 4) return { status: 503, body: JSON.stringify({ ok: false, error: 'busy: try again' }) };
  mqWrites += 1;
  try {
    const r = await runDump(MERGE_QUEUE, DUMP_TIMEOUT_MS, args);
    mqCache = null;   // the next read shows the write
    return { status: answerStatus(r.body), body: r.body };
  } finally {
    mqWrites -= 1;
  }
}

// ---- WebSocket push (ws.mts) --------------------------------------------------------------
const hub = createPushHub({
  topics: {
    version: () => readVersion(CONFIG.webRoot),
    uptime: async () => getUptime().body,
    windows: async () => withTickets(await getSnapshot()),
    limits: async () => (await getLimits()).body,
    pane: async (id) => (await getPane(id)).body,
    boards: async () => (await getBoards(new URLSearchParams(), false)).body,
    events: () => eventsFeed.read(),
  },
});

pushBoards = () => hub.nudge('boards');

for (const sig of ['SIGTERM', 'SIGINT']) {
  process.on(sig, () => {
    snapshotter.stop();
    eventsFeed.stop();
    boardEvents.stop();
    process.exit(0);
  });
}

function send(res, status, body, method) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
  });
  res.end(method === 'HEAD' ? undefined : body);
}

const siteAuth = createSiteAuth({
  pinFile: CONFIG.sitePinFile,
  secretFile: CONFIG.siteSecretFile,
  sessionSec: CONFIG.siteSessionSec,
});

const server = http.createServer(async (req, res) => {
  try {
    if (await siteAuth.handle(req, res)) return undefined;
  } catch (e) {
    console.error(`site-auth: ${e?.message || e}`);
    if (!res.headersSent) res.writeHead(500, { 'Cache-Control': 'no-store' });
    return res.end();
  }
  const url = new URL(req.url, 'http://localhost');
  const p = url.pathname.replace(/\/+$/, '') || '/';
  if (MQ_WRITES.has(p) || p === NIR_REPLY) {   // tangentswarm #781, #832: the only POSTs under /status/api/
    if (req.method !== 'POST') {
      res.setHeader('Allow', 'POST');
      return send(res, 405, JSON.stringify({ ok: false, error: 'POST only' }), req.method);
    }
    const r = p === NIR_REPLY ? await writeReply(req) : await writeMergeQueue(req, p);
    return send(res, r.status, r.body, req.method);
  }
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.setHeader('Allow', 'GET, HEAD');
    return send(res, 405, JSON.stringify({ ok: false, error: 'read-only: GET only' }), req.method);
  }
  if (!ROUTES.has(p)) {
    return send(res, 404, JSON.stringify({ ok: false, error: 'not found' }), req.method);
  }
  if (p === '/status/api/health') {
    return send(res, 200, JSON.stringify({ ok: true, service: 'swarm-status-page' }), req.method);
  }
  if (p === '/status/api/pane') {
    const r = await getPane(url.searchParams.get('id'));
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/parked-screen') {
    const r = await getParkedScreen(url.searchParams.get('key'));
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/transcript') {
    const r = await getTranscript(url.searchParams);
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/boards') {
    const r = await getBoards(url.searchParams);
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/uptime') {
    const r = getUptime();
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/events') {
    const r = await feedReply(eventsFeed);
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/touched') {
    const r = await getTouched();
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/merged') {
    const r = await getMerged();
    return send(res, r.status, chartAnswer(r.body), req.method);
  }
  if (p === '/status/api/merged/history') {
    const r = await getMergedHistory();
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/issue-events') {
    const r = await getIssueEvents(url.searchParams.get('refs'));
    return send(res, r.status, r.body, req.method);
  }
  if (p === MQ_READ) {
    const r = await getMergeQueue();
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/why') {
    const r = await getWhy(url.searchParams.get('refs'));
    return send(res, r.status, r.body, req.method);
  }
  if (p === '/status/api/limits') {
    const snap = await getLimits();
    return send(res, snap.status, snap.body, req.method);
  }
  const snap = await getSnapshot();
  return send(res, snap.status, withTickets(snap), req.method);
});

server.on('upgrade', (req, sock) => hub.handleUpgrade(req, sock));

server.listen(PORT, HOST, () => {
  console.log(`swarm-status-page API on http://${HOST}:${PORT}/status/api/windows`);
});
