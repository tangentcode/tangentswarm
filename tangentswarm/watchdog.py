"""swarm-watch: the swarm's watchdog in swarm-promoted (tangentswarm #40), no LLM.

It replaces the deleted LLM Auto Review watchdog and agent stall scan. Once a minute (a
thread of the swarm-promoted daemon):

  - the pane watcher (tangentswarm.panewatch): capture, compare, classify, act
  - a new Needs Input card (any board) wakes swarmbot (item 4c; never MethBot: tangentswarm #19)
  - a card in In Progress whose worker stopped by itself (a blocked action, a question, a wait,
    or no reason) is resumed or moved to Needs Input or Blocked, and SwarmBot is told
    (tangentswarm #928, tangentswarm.selfparked)
  - Merging holds PRs with no promote result for PROMOTE_GRACE: one alert (a swarmbot wake)
    with the Merging place's last note for each such PR and a suggested fix (item 4a;
    tangentswarm #443: the clock restarts at each place pass that checked the PR). tangentswarm
    #477: a PR that the place holds is stalled only when its place record (step or note) did
    not change for the step's limit plus PROMOTE_GRACE; a test run, a staging deploy or a
    gate wait is normal work. The alert names what the place waits for. tangentswarm
    #210: Human Review has no target, so an empty Human Review is not a stall by itself
  - hung test or automation processes in worker worktrees are killed, and swarmbot is
    woken to diagnose with the process facts and the pane capture (item 4d)
  - a test-slot lease older than its max whose owner pane is gone is released: its job is
    killed, swarmbot is woken and one incident is filed (tangentswarm #405, testslot.sweep)
  - the processes that a dead worker left in its scope in swarm-workers.slice are killed
    (tangentswarm #552, scopereap.sweep): a scope whose launcher is gone, with no agent in it
Every CODEX_EVERY s: a PR in Auto Review whose "@codex review" got no Codex answer for
CODEX_SILENT s, or got a usage-limit answer, is a Codex outage: ONE alert per outage (item 3).
An alert is alerts.alert(): a swarmbot wake and an events DB row, never a MethBot POST.
Every SWEEP_EVERY s (item 6): issue cards with no PR in a PR column go to Backlog, but a plan
issue that only groups child issues stays (tangentswarm #982, umbrella.py); a Done
PR that is not merged into main leaves Done (open or merged elsewhere: In Progress; closed
without a merge: Canceled); a PR with only its Start commit that an answer closes without
merging, and that has no live worker, is closed (tangentswarm #991, closeanswer.sweep_prs).
The column sweep (tangentswarm.colsweep, #265) puts every board's
cards that sit in a wrong column (an issue in Parked or Done, a PR in Discuss) in a valid one. A merged PR is on main when its merge commit is on main, never
by its head: a squash merge leaves the head off main (tangentswarm #213).
The sanity check (tangentswarm.sanity, #43) runs at startup, on a board change (a webhook
projects_v2_item poke, or a changed Project 4 snapshot), once an hour as a backstop, and
again when a finding's grace ends: no polling of its own.
At startup and every sitting.EVERY s (tangentswarm #182): one combined report of the cards
that sit too long in Needs Input, Triage, Discuss or Human Review (tangentswarm.sitting).
At startup and every autosit.EVERY s (tangentswarm #200): a PR that sits in Auto Review too long
gets a queued MinBot re-check and one combined report to Michal (tangentswarm.autosit).

    swarm-watch --once [--dry-run]    one pass (all checks) and exit
    swarm-watch --panes               the latest capture of every pane, with its class
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import board, fetchretry, localcfg

HOME = Path.home()
REPO = localcfg.MAIN_REPO
PLATFORM_GIT = localcfg.MAIN_CLONE
CODEX_EVERY = int(os.environ.get('SWARM_CODEX_CHECK', '300'))
CODEX_SILENT = int(os.environ.get('SWARM_CODEX_SILENT', '1800'))
SWEEP_EVERY = int(os.environ.get('SWARM_SWEEP_EVERY', '3600'))
RUNS_EVERY = int(os.environ.get('SWARM_RUNS_EVERY', '900'))  # tangentswarm #322: the failed-run pass
PROMOTE_GRACE = int(os.environ.get('SWARM_PROMOTE_GRACE', '600'))
SNAP_AGE = int(os.environ.get('SWARM_WATCH_SNAP_AGE', '120'))
CODEX = 'chatgpt-codex-connector'
# tangentswarm #568: when the slow passes with whole-board reads last ran (the sweep with the
# column sweep, sitting, auto-review-sitting). swarm-promoted is started again after each
# deploy (about every 8 minutes on a busy day), and each start ran all three at once: about
# 80 GraphQL points a start. With this file a new start runs a pass only when it is due.
SCHEDULE = Path(os.environ.get('SWARM_WATCH_SCHEDULE',
                               str(HOME / '.local' / 'state' / 'swarm-flow' / 'watch-schedule.json')))
SLOW_PASSES = ('sweep', 'sitting', 'autosit')


def _schedule(path):
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def last_runs(path, now=None):
    """{pass name: epoch s of its last run that ended with no error} from the schedule file.
    A time that is not a number, or that is later than now (a clock that went back), is left
    out: that pass runs at once."""
    now = time.time() if now is None else now
    return {k: float(v) for k, v in _schedule(path).items()
            if k in SLOW_PASSES and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= now}


def note_run(path, name, t):
    """Record that pass `name` ran with no error at time t. One flock across the read, the
    change and the write (AGENTS.md class 2: two daemons, or the daemon and swarm-watch); the
    write is a temp file and a rename. An older t never replaces a newer one (class 5).
    Returns True when the file holds t or a newer time. Never raises."""
    import fcntl
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(f'{path}.lock', 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                d = _schedule(path)
                old = d.get(name)
                if not isinstance(old, (int, float)) or isinstance(old, bool) or old < t:
                    d[name] = t
                    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
                    tmp.write_text(json.dumps(d, sort_keys=True))
                    os.replace(tmp, path)
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
        return True
    except OSError:
        return False
LIMIT_RE = re.compile(r'usage limits?', re.I)
ISSUE_SWEEP_COLS = (board.ACTIVE, board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.READY, board.STAGING,
                    board.HUMAN_REVIEW)


def say(line):
    print(time.strftime('%H:%M:%S ') + 'watch: ' + line, flush=True)


def _ts(iso):
    try:
        return datetime.fromisoformat((iso or '').replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


# -- Codex outage (item 3) -----------------------------------------------------------------

CODEX_Q = (f'query{{{{repository(owner:"{localcfg.MAIN_OWNER}",name:"{localcfg.MAIN_NAME}"){{{{'
           'p: pullRequest(number:{n}){{headRefOid '
           'comments(last:40){{nodes{{author{{login}} body createdAt}}}} '
           'reviews(last:20){{nodes{{author{{login}} submittedAt commit{{oid}}}}}}}}}}}}')


def names_head(body, head):
    """True when a Codex comment is a result for this head: a review-state summary whose
    commit_sha is the head, or a receipt that names the head's short SHA."""
    m = re.search(r'codex-review-state:v1\s*(\{.*?\})\s*-->', body or '', re.S)
    if m:
        try:
            return (json.loads(m.group(1)).get('code_review') or {}).get('commit_sha') == head
        except ValueError:
            return False
    return bool(head) and head[:8] in (body or '')


