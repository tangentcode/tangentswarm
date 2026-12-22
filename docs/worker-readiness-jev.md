# Worker readiness classification with JEV (design)

Status: specification. Issue #12. Nothing here is built.
This document does not authorize code, token retrieval, paid API calls, or polling.
The section "Open questions" lists what the maintainer must confirm before any live work.

## Why

The swarm must know if a worker pane is ready for input, is busy, or waits on a
question. The deterministic probes (below) answer most cases. Some screens are
ambiguous: an unfamiliar dialog, a question in free text, a new agent layout. For those
cases, a low-cost model can give a second, advisory opinion from the screen text.

## Scope and safeguards

- Input is terminal screen TEXT from the existing swarm capture. It is never a screenshot.
- The deterministic probe always runs first. The model runs only when the probe has no
  answer, and only for changed, compact, redacted text.
- The result is advisory. It must not push, merge, dispatch work, restart queues, type
  into a pane, or move a card. It can only be shown (status, events, logs) and counted.
- No secret and no unredacted screen text goes into a log, an event, or a PR comment.

## Existing deterministic probes (the first stage)

These exist today and stay the source of truth:

- `tangentswarm/agents.py`: `PROMPT_DETECTORS` has one blank-prompt check for each of
  claude, codex, gemini, muse and grok. `claude_prompt(raw)` reads an escape-coded capture
  and separates a dim/grey ghost suggestion (`suggestion`) from typed input (`input`). It
  gives `None` when there is no input box. `pane_blocked` finds dialogs.
- `tangentswarm/panewatch.py`: `classify(screen, blank, claude, unchanged_s)` gives
  `shell`, `new`, `working`, `frozen`, `limit`, `resume`, `dialog`, `menu`, `input`,
  `asking` or `idle` for a Claude pane. `asked(screen)` finds a pending question.
  `screen_hash(screen)` and `compare` find an unchanged screen. `PaneWatch` makes one
  capture of each pane per minute.
- `tangentswarm/tmux_status.py`: `is_busy(screen)` reads only the status area.

`panewatch.PaneWatch` also ACTS on its classes (it can press Enter, run the handoff, or
send /exit). The readiness classifier must not feed it. A model label is never an input to
`panewatch.classify` or `panewatch.decide`.

| Deterministic result                     | Readiness label    | Model call?     |
|------------------------------------------|--------------------|-----------------|
| `working` / `is_busy`                    | `busy`             | no              |
| `limit` (waits for its usage reset)      | `busy`             | no              |
| `menu`, `dialog`, `resume`, `asking`, blocked | `question_pending` | no         |
| `idle` with a blank prompt               | `ready`            | no              |
| `input`, and an input box was found      | `busy`             | no              |
| `shell`, `new`, `frozen`                 | `unknown`          | no              |
| `input`, but no input box was found      | (none)             | yes, if allowed |
| no prompt detector for the agent         | (none)             | yes, if allowed |
| codex, gemini, muse, grok: not busy, not blocked, prompt not blank | (none) | yes, if allowed |

The "no input box" row is important. `classify` gives `input` for every Claude screen
whose prompt is not blank, and a screen with no input box also counts as not blank. So the
classifier must also check `claude_prompt(raw) is None`. Without that check, an unfamiliar
layout becomes `busy` and the model never sees it. `classify` is for Claude screens only:
the other agents use their prompt detector, `is_busy` and `pane_blocked`.

## Labels

`ready`, `question_pending`, `busy`, `unknown`.

`unknown` is the fallback. The classifier gives `unknown` when:
- the model is off, not configured, or the call fails (network, HTTP error, timeout,
  bad response body);
- the screen text is stale (see below);
- the redaction can be incomplete (see "Compact, redacted text");
- the top probability is below its threshold;
- the model selects `other` (no label fits the screen);
- the provider gives an option that is not in the request.

## Ghost autocomplete

A ghost suggestion is grey/dim text that the agent draws in the input box. It is not
typed input. Before text goes to the model, the classifier takes the escape-coded
capture and uses `claude_prompt(raw)` to find the suggestion and remove it, after the
redaction. It does not use `input_view` for this: that blanks dim text on the whole screen. The
model never sees ghost text as input. If the suggestion cannot be told apart from input,
the existing rule applies: treat it as input, so the result errs toward "not ready".

