"""Codex review rounds (tangentswarm #40 item 7): every request and result is a row in the
event DB, so a weekly review can list the PRs with the most rounds and why.

The round limit (tangentswarm #183; Michal, Dec 1, 2026: "Enforce 10 rounds, then Needs
Input"; methodology review.md "Round limit"): a plain count of the logged rounds of a PR since
its last clean pass, no AI (streak(); tangentswarm #790: a clean round, a clean result or a
carry starts the count again, so clean rounds never count toward the limit). When a PR has
LIMIT such rounds, ask() never asks Codex again (no new round, and no re-ask of an answered
head). It sends the PR to Needs Input once per head, with a plain question that says it has
had LIMIT rounds without a clean pass and lists the open Codex findings (never a finding on a
head at or before the last clean pass); the worker stops as for any Needs Input. A retry of the same head after a
Codex error or a timeout is not a new round, so it is still allowed.

ask() is the one code path that posts "@codex review" (tangentswarm #63). It is
idempotent on (repo, PR, head SHA), under an interprocess lock, so the tick, the Stop hook,
the worker MCP and the webhook cannot post two asks for one head:
  - skip when Codex already answered the head (a review, a receipt or a completed summary)
    or a Codex review of the head is running;
  - skip when an ask for the head is less than ASK_WAIT s old and still pending;
  - ask again (a logged retry, not a new round) only after a Codex "Something went wrong"
    reply to the last ask, or when the last ask is ASK_WAIT s old with no answer.
  - ask again (a logged retry) when Codex's review-state summary of the head says the review
    FAILED after the last ask ("We couldn't complete this review", tangentswarm #490), at most
    FAIL_RETRIES times per head, each after a backoff of FAIL_BACKOFF * 2**k s from the
    failure. When the retries are used up, no more asks: the PR goes to Needs Input once per
    head (route_limit: the board's owner bot, or the worker's Needs Input), so a parked PR
    does not sit in Auto Review with nobody asking.
An ask is known from the events DB (a round, retry or carry row with the head), the shared
once-key in the tick state, or a person's "@codex review" on GitHub after the head commit.
Before a first ask, a head with the same patch as the last reviewed head, where Codex was
clean, gets no ask: the clean result carries forward with a marker comment and a codex-carry
row "skipped: same patch" (tangentswarm #162, codexcarry). A head that differs from it only in
the test selection (scripts/affected-tests) carries too: "skipped: only affected-tests" (#888).

    swarm-codex-rounds [--days 7] [--top 10]   the PRs with the most rounds, with each
                                               round's head and result, then the reviews
                                               by what started them (tangentswarm #889)
"""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime

from . import localcfg

REPO = localcfg.MAIN_REPO
ROUND = 'codex-round'
RETRY = 'codex-retry'
RESULT = 'codex-result'
CARRY = 'codex-carry'
UNLOGGED = 'unlogged ask'  # the actor of a round logged at its result (tangentswarm #273)
ASK = '@codex review'
CODEX = 'chatgpt-codex-connector'
ASK_WAIT = int(os.environ.get('SWARM_CODEX_ASK_WAIT', '1800'))  # the watchdog's CODEX_SILENT
ERROR_RE = re.compile(r'something went wrong', re.I)
LIMIT = int(os.environ.get('SWARM_CODEX_ROUND_LIMIT', '10'))  # tangentswarm #183
FAIL_RETRIES = int(os.environ.get('SWARM_CODEX_FAIL_RETRIES', '3'))  # tangentswarm #490
FAIL_BACKOFF = int(os.environ.get('SWARM_CODEX_FAIL_BACKOFF', '120'))  # s; doubled after each retry
FAILED_WHY = 'Codex said the review failed'  # the why of a failure retry (counted by fail_retries)
SILENT_WHY = 'no Codex answer'  # the why of a retry after ASK_WAIT s of silence (decide)
GAVE_UP = 'gave-up'  # decide(): the failure retries are used up


def _store():
    from . import eventdb
    return eventdb.store()


def rounds(n, store=None):
    """The request rows of PR n, oldest first."""
    return (store or _store()).rows("stage='event' AND event=? AND pr=?", (ROUND, int(n)))


def round_count(n, repo=REPO, store=None):
    """The number of logged rounds of PR n in repo (a plain count; a row with no repo is a
    platform row)."""
    try:
        return len([r for r in rounds(n, store) if (r.get('repo') or REPO) == repo])
    except Exception:
        return 0


