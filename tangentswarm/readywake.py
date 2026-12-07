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

tangentswarm #220: a board with its own owner_bot key in config.toml (ImplishBot, tangentbot)
is woken here with the same plain HTTP call, as the helper knows only its own boards: one
POST of {"event": "ready", "repo", "pr", "head"} to the bot's URL file, with the key file as
a bearer key. Both files are read at call time and the key is never printed. It is sent once
per (board, repo, PR, head), as the helper does.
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
    from . import alerts, board
    b = board.by_number(board_number)
    if b is not None and b.owner_bot and repo in b.repos:
        return post_bot(alerts.owner_bot(repo), board_number, repo, pr, head, dry=dry)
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


def post_bot(bot, board_number, repo, pr, head, dry=False, post=None, st=None, now=None):
    """The Ready POST to a board's own owner bot (tangentswarm #220), once per (board, repo,
    PR, head): the once-key is marked only after a delivered POST. Never raises."""
    import time
    from . import alerts
    what = f"{repo}#{pr} at {head[:8]}"
    if dry:
        return f"would wake {bot['name']} for {what}"
    once = f"ready-wake:{board_number}:{repo}#{pr}@{head}"
    payload = {'event': 'ready', 'source': 'swarm', 'board': int(board_number), 'repo': repo, 'pr': int(pr),
               'head': head}
    try:
        st = st or alerts.state()
        with alerts.once_lock(once):
            if alerts.done_now(st, once):
                return f"Ready wake for {what}: already sent to {bot['name']}"
            payload['at'] = alerts.et_stamp(now if now is not None else time.time())
            if (post or (lambda x: alerts.bot_post(x, bot)))(payload) is False:
                return f"Ready wake for {what} failed: the POST to {bot['name']} failed (no URL, or every try failed)"
            st.mark(once)
    except Exception as e:
        return f"Ready wake for {what} failed: {type(e).__name__}"
    alerts.record('ready-wake', f"{repo}#{pr} entered Ready at {head[:8]}: {bot['name']} woken", pr=int(pr),
                  key=once, repo=repo)
    return f"Ready wake for {what}: sent to {bot['name']}"
