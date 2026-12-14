"""After a PR merges (or closes), end its idle worker and remove its worktree (tangentswarm #118).

Rule (methodology): after a PR merges, clean up its worker: close the tmux window, remove the
worktree if it is clean, and delete the local branch. Every repo and board (platform,
methodology, tangentswarm) uses this module:

  - the merge event: swarm-webhook 'cleanup' (platform and any other non-Project 6 repo) and
    p6merge.after_merge (Project 6);
  - the sweep: swarm-promoted runs sweep() every SWEEP_EVERY s in its own thread. It retries
    every pending cleanup, and it finds the worktrees whose PR merged or closed (leftovers
    from before this module, or from an event that was lost).

One cleanup (Cleanup.run) of PR n of repo, on its head branch, in this order:
  1. The never-remove list (KEEP) and a fork's head are left alone. So is a tree of a
     swarm-flow board that the swarm did not make (tangentswarm #538: no swarm marker, read by
     board.worktree_repo; a tree made by hand is never removed). An open PR on the branch
     (read now, on every attempt: a reopened PR, or a new PR on a reused branch) owns the tree:
     nothing is touched and the pending cleanup is dropped.
  2. The local branch must have no commit that the PR head does not have; else the
     worktree and the branch stay and that is reported once.
  3. A Claude in the worktree that is not idle is busy: nothing is killed. The cleanup stays
     pending and the next pass (or the next event of the PR) tries again.
  4. A worktree with uncommitted or untracked changes, or with uncommitted or unpushed work
     in a submodule, stays (and its worker too), and that
     is reported once. Later passes look again; a tree made clean is then removed.
  5. Each idle Claude in the worktree is ended with /exit (agent_report.exit_idle: the
     swarm's own tmux send, the same as the swarm MCP tell). A refusal is busy: retry.
  6. The PR's tmux windows (<code>-<n> or <code>-<n>-*) and every window with a pane in the
     worktree are closed, but only when each of their panes runs a shell (a test run or
     another program is busy: retry). Then the processes in the tree get EXIT_WAIT s to end.
  7. `git worktree remove` (worktrees.remove_worktree: it refuses a tree still in use, which
     is busy; a clean tree with submodules needs --force and gets it, tangentswarm #581) and `git branch -D` of the local branch. A slots parked/rework record of the PR
     in that worktree, and its parked record (parking, tangentswarm #219), are dropped, so
     nothing resumes a removed tree.

Pending cleanups and the once-flags of the reports are in STORE (JSON, under a lock).
A busy cleanup is reported once after BUSY_REPORT s, so a stuck worker is never silent. A
report is marked sent only once it is delivered; a failed one is sent again on the next pass.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

HOME = Path.home()
STORE = Path(os.environ.get('SWARM_MERGE_CLEANUP_STORE',
                            str(HOME / '.local' / 'state' / 'swarm-flow' / 'merge-cleanup.json')))
SWEEP_EVERY = int(os.environ.get('SWARM_CLEANUP_EVERY', '900'))   # s between two full sweeps
RETRY_EVERY = int(os.environ.get('SWARM_CLEANUP_RETRY', '60'))    # s between two retries of the pending ones
BUSY_REPORT = int(os.environ.get('SWARM_CLEANUP_BUSY_REPORT', str(6 * 3600)))  # s busy before one report
EXIT_WAIT = 20  # s for the processes of the closed windows to end
# Michal 2026-12-01 (#118): never removed by any cleanup. flow-live is the live checkout of the
# swarm services; ~/bin/swarm-tick still points at swarm-tick; agent-dashboard has work and no PR.
KEEP = tuple(x for x in os.environ.get(
    'SWARM_CLEANUP_KEEP', 'tangentswarm.flow-live:tangentswarm.swarm-tick:tangentswarm.agent-dashboard').split(':') if x)
SKIP_PREFIXES = ('leannyc', 'lean-nyc')  # proofbot's trees
SHELLS = ('bash', 'zsh', 'sh', 'dash', 'fish')
SHA_RE = re.compile(r'^[0-9a-f]{40}$')

DONE, BUSY, DIRTY, KEPT, OPEN = 'done', 'busy', 'dirty', 'kept', 'open'  # done and open leave the store


def say(line):
    print(time.strftime('%H:%M:%S ') + line, flush=True)


# -- the store ------------------------------------------------------------------------------------

def key(repo, n):
    return f"{repo}#{int(n)}"


def load(path=None):
    try:
        d = json.loads(Path(path or STORE).read_text())
    except (OSError, ValueError):
        d = {}
    return d if isinstance(d, dict) else {}


@contextlib.contextmanager
def update(path=None):
    """The store for one read-modify-write, under an interprocess lock."""
    path = Path(path or STORE)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = load(path)
            yield d
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
            os.replace(tmp, path)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


# -- the default tools (each one is injectable) ------------------------------------------------

def _tmux(args):
    import subprocess
    r = subprocess.run(['tmux', *args], capture_output=True, text=True, timeout=30)
    if r.returncode:
        if 'no server running' in (r.stderr or '') or 'error connecting' in (r.stderr or ''):
            return ''
        raise RuntimeError(f"tmux {args[0]}: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout


def _claudes(path):
    """The live Claudes whose session cwd is the worktree or under it."""
    from . import slots, worktrees
    return slots.running(where=lambda cwd: bool(cwd) and worktrees._inside(os.path.realpath(cwd), path))


def _exit(c, out):
    from . import agent_report
    return agent_report.exit_idle(c, out)


def _open_prs(repo, branch):
    """The numbers of the open PRs of repo whose head is branch (in repo, not a fork)."""
    import subprocess
    r = subprocess.run(['gh', 'pr', 'list', '-R', repo, '--head', branch, '--state', 'open', '--json',
                        'number,isCrossRepository'], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RuntimeError(f"gh pr list {repo} --head {branch}: {(r.stderr or '').strip()[:200]}")
    return [p['number'] for p in json.loads(r.stdout or '[]') if not p.get('isCrossRepository')]


def delivered(result):
    """True when a report reached its target, or the target already had it: True, None (a
    caller that delivers it itself), False from alerts.alert (the key was sent before) or
    'already sent'. Any other string is the failure of alerts.tell_methbot."""
    return not isinstance(result, str) or result == 'already sent'


def _report(repo, n, head, text, why):
    """One report: an exception to the board's owner bot (MethBot for Project 6, tangentswarm
    #220), else a swarmbot alert. Each is once per key."""
    from . import alerts, eventdb
    eventdb.log_event('merge-cleanup', source='mergecleanup', action=why, pr=int(n), repo=repo, notes=[text])
    if alerts.owner_bot(repo):
        return alerts.tell_owner_bot('exception', repo, int(n), head=head or None, reason=text, key=f'cleanup-{why}')
    return alerts.alert(text, key=f"merge-cleanup:{why}:{repo}#{n}@{head or ''}", pr=int(n))


