// The list of the merged PRs, by board (tangentswarm #1074). A click on the total of the
// merged-PRs chart (merged-chart.ts) opens it, and a second click, its close button or Escape
// closes it. It lies over the page under the status line (.mh-anchor has no height), so nothing moves.
// In the Table view it starts under the head of the table, so the controls in the head stay in reach.
//
// Its range is the Done window of the Table view (#table-done), in every view: days() gives it, and
// main.ts calls draw() when it changes. The list is not a modal, so that dropdown works while it is
// open. The chart has its own window, so the head of the list always says its own range.
//
// The data is /status/api/merged/history (server/merged-history.mts): local data, no GitHub call.
// It is read when the list opens, and again with each refresh of the chart while it is open.
import { fmtDayTime, onDisplayTz } from './display-tz.ts';

export const MH_API = '/status/api/merged/history';
export const NO_BOARD = 'No board';
const DAY = 86400;

export type Ticket = { ref: string; title?: string };
export type MergedPr = { repo: string; n: number; at: number; title?: string; board?: string | null; closes?: Ticket[] };
export type HistoryData = { ok: boolean; error?: string; generated_at: number; boards: { key: string; label: string; name: string }[]; prs: MergedPr[] };
export type Group = { key: string; label: string; name: string; prs: MergedPr[] };

export const MERGED_HISTORY_HTML = `<div class="mh-anchor"><section id="merged-history" class="mh-panel" role="dialog" aria-labelledby="mh-count" tabindex="-1" hidden>
    <div class="mh-head"><div class="mh-title"><h2 id="mh-count"></h2><div id="mh-range" class="muted small"></div></div>
      <button type="button" id="mh-close" class="modal-close" aria-label="Close" title="Close (Escape)">&times;</button></div>
    <div id="mh-body" class="mh-body"></div>
  </section></div>`;

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

// The PRs merged in the last days days, by board in the order of the answer, the newest first.
// The PRs with no board are the last group.
export function groupsOf(d: HistoryData, days: number): Group[] {
  const from = d.generated_at - days * DAY;
  const groups = new Map<string | null, Group>(d.boards.map((b) => [b.key, { ...b, prs: [] }]));
  const none: Group = { key: '', label: '', name: NO_BOARD, prs: [] };
  for (const p of d.prs) if (p.at >= from) (groups.get(p.board ?? null) || none).prs.push(p);
  const out = [...groups.values(), none].filter((g) => g.prs.length);
  for (const g of out) g.prs.sort((a, b) => b.at - a.at);
  return out;
}

const link = (url: string, text: string, tip = ''): string =>
  `<a class="tlink" href="${esc(url)}" target="_blank" rel="noopener noreferrer"${tip ? ` title="${esc(tip)}"` : ''}>${esc(text)}</a>`;

function ticketHtml(t: Ticket): string {
  const [repo, n] = t.ref.split('#');
  return link(`https://github.com/${repo}/issues/${n}`, `${repo.split('/').pop()}#${n}`, t.title);
}

function prHtml(p: MergedPr): string {
  const ref = `${p.repo.split('/').pop()}#${p.n}`;
  const closes = (p.closes || []).map(ticketHtml).join(', ');
  return `<li><div>${link(`https://github.com/${p.repo}/pull/${p.n}`, p.title || ref)}</div>`
    + `<div class="muted small">${esc(ref)} &middot; merged ${esc(fmtDayTime(p.at * 1000))} &middot; ${closes ? `closed ${closes}` : 'closed no ticket'}</div></li>`;
}

export function groupsHtml(groups: Group[]): string {
  return groups.map((g) => `<section class="mh-board"><h3>${g.label && g.label !== g.name ? `<span class="btag">${esc(g.label)}</span> ` : ''}${esc(g.name)} <span class="muted">${g.prs.length}</span></h3>`
    + `<ul>${g.prs.map(prHtml).join('')}</ul></section>`).join('');
}

const span = (days: number): string => (days === 1 ? 'last day' : `last ${days} days`);

export function createMergedHistory(root: ParentNode, o: {
  fetch: (url: string, init?: RequestInit) => Promise<Response>;
  days: () => number;
  covered?: () => boolean;                // something over the list takes Escape
  onToggle?: (open: boolean) => void;
  opener?: () => HTMLElement | null;      // gets the focus when the list closes
  below?: () => Element | null;           // what the list must not cover
}) {
  const el = (id: string) => root.querySelector(`#${id}`) as HTMLElement;
  const panel = el('merged-history');
  const body = el('mh-body');
  let data: HistoryData | null = null;
  let error = '';
  let loading = false;
  let drawn = '';

  function place(): void {
    if (panel.hidden) return;
    const over = o.below?.();
    const gap = over ? over.getBoundingClientRect().bottom - panel.parentElement!.getBoundingClientRect().top : 0;
    panel.style.setProperty('--mh-top', `${Math.max(0, Math.round(gap))}px`);
  }

  function draw(): void {
    if (panel.hidden) return;
    place();
    const days = o.days();
    let html: string;
    if (data) {
      const groups = groupsOf(data, days);
      const n = groups.reduce((s, g) => s + g.prs.length, 0);
      el('mh-count').textContent = `${n} ${n === 1 ? 'PR' : 'PRs'} merged in the ${span(days)}`;
      el('mh-range').textContent = `${fmtDayTime((data.generated_at - days * DAY) * 1000)} to ${fmtDayTime(data.generated_at * 1000)}`
        + (error ? ` (could not refresh: ${error})` : '');
      html = groupsHtml(groups) || `<p class="muted">No PRs merged in the ${span(days)}.</p>`;
    } else {
      el('mh-count').textContent = `PRs merged in the ${span(days)}`;
      el('mh-range').textContent = '';
      html = error ? `<p class="error">Could not load the merged PRs: ${esc(error)}</p>` : '<p class="muted">Loading...</p>';
    }
    if (html === drawn) return;   // a refresh with no change keeps the focus and the selection
    const top = body.scrollTop;
    const href = body.contains(document.activeElement) ? document.activeElement!.getAttribute('href') : null;
    body.innerHTML = drawn = html;
    body.scrollTop = top;
    if (href) ([...body.querySelectorAll('a')].find((a) => a.getAttribute('href') === href) || panel).focus({ preventScroll: true });
  }

  async function refresh(): Promise<void> {
    if (panel.hidden || loading) return;
    loading = true;
    try {
      const res = await o.fetch(MH_API, { cache: 'no-store' });
      const d = await res.json();
      if (!res.ok || !d.ok) throw new Error(d.error || `HTTP ${res.status}`);
      if (!data || d.generated_at >= data.generated_at) data = d;
      error = '';
    } catch (e) {
      error = (e as Error).message;   // the list on screen stays
    } finally {
      loading = false;
    }
    draw();
  }

  function open(): void {
    if (!panel.hidden) return;
    panel.hidden = false;
    o.onToggle?.(true);
    draw();
    panel.focus({ preventScroll: true });
    void refresh();
  }

  function close(): void {
    if (panel.hidden) return;
    const focused = panel.contains(document.activeElement);
    panel.hidden = true;
    o.onToggle?.(false);
    if (focused) o.opener?.()?.focus({ preventScroll: true });
  }

  el('mh-close').addEventListener('click', close);
  // In the capture phase, and no other listener gets this Escape: it closes only the list.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || panel.hidden || o.covered?.()) return;
    e.stopImmediatePropagation();
    close();
  }, true);
  onDisplayTz(draw);
  window.addEventListener('resize', place);

  return { open, close, toggle: () => (panel.hidden ? open() : close()), refresh, draw, place, isOpen: () => !panel.hidden };
}
