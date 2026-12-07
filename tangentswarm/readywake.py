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


PENDING_MAX_AGE = 24 * 3600  # s a kept Ready wake is tried again before it is dropped and logged


def pending_dir():
    from . import alerts
    return Path(alerts.STATE).parent / 'ready-wake-pending'  # read at call time: tests move STATE


def _pending_path(board_number, repo, pr, head):
    import hashlib
    return pending_dir() / (hashlib.sha1(f"{board_number}:{repo}#{pr}@{head}".encode()).hexdigest()[:20] + '.json')


def _keep(board_number, repo, pr, head, now):
    """Write the failed wake to pending_dir (atomic), keeping its first time."""
    import json
    path = _pending_path(board_number, repo, pr, head)
    try:
        first = json.loads(path.read_text()).get('first', now)
    except (OSError, ValueError, AttributeError):
        first = now
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    tmp.write_text(json.dumps({'board': int(board_number), 'repo': repo, 'pr': int(pr), 'head': head, 'first': first}))
    tmp.replace(path)


def post_bot(bot, board_number, repo, pr, head, dry=False, post=None, st=None, now=None):
    """The Ready POST to a board's own owner bot (tangentswarm #220), once per (board, repo,
    PR, head): the once-key is marked only after a delivered POST. A POST that fails is kept in
    pending_dir until it is delivered (Codex on PR #276: nothing else calls wake again for a
    card that stays in Ready); the daemon sends it again with retry_pending. Never raises."""
    import time
    from . import alerts
    what = f"{repo}#{pr} at {head[:8]}"
    if dry:
        return f"would wake {bot['name']} for {what}"
    now = time.time() if now is None else now
    once = f"ready-wake:{board_number}:{repo}#{pr}@{head}"
    payload = {'event': 'ready', 'source': 'swarm', 'board': int(board_number), 'repo': repo, 'pr': int(pr),
               'head': head}
    try:
        st = st or alerts.state()
        with alerts.once_lock(once):
            if alerts.done_now(st, once):
                _pending_path(board_number, repo, pr, head).unlink(missing_ok=True)
                return f"Ready wake for {what}: already sent to {bot['name']}"
            payload['at'] = alerts.et_stamp(now)
            ok = (post or (lambda x: alerts.bot_post(x, bot)))(payload) is not False
            if not ok:
                _keep(board_number, repo, pr, head, now)
                return (f"Ready wake for {what} failed: the POST to {bot['name']} failed (no URL, or every try "
                        "failed); kept, and tried again")
            st.mark(once)
            _pending_path(board_number, repo, pr, head).unlink(missing_ok=True)
    except Exception as e:
        try:
            _keep(board_number, repo, pr, head, now)
        except Exception:
            pass
        return f"Ready wake for {what} failed: {type(e).__name__}; kept, and tried again"
    alerts.record('ready-wake', f"{repo}#{pr} entered Ready at {head[:8]}: {bot['name']} woken", pr=int(pr),
                  key=once, repo=repo)
    return f"Ready wake for {what}: sent to {bot['name']}"


def retry_pending(post=None, now=None):
    """Send each kept Ready wake again (swarm-promoted, every p6launch.RETRY_EVERY s). A wake
    that is delivered, whose board no longer has its own owner bot for the repo, or that is
    older than PENDING_MAX_AGE (one logged row) leaves the dir. Returns (sent, left)."""
    import json
    import time
    from . import alerts, board
    now = time.time() if now is None else now
    d = pending_dir()
    sent = left = 0
    for path in sorted(d.glob('*.json')) if d.is_dir() else []:
        try:
            x = json.loads(path.read_text())
            n, repo, pr, head = int(x['board']), x['repo'], int(x['pr']), x['head']
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        b = board.by_number(n)
        if b is None or not b.owner_bot or repo not in b.repos:
            path.unlink(missing_ok=True)
            continue
        if now - float(x.get('first') or now) > PENDING_MAX_AGE:
            path.unlink(missing_ok=True)
            alerts.record('ready-wake-dropped', f"{repo}#{pr} Ready wake at {head[:8]} not delivered in "
                                                f"{PENDING_MAX_AGE // 3600} h: dropped", pr=pr, repo=repo)
            continue
        note = post_bot(alerts.owner_bot(repo), n, repo, pr, head, post=post, now=now)
        if path.exists():
            left += 1
        elif 'sent to' in note:
            sent += 1
    return sent, left
