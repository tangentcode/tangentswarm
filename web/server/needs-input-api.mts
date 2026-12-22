// The write request of the reply box in the Needs Input popover (tangentswarm #832,
// docs/needs-input-reply.md). Pure checks, so they are tested without a server.
//
//   POST /status/api/needs-input/reply
//     {"repo": "owner/name", "pr": 7, "question_at": "<ISO>", "text": "...", "id": "<uuid>"}
//     or "issue": 12 in place of "pr", with an optional "to": "<column>"
//
// The login, origin and content type checks are refuseWrite of merge-queue-api.mts. The Python
// script (needs_input_reply.py) gets the request on stdin and checks the card and the question.
import type { Refusal } from './merge-queue-api.mts';

export const NIR_REPLY = '/status/api/needs-input/reply';
export const NIR_MAX_BODY = 8192;
export const NIR_MAX_TEXT = 4000;        // as needs_input_reply.MAX_TEXT
// Less than needs_input_reply.CLAIM_S: a claim that another run may take has no live run.
export const NIR_TIMEOUT_MS = 45000;

const REPO_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]*\/[A-Za-z0-9_][A-Za-z0-9_.-]*$/;
const ID_RE = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const bad = (error: string): Refusal => ({ status: 400, error });

// The stdin of needs_input_reply.py and the card's ref, or a refusal.
export function replyInput(text: string): { json: string; ref: string } | Refusal {
  let b: any;
  try { b = JSON.parse(text); } catch { return bad('the body is not JSON'); }
  if (!b || typeof b !== 'object' || Array.isArray(b)) return bad('the body must be a JSON object');
  if (typeof b.repo !== 'string' || !REPO_RE.test(b.repo)) return bad('repo must be owner/name');
  const kinds = ['pr', 'issue'].filter((k) => b[k] !== undefined && b[k] !== null);
  const n = b[kinds[0]];
  if (kinds.length !== 1 || !Number.isInteger(n) || n <= 0) return bad('give one of pr and issue, a number');
  if (typeof b.text !== 'string' || !b.text.trim()) return bad('the text is empty');
  if ([...b.text].length > NIR_MAX_TEXT) return bad(`the text is longer than ${NIR_MAX_TEXT} characters`);
  if (typeof b.id !== 'string' || !ID_RE.test(b.id)) return bad('id must be a UUID');
  if (typeof b.question_at !== 'string' || !Number.isFinite(Date.parse(b.question_at))) return bad('question_at must be an ISO time');
  const to = b.to || undefined;
  if (to !== undefined && (typeof to !== 'string' || to.length > 100 || kinds[0] !== 'issue')) return bad('only a question on an issue takes a column');
  return {
    json: JSON.stringify({ repo: b.repo, [kinds[0]]: n, question_at: b.question_at, text: b.text, id: b.id, to }),
    ref: `${b.repo}#${n}`,
  };
}
