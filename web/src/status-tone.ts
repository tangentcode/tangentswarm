// The color of a workflow status (tangentswarm #782, #917): one mapping for the squares of the
// Table view, the worker icons and the column backgrounds (#999). style.css gives each tone its color ([data-tone]).
// This file is plain data and strings, so it is tested in node.

// active: green, review: blue, human: gold, blocked: red, queue: purple, done: dim.
// Triage and Discuss wait for a person too: gold (#843).
// Ready comes right before the merge, so it has the purple of Merging (#999).
// Any other column (Inbox, Backlog, Deferred, ...) has no tone: muted.
export type Tone = 'active' | 'review' | 'human' | 'blocked' | 'queue' | 'done' | '';
const TONES: Record<string, Tone> = {
  'in progress': 'active', 'active': 'active',
  'auto review': 'review',
  'needs input': 'human', 'human review': 'human', 'triage': 'human', 'discuss': 'human',
  'blocked': 'blocked',
  'pre-merge': 'queue', 'merge queue': 'queue', 'staging': 'queue', 'merging': 'queue',  // #795
  'ready': 'queue',  // #999
  'done': 'done', 'canceled': 'done', 'cancelled': 'done',
};
export const statusTone = (column: string | null | undefined): Tone =>
  TONES[String(column || '').trim().toLowerCase()] || '';
// The tone of a column as an attribute of its background (#999); style.css mixes a little of the
// color into the dark gray. A column with no tone has no attribute and stays gray.
export const toneAttr = (column: string | null | undefined): string => {
  const tone = statusTone(column);
  return tone ? ` data-tone="${tone}"` : '';
};

// The workflow status of a ticket (#917): the status of its PR, else its own status. prs: the
// statuses of its linked PRs. A PR that is done has no work left, so it does not count: a ticket
// that is still open after its merge shows its own status. With more than one PR, the one that
// needs attention first gives the status: it waits for a person, is blocked, is worked on, is in
// review, is in the merge stages, is Ready, then any other. A tie keeps the first.
const PR_ORDER: Tone[] = ['human', 'blocked', 'active', 'review', 'queue', ''];
export function effectiveStatus(own: string, prs: string[]): string {
  let best = own;
  let rank = Infinity;
  for (const s of prs) {
    let i = PR_ORDER.indexOf(statusTone(s));
    if (i >= 0 && s.trim().toLowerCase() === 'ready') i += 0.5;   // the tone of Merging, but after it
    if (i >= 0 && i < rank) { best = s; rank = i; }
  }
  return best;
}
