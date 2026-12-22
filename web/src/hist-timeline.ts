// The time breakdown of the event history popup (tangentswarm #675): one stacked bar of where
// the time of a Table row went, from its first event to its merge or Done (or to now), in seven
// phases. issue_events.py gives each event a phase signal; timeSpans() turns them into spans.
// A click on a block or a legend pill filters the event list to that phase or that one span.

import { tzFormat, tzLabel, tzOffset } from './display-tz.ts';

export type Phase = 'dev' | 'review' | 'tests' | 'ci' | 'input' | 'blocked' | 'wait';
export const PHASES: Phase[] = ['dev', 'review', 'tests', 'ci', 'input', 'blocked', 'wait'];
export const PHASE_NAME: Record<Phase, string> = {
  dev: 'Active dev', review: 'Review', tests: 'Tests', ci: 'CI',
  input: 'Waiting on input', blocked: 'Blocked', wait: 'Waiting',
};

// The fields of an event that the timeline reads (a HistEvent of table-view.ts).
export type TimedEvent = { t?: number; phase?: string; what?: string; response?: string };

export type Span = {
  phase: Phase; start: number; end: number;   // ms; end is the start of the next span
  events: number;                              // the events in [start, end)
  reasons: string[];                           // what began the span, and later what kept it
};

// The filter of the list: all the spans of a phase, or the one span at index `span`.
export type HistFilter = { phase: Phase; span?: number } | null;

const reasonOf = (e: TimedEvent): string => String(e.response || e.what || '').replace(/\s+/g, ' ').trim().slice(0, 90);

// The spans of the events (oldest first is not needed: they are sorted here). The signals:
//   dev, review, tests, ci, input, blocked, wait   that phase starts
//   dev?     In Progress or Active: dev, unless the worker is idle (tangentswarm #718)
//   wait?    a Codex round ended: wait
//   held     a resume is held: wait; the worker is idle until it starts (dev)
//   stop     the worker stopped or was parked: dev ends (wait), any other phase stays; the
//            worker is idle until it starts again (dev)
// Idle: a column move (dev?) starts no worker, so it does not end the wait of a parked worker.
//   review?  ready for review: review, when it ends dev
//   end      merged, closed or Done: the bar ends here when the row is done
// Hold (#845): a card in an input or Blocked column stays there until a column move. So after a
// worker, a review or a held resume, wait means input or blocked again until the card moves.
// Anything else is a tick only. The bar starts at the first event, in wait (the time before a
// worker starts). It ends at the last end signal of a done row, else at now. Adjacent spans of
// one phase merge.
export function timeSpans(events: TimedEvent[], done: boolean, now: number): Span[] {
  const evs = events.filter((e) => Number(e.t) > 0)
    .map((e) => ({ e, t: Number(e.t) * 1000 }))
    .sort((a, b) => a.t - b.t);
  if (!evs.length) return [];
  const start = evs[0].t;
  let end = now;
  if (done) {
    const ends = evs.filter((x) => x.e.phase === 'end');
    end = ends.length ? ends[ends.length - 1].t : evs[evs.length - 1].t;
  }
  end = Math.max(end, start);
  // the changes of phase: [time, phase, reason]
  const marks: [number, Phase, string][] = [[start, 'wait', 'before the work started']];
  let cur = 'wait' as Phase;
  let idle = false;   // a held resume, a stop or a park since the last worker start
  let hold = 'wait' as Phase;   // input or blocked while the card is in such a column (#845)
  const set = (t: number, p: Phase, e: TimedEvent) => { cur = p; marks.push([t, p, reasonOf(e)]); };
  for (const { e, t } of evs) {
    if (t > end) break;
    switch (e.phase) {
      case 'dev': idle = false; set(t, 'dev', e); break;
      case 'dev?':
        hold = 'wait';
        if (!idle) set(t, 'dev', e);
        else if (cur === 'input' || cur === 'blocked') set(t, 'wait', e);   // it left the column, no worker yet
        break;
      case 'held': idle = true; set(t, hold, e); break;
      case 'wait?': set(t, hold, e); break;
      case 'stop': idle = true; if (cur === 'dev') set(t, hold, e); break;
      case 'review': set(t, 'review', e); break;
      case 'review?':
        hold = 'wait';
        if (cur === 'dev') set(t, 'review', e);
        else if (cur === 'input' || cur === 'blocked') set(t, 'wait', e);
        break;
      case 'input': case 'blocked': hold = e.phase; set(t, hold, e); break;
      case 'tests': case 'ci': case 'wait': hold = 'wait'; set(t, e.phase, e); break;
      case 'end': hold = 'wait'; if (t < end) set(t, 'wait', e); break;   // closed, then work went on
      default: break;
    }
  }
  const spans: Span[] = [];
  marks.forEach(([t, p, why], i) => {
    const to = i + 1 < marks.length ? marks[i + 1][0] : end;
    if (to <= t && (spans.length || i + 1 < marks.length)) return;   // no length: the next one takes over
    const last = spans[spans.length - 1];
    if (last && last.phase === p) {
      last.end = to;
      if (why && !last.reasons.includes(why)) last.reasons.push(why);
    } else {
      spans.push({ phase: p, start: t, end: to, events: 0, reasons: why ? [why] : [] });
    }
  });
  for (const { t } of evs) {
    const s = spanAt(spans, t);
    if (s) s.events += 1;
  }
  return spans;
}