def _drop_slots(n, path):
    """Drop the platform slots parked/rework record of PR n in this worktree (swarm-revive), and
    the parked record of the worktree (tangentswarm #219: no resume of a removed tree)."""
    from . import parking, slots
    with slots.update() as st:
        for k in ('parked', 'rework'):
            if (st[k].get(str(n)) or {}).get('worktree') == path:
                st[k].pop(str(n), None)
    parking.drop(str(path), note=f'worktree removed after PR #{n}')


class Cleanup:
    """One cleanup of PR n of repo (owner/name) on its head branch, at the PR head sha."""

    def __init__(self, repo, n, branch, head, merged=True, top=None, store=None, claudes=None, exit=None,
                 tmux=None, procs=None, remove=None, report=None, drop=None, sleep=time.sleep,
                 now=time.time, out=None, open_prs=None):
        self.repo, self.n, self.branch, self.head, self.merged = repo, int(n), branch or '', head or '', merged
        self.name = repo.split('/')[-1]
        self.top, self.store = top, store
        self._claudes, self._exit, self._tmux = claudes or _claudes, exit or _exit, tmux or _tmux
        self._procs, self._remove, self._report = procs, remove, report or _report
        self._drop, self._open_prs = drop or _drop_slots, open_prs or _open_prs
        self.sleep, self.now, self.out = sleep, now, out
        self.notes = []

    def note(self, line):
        self.notes.append(line)
        if self.out:
            self.out(line)

    def git(self, args, cwd, check=False):
        from . import worktrees
        return worktrees.git(args, cwd, check=check)

    # -- the run ------------------------------------------------------------------------------
    def run(self):
        """{'state', 'notes', 'path'}: done (nothing is left), busy (retry), dirty or kept (stays,
        reported once). The store keeps every cleanup that is not done."""
        k = key(self.repo, self.n)
        try:
            state, path = self.attempt()
        except Exception as e:  # an unknown failure: retried like busy, and reported once
            state, path = BUSY, None
            self.note(f"cleanup failed: {type(e).__name__}: {str(e)[:200]}")
        with update(self.store) as st:
            rec = st.get(k) or dict(repo=self.repo, pr=self.n, branch=self.branch, head=self.head,
                                    merged=self.merged, since=self.now(), reported=[])
            rec.update(branch=self.branch, head=self.head, merged=self.merged, last=self.now(),
                       state=state, notes=self.notes[-6:], tries=int(rec.get('tries') or 0) + 1)
            report = None
            if state in (DONE, OPEN):
                st.pop(k, None)
            else:
                why = state
                if state == BUSY and self.now() - float(rec.get('since') or self.now()) < BUSY_REPORT:
                    why = None
                if why and why not in rec['reported']:
                    report = why  # marked only once it is delivered (Codex on PR #166)
                st[k] = rec
        if report:
            text = (f"{k} {'merged' if self.merged else 'closed'}: its worktree"
                    f"{' ' + path if path else ''} was not cleaned up ({report}): " + '; '.join(self.notes[-4:]))
            try:
                sent = self._report(self.repo, self.n, self.head, text, report)
            except Exception as e:
                sent = f"{type(e).__name__}: {str(e)[:160]}"
            if delivered(sent):
                with update(self.store) as st:
                    if k in st and report not in st[k].setdefault('reported', []):
                        st[k]['reported'].append(report)
                self.note(f"reported once: {report}")
            else:
                self.note(f"report not delivered ({sent}): the next pass reports it again")
        return {'state': state, 'notes': self.notes, 'path': path, 'pr': self.n, 'repo': self.repo}

    def attempt(self):
        from . import worktrees
        if not self.branch:
            self.note('no local head branch (a fork, or unknown): nothing local to clean up')
            return DONE, None
        repo_path = worktrees.plain_repo(self.name, self.top)
        entry = next((e for e in worktrees.worktree_entries(repo_path)
                      if e['branch'] == self.branch and not e['main']), None)
        path = entry['path'] if entry else None
        if path and (os.path.basename(path) in KEEP or os.path.basename(path).startswith(SKIP_PREFIXES)):
            self.note(f"{path} is on the never-remove list: left")
            return DONE, path
        if path and not self.swarm_tree(path):
            self.note(f"{path} has no swarm marker (a tree made by hand): tree and branch left")
            return DONE, path
        # Codex on PR #166: checked now, on every attempt (the merge event, a pending retry, the
        # sweep): a PR reopened after it closed, or a new PR on the same branch, owns the tree again
        try:
            still = [int(x) for x in self._open_prs(self.repo, self.branch)]
        except Exception as e:  # fail closed: nothing is touched without that answer
            self.note(f"the open PRs of {self.branch} could not be read ({type(e).__name__}: {str(e)[:120]}): retry later")
            return BUSY, path
        if still:
            self.note(f"open PR {', '.join('#' + str(x) for x in still)} uses {self.branch}: "
                      "worktree, worker and branch left; the cleanup is dropped")
            return OPEN, path
        why = self.tip_problem(repo_path)
        if why:
            self.note(f"worktree and branch {self.branch} left: {why}")
            return KEPT, path
        if path:
            claudes = self._claudes(path)
            busy = [c for c in claudes if (c.get('status') or 'idle') != 'idle']
            if busy:
                self.note(f"a Claude is busy in {path} (pid {busy[0].get('pid')}): retry later")
                return BUSY, path
            dirty = worktrees._dirty_lines(path)
            if dirty:
                self.note(f"{path} has uncommitted or untracked changes ({len(dirty)}: "
                          f"{', '.join(x[3:] for x in dirty[:5])}): worktree and worker left")
                return DIRTY, path
            # tangentswarm #581: before the worker is ended, like the check above. The tree's
            # own status can hide it, and the forced remove would delete it
            sub = worktrees.submodule_work(path)
            if sub:
                self.note(f"{path} has uncommitted or unpushed work in its submodules ({len(sub)}: "
                          f"{'; '.join(sub[:5])}): worktree and worker left")
                return DIRTY, path
            for c in claudes:
                why = self._exit(c, self.note)
                if why:
                    self.note(f"the Claude in {path} was not ended: {why}: retry later")
                    return BUSY, path
                self.note(f"ended the idle Claude in {path} with /exit")
        if not self.close_windows(path):
            return BUSY, path
        if path:
            procs = self._procs or worktrees.processes_in
            end = self.now() + EXIT_WAIT
            while procs(path) and self.now() < end:
                self.sleep(1)
            try:
                (self._remove or worktrees.remove_worktree)(self.name, self.branch, delete_branch=False, top=self.top)
            except worktrees.WorktreeError as e:
                if 'no worktree of' not in str(e):
                    self.note(f"worktree {path} left: {str(e)[:300]}")
                    return (DIRTY if 'uncommitted' in str(e) else BUSY), path
            else:
                self.note(f"removed worktree {path}")
            try:
                self._drop(self.n, path)
            except Exception as e:
                self.note(f"slots record not dropped: {type(e).__name__}: {str(e)[:120]}")
        self.delete_branch(repo_path)
        return DONE, path

    def swarm_tree(self, path):
        """False for a tree of a swarm-flow repo that the swarm did not make (tangentswarm #538:
        board.worktree_repo reads its marker): it is never removed. Read on every attempt. The
        trees of the other boards (platform, a manager board) keep the rules above."""
        from . import board
        if not board.is_flow_repo(self.repo):
            return True
        return board.worktree_repo(os.path.basename(path), path) == self.repo

    def tip_problem(self, repo_path):
        """Why the local branch must stay, or None: its tip has commits the PR head does not have.
        A missing local branch is no problem."""
        r = self.git(['rev-parse', '--verify', '--quiet', f'refs/heads/{self.branch}'], repo_path)
        tip = (r.stdout or '').strip()
        if r.returncode or not tip or tip == self.head:
            return None
        if not SHA_RE.match(self.head):
            return f"its tip {tip[:8]} cannot be checked against an unknown PR head"
        if self.git(['cat-file', '-e', f'{self.head}^{{commit}}'], repo_path).returncode:
            self.git(['fetch', '--quiet', 'origin', self.head], repo_path)  # a head this clone never saw
        if self.git(['merge-base', '--is-ancestor', tip, self.head], repo_path).returncode == 0:
            return None
        return f"its tip {tip[:8]} has commits that are not in the PR head {self.head[:8]}"

    def delete_branch(self, repo_path):
        from . import worktrees
        if self.git(['rev-parse', '--verify', '--quiet', f'refs/heads/{self.branch}'], repo_path).returncode:
            return self.note(f"no local branch {self.branch}")
        with worktrees.repo_lock(repo_path):
            r = self.git(['branch', '-D', self.branch], repo_path)
        if r.returncode:
            raise RuntimeError(f"git branch -D {self.branch}: {(r.stderr or '').strip()[:200]}")
        self.note(f"deleted local branch {self.branch}")

    def close_windows(self, path):
        """Close the PR's windows and every window with a pane in the worktree. False (busy)
        when one of their panes runs a program other than a shell."""
        from . import board
        code = board.window_code(self.repo)  # tangentswarm #220: the board's window_code
        rows = [line.split('\t') for line in (self._tmux(
            ['list-panes', '-a', '-F', '#{window_id}\t#{window_name}\t#{pane_current_path}\t#{pane_current_command}'])
            or '').splitlines()]
        rows = [r for r in rows if len(r) == 4]
        from . import worktrees

        def ours(wid, name, cwd):
            if code and (name == f"{code}-{self.n}" or name.startswith(f"{code}-{self.n}-")):
                return True
            return bool(path and cwd) and worktrees._inside(os.path.realpath(cwd), path)
        wins = {wid: name for wid, name, cwd, _ in rows if ours(wid, name, cwd)}
        if not wins:
            return True
        running = [(name, cmd) for wid, name, _, cmd in rows if wid in wins and cmd not in SHELLS]
        if running:
            self.note(f"window {running[0][0]} still runs {running[0][1]}: not closed, retry later")
            return False
        for wid, name in sorted(wins.items()):
            self._tmux(['kill-window', '-t', wid])
            self.note(f"closed window {name}")
        return True


