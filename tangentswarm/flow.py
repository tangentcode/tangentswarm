"""swarm-flow: the lean just-in-time Human Review flow (methodology#56), one step at a time.

Columns (matched by option id, see tangentswarm.board):
  Ready         finished PRs (Claude done, Codex clean on head, exact-head MinBot check).
                They get no merge, no gate and no GitHub check. They wait in the shared pick
                order (board.pick_key, tangentswarm #65): fast-track by the lowest number,
                then the soonest milestone due date, then the lowest number. A Ready PR that
                already went through Merging at its head waits there for the owner bot's
                merge (tangentswarm #210); a main move rechecks it (fill.staged).
  Merging       zero or one PR (internal key "Pending"): the one in the Merging place
                (tangentswarm #211): tests, pre-staging, served check and gate on its head.
  Human Review  the human-review PRs that are on staging (tangentswarm #210: no cap).
                A gated Merging PR leaves by its label (board.after_staging): human-review
                to Human Review, else Ready. Only Michal moves Human Review -> Ready.

tangentswarm #381 (Michal 2026-12-07: "I don't even want it to be a flag. I want this to be
the behavior."): the Merging place (tangentswarm.stagingplace) is the only Merging behavior.
`swarm-flow step` does no pull, no hr-gate --apply and no promote. This module keeps the
helpers that the place, pre-staging and the webhook use: the work merge and push, the
pre-merge of one PR onto its preview branch (premerge_one), the worker relays and jobs.

    swarm-flow step [--dry-run]     says that the Merging place moves the cards; nothing else
    swarm-flow event NAME < JSON    run a step only for a Status change or a merge
    swarm-flow status               the columns
    swarm-flow merge-work N SHA [--label B] [--dry-run]
                                    merge one tip (such as a preview tip) into work and push it, under
                                    the lock; refused unless the merge is clean (no conflict,
                                    no conflict marker). Use this, never a hand merge-tree.
Exit 0 = step done, 75 = busy (another merge/gate step runs), 2 = error.
"""
import argparse
import contextlib
import json
import os
import re
import runpy
import subprocess
import sys
import time
from pathlib import Path

from . import board, gatelock, gqlmeter, harmless, localcfg, proc
from .runners import TEST_RULE  # tangentswarm #746

HOME = Path.home()
BIN = Path(os.environ.get('SWARM_TICK_BIN', str(HOME / 'bin')))
STATE = Path(os.environ.get('SWARM_FLOW_STATE', str(HOME / '.local' / 'state' / 'swarm-flow' / 'pull.json')))
LOG = STATE.with_name('flow.log')
REPO = localcfg.MAIN_REPO
PULL_TIMEOUT = int(os.environ.get('SWARM_PULL_TIMEOUT', str(90 * 60)))
WORK = 'work'
# tangentswarm #146 (Michal 2026-11-18 2:16 PM ET): after every merge the top Ready PR is updated
# onto the new main and its tests run again. The preview tip gets these workflows (workflow_dispatch:
# a preview branch has no pull request, so no CI starts by itself). Empty: no tip tests.
# tangentswarm #494: web.yml is in the list. With rs and mna only, 16 platform PRs merged on
# Dec 11, 2026 while the web workflow on main failed.
PREMERGE_TESTS = localcfg.env_words('SWARM_PREMERGE_TESTS', 'premerge', 'tests')
PRE_MERGING, MERGE_READY = 'pre-merging', 'merge-ready'
# A wait reason that is a job for the PR's worker, not a timeout (screenshots; status text in
# the body, tangentswarm #130).
STATUS_ROW = 'body: '
# tangentswarm #149: a body that misses the PR body template (7b) is a worker job too: the
# fill sent nothing and waited 61 min (platform #574) and 8 h (platform #695).
BODY_ROW = '7b'
WORKER_JOB_ROWS = ('7a', BODY_ROW, STATUS_ROW)
# tangentswarm #149: a pull still held by the body template after this many seconds alerts.
BODY_ALERT_AFTER = int(os.environ.get('SWARM_BODY_ALERT_AFTER', str(10 * 60)))
# hr-gate rows that mean "wait", not "fail", while a pull is running.
WAIT_ROWS = ('5 ', '6 ', '7a', '7b')


# ---------------------------------------------------------------------------
# state of the one running pull

def load_pulls():
    """The pulls in flight: [{pr, head, branch, item, work, started}], oldest first.
    A batch (Cascade fill) shares one work commit. The old one-pull file is read too."""
    try:
        d = json.loads(STATE.read_text())
    except (OSError, ValueError):
        return []
    if isinstance(d, dict) and isinstance(d.get('pulls'), list):
        return [p for p in d['pulls'] if isinstance(p, dict) and p.get('pr')]
    return [d] if isinstance(d, dict) and d.get('pr') else []


def save_pulls(pulls):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    if not pulls:
        STATE.unlink(missing_ok=True)
        return
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps({'pulls': list(pulls)}, indent=1))
    os.replace(tmp, STATE)


def load_pull():
    """The oldest pull in flight, or None."""
    pulls = load_pulls()
    return pulls[0] if pulls else None


def save_pull(d):
    """Put pull d (replaces the pull of the same PR). None clears every pull."""
    if d is None:
        save_pulls([])
        return
    save_pulls([p for p in load_pulls() if p['pr'] != d['pr']] + [d])


def drop_pull(n):
    """Pull n ended (moved, failed, dropped)."""
    pulls = load_pulls()
    if any(p['pr'] == n for p in pulls):
        save_pulls([p for p in pulls if p['pr'] != n])


HELD = STATE.with_name('held.json')  # retired (tangentswarm #101): clear_held deletes it
# tangentswarm #260: the start of tip_tests' reason while the tip tests run (a wait, not a failure)
TIP_RUNNING = 'it is being updated onto main; its tests run on'
PREMERGE_STATE = STATE.with_name('premerge.json')  # {PR: {head, base, vbranch, tip|seed, status, relayed}}