// The span that holds time t (ms): start <= t < end, and the last span holds its end too.
// Before the first span: none; after the end: the last span (events after a merge).
export function spanAt(spans: Span[], t: number): Span | null {
  if (!spans.length || t < spans[0].start) return null;
  for (const s of spans) if (t < s.end) return s;
  return spans[spans.length - 1];
}

// The total time of each phase in ms.
export function phaseTotals(spans: Span[]): Record<Phase, number> {
  const out = { dev: 0, review: 0, tests: 0, ci: 0, input: 0, blocked: 0, wait: 0 } as Record<Phase, number>;
  for (const s of spans) out[s.phase] += s.end - s.start;
  return out;
}

// The spans the filter selects.
export function selected(spans: Span[], f: HistFilter): Span[] {
  if (!f) return spans;
  if (f.span !== undefined) {
    const s = spans[f.span];
    return s && s.phase === f.phase ? [s] : [];
  }
  return spans.filter((s) => s.phase === f.phase);
}

// The events that the filter keeps: those in the selected spans. No filter: all.
export function filterEvents<E extends TimedEvent>(events: E[], spans: Span[], f: HistFilter): E[] {
  if (!f) return events;
  const sel = selected(spans, f);
  return events.filter((e) => {
    const s = spanAt(spans, Number(e.t) * 1000);
    return !!s && sel.includes(s);
  });
}

// The next filter after a click on a block (span index) or a pill (no index): a click on the
// one that is on clears the filter.
export function clickFilter(f: HistFilter, phase: Phase, span?: number): HistFilter {
  if (f && f.phase === phase && f.span === span) return null;
  return span === undefined ? { phase } : { phase, span };
}

// A duration: 45s, 12m, 2h 31m, 3d 4h.
export function fmtDur(ms: number): string {
  const m = Math.floor(Math.max(0, ms) / 60000);
  if (m < 1) return `${Math.floor(Math.max(0, ms) / 1000)}s`;
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return m % 60 ? `${h}h ${m % 60}m` : `${h}h`;
  return h % 24 ? `${Math.floor(h / 24)}d ${h % 24}h` : `${Math.floor(h / 24)}d`;
}

// A clock time in the display zone (display-tz.ts): 4:15 PM; with the day when the bar is longer than a day: Dec 17 4:15 PM.
export function fmtClock(ms: number, withDay = false): string {
  const o: Intl.DateTimeFormatOptions = { hour: 'numeric', minute: '2-digit' };
  if (withDay) Object.assign(o, { month: 'short', day: 'numeric' });
  return tzFormat('en-US', o).format(new Date(ms)).replace(',', '');
}

const dayOf = (ms: number): string => tzFormat('en-US', { year: 'numeric', month: 'numeric', day: 'numeric' }).format(new Date(ms));

// The clock marks between start and end: at most about 5, on round times of the display zone.
const STEPS = [15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080].map((m) => m * 60000);
export function clockMarks(start: number, end: number): number[] {
  const len = end - start;
  if (!(len > 0)) return [];
  const step = STEPS.find((s) => len / s <= 5) || STEPS[STEPS.length - 1];
  const off = tzOffset(start);   // so day marks fall on midnight of the display zone
  const out: number[] = [];
  let t = Math.ceil((start + off) / step) * step - off;
  for (; t < end && out.length < 12; t += step) if (t > start) out.push(t);
  return out;
}

function esc(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
}