# -- the entry points -----------------------------------------------------------------------------

def after_merge(repo, n, branch, head, merged=True, **kw):
    """The cleanup of one PR now (the merge event). Never raises."""
    try:
        return Cleanup(repo, n, branch, head, merged=merged, **kw).run()
    except Exception as e:
        return {'state': BUSY, 'notes': [f"cleanup failed: {type(e).__name__}: {str(e)[:200]}"], 'pr': int(n),
                'repo': repo, 'path': None}


def retry(repo, n, **kw):
    """Run the pending cleanup of PR n again, if there is one. None when none is pending."""
    rec = load(kw.get('store')).get(key(repo, n))
    if not rec:
        return None
    return after_merge(repo, n, rec.get('branch'), rec.get('head'), merged=rec.get('merged', True), **kw)


def _gh_prs(repo):
    """{branch: [pr]} of every PR of repo whose head is in repo (gh, one call)."""
    import subprocess
    r = subprocess.run(['gh', 'pr', 'list', '-R', repo, '--state', 'all', '--limit', '3000', '--json',
                        'number,state,headRefName,headRefOid,isCrossRepository'],
                       capture_output=True, text=True, timeout=180)
    if r.returncode:
        raise RuntimeError(f"gh pr list {repo}: {(r.stderr or '').strip()[:200]}")
    out = {}
    for p in json.loads(r.stdout or '[]'):
        if not p.get('isCrossRepository'):
            out.setdefault(p.get('headRefName') or '', []).append(p)
    return out


