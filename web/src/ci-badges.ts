// <ci-badges>: the last hourly full CI run of each repo as one small button in the header, beside the
// RAM and disk bars (tangentswarm #1071). A button has only its label and an icon of the status.
// A click opens everything about the run; a second click, a click outside or Escape closes it.
// update(data) takes the windows snapshot (`full_ci` and `swarm_ci`, full-ci.ts).
import { ciBadge, fullCiHtml } from './full-ci.ts';
import type { CiState, FullCi } from './full-ci.ts';
import { EDGE, placePop } from './host-bars.ts';

const PARTS = [
  { id: 'full-ci', key: 'full_ci', label: 'MN' },
  { id: 'swarm-ci', key: 'swarm_ci', label: 'swarm' },
] as const;
type Id = typeof PARTS[number]['id'];
export type CiData = { full_ci?: FullCi | null; swarm_ci?: FullCi | null };

const icon = (body: string) =>
  `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
// The shape differs too, not only the color. All have the same size, so a new status moves nothing.
const ICON: Record<CiState, string> = {
  pass: icon('<circle cx="8" cy="8" r="6.5"/><path d="M5 8.2l2.1 2.1L11 6"/>'),
  fail: icon('<circle cx="8" cy="8" r="6.5"/><path d="M5.7 5.7l4.6 4.6M10.3 5.7l-4.6 4.6"/>'),
  running: icon('<path d="M8 1.5A6.5 6.5 0 1 1 1.5 8"/>'),
  unknown: icon('<circle cx="8" cy="8" r="6.5" stroke-dasharray="2 2.5"/><path d="M6.3 6.4a1.8 1.8 0 1 1 1.7 2.4M8 11.6v.1" stroke-width="1.5"/>'),
};

export class CiBadges extends HTMLElement {
  private openId: Id | null = null;
  private drawn = new Map<Id, string>();

  connectedCallback(): void {
    if (!this.firstElementChild) this.build();
    document.addEventListener('click', this.onDocClick);
    document.addEventListener('keydown', this.onKey);
    window.addEventListener('resize', this.place);
  }

  disconnectedCallback(): void {
    document.removeEventListener('click', this.onDocClick);
    document.removeEventListener('keydown', this.onKey);
    window.removeEventListener('resize', this.place);
    this.show(null);
  }

  // Only what changed is drawn again: a push keeps the focus, the scroll and the open details.
  update(data: CiData | null | undefined): void {
    for (const p of PARTS) {
      const run = data?.[p.key];
      const badge = ciBadge(run, p.label);
      const btn = this.btn(p.id);
      (btn.parentElement as HTMLElement).hidden = !badge;   // an older server, or no run yet
      if (!badge) {
        if (this.openId === p.id) this.show(null);
        continue;
      }
      if (btn.dataset.state !== badge.state) {
        btn.dataset.state = badge.state;
        btn.querySelector('.ci-icon')!.innerHTML = ICON[badge.state];
      }
      btn.querySelector('.ci-label')!.textContent = badge.label;
      btn.title = badge.title;
      btn.setAttribute('aria-label', badge.title);
      const pop = this.pop(p.id);
      pop.setAttribute('aria-label', `${badge.label} test details`);
      const html = fullCiHtml(run);
      if (this.drawn.get(p.id) !== html) pop.innerHTML = html;
      this.drawn.set(p.id, html);
    }
    this.place();
  }

  private build(): void {
    this.innerHTML = PARTS.map(({ id }) => `<span class="ci" hidden>`
      + `<button type="button" id="${id}" class="ci-btn" aria-expanded="false" aria-controls="${id}-detail">`
      + `<span class="ci-icon"></span><span class="ci-label"></span></button>`
      + `<div id="${id}-detail" class="ci-pop" role="group" hidden></div></span>`).join('');
    for (const { id } of PARTS) this.btn(id).addEventListener('click', () => this.show(this.openId === id ? null : id));
  }

  private btn(id: Id): HTMLElement { return this.querySelector(`#${id}`) as HTMLElement; }
  private pop(id: Id): HTMLElement { return this.querySelector(`#${id}-detail`) as HTMLElement; }

  private show(id: Id | null): void {
    this.openId = id;
    for (const p of PARTS) {
      this.pop(p.id).hidden = p.id !== id;
      this.btn(p.id).setAttribute('aria-expanded', String(p.id === id));
    }
    this.place();
  }

  // A long list of suites scrolls inside the details.
  private place = (): void => {
    if (!this.openId) return;
    const btn = this.btn(this.openId), pop = this.pop(this.openId);
    placePop(btn, pop);
    const height = window.visualViewport?.height ?? window.innerHeight;
    pop.style.maxHeight = `${Math.max(80, Math.round(height - btn.getBoundingClientRect().bottom - EDGE))}px`;
  };
  private onDocClick = (e: Event): void => { if (this.openId && !e.composedPath().includes(this)) this.show(null); };
  private onKey = (e: KeyboardEvent): void => {
    if (e.key !== 'Escape' || !this.openId) return;
    const id = this.openId;
    const inside = this.pop(id).contains(document.activeElement);
    this.show(null);
    if (inside) this.btn(id).focus();   // the focus was on a link that is hidden now
  };
}

if (!customElements.get('ci-badges')) customElements.define('ci-badges', CiBadges);