def codex_facts(full):
    """{req, reply, limit}: the time of the latest "@codex review" by a person, whether Codex
    answered it for the CURRENT head (Codex on PR #51: a late review of an older head is no
    answer; a clean result carried to the head by the swarm is one, tangentswarm #162), and
    whether Codex sent a usage-limit notice after it (whatever head)."""
    def who(x):
        return ((x.get('author') or {}).get('login') or '')
    req = None
    for c in (full.get('comments') or {}).get('nodes') or []:
        if (c.get('body') or '').strip().lower() == '@codex review' and not who(c).endswith('[bot]'):
            t = _ts(c.get('createdAt'))
            req = max(req or t, t) if t else req
    if req is None:
        return {'req': None, 'reply': False, 'limit': False}
    from .webhook import codex_running
    head = full.get('headRefOid') or ''
    after = [c for c in (full.get('comments') or {}).get('nodes') or []
             if who(c).startswith(CODEX) and (_ts(c.get('createdAt')) or 0) > req
             and not codex_running(c.get('body'))]  # Codex on PR #51: "running" is not an answer
    reviews = [r for r in (full.get('reviews') or {}).get('nodes') or []
               if who(r).startswith(CODEX) and (_ts(r.get('submittedAt')) or 0) > req
               and (r.get('commit') or {}).get('oid') == head]
    from . import codexcarry  # tangentswarm #162: a clean result carried to the head is an answer
    return {'req': req, 'reply': bool(reviews or any(names_head(c.get('body'), head) for c in after)
                                      or codexcarry.carried(full)),
            'limit': any(LIMIT_RE.search(c.get('body') or '') for c in after)}


def codex_wait(facts, now, silent=CODEX_SILENT):
    """('limit' | 'silent', detail) for a PR whose Codex review is out, else None."""
    if facts.get('limit'):
        return 'limit', 'Codex answered with a usage-limit notice'
    if facts.get('req') and not facts.get('reply') and now - facts['req'] >= silent:
        return 'silent', f"no Codex answer for {int((now - facts['req']) // 60)} min"
    return None


def outage_update(st, found, now):
    """One alert per outage. found: {pr: (kind, detail)}. Returns the alert text when an
    outage starts, else None. An outage ends when no PR waits."""
    cur = st.data.get('codex_outage')
    if not found:
        if cur:
            st.data.pop('codex_outage', None)
            st.save()
        return None
    prs = sorted(found)
    if cur:
        cur['prs'] = prs
        return None
    st.data['codex_outage'] = {'since': now, 'prs': prs}
    st.save()
    lines = '; '.join(f"#{n}: {d}" for n, (_, d) in sorted(found.items()))
    kind = 'usage limit' if any(k == 'limit' for k, _ in found.values()) else 'no answer'
    return (f"Codex outage ({kind}): {len(prs)} PR(s) wait for a Codex review: {lines}. "
            "One alert for this outage; the next one comes after Codex answers again.")


# -- Merging PRs that do not leave (item 4a) -------------------------------------------------

FIXES = [
    (r'has no gate pass|head moved', 'run hr-gate --apply {n} (the daemon slow path runs it once per head)'),
    (r'human comment', 'answer the comment on #{n}, then hr-gate --apply {n}'),
    (r'draft', 'mark #{n} ready (gh pr ready {n})'),
    (r'stacked', 'merge the base of #{n} first, or move it onto main'),
    (r'diff against its base is empty', 'answer the Needs Input question on #{n}: close it as superseded'),
    (r'carries commits of open PR', 'land the PR that #{n} names first (tangentswarm #174)'),
    (r'conflict|merge', 'send #{n} a merge-main relay (swarm-advance --cascade does it)'),
    (r'tests? (still running|started|did not start|not read)',
     'check the test runs on the head of #{n} (gh run list): a hung or lost run holds the place'),
    (r'serve|deploy|staging', 'redeploy staging so it serves the head of #{n}'),
    (r'screenshot|template|7a|7b', 'the worker of #{n} adds the screenshots or fills in the PR body template'),
    (r'not open', '#{n} is closed: move its card out of Merging'),
]