def sweep_repos():
    from . import board
    # tangentswarm #220: every board's repos, whatever their owner (tangentstorm/b4, tangentproofs/turyn)
    return tuple(dict.fromkeys(r for b in board.BOARDS for r in b.repos))


def sweep(repos=None, top=None, prs=None, out=say, full=True, **kw):
    """One pass: retry every pending cleanup, then (full) clean up each worktree whose PR merged
    or closed and that no open PR uses. Returns [result]."""
    from . import worktrees
    results, store = [], kw.get('store')
    for k, rec in sorted(load(store).items()):
        r = after_merge(rec['repo'], rec['pr'], rec.get('branch'), rec.get('head'), merged=rec.get('merged', True),
                        top=top, **kw)
        results.append(r)
    tried = {(r['repo'], r['pr']) for r in results}
    for repo in (repos or sweep_repos()) if full else ():
        if not os.path.isdir(os.path.join(worktrees.top_dir(top), repo.split('/')[-1])):
            continue  # a board repo with no checkout on this host
        try:
            repo_path = worktrees.plain_repo(repo.split('/')[-1], top)
            entries = [e for e in worktrees.worktree_entries(repo_path) if not e['main'] and e['branch']]
        except Exception as e:
            out(f"sweep {repo}: {type(e).__name__}: {str(e)[:160]}")
            continue
        if not entries:
            continue
        try:
            by_branch = (prs or _gh_prs)(repo)
        except Exception as e:
            out(f"sweep {repo}: no PR list: {type(e).__name__}: {str(e)[:160]}")
            continue
        for e in entries:
            base = os.path.basename(e['path'])
            if base in KEEP or base.startswith(SKIP_PREFIXES):
                continue
            mine = by_branch.get(e['branch']) or []
            if not mine or any(p.get('state') == 'OPEN' for p in mine):
                continue  # no PR yet, or one still open: not ours to remove
            last = max(mine, key=lambda p: int(p['number']))
            if (repo, int(last['number'])) in tried:
                continue
            listed = dict(open_prs=lambda repo_, branch: [p['number'] for p in by_branch.get(branch) or []
                                                          if p.get('state') == 'OPEN'])  # this pass's list
            r = after_merge(repo, last['number'], e['branch'], last.get('headRefOid'),
                            merged=last.get('state') == 'MERGED', top=top, **{**listed, **kw})
            results.append(r)
            tried.add((repo, int(last['number'])))
    for r in results:  # a pending retry that is still busy is not news every minute
        if full or r['state'] != BUSY:
            out(f"cleanup {r['repo']}#{r['pr']}: {r['state']}: " + '; '.join(r['notes'][-3:]))
    return results


