"""The merge side of Ready (tangentswarm #212, the staging-first flow of methodology PR #205).

Ready is the board owner bot's column (minbot on Project 4, MethBot on Project 6). The swarm
wakes the bot when a card enters Ready (readywake, #208). The bot reviews the PR on staging,
then calls this tool:

    swarm-ready-merge OWNER/REPO PR [--head SHA]           merge the staged head to main
    swarm-ready-merge OWNER/REPO PR --send-back "WHY"       send the PR back to In Progress

The merge, on a fresh read, in this order:
  1. The PR's card is in Ready on its board, and the PR is open. Else no change.
  2. The staged record: the head and the route (Ready or Human Review, board.after_staging)
     that the swarm recorded when the card left the Staging step (note_staged). No record:
     the PR was never on staging, so no change.
  3. The head changed since the Staging step (the PR head, or the --head the bot reviewed, is
     not the staged head): the card goes back to In Progress (see the send-back).
  4. A PR that went to Human Review after staging needs Michal's own move from Human Review
     to Ready at that head (note_approved, from the webhook). Nothing else counts as his
     approval, and board.move_card refuses that move for every tool (#210). The recorded
     route decides it, not a second label read, so the merge and the routing always agree.
  5. No `blocked` label (tangentswarm #245: a bot holds the merge), not a draft, base main (the
     board's base, tangentswarm #220), and GitHub says MERGEABLE (UNKNOWN is read again a few
     times). A tangentswarm PR that changes a board-flow file also changes a state-matrix test
     (statematrix.pr_problem, tangentswarm #243), on the same read.
  6. `gh pr merge --merge --match-head-commit <staged head>`, then a new read must show the PR
     MERGED at that head. It never waits on any other PR in Ready or Human Review.
  7. After the merge: the head branch is deleted (a branch of this repo only, never main). The
     merge event does the rest, as for every merge: swarm-webhook closes the issues, moves the
     cards to Done, runs the cascade (so the next PR may enter Staging) and the worker cleanup
     (mergecleanup: the worker's window closes and its worktree is retired). For a Project 6
     repo this tool also runs that cleanup itself (p6merge, once per PR and head).

The send-back (and step 3): one PR comment with the reason, then the card to In Progress (a
draft). swarm-webhook's sendback action relays that comment to the worker.

Every swarm move out of Staging calls note_staged: the Staging place's pass on Project 4
(stagingplace.Place.leave, tangentswarm #381; the old promoted fast path is gone); on a board without a staging site (Project 6), the MinBot pass that
routes the card is that step.
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys
import time
from pathlib import Path

from . import board, statematrix

MERGEABLE_TRIES = 3
MERGEABLE_WAIT = 3.0

FIELDS = ("number state isDraft baseRefName headRefOid headRefName headRepository{nameWithOwner} mergeable "
          "labels(first:50){nodes{name}} " + statematrix.FILES_FIELD)


# -- the records: the staged head and Michal's approval ------------------------------------

def store_path():
    """Read at call time (tests move HOME)."""
    return Path(os.environ.get('SWARM_READY_MERGE_STORE')
                or Path.home() / '.local' / 'state' / 'swarm-flow' / 'ready-merge.json')


def _load():
    try:
        d = json.loads(store_path().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=0, sort_keys=True))
    os.replace(tmp, path)


@contextlib.contextmanager
def _locked():
    """An interprocess lock of the whole load, update and save (Codex on PR #236: the webhook's
    approval and the promote's staged head must not overwrite each other)."""
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix('.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _note(kind, repo, n, head, now=None, **extra):
    """Never raises: a record must never stop a move."""
    if not head:
        return
    try:
        with _locked():
            d = _load()
            d.setdefault(kind, {})[f"{repo}#{int(n)}"] = dict(extra, head=head, at=time.time() if now is None else now)
            _save(d)
    except (OSError, ValueError, TypeError):
        pass


def _rec(kind, repo, n):
    return (_load().get(kind) or {}).get(f"{repo}#{int(n)}") or {}


def note_staged(repo, n, head, to, now=None):
    """The swarm moved PR n out of the Staging step at head, to column to (board.READY, or
    board.HUMAN_REVIEW for a human-review PR: board.after_staging decided it)."""
    _note('staged', repo, n, head, now, to=to)


def staged(repo, n):
    """{head, to, at} of the last move out of Staging, or {}."""
    return _rec('staged', repo, n)


def staged_head(repo, n):
    return staged(repo, n).get('head')


def note_approved(repo, n, head, now=None):
    """Michal moved PR n from Human Review to Ready at head (the webhook, never a swarm move)."""
    _note('approved', repo, n, head, now)


def approved_head(repo, n):
    return _rec('approved', repo, n).get('head')


# -- the run --------------------------------------------------------------------------------

class ReadyMerge:
    """One call of the board owner bot for one PR. Every side effect goes through gql, sh or
    the executor (webhook.Executor: card reads, moves and the worker relay), so tests use fakes."""

    def __init__(self, repo, n, head=None, send_back=None, gql=None, sh=None, ex=None, p6cleanup=None,
                 sleep=time.sleep, dry=False):
        self.repo, self.n, self.head, self.why_back = repo, int(n), head or None, send_back
        self._gql, self._sh, self._ex, self._p6cleanup = gql, sh, ex, p6cleanup
        self.sleep, self.dry = sleep, dry
        self.notes = []

    # -- tools ------------------------------------------------------------------------------
    def base(self):
        """The base branch of this repo's board (tangentswarm #220, Codex on PR #276: the MinBot
        gate takes the board's base, so this merge must take the same one; default main)."""
        b = board.for_repo(self.repo)
        return b.base_for(self.repo) if b else 'main'

    @property
    def ex(self):
        if self._ex is None:
            from . import webhook
            self._ex = webhook.Executor(dry=self.dry, sh=self._sh)
        self._ex.repo, self._ex.board_ = self.repo, self.b
        return self._ex

    def gql(self, q, /, **v):
        if self._gql is None:
            self._gql = self.ex.g['gql']
        return self._gql(q, **v)

    def sh(self, argv):
        if self._sh:
            return self._sh(argv)
        from . import tick
        return tick.sh(argv, check=True).stdout

    def note(self, line):
        self.notes.append(line)

    def result(self, state, why=''):
        from . import eventdb
        eventdb.log_event('ready-merge', source='readymerge', action=state, pr=self.n, repo=self.repo,
                          notes=self.notes + ([why] if why else []), detail={'head': self.head})
        return {'state': state, 'repo': self.repo, 'pr': self.n, 'why': why, 'notes': self.notes}

    def read(self):
        owner, name = self.repo.split('/')
        d = self.gql(f'query{{repository(owner:"{owner}",name:"{name}"){{p: pullRequest(number:{self.n}){{{FIELDS}}}}}}}')
        return ((d or {}).get('repository') or {}).get('p') or {}

    # -- the steps --------------------------------------------------------------------------
    def run(self):
        self.b = board.for_repo(self.repo)
        if self.b is None:
            return self.result('refused', f"{self.repo} is not on a swarm board")
        item, col = self.ex.card_direct(self.n)
        if col != board.READY:
            return self.result('refused', f"{self.repo}#{self.n} is in {col or 'no column'}, not in Ready: no change")
        pr = self.read()
        if pr.get('state') != 'OPEN':
            return self.result('refused', f"{self.repo}#{self.n} is {(pr.get('state') or 'not readable').lower()}: no change")
        now = pr.get('headRefOid') or ''
        if self.why_back:
            return self.send_back(item, self.why_back)
        if self.b.holds_merge(self.repo):  # tangentswarm #356: Michal merges this repo by hand
            return self.result('refused', f"{self.repo} has hold_merge: no tool merges its PRs; Michal merges "
                                          f"#{self.n} by hand: it stays in Ready")
        rec = staged(self.repo, self.n)
        staged_at = rec.get('head')
        if not staged_at:
            return self.result('refused', f"{self.repo}#{self.n} has no staged head: it was never on staging; "
                                          "it stays in Ready")
        if now != staged_at or (self.head and self.head != staged_at):
            seen = self.head if self.head and self.head != staged_at else now
            return self.send_back(item, f"the head changed after the Staging step (staged {staged_at[:8]}, "
                                        f"now {seen[:8]}): it goes back to In Progress, not to {self.base()}")
        # Rule 2: the route the swarm took decides it, not a second label read (the two reads
        # could disagree, Codex on PR #236). A PR sent to Human Review needs Michal's own move.
        if rec.get('to') != board.READY and approved_head(self.repo, self.n) != staged_at:
            return self.result('refused', f"{self.repo}#{self.n} went to Human Review after staging, and Michal did "
                                          f"not move it to Ready at {staged_at[:8]}: it stays in Ready")
        why = self.merge_problem(pr)
        if why:
            return self.result('refused', f"{self.repo}#{self.n} at {staged_at[:8]}: {why}: it stays in Ready")
        if self.dry:
            return self.result('dry', f"would merge {self.repo}#{self.n} at {staged_at[:8]} to {self.base()}")
        try:
            self.sh(['gh', 'pr', 'merge', str(self.n), '-R', self.repo, '--merge', '--match-head-commit', staged_at])
        except Exception as e:
            return self.result('refused', f"gh pr merge failed: {type(e).__name__}: {str(e)[:200]}")
        why = self.confirm_merged(staged_at)
        if why:
            return self.result('queued', why)
        self.note(f"merged {self.repo}#{self.n} at {staged_at[:8]} to {self.base()}")
        self.after_merge(pr, staged_at)
        return self.result('merged')

    def merge_problem(self, pr):
        """Why it may not merge now, or None. UNKNOWN mergeable is read again; each read
        is checked again in full, the state-matrix rule and the blocked label too
        (tangentswarm #243, #245)."""
        from . import blocked
        for i in range(MERGEABLE_TRIES):
            if blocked.is_blocked(x.get('name') for x in (pr.get('labels') or {}).get('nodes') or []):
                return (f"it has the {blocked.LABEL} label (a bot holds the merge; see its "
                        "\"Blocked by:\" comment)")  # tangentswarm #245, on each fresh read
            why = statematrix.pr_problem(pr, self.repo)
            if why:
                return why
            if pr.get('isDraft'):
                return 'it is a draft'
            if pr.get('baseRefName') != self.base():
                return f"it targets {pr.get('baseRefName')}, not {self.base()}"
            if pr.get('mergeable') == 'MERGEABLE':
                return None
            if pr.get('mergeable') != 'UNKNOWN' or i + 1 == MERGEABLE_TRIES:
                break
            self.sleep(MERGEABLE_WAIT)
            pr = self.read()
        return f"GitHub does not confirm that it merges cleanly (mergeable {pr.get('mergeable')})"

    def confirm_merged(self, head):
        state = '?'
        for i in range(MERGEABLE_TRIES):
            pr = self.read()
            if pr.get('state') == 'MERGED' and pr.get('headRefOid') == head:
                return None
            state = f"{(pr.get('state') or '?').lower()} at {(pr.get('headRefOid') or '?')[:8]}"
            if i + 1 < MERGEABLE_TRIES:
                self.sleep(MERGEABLE_WAIT)
        return (f"gh pr merge ran, but GitHub does not show {self.repo}#{self.n} merged at {head[:8]} "
                f"(it is {state}; a merge queue?): the merge event finishes it")

    def send_back(self, item, why):
        """The reason as one PR comment, then the card to In Progress (a draft). The comment
        goes first: swarm-webhook's sendback action (tangentswarm #210) relays the comments
        since the head and before the move to the worker, so this tool sends no relay itself."""
        if self.dry:
            return self.result('dry', f"would send {self.repo}#{self.n} back to In Progress: {why}")
        self.sh(['gh', 'pr', 'comment', str(self.n), '-R', self.repo, '--body', f"Sent back from Ready: {why}"])
        self.ex.move(self.n, item, board.IN_PROGRESS)
        return self.result('sent-back', why)

    def after_merge(self, pr, head):
        """Each step on its own: a failed step is a note, and the rest go on."""
        branch, own = pr.get('headRefName') or '', (pr.get('headRepository') or {}).get('nameWithOwner')
        if branch and own == self.repo and branch not in ('main', self.base()):  # never the base branch
            try:  # GitHub may have deleted it already (delete-branch-on-merge): that is fine
                self.sh(['gh', 'api', '-X', 'DELETE', f'repos/{self.repo}/git/refs/heads/{branch}'])
                self.note(f"deleted the branch {branch}")
            except Exception as e:
                self.note(f"branch {branch} not deleted ({type(e).__name__}: {str(e)[:120]}); "
                          "GitHub may have deleted it on merge")
        from . import p6merge
        if board.is_flow_repo(self.repo):  # tangentswarm #220: a board that runs the swarm flow
            try:
                res = (self._p6cleanup or p6merge.run)(self.repo, self.n, head, 'merged', gql=self.gql, sh=self.sh)
                self.note('Project 6 cleanup: ' + ('; '.join(res.get('notes') or []) or res.get('why') or 'done'))
            except Exception as e:
                self.note(f"Project 6 cleanup failed: {type(e).__name__}: {str(e)[:160]}; the merge event retries it")
        else:
            self.note('the merge event closes the issues, moves the cards to Done, runs the cascade and '
                      'cleans up the worker')


def run(repo, n, **kw):
    return ReadyMerge(repo, n, **kw).run()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-ready-merge', description=__doc__.split('\n')[0])
    ap.add_argument('repo', help='OWNER/NAME')
    ap.add_argument('pr', type=int)
    ap.add_argument('--head', help='the full head sha the bot reviewed on staging')
    ap.add_argument('--send-back', metavar='WHY', help='send the PR back to In Progress with this reason')
    ap.add_argument('--dry', action='store_true')
    a = ap.parse_args(argv)
    res = run(a.repo, a.pr, head=a.head, send_back=a.send_back, dry=a.dry)
    for line in res['notes']:
        print(line)
    print(f"{res['state']}: {res['why'] or res['repo'] + '#' + str(res['pr'])}")
    return 0 if res['state'] in ('merged', 'sent-back', 'dry') else 1


if __name__ == '__main__':
    sys.exit(main())
