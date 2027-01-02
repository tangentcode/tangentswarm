// <usage-strip>: one tiny 0-100% bar per account, at the very top of the status page
// (tangentswarm #434). update(data) takes an /status/api/limits answer; the bar math is in
// usage-bars.ts. A bar is an outline with a clear background and a fill for the used share.
// GitHub has two lines in one bar (REST core and GraphQL), the smaller one in front.
// An account with no number is an empty outline marked "unknown". An account with only local token
// counts (Muse, #1077) has the count and no outline: a count is not a share of a limit.
// A click on a bar opens its detail (plan, windows, reset times, source) under the strip;
// a second click, or Escape anywhere on the page, closes it.
// The strip is the only place that shows the limits (tangentswarm #548), so it also shows a
// failed load: fail(why) writes the error while there are no bars. Bars on screen stay.
import { onDisplayTz, tzFormat, tzLabel } from './display-tz.ts';
import { barOf, usedPct, type Bar, type LimitAccount, type LimitWindow, type TokenCount, type TokenTotals } from './usage-bars.ts';

export interface LimitsAnswer {
  ok: boolean;
  generated_at?: number;
  accounts?: LimitAccount[];
}

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

function resetTime(epochS: number | null | undefined): string {
  if (!epochS) return '';
  const ms = epochS * 1000;
  return `${tzFormat('en-US', { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }).format(new Date(ms))} ${tzLabel(ms)}`;
}

// The width of a fill is built from a number only, never from the answer's text.
function width(p: number): string {
  return `${(Math.round(p * 10) / 10).toFixed(1)}%`;
}

export function barHtml(b: Bar, i: number, open: boolean, name = ''): string {
  const fills = b.lines.map((l) => `<span class="ufill u-${esc(l.shade)}" style="width:${width(l.pct)}"></span>`).join('');
  const tip = b.unknown ? `${b.label}: unknown` : b.tokens ? `${b.label}: ${b.text} on this host`
    : `${b.label}: ${b.lines.map((l) => `${l.label} ${l.used}% used`).join(', ')}`;
  const cls = ['ubar', b.unknown ? 'unknown' : '', b.tokens ? 'tokens' : '', b.blocked ? 'blocked' : '', open ? 'open' : ''].filter(Boolean).join(' ');
  return `<button type="button" class="${cls}" data-i="${i}" data-name="${esc(name)}" title="${esc(tip)}" aria-expanded="${open}">`
    + `<span class="ulabel">${esc(b.label)}</span>${b.tokens ? '' : `<span class="utrack">${fills}</span>`}`
    + `<span class="upct">${esc(b.text)}</span></button>`;
}

// "6% used, " before the share that is left, so the detail says the number of the bar too (#1076).
function usedText(w: LimitWindow): string {
  const u = usedPct(w);
  return u === null ? '' : `${Math.round(u * 10) / 10}% used, `;
}

const count = (n: number): string => n.toLocaleString('en-US');

function tokenRow(label: string, t: TokenCount, cls = ''): string {
  return `<div class="udw udtok${cls}"><span>${esc(label)}</span><span>${esc(count(t.total))} tokens</span>`
    + `<span class="muted">input ${esc(count(t.input))} (cached ${esc(count(t.cached))}), output ${esc(count(t.output))}</span></div>`;
}

function tokensHtml(t: TokenTotals): string {
  const rows = t.windows.map((w) => tokenRow(w.label, w)
    + w.models.map((m) => tokenRow(m.model || 'model not recorded', m, ' udmodel')).join('')).join('');
  const missed = [t.unreadable ? `${t.unreadable} logs` : '', t.bad_lines ? `${t.bad_lines} log lines` : ''].filter(Boolean).join(' and ');
  return `<div class="small udtokens">Tokens of the sessions on this host (not a share of the subscription):</div>${rows}`
    + (missed ? `<div class="reason small">could not read ${esc(missed)}: the counts can be too low</div>` : '')
    + `<div class="muted small">last activity: ${t.last_activity_at ? esc(resetTime(t.last_activity_at)) : 'none recorded'}</div>`;
}

