// The reply box under a Needs Input question in the row popover (tangentswarm #832,
// docs/needs-input-reply.md). One text box and one Send button. Send posts the text as a comment
// on the card that waits; swarm-webhook gives it to the worker and moves the card.
//
// A question on an issue with no PR has no worker. Its box also has a menu: "Leave as-is", or a
// column of that board that accepts tickets (Row.ticketColumns, from the live board).
//
// The text of each card is kept in sessionStorage, so a reload does not lose it. Each reply has
// an id. A retry of the same text sends the same id, so the server posts it once. A changed text
// is another reply and gets a new id. So does the same text for a newer question: a reply answers
// one question (Codex on PR #833).
import type { Mark, WhyQuestion } from './table-view.ts';

export const REPLY_API = '/status/api/needs-input/reply';
export const MAX_TEXT = 4000;   // as needs_input_reply.MAX_TEXT
const STORE = 'swarm-status:reply:';

export type Target = { repo: string; number: number; kind: 'pr' | 'issue'; columns: string[] };
// phase 'unmoved': the reply is posted, but the issue card did not move; Send tries only the move.
export type Reply = {
  text: string; id: string; sent: string; to: string;
  asked: number; // the question that id was made for
  phase: 'edit' | 'sending' | 'posted' | 'unmoved';
  note: string; login: boolean; url: string; moved: string;
  at: number;    // the question that the posted (or unmoved) reply answers
};
// questionAt: the question on screen. One that is newer than a posted reply opens an empty box.
export type ReplyOf = (t: Target, questionAt?: number) => Reply;

const esc = (s: unknown): string =>
  String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
export const targetKey = (t: { repo: string; number: number }): string => `${t.repo}#${t.number}`.toLowerCase();

// The card that a reply to q goes to, from the row's cards in Needs Input: the PR that waits, or
// the issue when no PR waits. null when more than one card can be meant and q is on none of them.
export function replyTarget(marks: Mark[], q: WhyQuestion, columns: string[]): Target | null {
  const byKey = new Map<string, Target>();
  for (const m of marks) {
    if (!m.number || !m.repo || m.kind === 'note') continue;
    const t: Target = { repo: m.repo, number: m.number, kind: m.kind, columns: m.kind === 'issue' ? columns : [] };
    byKey.set(targetKey(t), t);
  }
  const all = [...byKey.values()];
  const prs = all.filter((t) => t.kind === 'pr');
  const pick = prs.length ? prs : all;
  return pick.find((t) => targetKey(t) === (q.on || '').toLowerCase()) || (pick.length === 1 ? pick[0] : null);
}

