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
"""
import json
import os
import re
import time
from pathlib import Path

STUCK_AFTER = int(os.environ.get('SWARM_STUCK_AFTER', '600'))  # s of not-ready relays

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


def check(n, said, now=None, send=None):
    """Record the outcome of one relay to PR n's worker. Returns why the worker is stuck,
    or None. said: the result line ('' or None when the relay was delivered)."""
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
    if why and not rec.get('told'):
        from . import eventdb, stall
        text = alert_text(n, why, said)
        ok, note = (send or stall.send)(text, f"stuck:#{n}@{int(float(rec['since']))}", pr=int(n), now=t,
                                        kind='stuck')
        rec['told'] = bool(ok)
        rec['note'] = note
        eventdb.log_event('stuck', source='stuck', action='alerted' if ok else 'alert-failed', pr=int(n),
                          notes=[text[:600]], error=None if ok else note[:300])
    if why:
        rec['why'] = why
    _save(d)
    return why