def fix_for(n, why):
    for rx, fix in FIXES:
        if re.search(rx, why or '', re.I):
            return fix.format(n=n)
    return 'swarmbot diagnoses'


def promote_stall(hr, staging, left, since, now, grace=None, seen=None, held=None):
    """(text or None, since). hr: Human Review count (not used since tangentswarm #210: a
    Merging PR leaves for Human Review or Ready, by its label, and neither has a target);
    staging: Merging PR numbers; left: {n: why} from the last promote pass; since:
    {n: when this check first saw n in Merging} (Codex on PR #233: a clock per PR, so a PR
    that just arrived after its predecessors moved on is not reported as stalled); seen:
    {n: when the last promote pass checked n} (tangentswarm #443); held: {n: (what the place
    waits for, since when, the step's limit)} of the PRs that the Merging place holds
    (stagingplace.wait_of, tangentswarm #477: a test run, a staging deploy or a gate wait is
    normal work, so such a PR is stalled only when its place record did not change for the
    step's limit plus grace). A PR that the place does not hold is stalled after grace with
    no promote result. The text names only the stalled PRs, with a diagnosis."""
    since = {n: t for n, t in (since or {}).items() if n in staging} if isinstance(since, dict) else {}
    for n in staging:
        since.setdefault(n, now)
    stuck = stalled(staging, since, now, grace, seen, held)
    if not stuck:
        return None, since or None
    seen, held = seen or {}, held or {}
    rows = []
    for n in sorted(stuck):
        why = left.get(n) or 'no promote result (the gate lock was busy, or a GitHub limit)'
        if n in held:
            what, at, limit = held[n]
            why = (f"the Merging place waits for {what}, with no change for {int((now - stuck[n]) // 60)} min "
                   f"(the step's limit is {limit // 60} min): {left.get(n) or 'no note'}")
        elif seen.get(n):
            why = f"last promote pass {int((now - seen[n]) // 60)} min ago: {why}"
        fix = fix_for(n, left[n]) if n in left else 'check swarm-promoted (journalctl --user -u swarm-promoted)'
        rows.append(f"#{n}: {why} -> fix: {fix}")
    return (f"Merging holds {len(stuck)} PR(s) that did not move on to Human Review or Ready, with no progress "
            f"for {int((now - min(stuck.values())) // 60)} min: promote stalled. "
            + ' | '.join(rows)), since


def stalled(staging, since, now, grace=None, seen=None, held=None):
    """{n: the time its clock started} of the stalled Merging PRs (promote_stall). The clock
    of a PR that the place holds starts at the last change of its place record; of another
    PR, at its last promote pass. A time from the place (place.json) is the clock and the
    alert key by itself: a watchdog restart does not start it again (Codex on PR #482: the
    same stall got a new key and a second incident). since (this watchdog's first look) is
    the clock only when the place has no time. since must hold every PR in staging."""
    seen, held = seen or {}, held or {}
    g = PROMOTE_GRACE if grace is None else grace
    out = {}
    for n in staging:
        if n in held:
            _, at, limit = held[n]
            last, lim = at or since[n], limit + g
        else:
            last, lim = seen.get(n) or since[n], g
        if now - last >= lim:
            out[n] = last
    return out


def place_results(staging, result=None):
    """({n: when the last promote pass checked n}, {n: its note}, {n: stagingplace.wait_of})
    of the Merging PRs that the Merging place holds, from its record (stagingplace.held,
    tangentswarm #443, #477). Never raises."""
    from . import stagingplace
    if result is None:
        result = stagingplace.held
    seen, notes, held = {}, {}, {}
    for n in staging:
        try:
            rec = result(n)
            wait = stagingplace.wait_of(rec) if rec else None
        except Exception:
            continue
        if not rec:
            continue
        if rec.get('checked'):
            seen[n] = rec['checked']
        if rec.get('note'):
            notes[n] = rec['note']
        held[n] = wait
    return seen, notes, held


def released(left, staging, held, now, grace=None, repo=None):
    """tangentswarm #733: the Merging PRs that the place does not hold and that it moved out of
    Merging less than grace s ago (left: stagingplace.last_left, {pr, repo, to, at}). The
    place moves a card only after its checks passed, so a board snapshot that still lists
    such a PR in Merging is behind: it is no stall. A record of another repo (keyed by
    repo, class 4), with no time or from the future, releases nothing."""
    g = PROMOTE_GRACE if grace is None else grace
    if not isinstance(left, dict) or left.get('repo') != (repo or REPO):
        return set()
    n, at = left.get('pr'), left.get('at')
    try:
        age = now - float(at)
    except (TypeError, ValueError):
        return set()
    return {n} if n in staging and n not in (held or {}) and 0 <= age < g else set()


def staging_prs(snap):
    """The open PR numbers in the Merging column of a board snapshot."""
    from . import boardcache
    return [c['number'] for it, c in boardcache.open_prs(snap) if boardcache.col(it) == board.STAGING]


# -- sweeps (item 6) -------------------------------------------------------------------------

def issue_sweep(snap, hold=()):
    """[(n, item, col)] of open issue cards in a PR column that no open PR closes (hold:
    issues being launched now)."""
    from . import boardcache, slots
    taken = slots.taken_issues(snap)
    out = []
    for it, c in boardcache.open_issues(snap):
        col = boardcache.col(it)
        if col in ISSUE_SWEEP_COLS and c['number'] not in taken and c['number'] not in hold:
            out.append((c['number'], it['id'], col))
    return out


