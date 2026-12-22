# Reply to Needs Input from the status page (design)

Status: design, for Michal to review (tangentswarm #789). Nothing here is built.
It builds on #788 (PR #793): the Table row popover shows the newest Needs Input question,
its comment link, and "answered since".

## Goal

Michal reads the question in the popover and answers it there. The answer gets to the
worker, the card goes back into flow, and the event history shows the reply.

## Recommendation: one Send, one path (the GitHub comment)

Add a text box and one **Send** button under the question. No checkboxes in the first
version. Send does one thing: it posts the answer as a comment on the PR that waits (the
PR the question comment is on). The swarm already does everything else from that comment.

Why the comment is enough today (`tangentswarm/webhook.py`):

- `do_relay` -> `answer_by_comment`: a comment by Michal on a PR whose card is in Needs
  Input is his answer. The worker gets it (`deliver_answer`, resumed if parked), and the
  card moves Needs Input -> In Progress. The column is read again just before the move.
- `claim_answer` / `note_answer_text`: the answer revives the worker once per question.
  The same text on the issue and on the PR is sent once (`answer_hash`).
- `older_than_question`: a comment older than the newest question answers nothing.
- `do_issue_comment` -> `answer_on_issue`: an answer on the issue reaches the open PR
  that closes it, if that PR is in Needs Input.
- A question on an issue with no PR: Michal's card move wakes the owner bot for a TRIAGE
  handoff (`do_answered`). See open question 3.
- Every webhook delivery and every action is a row in the events DB (`eventdb`).

So the five routes of the issue map like this:

| Route in #789               | How it happens with one comment                          |
|-----------------------------|----------------------------------------------------------|
| 1. Post to the ticket       | The comment itself.                                      |
| 2. Send to the manager bot  | Not sent by the page. See "The manager bot" below.       |
| 3. Send to the worker       | swarm-webhook relays the comment (`answer_by_comment`).  |
| 4. Move the card into flow  | swarm-webhook moves it to In Progress (same handler).    |
| 5. Record a swarm event     | The page writes one `status-reply` row; the webhook rows follow. |

### No double delivery

The page never sends to the worker or moves the card itself. If it did, the worker could
get the answer twice (once from the page, once from the webhook), or the card could move
while the webhook handler also moves it. With one path, the existing claim per question is
the only dedupe that is needed.

### The manager bot

The owner bot (MinBot on the platform board, MethBot on Project 6) is woken when a card
comes into Needs Input (`needsinput.route`), and it escalates to Michal after 15 minutes.
When Michal answers, the bot does not need the answer: the worker has it and the card is
back in flow. The bot sees the card move like any other. A "tell the bot too" choice is a
possible later addition, as an opt-in checkbox (open question 2).

## Who posts, and how the write is checked

### GitHub identity

The status page server already reads GitHub with `gh auth token` (`server.mts`
`readToken`). On this host that token is Michal's account `tangentstorm`: the swarm posts
its own comments as tangentstorm and marks them with `<!-- swarm-... -->` (`webhook.ours`).
So a comment that the page posts with that token is a comment by Michal, and
`michal_said` takes it as his answer.

Two rules follow:

- The reply must NOT carry a `<!-- swarm-` marker. `ours()` treats every such marker as the
  swarm's own text, and the answer would be ignored. The page uses its own marker:
  `<!-- status-reply id=<uuid> -->` on the last line. A test must check that `ours()` and
  `michal_said()` see this body as Michal's answer.
- The comment body is Michal's text as he typed it, then the marker. No relay wrapper
  ("Michal (...):") is needed, because the author is already tangentstorm.

If the deploy ever runs the page with another token (for example the minbot app), the page
must post the relay form `Michal (<ET time>, status page): <text>`, which `minbot_relay`
already takes as his words (#249). The server picks the form from the login of its token
(`GET /user`, cached), so the comment is always read as Michal's answer.

### Authentication and CSRF

The same rules as the Merge Queue writes (#781, `merge-queue-api.mts` `refuseWrite`):

- `POST /status/api/needs-input/reply`, the only new write path.
- The site login cookie (`site-auth.mts` session) must be good. nginx also asks the gate.
- `Origin` must be present and equal to `Host`. The cookie is `__Host-`, `SameSite=Lax`.
- `Content-Type: application/json` only (a cross-site form cannot send it without CORS).
- A small body cap (8 KiB) and a text cap (4000 characters). Empty text is refused.

The request body:

    {"repo": "tangentcode/platform", "pr": 1081, "question_at": "<ISO time of the question>",
     "text": "...", "id": "<uuid made by the page when the box opens>"}

The server does not trust the page for the target. It reads the PR again
(Python helper, REST only, as `why_card.py` does) and refuses the write when:

- the repo is not one of the boards the page shows (`409 not a swarm repo`);
- the card is no longer in Needs Input (`409 answered already`, with the column);
- the newest question is newer than `question_at` (`409 a new question came`; the popover
  shows the new question and keeps the typed text).

## Idempotency: retries and double clicks

- The page makes one `id` (UUID) per open of the reply box and sends it on every retry.
  The Send button is off while a send runs.
- The server holds a small file `status-replies.json` (state dir), keyed by
  `owner/repo#pr:id`, under an `fcntl` lock with an atomic write. The steps:
  1. Under the lock: an entry with state `posted` -> answer 200 with the old comment URL,
     post nothing. An entry `posting` younger than 60 s -> `409 in progress`.
     Else write `posting`.
  2. Post the comment. Then write `posted` with the comment URL.
  3. If the post fails: remove the entry (the claim is given back), answer 502.
- A post that timed out can have reached GitHub. Before a retry posts, the server lists the
  PR's newest comments and looks for the marker `id=<uuid>`. If it is there, it records
  `posted` and does not post again.
- Even if two comments went out, the webhook claim per question relays only one, and
  `answer_hash` drops the same text on the issue.

Entries expire after 7 days.

## What the popover shows after Send

- While sending: "Sending..." and the button is off.
- 200: "Posted on #1081 (link). The swarm resumes the worker." The box closes. The row
  shows "answered since" (#788) on the next read; the card leaves Needs Input when the
  webhook moves it.
- 409: the reason, in plain words ("Already answered: the card is in In Progress.",
  "A new question came in. Read it first."). The typed text stays in the box.
- 401/403: "Sign in again." with a link to `/site-login`. The text stays.
- 502 or no answer: "Not posted. Try again." The text stays, the same `id` is reused.

The page keeps the typed text in `sessionStorage` per `repo#pr`, so a reload does not lose it.

## The event

The server writes one events DB row after a good post (the outcome, not the attempt):

    source 'status-page', event 'status-reply', repo, pr,
    actor 'site', action 'posted', detail {id, comment_url, question_at, chars}

A failed post writes `action 'failed'` with the error, so the history shows that too. The
text itself is not stored in the row: it is on GitHub. The webhook rows (`issue_comment`,
the relay, the move) follow as today, so the event history popup and the "last touched"
stopwatch show the reply with no change there. Like the Merge Queue writes, the row goes
through a fixed Python command (`needs_input_reply.py`), so the TS server has no SQLite code.

## Edge cases

1. Failure and rollback: a failed post gives back the `posting` claim; nothing is moved
   by the page, so there is nothing else to roll back. A post that succeeded but whose
   webhook was lost is handled by the existing replay of swarm-webhook.
2. Stale or out-of-order: the column and the newest question are read again on the
   server just before the post. An answer to an old question is refused (`question_at`),
   and the webhook ignores a comment older than the question (`older_than_question`).
3. Legacy state: an older question comment with no "The question:" head is still found by
   `pick_question` (#788). A Project 6 worker's question goes only to MethBot
   (`worker_mcp.p6_needs_input`): no question comment is posted and the card is not moved.
   So the box shows only on a row where #788 found a question comment; a Project 6 row
   with no such comment gets no box (open question 5).
4. Concurrent callers: two tabs or two clicks share the `id` file under one lock; two
   different ids on one question can both post, but the webhook claim relays one.

## Tests (when built)

- `refuseWrite`-style checks: no cookie, other Origin, no Origin, wrong Content-Type, big body.
- The body check: bad repo, bad PR, empty and long text, bad `id`.
- The guard: card not in Needs Input, newer question, repo not on a board (fake GitHub).
- Idempotency: the same id twice posts once; a failed post releases the claim; a lost
  answer finds the marker and does not post again; two writers under the lock.
- `ours()` is False and `michal_said()` is True for the reply body (tangentstorm and the
  minbot relay form).
- The event row is written only after a good post.
- Popover: the states above, text kept on failure, button off while sending.

## Open questions for Michal

1. Is one Send that posts on the PR enough for the first version? (Recommended: yes.)
2. Do you want an opt-in "also tell the board's manager bot" checkbox later? It would send
   a short note to the owner bot's hook with the comment link, never the worker relay.
3. A question on an issue with no PR: post on the issue and also move the card to
   Backlog / In Progress from the page? Today only your card move starts the TRIAGE
   handoff there. (Recommended: post on the issue only in the first version, and show
   "move the card to start it" in the popover.)
4. Should the box also appear for Blocked rows? (Recommended: no; a blocker is lifted
   by the blocking ticket, not by a reply.)
5. Project 6: a worker's question goes only to MethBot, not to the PR. Should the box
   also show there, as a PR comment that MethBot and the webhook pick up? (Recommended:
   not in the first version; MethBot already asks you when it cannot answer.)