def streak(n, repo=REPO, store=None, full=None):
    """(the number of logged rounds of PR n in repo after its last clean pass, the heads of the
    rounds at or before that pass) (tangentswarm #790). A clean pass is a round whose head has a
    clean codex-result row, the "from" head of a codex-carry row, or a round head that Codex is
    clean on in the PR read full. The rows are taken in log order, and the pass is the last
    such round, so a late clean result of an older head does not reset the rounds after it.
    A row with no repo is a platform row, as in round_count."""
    from . import codexcarry
    try:
        rows = (store or _store()).rows("stage='event' AND event IN (?, ?, ?) AND pr=?",
                                        (ROUND, RESULT, CARRY, int(n)))
    except Exception:
        return 0, set()
    heads, clean, carried = [], set(), {}
    for r in rows:
        if (r.get('repo') or REPO) != repo:
            continue
        try:
            d = json.loads(r['body'] or '{}')
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if r['event'] == ROUND:
            heads.append(d.get('head'))
        elif r['event'] == RESULT and d.get('status') == 'clean' and d.get('head'):
            clean.add(d['head'])
        elif r['event'] == CARRY and d.get('from'):
            clean.add(d['from'])
            if d.get('head'):
                carried[d['head']] = d['from']
    clean |= {carried[h] for h in list(clean) if h in carried}  # a clean result of a carried head
    at = -1
    for i, h in enumerate(heads):
        if h and (h in clean or (full is not None and codexcarry.codex_clean_on(full, h))):
            at = i
    return len(heads) - at - 1, {h for h in heads[:at + 1] if h}


def round_counts(store=None):
    """{(repo, PR): the number of logged rounds and retries}, from one read (tangentswarm #583: the
    status page shows it on each PR card; tangentswarm #823: a re-ask of the same head is a Codex
    review too, so the codex-retry rows count). A row with no repo is a platform row, as in
    round_count."""
    out = {}
    for r in (store or _store()).rows("stage='event' AND event IN (?, ?)", (ROUND, RETRY)):
        if r.get('pr') is None:
            continue
        key = (r.get('repo') or REPO, int(r['pr']))
        out[key] = out.get(key, 0) + 1
    return out


_BADGE_RE = re.compile(r'!\[([^\]]*)\]\([^)]*\)')
_TAG_RE = re.compile(r'<[^>]+>')
_PRIO_RE = re.compile(r'\b(P[0-3])\s+Badge\b', re.I)


def finding_line(thread):
    """One plain line for an open Codex thread: 'P1 path: title'."""
    c = (((thread.get('comments') or {}).get('nodes')) or [{}])[0]
    body = c.get('body') or ''
    prio = _PRIO_RE.search(body)
    first = next((ln for ln in body.splitlines() if _TAG_RE.sub('', _BADGE_RE.sub('', ln)).strip(' *_')), '')
    title = ' '.join(_TAG_RE.sub('', _BADGE_RE.sub('', first)).replace('**', '').split())[:200]
    where = c.get('path') or 'the PR'
    return f"{prio.group(1).upper() + ' ' if prio else ''}{where}: {title or 'no text'}"


def _thread_head(thread):
    c = (((thread.get('comments') or {}).get('nodes')) or [{}])[0]
    return (c.get('originalCommit') or {}).get('oid')


def open_findings(full, before=()):
    """The plain lines of the Codex review threads that are not resolved, current ones first.
    before: the heads at or before the last clean pass; a thread on one of them is not listed
    (tangentswarm #790)."""
    out = []
    threads = ((full.get('reviewThreads') or {}).get('nodes')) or []
    for outdated in (False, True):
        for t in threads:
            nodes = ((t.get('comments') or {}).get('nodes')) or []
            if t.get('isResolved') or bool(t.get('isOutdated')) != outdated or not nodes:
                continue
            if before and _thread_head(t) in before:
                continue
            if _login(nodes[0]).startswith(CODEX):
                out.append(finding_line(t) + (' (on an older head)' if outdated else ''))
    return out


def limit_question(n, count, findings, since_clean=False):
    """The plain-English Needs Input question when PR n reaches the round limit. since_clean:
    the PR had a clean pass before these rounds."""
    what = ('since its last clean pass, and none of them was clean' if since_clean
            else 'without a clean pass')
    lines = [f"PR #{n} has had {count} Codex review rounds {what}. The limit is {LIMIT} "
             "rounds, so the swarm does not ask Codex again.",
             '', 'Open Codex findings:' if findings else 'No Codex finding thread is open now.']
    lines += [f"- {f}" for f in findings[:20]]
    if len(findings) > 20:
        lines.append(f"- and {len(findings) - 20} more")
    lines += ['', "Should the worker fix these findings and send the PR on without more Codex rounds, "
                  "or should the PR stop here? Answer on this PR."]
    return '\n'.join(lines)