def launching_issues(st, now):
    """Issues with a launch in flight (launching, unstarted, or named in the last 10 min)."""
    hold = {int(k) for k in (st.get('launching') or {})}
    hold |= {int(r['issue']) for r in (st.get('unstarted') or {}).values() if r.get('issue')}
    hold |= {int(k) for k, t in (st.get('named') or {}).items() if now - float(t) < 600}
    return hold


CLOSED_Q = ('query($search:String!){search(query:$search,type:ISSUE,first:50){nodes{...on PullRequest{number state merged '
            'baseRefName headRefOid mergeCommit{oid} projectItems(first:10){nodes{id project{id} '
            'fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}}}}')


def done_target(state, merged, base, on_main):
    """Where a Done card goes, or None to stay: open, or merged off main -> In Progress;
    closed unmerged -> Canceled; merged into main with the merge commit not on main -> In
    Progress. on_main is about the merge commit, not the head (tangentswarm #213)."""
    if state == 'OPEN':
        return board.IN_PROGRESS
    if not merged:
        return board.CANCELED
    if base != 'main':
        return board.IN_PROGRESS
    return None if on_main in (True, None) else board.IN_PROGRESS


def merge_on_main(commit, n, git=None):
    """True/False: is the merge commit of PR n an ancestor of GitHub's main; None when it
    cannot be told. It is the merge commit, never the PR head: a squash merge puts a new
    commit on main and the head is never an ancestor (tangentswarm #213). No merge commit
    is None. Only a yes is trusted from the local origin/main: a no (or a missing object) is
    checked again after a fetch of main (Codex on PR #51: a stale origin/main sent a merged
    PR back to In Progress). A failed fetch is None: the card stays."""
    if not commit:
        return None
    def run(*args):
        return subprocess.run(['git', '-C', str(PLATFORM_GIT), *args], capture_output=True, text=True, timeout=120)
    git = git or run
    if git('merge-base', '--is-ancestor', commit, 'origin/main').returncode == 0:
        return True
    # tangentswarm #916: a fetch that lost a ref-lock race to another worktree runs again
    if fetchretry.process(lambda: git('fetch', '-q', 'origin', 'main')).returncode != 0:
        return None
    r = git('merge-base', '--is-ancestor', commit, 'origin/main')
    return r.returncode == 0 if r.returncode in (0, 1) else None


# -- the runner ------------------------------------------------------------------------------