def load_premerge():
    try:
        d = json.loads(PREMERGE_STATE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_premerge(d):
    """Write the whole state (a tmp file of this process and thread, then a rename). Writers
    that change records use premerge_update, which holds the lock."""
    import threading
    PREMERGE_STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PREMERGE_STATE.with_name(f'{PREMERGE_STATE.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(d, indent=1))
    os.replace(tmp, PREMERGE_STATE)


@contextlib.contextmanager
def premerge_update():
    """One locked read-modify-write of PREMERGE_STATE (Codex on PR #66: the webhook and the
    cascade both write it). Yields the records; they are saved on a normal exit."""
    import fcntl
    PREMERGE_STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(PREMERGE_STATE.with_name(PREMERGE_STATE.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        recs = load_premerge()
        yield recs
        save_premerge(recs)


def set_premerge(n, rec, only_if=None):
    """Put (or with rec None, drop) the record of PR n under the lock. only_if(old record)
    must be true for the change (a check against a newer writer)."""
    with premerge_update() as recs:
        if only_if is not None and not only_if(recs.get(str(n)) or {}):
            return False
        if rec is None:
            recs.pop(str(n), None)
        else:
            recs[str(n)] = rec
        return True


# tangentswarm #172 (Michal 2026-12-01 2:04-2:05 PM ET: "delete and reuse the branches ... we
# don't need to keep old versions"): ONE preview branch per PR, <branch>-premerge. Each rebuild
# force-pushes that same name (future main + the head, or future main for its worker). The
# old <branch>-v1, -v2, ... names (one per rebuild, never deleted) are only read and deleted.
PREVIEW_SUFFIX = '-premerge'
PROTECTED_BRANCHES = board.PLATFORM_PROTECTED  # tangentswarm #563: the platform list (this module is platform-only)
PRUNED_STATE = STATE.with_name('preview-pruned.json')  # {PR: the preview branch kept at Human Review}


def preview_branch(branch):
    """The one pre-merge preview branch of PR branch `branch` (tangentswarm #172)."""
    return f"{branch}{PREVIEW_SUFFIX}"


def is_preview(branch, name):
    """True when name is a preview branch of PR branch `branch`: <branch>-premerge, or an
    old <branch>-vN of the per-rebuild naming (tangentswarm #65, before #172)."""
    if not branch or not name or name in PROTECTED_BRANCHES:
        return False
    return name == preview_branch(branch) or re.fullmatch(re.escape(branch) + r'-v\d+', name) is not None


def previews_to_delete(branch, names, keep=(), open_heads=()):
    """The names to delete: the preview branches of `branch` among names, except the ones in
    keep and every branch that heads an open PR (never deleted). Sorted."""
    keep, heads = set(keep or ()), set(open_heads or ())
    return sorted(b for b in set(names) if is_preview(branch, b) and b not in keep and b not in heads)


def open_pr_heads(repo=REPO):
    """The head branch names of every open PR of repo (gh api, paginated). Raises on an error:
    a delete must never go on without this list."""
    r = proc.sh('gh', 'api', '--paginate', f'repos/{repo}/pulls?state=open&per_page=100', '--jq', '.[].head.ref',
                check=False, who='swarm-flow')
    if r.returncode:
        raise RuntimeError(f"open PR heads of {repo}: {(r.stderr or r.stdout or '').strip()[:160]}")
    return set((r.stdout or '').split())


def load_pruned():
    try:
        d = json.loads(PRUNED_STATE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def set_pruned(n, keep):
    """Remember that PR n's other preview branches are deleted (keep: the one kept, or '');
    keep None forgets PR n (merged or closed)."""
    import threading
    d = load_pruned()
    if keep is None:
        if str(n) not in d:
            return
        d.pop(str(n), None)
    else:
        d[str(n)] = keep
    PRUNED_STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PRUNED_STATE.with_name(f'{PRUNED_STATE.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps(d, indent=1))
    os.replace(tmp, PRUNED_STATE)


def same_build(a, b):
    """True when two pre-merge records are the same build: one preview name is reused for every
    build (tangentswarm #172), so the name alone does not say a newer record was not written."""
    a, b = a or {}, b or {}
    return all(a.get(k) == b.get(k) for k in ('vbranch', 'head', 'base', 'seed'))


FIX_STATE = STATE.with_name('fix-in-place.json')  # {PR: {head, kind, why, files, relayed, relayed_at, conflict_head, since}}
# tangentswarm #153 item 3: a fix relay with no Claude in the worktree this long after it went
# out is sent again (platform #567 waited 14 hours on a relay its worker never got)
FIX_RELAY_AGAIN = int(os.environ.get('SWARM_FIX_RELAY_AGAIN', '1800'))


def load_fixes():
    """tangentswarm #146: the Ready PRs fixed in place (they stay in Ready, label pre-merging)."""
    try:
        d = json.loads(FIX_STATE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def fix_update():
    """One locked read-modify-write of FIX_STATE (the webhook reads it, the cascade writes it)."""
    import fcntl
    import threading
    FIX_STATE.parent.mkdir(parents=True, exist_ok=True)
    with open(FIX_STATE.with_name(FIX_STATE.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        recs = load_fixes()
        yield recs
        tmp = FIX_STATE.with_name(f'{FIX_STATE.name}.{os.getpid()}.{threading.get_ident()}.tmp')
        tmp.write_text(json.dumps(recs, indent=1))
        os.replace(tmp, FIX_STATE)


def drop_fix(n):
    """PR n is fixed (or left Ready): no fix-in-place record."""
    if str(n) in load_fixes():
        with fix_update() as recs:
            recs.pop(str(n), None)


def fixing(n):
    """True while Ready PR n is fixed in place (a new head keeps the card in Ready)."""
    return str(n) in load_fixes()


def fix_text(n, branch, kind, why):
    """tangentswarm #146: the relay for a top Ready PR fixed in place (never In Progress)."""
    head = (f"Coordinator: #{n} is the top Ready PR and {why}. The card stays in Ready with the label "
            f"pre-merging; the fill waits for it. Fix it in place on {branch or 'your branch'}: ")
    if kind == 'tests':
        steps = ("git fetch origin; git merge origin/main (no rebase, no force-push); reproduce the failure "
                 f"({preview_branch(branch) if branch else 'your preview branch'} is future main + your head); "
                 "fix the root cause. ")
    else:
        steps = ("git fetch origin; git merge origin/main (no rebase, no force-push); resolve the conflicts. ")
    return head + steps + f"{TEST_RULE} Then git push. Do not move the card. Report the new head."


def dispatch_tests(ref, workflows=None, repo=REPO):
    """Start each PREMERGE_TESTS workflow on branch ref (gh workflow run). The errors, or []."""
    errs = []
    for wf in (PREMERGE_TESTS if workflows is None else workflows):
        r = proc.sh('gh', 'workflow', 'run', wf, '-R', repo, '--ref', ref, check=False, who='swarm-flow')
        if r.returncode:
            errs.append(f"{wf}: {(r.stderr or r.stdout or '').strip()[:160] or f'rc={r.returncode}'}")
    return errs


def _runs_json(path, tip):
    r = proc.sh('gh', 'api', path, check=False, who='swarm-flow')
    if r.returncode:
        raise RuntimeError(f"workflow runs of {tip[:8]}: {(r.stderr or r.stdout).strip()[:160]}")
    return json.loads(r.stdout or '{}').get('workflow_runs') or []


def tip_runs(tip, repo=REPO, workflows=None, full=False):
    """The latest workflow run of each workflow on commit tip: [{name (the workflow file, as
    rs.yml), status, conclusion}] (REST, newest first). full (tangentswarm #531): each also
    has the run's id and html_url, so a red run's failing log can be read. Codex on PR #147: workflow runs, not
    check runs, so a workflow that has not reported yet is seen as missing.
    tangentswarm #186: the head_sha filter of the repo run list lags (platform #665 and #673:
    0 runs for finished workflow_dispatch runs, so the pre-merge stalled). So each workflow's
    own run list (newest 100, no filter) is read too, and its runs on tip are kept."""
    wfs = PREMERGE_TESTS if workflows is None else workflows
    found = []
    for wf in wfs:
        found += [w for w in _runs_json(f'repos/{repo}/actions/workflows/{wf}/runs?per_page=100', tip)
                  if w.get('head_sha') == tip]
    ids = {w.get('id') for w in found if w.get('id')}  # the same run in both lists: the fresh copy
    found += [w for w in _runs_json(f'repos/{repo}/actions/runs?head_sha={tip}&per_page=100', tip)
              if not w.get('id') or w.get('id') not in ids]
    found.sort(key=lambda w: (w.get('created_at') or '', w.get('id') or 0), reverse=True)
    out, seen = [], set()
    for w in found:
        name = os.path.basename(w.get('path') or '') or w.get('name') or ''
        if name not in seen:
            seen.add(name)
            run = dict(name=name, status=w.get('status'), conclusion=w.get('conclusion'))
            if full:
                run.update(id=w.get('id'), html_url=w.get('html_url'))
            out.append(run)
    return out


def label_write(n, op, names, repo=REPO):
    """minbot label add|remove N NAMES on repo (default: the platform repo). Returns None, or the error."""
    from .labels import MINBOT
    r = proc.sh(MINBOT, '--apply', 'label', op, str(n), *names, '--repo', repo, check=False, who='swarm-flow')
    return None if r.returncode == 0 else ((r.stderr or r.stdout or '').strip()[:200] or f'rc={r.returncode}')


def _label_names(n, repo):
    """The names of the labels on PR n of repo, lower case, or None when they cannot be read."""
    try:
        r = proc.sh('gh', 'api', f'repos/{repo}/issues/{int(n)}/labels?per_page=100', check=False, who='swarm-flow')
        return None if r.returncode else {str(x['name']).lower() for x in json.loads(r.stdout)}
    except Exception:
        return None


def drop_premerge_labels(n, repo=REPO):
    """Remove merge-ready and pre-merging from PR n of repo, one write each. A label the PR
    does not carry is not an error. Returns the errors, as 'name: error' lines.

    tangentswarm #851: only a board with staging uses these labels, and minbot may have no label
    access on a repo of another board (HTTP 403 "Resource not accessible by integration" on
    tangentforks/bdd-benchmark#2). There the PR's labels are read first, and only a label that
    is on the PR is removed. When the read fails, both removals are tried, as before."""
    errs, names = [], (MERGE_READY, PRE_MERGING)
    b = board.for_repo(repo)
    if b is not None and not b.staging:
        have = _label_names(n, repo)
        names = [x for x in names if have is None or x in have]
    for name in names:
        err = label_write(n, 'remove', [name], repo=repo)
        if err and 'not found' not in err.lower() and '404' not in err \
                and not harmless.reason(err, ['label', 'remove']):
            errs.append(f"{name}: {err}")
    return errs
RELAY_DIR = Path(os.environ.get('SWARM_RELAY_DIR', '/tmp'))  # relay-<N>-<kind>.md for swarm-resume


def shots_text(n):
    from .gatechecks import NO_UI_RULE, RM_RULE, SCRATCH_RULE, SHOTS_RULE, STATUS_RULE
    # tangentswarm #795: the job comes in Pre-Merge, before staging serves the head: a local run
    return (f"Coordinator: #{n} needs screenshots before Human Review. Take them from a local run of the "
            f"real app, never an isolated component page (staging does not serve your head yet). "
            f"{SCRATCH_RULE} {RM_RULE} {SHOTS_RULE} {NO_UI_RULE} {STATUS_RULE} Do not change code; push only the PR body edit.")


def body_text(n, why):
    """tangentswarm #149: the worker's job when PR n's body fails 7b (the PR body template)."""
    from .gatechecks import STATUS_RULE
    from .prbody import RULE
    return (f"Coordinator: #{n} waits for its PR body before it can move up: {'; '.join(why)[:300]}. "
            f"{RULE} {STATUS_RULE} Do not change code; push only the PR body edit (gh pr edit {n} --body-file ...).")


def worker_job_list(n, why, status_job=None):
    """[(kind, text)]: the worker jobs of PR n for the gate wait reasons why, one per kind,
    in one relay (Flow.worker_jobs). Every WORKER_JOB_ROWS row has its job here, since such a
    wait never times out (Codex on PR #235: the Merging place dropped the 7b body job and held
    the only slot for ever). The Merging place uses it. status_job: the
    job text of a status hold (Flow.status_hold), whose reason starts with STATUS_ROW."""
    shots = [w for w in why if w.startswith('7a')]
    body = [w for w in why if w.startswith(BODY_ROW)]
    jobs = (([('shots', shots_text(n))] if shots else []) + ([('body', body_text(n, body))] if body else [])
            + ([('status', status_job)] if status_job and any(w.startswith(STATUS_ROW) for w in why) else []))
    # tangentswarm #834: the jobs go in one relay of at most slots.FEEDBACK_MAX characters, so
    # only the last job keeps STATUS_RULE, which each job text carries.
    from .gatechecks import STATUS_RULE
    return [(k, t.replace(STATUS_RULE + ' ', '')) for k, t in jobs[:-1]] + jobs[-1:]


def body_blocked(d):
    """tangentswarm #149: True when pull d waits only on worker jobs in the PR body (7a,
    7b or status text): the fill does not count it as in flight."""
    return bool((d or {}).get('body_blocked'))


def clear_held():
    """tangentswarm #101 (Michal 2026-11-17 8:49 AM ET: drop parking): held.json is retired.
    The daemon calls this once at start. It deletes the file and returns the PR numbers it
    held. Nothing else is needed: the next main check (Ready) and the main recheck at daemon
    start (Merging) find each conflict again and send it to In Progress."""
    try:
        d = json.loads(HELD.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        d = {}
    try:
        HELD.unlink()
    except FileNotFoundError:
        pass
    return sorted(int(k) for k in (d if isinstance(d, dict) else {}) if str(k).isdigit())


def pulled_pr():
    """PR number of the oldest pull in flight, or None."""
    d = load_pull()
    return d['pr'] if d else None


PICK_FIELDS = ('ft', 'rank', 'labels', 'closes', 'due', 'milestone')


def pulled_prs():
    """The PR numbers of every pull in flight (read by the hook gate)."""
    return {d['pr'] for d in load_pulls()}


def log(line):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, 'a') as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{line}\n")


# ---------------------------------------------------------------------------
# pure helpers

def gate_verdict(rows):
    """('pass', []) | ('wait', reasons) | ('fail', reasons) for hr-gate rows of a pulled PR."""
    fails = [(n, why) for n, ok, why in rows if not ok]
    if not fails:
        return 'pass', []
    hard, wait = [], []
    from .gatechecks import ci_wait
    for n, why in fails:
        if n.startswith(('4 ', '5 ')):  # CI not done on the head is a wait (gatechecks.ci_wait)
            (wait if ci_wait(n, why) else hard).append(f"{n.strip()}: {why}")
        elif n.startswith(WAIT_ROWS):
            wait.append(f"{n.strip()}: {why}")
        else:
            hard.append(f"{n.strip()}: {why}")
    return ('fail', hard) if hard else ('wait', wait)


def merge_main_text(n, reason):
    """The relay for a pulled PR that conflicts with origin/main."""
    return (f"Coordinator: #{n} left the Merging pull: {reason}. Merge origin/main into your branch "
            "(git fetch origin; git merge origin/main). Do not rebase and do not force-push. Resolve "
            f"the conflicts. {TEST_RULE} Then push, and report the new head.")


def pull_fail_text(n, reason):
    """The default relay of a PR that left the Merging pull (Flow.fail)."""
    return (f"Coordinator: #{n} left the Merging pull: {reason}. Fix the root cause. {TEST_RULE} "
            "Then push, and report the head commit.")


def vn_text(n, branch, rec, col=None):
    """The relay for a pre-merge conflict (tangentswarm #65): resolve it on the PR's preview
    branch only; the PR's own branch stays as it is (clean against main). tangentswarm #172:
    the preview branch has one fixed name and each rebuild resets it, so the worker resets
    a local copy to origin (git switch -C), never a new name. col: the card's column; a Human
    Review or Merging PR is told where it is (tangentswarm #209)."""
    vn, files = rec['vbranch'], ', '.join(rec.get('files') or []) or 'files unknown'
    if rec.get('bad_tip'):
        return (f"Coordinator: #{n}: your {vn} tip {rec['bad_tip'][:8]} still has conflict markers (<<<<<<< or "
                f">>>>>>>). Finish the merge on {vn} only: remove every marker. {TEST_RULE} Then commit, and git push "
                f"origin {vn}. Never change {branch}. No rebase, no force-push. Report the new {vn} tip.")
    name = board.shown(col)  # STAGING keeps the internal key "Pending" (shown as Merging: #795)
    where = ('is next in Ready' if col in (None, board.READY) else
             f"is in {name} and must stay current with main to keep its place (the card does not move)")
    return (f"Coordinator: #{n} {where}, and its head {rec['head'][:8]} conflicts with future main "
            f"(main + the PRs ahead of it: {rec.get('base')}) in {files}. Resolve it on its preview "
            f"branch {vn} ONLY (one branch per PR; each rebuild resets it to the current future main). Never merge "
            f"main, work or staging into {branch}, and do not change {branch}. "
            f"Steps: commit or stash nothing new on {branch}; git fetch origin; git switch -C {vn} origin/{vn} "
            f"(it holds future main now; drop any older local {vn}); git merge {rec['head']} (your head); "
            f"resolve the conflicts. {TEST_RULE} Then git push origin {vn}; then git switch {branch}. "
            f"No rebase, no force-push. Report the {vn} tip.")


def head_branch(n):
    """The head branch of platform PR n from GitHub, or '' when it cannot be read (Codex on
    PR #109: a board record may have no branch, and a worker start needs it)."""
    try:
        r = proc.sh('gh', 'pr', 'view', str(n), '-R', REPO, '--json', 'headRefName', '--jq', '.headRefName',
                    check=False, who='swarm-flow')
    except Exception:
        return ''
    return (r.stdout or '').strip() if r.returncode == 0 else ''


def pr_branch(p):
    """The head branch of board PR p: its record, else GitHub (head_branch), else ''."""
    return p.get('branch') or head_branch(p['number'])


STUCK = 'STUCK_WORKER:'  # give_worker's note for a stuck worker (tangentswarm #207)


def no_worker(said):
    """True when give_worker failed because the PR has no worktree or window to resume. A
    rate-limit error is never "no worker" (tangentswarm #259): the PR may exist, so no worker
    start is queued for it."""
    s = said or ''
    from . import gqlmeter
    if gqlmeter.is_rate_limit(s) or 'RateLimited' in s:
        return False
    return any(w in s for w in ('no surviving worktree', 'not in the registry', 'is gone'))


def event_wants_step(name, payload):
    """Cheap filter (no API call): does this webhook event change the flow?"""
    if name == 'projects_v2_item':
        ch = (payload.get('changes') or {}).get('field_value') or {}
        return payload.get('action') in ('edited', 'reordered', 'deleted', 'restored', 'created') and (
            not ch or ch.get('field_node_id') == board.STATUS_FIELD or ch.get('field_name') == 'Status')
    if name == 'pull_request':
        pr = payload.get('pull_request') or {}
        return payload.get('action') == 'closed' and bool(pr.get('merged'))
    return False


# ---------------------------------------------------------------------------
# git in hr-gate's bare scratch repo (no worktree; never touches a Claude checkout)

def git(scratch, *args, check=True):
    r = proc.sh('git', '--git-dir', scratch.dir, *args, check=False, timeout=300, who='swarm-flow')
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()[:200]}")
    return r


MARKER_RE = re.compile(r'^\+(<{7}|>{7})( |$)', re.M)


def merge_problem_text(rc, out, diff):
    """Why a merge-tree result must not be committed, or None. git merge-tree --write-tree
    prints a tree SHA even on a conflict, and that tree holds <<<<<<< markers: work commit
    0d249b69 (#447) was made from such a tree. So refuse on a non-zero exit, on any CONFLICT
    line, and on any conflict marker the merge adds (diff: git diff a..tree)."""
    if rc:
        return f"merge-tree exit {rc} (conflict)"
    bad = [l for l in out.splitlines() if l.startswith('CONFLICT')]
    if bad:
        return bad[0][:160]
    m = MARKER_RE.search(diff or '')
    if m:
        return f"the merged tree adds a conflict marker ({m.group(1)})"
    return None


def merge_commit(scratch, a, b, msg, why=None):
    """Commit merging b into a, or None if the merge is not clean (merge_problem_text).
    why: a list that gets the reason on a refusal."""
    r = git(scratch, 'merge-tree', '--write-tree', '--messages', a, b, check=False)
    tree = (r.stdout.split() or [''])[0]
    diff = git(scratch, 'diff', a, tree, check=False).stdout if r.returncode == 0 and tree else ''
    bad = merge_problem_text(r.returncode, r.stdout, diff)
    if bad:
        if why is not None:
            why.append(bad)
        return None
    return git(scratch, 'commit-tree', tree, '-p', a, '-p', b, '-m', msg).stdout.strip()


def marker_problem(scratch, base, tip):
    """Why tip must not reach work, or None: the diff base..tip adds a conflict marker (Codex
    on PR #66: a worker can push a preview tip with an unresolved merge; the same rule as
    merge_problem_text)."""
    r = git(scratch, 'diff', base, tip, check=False)
    if r.returncode:
        return f"cannot diff {str(base)[:8]}..{str(tip)[:8]}"
    m = MARKER_RE.search(r.stdout or '')
    return f"{str(tip)[:8]} adds a conflict marker ({m.group(1)})" if m else None


def conflict_files(scratch, a, b):
    """The paths that conflict when b merges into a (git merge-tree --name-only; local)."""
    r = git(scratch, 'merge-tree', '--write-tree', '--name-only', '--no-messages', a, b, check=False)
    if r.returncode == 0:
        return []
    lines = [l.strip() for l in (r.stdout or '').splitlines()[1:] if l.strip()]
    return sorted(set(lines))


def merge_rows(run, base, top):
    """[(commit, first parent, second parent)] of each first-parent commit in base..top,
    oldest first; None if base is not an ancestor of top or a commit there is not a
    two-parent merge. run: a git runner (run(*args, check=False))."""
    if run('merge-base', '--is-ancestor', base, top, check=False).returncode != 0:
        return None
    r = run('rev-list', '--first-parent', '--parents', f'{base}..{top}', check=False)
    if r.returncode != 0:
        return None
    rows = [line.split() for line in (r.stdout or '').splitlines() if line.strip()]
    return None if any(len(row) != 3 for row in rows) else rows[::-1]


def built_from_heads(run, tip, head, base_main, heads):
    """Codex on PR #68: True if the pre-merged tip is the merge of future main and the PR
    head (second parent: the head), and that future main is base_main plus one merge per
    queued head, in queue order (second parent: that head, never a resolved preview tip).
    Then the head itself merged cleanly onto main + the queued heads."""
    r = run('rev-list', '--parents', '-n', '1', tip, check=False)
    row = (r.stdout or '').split() if r.returncode == 0 else []
    if len(row) != 3 or row[2] != head:
        return False
    rows = merge_rows(run, base_main, row[1])
    return (rows is not None and len(rows) == len(heads)
            and all(x[2].startswith(h) for x, h in zip(rows, heads)))


def merged_onto(run, main, base_main, heads):
    """True if main is base_main plus one merge commit per head (first parent: the main
    before it; second parent: that head), in any order, and nothing else."""
    rows = merge_rows(run, base_main, main)
    if rows is None:
        return False
    left = list(heads)
    for row in rows:
        hit = next((h for h in left if row[2].startswith(h)), None)
        if hit is None:
            return False
        left.remove(hit)
    return not left


def stack_conflict(scratch, main, bases, head):
    """None if head stacks cleanly on main + bases (in order); else the base it conflicts with."""
    cur = main
    for name, sha in bases:
        nxt = merge_commit(scratch, cur, sha, f'stack {name}')
        if nxt is None:
            return f'stack below it ({name})'
        cur = nxt
        if merge_commit(scratch, cur, head, 'probe') is None:
            return name
    return None


# ---------------------------------------------------------------------------
# the step

class Flow:
    def __init__(self, dry_run=False, out=print, g=None, now=time.time):
        self.dry, self.out, self.now = dry_run, out, now
        self.did, self.notes = [], []
        self._fm, self._premerged = {}, {}  # one future main and one pre-merge per PR per pass
        self.stale_ok = False  # the cascade moves cards from a cache that is only stale (tangentswarm #136)
        self.blocked = {}  # {n: why}: why Ready PR n cannot move up now (tangentswarm #146: the stall notice)
        self.stuck = set()  # PRs this Flow moved to In Progress for a stuck worker (tangentswarm #207)
        self._tested = {}  # {(n, tip): why or None}: the tip tests, once per pass
        self.tip_wait = {}  # {n: (vn, tip)}: Ready PR n only waits for its tip tests to end (tangentswarm #260)
        self.smoke = None  # tangentswarm #209: the pre-staging smoke test (default prestaging.Smoke())
        self.vn_cols = (board.READY,)  # the columns whose preview-branch conflict goes to the worker (vn_worker)
        self.g = g if g is not None else runpy.run_path(str(BIN / 'hr-gate'), run_name='swarm_flow')

    def change(self, text):
        self.did.append(('would: ' if self.dry else 'did: ') + text)
        if not self.dry:
            log('did\t' + text)

    def note(self, text):
        self.notes.append(text)

    # -- board ----------------------------------------------------------------
    def columns(self):
        from . import tick
        prs = tick.board_prs_open({'gql': self.g['gql']}, stale_ok=self.stale_ok)
        from . import blocked
        cols = {}
        for n, p in prs.items():
            # tangentswarm #245: a blocked PR is held like a parked one: no pull, no hr-gate run
            own = p.get('own_labels') if p.get('own_labels') is not None else p.get('labels')
            if p['state'] == 'OPEN' and not blocked.is_blocked(own):
                cols.setdefault(p['col'], []).append(p)
        return prs, cols

    # -- 1. promote -----------------------------------------------------------
    # -- 2. pull --------------------------------------------------------------
    @staticmethod
    def sha_of(scratch, ref):
        r = git(scratch, 'rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}', check=False)
        sha = (r.stdout or '').strip()
        return sha if r.returncode == 0 and len(sha) == 40 else ref

    def fetch_work(self, scratch):
        """Fetch origin work into the scratch repo; return its commit."""
        git(scratch, 'fetch', '--no-tags', '--quiet', self.g['origin_url'](), f'{WORK}:refs/heads/{WORK}')
        return git(scratch, 'rev-parse', f'refs/heads/{WORK}').stdout.strip()

    def merge_into_work(self, scratch, n, tip, label, pre_merged=False, fm=None):
        """Merge tip into origin work and push it (a fast-forward; never with --dry-run).
        Returns (work commit, None), (work commit, 'already in work') or (None, why). The merge is refused unless it is clean
        (merge_problem_text): a conflict never reaches work. pre_merged: tip is a pre-merged
        preview tip, so work gets the tree of future main fm + the tip (work_commit; tangentswarm #65)."""
        work = self.fetch_work(scratch)
        if pre_merged:
            tree = self.onto(scratch, (fm or (None, None, None))[1], tip, f"future main + #{n}")
            if tree is None:
                return None, f"pre-merged tip {tip[:8]} does not merge cleanly onto future main"
            merged = self.work_commit(scratch, work, tree, [tip], f"Staging: {WORK} = future main + #{n} ({label})\n\n"
                                                                  f"swarm-flow, pre-merged tip {tip}.")
            if merged is None:
                return None, f"pre-merged tip {tip[:8]} has a conflict marker"
            if not self.dry and not self.push_work(scratch, merged, f"#{n}"):
                return None, self.push_refused
            return merged, None
        if git(scratch, 'merge-base', '--is-ancestor', tip, work, check=False).returncode == 0:
            return work, 'already in work'
        why = []
        merged = merge_commit(scratch, work, tip, f"Merge #{n} ({label}) into {WORK} for Merging\n\n"
                                                  f"swarm-flow, tip {tip}.", why=why)
        if merged is None:
            return None, f"{label} {tip[:8]} does not merge cleanly into {WORK} {work[:8]}: {why[0]}"
        if not self.dry and not self.push_work(scratch, merged, f"#{n}"):
            return None, self.push_refused
        return merged, None

    push_refused = None  # why the last push_work refused

    def push_work(self, scratch, sha, what):
        """The one push to origin work. tangentswarm #209: while pre-staging is on, only a tree
        that passed the pre-staging smoke test is pushed (prestaging.Smoke, kept per tree, so
        a tree that swarm-prestaging tested is not built again). True when pushed."""
        from . import prestaging
        if prestaging.enabled():
            tree = git(scratch, 'rev-parse', f'{sha}^{{tree}}').stdout.strip()
            ok, why = (self.smoke or prestaging.Smoke())(scratch, sha, tree)
            if not ok:
                self.push_refused = (f"{WORK} NOT pushed: the pre-staging smoke test "
                                     f"{'failed' if ok is False else 'did not run'} on {sha[:8]}: {why}")
                self.note(self.push_refused)
                log('prestaging\t' + self.push_refused)
                if ok is False and not self.dry:  # swarm-prestaging finds the PR that breaks it and sends it back
                    self.note(prestaging.kick(f"smoke test failed on {sha[:8]} ({what})") or '')
                return False
        git(scratch, 'push', '--quiet', self.g['origin_url'](), f'{sha}:refs/heads/{WORK}')
        self.pushed_work(sha, what)
        return True

    def pushed_work(self, sha, what):
        """tangentswarm #136: after a push to work, start the staging deploy now (no timer wait).
        Never raises; the timer stays as the backup."""
        from . import stagingdeploy
        note = stagingdeploy.start(f"{WORK} {sha[:8]}: {what}")
        log('deploy\t' + note)
        self.note(note)

    # -- pre-merge onto future main (tangentswarm #65, Michal 2026-11-16 3:22 and 3:24 PM ET) --
    def onto(self, scratch, base, tip, msg):
        """A commit with base and tip in it: tip when base is None or already in tip, else the
        merge of tip into base (None if it is not clean). A kept preview tip (tangentswarm #69) can be
        built on an older future main, so a pull never takes its tree as is."""
        if base is None or self.ancestor(scratch, base, tip):
            return tip
        return merge_commit(scratch, base, tip, msg)

    def work_commit(self, scratch, work, tree_of, tips, msg):
        """The new work commit for a pull of pre-merged tips (tangentswarm #65; Codex on PR
        #66): its tree is `tree_of`'s tree (future main + the pulled PRs), never a merge with
        work's old content, and its parents are work and the tips, so the push is a
        fast-forward (no force) and a PR that was pulled, sent back and pulled again gets
        all of its content back. Nothing outside future main stays in work."""
        bad = marker_problem(scratch, work, tree_of)
        if bad:  # never a conflict marker in work
            self.note(f"{WORK} NOT pushed: {bad}")
            return None
        parents = [x for t in [work, *tips] for x in ('-p', t)]
        return git(scratch, 'commit-tree', f'{tree_of}^{{tree}}', *parents, '-m', msg).stdout.strip()

    def have(self, scratch, *shas, branch=None):
        """True when every commit is in the scratch repo: fetched when missing (scratch.ensure,
        then origin branch `branch`). A missing commit is never read as a conflict (Codex on PR #66)."""
        def missing():
            return [x for x in shas if not x or git(scratch, 'cat-file', '-e', f'{x}^{{commit}}', check=False).returncode]
        if not missing():
            return True
        try:
            scratch.ensure(*shas)
        except RuntimeError:
            pass
        if missing() and branch:
            self.fetch_branch(scratch, branch)
        return not missing()

    def deps_kept(self, scratch, rec, ahead, main):
        """True when every PR in the future main that rec's tip was built on (its base) is
        still in `ahead` (queue tokens) or merged into main: the tip carries no PR that left."""
        for d in (rec.get('base') or '').split()[1:]:
            if d in ahead:
                continue
            h = d.split('@', 1)[-1]
            if not (h and self.ancestor(scratch, h, main)):
                return False
        return True

    def kept_tip(self, scratch, rec, key, base, head):
        """tangentswarm #69: the merge-ready preview tip of rec, kept on a changed future main
        (key, base) when it still merges cleanly onto it: the same head, every PR it was built
        on still queued or in main, no conflict marker, and a clean merge with base. Else None.
        tangentswarm #146 (Michal 2026-11-18 2:16 PM ET): only while main itself is in the tip;
        after a merge into main the PR is updated onto the new main (a rebuild of its preview branch, tested again),
        unless the tip already holds exactly the new main (assumed)."""
        if not (rec and rec.get('status') == 'ready' and rec.get('head') == head and rec.get('tip')
                and rec.get('vbranch') and base is not None):
            return None
        main, tip = key.split()[0], rec['tip']
        if not self.ancestor(scratch, main, tip):  # tangentswarm #146: main moved: update onto it, test again
            return None
        if not self.deps_kept(scratch, rec, key.split()[1:], main):
            return None
        if marker_problem(scratch, main, tip):
            return None
        return tip if self.onto(scratch, base, tip, 'probe') is not None else None

    def assumed(self, scratch, rec, key, head):
        """tangentswarm #111 (Michal 2026-11-17 10:45 AM ET): the tip of rec when future main
        changed only in a way the tip already assumed: some PRs it was built on (the first
        ones in its base) merged into main as their heads, and the rest of the queue ahead of
        it is the same. Then the tip needs no probe merge, no rebuild and no record write.
        Only a mechanical pre-merge counts (no seed: the tip is future main + the head), and
        its future main must be main + one merge per queued head (built_from_heads), so the
        new main holds exactly what the tip holds. Else None (kept_tip or a rebuild)."""
        if not (rec and rec.get('status') == 'ready' and rec.get('head') == head and rec.get('tip')
                and rec.get('vbranch') and not rec.get('seed') and isinstance(rec.get('base'), str)):
            return None
        old_main, *old = rec['base'].split() or ['']
        new_main, *new = key.split() or ['']
        cut = len(old) - len(new)
        gone = old[:cut]
        if cut < 1 or old[cut:] != new or any(x in new for x in gone):
            return None
        run = lambda *a, check=False: git(scratch, *a, check=check)  # noqa: E731
        try:
            if not built_from_heads(run, rec['tip'], head, old_main, [x.split('@', 1)[-1] for x in old]):
                return None
            if not merged_onto(run, self.sha_of(scratch, new_main), old_main, [x.split('@', 1)[-1] for x in gone]):
                return None
        except RuntimeError:
            return None
        return rec['tip']

    def premerge_one(self, p, scratch, fm):
        """The merge-ready tip of Ready PR p, or None. Its preview branch <branch>-premerge =
        future main + the PR head, made mechanically when it merges cleanly (label
        merge-ready). On a real conflict, <branch>-premerge = future main is pushed and the
        PR's worker resolves the merge there (label pre-merging); its pushed tip that holds
        both makes it merge-ready. Nothing is ever merged into the PR's own branch. A new head
        or a new future main rebuilds it on the SAME branch (a force push; tangentswarm #172:
        no -v1..-vN copies), and an old -vN the record named is deleted. Kept per PR in
        PREMERGE_STATE, which tracks the current tip."""
        n, head, branch = p['number'], p['head'], p.get('branch') or f'pr-{p["number"]}'
        key, base, why = fm
        if n in self._premerged:
            return self._premerged[n]
        if not self.have(scratch, head):  # Codex on PR #66: a missing head is not a conflict
            self.note(f"#{n}: head {head[:8]} is not in the scratch repo (fetch failed): not pre-merged this pass")
            self._premerged[n] = None
            return None
        recs = load_premerge()
        rec = recs.get(str(n))
        if (rec and rec.get('status') == 'ready' and rec.get('tip')
                and not self.have(scratch, rec['tip'], branch=rec.get('vbranch'))):
            rec = None  # its tip is gone (a deleted or reset preview branch): build it again
        if rec and rec.get('head') == head and rec.get('base') == key and rec.get('vbranch'):
            main = key.split()[0]
            if rec.get('status') == 'ready' and not marker_problem(scratch, main, rec['tip']):
                self._premerged[n] = rec['tip']
                return self.ready_label(p, rec['tip'])
            taken = self.preview_taken(rec['vbranch']) if rec.get('status') != 'ready' else None
            if taken:  # Codex on PR #173: its tip is another PR's work, not a resolve
                return self.preview_refused(p, rec['vbranch'], taken)
            tip = self.fetch_branch(scratch, rec['vbranch'])
            bad = marker_problem(scratch, main, tip) if tip and tip != rec.get('seed') else None
            if bad:  # Codex on PR #66: an unresolved merge is never merge-ready
                self.note(f"#{n}: {rec['vbranch']} {bad}: not merge-ready; its worker is told")
                rec = dict(rec, status='conflict', bad_tip=tip)
                if not self.dry:
                    set_premerge(n, rec)
            elif (tip and tip != rec.get('seed') and self.ancestor(scratch, head, tip)
                    and self.ancestor(scratch, rec.get('seed') or '', tip)):
                if not self.dry:
                    rec.update(status='ready', tip=tip)
                    set_premerge(n, rec)
                self.change(f"#{n} pre-merge resolved by its worker on {rec['vbranch']} ({tip[:8]})")
                self._premerged[n] = tip
                return self.ready_label(p, tip)
            self.set_labels(p, PRE_MERGING)
            self.blocked[n] = (f"it conflicts with the PRs ahead of it in {', '.join(rec.get('files') or []) or 'files unknown'}; "
                               f"its worker resolves it on {rec['vbranch']}")
            self.vn_worker(p, rec)
            self._premerged[n] = None
            return None
        held = self.assumed(scratch, rec, key, head)
        if held:  # tangentswarm #111: only PRs it was built on merged: no probe, no write
            self._premerged[n] = held
            return self.ready_label(p, held)
        kept = self.kept_tip(scratch, rec, key, base, head)
        if kept:  # tangentswarm #69: no rebuild for a tip that still merges onto future main
            if rec.get('checked') != key:
                if not self.dry:
                    set_premerge(n, dict(rec, checked=key), only_if=lambda old: same_build(old, rec))
                self.change(f"#{n} keeps {rec['vbranch']} {kept[:8]}: it still merges cleanly onto future main ({key})")
            self._premerged[n] = kept
            return self.ready_label(p, kept)
        if base is None:
            self.note(f"#{n}: not pre-merged: future main cannot be built ({why})")
            self._premerged[n] = None
            return None
        vn, old = preview_branch(branch), (rec or {}).get('vbranch')
        taken = self.preview_taken(vn)
        if taken:  # Codex on PR #173: never overwrite another PR's branch; no build, no relay
            return self.preview_refused(p, vn, taken)
        merged = merge_commit(scratch, base, head, f"Pre-merge #{n} ({branch}) onto future main\n\n"
                                                   f"swarm-flow, future main {key}, head {head}.")
        if merged is not None:
            if not self.dry:
                self.push_preview(scratch, merged, vn)
                set_premerge(n, dict(head=head, base=key, vbranch=vn, tip=merged, status='ready'))
            self.change(f"#{n} pre-merged onto future main ({key}): {vn} {merged[:8]}")
            self.retire(scratch, n, branch, old, vn)
            self._premerged[n] = merged
            return self.ready_label(p, merged)
        files = conflict_files(scratch, base, head)
        rec = dict(head=head, base=key, vbranch=vn, seed=base, status='conflict', files=files, relayed='')
        if not self.dry:
            self.push_preview(scratch, base, vn)
            set_premerge(n, rec)
        self.retire(scratch, n, branch, old, vn)
        self.set_labels(p, PRE_MERGING)
        self.blocked[n] = (f"it conflicts with the PRs ahead of it in {', '.join(files) or 'files unknown'}; "
                           f"its worker resolves it on {vn}")
        self.change(f"#{n} conflicts with future main ({key}) in {', '.join(files) or 'files unknown'}: "
                    f"{vn} holds future main for its worker")
        self.vn_worker(p, rec)
        self._premerged[n] = None
        return None

    def preview_refused(self, p, vn, why):
        """PR p is not pre-merged: its preview branch vn cannot be written or read (preview_taken).
        It is not merge-ready and keeps its place; the next pass tries again."""
        n = p['number']
        self.note(f"#{n}: not pre-merged: {why}; {vn} is not touched")
        self.blocked[n] = f"its preview branch {vn} cannot be used: {why}"
        self._premerged[n] = None
        return None

    def ready_label(self, p, tip):
        """tangentswarm #146: a Ready PR with a pre-merged tip carries merge-ready only when its
        tests pass on the tip (tip_tests); while they run or fail it carries pre-merging
        (Michal 2026-11-18 2:18 PM ET: the tag shows "that something is happening to affect
        that ticket"). A queued Merging or Human Review PR is not tested here. Returns tip."""
        why = self.tip_tests(p, tip) if p.get('col', board.READY) == board.READY else None
        self.set_labels(p, PRE_MERGING if why else MERGE_READY)
        return tip

    def tip_tests(self, p, tip):
        """tangentswarm #146 (Michal 2026-11-18 2:16 PM ET): the top Ready PR is updated onto
        the new main (its preview tip) and its tests run again there. None when they passed (or
        PREMERGE_TESTS is empty), else why it cannot move up yet. The workflows start once per
        tip (gh workflow run on its preview branch); a pass reads the check runs on the tip until all are
        green, and a green tip is kept in the record (no more reads). A failure is fixed in
        place (fix_in_place, kind tests): the card stays in Ready."""
        n = p['number']
        if not PREMERGE_TESTS or not tip:
            return None
        if (n, tip) in self._tested:
            return self._tested[(n, tip)]
        rec = load_premerge().get(str(n)) or {}
        why = self._tip_tests(p, tip, rec)
        self._tested[(n, tip)] = why
        if why and n not in self.stuck:  # tangentswarm #207: it left Ready, it blocks nothing
            self.blocked[n] = why
        if why and why.startswith(TIP_RUNNING) and n not in self.stuck:
            self.tip_wait[n] = (rec.get('vbranch'), tip)
        else:
            self.tip_wait.pop(n, None)
        return why

    def _tip_ci(self, tip):
        """The CI reason of the PREMERGE_TESTS runs on tip (None when all are green). It raises
        when the runs cannot be read."""
        from .advance import ci_problem
        runs = self.g.get('tip_runs', tip_runs)(tip)
        runs = [r for r in runs or () if r.get('name') in PREMERGE_TESTS]
        missing = [wf for wf in PREMERGE_TESTS if wf not in {r.get('name') for r in runs}]
        if missing:  # Codex on PR #147: every workflow must report, not a green subset
            return f"CI is still running: {', '.join(missing)} not reported yet"
        return ci_problem(runs)

    def _tip_tests(self, p, tip, rec):
        n, vn = p['number'], rec.get('vbranch')
        if rec.get('tested') == tip:
            return None
        if not vn or rec.get('tip') != tip:
            if self.dry:  # a dry pre-merge writes no record
                self.change(f"#{n} would run its tests ({', '.join(PREMERGE_TESTS)}) on its preview branch {tip[:8]}")
                return "it is being updated onto main; its tests would start on its preview branch"
            return f"its update onto main ({tip[:8]}) has no preview record to test"
        if rec.get('dispatched') != tip:
            if self.dry:
                self.change(f"#{n} would run its tests ({', '.join(PREMERGE_TESTS)}) on {vn} {tip[:8]}")
                return f"it is being updated onto main; its tests would start on {vn}"
            errs = self.g.get('dispatch_tests', dispatch_tests)(vn)
            if errs:
                self.note(f"#{n}: the tests on {vn} did not start: {'; '.join(errs)}; the next pass tries again")
                return f"it is updated onto main ({vn}), but its tests did not start: {errs[0]}"
            set_premerge(n, dict(rec, dispatched=tip, dispatched_at=self.now()),
                         only_if=lambda old: (old or {}).get('tip') == tip)
            self.change(f"#{n} tests started on {vn} {tip[:8]} ({', '.join(PREMERGE_TESTS)})")
            return f"{TIP_RUNNING} {vn}"
        try:
            why = self._tip_ci(tip)
        except Exception as e:
            return f"its tests on {vn} cannot be read: {type(e).__name__}: {str(e)[:120]}"
        if why is None:
            if not self.dry:
                set_premerge(n, dict(rec, tested=tip), only_if=lambda old: (old or {}).get('tip') == tip)
                if (load_fixes().get(str(n)) or {}).get('head') == p.get('head'):
                    drop_fix(n)  # fixed, reviewed and tested: the label comes off and it moves up
            self.change(f"#{n} tests pass on {vn} {tip[:8]}: it can move up")
            return None
        if why.startswith('CI is not green'):
            why = f"its tests fail after the update onto main ({vn}): {why[len('CI is not green: '):]}"
            self.fix_in_place(p, 'tests', why, token=tip)
            return why
        return f"{TIP_RUNNING} {vn} ({why})"

    def fix_in_place(self, p, kind, why, files=(), token=None):
        """tangentswarm #146 (Michal 2026-11-18 2:18 PM ET: "it shouldn't be fixed in by moving it
        back to in progress. It should just be fixed in place."): Ready PR p conflicts with
        main (kind 'conflict') or its tests fail after the update onto main (kind 'tests').
        The card stays in Ready, gets the label pre-merging, and its worker gets the fix relay
        once per token (the head, or the failed tip); a PR with no worker gets a worker start.
        The fix-in-place record keeps a new head in Ready (swarm-webhook handoff); the fill
        waits on the PR and never skips ahead. A pull of it ends (drop_pull)."""
        n, head = p['number'], p.get('head') or ''
        if n in self.stuck:  # tangentswarm #207: moved to In Progress this pass; its relay is queued
            return False
        token = token or head
        self.blocked[n] = why
        self.set_labels(p, PRE_MERGING)
        rec = load_fixes().get(str(n)) or {}
        if self.dry:
            self.change(f"#{n} stays in Ready (pre-merging) and its worker would fix it in place: {why[:200]}")
            return False
        drop_pull(n)
        with fix_update() as recs:
            r = recs.setdefault(str(n), dict(since=self.now()))
            r.update(head=head, kind=kind, why=why[:300], files=list(files))
            if kind == 'conflict':  # tangentswarm #153 item 2: no pre-merge relay for this head
                r['conflict_head'] = head
        if rec.get('relayed') == token and not self.relay_again(p, rec):
            return True
        text = fix_text(n, p.get('branch') or '', kind, why)
        relay_path = RELAY_DIR / f"relay-{n}-fix.md"
        try:
            relay_path.write_text(text + '\n')
        except OSError:
            pass
        rc, said = self.give_worker(n, text, priority=True)
        if rc != 0 and said.startswith(STUCK):
            self.stuck_worker(p, text, relay_path, said)
            return False
        got = rc == 0
        if rc != 0 and no_worker(said):
            said = self.start_worker(p, relay_path, said)
            # tangentswarm #153 (platform #567): a queued start counts only when its brief is this
            # fix relay; a start queued with the pre-merge relay left the fix unsent for 14 hours
            from . import slots
            got = slots.start_carries(n, relay_path)
            if not got and 'already queued' in said:
                said += f" with another brief, not {relay_path.name}"
        if not got:
            self.note(f"NEEDS_WORKER #{n}: {why[:160]}; no worker took the fix ({said}); the next pass tries again")
            return False
        with fix_update() as recs:
            if str(n) in recs:
                recs[str(n)].update(relayed=token, relayed_at=self.now())
        self.change(f"#{n} stays in Ready (pre-merging); its worker fixes it in place: {why[:200]} ({said})")
        return True

    def relay_again(self, p, rec):
        """tangentswarm #153 item 3: True when the fix relay of rec (the fix-in-place record of
        Ready PR p) must go out again: it went out FIX_RELAY_AGAIN s ago or more, no queued revive
        or worker start of p waits (slots.waiting), and no Claude runs in its worktree. The fill
        waits on p, so a relay its worker never got must not hold it for good."""
        from . import launches, slots
        n = p['number']
        age = self.now() - float(rec.get('relayed_at') or rec.get('since') or 0)
        if age < FIX_RELAY_AGAIN or n in slots.waiting():
            return False
        branch = pr_branch(p)
        if not branch or (self.g.get('claude_live') or launches.claude_live)(branch):
            return False
        self.note(f"#{n}: its fix relay went out {int(age) // 60} min ago and no Claude runs in its worktree: "
                  "it is sent again")
        return True

    def preview_taken(self, name):
        """Why swarm-flow must not write the preview branch name, or None (Codex on PR #173: the
        fixed name can be the head of another open PR, and a force-push would replace that PR's
        commits). A protected name, a name that heads an open PR, or an open PR list that cannot
        be read (never write blind). The list is read fresh: a build is rare."""
        if not name or name in PROTECTED_BRANCHES:
            return f"{name or 'the preview name'} is a protected branch"
        try:
            heads = self.g.get('open_pr_heads', open_pr_heads)()
        except Exception as e:
            return f"the open PR heads cannot be read ({type(e).__name__}: {str(e)[:120]})"
        if name in set(heads or ()):
            return f"{name} heads an open PR"
        return None

    def push_preview(self, scratch, sha, name):
        """Force-push sha to the PR's one preview branch (tangentswarm #172: delete and reuse;
        each build starts from the current future main, so the old tip is not kept). Never onto
        a name preview_taken refuses: that raises."""
        why = self.preview_taken(name)
        if why:
            raise RuntimeError(f"refused to force-push {name}: {why}")
        git(scratch, 'push', '--quiet', '--force', self.g['origin_url'](), f'+{sha}:refs/heads/{name}')

    def retire(self, scratch, n, branch, old, vn):
        """tangentswarm #172: a rebuild that moved PR n from an old -vN (the record's name) to
        its fixed preview branch deletes that -vN."""
        if old and old != vn and is_preview(branch, old):
            self.delete_previews(scratch, n, branch, keep=[vn], names=[old])

    def preview_names(self, scratch, branch):
        """The preview branches of PR branch `branch` on origin (one git ls-remote), or None."""
        r = git(scratch, 'ls-remote', '--heads', self.g['origin_url'](), f'refs/heads/{branch}-v*',
                f'refs/heads/{preview_branch(branch)}', check=False)
        if r.returncode:
            return None
        names = [line.split()[1][len('refs/heads/'):] for line in (r.stdout or '').splitlines()
                 if len(line.split()) == 2 and line.split()[1].startswith('refs/heads/')]
        return [b for b in names if is_preview(branch, b)]

    def delete_previews(self, scratch, n, branch, keep=(), names=None):
        """tangentswarm #172: delete PR n's preview branches on origin except keep (names: the
        candidates; default: every one on origin). A branch that heads an open PR is never
        deleted, and nothing is deleted when the open PR list cannot be read. Returns the
        deleted names, or None when it failed (a note; the next pass tries again)."""
        if names is None:
            names = self.preview_names(scratch, branch)
            if names is None:
                self.note(f"#{n}: cannot list the preview branches of {branch}; none deleted")
                return None
        cand = previews_to_delete(branch, names, keep)
        if not cand:
            return []
        if self.dry:
            self.change(f"#{n} would delete preview branch(es) {', '.join(cand)}")
            return cand
        try:
            heads = self.g.get('open_pr_heads', open_pr_heads)()
        except Exception as e:
            self.note(f"#{n}: preview branches not deleted: {type(e).__name__}: {str(e)[:160]}")
            return None
        kept = [b for b in cand if b in heads]
        if kept:
            self.note(f"#{n}: kept {', '.join(kept)}: it heads an open PR")
        cand = previews_to_delete(branch, cand, keep, heads)
        if not cand:
            return []
        r = git(scratch, 'push', '--quiet', self.g['origin_url'](), *[f':refs/heads/{b}' for b in cand],
                check=False)
        if r.returncode:
            self.note(f"#{n}: preview branch delete failed: {(r.stderr or r.stdout or '').strip()[:160]}")
            return None
        self.change(f"#{n}: deleted preview branch(es) {', '.join(cand)}")
        return cand

    def fetch_branch(self, scratch, name):
        """The tip of origin branch name, fetched into the scratch repo, or None."""
        ref = f'refs/swarm-premerge/{name}'  # its own namespace: never a local branch
        r = git(scratch, 'fetch', '--no-tags', '--quiet', self.g['origin_url'](), f'+refs/heads/{name}:{ref}',
                check=False)
        if r.returncode:
            return None
        return git(scratch, 'rev-parse', ref, check=False).stdout.strip() or None

    @staticmethod
    def ancestor(scratch, a, b):
        return bool(a) and git(scratch, 'merge-base', '--is-ancestor', a, b, check=False).returncode == 0

    def set_labels(self, p, want, drop=True):
        """Make the PR carry `want` (MERGE_READY, PRE_MERGING or None) of the two pre-merge
        labels; drop=True also removes the other one. Writes go through minbot; a failed
        write is a note (the next pass tries again). tangentswarm #207 (Codex on PR #226): a PR
        this Flow moved to In Progress for a stuck worker gets no pre-merge label again, from
        any caller (ready_label after tip_tests, a pre-merge step): the labels only come off."""
        n = p['number']
        if n in self.stuck:
            want = None
        have = set(p.get('own_labels') if p.get('own_labels') is not None else p.get('labels') or ())
        add = [want] if want and want not in have else []
        rm = [l for l in (MERGE_READY, PRE_MERGING) if l != want and l in have] if drop else []
        for op, names in (('add', add), ('remove', rm)):
            if not names:
                continue
            if self.dry:
                self.change(f"#{n} would {op} label {', '.join(names)}")
                continue
            err = label_write(n, op, names)
            if err and op == 'remove' and harmless.reason(err, ['label', 'remove']):
                err = None  # tangentswarm #177 (#206): the label is gone already: done
            if err:
                self.note(f"#{n}: label {op} {', '.join(names)} failed: {err}")
                continue
            have = (have | set(names)) if op == 'add' else (have - set(names))
            self.change(f"#{n} label {op} {', '.join(names)}")
        p['own_labels'] = sorted(have)

    def vn_worker(self, p, rec):
        """Send the PR's worker the preview-branch conflict relay, once per build (the preview
        branch, its seed = future main, and a bad tip; tangentswarm #172: the name is reused). give_worker with priority: no rework-slot wait (slots.conflict_capacity is the
        only limit); a PR with no worktree gets a worker start (start_worker). The card stays
        in Ready (label pre-merging): it keeps its place in the order. NEEDS_WORKER when no
        worker takes it; the next pass tries again."""
        n = p['number']
        if n in self.stuck:  # tangentswarm #207: moved to In Progress this pass; its relay is queued
            self.blocked.pop(n, None)
            return False
        token = (rec.get('vbranch') + f"#{str(rec.get('seed') or '')[:12]}"
                 + (f"@{rec['bad_tip']}" if rec.get('bad_tip') else ''))
        if rec.get('relayed') == token:
            return True
        fx = load_fixes().get(str(n)) or {}
        if p.get('head') and fx.get('conflict_head') == p.get('head'):
            # tangentswarm #153 item 2: its head conflicts with main and is fixed in place; a
            # pre-merge relay is pointless until the head merges with main (only the fix goes out)
            self.note(f"#{n}: its head {str(p.get('head'))[:8]} is fixed in place for a conflict with main: no "
                      f"pre-merge relay for {rec['vbranch']}")
            return False
        # tangentswarm #151: the preview branch is for a Ready PR only. tangentswarm #209 (Michal,
        # through MethBot on PR #229): pre-staging also gives it to Human Review and Merging PRs
        # (vn_cols), so they stay current with main and keep their place
        if p.get('col') and p['col'] not in self.vn_cols:
            self.note(f"#{n} is in {p['col']}, not Ready: no pre-merge relay for {rec['vbranch']}")
            return False
        text = vn_text(n, p.get('branch') or '', rec, col=p.get('col'))
        if self.dry:
            self.change(f"#{n} would give its worker the pre-merge conflict on {rec['vbranch']}")
            return False
        relay_path = RELAY_DIR / f"relay-{n}-premerge.md"
        from . import slots
        dropped = slots.one_conflict_relay(n, relay_path)  # tangentswarm #151: never both relays
        if dropped:
            self.note(f"#{n}: {Path(relay_path).name} replaces the waiting relay {', '.join(dropped)}")
        try:
            relay_path.write_text(text + '\n')
        except OSError:
            pass
        rc, said = self.give_worker(n, text, priority=True)
        if rc != 0 and said.startswith(STUCK) and p.get('col', board.READY) != board.READY:
            # tangentswarm #209: a Human Review or Merging PR keeps its place: the relay waits for
            # a Claude in the revive queue, and the card is not moved
            slots.queue_revive(n, text, why=said, branch=pr_branch(p), relay=str(relay_path))
            rc, said = 0, f"its worker is stuck; the relay waits for a Claude ({said[:120]}); the card stays in {p['col']}"
        elif rc != 0 and said.startswith(STUCK):
            self.stuck_worker(p, text, relay_path, said)
            return False
        if rc != 0 and no_worker(said):
            said = self.start_worker(p, relay_path, said)
        if rc != 0:
            self.note(f"NEEDS_WORKER #{n}: its pre-merge on {rec['vbranch']} conflicts; no worker took the relay "
                      f"({said}); the next pass tries again")
            return False
        with premerge_update() as recs:  # only the record of this build (a newer one may exist)
            if same_build(recs.get(str(n)), rec):
                recs[str(n)]['relayed'] = token
        rec['relayed'] = token
        self.change(f"#{n}: worker assigned to resolve {rec['vbranch']} ({said})")
        return True

    def merge_work(self, n, tip, label):
        """swarm-flow merge-work: the one safe staging merge for a hand step (a preview tip)."""
        with self.g['ScratchRepo']() as scratch:
            scratch.ensure(tip)
            merged, why = self.merge_into_work(scratch, n, tip, label)
        if merged is None:
            self.out(f"refused: {why}. {WORK} is unchanged.")
            return 1
        if why:
            self.out(f"#{n} {label} {tip[:8]} is already in {WORK} {merged[:8]}: nothing to push")
            return 0
        self.out(f"{'would push' if self.dry else 'pushed'} {WORK} {merged[:8]}: #{n} {label} {tip[:8]}")
        return 0

    # -- 3. advance -----------------------------------------------------------
    def unserved(self, d, full=None):
        """'' when the priority staging site serves pull d (or the PR changes no served file),
        else the sites that lag. File reads and one cached PR read (the changed paths)."""
        from . import advance, gatechecks
        files = ((full or self.g['fetch'](d['pr'])).get('files') or {}).get('nodes') or []
        if not any(gatechecks.SERVED_RE.search(f.get('path') or '') for f in files):
            return ''
        lag = advance.lagging(self.g, d, now=self.now)
        frozen = gatechecks.frozen_sites()  # tangentswarm #1055: only when every site is frozen
        return '; '.join(f"{h} ({(x or '-')[:8]}{', frozen in the config' if frozen & {k, h} else ''})"
                         for k, h, x, _ in lag)

    def status_hold(self, n, full, head):
        """tangentswarm #130 (option A, Michal via MethBot on PR #133): a body that says where
        the PR stands (merged into work, on staging, the sha a site serves) holds hr-gate
        --apply, and an incident is opened. The swarm never edits the body. Returns (the wait
        reason, the worker's job text), or (None, None)."""
        from .gatechecks import check_status, status_lines, status_text
        body = (full or {}).get('body') or ''
        ok, why = check_status(n, body, REPO, head=head, dry=self.dry)
        if ok:
            return None, None
        return STATUS_ROW + why, status_text(n, status_lines(body))

    def body_alert(self, n, head, age, why, worker=None):
        """tangentswarm #149 (and #146): a pull still held by the PR body template after
        BODY_ALERT_AFTER s alerts Michal (a swarmbot wake), once per PR and head. worker: the
        state of its worker now (tangentswarm #475: idle, busy, blocked on a menu, parked or
        gone), so the note does not say only that it got the job."""
        state = f" (its worker is {worker} now)" if worker else ''
        text = (f"BODY_BLOCKED #{n}: its pull has waited {age // 60} min on the PR body template "
                f"({'; '.join(why)[:200]}); its worker got the job{state}. Fix the body or the worker.")
        self.note(text)
        if self.dry:
            return
        from . import alerts
        try:
            alerts.alert(text, f"body-blocked:{n}@{head}", pr=n)
        except Exception as e:  # an alert never stops the pass
            self.note(f"#{n}: body alert failed: {type(e).__name__}: {str(e)[:120]}")

    def worker_jobs(self, n, head, jobs, p=None, again=False):
        """Give PR n's worker its open jobs [(kind, text)] while its pull waits. Each kind is
        sent once per head. When one is new, ALL open jobs go in one relay, saved to
        relay-<n>-jobs.md (Codex on PR #133): the revive queue keeps one entry per PR and a
        queued worker start keeps its first brief path, so a message that held only the
        newest job would drop the others. The relay goes through to_worker: a Claude that
        cannot take it now gets a queued revive, and a gone worktree gets a worker start
        with the relay as its brief. A refusal never just repeats every pass. again
        (tangentswarm #475): send them even when they were sent for this head (the Merging
        place resumes a parked or stalled worker with its jobs; the place keeps its own
        once-mark for that, so this is not every pass)."""
        from . import tick
        state = tick.State(tick.STATE_DIR / 'state.json')
        keys = [f"{kind}-job:{n}@{head}" for kind, _ in jobs]  # shots-job:N@H, status-job:N@H
        if not again and all(state.done(k) for k in keys):
            return
        what = ' and '.join({'shots': 'screenshot job', 'body': 'PR body job', 'status': 'status-text job'}.get(k, k)
                            for k, _ in jobs)
        if self.dry:
            self.change(f"#{n} would give its worker the {what}")
            return
        text = '\n\n'.join(t for _, t in jobs)
        relay_path = RELAY_DIR / f"relay-{n}-jobs.md"
        try:
            relay_path.write_text(text + '\n')
        except OSError:
            pass
        waiting, said = self.to_worker(p or {'number': n}, text, relay_path)
        for k in keys:
            state.mark(k)
        self.change(f"#{n} {what} " + (said if waiting else f"sent to its worker ({said})"))

    def start_worker(self, p, relay_path, why):
        """The PR has no worktree or window to resume: queue a worker start through the
        launcher (the spool op 'start': swarm-start-scoped makes the worktree and window, and
        the new Claude is told to read the relay file). Within the same limits. Returns a note."""
        from . import slots, spool
        n = p['number']
        ok, held = slots.conflict_capacity()
        if not ok:
            return f"no worker to resume ({why}) and no start: {held}"
        if any(int(r.get('pr') or 0) == n for r in spool.in_flight(('start',))) or str(n) in slots.load()['unstarted']:
            return f"no worker to resume ({why}); its worker start is already queued"
        if not slots.start_later(n, pr_branch(p), relay_path):  # Codex on PR #109: never an empty branch
            return f"no worker to resume ({why}); its branch is unknown, so no start"
        spool.submit('start', '', pr=n)
        return f"no worker to resume ({why}); queued a worker start with the relay {relay_path.name}"

    def hand_off(self, p, text, relay_path):
        """(ok, note) for mainmerge.recheck: the relay reaches the PR's Claude now, or it
        waits for a Claude (to_worker). ok is True in both cases: the card goes to In
        Progress (tangentswarm #101). Codex on PR #26: never give_worker's rc."""
        waiting, said = self.to_worker(p, text, relay_path)
        return True, said

    def to_worker(self, p, text, relay_path):
        """(waiting, note): tangentswarm #101 (Michal 2026-11-17 8:49 AM ET: drop parking).
        Give a conflicting PR's Claude its relay now. If no Claude can take it now, the
        relay is saved and waits for a Claude, and the card still goes to In Progress:
          - no rework slot or memory (revive rc 3): the revive is queued with the text, and
            the cascade runs the queue in pick order when capacity frees (slots.run_queued);
          - no worktree or window to resume: an unstarted record with the relay file as its
            brief, and the cascade's start retry starts its worker (Advance.retry_starts);
          - any other refusal: the revive stays queued, and every pass tries it again
            (Codex on PR #109: a refusal never drops the saved feedback).
        The queued record keeps the branch and the relay path, so a later "worktree is
        gone" refusal turns it into a worker start (slots.run_queued).
        waiting is False when its Claude has the relay now."""
        from . import slots
        n = p['number']
        dropped = slots.one_conflict_relay(n, relay_path)  # tangentswarm #151: never both relays
        if dropped:
            self.note(f"#{n}: {Path(relay_path).name} replaces the waiting relay {', '.join(dropped)}")
        rc, said = self.give_worker(n, text, queue=True)
        if rc == 0:
            return False, said
        branch = pr_branch(p)
        if no_worker(said):
            if slots.start_later(n, branch, relay_path):  # the start, not a revive, gives its Claude the relay
                return True, f"waiting for a Claude: a worker start with the relay {relay_path.name} is queued ({said})"
            # Codex on PR #109: no branch, so no start can be recorded: keep the revive queued;
            # run_queued tries the start again once the branch can be read. Codex on PR #415: so
            # too when a start with another brief is queued (or in flight): the relay is kept
        slots.queue_revive(n, text, why=said, branch=branch, relay=str(relay_path))
        if rc == 3:
            return True, f"waiting for a Claude: the revive is queued ({said})"
        return True, f"waiting for a Claude: the revive was refused ({said}); it stays queued and is retried"

    def give_worker(self, n, text, priority=False, queue=False):
        """(rc, last line) of slots.revive: 0 = its Claude runs and got the text. priority: a
        conflict fix for fill (tangentswarm #65): no rework-slot wait, only the hard limits.
        queue: a held revive (rc 3) is queued (slots.queue_revive)."""
        from . import slots
        lines = []
        kw = dict({'priority': True} if priority else {}, **({'queue': True} if queue else {}))
        try:
            rc = slots.revive(n, text, out=lines.append, **kw)
            said = lines[-1] if lines else f'rc={rc}'
        except Exception as e:
            rc, said = 1, f"{type(e).__name__}: {str(e)[:160]}"
        if not self.dry:  # tangentswarm #207: not ready for 10 min, or the /exit menu: stuck
            from . import stuck
            why = stuck.check(n, '' if rc == 0 else said, now=self.now())
            if why:
                said = f"{STUCK} {why} ({said})"
        return rc, said

    def stuck_worker(self, p, text, relay_path, said):
        """tangentswarm #207 (platform #733, 2026-12-05): the worker of Ready PR p is stuck
        (stuck.check), so the relay cannot reach it. The fill does not wait on it: the card
        goes to In Progress (no parking), the fix-in-place record and the pre-merge labels go,
        and the relay waits for a Claude in the revive queue (it reaches this Claude once it is
        free, or a fresh one once it exits). Michal was told by stuck.check. Next pass, the
        fill goes on to the next Ready PR."""
        from . import moves, slots
        n = p['number']
        drop_fix(n)
        self.blocked.pop(n, None)
        self.set_labels(p, None)
        slots.queue_revive(n, text, why=said, branch=pr_branch(p), relay=str(relay_path))
        board.move_card(self.g, p['item'], board.IN_PROGRESS, n=n, repo=REPO)
        moves.log_move(n, p.get('col') or board.READY, 'In Progress', p.get('head', ''),
                       note=f"stuck worker: {said}"[:120])
        p['col'] = board.IN_PROGRESS
        self.stuck.add(n)
        self.change(f"#{n} -> In Progress, STUCK_WORKER: its worker cannot take the relay; the relay "
                    f"waits for a Claude and the fill goes on to the next Ready PR ({said[:200]})")

    def fail(self, p, reason, relay=None, text=None, send=True):
        """Send a pulled PR back to its worker. tangentswarm #83: only for a real conflict
        (a PR that does not merge onto main); any other way out of the pull is leave().
        tangentswarm #101 (Michal 2026-11-17 8:49 AM ET: drop parking; this replaces the Nov
        15 rule never to move a card into a column with no worker): the card always goes to
        In Progress. Its Claude gets the relay now, or the relay waits for a Claude
        (to_worker) and the move note says so. Nothing is held, so nothing behind it in Ready
        waits. Returns True when the card moved. send=False (tangentswarm #744): its worker
        already got this relay on this head; the card moves and nothing is sent again.
        tangentswarm #826: self.relay_state says what became of the relay: 'sent' (its Claude
        has it), 'waiting' (queued or refused: not delivered) or 'skipped' (send=False)."""
        n = p['number']
        text = text or pull_fail_text(n, reason)
        if self.dry:
            self.change(f"#{n} -> In Progress (its worker gets the relay, or it waits for a Claude): {reason[:200]}")
            return False
        drop_pull(n)
        self.relay_state = 'skipped'  # tangentswarm #826: set below once the relay's fate is known
        if send:
            relay_path = RELAY_DIR / f"relay-{n}-{relay or 'gate'}.md"
            try:
                relay_path.write_text(text + '\n')
            except OSError:
                pass
            waiting, said = self.to_worker(p, text, relay_path)
        else:
            waiting, said = False, 'its worker already got this report on this head; not sent again'
        # tangentswarm #826: 'sent' only when its Claude has the relay now; a relay that waits
        # (queued, refused, cleared from the input box) never counts as delivered
        self.relay_state = 'skipped' if not send else 'waiting' if waiting else 'sent'
        board.move_card(self.g, p['item'], board.IN_PROGRESS, n=n, repo=REPO)
        from . import moves
        moves.log_move(n, p.get('col') or '?', 'In Progress', p.get('head', ''),
                       note=(('waiting for a Claude: ' if waiting else '') + reason)[:120])
        if waiting:
            self.change(f"#{n} -> In Progress, WAITING_FOR_CLAUDE: {reason[:200]} ({said})")
        else:
            self.change(f"#{n} -> In Progress: {reason[:200]} "
                        + (f"(its worker has the relay: {said})" if send else f"({said})"))
        return True

    # -- the step ---------------------------------------------------------------
    def step(self):
        """swarm-flow step: the Merging place (tangentswarm #211, #381) is the only Merging
        behavior, and the cascade runs it. There is no pull, no hr-gate --apply and no
        promote here any more."""
        self.out('the Merging place moves the cards (swarm-advance --cascade): no pull, no hr-gate --apply, no promote')
        return 0

    def status(self):
        prs, cols = self.columns()
        for key in (board.HUMAN_REVIEW, board.STAGING, board.READY):
            ps = cols.get(key, [])
            label = board.shown(key)
            self.out(f"{label} {len(ps)}: " + (', '.join(f"#{p['number']}" for p in ps) or '-'))
        pulls = load_pulls()
        for d in pulls:
            self.out(f"pull: #{d['pr']} head {d['head'][:8]} in work {str(d.get('work'))[:8]} "
                     f"since {int((self.now() - d['started']) // 60)} min")
        if not pulls:
            self.out('pull: none')
        return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-flow', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['step', 'event', 'status', 'merge-work'])
    ap.add_argument('name', nargs='?', help='webhook event name (event); PR number (merge-work)')
    ap.add_argument('tip', nargs='?', help='merge-work: the commit to merge into work (a preview tip)')
    ap.add_argument('--label', default='', help='merge-work: branch name for the message')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'status':
            return Flow().status()
        if a.cmd == 'merge-work':
            if not (a.name or '').isdigit() or not a.tip:
                ap.error('merge-work needs a PR number and a tip commit')
            if a.dry_run:
                return Flow(dry_run=True).merge_work(int(a.name), a.tip, a.label or 'tip')
            with gatelock.gate_lock(f'swarm-flow merge-work #{a.name}'):
                return Flow().merge_work(int(a.name), a.tip, a.label or 'tip')
        if a.cmd == 'event':
            payload = json.load(sys.stdin)
            if not event_wants_step(a.name or '', payload):
                print(f"skip: {a.name} {payload.get('action')} does not change the flow")
                return 0
        if a.dry_run:
            return Flow(dry_run=True).step()
        with gatelock.gate_lock('swarm-flow step'):
            return Flow().step()
    except gatelock.Busy as e:
        print(f"busy: {e}")
        return gatelock.EXIT_BUSY
    except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
        print(f"swarm-flow error: {e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