def route_limit(n, repo, question, branch=None):
    """Send PR n to Needs Input with question. Returns True, or the reason it was not sent.
      - A PR of a board with an owner bot (MethBot for Project 6): the bot gets the question,
        as for the needs_input tool.
      - A platform PR with a local worker window: the needs-input report of agent_report (the
        question on the PR and its issue, the card to Needs Input, the worker closed).
      - A platform PR with no local window (a Cursor cloud worker, tangentswarm #188, or a
        worker whose window is gone; Codex on PR #193): the GitHub-only Needs Input of
        stophook.needs_input, as cursor_workers.finish() uses for a cloud worker's question."""
    from . import alerts, board
    # tangentswarm #220: the board's owner bot (MethBot for Project 6). tangentswarm #594: also
    # every repo that runs the flow of a board without staging (minavo.app on Project 4 has no
    # owner bot; its coordinator bot is minbot). The steps below know platform PR numbers only.
    if alerts.owner_bot(repo) or board.is_flow_repo(repo):
        return alerts.tell_owner_bot('needs-input', repo, n, question=question)
    from . import agent_report, cursor_workers
    rec = cursor_workers.record(n)
    if rec:
        return github_needs_input(n, branch or rec.get('branch'), question)
    try:
        window = agent_report.Reporter().resolve(n)[0]
    except Exception:
        window = None
    if not window:
        return github_needs_input(n, branch, question)
    out = agent_report.accept('needs-input', n, window, question=question, agent='codex round limit')
    return True if out.get('ok') else (out.get('error') or 'the needs-input report was refused')


def github_needs_input(n, branch, question):
    """The Needs Input of a PR with no local window, from GitHub state only: the card moves
    and the question goes on the PR and its issue (stophook.needs_input). True, or why not."""
    if not branch:
        return f"#{n}: no branch is known, so the question has no PR to go on"
    from . import stophook
    line = stophook.needs_input(None, branch, None, question=question) or ''
    if 'Moved the card to Needs Input' in line or f'already handed to {localcfg.HUMAN}' in line:
        return True
    return line or f"no open PR on the board has the branch {branch}"


def limit_key(n, head, repo=REPO):
    return f"codex-limit:{repo}#{n}@{head}"


def at_limit(n, head, by, full, repo, state, store, route):
    """The round limit is reached: route the PR to Needs Input once per head. Returns the
    result dict of ask()."""
    count, before = streak(n, repo, store, full)
    why = f"{count} Codex rounds without a clean pass (the limit is {LIMIT}): sent to Needs Input"
    key = limit_key(n, head, repo)
    if state.done(key):
        return {'posted': False, 'kind': 'limit', 'why': why + ' (already sent)', 'round': count, 'sent': True}
    q = limit_question(n, count, open_findings(full, before), since_clean=bool(before))
    try:
        sent = (route or route_limit)(n, repo, q, full.get('headRefName'))
    except Exception as e:
        sent = f"{type(e).__name__}: {str(e)[:200]}"
    if sent is True or sent == 'already sent':
        state.mark(key)
        try:
            (store or _store()).add_event('codex', 'codex-limit', action=f"limit at round {count}", pr=int(n), actor=by,
                                          repo=repo, notes=[q[:2000]], detail={'head': head, 'round': count})
        except Exception:
            pass
        return {'posted': False, 'kind': 'limit', 'why': why, 'round': count, 'sent': True}
    return {'posted': False, 'kind': 'limit', 'why': f"{why}, but the Needs Input report failed: {sent}",
            'round': count, 'sent': False}


def fail_key(n, head, repo=REPO):
    return f"codex-failed:{repo}#{n}@{head}"


def fail_question(n, head, why):
    """The plain-English Needs Input question when Codex keeps failing its review of head."""
    return (f"PR #{n}: Codex could not complete its review of head {head[:8]} (\"We couldn't complete this "
            f"review\"). {why[0].upper() + why[1:]}, so the swarm does not ask Codex again for this head.\n\n"
            "Please check Codex, then comment `@codex review` on the PR, or tell the worker what to do.")


def gave_up(n, head, by, full, repo, why, state, store, route):
    """The failure retries of head are used up: send PR n to Needs Input once per head
    (tangentswarm #490). The once-key is marked only after the report went through. Returns
    the result dict of ask() (kind 'skip', so no caller takes it for a posted ask)."""
    key = fail_key(n, head, repo)
    if state.done(key):
        return {'posted': False, 'kind': 'skip', 'why': why + ': sent to Needs Input before', 'round': None,
                'gave_up': True, 'sent': True}
    q = fail_question(n, head, why)
    try:
        sent = (route or route_limit)(n, repo, q, full.get('headRefName'))
    except Exception as e:
        sent = f"{type(e).__name__}: {str(e)[:200]}"
    if sent is True or sent == 'already sent':
        state.mark(key)
        try:
            (store or _store()).add_event('codex', 'codex-failed', action='retries used up', pr=int(n), actor=by,
                                          repo=repo, notes=[q[:2000]], detail={'head': head})
        except Exception:
            pass
        return {'posted': False, 'kind': 'skip', 'why': why + ': sent to Needs Input', 'round': None,
                'gave_up': True, 'sent': True}
    return {'posted': False, 'kind': 'skip', 'why': f"{why}, but the Needs Input report failed: {sent}",
            'round': None, 'gave_up': True, 'sent': False}


def _fail_queue():
    from . import codexfail
    return codexfail


def once_key(n, head, repo=REPO):
    """The shared once-per-head key in the tick state (platform keeps its old form)."""
    return f"codex-request:{n}@{head}" if repo == REPO else f"codex-request:{repo}#{n}@{head}"


