"""The one fill routine for Ready, Staging and Human Review (tangentswarm #144).

Michal 2026-11-18 2:01 PM ET: "we should just have one copy of this logic that just scans it
from top to bottom and just pulls anything that needs to happen ... just fills the whole
thing." Every trigger (a merge, a reject, a close, any move out of Human Review, the
swarm-promoted poll and its SIGUSR1, the cascade, swarm-flow step, swarm-advance) asks
plan() what to do, and a pulled Ready PR asks landing() where to go. No trigger has its own
count or its own target.

From the top down (tangentswarm #210, Michal 2026-12-05: Human Review has no cap and no slot
count; the "exactly two" fill is gone):
  1. Every Staging PR may leave now (promote). It goes where its label says
     (board.after_staging): human-review to Human Review, else Ready. Neither has a target.
  2. Staging holds STAGING_TARGET (2), pulled from Ready (pull: the Staging gap less the pulls
     in flight). A pulled PR always lands in Staging (landing): there is no straight move
     from Ready into Human Review.
  3. Ready short of its target: the cascade's signal step starts new work (slots).
A Ready PR that already went through Staging at its head (staged) is on staging and waits
for its merge: the pull never takes it again (top()).
Until tangentswarm #211 moves the Staging step before Ready on Project 4, the pull from Ready,
its floor and its pre-merge stay as they were (Michal's decision on PR #233, option A).
Only the TOP Ready PR is looked at (Michal 2026-11-18 2:09 PM ET: "we should just do the first
ticket. In ready."): it is the only one checked against main. After every merge into main it
is updated onto the new main (its preview branch) and its tests run again there; when it merges cleanly
and they pass, it moves up. tangentswarm #146: when it conflicts or its tests fail, it stays in
Ready (label pre-merging) and its worker fixes it in place; it never goes to In Progress. The
fill WAITS on it: it never skips ahead to the second Ready PR (top()). No PR further down
Ready is checked against main or reworked until it reaches the top. When Human Review cannot
be kept at its target, the cascade sends a stall notice that names the blocked PR
(tangentswarm.stall).
The pick order is the shared one (board.pick_key): fast-track first, then milestone, then the
lowest PR number.
"""
import os
from collections import namedtuple

from . import board

STAGING_TARGET = int(os.environ.get('SWARM_STAGING_FLOOR', os.environ.get('SWARM_STAGING_TARGET', '2')))

Plan = namedtuple('Plan', 'hr staging flying promote direct pull')


def _n(x):
    return x if isinstance(x, int) else len(x or [])


def plan(cols, flying=0, staging_target=None):
    """What the board needs now, top down. cols: {column: [cards]}; flying: the pulls in
    flight (a count or a collection) that are not in Staging yet.
      promote  Staging PRs that may leave now (each to Human Review or Ready, by its label)
      direct   always 0: no pulled PR goes straight to Human Review (tangentswarm #210)
      pull     Ready PRs to pull now (the Staging gap less the pulls in flight)"""
    st_t = STAGING_TARGET if staging_target is None else staging_target
    hr, st, fly = _n(cols.get(board.HUMAN_REVIEW)), _n(cols.get(board.STAGING)), _n(flying)
    from . import stagingplace
    if stagingplace.enabled():  # tangentswarm #211: the Staging place moves cards; no pull, no promote
        return Plan(hr, st, fly, 0, 0, 0)
    return Plan(hr, st, fly, st, 0, max(0, st_t - st - fly))


def top(cols, flying=(), staged=()):
    """The one Ready PR the fill looks at: the first not-draft Ready PR not in a pull and not
    already staged at its head (staged: PR numbers), in the shared pick order (fast-track,
    milestone, lowest number), or None."""
    from . import flow
    skip = set(flying or ()) | set(staged or ())
    ready = [p for p in cols.get(board.READY, []) if not p.get('draft') and p['number'] not in skip]
    return flow.ready_order(ready)[0] if ready else None


def staged(cols, gated):
    """The Ready PRs (numbers) that already went through Staging at their head: hr-gate's
    latest apply line for (#n, head8) is a pass (gated: promoted.gate_times). They are on
    staging and wait for the owner bot's merge (tangentswarm #210), so no pull takes them."""
    return {p['number'] for p in cols.get(board.READY, [])
            if (f"#{p['number']}", (p.get('head') or '')[:8]) in (gated or ())}


def staged_by_log(cols, g):
    """staged() with the gate passes read from hr-gate's log (g['LOG']); an unreadable log
    means no PR is staged."""
    from pathlib import Path
    from .promoted import gate_times
    try:
        text = Path(g['LOG']).read_text()
    except (KeyError, TypeError, OSError):
        return set()
    return staged(cols, gate_times(text))


def landing(cols=None):
    """The column a pulled Ready PR goes into: always Staging (tangentswarm #210). It leaves
    Staging by its label (board.after_staging)."""
    return board.STAGING


def columns_of(prs, moved=None):
    """{column: [cards]} of the open, not parked cards in prs ({n: card}), with this pass's
    own moves ({n: column}) applied (the board read does not show them yet)."""
    cols = {}
    for n, p in (prs or {}).items():
        if p.get('state', 'OPEN') != 'OPEN' or p.get('parked'):
            continue
        col = (moved or {}).get(n, p.get('col'))
        cols.setdefault(col, []).append(p)
    return cols


def text(pl, staging_target=None):
    """One line for the logs."""
    st_t = STAGING_TARGET if staging_target is None else staging_target
    fl = f" + {pl.flying} in flight" if pl.flying else ''
    return (f"Human Review {pl.hr} (no cap), Staging {pl.staging}/{st_t}{fl}: may leave Staging {pl.promote}, "
            f"pull {pl.pull}")
