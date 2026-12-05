"""The one fill routine for Ready, Staging, Final Review and Human Review (tangentswarm #144,
#191: Final Review and Human Review are the two review columns, each with its own HR_TARGET
slots; a PR goes to the one board.review_col names).

Michal on PR #197 (2026-12-04 7:23 PM ET): Staging and its target exist only to feed Human
Review, so the human never waits. Steps 1 to 4 below count only the PRs for Human Review (with
the human-review label; every PR on a board with no Final Review option). A PR for Final
Review moves from Ready straight into a free Final Review slot, in the pick order (to_final):
no pull, no Staging slot, no pre-merge. The manager agent of the board checks and merges it.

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
    column) go to review column col (board.review_col, tangentswarm #191)."""
    if isinstance(cards, int):
        return cards if col == board.default_review(b) else 0
    return sum(1 for p in cards or [] if board.review_col(p, b) == col)


def plan(cols, flying=0, hr_target=None, staging_target=None, b=None):
    """What the board needs now, top down. cols: {column: [cards]}; flying: the pulls in
    flight (a count or a collection) that are not in Staging or a review column yet.
      promote  PRs to move into their review column now: Staging PRs, and on a board with
               Final Review also the Ready PRs that go straight into it (to_final)
      direct   Human Review slots no Staging PR fills: that many next pulled PRs land there
      pull     Ready PRs to pull now (the Human Review gap + the Staging gap - pulls in flight)
      by       {review column: (held, promote, direct)}

    tangentswarm #191: a PR goes to Human Review when it has the human-review label, else to
    Final Review (board.review_col). Each column has its own HR_TARGET slots. Michal on PR
    #197 (2026-12-04 7:23 PM ET): Staging, its target and the pulls exist only to keep Human
    Review stocked. So the pull and the Staging gap count only the PRs that go through
    Staging (board.via_staging). A PR for Final Review never takes a Staging slot: it moves
    from Ready straight into a free Final Review slot (to_final), and an empty Final Review
    slot never makes the fill pull. On a board with no Final Review option every PR goes
    through Staging to Human Review, as before."""
    hr_t = HR_TARGET if hr_target is None else hr_target
    st_t = STAGING_TARGET if staging_target is None else staging_target
    staging, fly = cols.get(board.STAGING), _n(flying)
    by = {}
    have = _n(cols.get(board.HUMAN_REVIEW))
    st_h = _routed(staging, board.HUMAN_REVIEW, b)  # the Staging PRs that feed Human Review
    prom = min(max(0, hr_t - have), st_h)
    gap = hr_t - have - prom  # as before #191: a column over its target lowers the pull
    by[board.HUMAN_REVIEW] = (have, prom, max(0, gap))
    pull = max(0, gap + st_t - (st_h - prom) - fly)
    if board.has_final_review(b):
        pull = min(pull, len(_lane(cols, flying, True, b)))  # only a PR for Human Review is pulled
        fr = _n(cols.get(board.FINAL_REVIEW))
        room = max(0, hr_t - fr)
        prom_st = min(room, _routed(staging, board.FINAL_REVIEW, b))  # one left in Staging from before
        prom_r = min(room - prom_st, len(_lane(cols, flying, False, b)))
        by = {board.FINAL_REVIEW: (fr, prom_st + prom_r, 0), **by}
    held = sum(v[0] for v in by.values())
    promote = sum(v[1] for v in by.values())
    direct = sum(v[2] for v in by.values())
    return Plan(held, _n(staging), fly, promote, direct, pull, by)


def _lane(cols, flying, staged, b=None):
    """The not-draft Ready PRs not in a pull that go through Staging (staged True) or
    straight to Final Review (staged False), in the shared pick order."""
    from . import flow
    nums = set(flying) if not isinstance(flying, int) else set()
    ready = [p for p in cols.get(board.READY) or [] if isinstance(p, dict) and not p.get('draft')
             and p.get('number') not in nums and board.via_staging(p, b) == staged]
    return flow.ready_order(ready) if ready else []


def to_final(cols, flying=(), hr_target=None, b=None):
    """The Ready PRs to move straight into Final Review now (Michal on PR #197): the PRs
    without the human-review label, in the shared pick order, up to the free Final Review
    slots. (A PR for Final Review still in Staging from before this rule moves first: the
    promote fast path runs its Staging pass before this one.) [] on a board with no Final
    Review option."""
    if not board.has_final_review(b):
        return []
    hr_t = HR_TARGET if hr_target is None else hr_target
    room = hr_t - _n(cols.get(board.FINAL_REVIEW))
    return _lane(cols, flying, False, b)[:max(0, room)]


def top(cols, flying=(), b=None):
    """The one Ready PR the fill looks at: the first not-draft Ready PR not in a pull that
    goes through Staging (board.via_staging: a PR for Final Review is never pulled), in the
    shared pick order (fast-track, milestone, lowest number), or None."""
    from . import flow
    skip = set(flying or ())
    ready = [p for p in cols.get(board.READY, []) if not p.get('draft') and p['number'] not in skip
             and board.via_staging(p, b)]
    return flow.ready_order(ready)[0] if ready else None


def landing(cols, hr_target=None, pr=None, b=None):
    """The column a pulled Ready PR goes into when it is ready to move: Human Review when it
    has a slot that no Staging PR for it fills (Staging PRs are ahead of it), else Staging.
    tangentswarm #191, Michal on PR #197: a PR for Final Review (no human-review label) is
    never pulled; one pulled before that rule goes to Final Review when it has a slot, else
    it stays in Ready (READY), never in Staging. pr None: a PR that goes through Staging."""
    hr_t = HR_TARGET if hr_target is None else hr_target
    if pr is not None and not board.via_staging(pr, b):
        return board.FINAL_REVIEW if _n(cols.get(board.FINAL_REVIEW)) < hr_t else board.READY
    have = _n(cols.get(board.HUMAN_REVIEW)) + _routed(cols.get(board.STAGING), board.HUMAN_REVIEW, b)
    return board.HUMAN_REVIEW if have < hr_t else board.STAGING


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