def _login(node):
    return ((node or {}).get('author') or {}).get('login') or ''


def _ts(iso):
    try:
        return datetime.fromisoformat((iso or '').replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def asks_logged(n, head, repo=REPO, store=None, answered=False):
    """The times of the logged asks (rounds, retries and carries) of PR n for head, oldest
    first. A row with no repo is a platform row (before tangentswarm #63). A carry counts as an
    ask: a second poster does not carry or ask again, and when the carry is not seen in a read
    the ask comes as a retry after the wait. answered: Codex answered the head, so a round row
    that result() logged at the answer (actor UNLOGGED, tangentswarm #273) is left out: its time
    is the time of the answer, not of an ask, and that ask is not pending (tangentswarm #823:
    the re-ask after a draft is marked ready waited ASK_WAIT s for it)."""
    out = []
    try:
        rows = (store or _store()).rows("stage='event' AND event IN (?, ?, ?) AND pr=?",
                                        (ROUND, RETRY, CARRY, int(n)))
    except Exception:
        return out
    for r in rows:
        if (r.get('repo') or REPO) != repo:
            continue
        try:
            d = json.loads(r['body'] or '{}')
        except ValueError:
            continue
        if d.get('head') != head:
            continue
        if answered and r['event'] == ROUND and (r.get('actor') == UNLOGGED or d.get('by') == UNLOGGED):
            continue
        out.append(r['received'])
    return out


def asks_on_github(full):
    """The times of the "@codex review" comments by a person after the head commit."""
    nodes = ((full.get('commits') or {}).get('nodes')) or []
    head_at = _ts((nodes[0].get('commit') or {}).get('committedDate')) if nodes else None
    out = []
    for c in ((full.get('comments') or {}).get('nodes')) or []:
        if (c.get('body') or '').strip().lower() != ASK or _login(c).endswith('[bot]'):
            continue
        t = _ts(c.get('createdAt'))
        if t is not None and head_at is not None and t > head_at:
            out.append(t)
    return out


def answered(full):
    """True when Codex gave a result for the exact head (a review, a receipt naming the
    head or a completed summary of the head)."""
    from . import tick
    head = full.get('headRefOid') or ''
    try:
        return bool(head) and tick.codex_reviewed_head(dict(full, reviews=full.get('reviews') or {'nodes': []},
                                                             comments=full.get('comments') or {'nodes': []}))
    except (KeyError, TypeError):
        return False


def running(full):
    """True when a Codex review-state summary of the head says the review is running."""
    from . import codexsummary
    head = full.get('headRefOid') or ''
    for c in ((full.get('comments') or {}).get('nodes')) or []:
        if not _login(c).startswith(CODEX):
            continue
        st = codexsummary.state(c.get('body'))
        if st and st.get('commit_sha') == head and st.get('status') == 'running':
            return True
    return False


def failed_after(full, t):
    """The time of a "failed" Codex review-state summary of the head after time t, or None
    (tangentswarm #490). t None: any failure counts."""
    from . import codexsummary
    f = codexsummary.failed_at((full.get('comments') or {}).get('nodes') or [], full.get('headRefOid') or '',
                               lambda c: _login(c).startswith(CODEX))
    return f if f is not None and (t is None or f > t) else None


def fail_retries(n, head, repo=REPO, store=None):
    """The number of logged failure retries (FAILED_WHY) of PR n in repo for head."""
    try:
        rows = (store or _store()).rows("stage='event' AND event=? AND pr=?", (RETRY, int(n)))
    except Exception:
        return 0
    k = 0
    for r in rows:
        if (r.get('repo') or REPO) != repo:
            continue
        try:
            d = json.loads(r['body'] or '{}')
        except ValueError:
            continue
        if d.get('head') == head and str(d.get('why') or '').startswith(FAILED_WHY):
            k += 1
    return k


def fail_step(full, last, now, fails):
    """(kind, why) when a Codex summary of the head says the review failed after the last ask,
    else None (tangentswarm #490). fails: the failure retries already logged for the head.
    Pure."""
    f = failed_after(full, last)
    if f is None:
        return None
    if fails >= FAIL_RETRIES:
        return GAVE_UP, (f"Codex could not complete its review of this head, {fails + 1} times; "
                         f"the {FAIL_RETRIES} retries are used up")
    delay = FAIL_BACKOFF * 2 ** fails
    if now - f < delay:
        return 'skip', (f"Codex said the review failed {int(now - f)} s ago: retry {fails + 1} of "
                        f"{FAIL_RETRIES} waits {delay} s (backoff)")
    return 'retry', f"{FAILED_WHY} (retry {fails + 1} of {FAIL_RETRIES})"


def errored_after(full, t):
    """True when Codex replied "Something went wrong" after time t."""
    for c in ((full.get('comments') or {}).get('nodes')) or []:
        if _login(c).startswith(CODEX) and ERROR_RE.search(c.get('body') or '') and (_ts(c.get('createdAt')) or 0) > t:
            return True
    return False


def answered_after(full, t):
    """True when Codex posted a review or a comment after time t."""
    for kind, at in (('reviews', 'submittedAt'), ('comments', 'createdAt')):
        for c in ((full.get(kind) or {}).get('nodes')) or []:
            if _login(c).startswith(CODEX) and (_ts(c.get(at)) or 0) > t:
                return True
    return False


def decide(full, last, now, wait=ASK_WAIT, again=False, fails=0):
    """(kind, why) for an ask on full's head; last is the time of the latest earlier ask
    for the head, or None. kind: 'ask' (first ask), 'retry', 'skip' or GAVE_UP. again: ask
    even when Codex answered the head, unless an ask of it is still pending (tangentswarm
    #120). fails: the failure retries logged for the head (fail_step, tangentswarm #490). Pure."""
    if answered(full):
        if not again or running(full):
            return 'skip', 'Codex already answered this head'
        step = fail_step(full, last, now, fails)
        if step:
            return step
        if last is not None and now - last < wait and not answered_after(full, last):
            return 'skip', f"an ask for this head is {int((now - last) // 60)} min old and still pending"
        return 'retry', 'the worker says this head is done: ask Codex again'
    if running(full):
        return 'skip', 'a Codex review of this head is running'
    step = fail_step(full, last, now, fails)  # before the first-ask rule: Codex's own trigger
    if step:  # (a draft marked ready) failed with no ask of ours, and retry_only must retry it
        return step
    if last is None:
        return 'ask', 'first ask for this head'
    if errored_after(full, last):
        return 'retry', 'Codex replied "Something went wrong"'
    age = now - last
    if age >= wait:
        return 'retry', f"{SILENT_WHY} for {int(age // 60)} min"
    return 'skip', f"an ask for this head is {int(age // 60)} min old and still pending"


def _state_time(state, key):
    """The time the once-key was marked, 0.0 when it has no readable time, else None."""
    data = getattr(state, 'data', None)
    if not isinstance(data, dict):
        return 0.0 if state is not None and state.done(key) else None
    v = (data.get('done') or {}).get(key)
    if not v:
        return None
    t = _ts(v) if isinstance(v, str) else None
    return t if t is not None else 0.0  # a key with no readable time is an old ask


def _merge_once_keys(state):
    """Add the once-keys on disk to state's in-memory keys. Only the 'done' keys: the
    caller's other unsaved state (the tick's screen hashes) is kept as it is."""
    data, path = getattr(state, 'data', None), getattr(state, 'path', None)
    if not isinstance(data, dict) or path is None:
        return
    try:
        disk = json.loads(path.read_text()).get('done') or {}
    except (OSError, ValueError, AttributeError):
        return
    mine = data.setdefault('done', {})
    for k, v in disk.items():
        mine.setdefault(k, v)


class _lock:
    """The interprocess lock around one decide-post-record (all posters share it)."""

    def __enter__(self):
        from . import tick
        path = tick.STATE_DIR / 'codex-ask.lock'
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, 'a')
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def ask(n, head, by, full, repo=REPO, sh=None, state=None, store=None, now=None, dry=False, wait=ASK_WAIT,
        retry_only=False, again=False, patch_of=None, compare_of=None, route=None, sleep=time.sleep, still=None,
        no_silent_retry=False, guard_first=False, gql=None):
    """The one way to post "@codex review" (tangentswarm #63). full is the PR read (head,
    commits, comments, reviews). Under the lock: read the earlier asks, decide(), and on
    'ask' or 'retry' post, mark the once-key and log the row with the head. A dry run
    decides only. retry_only: never a first ask (a Codex reply can only lead to a retry).
    no_silent_retry (tangentswarm #534): never a new ask only because the last ask got no
    answer for `wait` s. The periodic Auto Review check uses it, so a PR that Codex never
    answers (a repo without Codex) gets one ask per head, not one each `wait` s.
    again: the worker says this head is done although Codex already answered it (a finding
    it found already fixed, tangentswarm #120): ask once more. A first ask for a head with
    the same patch as the last reviewed, Codex-clean head is a carry instead (tangentswarm
    #162): kind 'carry', the marker comment posted, no "@codex review". patch_of(repo, base,
    head) is the patch id (codexcarry.patch). A carry is not a round, so the limit does not
    stop it. At the round limit (tangentswarm #183) a new round or a re-ask of an answered
    head is never posted (streak(): the rounds since the last clean pass, tangentswarm #790): kind 'limit', and the PR goes to Needs Input through route
    (route_limit; a dry run sends nothing); 'sent' says whether the Needs Input went through
    (a caller that remembers the head marks it only then).
    Returns {'posted', 'kind', 'why', 'round'} (and 'sent' for a non-dry 'limit').
    tangentswarm #284: the comment goes through REST (ghretry.comment: no GraphQL points) and a
    rate-limited post is tried again after each backoff delay (sleep); the once-key and the
    round row are written only after the post succeeded. Before each retry the PR is read
    again through REST (Codex on PR #329): a PR that is not open any more or has another head
    gets no post (ghretry.Stale); still() is the caller's own check (the card column). With
    guard_first, still() is also checked right before every action (Codex on PR #543): the
    first post, the carry marker and the Needs Input at the round limit. When it says no,
    nothing is sent and nothing is recorded. The handoff callers do not set it: their guard
    is for a retry, and their card can be on its way to Auto Review at the first post.
    tangentswarm #1017: a PR of a tracking-only board gets a post only while it is opted in: the
    labels are part of the guard, right before every action. gql: reads them (default hr-gate's)."""
    from . import board, ghretry, tick, tracking
    b = board.for_repo(repo)
    if getattr(b, 'tracking_only', False):
        if gql is None:
            from .advance import hr_gate
            gql = hr_gate()['gql']
        caller_still, caller_first = still, guard_first

        def still():
            return not tracking.read_alone(gql, b, repo, n) and (caller_still is None or caller_still())

        def first():  # the caller's own guard counts here only when it asked for it (guard_first)
            return still() if caller_first else not tracking.read_alone(gql, b, repo, n)
        guard_first = True
        if tracking.read_alone(gql, b, repo, n):
            return {'posted': False, 'kind': 'skip', 'why': tracking.why(b, repo, n), 'round': None}
    else:
        first = still
    if full.get('headRefOid') and full['headRefOid'] != head:
        return {'posted': False, 'kind': 'skip', 'why': f"the PR head is {full['headRefOid'][:8]}, not {head[:8]}",
                'round': None}
    if (full.get('state') or 'OPEN') != 'OPEN':  # Codex on PR #92: never ask on a closed or merged PR
        return {'posted': False, 'kind': 'skip', 'why': f"the PR is {full['state'].lower()}", 'round': None}
    if not again:  # tangentswarm #486: the draft's clean result is not final: ask the head again
        from . import draftclean
        again = draftclean.wants_ask(full, repo, n)
    if state is None:
        state = tick.State(tick.STATE_DIR / 'state.json')
    with _lock():
        now = time.time() if now is None else now
        key = once_key(n, head, repo)
        _merge_once_keys(state)  # another process may have asked meanwhile
        # tangentswarm #823: on a re-ask of an answered head, the round logged at the answer is
        # not a pending ask (a worker's own "@codex review" is still seen on GitHub)
        logged = asks_logged(n, head, repo, store, answered=again and answered(full))
        t = None if logged else _state_time(state, key)  # the key alone: an ask before #63
        times = logged + asks_on_github(full) + ([t] if t is not None else [])
        kind, why = decide(full, max(times) if times else None, now, wait, again=again,
                           fails=fail_retries(n, head, repo, store))
        if not dry and failed_after(full, None) is not None:
            # tangentswarm #490, Codex on PR #491: note it BEFORE any outcome, so the daemon tries
            # again after the backoff, and after a Needs Input route that failed or did not run
            # (a gh error, a stale read). Only a sent Needs Input drops the note.
            _fail_queue().note(repo, n, head, now=now)
        if kind == GAVE_UP:  # tangentswarm #490: Codex keeps failing this head
            if dry:
                return {'posted': False, 'kind': 'skip', 'why': why + ': would send it to Needs Input',
                        'round': None, 'gave_up': True}
            sh = sh or (lambda argv: tick.sh(argv, check=True))
            # Codex on PR #491: the read can be stale. Read the PR head and the caller's guard
            # (the card column) again right before the Needs Input route.
            if ghretry.pr_head(sh, repo, n) != ('open', head) or (still is not None and not still()):
                return {'posted': False, 'kind': 'skip', 'round': None,
                        'why': why + ': no Needs Input: the PR or its card changed since the read'}
            res = gave_up(n, head, by, full, repo, why, state, store, route)
            if res.get('sent'):
                _fail_queue().drop(repo, n, head)
            return res
        if retry_only and kind == 'ask':
            kind, why = 'skip', 'no earlier ask for this head to retry'
        if no_silent_retry and kind == 'retry' and why.startswith(SILENT_WHY):
            kind, why = 'skip', f"{why}: this head was asked once, so no new ask"
        miss = None  # tangentswarm #822: why no carry fired, logged on the round row
        if kind == 'ask':
            from . import codexcarry
            frm, pid, cwhy = codexcarry.find(n, head, full, repo, store or _store(), patch_of, compare_of)
            if frm:
                kind, why = 'carry', f"skipped: {cwhy}"
            else:
                miss = {'code': getattr(cwhy, 'code', None) or 'unknown', 'why': str(cwhy)}
        new_review = kind == 'ask' or (kind == 'retry' and answered(full))
        if new_review and streak(n, repo, store, full)[0] >= LIMIT:
            if dry:
                return {'posted': False, 'kind': 'limit', 'why': f"at the limit of {LIMIT} Codex rounds: "
                        'would send it to Needs Input', 'round': None}
            # Codex on PR #543 (class 1): the Needs Input route is an action too. With
            # guard_first, read the caller's guard right before it, as the GAVE_UP branch does.
            if guard_first and first is not None and not first():
                return {'posted': False, 'kind': 'skip', 'round': None,
                        'why': f"at the limit of {LIMIT} Codex rounds: no Needs Input: the card changed "
                               'since the read'}
            return at_limit(n, head, by, full, repo, state, store, route)
        if kind == 'skip' or dry:
            return {'posted': False, 'kind': kind, 'why': why, 'round': None}
        sh = sh or (lambda argv: tick.sh(argv, check=True))

        def unchanged():
            if ghretry.pr_head(sh, repo, n) != ('open', head):
                return False
            return still is None or still()
        # Codex on PR #543 (AGENTS.md class 1): ghretry runs its guard only before a retry, so
        # the caller's guard (the card column) is also checked here, right before the first
        # post of the ask or the carry marker, for a caller that asks for it (guard_first: the
        # periodic Auto Review check). A card that left its column gets no post.
        if guard_first and first is not None and not first():
            return {'posted': False, 'kind': 'skip', 'round': None,
                    'why': f"{why}: no post: the card changed since the read"}
        if kind == 'carry':
            landed = codexcarry.LANDED_WHY in why
            own = codexcarry.OWN_WHY in why
            selection = why.startswith(f'skipped: {codexcarry.SELECTION_WHY}')
            ghretry.comment(sh, repo, n, codexcarry.body(head, frm, pid, landed=landed, own=own,
                                                         selection=selection), sleep=sleep, still=unchanged)
            state.mark(key)
            log_carry(n, head, frm, pid, by, store=store, now=now, repo=repo, landed=landed, own=own,
                      selection=selection)
            return {'posted': False, 'kind': kind, 'why': why, 'round': None}
        ghretry.comment(sh, repo, n, ASK, sleep=sleep, still=unchanged)
        state.mark(key)
        if kind == 'ask':
            k = log_round(n, head, by, store=store, now=now, repo=repo, miss=miss)
        else:
            k = log_retry(n, head, by, why, store=store, now=now, repo=repo)
        return {'posted': True, 'kind': kind, 'why': why, 'round': k}


