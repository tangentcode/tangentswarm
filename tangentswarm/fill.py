"""What is left of the one fill routine (tangentswarm #144): staged().

tangentswarm #381 (Michal 2026-12-07: "I don't even want it to be a flag. I want this to be the
behavior."): the Staging place (tangentswarm.stagingplace) is the only Staging behavior. The old
fill (Ready -> Staging pulls, Staging -> Human Review promotes, fill.plan) is gone.
"""
from . import board


def staged(cols, gated):
    """The Ready PRs (numbers) that already went through Staging at their head: hr-gate's
    latest apply line for (#n, head8) is a pass (gated: promoted.gate_times). They are on
    staging and wait for the owner bot's merge (tangentswarm #210), so main_pass rechecks them."""
    return {p['number'] for p in cols.get(board.READY, [])
            if (f"#{p['number']}", (p.get('head') or '')[:8]) in (gated or ())}
