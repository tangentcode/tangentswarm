"""Codex reviews a PR by itself when a draft is marked ready (tangentswarm #889).

Codex's own receipt says so: "Reviews are triggered when you ... Mark a draft as ready". So a
head that the swarm took as clean with no ask (a carried clean result, #162 and #822, or a head
that Codex already answered) can still get a review, about 2 to 3 minutes after `gh pr ready`
(platform #1307, #1336 and #1337: each review found a P2, and the PR was sent back).

problem() is the wait: a clean result that is older than the last ready event of the PR is not
final until one of these comes:
  - Codex posts a result for the head after the ready event (draftclean.result_after);
  - WAIT s passed since the ready event and no Codex review of the head is running;
  - RUN_WAIT s passed since the ready event (a summary that says "running" for ever).
The shared gate (advance.minbot_check: the MinBot check of every board and hr-gate condition 4)
and the Project 6 merge check (p6merge.problems) read it. The ready event is read from GitHub
with the PR (FIELDS), so it does not matter who marked the PR ready, and there is no state file.
A read with no ready event (a PR opened ready) never waits here.

When only time ends the wait, no event comes. The failed-check record of a platform PR then
holds the end of the wait (ready_wait, advance.minbot_state), and swarm-promoted queues a cascade
once it passed (due(), Promoter.ready_due). The board pass of Project 6 runs every few minutes.

trigger() says what started a Codex review, for the codex-round and codex-result rows.
"""
import os
import time

# On the last 50 PRs of platform and of tangentswarm (2026-12-28), Codex answered 47 to 241 s after
# the PR was marked ready (a late re-ask aside); two ready events got no answer at all
WAIT = int(os.environ.get('SWARM_READY_REVIEW_WAIT', '300'))  # s; 0: no wait
RUN_WAIT = int(os.environ.get('SWARM_READY_REVIEW_RUN_WAIT', '1800'))  # s; the most, while a review runs
DUE_FOR = 3600  # s: due() names a wait that ended at most this long ago (an old record is left alone)
WHY = "waits for Codex's own review of the PR that was marked ready"  # gatechecks.ci_wait reads it

FIELDS = ('readyEvents: timelineItems(last:10,itemTypes:[READY_FOR_REVIEW_EVENT]){nodes{'
          '...on ReadyForReviewEvent{createdAt}}}')

ASKED, READY, UNKNOWN = 'comment', 'marked-ready', 'unknown'  # trigger()


def _ts(iso):
    from . import codexrounds
    return codexrounds._ts(iso)


def ready_times(pr):
    """The times of the ready events in the read, oldest first."""
    ts = [_ts((e or {}).get('createdAt')) for e in ((pr or {}).get('readyEvents') or {}).get('nodes') or []]
    return sorted(t for t in ts if t is not None)


def wait_end(pr, now=None):
    """The epoch second at which the wait of PR read pr ends by time alone, or None when it does
    not wait (now)."""
    from . import codexrounds, draftclean
    head = (pr or {}).get('headRefOid') or ''
    times = ready_times(pr)
    if not head or not times or WAIT <= 0:
        return None
    now = time.time() if now is None else now
    at = times[-1]
    end = at + (max(WAIT, RUN_WAIT) if codexrounds.running(pr) else WAIT)
    if now >= end or draftclean.result_after(pr, head, at):
        return None
    return int(end)


def problem(pr, now=None):
    """Why the clean Codex result of PR read pr is not final yet, or None."""
    if wait_end(pr, now) is None:
        return None
    return (f"{WHY}: no Codex result on {pr['headRefOid'][:8]} since then "
            "(an older or carried clean result is not final yet, tangentswarm #889)")


def due(failed, now=None):
    """{key: end} of the failed-check records (advance.load_failed()) whose wait ended by time:
    the next cascade checks those PRs again. The key names the PR and the end."""
    now = time.time() if now is None else now
    out = {}
    for n, rec in (failed or {}).items():
        end = rec.get('ready_wait') if isinstance(rec, dict) else None
        if isinstance(end, (int, float)) and end <= now <= end + DUE_FOR:
            out[f"#{n}@{int(end)}"] = end
    return out


def _answers(pr, head):
    """The times of Codex's results for head, oldest first: its reviews and clean receipts.
    With neither, the edit times of its completed summaries (an edit follows each review, so
    it is not counted beside one)."""
    from . import advance, codexsummary
    out = [_ts(r.get('submittedAt')) for r in (pr.get('reviews') or {}).get('nodes') or []
           if advance._codex(r) and (r.get('commit') or {}).get('oid') == head]
    comments = [c for c in (pr.get('comments') or {}).get('nodes') or [] if advance._codex(c)]
    out += [_ts(c.get('createdAt')) for c in comments if advance._receipt(c.get('body') or '', head)]
    out = sorted(t for t in out if t is not None)
    if out:
        return out
    done = [c for c in comments if codexsummary.result(c.get('body'), head) in (codexsummary.CLEAN,
                                                                               codexsummary.FINDINGS)]
    return sorted(t for t in (_ts(c.get('updatedAt') or c.get('createdAt')) for c in done) if t is not None)


def trigger(pr, head):
    """{'trigger', 'answer_at'} (and 'ready_at' for READY): what started the last Codex review of
    head in PR read pr. ASKED: an "@codex review" comment that no earlier result of the head
    answered. READY: no such comment, and the PR was marked ready at most RUN_WAIT s before the
    result. Else UNKNOWN. An ask and a ready event together (the normal handoff) are ASKED."""
    from . import codexrounds
    got = _answers(pr, head)
    if not got:
        return {'trigger': UNKNOWN, 'answer_at': None}
    at, before = got[-1], got[-2] if len(got) > 1 else 0
    out = {'trigger': UNKNOWN, 'answer_at': int(at)}
    if any(before < t <= at for t in codexrounds.asks_on_github(pr)):
        return dict(out, trigger=ASKED)
    ready = [t for t in ready_times(pr) if max(before, at - RUN_WAIT) < t <= at]
    if ready:
        return dict(out, trigger=READY, ready_at=int(ready[-1]))
    return out