def log_round(n, head, by, store=None, now=None, repo=REPO, miss=None, trigger=None):
    """Log one "@codex review" request of PR n for head as the next round. Returns its number.
    miss: why the clean result of the last reviewed head did not carry ({'code', 'why'},
    codexcarry.MISS_CODES), kept in the row detail as "no_carry" (tangentswarm #822).
    trigger: what started the review of an unlogged ask (readyreview.trigger, tangentswarm #889)."""
    store = store or _store()
    k = len([r for r in rounds(n, store) if (r.get('repo') or REPO) == repo]) + 1
    detail = {'head': head, 'round': k, 'by': by}
    notes = [f"round {k} on {(head or '')[:8]}"]
    if miss:
        detail['no_carry'] = miss
        notes.append(f"no carry: {miss.get('code')}: {miss.get('why')}")
    if trigger:
        detail.update(trigger)
        notes.append(f"started by: {trigger.get('trigger')}")
    try:
        store.add_event('codex', ROUND, action=f"round {k}", pr=int(n), actor=by, repo=repo,
                        notes=notes, detail=detail, now=now)
    except Exception:
        pass
    return k


def log_retry(n, head, by, why, store=None, now=None, repo=REPO):
    """Log a re-ask of the same head: not a new round. Returns the head's round number."""
    store = store or _store()
    k = len([r for r in rounds(n, store) if (r.get('repo') or REPO) == repo])
    try:
        store.add_event('codex', RETRY, action=f"retry round {k}", pr=int(n), actor=by, repo=repo,
                        notes=[f"retry on {(head or '')[:8]}: {why}"],
                        detail={'head': head, 'round': k, 'by': by, 'why': why}, now=now)
    except Exception:
        pass
    return k