// The timeline block of the popup: clock labels, the stacked bar with event ticks, the dots
// under it, the legend pills and, with a filter, the filter line. '' when there is no span.
export function timelineHtml(spans: Span[], events: TimedEvent[], f: HistFilter, done: boolean): string {
  if (!spans.length) return '';
  const start = spans[0].start;
  const end = spans[spans.length - 1].end;
  const len = Math.max(1, end - start);
  const withDay = dayOf(start) !== dayOf(end);
  const x = (t: number) => Math.min(100, Math.max(0, ((t - start) / len) * 100));
  const sel = selected(spans, f);
  const blocks = spans.map((s, i) => {
    const on = !!f && sel.includes(s);
    const cls = `tl-block ph-${s.phase}${f ? (on ? ' on' : ' dim') : ''}${f && f.span === i ? ' one' : ''}`;
    const tip = `${PHASE_NAME[s.phase]} \u00b7 ${fmtClock(s.start, withDay)} - ${fmtClock(s.end, withDay)} ${tzLabel(s.end)} \u00b7 ${fmtDur(s.end - s.start)}`
      + (s.reasons.length ? `\n${s.reasons[0]}${s.reasons.length > 1 ? `; later: ${s.reasons[s.reasons.length - 1]}` : ''}` : '')
      + `\n${s.events} ${s.events === 1 ? 'event' : 'events'}`;
    return `<button type="button" class="${cls}" data-phase="${s.phase}" data-span="${i}" style="left:${x(s.start).toFixed(3)}%;width:${(x(s.end) - x(s.start)).toFixed(3)}%" title="${esc(tip)}" aria-label="${esc(tip)}"></button>`;
  }).join('');
  const ts = events.map((e) => Number(e.t) * 1000).filter((t) => t > 0);
  const ticks = ts.map((t) => `<i style="left:${x(t).toFixed(3)}%"></i>`).join('');
  const marks = clockMarks(start, end);
  const labels = `<div class="tl-clock"><span class="tl-c0">${esc(fmtClock(start, withDay))}</span>`
    + marks.filter((t) => x(t) > 8 && x(t) < 88).map((t) => `<span style="left:${x(t).toFixed(3)}%">${esc(fmtClock(t, withDay))}</span>`).join('')
    + `<span class="tl-c1">${esc(done ? fmtClock(end, withDay) : 'now')}</span></div>`;
  const tot = phaseTotals(spans);
  const pills = PHASES.map((p) => {
    const on = !!f && f.phase === p && f.span === undefined;
    const pct = Math.round((tot[p] / len) * 100);
    return `<button type="button" class="tl-pill ph-${p}${on ? ' on' : ''}${tot[p] ? '' : ' none'}" data-phase="${p}" title="${esc(`show only the ${PHASE_NAME[p]} events`)}"><span class="sw"></span>${esc(PHASE_NAME[p])} ${esc(fmtDur(tot[p]))} ${pct}%</button>`;
  }).join('') + `<button type="button" class="tl-all${f ? '' : ' on'}" title="show all the events">All phases</button>`;
  let line = '';
  if (f) {
    const total = sel.reduce((a, s) => a + s.end - s.start, 0);
    const what = f.span === undefined
      ? `Showing ${PHASE_NAME[f.phase]} only \u00b7 ${sel.length} ${sel.length === 1 ? 'span' : 'spans'}, ${fmtDur(total)}`
      : `Showing one ${PHASE_NAME[f.phase]} span \u00b7 ${fmtDur(total)}`;
    const when = sel.slice(0, 6).map((s) => `${fmtClock(s.start, withDay)}-${fmtClock(s.end, withDay)}`).join(', ') + (sel.length > 6 ? ', ...' : '');
    line = `<div class="tl-filter"><span>${esc(what)}${when ? ` \u00b7 ${esc(when)} ${esc(tzLabel(end))}` : ''}</span><button type="button" class="tl-clear" title="show all the events (Escape)">\u00d7 clear filter</button></div>`;
  }
  const head = `<div class="tl-head">Where the time went <span class="muted">${esc(fmtDur(end - start))}${done ? '' : ' so far'} \u00b7 times in ${esc(tzLabel(end))}</span></div>`;
  return `<div class="tv-timeline">${head}${labels}<div class="tl-bar">${blocks}<div class="tl-ticks">${ticks}</div></div><div class="tl-dots">${ticks}</div><div class="tl-legend">${pills}</div>${line}</div>`;
}
