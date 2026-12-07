"""The Ready wake (tangentswarm #208, the staging-first flow of methodology PR #205).

When a card enters Ready, for any reason, the swarm wakes the board's owner bot with one plain
HTTP call (no AI step): `ready-notify <board> <repo> <pr> <head>`. The helper reads the
bot's URL and key at call time, never prints the key, logs each call to
~/.local/state/swarm-flow/ready-notify.log, and sends once per (board, repo, PR, head), so a
second call for the same head (the webhook and the cascade backup) is a logged skip.

Two callers:
  - webhook.project_move: a projects_v2_item Status change to Ready, by Michal's hand
    (Human Review -> Ready) or by the swarm. This is the main trigger.
  - boardflow.minbot_repo and Advance.apply_pass: the swarm's own move to Ready (a backup).

The 30-minute re-wake of a card that stays in Ready is the helper's sweep
(`ready-notify --sweep`, from cron), not this module. A move into Human Review wakes nobody.
"""
import os
import subprocess
from pathlib import Path

TIMEOUT = 30


def helper():
    """The helper's path, read at call time (READY_NOTIFY overrides ~/bin/ready-notify)."""
    return Path(os.environ.get('READY_NOTIFY') or Path.home() / 'bin' / 'ready-notify')


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT)


run = _run  # tests replace this: never a real helper call in a test


def wake(board_number, repo, pr, head, dry=False):
    """Call the helper for PR pr of repo at head on board board_number. Returns a short note.
    It never raises: a failed wake must never stop a move or a webhook delivery."""
    what = f"{repo}#{pr} at {(head or '')[:8]}"
    if not head:
        return f"no Ready wake for {what}: no head"
    path = helper()
    argv = [str(path), str(board_number), repo, str(pr), head]
    if dry:
        return f"would wake the board {board_number} owner bot for {what}"
    if not path.exists():
        return f"no Ready wake for {what}: {path} is missing"
    try:
        r = run(argv)
    except Exception as e:
        return f"Ready wake for {what} failed: {type(e).__name__}"
    out = ' '.join(((r.stdout or '') + ' ' + (r.stderr or '')).split())[:200]
    if r.returncode != 0:
        return f"Ready wake for {what} failed: exit {r.returncode} {out}".rstrip()
    return f"Ready wake for {what}: {out or 'sent'}"