class Sweeper:
    """swarm-promoted's sweep, in its own thread (never two at once): the pending cleanups every
    RETRY_EVERY s (a worker that was busy at the merge is ended soon after it goes idle), and the
    full sweep every SWEEP_EVERY s."""

    def __init__(self, every=SWEEP_EVERY, retry=RETRY_EVERY, run=None):
        self.every, self.retry, self._run = every, retry, run or sweep
        self.at = self.retry_at = 0.0
        self.thread = None

    def due(self, now=None):
        """Start a pass when one is due. Returns 'full', 'pending' or None."""
        now = time.time() if now is None else now
        if self.thread and self.thread.is_alive():
            return None
        if now - self.at >= self.every:
            self.at = self.retry_at = now
            what = 'full'
        elif now - self.retry_at >= self.retry and load():
            self.retry_at = now
            what = 'pending'
        else:
            return None
        self.thread = threading.Thread(target=self._safe, args=(what == 'full',), name='merge-cleanup', daemon=True)
        self.thread.start()
        return what

    def _safe(self, full):
        try:
            self._run(full=full)
        except Exception as e:
            say(f"merge cleanup sweep: {type(e).__name__}: {str(e)[:200]}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-merge-cleanup', description=__doc__.split('\n')[0])
    ap.add_argument('--pending', action='store_true', help='list the pending cleanups and exit')
    a = ap.parse_args(argv)
    if a.pending:
        print(json.dumps(load(), indent=1, sort_keys=True))
        return 0
    sweep()
    return 0


if __name__ == '__main__':
    sys.exit(main())