def log_carry(n, head, frm, pid, by, store=None, now=None, repo=REPO, landed=False, own=False,
              selection=False):
    """Log a carried clean result: head has the same patch as frm, or (landed) the patch of frm
    less changes that main landed (tangentswarm #790), or (own) the same own added and removed
    lines as frm, with other context (tangentswarm #822), or (selection) a change that differs
    from frm only in codexcarry.SELECTION_FILES (tangentswarm #888). Not a round."""
    from . import codexcarry
    what = ('main landed the rest of the patch' if landed else 'same own lines' if own
            else codexcarry.SELECTION_WHY if selection else 'same patch')
    try:
        (store or _store()).add_event('codex', CARRY, action=f"skipped: {what}", pr=int(n), actor=by, repo=repo,
                                      notes=[f"skipped: {what} on {(head or '')[:8]} as {(frm or '')[:8]}"],
                                      detail={'head': head, 'from': frm, 'patch': pid, 'by': by}, now=now)
    except Exception:
        pass


def round_logged(n, head, repo=REPO, store=None):
    """True when a round row of PR n in repo names head (a row with no repo is a platform row)."""
    for r in rounds(n, store):
        if (r.get('repo') or REPO) != repo:
            continue
        try:
            if json.loads(r['body'] or '{}').get('head') == head:
                return True
        except ValueError:
            continue
    return False