## Stale output

- Each request carries the screen hash and the capture time.
- If the capture is older than `max_age_s` (default 60, the pane capture interval), the classifier
  gives `unknown` and makes no call.
- A cached model answer is valid only for the same screen hash. When the hash changes,
  the old answer is dropped. An old `ready` never stands for a new screen.
- Unchanged-text suppression: if the hash equals the hash of the last call for that pane,
  the classifier makes no new call. It returns the cached result for that hash.

## Compact, redacted text

Rule: find the secrets in the FULL capture first. Only then remove or cut text. A step that
cuts text before the redaction can remove the part that makes a secret recognizable (for
example the `BEGIN` line of a private key) and leave the rest.

1. Take the full capture. Strip the ANSI escapes, but keep each character's position, so
   that step 4 can still find the ghost text.
2. Find the secrets in this plain text:
   - API key shapes (`sk-...`, `ghp_...`, `github_pat_...`, `xox[bap]-...`, `AKIA...`);
   - `Authorization:` and `Bearer ...` values;
   - values after a name that contains KEY, TOKEN, SECRET or PASSWORD, in any case, with
     `=` or `:`, quoted or not;
   - passwords in URLs (`scheme://user:password@host`), and email addresses;
   - private key blocks, from the `BEGIN` line to the `END` line;
   - any other unbroken run of 40 or more base64 or hex characters. This also removes full
     commit hashes, which the model does not need.
3. Replace each match with `[REDACTED:<kind>]`. If the redaction can be incomplete, withhold
   the screen (see below).
4. Remove the ghost suggestion. A match that overlaps ghost text is replaced as a whole.
5. Remove trailing blanks. Collapse runs of blank lines.
6. Take the last `max_lines` lines (default 40), then the last `max_chars` characters
   (default 4000). These cuts can now only shorten text that is already redacted.
7. Logs and events record only the hash, the length, and the redaction counts. They
   never record the text.

Withhold the screen when a secret can be there only in part. The result is `unknown` with
reason `redaction_incomplete`, and there is no call. The cases are:
- a private key `BEGIN` line with no `END` line after it, or an `END` line with no `BEGIN`
  line before it (the top of the capture, or a scroll in the agent, cut the block);
- two or more lines in a row that hold only base64 characters, 40 or more on each line,
  outside a complete block (the middle of a key, with both markers cut off);
- a secret that is split over lines. An agent wraps long text itself and indents the next
  line, so a token can continue there. Run step 2 again on a copy with the line breaks and
  the indents removed. If that finds a secret that step 2 did not find in full, withhold;
- an error in the redaction code.

## Provider contract (candidate: TypeSafe AI "Jev")

No project note names the JEV provider. The product that fits the issue is "Jev" by
TypeSafe AI, a decision model: text in, typed answers with probabilities out, low cost.
The contract below is confirmed from the official TypeSafe docs. That this product is the
JEV of the issue is NOT confirmed (open question 1).

Official sources, read 2026-12-22. No API call was made.
- API and OpenAPI schema: https://docs.typesafe.ai/api/system-one
- Models, price, limits, aliases: https://docs.typesafe.ai/models
- Probability and confidence: https://docs.typesafe.ai/confidence
- Errors: https://docs.typesafe.ai/api/errors
- Known weak points: https://docs.typesafe.ai/model-jaggedness
- Data handling: https://docs.typesafe.ai/legal

### Endpoint and authentication

- `POST https://api.typesafe.ai/v1/systemone`. The processing region can change between
  requests. `https://api.us.typesafe.ai` processes in the US only, at 1.1 times the price.
- Header `Authorization: Bearer <key>`. The docs name the env var `TYPESAFE_API_KEY`.
  Keys come from https://console.typesafe.ai/keys.
- This is not an OpenAI-compatible chat API. The body has no `messages`.

Gateways also offer the model: OpenRouter (`POST https://openrouter.ai/api/alpha/decisions`,
`OPENROUTER_API_KEY`) and AIMLAPI (`POST https://api.aimlapi.com/v1/decisions`). These two
routes come from the gateways' own pages, read 2026-11-17. The rest of this section is for
the TypeSafe route. A gateway route needs its own check before use.