class Watchdog:
    def __init__(self, g=None, promoter=None, dry=False, out=say, st=None, panes=None, alert=None,
                 wake=None, incident=None, move=None, kill=None, hung_sample=None, on_main=merge_on_main,
                 sitting=None, autosit=None, runs=None, colsweep=None, slot_sweep=None, place_result=None,
                 scope_sweep=None, schedule=None, now=None, place_left=None, recheck=None, selfparked=None):
        from . import alerts, hung, panewatch
        self._g, self.promoter, self.dry, self.out = g, promoter, dry, out
        self.st = st or alerts.state()
        self.alert = alert or alerts.alert
        self.wake = wake or alerts.wake_swarmbot
        self.incident = incident or (lambda *a, **k: alerts.incident(*a, st=self.st, **k))
        self.panes = panes or panewatch.PaneWatch(dry=dry, st=self.st, wake=self.wake, incident=self.incident)
        self.move = move or (lambda item, col, n=None: board.move_card(self.g, item, col, n=n, repo=REPO))
        self.kill = kill or hung.kill
        self.hung_sample = hung_sample or (lambda: hung.sample(worker_root))
        self.on_main = on_main
        self.sitting = sitting
        self.last_sitting = 0.0
        self.autosit = autosit
        self.colsweep = colsweep  # tangentswarm #265: injectable for tests
        self.slot_sweep = slot_sweep  # tangentswarm #405: testslot.sweep; injectable for tests
        self.scope_sweep = scope_sweep  # tangentswarm #552: scopereap.sweep; injectable for tests
        self.place_result = place_result  # tangentswarm #477: stagingplace.held, or a fake
        self.place_left = place_left  # tangentswarm #733: stagingplace.last_left, or a fake
        self.recheck = recheck  # tangentswarm #733: a board read again before an alert, or a fake
        self.selfparked = selfparked  # tangentswarm #928: selfparked.run, or a fake
        self.last_autosit = 0.0
        self.procs = {}
        self.stall_since = None
        self.last_codex = 0.0
        self.last_sweep = 0.0
        self.runs = runs  # the failed-run pass (tangentswarm #322); None: runalerts.sweep
        self.last_runs = 0.0
        self.last_sanity = 0.0
        self.sanity_fp = None
        self.sanity_due = None
        # tangentswarm #568: schedule (a path; the daemon gives SCHEDULE): the slow passes keep
        # their last run across a start of the daemon. None: every pass runs at the first once().
        self.schedule = schedule
        if schedule is not None:
            kept = last_runs(schedule, now)
            self.last_sweep = kept.get('sweep', 0.0)
            self.last_sitting = kept.get('sitting', 0.0)
            self.last_autosit = kept.get('autosit', 0.0)

    def ran(self, name, now, lines=()):
        """A slow pass ended with no error: keep its time for the next start (class 3: the
        outcome, not the attempt; a pass that failed, or that could not read a board (a
        "Project N not read: ..." line), runs again at the next start). A dry run did not
        do the work, so it keeps nothing."""
        if self.schedule is not None and not self.dry and not any(' not read: ' in ln for ln in lines or ()):
            note_run(self.schedule, name, now)

    @property
    def g(self):
        if self._g is None:
            if self.promoter is not None:
                self._g = self.promoter.g
            else:
                from .advance import hr_gate
                self._g = hr_gate()
        return self._g

    def step(self, name, fn, *a):
        """Run one check and log its lines. Returns True when it ended with no error."""
        try:
            for line in fn(*a) or []:
                self.out(line)
            return True
        except Exception as e:  # one check failing never stops the others
            self.out(f"{name}: {type(e).__name__}: {str(e)[:300]}")
            return False

    def once(self, now=None):
        from . import boardcache
        now = time.time() if now is None else now
        snap = boardcache.snapshot(self.g['gql'], SNAP_AGE)
        self.step('panes', self.pane_pass, snap, now)
        self.step('needs-input', self.needs_input_pass, snap)
        self.step('self-parked', self.selfparked_pass, snap, now)
        self.step('promote', self.promote_pass, snap, now)
        self.step('hung', self.hung_pass, now)
        self.step('test-slot', self.slot_pass, now)
        self.step('reap', self.reap_pass)
        if now - self.last_codex >= CODEX_EVERY:
            self.last_codex = now
            self.step('codex', self.codex_pass, snap, now)
        if now - self.last_sweep >= SWEEP_EVERY:
            self.last_sweep = now
            seen = []

            def colsweep(t):
                seen.extend(self.colsweep_pass(t) or [])
                return seen
            ok = self.step('close-answers', self.close_pass, snap)
            ok = self.step('sweep', self.sweep_pass, snap, now) and ok
            if self.step('colsweep', colsweep, now) and ok:
                self.ran('sweep', now, seen)
        if now - self.last_runs >= RUNS_EVERY:
            self.last_runs = now
            self.step('runs', self.runs_pass)
        self.step('sanity', self.sanity_tick, snap, now)
        self.step('sitting', self.sitting_tick, now)
        self.step('auto-review-sitting', self.autosit_tick, now)

    # each check returns the lines to log
    def pane_pass(self, snap, now):
        from . import boardcache
        prs = {c['headRefName']: dict(number=c['number'], col=boardcache.col(it), draft=c.get('isDraft'),
                                      head=c.get('headRefOid'))
               for it, c in boardcache.open_prs(snap)}
        return self.panes.once(prs, now)

    def needs_input_pass(self, snap):
        from . import boardcache, falsequestion, needsinput
        cards = {c['number']: c.get('title') or '' for it, c in boardcache.open_prs(snap) + boardcache.open_issues(snap)
                 if boardcache.col(it) == board.NEEDS_INPUT}
        # tangentswarm #362: only a card the snapshot shows in another column has left Needs
        # Input; one the cache dropped for a while has not. The cache drops a closed card, so a
        # close reaches needsinput from the close webhook (boardcache.apply_event).
        elsewhere = {it['content']['number'] for it in (snap.get('prs') or []) + (snap.get('issues') or [])
                     if (it.get('content') or {}).get('number') is not None
                     and ((it['content'].get('repository') or {}).get('nameWithOwner') == needsinput.REPO)
                     and (it['content'].get('state') != 'OPEN' or boardcache.col(it) != board.NEEDS_INPUT)}
        if self.dry:
            return []
        read = lambda n: needsinput.read_question(self.g['gql'], boardcache.REPO, n)  # noqa: E731
        # tangentswarm #909: a status report that was taken for a question goes back to work first
        try:
            freed, said = falsequestion.release_pass(self.g, cards, boardcache.REPO, read, elsewhere=elsewhere)
        except Exception as e:  # the questions are still routed
            freed, said = set(), [f"the false question check failed: {type(e).__name__}: {str(e)[:160]}"]
        cards = {n: t for n, t in cards.items() if n not in freed}
        elsewhere |= freed
        out = [f"woke swarmbot: #{n} is new in Needs Input"
               for n in needsinput.new_cards(self.st, cards, self.alert, titles=cards, elsewhere=elsewhere)] + said
        # tangentswarm #187: the owner bot gets the question with priority; Michal after 15 min
        return out + needsinput.route(self.st, cards, boardcache.REPO, read, escalate=self.alert,
                                      elsewhere=elsewhere)

    def selfparked_pass(self, snap, now):
        """tangentswarm #928: a card in In Progress whose worker stopped by itself: resume it, or
        move the card to Needs Input or Blocked, and tell SwarmBot."""
        from . import selfparked
        return (self.selfparked or selfparked.run)(self.g, snap, now=now, dry=self.dry)

    def promote_pass(self, snap, now):
        from . import boardcache
        cols = {}
        for it, c in boardcache.open_prs(snap):
            cols.setdefault(boardcache.col(it), []).append(c['number'])
        hr = len(cols.get(board.HUMAN_REVIEW, []))
        text, staging, seen, held = self.stall_check(hr, cols.get(board.STAGING, []), now)
        if not text:
            return []
        # tangentswarm #733: the snapshot can be up to SNAP_AGE s old, and it was taken before
        # the panes and needs-input steps. Read the board (the cache that the place's own moves
        # patch) and the place record again right before the alert (class 1): a PR that left
        # Merging since the snapshot is no stall. A failed read keeps the first answer.
        try:
            fresh = self.recheck() if self.recheck else staging_prs(boardcache.snapshot(self.g['gql'], SNAP_AGE))
        except Exception as e:
            fresh = None
            out = [f"promote: board not read again ({type(e).__name__}); the snapshot is used"]
        else:
            out = []
        if fresh is not None:
            text, staging, seen, held = self.stall_check(hr, list(fresh), now)
            if not text:
                return out
        # one alert per stall: a PR whose place record changed (or that a pass checked again)
        # and that stalls again later gets a new key (the start of its clock is in it)
        stuck = stalled(staging, self.stall_since, now, seen=seen, held=held)
        key = 'promote-stall:' + ','.join(f"{n}@{int(stuck[n])}" if (n in held or seen.get(n)) else str(n)
                                          for n in sorted(stuck))
        if self.dry:
            return out + [f"would alert swarmbot: {text}"]
        if self.alert(text, key=key, st=self.st):
            self.incident(key, 'Merging PRs do not move on', text)
            return out + [f"alerted swarmbot: {text}"]
        return out

    def stall_check(self, hr, staging, now):
        """(promote_stall text or None, the Merging PRs judged, seen, held). The place record is
        read now. A PR that the place released within PROMOTE_GRACE (released) is not judged,
        and its clock is dropped. Updates stall_since."""
        from . import stagingplace
        seen, notes, held = place_results(staging, self.place_result)
        try:
            last = (self.place_left or stagingplace.last_left)()
        except Exception:  # a record read never stops the check
            last = None
        gone = released(last, staging, held, now)
        staging = [n for n in staging if n not in gone]
        left = {**notes, **{n: why for n, _, why in (getattr(self.promoter, 'left', None) or [])}}
        text, self.stall_since = promote_stall(hr, staging, left, self.stall_since, now, seen=seen, held=held)
        return text, staging, seen, held

    def hung_pass(self, now):
        from . import hung
        self.procs = hung.track(self.procs, self.hung_sample(), now)
        out = []
        for pid, why in hung.hung(self.procs, now):
            p = self.procs.pop(pid)
            pane = next((x for x in self.panes.latest.values() if (x.get('wt') or {}).get('top') == p['cwd']), None)
            facts = dict(pid=pid, cmd=p['cmd'], cwd=p['cwd'], why=why)
            if self.dry:
                out.append(f"would kill hung pid {pid} ({p['cmd'][:80]}): {why}")
                continue
            killed = self.kill(pid)
            facts['killed'] = killed
            capture = '\n'.join(((pane or {}).get('screen') or '').rstrip('\n').split('\n')[-60:])
            what = f"hung process killed in {p['cwd']}: pid {pid} {p['cmd'][:160]} ({why})"
            self.wake(what, f"hung:{pid}:{int(p['started'])}", pr=(pane or {}).get('pr'),
                      detail=dict(facts, pane=(pane or {}).get('id'), capture=capture))
            self.incident(f"hung:{pid}:{int(p['started'])}", f"hung process in {Path(p['cwd']).name}",
                          f"{what}.\n\nPane capture:\n```\n{capture[-3000:]}\n```",
                          fix=f"The watcher killed pids {killed}; swarmbot diagnoses why it hung.")
            out.append(f"killed hung pid {pid} ({p['cmd'][:80]}): {why}; woke swarmbot to diagnose")
        return out

    def slot_pass(self, now):
        """tangentswarm #405: release a test-slot lease older than its max whose owner pane is
        gone. The wake and the incident name only a lease whose slot is free after the kill."""
        from . import testslot
        sweep = self.slot_sweep or testslot.sweep
        if self.dry:
            stale, _ = sweep(now=now, dry=True)
            return [f"would release {testslot.describe(l, now)}: past its max, owner pane gone" for l in stale]
        released, failed = sweep(now=now)
        out = []
        for lease in released:
            what = f"released {testslot.describe(lease, now)}: past its max, owner pane gone"
            key = f"test-slot:{lease.get('unit')}"
            self.wake(what, key, detail=dict(lease))
            self.incident(key, f"test slot {lease['slot']} held past its max", what + '.',
                          fix="The watchdog stopped the job's scope and its tagged processes, and the "
                              "slot is free again; swarmbot diagnoses why the job did not end.")
            out.append(what)
        for lease in failed:
            out.append(f"could not release {testslot.describe(lease, now)}: the slot is still held; next pass tries again")
        return out

    def reap_pass(self):
        """tangentswarm #552: kill what a dead worker left in its scope in swarm-workers.slice.
        A scope is logged as reaped only when no process is left in it."""
        from . import alerts, scopereap
        sweep = self.scope_sweep or scopereap.sweep
        reaped, failed = sweep(dry=self.dry)
        if self.dry:
            return [f"would reap {scopereap.describe(r)}: its worker is gone" for r in reaped]
        out = []
        for r in reaped:
            what = f"reaped {scopereap.describe(r)}: its worker is gone"
            alerts.record('reap', what, key=f"reap:{r['unit']}")
            out.append(what)
        for r in failed:
            out.append(f"could not reap {scopereap.describe(r)}: pids {r['left']} are still in the scope; "
                       "next pass tries again")
        return out

    def codex_pass(self, snap, now):
        from . import boardcache
        found = {}
        for it, c in boardcache.open_prs(snap):
            if boardcache.col(it) != board.AUTO_REVIEW:
                continue
            n = c['number']
            facts = boardcache.detail(f"codex-wait:{n}", c.get('headRefOid'), c.get('updatedAt'),
                                      lambda: codex_facts(((self.g['gql'](CODEX_Q.format(n=int(n))) or {})
                                                           .get('repository') or {}).get('p') or {}))
            w = codex_wait(facts, now)
            if w:
                found[n] = w
        if self.dry:  # Codex on PR #51: a dry run must not record the outage as announced
            import copy
            import types
            scratch = types.SimpleNamespace(data=copy.deepcopy(self.st.data), save=lambda: None)
            text = outage_update(scratch, found, now)
            return [f"would alert swarmbot: {text}"] if text else []
        text = outage_update(self.st, found, now)
        if not text:
            return []
        key = f"codex-outage:{int(now)}"
        self.alert(text, key=key, st=self.st)
        self.incident(key, 'Codex outage', text)
        return [f"alerted swarmbot: {text}"]

    def sanity_tick(self, snap, now):
        """Run the sanity check when it is due: at startup, on a board change, every
        sanity.EVERY s, or when a finding's grace (or a ticket retry) ends."""
        from . import sanity
        fp = sanity.fingerprint(snap)
        # tangentswarm #568: a board change runs the check at most once each CHANGE_GAP s (it read
        # every board again, #c030a and #3fba7, about once a minute); the change is not lost: the
        # kept fingerprint stays old, so the next tick after the gap runs it
        why = ('startup' if not self.last_sanity else
               'hourly' if now - self.last_sanity >= sanity.EVERY else
               'board change' if (fp != self.sanity_fp or sanity.poked_at() > self.last_sanity)
               and now - self.last_sanity >= sanity.CHANGE_GAP else
               'recheck' if self.sanity_due and now >= self.sanity_due else None)
        if not why:
            return []
        self.last_sanity, self.sanity_fp = now, fp
        try:
            return self.sanity_pass(snap, now, why)
        except Exception:
            from . import sanity as _s
            self.sanity_due = now + _s.RETRY  # a failed read (a GitHub limit) is tried again soon
            raise

    def sanity_pass(self, snap, now, why='run'):
        from . import sanity
        failed = {}
        found = sanity.gather(self.g, snap, now, failed=failed, record=not self.dry)
        lines, self.sanity_due = sanity.report(
            found, now, apply=not self.dry, alert=lambda text, key, pr=None: self.alert(text, key=key, pr=pr, st=self.st),
            incident=self.incident, unread=set(failed))
        lines = [f"{sanity.where(b)} read failed: {err}" for b, err in sorted(failed.items(), key=str)] + lines
        return [f"sanity ({why}): {line}" for line in lines or [f"{len(found)} finding(s), nothing new"]]

    def sitting_tick(self, now):
        """The cards that sit too long in Michal's columns (tangentswarm #182): at startup,
        then every sitting.EVERY s."""
        from . import sitting
        if self.last_sitting and now - self.last_sitting < sitting.EVERY:
            return []
        self.last_sitting = now
        if self.sitting is not None:
            lines = self.sitting(now)
        else:
            lines = [f"sitting: {ln}" for ln in sitting.run(self.g['gql'], now, apply=not self.dry)]
        self.ran('sitting', now, lines)
        return lines

    def autosit_tick(self, now):
        """The PRs that sit too long in Auto Review (tangentswarm #200): at startup, then
        every autosit.EVERY s."""
        from . import autosit
        if self.last_autosit and now - self.last_autosit < autosit.EVERY:
            return []
        self.last_autosit = now
        if self.autosit is not None:
            lines = self.autosit(now)
        else:
            lines = [f"auto-review-sitting: {ln}" for ln in autosit.run(self.g['gql'], now, apply=not self.dry)]
        self.ran('autosit', now, lines)
        return lines

    def runs_pass(self):
        """tangentswarm #322: the shared run check on each swarm-flow repo, for a run whose
        webhook event was lost. Each failed run is alerted once; a dry run reads nothing."""
        if self.dry:
            return []
        from . import runalerts
        return (self.runs or runalerts.sweep)()

    def sweep_pass(self, snap, now):
        from . import boardcache, closeanswer, covered, kept, slots, umbrella
        # tangentswarm #981: an issue that waits for the PR that keeps its work stays in Active. Read
        # before end_holds: snap is older than its moves, so an issue that it moved is left out too
        waits = {n for repo, n in kept.held() if repo == REPO}
        out = self.end_holds()
        hold = launching_issues(slots.load(), now) | waits
        links = None  # tangentswarm #988: the open PRs, read once, and only when an issue would move
        for n, item, col in issue_sweep(snap, hold):
            try:  # the snapshot can be old, and it holds only the first few issues that a PR closes
                links = links or covered.repo_links(REPO, max_age=0)
                by = links['closes'].get(covered.key(REPO, n))
            except Exception as e:  # unknown: the next sweep reads it again
                out.append(f"#{n} stays in {col}: the open PRs were not read ({type(e).__name__}: {str(e)[:160]})")
                continue
            if by:
                out.append(f"#{n} stays in {col}: open PR {', '.join(by)} closes it")
                continue
            try:  # tangentswarm #982: read now, right before the move; Backlog is the launch queue
                umbrella.check(REPO, n)
                # tangentswarm #987: its close event may be lost, or later than this sweep
                line = closeanswer.sweep_hold(self.g['gql'], None, REPO, n, item, board.DEFAULT, self.issue_to, self.dry)
                if line:
                    out.append(line)
                    continue
            except umbrella.Plan as e:
                out.append(f"#{n} stays in {col}: {e}")
                continue
            except Exception as e:  # unknown: the next sweep reads it again
                out.append(f"#{n} stays in {col}: not read ({type(e).__name__}: {str(e)[:160]})")
                continue
            # a hold that the webhook wrote since the read above (Codex on PR #984)
            ran, line = kept.unless_held(REPO, n, lambda: self.sweep_move(n, item, col, board.BACKLOG,
                                                                          'an issue card with no PR'))
            out.append(line if ran else f"#{n} stays in {col}: an open PR keeps its work")
        for it, c in boardcache.open_prs(snap):
            if boardcache.col(it) == board.DONE:
                out.append(self.sweep_move(c['number'], it['id'], board.DONE, board.IN_PROGRESS,
                                           'an open PR in Done'))
        since = time.strftime('%Y-%m-%d', time.gmtime(now - 3 * 86400))
        d = self.g['gql'](CLOSED_Q, search=f"repo:{REPO} is:pr is:closed closed:>={since}")
        for pr in ((d or {}).get('search') or {}).get('nodes') or []:
            item = next((x for x in (pr.get('projectItems') or {}).get('nodes') or []
                         if (x.get('project') or {}).get('id') == board.PROJECT_ID), None)
            if not item or board.column(item.get('fieldValueByName')) != board.DONE:
                continue
            merge = (pr.get('mergeCommit') or {}).get('oid')
            on = self.on_main(merge, pr['number']) if pr.get('merged') and pr.get('baseRefName') == 'main' \
                else None
            dest = done_target(pr['state'], pr.get('merged'), pr.get('baseRefName'), on)
            if dest:
                why = ('closed without a merge' if not pr.get('merged') else
                       f"merged into {pr.get('baseRefName')}" if pr.get('baseRefName') != 'main' else
                       f"merge commit {(merge or '-')[:8]} is not on main")
                out.append(self.sweep_move(pr['number'], item['id'], board.DONE, dest, f"a Done PR {why}"))
        return out

    def close_pass(self, snap):
        """tangentswarm #991: the PRs that an answer closes without merging and that no Stop sees again."""
        from . import closeanswer
        return closeanswer.sweep_prs(self.g, snap, self.dry)

    def issue_to(self, c, b, to):
        """The move of kept.settle and closeanswer: issue card c of board b, from the column of its last read."""
        board.move_card(self.g, c['item'], to, n=c['n'], b=b, repo=c['repo'], kind='issue', frm=c['col'],
                        expect=(c['col'],))

    def end_holds(self):
        """tangentswarm #981: the holds of every repo whose kept PR merged or closed (kept.release),
        for a webhook event that was lost. An error is a line: the sweep goes on."""
        from . import colsweep, kept
        try:
            return kept.release(self.g['gql'], self.issue_to, lambda c: colsweep.hold_test()(c), dry=self.dry)
        except Exception as e:
            return getattr(e, 'kept_lines', None) or [f"kept: {type(e).__name__}: {str(e)[:160]}"]

    def colsweep_pass(self, now):
        """tangentswarm #265: the cards of every board that sit in a column they do not
        belong in go to a valid column (tangentswarm.colsweep)."""
        if self.colsweep is not None:
            return self.colsweep(now)
        from . import colsweep
        return [f"colsweep: {ln}" for ln in colsweep.run(self.g['gql'], apply=not self.dry, g=self.g)]

    def sweep_move(self, n, item, frm, to, why):
        if self.dry:
            return f"would move #{n} {frm} -> {to} ({why})"
        self.move(item, to, n)
        from . import alerts
        alerts.record('sweep', f"#{n} {frm} -> {to}: {why}", pr=n)
        self.incident(f"sweep:{n}:{frm}:{to}", f"#{n} card in {frm}: {why}",
                      f"The sweep found #{n} in {frm}: {why}.", fix=f"The sweep moved the card to {to}.")
        return f"#{n} {frm} -> {to} ({why})"