def result(n, head, status, detail='', store=None, now=None, repo=REPO, reviewed=True, trigger=None):
    """Log Codex's answer for a head of PR n in repo (clean or findings, with the detail).
    tangentswarm #273: a head that got a Codex review is a round even when no round row was
    logged for it (a worker posted its own "@codex review" before the swarm's ask, so ask()
    saw it on GitHub and logged none). Then a round row is logged first, under the ask lock,
    so ask() and a duplicate result event do not log a second round for the head. The result
    row names its repo. reviewed=False: Codex did not review head itself (a clean result
    carried from a head with the same patch, tangentswarm #162): no round is logged, so a carry
    never counts toward the round limit and codexcarry.last_head() keeps the reviewed head
    (Codex on PR #380). trigger (tangentswarm #889): readyreview.trigger's dict, kept in the
    detail of the result row and of an unlogged round. A second review of a head has no round
    row of its own, so triggers() counts the result rows."""
    store = store or _store()
    try:
        with _lock():
            if head and reviewed and not round_logged(n, head, repo, store):
                log_round(n, head, UNLOGGED, store=store, now=now, repo=repo, trigger=trigger)
    except Exception:
        pass
    try:
        store.add_event('codex', RESULT, action=status, pr=int(n), repo=repo, notes=[detail or status],
                        detail={'head': head, 'status': status, 'detail': detail, 'reviewed': bool(reviewed),
                                **(trigger or {})},
                        now=now)
    except Exception:
        pass


