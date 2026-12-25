"""A stuck worker (tangentswarm #207, platform #733 on 2026-12-05).

A relay to a worker's Claude fails with AgentNotReady when its prompt is not empty. That
is right for a moment (a user may be typing), but #733's Claude sat for hours on Claude's
/exit menu ('Background work is running... 1. Exit and stop tasks'), held open by a leftover
waiter shell, and the cascade tried the relay again on every pass, forever.

check(n, said) is called with the outcome of every relay to PR n's worker (Flow.give_worker
and the revive queue, slots.run_queued). A not-ready outcome starts a timer for n; any other
outcome stops it. The worker is stuck when:
  1. the relay was not ready for STUCK_AFTER seconds (about 10 minutes) in a row, or
  2. its Claude is on the /exit 'Background work is running' menu (agents.BLOCKING_SCREENS
     'exit_menu'): no user is typing there.
Then check() returns why, and the caller moves on (Flow.stuck_worker: the card goes to In
Progress and the relay waits for a Claude, so the fill goes on to the next Ready PR; the
revive queue goes on to the next PR). Michal gets one plain-English alert per stuck spell
through the stall channel (stall.send: the "tell me right away" channel of tangentswarm
#146 and #200). A failed alert is tried again on the next check.
tangentswarm #707: the alert goes to the stall bot of the PR's board (alerts.stall_bot; SwarmBot
on the platform board), and a worker that is still stuck STUCK_REALERT s after the last alert
is reported again ('still stuck'), once per STUCK_REALERT.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import localcfg

STUCK_AFTER = int(os.environ.get('SWARM_STUCK_AFTER', '600'))  # s of not-ready relays
# tangentswarm #707: a worker still stuck this long after the last alert is reported again
STUCK_REALERT = int(os.environ.get('SWARM_STUCK_REALERT', '14400'))
REPO = localcfg.MAIN_REPO  # the callers (Flow.give_worker, slots.run_queued) relay to platform PRs

# the AgentNotReady family (agents.py), as give_worker and revive report it
NOT_READY = ('not ready:', 'AgentNotReady', 'AgentBlocked', 'never reached an empty prompt',
             'agent is on the ')
EXIT_MENU = 'exit_menu screen'


def state_path():
    from . import alerts
    return Path(alerts.STATE).parent / 'stuck.json'  # read at call time: tests move STATE


def load():
    try:
        d = json.loads(state_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


@contextlib.contextmanager
def _locked():
    """AGENTS.md class 2: one check's read, change and write of stuck.json under a file lock
    (the cascade's Flow and its revive queue, and a second swarm-advance run)."""
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def not_ready(said):
    s = said or ''
    return any(w in s for w in NOT_READY)


def why_stuck(said, age):
    """Why the worker counts as stuck, or None."""
    if EXIT_MENU in (said or ''):
        return ("its Claude is stuck on the /exit menu 'Background work is running' "
                "(a background task keeps it open)")
    if age >= STUCK_AFTER:
        return f"its Claude did not take a relay for {int(age) // 60} minutes ({screen_of(said)})"
    return None


BLOCKED_RE = re.compile(r"agent is on the (?P<kind>\w+) screen; nothing sent \((?P<hint>.*)\)")


def screen_of(said):
    """tangentswarm #476: what holds the prompt, from the not-ready note: the blocking screen and
    its hint (agents.AgentBlocked), the menu and the key it needs (agents.menu_note), or the
    old 'its prompt was never empty' when the note names neither."""
    s = said or ''
    m = BLOCKED_RE.search(s)
    if m:
        return f"it is on the {m.group('kind')} screen: {m.group('hint')}"
    i = s.find('; it shows a menu ')
    if i >= 0:
        return s[i + 2:].splitlines()[0][:400]
    return 'its prompt was never empty'


def alert_text(n, why, said):
    pane = ''
    for w in (said or '').replace(':', ' ').split():
        if w.startswith('%') and w[1:].isdigit():
            pane = f" in tmux pane {w}"
            break
    return (f"The swarm cannot reach the worker of #{n}: {why}{pane}. The swarm does not wait for it: "
            f"the card goes to In Progress and the relay waits for a Claude, so the next PR moves on. "
            f"To free it, answer or close that Claude by hand; the swarm then gives the relay to it "
            f"or to a fresh Claude.")


def still_text(n, why, said, hours):
    return f"Still stuck after {hours} h, not fixed since the last alert. " + alert_text(n, why, said)


def check(n, said, now=None, send=None, repo=REPO):
    """Record the outcome of one relay to PR n's worker. Returns why the worker is stuck,
    or None. said: the result line ('' or None when the relay was delivered). repo: the PR's
    repo, whose board's bot gets the alert (stall.send)."""
    with _locked():
        return _check(n, said, now, send, repo)


def _check(n, said, now, send, repo):
    n = str(int(str(n).lstrip('#')))
    t = time.time() if now is None else now
    d = load()
    if not not_ready(said):
        if n in d:
            d.pop(n)
            _save(d)
        return None
    rec = d.setdefault(n, {'since': t})
    why = why_stuck(said, t - float(rec.get('since') or t))
    # tangentswarm #707: told once per spell, then again every STUCK_REALERT s while it lasts.
    # A record of an older version has no told_at: its spell started at since.
    told_at = float(rec.get('told_at') or rec.get('since') or t)
    again = bool(why and rec.get('told') and t - told_at >= STUCK_REALERT)
    if why and (not rec.get('told') or again):
        from . import eventdb, stall
        since = int(float(rec['since']))
        text = still_text(n, why, said, int(t - since) // 3600) if again else alert_text(n, why, said)
        k = f"stuck:#{n}@{since}" + (f":again@{int(t)}" if again else '')
        if send is None:
            ok, note = stall.send(text, k, pr=int(n), now=t, kind='stuck', repo=repo)
        else:
            ok, note = send(text, k, pr=int(n), now=t, kind='stuck')
        if ok:  # AGENTS.md class 3: a failed alert leaves the record to try again next check
            rec['told'] = True
            rec['told_at'] = t
        elif not again:
            rec['told'] = False
        rec['note'] = note
        eventdb.log_event('stuck', source='stuck', action=('realerted' if again else 'alerted') if ok
                          else 'alert-failed', pr=int(n), repo=repo, notes=[text[:600]],
                          error=None if ok else note[:300])
    if why:
        rec['why'] = why
    _save(d)
    return why
