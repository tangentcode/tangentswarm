"""Card moves with a retry on GitHub rate limits (tangentswarm #299).

On 2026-12-07 Michal put a stopgap script, ~/bin/p6-card-move, on tcode: it ran
`minbot --apply project status` and tried a rate-limited move again with a backoff. That
rule now lives here, and every swarm card move goes through it:

  retry      run one move. A rate-limit error (primary, secondary or abuse limit, from a user
             token or an App installation) is tried again after 30 s, then 60, 120 and 240 s
             (the cap), until max_wait seconds have gone. Any other error is raised at once.
             Still limited at the end: Limited, with the raw error, the account that hit the
             limit and the reset time when the error names them. Before each retry the card's
             column is read again: a card that moved during the wait is not moved (Changed).
  board      board.move_card (p6merge, the hooks, the sweeps, the webhook, swarm-api) calls
             retry with DAEMON_WAIT: a daemon waits a short time only. The webhook holds a
             delivery that is still limited and runs it again after the reset (#308).
  minbot     move_minbot: `minbot --apply project status`. minbot exits 75 on a rate limit
             (#298) and names the account and the reset time.
  CLI        bin/swarm-card-move <repo> <n> <Status> [--project N] [--max-wait S]: the
             MethBot merge hook calls it. It waits up to MAX_WAIT (15 min). Each try is one
             line in LOG. Exit 0 moved (or in the column already), 1 not a rate limit, 2 still
             rate-limited at the end, 3 the card changed during the wait (not moved).
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from . import ghretry, gqlmeter

FIRST = 30       # s before the first retry
CAP = 240        # s, the longest wait between tries
MAX_WAIT = int(os.environ.get('SWARM_CARD_MOVE_MAX_WAIT', '900'))     # the CLI's budget
DAEMON_WAIT = int(os.environ.get('SWARM_CARD_MOVE_DAEMON_WAIT', '30'))  # board.move_card's budget
EX_TEMPFAIL = 75  # minbot's exit code for a rate limit (tangentswarm #298)
LOG = Path(os.environ.get('SWARM_CARD_MOVE_LOG',
                          str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'card-move.log')))

# GitHub's texts: "API rate limit exceeded for user ID 1", "... for installation ID 2",
# "You have exceeded a secondary rate limit", "You have triggered an abuse detection
# mechanism", GraphQL "RATE_LIMITED", and minbot's "rate limit: <account> hit ...".
LIMIT_RE = re.compile(r'rate[ _-]?limit|abuse detection|abuse rate', re.I)
ACCOUNT_RE = re.compile(r'rate limit: (\S+) hit|for ((?:user|installation) ID \d+)', re.I)
RESET_RE = re.compile(r'(?:it )?resets at ([^;\n]+)', re.I)


class Limited(gqlmeter.RateLimited):
    """Still rate-limited when the wait budget ran out. raw: the last raw error. A
    gqlmeter.RateLimited, so the webhook holds the delivery and replays it (#308)."""

    def __init__(self, raw, waited, tries, reset=None, why=None):
        self.raw, self.waited, self.tries, self.why = raw, waited, tries, why
        super().__init__(f"still rate-limited after {waited}s and {tries} tries"
                         + (f" ({why})" if why else '') + f": {raw}", reset)


class Changed(ghretry.Stale):
    """The card left its start column during a rate-limit wait: the retry did not move it.
    A ghretry.Stale, like the #284 handoff movers' recheck (Codex on PR #329)."""

    def __init__(self, now, start, target):
        self.now, self.start, self.target = now, start, target
        # no GitHub error text: a Changed is never read as a rate limit (is_limit, gqlmeter)
        super().__init__(f"not moved to {target}: the card changed from {start} to {now} "
                         "during the wait (Codex on PR #301)")


class MoveFailed(RuntimeError):
    """A move that failed with an exit code. rc and raw (the full output) are kept."""

    def __init__(self, rc, raw):
        self.rc, self.raw = rc, raw
        super().__init__(f"rc={rc}: {raw}")


def is_limit(e):
    """True when error e (or its text) is a GitHub rate limit. A Stale (Changed) never is."""
    if isinstance(e, ghretry.Stale):
        return False
    if isinstance(e, MoveFailed) and e.rc == EX_TEMPFAIL:
        return True
    if isinstance(e, gqlmeter.RateLimited):
        return True
    return bool(LIMIT_RE.search(str(e) if isinstance(e, BaseException) else (e or '')))


def raw_text(e):
    return getattr(e, 'raw', None) or str(e)


def account(text):
    """The account that hit the limit, when the error names it, else None."""
    m = ACCOUNT_RE.search(text or '')
    return (m.group(1) or m.group(2)) if m else None


def reset_text(text, reset=None):
    """The reset time: minbot's "resets at ..." text, else the epoch reset, else None."""
    m = RESET_RE.search(text or '')
    if m:
        return m.group(1).strip()
    if reset:
        return gqlmeter.when(reset)
    return None


def delays(first=FIRST, cap=CAP):
    d = first
    while True:
        yield d
        d = min(d * 2, cap)


UNSET = object()


def retry(fn, max_wait=MAX_WAIT, sleep=None, note=None, read=None, target=None, start=UNSET):
    """fn() with a backoff on rate-limit errors, up to max_wait seconds of waits. Other errors
    are raised at once. Still limited at the end: Limited. note(try, error or None) is called
    after each try (for the log).

    Codex on PR #301: a card can change during the wait (Michal moves it by hand). With read
    (a function that gives the card's column now), each retry reads the column again first:
      - the card is in target already: no move, returns None;
      - the card is not in the start column: Changed, no move (a person or another pass
        moved it; the retry must not undo that);
      - a rate-limited read: wait again, no move.
    start is the column the caller saw (board.move_card's frm). Not given: the column read
    just after the first rate limit. If that read fails, there is no retry: Limited at once."""
    sleep = sleep or time.sleep
    waited, tries, base, last, gen = 0, 0, start, None, delays()
    while True:
        if last is not None:
            if waited >= max_wait:
                raise Limited(raw_text(last), waited, tries, getattr(last, 'reset', None)) from last
            d = min(next(gen), max_wait - waited)
            sleep(d)
            waited += d
            if read is not None:
                try:
                    cur = read()
                except Exception as e:
                    if not is_limit(e):
                        raise
                    last = e
                    continue
                if cur == target:
                    return None
                if cur != base:
                    raise Changed(cur, base, target)
        tries += 1
        try:
            out = fn()
        except Exception as e:
            if note:
                note(tries, e)
            if not is_limit(e):
                raise
            if read is not None and base is UNSET:
                try:
                    base = read()
                except Exception as r:
                    raise Limited(raw_text(e), waited, tries, getattr(e, 'reset', None),
                                  why=f"no retry: the card's column could not be read ({str(r)[:200]})") from e
                if base == target:
                    return None
            last = e
            continue
        if note:
            note(tries, None)
        return out


def minbot_argv(repo, n, status, project=6):
    return ['minbot', '--apply', 'project', 'status', '--project', str(project), '--repo', repo, str(n), status]


def run_minbot(argv):
    """Run minbot from a neutral directory (it runs as the minbot user, who cannot read every
    cwd). Returns its stdout; raises MoveFailed with the whole output on a non-zero exit."""
    r = subprocess.run(argv, capture_output=True, text=True, timeout=300, cwd=tempfile.gettempdir())
    try:
        from . import eventdb
        eventdb.log_command(argv, r.returncode, '', r.stderr or r.stdout)
    except Exception:
        pass
    out = ((r.stdout or '') + (r.stderr or '')).strip()
    if r.returncode:
        raise MoveFailed(r.returncode, out)
    return out


def log_line(repo, n, status, tries, e, log=None, now=None):
    """One line per try in LOG. Never raises: the log must not break a move."""
    try:
        now = time.time() if now is None else now
        utc = datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        what = 'ok' if e is None else ('rate-limited' if is_limit(e) else 'failed')
        raw = '' if e is None else raw_text(e).replace('\n', ' ')[:500]
        path = log or LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a') as f:
            f.write('\t'.join([utc, f"{repo}#{n}", status, f"try {tries}", what, raw]) + '\n')
    except Exception:
        pass


CARD_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){'
          'issueOrPullRequest(number:$n){...on PullRequest{projectItems(first:20){nodes{project{number} '
          'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name}}}}} '
          '...on Issue{projectItems(first:20){nodes{project{number} '
          'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name}}}}}}}}')