def report(days=7, top=10, store=None, now=None):
    """[{repo, pr, rounds, results: [(round, head, status, detail)]}] for the PRs with the most
    rounds in the last `days` days, most rounds first. The results after round 1 show what
    round 1 did not catch. PRs are keyed by repo and number; a result row with no repo (before
    tangentswarm #273) matches by its head only."""
    now = time.time() if now is None else now
    store = store or _store()
    since = now - days * 86400
    reqs, res = {}, {}
    for r in store.rows("stage='event' AND event IN (?, ?) AND received >= ?", (ROUND, RESULT, since)):
        d = json.loads(r['body'] or '{}')
        if r['event'] == ROUND:
            reqs.setdefault((r.get('repo') or REPO, r['pr']), []).append(d)
        else:
            res[(r.get('repo'), r['pr'], d.get('head'))] = d
    out = []
    for (repo, n), ds in reqs.items():
        def got(h):
            return res.get((repo, n, h)) or res.get((None, n, h)) or {}
        out.append({'repo': repo, 'pr': n, 'rounds': len(ds),
                    'results': [(i + 1, d.get('head'), got(d.get('head')).get('status', 'no answer'),
                                 got(d.get('head')).get('detail', '')) for i, d in enumerate(ds)]})
    return sorted(out, key=lambda x: (-x['rounds'], x['pr'], x['repo']))[:top]


def triggers(days=7, store=None, now=None):
    """{trigger: {'reviews': k, 'findings': k}} of the Codex reviews of the last `days` days, by
    what started them (readyreview.trigger, tangentswarm #889). One review gives more than one
    result row (Codex posts, then edits its summary), so a review counts once per repo, PR, head
    and answer time; findings in any of its rows count. A row with no trigger is left out."""
    now = time.time() if now is None else now
    seen = {}
    for r in (store or _store()).rows("stage='event' AND event=? AND received >= ?", (RESULT, now - days * 86400)):
        try:
            d = json.loads(r['body'] or '{}')
        except ValueError:
            continue
        if not isinstance(d, dict) or not d.get('trigger'):
            continue
        k = (r.get('repo') or REPO, r['pr'], d.get('head'), d.get('answer_at'))
        seen[k] = (d['trigger'], (k in seen and seen[k][1]) or d.get('status') == 'findings')
    out = {}
    for what, found in seen.values():
        c = out.setdefault(what, {'reviews': 0, 'findings': 0})
        c['reviews'] += 1
        c['findings'] += bool(found)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-codex-rounds', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--days', type=float, default=7)
    ap.add_argument('--top', type=int, default=10)
    a = ap.parse_args(argv)
    for row in report(a.days, a.top):
        where = '' if row['repo'] == REPO else row['repo']
        print(f"{where}#{row['pr']}: {row['rounds']} round(s)")
        for k, head, status, detail in row['results']:
            print(f"  round {k} {(head or '?')[:8]}: {status}" + (f" ({detail})" if detail else ''))
    for what, c in sorted(triggers(a.days).items()):  # tangentswarm #889
        print(f"started by {what}: {c['reviews']} review(s), {c['findings']} with findings")
    return 0


if __name__ == '__main__':
    sys.exit(main())