export function detailHtml(a: LimitAccount): string {
  const ws = (a.windows || []).map((w) => {
    const rem = w.remaining === null || w.remaining === undefined ? 'unknown'
      : w.unit === '%' ? `${usedText(w)}${w.remaining}% left` : `${w.remaining}${w.limit ? ` / ${w.limit}` : ''} ${w.unit || ''} left`;
    return `<div class="udw"><span>${esc(w.label)}</span><span>${esc(rem)}</span>`
      + `<span class="muted">${w.reset_at ? `resets ${esc(resetTime(w.reset_at))}` : ''}</span></div>`;
  }).join('');
  return `<div class="udhead"><strong>${esc(a.name)}</strong>${a.plan ? ` <span class="muted">plan ${esc(a.plan)}</span>` : ''}`
    + `${a.api ? ` <span class="muted small">${esc(a.api)}</span>` : ''}</div>`
    + `${a.reason ? `<div class="reason small">${esc(a.reason)}</div>` : ''}`
    + (ws || (a.tokens ? '' : '<div class="muted small">no window with a number</div>'))
    + (a.tokens ? tokensHtml(a.tokens) : '')
    + `<div class="muted small">source: ${esc(a.source || 'none')}${a.as_of ? ` · as of ${esc(resetTime(a.as_of))}` : ''}</div>`;
}

export class UsageStrip extends HTMLElement {
  private accounts: LimitAccount[] = [];
  private openName: string | null = null;
  private at = 0;
  private offTz: (() => void) | null = null;

  connectedCallback(): void {
    this.addEventListener('click', this.onClick);
    document.addEventListener('keydown', this.onKey);
    this.offTz = onDisplayTz(() => { if (this.accounts.length) this.draw(); });
    if (!this.innerHTML) this.innerHTML = '<div class="ubars"><span class="muted small">limits loading…</span></div>';
  }

  disconnectedCallback(): void {
    this.removeEventListener('click', this.onClick);
    document.removeEventListener('keydown', this.onKey);
    this.offTz?.();
    this.offTz = null;
  }

  // Keep the newest answer only: an HTTP answer can arrive after a newer push.
  update(data: LimitsAnswer | null | undefined): void {
    if (!data || !data.ok || !Array.isArray(data.accounts)) return;
    const t = Number(data.generated_at);
    if (Number.isFinite(t)) {
      if (t < this.at) return;
      this.at = t;
    }
    this.accounts = data.accounts;
    this.draw();
  }

  fail(why: unknown): void {
    if (this.accounts.length) return;
    this.style.display = '';
    this.innerHTML = `<div class="ubars"><span class="error-text small">limits: ${esc(why)}</span></div>`;
  }

  get openAccount(): string | null {
    return this.openName;
  }

  // A redraw replaces the buttons, so the focused bar is found again by its account name and
  // gets the focus back (a click, a key, Escape and a live update all redraw).
  draw(): void {
    const had = this.contains(document.activeElement) ? (document.activeElement as HTMLElement) : null;
    const focusName = had && had.dataset.name !== undefined ? had.dataset.name : null;
    // No configured account (tangentswarm #659): hide the strip, so no empty line shows.
    this.style.display = this.accounts.length ? '' : 'none';
    const bars = this.accounts.map((a, i) => barHtml(barOf(a), i, a.name === this.openName, a.name)).join('');
    const open = this.accounts.find((a) => a.name === this.openName);
    if (!open) this.openName = null;
    this.innerHTML = `<div class="ubars">${bars}</div>${open ? `<div class="udetail">${detailHtml(open)}</div>` : ''}`;
    if (focusName !== null) {
      const i = this.accounts.findIndex((a) => a.name === focusName);
      const b = i >= 0 ? (this.querySelector(`button.ubar[data-i="${i}"]`) as HTMLElement | null) : null;
      if (b) b.focus();
    }
  }

  private onClick = (e: Event): void => {
    const b = (e.target as Element).closest('button.ubar') as HTMLElement | null;
    if (!b) return;
    const a = this.accounts[Number(b.dataset.i)];
    if (!a) return;
    this.openName = this.openName === a.name ? null : a.name;
    this.draw();
  };

  private onKey = (e: KeyboardEvent): void => {
    if (e.key === 'Escape' && this.openName) {
      this.openName = null;
      this.draw();
    }
  };
}

if (!customElements.get('usage-strip')) customElements.define('usage-strip', UsageStrip);