// The box. The text itself is not in the HTML: main.ts sets it, so a draw does not lose the caret.
export function replyHtml(t: Target | null, q: WhyQuestion, of: ReplyOf): string {
  if (!t) return '<div class="preply muted">More than one card of this row waits. Answer on GitHub.</div>';
  const s = of(t, q.at);
  const name = `${t.kind === 'issue' ? 'issue ' : ''}#${t.number}`;
  const url = /^https:\/\/github\.com\//.test(s.url) ? s.url : '';
  const posted = `Posted on ${name}${url ? ` (<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">link</a>)` : ''}.`;
  if (s.phase === 'posted') {
    const next = t.kind === 'pr' ? ' The swarm resumes the worker.' : s.moved ? ` Moved the card to ${esc(s.moved)}.` : '';
    return `<div class="preply" role="status">${posted}${next}</div>`;
  }
  const attr = `data-reply="${esc(targetKey(t))}"`;
  if (s.phase === 'unmoved') {
    return `<div class="preply" ${attr} role="status">${posted} The card did not move to ${esc(s.to)}: ${esc(s.note)} `
      + '<button type="button" class="btn preply-send">Try the move again</button></div>';
  }
  const busy = s.phase === 'sending';
  const off = busy ? ' disabled' : '';
  const menu = t.kind === 'issue'
    ? `<label>Then <select class="preply-to"${off}><option value="">Leave as-is</option>${t.columns.map((c) =>
      `<option value="${esc(c)}"${c === s.to ? ' selected' : ''}>Move to ${esc(c)}</option>`).join('')}</select></label> `
    : '';
  const login = s.login ? ' <a href="/site-login">Sign in</a>' : '';
  const note = busy ? 'Sending...' : s.note;
  return `<div class="preply" ${attr}>`
    + `<textarea class="preply-text" rows="3" maxlength="${MAX_TEXT}" aria-label="Your reply" placeholder="Reply on ${esc(name)}"${off}></textarea>`
    + `<div class="preply-bar">${menu}<button type="button" class="btn preply-send"${off}>Send</button> `
    + `<span class="preply-note" role="status">${esc(note)}${login}</span></div></div>`;
}

export function newId(): string {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();   // only on https and localhost
  const h = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('');
  return [h.slice(0, 8), h.slice(8, 12), h.slice(12, 16), h.slice(16, 20), h.slice(20)].join('-');
}

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
export type RepliesOpts = {
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  store?: Store | null;
  changed?: () => void;           // draw the popover again
  settled?: (t: Target) => void;  // the server answered: the question may be old now
  makeId?: () => string;
};

export function createReplies(o: RepliesOpts) {
  const makeId = o.makeId ?? newId;
  const changed = o.changed ?? (() => {});
  const all = new Map<string, Reply>();

  function get(t: Target, questionAt = 0): Reply {
    const k = targetKey(t);
    let s = all.get(k);
    if (!s) {
      let d: Record<string, unknown> = {};
      try { d = JSON.parse(o.store?.getItem(STORE + k) || '{}') || {}; } catch { /* no draft */ }
      const str = (x: unknown): string => (typeof x === 'string' ? x : '');
      s = { text: str(d.text), id: str(d.id), sent: str(d.sent), to: str(d.to), asked: Number(d.asked) || 0, phase: 'edit', note: '', login: false, url: '', moved: '', at: 0 };
      all.set(k, s);
    }
    if ((s.phase === 'posted' || s.phase === 'unmoved') && questionAt > s.at) {
      const note = s.phase === 'unmoved' ? 'Your last reply is posted, but the card did not move: a new question came in.' : '';
      Object.assign(s, { text: '', id: '', sent: '', to: '', asked: 0, phase: 'edit', note, login: false, url: '', moved: '' });
      save(t, s);
    }
    if (s.to && s.phase === 'edit' && !t.columns.includes(s.to)) s.to = '';   // the column is gone from the board
    return s;
  }
  function save(t: Target, s: Reply): void {
    const k = STORE + targetKey(t);
    try {
      if (s.text) o.store?.setItem(k, JSON.stringify({ text: s.text, id: s.id, sent: s.sent, to: s.to, asked: s.asked }));
      else o.store?.removeItem(k);
    } catch { /* no storage: the text lasts until the reload */ }
  }

  function edit(t: Target, v: { text?: string; to?: string }): void {
    const s = get(t);
    if (s.phase === 'sending' || s.phase === 'unmoved') return;
    if (s.phase === 'posted') Object.assign(s, { phase: 'edit', note: '', url: '', moved: '' });   // a new question
    if (v.text !== undefined) s.text = v.text;
    if (v.to !== undefined) s.to = v.to;
    save(t, s);
  }

  async function send(t: Target, shownAt: number): Promise<void> {
    const s = get(t, shownAt);
    if (s.phase === 'sending') return;
    const moveOnly = s.phase === 'unmoved';
    const questionAt = moveOnly ? s.at : shownAt;   // the move belongs to the answered question
    const text = (moveOnly ? s.sent : s.text).trim();
    if (!text) { Object.assign(s, { note: 'Type a reply first.', login: false }); changed(); return; }
    if (!s.id || s.sent !== text || s.asked !== questionAt) Object.assign(s, { id: makeId(), sent: text, asked: questionAt });
    save(t, s);   // before the request: a reload in the middle retries with the same id
    Object.assign(s, { phase: 'sending', note: '', login: false });
    changed();
    const back = (note: string, login = false) => Object.assign(s, { phase: moveOnly ? 'unmoved' : 'edit', note, login });
    try {
      const res = await o.fetch(REPLY_API, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
        body: JSON.stringify({ repo: t.repo, [t.kind]: t.number, question_at: new Date(questionAt * 1000).toISOString(),
          text, id: s.id, ...(s.to ? { to: s.to } : {}) }),
      });
      const d = await res.json().catch(() => ({})) as Record<string, any>;
      if (res.ok && d.ok) {
        const failed = !!(s.to && d.move_error);
        Object.assign(s, { phase: failed ? 'unmoved' : 'posted', note: failed ? String(d.move_error) : '',
          url: String(d.url || ''), moved: String(d.moved || ''), at: questionAt });
        if (!failed) Object.assign(s, { text: '', id: '', sent: '', to: '' });
        save(t, s);
      } else if (res.status === 401 || res.status === 403) back('Sign in again.', true);
      else if (res.status === 409 || res.status === 400 || res.status === 413) back(String(d.error || `HTTP ${res.status}`));
      else back(`Not posted. Try again. ${String(d.error || `HTTP ${res.status}`)}`);
    } catch {
      back('Not posted. Try again.');   // no answer: the same id finds a reply that did reach GitHub
    }
    changed();
    o.settled?.(t);
  }

  return { get, edit, send };
}