def worker_root(cwd):
    """The worker worktree ~/ver/platform.<slug> that holds cwd, or None."""
    from . import slots
    p = Path((cwd or '').removesuffix(' (deleted)'))
    for q in (p, *p.parents):
        if slots.is_platform_worktree(q):
            return str(q)
    return None


def watch_pass(w, paused=None):
    """One pass of the watchdog thread. tangentswarm #551: no pass during the shared pause after
    a GitHub rate limit (ghpause): the pass starts with a board read, which would fail, so it
    would only write an error line each minute. Returns True when the pass ran. Never raises."""
    try:
        if paused is None:
            from . import ghpause
            paused = ghpause.paused
        if paused():
            return False
        w.once()
        return True
    except Exception as e:
        say(f"error: {type(e).__name__}: {e}")
        return False


def start_thread(promoter, interval=None, stop=None):
    """The watchdog in its own thread of swarm-promoted: one pass a minute."""
    from . import panewatch
    interval = interval or panewatch.INTERVAL
    stop = stop or threading.Event()
    w = Watchdog(promoter=promoter, dry=promoter.dry, schedule=SCHEDULE)  # tangentswarm #568

    def loop():
        while not stop.is_set():
            watch_pass(w)
            stop.wait(interval)
    t = threading.Thread(target=loop, name='watchdog', daemon=True)
    t.start()
    return t


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-watch', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--once', action='store_true', help='one pass of every check, then exit')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--panes', action='store_true', help='print the latest pane captures and classes')
    a = ap.parse_args(argv)
    if a.panes:
        from . import panewatch
        rep = panewatch.read_report()
        for pid, p in sorted(rep.get('panes', {}).items()):
            print(f"{pid} {p.get('window')}: {p.get('cls')} pr={p.get('pr')} "
                  f"unchanged={int(p.get('unchanged_s') or 0)}s")
        return 0
    if not a.once:
        ap.error('use --once or --panes (the loop runs in swarm-promoted)')
    w = Watchdog(dry=a.dry_run)
    w.last_codex = w.last_sweep = 0.0
    w.once()
    from . import webhook
    webhook.drain_posts()  # Codex on PR #71: the wake POST threads die with this process
    return 0


if __name__ == '__main__':
    sys.exit(main())
