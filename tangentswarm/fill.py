"""The one fill routine for Ready, Staging, Final Review and Human Review (tangentswarm #144,
#191: Final Review and Human Review are the two review columns after Staging, each with its own
HR_TARGET slots; a PR goes to the one board.review_col names).

Michal 2026-11-18 2:01 PM ET: "we should just have one copy of this logic that just scans it
from top to bottom and just pulls anything that needs to happen ... just fills the whole
thing." Every trigger (a merge, a reject, a close, any move out of Human Review, the
swarm-promoted poll and its SIGUSR1, the cascade, swarm-flow step, swarm-advance) asks
plan() what to do, and a pulled Ready PR asks landing() where to go. No trigger has its own
count or its own target.

From the top down:
  1. Human Review holds HR_TARGET (2). Fill it from Staging first (promote), in the pick order.
  2. A Human Review slot that no Staging PR can fill is filled straight from Ready: the next
     pulled Ready PR lands in Human Review, not in Staging (direct).
  3. Then Staging holds STAGING_TARGET (2), pulled from Ready.
  4. So the pulls in flight make up the whole gap: (HR_TARGET + STAGING_TARGET) minus what
     Human Review, Staging and the pulls in flight already hold (pull).
  5. Ready short of its target: the cascade's signal step starts new work (slots).
Only the TOP Ready PR is looked at (Michal 2026-11-18 2:09 PM ET: "we should just do the first
ticket. In ready."): it is the only one checked against main. After every merge into main it
is updated onto the new main (its -vN) and its tests run again there; when it merges cleanly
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

HR_TARGET = int(os.environ.get('SWARM_HR_TARGET', '2'))
STAGING_TARGET = int(os.environ.get('SWARM_STAGING_FLOOR', os.environ.get('SWARM_STAGING_TARGET', '2')))

Plan = namedtuple('Plan', 'hr staging flying promote direct pull by', defaults=(None,))


def _n(x):
    return x if isinstance(x, int) else len(x or [])


def _routed(cards, col, b=None):
    """How many of cards (a list, or a bare count: all of them go to the default review
    column) go to review column col after Staging (board.review_col, tangentswarm #191)."""
    if isinstance(cards, int):
        return cards if col == board.default_review(b) else 0
    return sum(1 for p in cards or [] if board.review_col(p, b) == col)


def plan(cols, flying=0, hr_target=None, staging_target=None, b=None):
    """What the board needs now, top down. cols: {column: [cards]}; flying: the pulls in
    flight (a count or a collection) that are not in Staging or a review column yet.
      promote  Staging PRs to move into their review column now
      direct   review slots no Staging PR fills: that many next pulled PRs land there
      pull     Ready PRs to pull now (review gap + Staging gap - pulls in flight)
      by       {review column: (held, promote, direct)}

    tangentswarm #191: a PR goes to Final Review, or to Human Review when it has the
    human-review label (board.review_col). Each column has its own HR_TARGET slots. The
    default column (Final Review; Human Review on a board with no Final Review option) is
    filled as before. The other one (Human Review next to Final Review) holds the PRs that ask
    for the human: its gap counts for a pull only for such Ready PRs that the strict pull
    order reaches (_other_pulls; methodology #177: it holds two whenever two such PRs are
    available)."""
    hr_t = HR_TARGET if hr_target is None else hr_target
    st_t = STAGING_TARGET if staging_target is None else staging_target
    st, fly = _n(cols.get(board.STAGING)), _n(flying)
    dflt = board.default_review(b)
    by, gap, held, room = {}, 0, 0, {}
    for c in board.review_cols(b):
        have = _n(cols.get(c))
        prom = min(max(0, hr_t - have), _routed(cols.get(board.STAGING), c, b))
        if c == dflt:
            gap += hr_t - have - prom  # as before #191: a column over its target lowers the pull
        else:
            room[c] = max(0, hr_t - have - prom)
        by[c] = (have, prom, max(0, hr_t - have - prom) if c == dflt else 0)
        held += have
    promote = sum(v[1] for v in by.values())
    base = gap + st_t - (st - promote) - fly  # the default column's gap and the Staging gap
    extra, held_fly = _other_pulls(cols, flying, room, base, b) if room else ({}, 0)
    for c, k in extra.items():
        by[c] = by[c][:2] + (k,)
    direct = sum(v[2] for v in by.values())
    pull = max(0, base + held_fly + sum(extra.values()))
    return Plan(held, st, fly, promote, direct, pull, by)


def _other_pulls(cols, flying, room, base, b=None):
    """({review column: pulls}, in-flight pulls that hold such a slot) for the review columns besides the default one (Human Review
    next to Final Review). Codex on PR #197: the pull takes Ready PRs in the strict pick order
    and never skips one, so walk that order: a PR whose own column (board.review_col) has a
    free slot lands there and adds one pull; any other PR lands in the default column or in
    Staging and uses one of the base pulls (the default column's gap and the Staging gap less
    the pulls in flight). The walk stops at the first PR with no place: the PRs behind it are
    not pulled in this pass. A pull in flight that goes to such a column holds its slot."""
    from . import flow
    room, out, held = dict(room), {c: 0 for c in room}, 0
    nums = set(flying) if not isinstance(flying, int) else set()
    ready = [p for p in cols.get(board.READY) or [] if isinstance(p, dict) and not p.get('draft')]
    for p in ready:
        c = board.review_col(p, b)
        if p['number'] in nums and room.get(c, 0) > 0:
            room[c] -= 1
            held += 1  # it is counted in flying, but it does not use a base pull
    for p in flow.ready_order([p for p in ready if p['number'] not in nums]):
        c = board.review_col(p, b)
        if room.get(c, 0) > 0:
            room[c] -= 1
            out[c] += 1
        elif base + held > 0:
            base -= 1
        else:
            break
    return out, held


def top(cols, flying=()):
    """The one Ready PR the fill looks at: the first not-draft Ready PR not in a pull, in the
    shared pick order (fast-track, milestone, lowest number), or None."""
    from . import flow
    skip = set(flying or ())
    ready = [p for p in cols.get(board.READY, []) if not p.get('draft') and p['number'] not in skip]
    return flow.ready_order(ready)[0] if ready else None


def landing(cols, hr_target=None, pr=None, b=None):
    """The column a pulled Ready PR goes into when it is ready to move: its review column
    (board.review_col: Final Review, or Human Review for the human-review label; tangentswarm
    #191) when that column has a slot that no Staging PR for it fills (Staging PRs are ahead
    of it), else Staging. pr None: a PR without the label."""
    hr_t = HR_TARGET if hr_target is None else hr_target
    to = board.review_col(pr, b) if pr is not None else board.default_review(b)
    have = _n(cols.get(to)) + _routed(cols.get(board.STAGING), to, b)
    return to if have < hr_t else board.STAGING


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


def text(pl, hr_target=None, staging_target=None):
    """One line for the logs."""
    hr_t = HR_TARGET if hr_target is None else hr_target
    st_t = STAGING_TARGET if staging_target is None else staging_target
    fl = f" + {pl.flying} in flight" if pl.flying else ''
    by = pl.by or {board.HUMAN_REVIEW: (pl.hr, pl.promote, pl.direct)}
    held = ', '.join(f"{c} {v[0]}/{hr_t}" for c, v in by.items())
    into = ', '.join(f"straight to {c} {v[2]}" for c, v in by.items())
    return (f"{held}, Staging {pl.staging}/{st_t}{fl}: promote {pl.promote}, {into}, pull {pl.pull}")
