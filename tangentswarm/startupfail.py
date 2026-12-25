"""Checks that GitHub could not start (tangentswarm #163, #165).

A GitHub Actions run with the conclusion "startup_failure" never started a job: no test ran.
The cause is usually a broken workflow file, an Actions spending or minutes limit, or a
GitHub outage, and a worker cannot fix it. Platform #614 sat in Auto Review for days with 24
such runs, and a check_suite startup_failure was logged as "CI green" (#165).

So:
  - failed_to_start(runs) finds the workflows whose newest run on a head failed to start
    (a newer run of the same workflow that started replaces an older startup failure);
  - the MinBot check (advance.minbot_check) never passes CI on such a head;
  - tell_once() sends Michal one plain-English notice (which PR, since when, the run link)
    per repo, PR and head. The once-key is marked only after a delivered notice, so a
    failed send is tried again on the next pass.
"""
import json
from datetime import datetime

from . import localcfg

STARTUP_FAILURE = 'startup_failure'


def head_runs(head, repo):
    """Every workflow run on commit head of repo (REST, all pages: Codex on PR #295, a
    workflow's newest run can be past the first 100). Raises RuntimeError when the read fails."""
    from . import proc
    pages = proc.read_json('gh', 'api', '--paginate', '--slurp',  # tangentswarm #205: retried
                           f'repos/{repo}/actions/runs?head_sha={head}&per_page=100',
                           who='swarm-startupfail', what=f"workflow runs of {head[:8]}")
    return [w for page in pages or [] for w in page.get('workflow_runs') or []]


def _workflow(w):
    return w.get('workflow_id') or w.get('path') or w.get('name') or ''


def failed_to_start(runs, head=None):
    """The newest run of each workflow on head, kept when it failed to start; oldest first.
    A run on another head is ignored (the head_sha filter of the run list can lag)."""
    runs = [w for w in runs or () if head is None or w.get('head_sha') in (None, head)]
    runs = sorted(runs, key=lambda w: (w.get('created_at') or '', w.get('id') or 0), reverse=True)
    newest, seen = [], set()
    for w in runs:
        wf = _workflow(w)
        if wf not in seen:
            seen.add(wf)
            newest.append(w)
    return [w for w in reversed(newest) if w.get('conclusion') == STARTUP_FAILURE]


def _since(failed, runs):
    """The time of the oldest startup failure on the head, as epoch seconds, or None."""
    times = [w.get('created_at') for w in list(runs or ()) + list(failed)
             if w.get('conclusion') == STARTUP_FAILURE and w.get('created_at')]
    for s in sorted(times):
        try:
            return datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
        except ValueError:
            continue
    return None


def why(failed):
    """The short reason for a MinBot check line."""
    names = ', '.join(f'"{w.get("name") or _workflow(w)}"' for w in failed)
    return f"GitHub could not start the checks on this head ({names}: startup_failure); no test ran"


def notice(repo, pr, head, failed, runs=None):
    """The plain-English notice to Michal."""
    from . import alerts
    t = _since(failed, runs)
    since = f" since {alerts.et_stamp(t, '%b %-d %-I:%M %p ET')}" if t else ''
    urls = ' '.join(w.get('html_url') for w in failed if w.get('html_url'))
    names = ', '.join(f'"{w.get("name") or _workflow(w)}"' for w in failed)
    return (f"GitHub could not start the checks on {repo}#{pr} (head {head[:8]}){since}. "
            f"The runs of {names} ended in startup_failure, so no test ran and the PR waits with no "
            "CI result. This is usually a broken workflow file, an Actions spending or minutes limit, "
            "or a GitHub outage: a worker cannot fix it."
            + (f" Run: {urls}" if urls else ''))


def once_key(repo, pr, head):
    return f"ci-startup:{repo}#{int(pr)}@{head}"


def send_notice(text, key, pr=None):
    """Deliver one notice to Michal (the stall webhook, or a swarmbot wake). (ok, note)."""
    from . import stall
    return stall.send(text, key, pr=pr, kind='ci-startup')


def tell_once(repo, pr, head, failed, runs=None, send=None, st=None):
    """Tell Michal once per repo, PR and head that GitHub could not start the checks. The
    check, the send and the mark run under one interprocess lock, and the key is marked only
    after a delivered notice. Returns a short note for the log."""
    from . import alerts
    if not failed:
        return 'no startup failure on the head'
    once = once_key(repo, pr, head)
    st = st or alerts.state()
    with alerts.once_lock(once):
        if alerts.done_now(st, once):
            return f'{localcfg.HUMAN} was already told about the startup failure on {head[:8]}'
        ok, note = (send or send_notice)(notice(repo, pr, head, failed, runs), once, pr=int(pr))
        if not ok:
            return f'the startup-failure notice was not delivered ({note}); the next pass tries again'
        st.mark(once)
    return f'told {localcfg.HUMAN}: GitHub could not start the checks on {head[:8]} ({note})'


def check(repo, pr, head, read=None, send=None):
    """Read the runs on head and tell Michal when some failed to start. (failed, note)."""
    runs = (read or head_runs)(head, repo)
    failed = failed_to_start(runs, head)
    if not failed:
        return [], None
    return failed, tell_once(repo, pr, head, failed, runs, send=send)
