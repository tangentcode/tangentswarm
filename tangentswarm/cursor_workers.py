"""Cursor cloud agents as a second kind of swarm worker (tangentswarm #188).

Michal approved this on 2026-12-02 9:07 PM ET. When a fast-track platform ticket cannot get
a slot on tcode, the cascade launches it as usual (branch, draft PR, board, brief), but the
worker is a Cursor cloud agent on tangentcode/platform instead of a tmux Claude. It runs on
Cursor's machines, so it does not count against tcode's memory and load limits.

  start    cursor_api.Client.launch on the draft PR (source.prUrl): it pushes to that PR's head.
           The record goes in slots.json under 'cursor': {PR: {agent, branch, issue, status,
           start_head, sent, ...}}, and the unstarted record goes.
  relay    slots.tell_worker and slots.revive send a PR's text to its agent as a follow-up
           (tell), so Codex comments and Needs Input answers reach it on the usual paths.
  status   swarm-promoted polls the live agents every POLL_EVERY s (poll). A FINISHED agent
           whose final message starts with NEEDS-INPUT or BLOCKED goes to Needs Input (stophook.needs_input); one that
           pushed goes through the usual handoff (stophook.hand_off_remote: ready, Auto
           Review, Codex, MinBot). ERROR and EXPIRED are logged.

  model    tangentswarm #256: a model:<name> label on the issue picks the agent's model for that
           launch (as agent:<name> picks the worker kind, #231 / PR #240). With no label it is
           SWARM_CURSOR_MODEL. The labels are read again just before the launch. Two model labels,
           or a name the Cursor API does not list, launch nothing: the PR card goes to Needs
           Input with the question, and the unstarted record stays, so the start retry launches
           once the label is fixed. Never Cursor's paid default in place of a named model.

  billing  tangentswarm #708: a launch that Cursor refuses for billing (cursor_api.BillingError,
           "Your prepaid balance is used up") is not retried in the cloud. The PR's unstarted
           record becomes a local Claude start (setup redone: local brief and Runner tmux), and
           the start retry starts it on tcode within the Claude cap. slots.json 'cursor_hold'
           stops new cloud picks for BILLING_HOLD s, and one alert (a swarmbot wake) goes out
           per hold, not one per PR or retry.

Out of scope: work that needs staging, the PTW video pipeline, or tools that exist only on
tcode. An issue with a label in LOCAL_LABELS always gets a local worker.

    swarm-cursor                  the cloud workers and their last known status
    swarm-cursor status PR        read the agent's status now
    swarm-cursor tell PR TEXT...  send a follow-up ('-' reads stdin)
    swarm-cursor poll             one poll pass now
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time

from . import board, cursor_api, localcfg, runners, slots

REPO = slots.REPO
REPO_URL = f'https://github.com/{REPO}'
MAX_AGENTS = int(os.environ.get('SWARM_CURSOR_MAX', '2'))  # live cloud workers at a time
POLL_EVERY = int(os.environ.get('SWARM_CURSOR_POLL', '60'))  # s between status polls
MODEL = os.environ.get('SWARM_CURSOR_MODEL') or None
MODEL_PREFIX = 'model:'  # tangentswarm #256: as workeragent.LABEL_PREFIX ('agent:')
LOCAL_LABELS = {l.strip().lower() for l in (
    os.environ['SWARM_CURSOR_LOCAL_LABELS'].split(',') if 'SWARM_CURSOR_LOCAL_LABELS' in os.environ
    else localcfg.words('cursor', 'local_labels', default=('local-worker', 'needs-staging'))) if l.strip()}
LIVE = ('CREATING', 'RUNNING')
# Codex on #195: a poll hands off a finished run outside the worker lock (the handoff runs
# MinBot, whose subprocess may relay to this agent). Meanwhile the record is HANDING and a
# follow-up is queued in 'pending'; the poll sends it when the handoff ends. A HANDING record
# older than HANDING_TTL (a poll that died) is picked up again.
HANDING = 'HANDING'
HANDING_TTL = int(os.environ.get('SWARM_CURSOR_HANDING_TTL', '1800'))
ENDED = ('ERROR', 'EXPIRED')
BILLING_HOLD = int(os.environ.get('SWARM_CURSOR_BILLING_HOLD', '21600'))  # s with no cloud picks after a billing refusal
# runners.CLOUD_ASK: the final message starts with a NEEDS-INPUT (or BLOCKED) line, and the
# question (or blocker) follows on that line or below it. A marker line after some text counts
# too: a missed question would hand the PR off as done.
FIRST_RE = re.compile(r'^[ \t]*[*_`#>]*[ \t]*(NEEDS-INPUT|BLOCKED)\b[*_`]*[ \t]*[:\-]?[*_`]*\s*(.*)', re.S | re.M | re.I)


def _event(event, **kw):
    from . import eventdb
    eventdb.log_event(event, source='cursor', **kw)


def enabled():
    return MAX_AGENTS > 0 and cursor_api.key_configured()


def records(path=None, st=None):
    return dict((st if st is not None else slots.load(path)).get('cursor') or {})


def record(n, path=None):
    return records(path).get(str(int(str(n).lstrip('#'))))


def busy(st):
    """The cloud workers that hold a cloud slot: not ended, and not finished."""
    return [k for k, r in records(st=st).items() if r.get('status') in LIVE + (HANDING,)]


def has_worker(st):
    """{PR} with a cloud worker that can still take a follow-up (not ERROR or EXPIRED)."""
    return {int(k) for k, r in records(st=st).items() if str(k).isdigit() and r.get('status') not in ENDED}


def local_only(labels):
    return sorted(LOCAL_LABELS & {(l or '').lower() for l in labels})


def eligible(issue):
    """(ok, why not) for a Backlog issue from slots.backlog_issues: fast-track, and no label
    that asks for a local worker."""
    labels = issue.get('labels') or ()
    if not (board.is_fast_track(labels) or issue.get('ft')):
        return False, 'not fast-track'
    loc = local_only(labels)
    if loc:
        return False, f"label {', '.join(loc)}: a local worker only"
    return True, ''


def held(st, now=None):
    """tangentswarm #708: the billing hold of slots.json while it lasts, else None."""
    h = (st or {}).get('cursor_hold') or {}
    now = time.time() if now is None else now
    try:
        return h if h and now - float(h.get('at') or 0) < BILLING_HOLD else None
    except (TypeError, ValueError):
        return None