def read_argv(repo, n):
    owner, name = repo.split('/', 1)
    return ['minbot', 'api', 'graphql', '-f', f'query={CARD_Q}', '-f', f'owner={owner}', '-f', f'name={name}',
            '-F', f'n={n}']


def card_status(out, project):
    """The Status name of the card on Project `project` in a CARD_Q answer, or None."""
    import json
    d = json.loads(out or '{}')
    node = (((d.get('data') or d).get('repository') or {}).get('issueOrPullRequest') or {})
    for it in (node.get('projectItems') or {}).get('nodes') or []:
        if ((it.get('project') or {}).get('number')) == project:
            return (it.get('fieldValueByName') or {}).get('name')
    return None


def move_minbot(repo, n, status, project=6, max_wait=MAX_WAIT, sleep=None, run=run_minbot, log=None):
    """Move repo#n to status on Project `project` with minbot, through retry. Each retry reads
    the card's Status again first (minbot api, read-only)."""
    argv = minbot_argv(repo, n, status, project)
    return retry(lambda: run(argv), max_wait, sleep,
                 note=lambda t, e: log_line(repo, n, status, t, e, log),
                 read=lambda: card_status(run(read_argv(repo, n)), project), target=status)


def explain(e):
    """The lines to print for a final failure: the raw error, then the account and reset."""
    raw = raw_text(e)
    if isinstance(e, Limited):
        why = f" ({e.why})" if e.why else ''
        lines = [f"swarm-card-move: still rate-limited after {e.waited}s ({e.tries} tries){why}. Raw error:", raw]
        who, at = account(raw), reset_text(raw, e.reset)
        lines.append(f"account: {who or 'unknown'}; reset: {at or 'unknown'}")
        return lines
    if isinstance(e, Changed):
        return [f"swarm-card-move: {e}"]
    return ["swarm-card-move: failed (not a rate limit). Raw error:", raw]


def main(argv=None, move=move_minbot, err=None):
    err = err or sys.stderr
    ap = argparse.ArgumentParser(prog='swarm-card-move', description=__doc__.split('\n', 1)[0])
    ap.add_argument('repo', help='OWNER/NAME of the issue or PR')
    ap.add_argument('number', type=int)
    ap.add_argument('status', help='the column, for example "Done"')
    ap.add_argument('--project', type=int, default=6)
    ap.add_argument('--max-wait', type=int, default=MAX_WAIT, help='seconds to wait on rate limits (default %(default)s)')
    a = ap.parse_args(argv)
    try:
        out = move(a.repo, a.number, a.status, a.project, a.max_wait)
    except Exception as e:
        for line in explain(e):
            print(line, file=err)
        return 2 if isinstance(e, Limited) else 3 if isinstance(e, Changed) else 1
    if out is None:
        print(f"{a.repo}#{a.number} is in {a.status} already: not moved again")
    elif out:
        print(out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