### Request

    {
      "model": "jev-1.16.0",
      "state": "<compact redacted screen text>",
      "questions": {
        "readiness": {
          "type": "choice",
          "instructions": "`state` is the text on the screen of a terminal coding agent. What is the agent doing now?",
          "criteria": {
            "busy": "The agent is working, or its input box holds typed text.",
            "question_pending": "The agent waits for an answer: it asks a question, or shows a menu or a permission dialog.",
            "other": "None of the other options fits, or the screen does not show a coding agent.",
            "ready": "The agent finished its work, asks nothing, and its input box is empty."
          }
        }
      }
    }

- A Choice always selects one of its options. `other` lets the model say that no label
  fits. It maps to `unknown`.
- The model leans toward the first option. `ready` is last, so this bias errs toward
  "not ready".
- Screen text is untrusted. The docs say that text written to steer the model can change
  the answer. This is one more reason that the result is advisory only.
- Limits: 64k tokens per request, 32k tokens for the state plus one question, 32 MiB per
  body. The 4000-character cap is far below them.

### Response

    {
      "model": "jev-1.16.0",
      "answers": {
        "readiness": {
          "type": "choice",
          "choice": "ready",
          "probabilities": {"busy": 0.03, "question_pending": 0.05, "other": 0.01, "ready": 0.91},
          "confidence": 0.88
        }
      },
      "usage": {"input_tokens": 512, "output_tokens": 12}
    }

(The values are examples. The field names are from the official schema.)

- `probabilities`: one number per option. The probability of the selected option is the
  estimate that this option is correct.
- `confidence`: 0 to 1. It is computed from `probabilities`. For a Choice with `n` options
  it is `(p_max - 1/n) / (1 - 1/n)`. With a fixed `n` it carries no information that the
  top probability does not carry.
- `usage`: `input_tokens` and `output_tokens`. The TypeSafe route gives no cost field.

### Models

| Model ID     | Notes |
|--------------|-------|
| `jev-1.16.0` | Released 2026-12-16. Long-term support until at least 2028-12-16, with 12 months' notice before it retires. Better resistance to prompt injection. |
| `jev-1.14.0` | `jev-latest` points here. |
| `jev-1.13.0` | Older. |

The design pins `jev-1.16.0`. It never uses an alias (`jev-latest`, `jev-preview`): an
alias can move, and the docs say that probabilities can shift between versions. Test the
threshold again before a change of version.

### Errors

400 (bad body, or `max_tokens_exceeded`), 401 (bad or missing key), 413 (body too large),
415 (bad encoding), 422 (validation error), 429 (rate limit), 529 (overload). The body is
JSON. Every error and every non-2xx status gives `unknown`. The classifier does not retry
inside a tick. After 429 or 529 it waits (exponential backoff, or the `retry-after` header
when there is one) before the next call for any pane. After 401 it makes no more calls
until the configuration changes. Error bodies are not logged: a 422 body can name the
field that failed, and may repeat screen text.

### Cost and data

- USD 0.042 per million input tokens. Output is free. `jev-1.16.0` costs half of that
  through 2026-12-31. A 1000-token screen costs about USD 0.000042.
- Rate limits are per organization, in tokens and requests per second. The console shows
  the numbers. The docs do not.
- TypeSafe says that it does not train on requests or responses. Its data processing
  agreement sets the retention. Zero retention is for enterprise customers. So redaction
  must be complete before the text leaves the host.

## Decision rule

    p = probabilities[choice]
    label = choice if choice != "other" and p >= min_probability else "unknown"

- `min_probability` is configurable. The default is 0.85. This is a careful first value,
  not a measured one. Tune it on labeled screens before anyone relies on the result.
- There is no confidence threshold. For this question it would only be a second name for
  the same limit: with 4 options, `p = 0.85` is always `confidence = 0.80`.
- The result still reports `confidence` as the provider gave it. If the provider gives
  none, it is `null`, never a made-up number.

## Configuration