def cloud_picks(issues, st, ok=None, flying=None, now=None):
    """The issues (in order) that start as cloud workers: eligible, within MAX_AGENTS (the
    live agents, the cloud starts not done yet and the cloud launches in the spool), and only
    when a Cursor API key is set on this host and no billing hold lasts (tangentswarm #708)."""
    if not (enabled() if ok is None else ok) or held(st, now):
        return []
    if flying is None:
        from . import spool
        flying = [r for r in spool.in_flight(('launch',)) if r.get('cloud')]
    room = MAX_AGENTS - len(busy(st)) - len(flying) - \
        sum(1 for r in (st.get('unstarted') or {}).values() if r.get('cloud'))
    return [i for i in issues if eligible(i)[0]][:max(room, 0)]


# -- the brief ------------------------------------------------------------------------

def issue_text(n, sh=None):
    """The issue with its comments, as gh shows it (read on tcode; the agent may have no gh)."""
    sh = sh or _gh
    return sh(['gh', 'issue', 'view', str(n), '--comments', '--repo', REPO])


def _gh(argv):
    from . import gqlmeter
    r = gqlmeter.run(argv, capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError(f"{' '.join(argv[:3])}: {(r.stderr or r.stdout).strip()[:200]}")
    return (r.stdout or '').strip()


def branch_head(branch, sh=None):
    """The head sha of branch on GitHub. Raises when it is not read: a guess here could hand
    off a run with no new commit (Codex on #195)."""
    head = (sh or _gh)(['gh', 'api', f'repos/{REPO}/branches/{branch}', '--jq', '.commit.sha']).strip()
    if len(head) != 40:
        raise RuntimeError(f"no head read for {branch}: {head[:80]!r}")
    return head


@contextlib.contextmanager
def worker_lock(n, path=None):
    """The lock of PR n's cloud worker (Codex on #195), across processes and threads. It is
    held only for short record changes and a follow-up API call, never for a handoff."""
    lock = (path or slots.STATE).with_name(f"cursor-{int(n)}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# -- the model (tangentswarm #256) -------------------------------------------------------

class UnknownModel(RuntimeError):
    """The issue's model label names no model the swarm can launch: the launch makes nothing.
    The text is a plain-English question for Michal."""


def issue_labels(n, sh=None):
    """The issue's label names, read now from GitHub. Raises when they are not read: a guess
    here could launch on the default model in place of the one a label names."""
    out = (sh or _gh)(['gh', 'api', f'repos/{REPO}/issues/{int(n)}', '--jq', '[.labels[].name]']).strip()
    try:
        names = json.loads(out) if out else []
    except ValueError:
        raise RuntimeError(f"the labels of issue #{n} were not read: {out[:80]!r}") from None
    if not isinstance(names, list):
        raise RuntimeError(f"the labels of issue #{n} were not read: {out[:80]!r}")
    return [str(x) for x in names]


def model_label(labels):
    """The model a model:<name> label names, or None with no such label. Raises UnknownModel for
    two model labels or an empty name."""
    picked = sorted({(x or '').strip()[len(MODEL_PREFIX):].strip() for x in labels or ()
                     if (x or '').strip().lower().startswith(MODEL_PREFIX)})
    if not picked:
        return None
    if len(picked) > 1:
        raise UnknownModel(
            f"The issue has {len(picked)} model labels (" + ', '.join(MODEL_PREFIX + p for p in picked)
            + "). Which model should the Cursor cloud worker use? Keep one model label on the issue, "
            "then move the card back to In Progress.")
    if not picked[0]:
        raise UnknownModel("The issue has a model: label with no model name. Which model should the Cursor "
                           "cloud worker use? Name it in the label (for example model:<name>), then move "
                           "the card back to In Progress.")
    return picked[0]


def pick_model(labels, client):
    """The model of a cloud launch: the model:<name> label, checked against the models the
    Cursor API lists (case is ignored; the API's spelling is sent), else SWARM_CURSOR_MODEL.
    Raises UnknownModel for a name the API does not list, and CursorError when the list is
    not read (the start is retried; it never launches on the default instead)."""
    name = model_label(labels)
    if name is None:
        return MODEL
    known = client.models()
    match = next((m for m in known if m.lower() == name.lower()), None)
    if match is None:
        raise UnknownModel(
            f"The issue's label {MODEL_PREFIX}{name} names a model that Cursor does not list, so the "
            "cloud worker was not started. Which model should it use? Change the label to one of: "
            + (', '.join(MODEL_PREFIX + m for m in known) or '(Cursor listed no models)')
            + "; or remove it to use the default. Then move the card back to In Progress.")
    return match


# -- start ------------------------------------------------------------------------------

def stophook_needs_input(branch, question):
    from . import stophook
    return stophook.needs_input(None, branch, None, question=question)


ASKED_RE = re.compile(r'Moved the card to Needs Input|already handed to ' + localcfg.HUMAN_RE)


def _ask_model(pr, branch, q, ask=None, path=None):
    """tangentswarm #256: the model label is wrong. The PR card goes to Needs Input with q, and
    nothing launches. The unstarted record stays, so each start retry reads the labels again and
    launches once they are fixed. The record keeps the question only once it is on the card
    (model_question), so a retry with the same question does not ask again, and a failed ask
    is asked again."""
    note = f"cloud worker of #{pr} not started (no launch on the default model): {q}"
    rec = slots.load(path)['unstarted'].get(str(pr)) or {}
    if rec.get('model_question') == q:
        return note + " The question is on the card already."
    said = (ask or stophook_needs_input)(branch, q)
    _event('start', action='cloud', pr=pr, error=f"UnknownModel: {q[:300]}")
    if not (said and ASKED_RE.search(said)):
        return note + f" The question was not put on the card ({said or 'no PR card found'}); the next start retry asks again."
    with slots.update(path) as d:
        if str(pr) in d['unstarted']:
            d['unstarted'][str(pr)]['model_question'] = q
    return note + ' ' + said


def send_billing_alert(text, key, pr):
    from . import alerts
    return alerts.alert(text, key, pr=pr)


def billing_refused(pr, branch, error, path=None, now=None, alert=None):
    """tangentswarm #708 (platform #1042, #1148: 939 refused starts in two days): Cursor refused
    the launch for billing. The PR's unstarted record turns into a local Claude start: no
    'cloud', agent claude, setup pending (so the start retry writes the local brief and sets
    Runner tmux), queued 0. A record that is gone or no longer cloud is left alone. The billing
    hold stops new cloud picks; the first refusal of a hold sends the one alert, and a failed
    alert is sent again by the next refusal. Returns a note."""
    now = time.time() if now is None else now
    with slots.update(path) as d:
        rec = d['unstarted'].get(str(pr))
        moved = bool(rec and rec.get('cloud'))
        if moved:
            rec.pop('cloud', None)
            rec.update(agent='claude', setup='pending', queued=0, cloud_refused=error[:300])
        h = held(d, now)
        if h is None:
            h = d['cursor_hold'] = dict(at=now, error=error[:300], prs=[])
        if pr not in h.setdefault('prs', []):
            h['prs'].append(pr)
        send = not h.get('alerted')
        key = f"cursor-billing:{REPO}@{int(float(h['at']))}"
    _event('start', action='cloud', pr=pr, error=f"BillingError: {error[:300]}")
    note = (f"cloud worker of #{pr} not started: Cursor refused it for billing ({error[:200]}). "
            + (f"It falls back to a local Claude worker on {localcfg.HOST}: the start retry starts it on {branch}."
               if moved else "No cloud start record was left to change."))
    if send:
        text = (f"Cursor refused a cloud worker start for billing on {REPO}: {error[:300]}. "
                f"PR #{pr} falls back to a local Claude worker. No new cloud worker starts for "
                f"{BILLING_HOLD // 3600} h. Add funds or enable auto top-up in the Cursor billing settings.")
        try:
            (alert or send_billing_alert)(text, key, pr)
        except Exception as e:  # the next refusal of this hold sends it again
            return note + f" The billing alert was not sent ({type(e).__name__}: {str(e)[:120]})."
        with slots.update(path) as d:
            if (d.get('cursor_hold') or {}).get('at') == h['at']:
                d['cursor_hold']['alerted'] = now
        note += ' Alert sent.'
    return note


def start(pr, branch, issue, brief_path, client=None, sh=None, path=None, now=None, ask=None, alert=None):
    """Launch the Cursor agent of PR pr. Returns a note; raises when the launch fails (the
    unstarted record stays, so the cascade's start retry tries again). A billing refusal
    does not raise: the PR falls back to a local Claude (billing_refused, tangentswarm #708)."""
    pr = int(pr)
    old = record(pr, path)
    if old and old.get('status') not in ENDED:
        slots.unstarted_done(pr, path)
        return f"cloud worker {old.get('agent')} of #{pr} already exists ({old.get('status')})"
    if brief_path:
        text = open(brief_path).read()
    else:  # tangentswarm #190: the local brief, with the cloud runner lines
        from .launcher import brief_text
        on = (slots.load(path).get('unstarted', {}).get(str(pr)) or {}).get('on')  # tangentswarm #164
        text = brief_text(issue, f"Issue #{issue}", branch, pr, runner=runners.CLOUD, on=tuple(on) if on else None)
    if issue:
        text += f"\n\n## Issue #{issue}\n\n" + issue_text(issue, sh)
    head = branch_head(branch, sh)  # before the launch: a failed read must not leave an agent with no record
    client = client or cursor_api.Client()
    # tangentswarm #256: the labels are read just before the launch (a fix since the last try counts)
    try:
        model = pick_model(issue_labels(issue, sh) if issue else [], client)
        a = client.launch(text, f"{REPO_URL}/pull/{pr}", model=model)
    except UnknownModel as e:
        return _ask_model(pr, branch, str(e), ask, path)
    except cursor_api.BillingError as e:  # tangentswarm #708: a retry cannot help
        return billing_refused(pr, branch, str(e), path=path, now=now, alert=alert)
    agent = a.get('id')
    if not agent:
        raise cursor_api.CursorError(f"the launch gave no agent id: {str(a)[:200]}")
    rec = dict(agent=agent, branch=branch, issue=issue, status=a.get('status') or 'CREATING',
               url=(a.get('target') or {}).get('url') or '', start_head=head, sent=0,
               at=time.time() if now is None else now, **({'model': model} if model else {}))
    with slots.update(path) as d:
        d.setdefault('cursor', {})[str(pr)] = rec
        d['unstarted'].pop(str(pr), None)
    _event('start', action='cloud', pr=pr, actor=agent,
           notes=[f"branch {branch}", rec['url']] + ([f"model {model}"] if model else []))
    from . import workeragent
    workeragent.log_start(pr, REPO, workeragent.CURSOR, source='cursor')  # tangentswarm #231: it runs from now
    return f"cloud worker {agent} started on {branch} (Cursor; {rec['url'] or 'no url'})"


# -- relay ------------------------------------------------------------------------------

def tell(n, text, client=None, path=None, dry=False):
    """(ok, note): send text to PR n's agent as a follow-up. A sent follow-up makes the agent
    live again, so its next FINISHED is handed off again. ok is True also when the text is
    queued (during a handoff, or after a failed send): the poll sends it. False only when there
    is no worker or its agent ended, and then the caller keeps the text."""
    n = int(str(n).lstrip('#'))
    rec = record(n, path)
    if not rec:
        return False, f"#{n} has no cloud worker"
    if rec.get('status') in ENDED:
        return False, _ended(n, rec, path, dry)
    if dry:
        return True, f"would send a follow-up to the Cursor agent {rec['agent']} of #{n}"
    text = runners.for_runner(text, runners.CLOUD, n)  # tangentswarm #190: no report_status for it
    with worker_lock(n, path):
        rec = record(n, path) or rec
        if rec.get('status') in ENDED:
            return False, _ended(n, rec, path)
        if rec.get('status') == HANDING:  # its last run is being handed off: send it after that
            with slots.update(path) as d:
                d['cursor'][str(n)].setdefault('pending', []).append(text)
            _event('tell', action='queued', pr=n, actor=rec['agent'], notes=[text[:600]])
            return True, f"#{n}: the follow-up is queued until the handoff of its Cursor agent {rec['agent']} ends"
        ok, note = _send(n, rec, [text], client, path)  # after any queued ones
    if ok:
        _event('tell', action='cloud', pr=n, actor=rec['agent'], notes=[text[:600]])
    return ok, note


def _ended(n, rec, path, dry=False):
    """The refusal for an agent that ended (Codex on #195). Its record is retired to
    'cursor_ended', so the next relay takes the local path, and the note says the worker is
    gone (flow.no_worker), so the flow queues a new worker start with the relay."""
    if not dry:
        with slots.update(path) as d:
            r = d['cursor'].pop(str(n), None)
            if r is not None:
                d['cursor_ended'][str(n)] = dict(r, retired=time.time())
        _event('cloud', action='retired', pr=n, actor=rec.get('agent'),
               notes=[f"{len(rec.get('undelivered') or [])} undelivered follow-up(s)"])
    return (f"#{n}: its Cursor agent {rec.get('agent')} ended ({rec.get('status')}): not told; "
            "the worker is gone (no surviving worktree on {localcfg.HOST}): a new worker must start")


def _send(n, rec, new, client, path):
    """Send the queued follow-ups of PR n, then the new texts, in order (under worker_lock).
    Each sent text makes the agent RUNNING and counts in 'sent'; the ones not sent stay in
    'pending', and the poll sends them: so a failed send is accepted (True), and the queue is
    the one retry owner. The queue is read from the record here, so no caller can drop it (Codex on #195)."""
    client = client or cursor_api.Client()
    texts = list((record(n, path) or {}).get('pending') or []) + list(new)
    done, err = 0, None
    for t in texts:
        try:
            client.followup(rec['agent'], t)
            done += 1
        except cursor_api.CursorError as e:
            err = e
            _event('tell', action='refused', pr=n, actor=rec['agent'], error=str(e)[:300])
            break
    with slots.update(path) as d:
        r = d.setdefault('cursor', {}).get(str(n))
        if r is not None:
            r['pending'] = list(texts[done:])
            if not r['pending']:
                r.pop('pending')
            if done:
                r.update(status='RUNNING', sent=int(r.get('sent') or 0) + done, told_at=time.time())
    if err:  # Codex on #195: the queue owns the retry, so the caller must not queue a copy
        return True, (f"#{n}: the follow-up to the Cursor agent {rec['agent']} failed ({str(err)[:160]}); "
                      "it is queued, and the next poll sends it")
    return True, f"#{n}: follow-up sent to its Cursor agent {rec['agent']}"


# -- status -----------------------------------------------------------------------------

def question_of(*texts):
    """The question for Michal in the agent's final message (runners.CLOUD_ASK: its first line
    is NEEDS-INPUT), or its blocker ('Blocked: ...' when the first line is BLOCKED), or None.
    The first text that has one wins (the last message, then the run summary)."""
    for t in texts:
        m = FIRST_RE.search(t or '')
        if not m:
            continue
        q = ' '.join(m.group(2).split())
        if q:
            return q if m.group(1).upper() == 'NEEDS-INPUT' else f"Blocked: {q}"
    return None


def last_message(client, agent):
    """The agent's final message. A failed read raises (Codex on #195): an unread question must
    not be handed off as done, so poll keeps the worker live and reads it again."""
    msgs = client.conversation(agent).get('messages') or []
    mine = [m.get('text') or '' for m in msgs if m.get('type') == 'assistant_message']
    return mine[-1] if mine else ''


def finish(n, rec, a, client, hand=None, ask=None, head_of=None):
    """A FINISHED agent: its question goes to Needs Input, a push is handed off."""
    from . import stophook
    branch = rec['branch']
    q = question_of(last_message(client, rec['agent']), a.get('summary'))
    if q:
        return (ask or (lambda b, q: stophook.needs_input(None, b, None, question=q)))(branch, q) or \
            f"#{n}: the cloud worker asks: {q[:160]} (already handed to {localcfg.HUMAN})"
    head = (head_of or branch_head)(branch)
    if head and head == rec.get('start_head') and not rec.get('sent'):
        return f"#{n}: the cloud worker finished with no new commit on {branch}: no handoff"
    return (hand or stophook.hand_off_remote)(branch) or f"#{n}: handed off"


def _stale(r, now):
    """A HANDING record whose poll died before it ended the handoff."""
    return r.get('status') == HANDING and now - float(r.get('handing_at') or 0) > HANDING_TTL


def _due(r, now):
    return r.get('status') in LIVE or bool(r.get('pending')) or _stale(r, now)


def poll(client=None, path=None, out=None, hand=None, ask=None, head_of=None, now=None):
    """One status pass over the live cloud workers. Returns the notes. Never raises for one
    agent: a failed read is a note, and the next pass tries again. A FINISHED run is handed
    off outside the worker lock (the record is HANDING); follow-ups that came in meanwhile are
    sent after it."""
    t = time.time() if now is None else now
    live = {k: r for k, r in records(path).items() if _due(r, t)}
    if not live:
        return []
    client = client or cursor_api.Client()
    notes = []
    for k, r in live.items():
        if r.get('pending'):  # a queued follow-up that was not sent yet goes first
            with worker_lock(k, path):
                cur = records(path).get(k) or {}
                if not cur.get('pending') or cur.get('status') == HANDING and not _stale(cur, t):
                    continue  # sent by another pass, or its handoff sends them when it ends
                ok, note = _send(int(k), cur, [], client, path)
                notes.append(f"cloud #{k}: queued follow-ups: {note}")
                if not (records(path).get(k) or {}).get('pending'):
                    continue  # all sent: the agent runs again
            r = records(path).get(k) or r  # Codex on #195: a send failed; the status says if the agent ended
        try:
            a = client.status(r['agent'])
        except cursor_api.CursorError as e:
            notes.append(f"cloud #{k}: status not read: {str(e)[:160]}")
            continue
        s = a.get('status') or '?'
        note = None
        with worker_lock(k, path):
            cur = records(path).get(k) or {}
            if int(cur.get('sent') or 0) != int(r.get('sent') or 0) or not _due(cur, t):
                # a follow-up came in after the record was read: this status is of the old run
                notes.append(f"cloud #{k}: a follow-up came in during the poll: {s} not acted on")
                continue
            if cur.get('pending') and s not in ENDED:  # its feedback is not in yet: no handoff
                notes.append(f"cloud #{k}: {len(cur['pending'])} follow-up(s) not sent yet: {s} not acted on")
                continue
            if s == 'FINISHED':
                with slots.update(path) as d:
                    d['cursor'][k].update(status=HANDING, handing_at=t)
        try:
            if s == 'FINISHED':  # outside the lock: the handoff may relay to this agent
                note = finish(int(k), cur, a, client, hand, ask, head_of)
            elif s in ENDED:
                lost = len(cur.get('pending') or [])
                note = f"#{k}: its Cursor agent {r['agent']} ended with {s}: NEEDS_WORKER" + (
                    f"; {lost} follow-up(s) not delivered (kept in 'undelivered')" if lost else '')
        except Exception as e:
            note = f"#{k}: the {s} step failed: {type(e).__name__}: {str(e)[:160]}"
            s = 'RUNNING' if cur.get('status') == HANDING else (cur.get('status') or 'RUNNING')  # again next pass
        with worker_lock(k, path):
            with slots.update(path) as d:
                cur = (d.get('cursor') or {}).get(k)
                if cur is not None:
                    cur.pop('handing_at', None)
                    if s in ENDED and cur.get('pending'):  # it can take no follow-up: keep them for a person
                        cur['undelivered'] = list(cur.get('undelivered') or []) + cur.pop('pending')
                    cur.update(status=s, checked=t, summary=str(a.get('summary') or '')[:400],
                               **({'last': note[:300]} if note else {}))
            cur = records(path).get(k) or {}
            if cur.get('pending') and s not in ENDED:  # follow-ups that came in during the handoff
                ok, sent = _send(int(k), cur, [], client, path)
                notes.append(f"cloud #{k}: after the handoff: {sent}")
        if note:
            notes.append(note)
            _event('cloud', action=s, pr=int(k), actor=r['agent'], notes=[note])
    for line in notes:
        (out or (lambda l: None))(line)
    return notes


# -- CLI --------------------------------------------------------------------------------

def report(out=print, path=None):
    recs = records(path)
    if not recs:
        out('no cloud workers')
    for k, r in sorted(recs.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
        out(f"cloud #{k} {r.get('status', '?'):9} agent {r.get('agent')} on {r.get('branch')} "
            f"follow-ups {r.get('sent') or 0}"
            + (f" queued {len(r['pending'])}" if r.get('pending') else '')
            + (f" NOT DELIVERED {len(r['undelivered'])}" if r.get('undelivered') else '')
            + (f": {r['last'][:100]}" if r.get('last') else ''))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-cursor', description='Cursor cloud agents as swarm workers.')
    ap.add_argument('cmd', nargs='?', default='list', choices=('list', 'status', 'tell', 'poll'))
    ap.add_argument('pr', nargs='?')
    ap.add_argument('text', nargs='*')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'list':
            return report()
        if a.cmd == 'poll':
            if not poll(out=print):
                print('nothing to poll')
            return 0
        if not a.pr:
            ap.error('PR is required')
        rec = record(a.pr)
        if not rec:
            print(f"#{a.pr} has no cloud worker")
            return 1
        if a.cmd == 'status':
            s = cursor_api.Client().status(rec['agent'])
            print(f"#{a.pr} agent {rec['agent']}: {s.get('status')}: {str(s.get('summary') or '')[:300]}")
            return 0
        text = sys.stdin.read() if a.text == ['-'] else ' '.join(a.text)
        ok, note = tell(a.pr, slots.one_line(text))
        print(note)
        return 0 if ok else 1
    except (cursor_api.CursorError, ValueError) as e:
        print(f"swarm-cursor: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