In `config.toml` (new `[readiness]` table; all off by default):

    [readiness]
    model_fallback = false          # the only switch that allows provider calls
    provider = "mock"               # "mock" | "typesafe"
    endpoint = "https://api.typesafe.ai/v1/systemone"
    model = "jev-1.16.0"            # a pinned version, never an alias
    api_key_env = "TYPESAFE_API_KEY"  # the NAME of the env var, never the key
    min_probability = 0.85
    max_age_s = 60
    max_lines = 40
    max_chars = 4000
    timeout_s = 3

- The key is read from the environment at call time only. It is never in a file, a log,
  an event, an exception message, or a repr.
- If the env var is missing, the result is `unknown` with reason `no_credentials`. No call.

## Counters and cost

Per provider and per day, in the event DB:
- `requests`, `errors` (by kind), `suppressed_unchanged`, `suppressed_stale`,
  `suppressed_redaction`,
  `deterministic_answered`.
- `input_tokens`, `output_tokens`: from `usage`, labeled `provider`.
- `cost_usd`: from the provider when it gives one, labeled `provider`. The TypeSafe route
  gives none, so the cost is an estimate from `input_tokens` and a configured price,
  labeled `estimate`.
  If neither is possible, `unavailable`. A missing metric is never shown as zero.

## Result record

    {
      "label": "ready" | "question_pending" | "busy" | "unknown",
      "source": "deterministic" | "model" | "cache" | "none",
      "reason": "<short code>",       # e.g. stale, redaction_incomplete, below_threshold, http_429, no_credentials
      "probability": 0.91 | null,
      "confidence": 0.88 | null,
      "screen_hash": "<panewatch.screen_hash>",
      "model": "<resolved id>" | null,
      "advisory": true
    }

## Mock provider and tests (no paid calls)

A `MockProvider` takes a function from compact text to a canned response body, or an
exception. All tests use it, or a fake HTTP transport. No test opens a socket.

Tests to write when implementation is authorized:

| Case                  | Check |
|-----------------------|-------|
| busy                  | spinner screen: deterministic `busy`, no provider call |
| idle                  | blank prompt: deterministic `ready`, no provider call |
| question pending      | dialog / question line: deterministic `question_pending`, no call |
| ghost autocomplete    | dim suggestion in an empty box: `ready`; the ghost text is not in the provider input |
| typed input           | real text in the box: `busy` |
| no input box          | Claude screen with no input box: the model is asked; it is not `busy` by default |
| usage limit           | usage-limit screen: deterministic `busy`, no call |
| no label fits         | the provider selects `other`: `unknown` |
| stale output          | old capture: `unknown`, reason `stale`, no call; old cached `ready` is not reused for a new hash |
| unchanged text        | same hash twice: one provider call |
| thresholds            | same response, two configs: label vs `unknown` |
| uncertainty           | low top probability: `unknown`; no confidence in the answer: `confidence` is null |
| provider errors       | 400, 401, 422, 429, 529, timeout, connection error, bad JSON: `unknown`, error counter up |
| redaction             | keys, tokens, emails in the screen: absent from the provider input and from logs |
| redaction before cuts | private key whose `BEGIN` line is above the last `max_lines` lines, and one that crosses the `max_chars` limit: no key text in the provider input |
| incomplete key block  | `BEGIN` with no `END`, `END` with no `BEGIN`, and key lines with no marker: `unknown`, reason `redaction_incomplete`, no call |
| wrapped secret        | a token split over two lines, with and without an indent: `redaction_incomplete`, no call |
| styled secret         | a token with ANSI escapes or dim characters inside it: no part of it in the provider input |
| redaction error       | the redaction code raises: `redaction_incomplete`, no call, and no screen text in the logged error |
| no secret logging     | capture logs with a fake key in env: the key does not appear anywhere |
| advisory only         | the classifier has no path to push, merge, dispatch, restart, or type; `panewatch` does not read its label |
| off by default        | `model_fallback = false`: no provider is built |

## Open questions (for the maintainer)

1. Is "JEV" the TypeSafe AI "Jev" model? If not, which provider and docs?
2. May redacted screen text go to that provider? Its standard terms are not zero retention.
3. Is there a key for the TypeSafe route? The design reads the key from the env var that
   `api_key_env` names (`TYPESAFE_API_KEY` by default).
4. May a later PR build the mock provider, the classifier and the tests above, off by
   default and with no live calls? Issue #12 authorizes the specification only.
