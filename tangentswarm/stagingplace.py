"""The Merging place (tangentswarm #211, Michal 2026-12-05 3:02 PM ET: "it just does one at a
time"). The methodology rule is "The Staging place" (its old name: the column was
shown as Staging before tangentswarm #795).

The Merging column holds zero or one PR: the one the swarm puts on staging now. The CI
column of tangentswarm #203 is folded into it.

Entry (admit). A PR that passed the MinBot check in Auto Review does not move to Ready. It
waits for the place, on that head (note_waiting): in the Merge Queue column on a board that has
it (tangentswarm #741, board.Board.queue_col; Place.queue_sync keeps the column and the waiting
records in step), else in Auto Review. The place takes the next waiting PR only when the
Merging column is empty:
  - a PR with the `human-review` label (on the PR or on an issue it closes) may enter
    whenever the Merging column is empty;
  - a PR without the label (the AI path) enters only when no other PR without the label is
    in Merging or Ready. It leaves Ready by being merged to main or sent back; only then
    does the next one start. No pooling. tangentswarm #504: a Ready PR that the Ready sweep
    refuses (a judgment, or a wait of readysweep.HOLD_WAIT s; readysweep.released) does not
    hold the place: the next one starts, and the refused PR waits in Ready for its fix.
Queue order (tangentswarm #673, Michal 2026-12-17 7:22 PM ET: "first come first serve";
queue_key): fast-track first (board.item_fast_track), then first come first served by the
time the PR began to wait on its current head (the waiting record's since, note_waiting),
then the lowest number. A new head, or a PR that left Auto Review and came back, gets a new
since and goes to the back. A PR with the label does not wait for a PR without it.
tangentswarm #781: a manual order set in the Merge Queue modal of the status page
(queueorder.order_of) goes first: a listed PR goes before every PR that is not listed, in the
list's order, even before a fast-track PR. Cancel in that modal (Place.cancel) sends the PR in
Merging back to the queue, at the back, marked canceled, and the next PR starts.

The steps for the one PR in Merging, under the shared lock, one check per cascade pass (no
waits in the lock):
  1. tests   The Linux test workflows (TESTS) on the exact head: a manual run (gh workflow
             run on the PR branch), judged by the head SHA of the run. A workflow whose
             pull_request path filters skip every changed file does not apply and does not
             block (a workflow with no pull_request trigger: its push path filters,
             tangentswarm #531). Every workflow that applies must end in success: a skipped
             run is not a pass. Red: the card goes to In Progress, with one comment that names
             the failed job and has the end of the failing log (failed_log).
  2. deploy  Pre-staging: a new staging tree, built from scratch: main, then each Human Review
             and Ready head (pick order), then this head (build_tree). It goes to the
             staging branch (work) as a fast-forward commit with that tree, so a PR that was
             sent back is not in staging any more (Codex on PR #235). The push redeploys
             staging. A conflict of this head sends the card to In Progress. A PR with the
             `blocked` label is left out of the tree and of row 9 in step 4, with a log line
             (tangentswarm #1032), so a held PR cannot refuse the PR it waits on.
  3. served  Wait until the staging site serves the head. With pre-staging on (#209), the
             push in step 2 goes through Flow.push_work, which pushes only a tree that passed
             the smoke test; a refused push holds the place (TIMEOUT), and swarm-prestaging
             sends back the PR that breaks it. place_smoke is an extra check for tests.
  4. gate    hr-gate's rows on the same head. A pass moves the card out at once: with the
             label to Human Review, without it to Ready. A hard failure sends the card to
             In Progress with the reason. A wait (CI, served, screenshots, body) holds; a
             wait that is not a worker job fails after TIMEOUT. Worker jobs only (tangentswarm
             #475): the worker keeps running (parking.hold_reason), and with no new head and no
             body change it is resumed with its jobs (JOB_RECHECK, JOB_WAIT); after JOB_TIMEOUT
             the PR goes to In Progress with its jobs, and Michal gets one stall notice.
             A failed work Redeploy (tangentswarm #602): when the gate waits because the
             latest work Redeploy run failed, the place reruns its failed jobs once (gh run
             rerun --failed) and holds. When the rerun fails too, the card goes to In Progress
             at once with the failed job and the end of its log, not after TIMEOUT.
tangentswarm #467 (platform #783): a PR that closes no issue never takes the place. The
MinBot check sends it back to its worker before it waits; the place reads the PR again at
entry (no_entry) and in the gate step, and sends such a PR back to In Progress. The next
waiting PR may enter in the same pass. tangentswarm #576: a Dependabot PR needs no closing
issue (Place.closing_problem reads the author by REST, because hr-gate's fetch has none).
A new head in Merging sends the card back to Auto Review (Codex and the MinBot check must see
the new head). When the PR leaves, the next waiting PR starts in the same pass.

Pre-Merge (tangentswarm #795, Michal 2026-12-20 2:55 PM ET: "a lot of these checks could be done
on many tickets at once, and then we only put them into the queue ... if they pass all the
checks"). On a board with the Pre-Merge column (board.Board.pre_merge), a PR that passed the
MinBot check goes to Pre-Merge (note_premerge), not to Merge Queue. Each pass checks every
Pre-Merge PR (Place.premerge), so many PRs are checked at once, not one at a time: hr-gate's
rows on its head, without the rows that need the shared staging deploy or the PRs ahead
(PREMERGE_SKIP: 6 served, 9 stack-clean), and the body status text (#130). A pass moves the
card to Merge Queue: its waiting record starts there, so the queue order (queue_key) counts
from the time it entered the queue. A hard failure sends it to In Progress. A wait on worker
jobs (7a screenshots from a local run of the real app, 7b body, status text) relays the jobs
and has the same job clocks as the place (JOB_RECHECK, JOB_WAIT, JOB_TIMEOUT); any other wait
fails after TIMEOUT. A new head goes back to Auto Review. The single-slot step (shown as
Merging) runs only what depends on main or on other PRs: the local tests on the head merged
onto main (localtests.merge_main), the pre-staging deploy and its served check, and the full
gate again (rows 8 and 9, a new head, a draft, the closing link may have changed while the PR
waited).

A GitHub rate limit (tangentswarm #520, platform #913). The GraphQL quota and the REST quota are
not the same. So the reads of the entry and of the tests step fall back to REST when GraphQL is
limited (rest_pr, rest_files): a PR that enters during the limit gets its tests started at once.
The gate step needs GraphQL (hr-gate's rows). A pass that a rate limit stops saves its progress,
and its PR is kept in the skipped-promote queue (tangentswarm.limitq), on disk: the daemon runs
the pass again as soon as the limit is over. A pass that ran to its end clears the queue.

The place is the only Merging behavior (tangentswarm #381, Michal 2026-12-07: "I don't even
want it to be a flag. I want this to be the behavior."). There is no switch and no old fill.
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import board, boards, gatechecks, proc
from .runners import TEST_RULE  # tangentswarm #746

LABEL = board.HUMAN_REVIEW_LABEL
# tangentswarm #494: web.yml (the web unit tests) gates the merge too, as rs and mna do.
TESTS = tuple(os.environ.get('SWARM_STAGING_TESTS', 'rs.yml mna.yml web.yml').split())
TIMEOUT = int(os.environ.get('SWARM_PLACE_TIMEOUT', str(90 * 60)))
START_LATE = int(os.environ.get('SWARM_PLACE_START_LATE', str(20 * 60)))  # a dispatched run never seen
PATH = Path(os.environ.get('SWARM_PLACE_STATE',
                           str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'place.json')))
OK = ('success',)
# tangentswarm #531: a red test run goes back to its worker with the end of the failing log
RED = ('failure', 'timed_out')  # a run that ran and failed has a failing log; a skipped or cancelled one has none
LOG_LINES = int(os.environ.get('SWARM_CI_LOG_LINES', '40'))
LOG_WIDTH = int(os.environ.get('SWARM_CI_LOG_WIDTH', '300'))
# the worker's relay is one line of at most slots.FEEDBACK_MAX chars: it gets only this many
# chars of the end of the log; the PR comment has all LOG_LINES lines
LOG_RELAY = int(os.environ.get('SWARM_CI_LOG_RELAY', '1500'))
# tangentswarm #602: the work Redeploy run (hr-gate row 6 reads the same one)
REDEPLOY_WF = os.environ.get('SWARM_REDEPLOY_WORKFLOW', 'redeploy.yml')
REDEPLOY_BRANCH = os.environ.get('SWARM_REDEPLOY_BRANCH', 'work')
# Codex on PR #603: how long the gate TIMEOUT waits for a rerun that the place started
REDEPLOY_WAIT = int(os.environ.get('SWARM_REDEPLOY_WAIT', str(30 * 60)))
RERUNNING = 'rerunning'  # Place.redeploy: the place's own rerun is not done yet
REDEPLOY_KEEP = int(os.environ.get('SWARM_REDEPLOY_KEEP', str(7 * 86400)))  # how long a rerun record is kept
# tangentswarm #744: how long the record of a failure relay is kept (place.json 'relayed')
RELAY_KEEP = int(os.environ.get('SWARM_PLACE_RELAY_KEEP', str(14 * 86400)))
RELAY_SIGS = 50  # the most reason signatures kept for one PR head
FILES_READ = 100  # hr-gate reads files(first:100): a list this long may be cut
SKIP = 'skip'  # Place.no_entry: the admitted PR does not enter, and nothing is sent back
HOLD = 'hold: '  # Place.prestage: the push was refused; the place waits (it is not a conflict)
# the daemon's backstop: a cascade at least this often while the place holds or a PR waits
EVERY = int(os.environ.get('SWARM_PLACE_EVERY', '300'))
# tangentswarm #795: a Pre-Merge PR is checked again at most this often (s), so that many PRs in
# Pre-Merge do not spend the GraphQL quota on every cascade pass.
PREMERGE_EVERY = int(os.environ.get('SWARM_PREMERGE_EVERY', '60'))
PREMERGE_SKIP = ('6 ', '9 ')  # hr-gate rows that Pre-Merge leaves to the single slot
# tangentswarm #475 (platform #864 held the place 15 hours on worker jobs): the progress limit of
# a gate that waits on worker jobs only. No new head and no PR body change for JOB_RECHECK s: a
# parked or gone worker is resumed with its jobs; for JOB_WAIT s: the worker is checked and
# resumed with its jobs; for JOB_TIMEOUT s: the PR leaves the place for In Progress with its
# jobs, the next PR takes the place, and Michal gets one stall notice.
JOB_RECHECK = int(os.environ.get('SWARM_PLACE_JOB_RECHECK', str(5 * 60)))
JOB_WAIT = int(os.environ.get('SWARM_PLACE_JOB_WAIT', str(20 * 60)))
JOB_TIMEOUT = int(os.environ.get('SWARM_PLACE_JOB_TIMEOUT', str(60 * 60)))


# -- labels and admission (pure) ----------------------------------------------------------

def tagged(p, gql=None):
    """True if card p or an issue it closes, in any repo, has the human-review label (the one
    rule of tangentswarm #210, read through boards.review_route, #242)."""
    return destination(p, gql) == board.HUMAN_REVIEW


def destination(p, gql=None):
    """The column a PR goes to when it passes the place (boards.review_route: #210, #242)."""
    return boards.review_route(gql, p)


def admit(cols, waiting, active=None, gql=None, released=None, queue=board.AUTO_REVIEW, order=None):
    """(card, why) of the next PR to take into the Merging place, or (None, why not).
    cols: {column: [cards]}. waiting: {str(n): {head, since}} of the PRs that passed the
    MinBot check on that head. queue (tangentswarm #741): the column they wait in, Merge Queue
    on a board that has it (board.Board.queue_col), else Auto Review. active: the active fast-track ticket
    (board.item_fast_track). Order: queue_key (first come first served, #673).
    released (tangentswarm #504): card -> why that Ready PR does not hold the place (the Ready
    sweep refuses it: readysweep.released), or ''. None: every Ready PR holds. A released
    that raises holds too. order (tangentswarm #781): the manual order (queueorder.order_of),
    or None."""
    st = cols.get(board.STAGING) or []
    if st:
        return None, 'the Merging place holds ' + ', '.join(f"#{_n(p)}" for p in st)
    ai, free = [], []
    for p in cols.get(board.READY) or []:
        if not isinstance(p, dict) or tagged(p, gql):
            continue
        try:
            why = released(p) if released else ''
        except Exception:
            why = ''
        (free if why else ai).append(p)
    cands = [p for p in cols.get(queue) or []
             if isinstance(p, dict) and not p.get('draft')
             and (waiting.get(str(p['number'])) or {}).get('head') == p.get('head')]
    if not cands:
        return None, f'no {queue} PR waits for the place'
    held = []
    for p in sorted(cands, key=lambda q: queue_key(q, waiting, active, order)):
        if tagged(p, gql):
            return p, f"#{p['number']} has the {LABEL} label and the place is empty"
        if not ai and free:  # tangentswarm #504
            return p, (f"#{p['number']} takes the AI path: " + ', '.join(f"#{q['number']}" for q in free)
                       + ' in Ready do(es) not hold the place (the Ready sweep refuses it)')
        if not ai:
            return p, f"#{p['number']} takes the AI path: no other PR without the label is in Merging or Ready"
        held.append(p['number'])
    return None, (', '.join(f"#{n}" for n in held) + ' wait(s) for '
                  + ', '.join(f"#{p['number']}" for p in ai) + ' in Ready to merge to main or go back')


def queue_key(p, waiting, active=None, order=None):
    """The admission order of the waiting PRs (tangentswarm #673): (1) fast-track first
    (board.item_fast_track); (2) the earliest since of the waiting record (the MinBot pass on
    the current head), a record with no valid since after every one that has one; (3) the
    lowest number. tangentswarm #781: order, the manual order of the Merge Queue modal
    (queueorder.order_of), goes before all of that: a PR in the list goes first, in the
    list's order, also before a fast-track PR that is not in the list."""
    if order and p['number'] in order:
        return (0, order.index(p['number']))
    since = (waiting.get(str(p['number'])) or {}).get('since')
    try:
        since = int(since)
    except (TypeError, ValueError):
        since = None
    return (1, 0 if board.item_fast_track(p, active) else 1,
            0 if since is not None else 1, since or 0, p['number'])


def _n(p):
    return p['number'] if isinstance(p, dict) else p


# -- path filters (pure) ------------------------------------------------------------------

def glob_re(pat):
    """A GitHub Actions path filter pattern as a regex: ** any path, * no slash, ? one char."""
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith('**', i):
            i += 2
            if pat.startswith('/', i):  # "**/" also matches no directory
                out.append('(?:.*/)?')
                i += 1
            else:
                out.append('.*')
            continue
        out.append('[^/]*' if c == '*' else '[^/]' if c == '?' else re.escape(c))
        i += 1
    return re.compile('^' + ''.join(out) + '$')


def _match(patterns, path):
    """GitHub order: the last pattern that matches decides; a !pattern excludes."""
    hit = False
    for pat in patterns:
        neg = pat.startswith('!')
        if glob_re(pat[1:] if neg else pat).match(path):
            hit = not neg
    return hit


def applies(doc, files):
    """True if the workflow (doc: the parsed YAML) runs for a PR that changes files. Its
    pull_request path filters count. tangentswarm #531: a workflow with no pull_request
    trigger (the swarm starts it by hand, so a push to a PR branch runs nothing) is judged by
    its push path filters, as hr-gate row 5 does; before, such a workflow always applied, so
    a docs-only PR ran every test workflow. No trigger of the two, or no filter, applies. A
    `paths` filter applies when a file matches; `paths-ignore` when a file is not ignored."""
    on = (doc or {}).get('on', (doc or {}).get(True)) if isinstance(doc, dict) else None
    if not isinstance(on, dict):
        return True
    pr = on.get('pull_request') if 'pull_request' in on else on.get('push')
    if not isinstance(pr, dict):
        return True
    files = list(files or ())
    if pr.get('paths'):
        return any(_match([str(x) for x in pr['paths']], f) for f in files)
    if pr.get('paths-ignore'):
        return any(not _match([str(x) for x in pr['paths-ignore']], f) for f in files)
    return True


# -- the test verdict (pure) --------------------------------------------------------------

def tests_verdict(want, runs):
    """('green', None) | ('start', [workflows]) | ('wait', why) | ('red', (workflow, run)).
    want: the workflows that apply. runs: {workflow: the newest manual run on the head, or
    None}. A completed run that did not succeed is red: a skipped run is not a pass."""
    missing = [w for w in want if not runs.get(w)]
    red = [(w, runs[w]) for w in want if runs.get(w) and runs[w].get('status') == 'completed'
           and runs[w].get('conclusion') not in OK]
    if red:
        return 'red', red[0]
    if missing:
        return 'start', missing
    running = [w for w in want if runs[w].get('status') != 'completed']
    if running:
        return 'wait', 'tests still running: ' + ', '.join(running)
    return 'green', None


# -- state --------------------------------------------------------------------------------

def load():
    try:
        d = json.loads(PATH.read_text())
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    d.setdefault('waiting', {})
    d.setdefault('premerge', {})
    d.setdefault('current', None)
    return d


def save(d):
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_name(f'{PATH.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, PATH)


def note_waiting(n, head, now=None):
    """The MinBot check passed for Auto Review PR n on head: it waits for the place."""
    d = load()
    old = d['waiting'].get(str(n)) or {}
    if old.get('head') != head:
        d['waiting'][str(n)] = {'head': head, 'since': int(now if now is not None else time.time())}
        save(d)


def note_premerge(n, head, now=None, repo=None):
    """tangentswarm #795: the MinBot check passed for PR n on head on a board with Pre-Merge: the
    Pre-Merge checks run on that head (Place.premerge)."""
    d = load()
    old = d['premerge'].get(str(n)) or {}
    if old.get('head') != head:
        d['premerge'][str(n)] = {'head': head, 'since': int(now if now is not None else time.time()),
                                 **({'repo': repo} if repo else {})}
        save(d)


def premerge_on(n, head):
    """The Pre-Merge record of PR n if its checks run on head, else None (tangentswarm #795)."""
    rec = load()['premerge'].get(str(n))
    return rec if rec and head and rec.get('head') == head else None


def occupant():
    """The record of the PR in the place ({pr, head, step, ...}), or None (the place is
    empty). swarm-promoted watches staging deploys for it."""
    return load()['current']


def job_holder():
    """tangentswarm #475: {pr, repo, branch, jobs} of the PR in the place while its gate waits on
    open worker jobs (jobs: 'shots', 'body', 'status'), else None. The park rule
    (parking.hold_reason) keeps that PR's worker running: the place waits on it."""
    hs = [h for h in job_holders() if h.pop('where') == 'place']
    return hs[0] if hs else None


def job_holders():
    """[{pr, repo, branch, jobs, where}]: the PR in the place (where 'place'), then each Pre-Merge
    PR (where 'pre-merge', tangentswarm #795), whose checks wait on open worker jobs. The park
    rule keeps each of these workers running."""
    d = load()
    out = []
    recs = [('place', d['current'] or {})] + [('pre-merge', v) for _, v in sorted(d['premerge'].items())
                                              if isinstance(v, dict)]
    for where, rec in recs:
        jobs = [str(j) for j in rec.get('jobs') or []]
        n = rec.get('pr')
        if jobs and n:
            out.append(dict(pr=n, repo=rec.get('repo') or '', branch=rec.get('branch') or '', jobs=jobs, where=where))
    return out


def worker_state(repo, n, branch):
    """tangentswarm #475: the state of PR n's worker now, in words: 'busy', 'idle', 'blocked on
    <screen>' (its /exit menu, a login, ...), 'parked' (a parked record and no Claude) or
    'gone' (no Claude and no parked record). Read from tmux, /proc and the parked records
    (livestate), never from the board. The pane is found by the repo and branch of its
    worktree."""
    from . import livestate, parking
    try:
        panes, table, sess = livestate.tmux_panes(), livestate.procs(), livestate.sessions()
    except Exception as e:  # a state read never stops the place
        return f"unknown ({type(e).__name__})"
    for p in panes:
        r, b = livestate.git_of(p['cwd'])
        if not branch or b != branch or not parking._same_repo(r, repo):
            continue
        pids = livestate.tree(table, p['pid'])
        claude = next((q for q in pids if livestate.kind(table[q]) == 'claude'), None)
        if claude is None:
            continue
        blocked = livestate.blocked_kind(livestate.capture(p['pane']) or '')
        if blocked:
            return f"blocked on {blocked.replace('_', ' ')}"
        return 'busy' if (sess.get(claude) or {}).get('status') not in (None, '', 'idle') else 'idle'
    if parking.find_of_pr(repo=repo, branch=branch):
        return 'parked'
    return 'gone'


REAL_WORKER_STATE = worker_state  # tests patch worker_state (no real tmux); this keeps the real one


def last_result(n):
    """(when, note) of the last promote pass on PR n in the place (tangentswarm #443), or
    (None, None) when the place does not hold n or no pass checked it yet."""
    cur = occupant() or {}
    if cur.get('pr') != n:
        return None, None
    return cur.get('checked'), cur.get('note')


# tangentswarm #477: what the place waits for in each step (the stall incident names it)
WAITS = {'tests': 'the test run on the head', 'deploy': 'staging to take the pre-staging push',
         'served': 'the staging deploy to serve the head', 'gate': 'the gate'}


def held(n):
    """The place record of PR n ({pr, head, step, checked, changed, note, ...}) when the place
    holds n, else None (tangentswarm #477: the watchdog reads it)."""
    cur = occupant() or {}
    return cur if cur.get('pr') == n else None


def last_left():
    """tangentswarm #733: {pr, repo, to, at} of the last PR that the place moved out of
    Merging, or None. The watchdog does not report a PR that the place released within
    PROMOTE_GRACE: a board snapshot can still list it in Merging."""
    rec = load().get('left')
    return rec if isinstance(rec, dict) else None


def wait_of(rec):
    """(what the place waits for, since when, the step's limit in s) of a place record
    (tangentswarm #477). A running test run, a staging deploy and a gate wait are normal work:
    a stall is a record that did not change (step or note) for longer than the step's limit.
    Each step fails on its own after TIMEOUT, so the limit is TIMEOUT. A gate that waits only
    on worker jobs has its own limit (tangentswarm #475): JOB_TIMEOUT from its last progress
    (job_since: a PR body change starts it again)."""
    step = rec.get('step') or 'tests'
    what = WAITS.get(step, f"step {step}")
    if step == 'gate' and rec.get('jobs_only'):
        return ('the gate, which waits on a worker job',
                rec.get('job_since') or rec.get('changed') or rec.get('checked') or rec.get('started'), JOB_TIMEOUT)
    return what, rec.get('changed') or rec.get('checked') or rec.get('started'), TIMEOUT


def backstop():
    """Why the daemon must run the cascade again soon, or None (Codex on PR #235: the cascade
    never waits, so a test run, a redeploy or a Ready PR that leaves needs a later pass)."""
    d = load()
    cur = d['current']
    if cur:
        return f"the Merging place holds #{cur.get('pr')} (step {cur.get('step', '?')})"
    if d['waiting']:
        return ', '.join(f"#{k}" for k in sorted(d['waiting'], key=int)) + ' wait(s) for the Merging place'
    if d['premerge']:  # tangentswarm #795: the Pre-Merge checks need a later pass
        return ', '.join(f"#{k}" for k in sorted(d['premerge'], key=int)) + ' run(s) the Pre-Merge checks'
    return None


def waiting_on(n, head):
    """The waiting record of PR n if it waits for the place on head, else None (tangentswarm
    #200: the Auto Review timer tells a waiting PR from a stuck one)."""
    rec = load()['waiting'].get(str(n))
    return rec if rec and head and rec.get('head') == head else None


def premerge_row(row):
    """tangentswarm #795 (Codex on PR #797): a Pre-Merge row as Pre-Merge judges it. Row 5 that
    fails only because no real Linux mna or rs run is on the head (advance.linux_left_to_place:
    skipped or absent runs) passes: the Merging step starts those tests on the exact head (step
    tests) and runs row 5 again at its gate, as the MinBot check in Auto Review does (#412).
    Without this a PR could not enter the queue before its tests ran, and its tests run only
    after the queue. A red, cancelled or running Linux job, or another failure, stays."""
    from .advance import LINUX_ROW, linux_left_to_place
    name, ok, why = row
    if not ok and name.startswith(LINUX_ROW) and linux_left_to_place(why):
        return name, True, f"left to the Merging step, which runs the Linux tests on the head ({why})"
    return row


# -- the pre-staging tree ----------------------------------------------------------------

def build_tree(scratch, main, peers, n, head):
    """(commit, skipped, why): main, then each peer (n, head) in order, then PR n at head,
    each merged in (flow.merge_commit: never a conflict marker). A peer that does not merge
    is skipped (its own pre-merge rules fix it); PR n that does not merge gives (None,
    skipped, why)."""
    from .flow import merge_commit
    cur, skipped = main, []
    for q, h in peers:
        nxt = merge_commit(scratch, cur, h, f"pre-staging: + #{q}")
        if nxt is None:
            skipped.append(q)
            continue
        cur = nxt
    why = []
    out = merge_commit(scratch, cur, head, f"pre-staging: + #{n}", why=why)
    return out, skipped, (why[0] if why else 'conflict') if out is None else None


# -- GitHub reads (the live defaults; tests pass fakes in g) -------------------------------

def workflow_doc(repo, wf, ref):
    """The parsed YAML of workflow wf at ref, or None when it cannot be read (then it applies)."""
    import yaml
    r = proc.sh('gh', 'api', '-H', 'Accept: application/vnd.github.raw',
                f'repos/{repo}/contents/.github/workflows/{wf}?ref={ref}', check=False, who='swarm-place')
    if r.returncode:
        return None
    try:
        return yaml.safe_load(r.stdout or '')
    except yaml.YAMLError:
        return None


def head_runs(repo, head, workflows):
    """{workflow: the newest workflow_dispatch run on head, or None} (each workflow's own run
    list, filtered here by head_sha: the API's head_sha filter lags, tangentswarm #186)."""
    out = {}
    for wf in workflows:
        r = proc.sh('gh', 'api', f'repos/{repo}/actions/workflows/{wf}/runs?event=workflow_dispatch&per_page=100',
                    check=False, who='swarm-place')
        if r.returncode:
            raise RuntimeError(f"runs of {wf}: {(r.stderr or r.stdout).strip()[:160]}")
        runs = [w for w in json.loads(r.stdout or '{}').get('workflow_runs') or [] if w.get('head_sha') == head]
        runs.sort(key=lambda w: (w.get('created_at') or '', w.get('id') or 0), reverse=True)
        out[wf] = runs[0] if runs else None
    return out


def _rest(path, *args):
    """The text of one REST read (gh api). A rate limit raises gqlmeter.RateLimited; any other
    failure raises RuntimeError."""
    from . import gqlmeter
    r = proc.sh('gh', 'api', path, *args, check=False, who='swarm-place')
    if r.returncode:
        err = (r.stderr or r.stdout or '').strip()
        if gqlmeter.is_rate_limit(err):
            raise gqlmeter.RateLimited(f"REST rate limit: {err[:160]}", gqlmeter.reset_time())
        raise RuntimeError(f"gh api {path}: {err[:160] or f'rc={r.returncode}'}")
    return r.stdout or ''


def rest_pr(repo, n):
    """tangentswarm #520: PR repo#n by REST, in the field names of hr-gate's fetch: number,
    state, headRefOid, headRefName, isDraft, body, and author (tangentswarm #576: the login as
    REST names it, for example dependabot[bot]). It has no closingIssuesReferences (REST does
    not give them), so readymerge.closing_problem cannot tell and the gate step decides."""
    d = json.loads(_rest(f'repos/{repo}/pulls/{int(n)}') or '{}')
    head = d.get('head') or {}
    return dict(number=d.get('number'), state='MERGED' if d.get('merged') else str(d.get('state') or '').upper(),
                headRefOid=head.get('sha') or '', headRefName=head.get('ref') or '',
                isDraft=bool(d.get('draft')), body=d.get('body') or '',
                author={'login': (d.get('user') or {}).get('login') or ''})


def rest_files(repo, n):
    """tangentswarm #520: the paths of the files that PR repo#n changes, by REST (every page).
    A renamed file counts under both names, as a path filter sees both."""
    text = _rest(f'repos/{repo}/pulls/{int(n)}/files?per_page=100', '--paginate', '--jq',
                 '.[] | .filename, (.previous_filename // empty)')
    return [line for line in text.splitlines() if line]


def failed_job(repo, run):
    """The name of the first job of run that did not succeed, or ''."""
    r = proc.sh('gh', 'api', f"repos/{repo}/actions/runs/{run.get('id')}/jobs?per_page=100",
                check=False, who='swarm-place')
    if r.returncode:
        return ''
    jobs = json.loads(r.stdout or '{}').get('jobs') or []
    bad = [j for j in jobs if j.get('status') == 'completed' and j.get('conclusion') not in OK]
    return (bad[0].get('name') or '') if bad else ''


TIMESTAMP = re.compile(r'^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?')
ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
FENCE = '`' * 3


def log_tail(text, lines=None, width=None):
    """The last lines of a `gh run view --log-failed` text, for a PR comment: the job name,
    the step name and the time stamp of each line are dropped, so are empty lines and color
    codes; a long line is cut. A code fence in the log cannot close the comment's fence."""
    lines, width = LOG_LINES if lines is None else lines, LOG_WIDTH if width is None else width
    out = []
    for line in (text or '').splitlines():
        line = ANSI.sub('', TIMESTAMP.sub('', line.rsplit('\t', 1)[-1])).rstrip().replace(FENCE, "'''")
        if line.strip():
            out.append(line[:width])
    return '\n'.join(out[-lines:]) if lines > 0 else ''


def failed_log(repo, run):
    """tangentswarm #531: the end of the log of the failed steps of workflow run `run` (by
    its id), or '' when there is none or it cannot be read. A read that fails never stops
    the send-back: the reason still names the run and its URL."""
    rid = (run or {}).get('id')
    if not rid or LOG_LINES <= 0:
        return ''
    r = proc.sh('gh', 'run', 'view', str(rid), '-R', repo, '--log-failed', check=False, who='swarm-place')
    return '' if r.returncode else log_tail(r.stdout or '')


def log_block(log):
    """The failing log as the last part of a send-back comment or relay, or ''."""
    return f"The end of the failing log:\n{FENCE}text\n{log}\n{FENCE}" if log else ''


MINUTES = re.compile(r'\b\d+ min\b')


def relay_sig(reason):
    """tangentswarm #744: the signature of a failure reason. A count of minutes waited (the
    job wait) is not part of it, so the same failure later is still the same failure."""
    return hashlib.sha256(MINUTES.sub('N min', reason or '').encode('utf-8', 'replace')).hexdigest()[:16]


def relayed_sigs(rec):
    """tangentswarm #744: the reason signatures relayed on the head of relay record rec. A
    record of the first version of #744 has one 'sig' and no 'sigs'."""
    sigs = [x for x in rec.get('sigs') or [] if isinstance(x, str)]
    return sigs + ([rec['sig']] if isinstance(rec.get('sig'), str) and rec['sig'] not in sigs else [])


def staging_relay_queued(repo, n, path=None):
    """tangentswarm #826: True when the Merging failure relay of PR n (relay-<n>-staging.md)
    still waits in the revive queue: it was refused or cleared, so its worker never got it.
    The revive queue (slots.json) holds platform workers only, keyed by the bare number
    (class 4): a PR of another repo is never matched there."""
    from . import flow, slots
    if repo != flow.REPO:
        return False
    rec = (slots.load(path).get('queued') or {}).get(str(n)) or {}
    return Path(str(rec.get('relay') or '')).name == f"relay-{n}-staging.md"


def sent_back_head(repo, n, d=None):
    """tangentswarm #826: the head on which the place last sent PR n (repo) back to In
    Progress, or None. Legacy state: a place.json of an older version has no 'sent_back'; its
    failure relay record ('relayed', written by every send-back) names the head."""
    d = load() if d is None else d
    key = f"{repo}#{n}"
    rec = (d.get('sent_back') or {}).get(key) or (d.get('relayed') or {}).get(key) or {}
    return rec.get('head') if isinstance(rec, dict) else None


def log_relay(log, width=None):
    """The failing log for the worker's relay, or '': one line (a newline in a relay would
    submit a prompt of its own) with the last LOG_RELAY chars of the log, so the relay stays
    under slots.FEEDBACK_MAX. It says that the PR comment has the whole text."""
    width = LOG_RELAY if width is None else width
    line = ' | '.join(x.strip() for x in (log or '').splitlines() if x.strip())
    if not line or width <= 0:
        return ''
    cut = '... ' if len(line) > width else ''
    return f"The end of the failing log (the PR comment has more): {cut}{line[-width:].lstrip(' |')}"


def latest_redeploy(repo):
    """tangentswarm #602: the latest Redeploy run on the work branch ({id, head_sha, status,
    conclusion, run_attempt, html_url}), or None. A failed read raises (_rest)."""
    d = json.loads(_rest(f'repos/{repo}/actions/workflows/{REDEPLOY_WF}/runs?branch={REDEPLOY_BRANCH}&per_page=1')
                   or '{}')
    runs = d.get('workflow_runs') or []
    return runs[0] if runs else None


def rerun_failed(repo, rid):
    """tangentswarm #602: rerun the failed jobs of workflow run rid. None, or why it failed."""
    r = proc.sh('gh', 'run', 'rerun', str(rid), '--failed', '-R', repo, check=False, who='swarm-place')
    return None if r.returncode == 0 else ((r.stderr or r.stdout or '').strip()[:200] or f'rc={r.returncode}')


def dispatch(repo, branch, workflows):
    from .flow import dispatch_tests
    return dispatch_tests(branch, workflows, repo=repo)


def comment(repo, n, head, body):
    """One PR comment as minbot (the swarm's GitHub App)."""
    from .advance import MINBOT
    r = proc.sh(MINBOT, '--apply', 'evidence', str(n), '--repo', repo, '--title', 'Merging place',
                '--commit', head, '--body', body, check=False, who='swarm-place')
    return None if r.returncode == 0 else ((r.stderr or r.stdout or '').strip()[:200] or f'rc={r.returncode}')


def send_back_text(n, left, reason):
    """The default relay of a PR that the Merging place sends back (Place.send_back)."""
    return (f"Coordinator: #{n} {left}: {reason}. Fix the root cause. {TEST_RULE} Then push, and "
            "report the head commit.")


# -- the driver ---------------------------------------------------------------------------

class Place:
    """One pass of the Merging place in the cascade. g: the hr-gate namespace (gql, fetch,
    evaluate, list_hr_prs, ScratchRepo); f: a flow.Flow for the staging merge, the served
    check and the worker relays. g may also carry fakes: place_runs, place_dispatch,
    place_doc, place_job, place_log, place_comment, place_smoke."""

    def __init__(self, g, f, dry_run=False, out=print, now=time.time, repo=None):
        from .advance import REPO
        self.g, self.f, self.dry, self.now = g, f, dry_run, now
        self.last_line, self.no_result = '', False

        def say(line):  # the last line is the promote result note of the pass (#443)
            self.last_line = line
            out(line)
        self.out = say
        self.repo = repo or REPO
        self.d = load()

    def _save(self):
        if not self.dry:
            save(self.d)

    def run(self, cols, active=None):
        """Advance the PR in Merging; when it leaves, take the next one in. Returns the moves
        [(n, to)] of this pass. tangentswarm #520: a pass that a rate limit stops saves its
        progress and is kept in the skipped-promote queue (limitq.note) before the error goes
        up; a pass that ran to its end drops the entries of this repo (limitq.done)."""
        from . import gqlmeter, limitq
        self.on = None  # the PR that this pass works on now
        try:
            moved = self._pass(cols, active)
        except Exception as e:
            if gqlmeter.limited(e) and not self.dry:
                self.skipped(e)
            raise
        if not self.dry:
            try:
                for rec in limitq.done(self.repo, now=self.now()):
                    self.out(f"place: {limitq.name(rec)} got the pass that a rate limit skipped "
                             f"{int(self.now() - (rec.get('at') or self.now()))}s ago")
            except OSError as e:
                self.out(f"place: skipped-promote queue not cleared: {e}")
        return moved

    def skipped(self, e):
        """tangentswarm #520: rate limit e stopped this pass. Save the progress so far (a test
        run that started, a step that passed), and keep the pass in the skipped-promote queue.
        Never raises: the rate limit error itself must reach the cascade."""
        from . import gqlmeter, limitq
        p = self.on or {}
        try:
            self._save()
            rec = limitq.note(self.repo, p.get('number') or 0, p.get('head') or '', e, now=self.now())
            self.out(f"place: {limitq.name(rec)}: the pass stopped on a rate limit; kept in the "
                     f"skipped-promote queue, due at {gqlmeter.when(rec['retry_at'])}")
        except Exception as err:
            self.out(f"place: skipped promote NOT kept: {type(err).__name__}: {str(err)[:120]}")

    def _pass(self, cols, active=None):
        cols = {k: list(v or []) for k, v in cols.items()}
        self.cols, self.active = cols, active
        moved = []
        q = self.staging_board().queue_col  # tangentswarm #741: Merge Queue, or Auto Review with no such column
        ar = {str(p['number']) for c in (board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE)
              for p in cols.get(c) or [] if isinstance(p, dict)}
        gone = [k for k in self.d['waiting'] if k not in ar]
        for k in gone:  # a PR that left Auto Review, Pre-Merge and Merge Queue waits no more
            self.d['waiting'].pop(k)
        pm = {str(p['number']) for c in (board.AUTO_REVIEW, board.PRE_MERGE)
              for p in cols.get(c) or [] if isinstance(p, dict)}
        for k in [k for k in self.d['premerge'] if k not in pm]:  # tangentswarm #795
            self.d['premerge'].pop(k)
        if not self.dry:  # tangentswarm #781: a PR that waits no more leaves the manual order
            from . import queueorder
            try:
                dropped = queueorder.prune(self.repo, self.d['waiting'])
            except Exception as e:  # the order is a preference: never stop the pass for it
                dropped = []
                self.out(f"place: manual queue order not pruned: {type(e).__name__}: {str(e)[:120]}")
            if dropped:
                self.out('place: left the manual queue order (they wait no more): '
                         + ', '.join(f"#{x}" for x in dropped))
        self.retry_stalls()
        if q == board.MERGE_QUEUE:
            moved += self.queue_sync(cols)
        if self.staging_board().pre_merge:  # tangentswarm #795: many PRs at once, before the queue
            moved += self.premerge(cols)
        moved += self.cancel(cols, q)  # tangentswarm #781: Cancel in the Merge Queue modal
        for _ in range(4):  # each failure frees the place; the next PR starts in the same pass
            st = [p for p in cols.get(board.STAGING) or [] if isinstance(p, dict)]
            if len(st) > 1:
                self.out(f"place: VIOLATED: Merging holds {len(st)} cards ("
                         + ', '.join(f"#{p['number']}" for p in st) + "); no new PR enters until one leaves")
                st = sorted(st, key=lambda q: board.pick_key(q, active))[:1]
            if st:
                p = self.on = st[0]
                if self.cancel_pending(p):  # tangentswarm #781 (Codex P1 on PR #784)
                    self.out(f"place: #{p['number']} holds: a Cancel of it waits (its move did not go "
                             "through yet); no step runs until the Cancel is done or stale")
                    break
                to = self.work(p)
                if to is None:
                    break
                moved.append((p['number'], to))
                cols[board.STAGING] = [q for q in cols.get(board.STAGING) or [] if _n(q) != p['number']]
                cols.setdefault(to, []).append(p)
                continue
            self.d['current'] = None  # the place is empty
            from . import queueorder  # tangentswarm #781: read right before the admission (class 1)
            p, why = admit(cols, self.d['waiting'], active, self.g.get('gql'), released=self.released, queue=q,
                           order=queueorder.order_of(self.repo))
            self.out(f"place: {why}")
            if p is None:
                break
            self.on = p
            why = self.no_entry(p)
            if why:  # tangentswarm #467: it never takes the place; the next waiting PR may
                self.d['waiting'].pop(str(p['number']), None)
                cols[q] = [x for x in cols.get(q) or [] if _n(x) != p['number']]
                if why != SKIP:
                    moved.append((p['number'], self.send_back(p, why, frm=q)))
                elif q == board.MERGE_QUEUE:  # tangentswarm #741: a new head is reviewed in Auto Review
                    to = self.unqueue(p, 'head moved in Merge Queue: Codex and the MinBot check must see the new head')
                    if to:
                        moved.append((p['number'], to))
                continue
            self.enter(p, q)
            moved.append((p['number'], board.STAGING))
            cols[q] = [x for x in cols.get(q) or [] if _n(x) != p['number']]
            cols.setdefault(board.STAGING, []).append(dict(p, col=board.STAGING))
        self._save()
        return moved

    def staging_board(self):
        """The staging board of the place's repo (tangentswarm #741: does it have Merge Queue)."""
        return board.for_repo(self.repo) or board.DEFAULT

    def fresh(self, p, col):
        """AGENTS.md class 1 (tangentswarm #741): True when card p is still in col at its head,
        on a fresh read of the PR right before a queue move. A failed read is False: the next
        pass tries again. g may carry a fake: place_card(repo, n) -> board.pr_card's dict."""
        try:
            read = self.g.get('place_card') or (lambda r, n: board.pr_card(self.g['gql'], r, n, self.staging_board()))
            now = read(self.repo, p['number']) or {}
        except Exception as e:
            self.out(f"place: #{p['number']} not read before the {col} move: {type(e).__name__}: {str(e)[:120]}")
            return False
        if now.get('state', 'OPEN') != 'OPEN' or now.get('col') != col or now.get('head') != p.get('head') \
                or now.get('draft'):
            self.out(f"place: #{p['number']} changed since the board read (now {now.get('col')} at "
                     f"{(now.get('head') or '')[:8]}): not moved; the next pass sees it")
            return False
        return True

    def queue_sync(self, cols):
        """tangentswarm #741: on a board with the Merge Queue column, the waiting PRs sit there.
        (1) An Auto Review PR that waits on its head (a waiting record from the MinBot pass whose
        own move failed, or from before the column existed) moves to Merge Queue. (2) A Merge
        Queue PR that does not wait on its head (a new head, a record that is gone) moves back
        to Auto Review, where Codex and the MinBot check see it again. Each move reads the card
        again first (fresh); a failed move changes nothing and the next pass tries again.
        Returns the moves [(n, to)]; cols is changed to match."""
        moved = []
        pre = self.staging_board().pre_merge
        # tangentswarm #795: (3) a Pre-Merge PR whose checks passed on its head (its waiting record
        # is written before the move) moves to Merge Queue when that move failed. (4) An Auto
        # Review PR whose Pre-Merge checks run on its head (the MinBot pass moved it to no column)
        # moves to Pre-Merge.
        for frm, keep, to, note in (
                (board.AUTO_REVIEW, 'waiting', board.MERGE_QUEUE, 'passed the MinBot check: waits for the place'),
                (board.PRE_MERGE, 'waiting', board.MERGE_QUEUE, 'passed the Pre-Merge checks: waits for the place'),
                (board.AUTO_REVIEW, 'premerge', board.PRE_MERGE, 'passed the MinBot check: the Pre-Merge checks run')):
            if (frm == board.PRE_MERGE or to == board.PRE_MERGE) and not pre:
                continue
            for p in [x for x in cols.get(frm) or [] if isinstance(x, dict)]:
                rec = self.d[keep].get(str(p['number'])) or {}
                if p.get('draft') or not p.get('head') or rec.get('head') != p.get('head'):
                    continue
                if not self.fresh(p, frm):
                    continue
                try:
                    self._move(p, to, frm, note)
                except Exception as e:
                    self.out(f"place: #{p['number']} not moved to {to}: {type(e).__name__}: {str(e)[:120]}")
                    continue
                if to == board.MERGE_QUEUE:
                    self.d['premerge'].pop(str(p['number']), None)
                moved.append((p['number'], to))
                cols[frm] = [x for x in cols.get(frm) or [] if _n(x) != p['number']]
                cols.setdefault(to, []).append(dict(p, col=to))
        for p in [x for x in cols.get(board.MERGE_QUEUE) or [] if isinstance(x, dict)]:
            rec = self.d['waiting'].get(str(p['number'])) or {}
            if p.get('head') and rec.get('head') == p.get('head'):
                continue
            to = self.unqueue(p, 'it does not wait on its head (a new head, or no MinBot pass): '
                                 'Codex and the MinBot check must see it')
            if to:
                moved.append((p['number'], to))
                cols[board.MERGE_QUEUE] = [x for x in cols.get(board.MERGE_QUEUE) or [] if _n(x) != p['number']]
                cols.setdefault(to, []).append(dict(p, col=to))
        return moved

    def cancel(self, cols, q):
        """tangentswarm #781: act on the Cancel request of the Merge Queue modal
        (queueorder.cancel_of). The request names a PR and its head. It is acted on only when
        that PR holds the place on that head, on the board read and on a fresh read of the card
        (AGENTS.md classes 1 and 5); a request that does not match is dropped. Then: the card
        goes from Merging back to the queue column q (Merge Queue, or Auto Review), its local
        test run stops (localtests.cancel), its waiting record gets a new since and the mark
        canceled, and the manual order puts it at the back (queueorder.finish_cancel). The place
        is free, so the loop of _pass starts the next waiting PR in the same pass. A failed move
        keeps the request and changes nothing else: the next pass tries again (class 3).
        Returns the moves [(n, to)]; cols is changed to match."""
        from . import localtests, queueorder
        req = queueorder.cancel_of(self.repo)
        if not req:
            return []
        n, head = req['pr'], req['head']
        cur = self.d.get('current') or {}
        p = next((x for x in cols.get(board.STAGING) or [] if isinstance(x, dict) and x.get('number') == n), None)
        if p is None or p.get('head') != head or cur.get('pr') != n or cur.get('head') != head:
            self.out(f"place: Cancel of #{n} at {head[:8]} dropped: #{n} does not hold the place on that head "
                     f"(the place holds {('#' + str(cur.get('pr')) + ' at ' + str(cur.get('head') or '')[:8]) if cur else 'nothing'})")
            if not self.dry:
                queueorder.drop_cancel(self.repo, req)
            return []
        if self.dry:
            self.out(f"place: would cancel #{n} in Merging: back to {q}, at the back of the queue")
            return []
        if not self.fresh(p, board.STAGING):
            return []  # the request stays: the next pass reads the card again
        try:
            self._move(p, q, board.STAGING, 'canceled in the Merge Queue modal: back of the queue')
        except Exception as e:
            self.out(f"place: Cancel of #{n}: not moved to {q}: {type(e).__name__}: {str(e)[:120]}; "
                     "the next pass tries again")
            return []
        now = int(self.now())
        self.d['current'] = None
        self.note_left(p, q)
        self.d['waiting'][str(n)] = {'head': head, 'since': now, 'canceled': now}
        try:
            stopped = localtests.cancel(self.repo, head, why=f'#{n} canceled in the Merge Queue modal')
        except Exception as e:
            stopped = None
            self.out(f"place: #{n} local test run not stopped: {type(e).__name__}: {str(e)[:120]}")
        if stopped:
            self.out(f"place: #{n} local test run on {head[:8]} stopped")
        waits = [x for x in cols.get(q) or [] if isinstance(x, dict) and x.get('number') != n
                 and (self.d['waiting'].get(str(x['number'])) or {}).get('head') == x.get('head')]

        def arrange(order):  # the queue as it is now, then the canceled PR last
            rest = sorted(waits, key=lambda x: queue_key(x, self.d['waiting'], self.active, order))
            return [x['number'] for x in rest] + [n]
        try:
            queueorder.finish_cancel(self.repo, req, arrange)
        except Exception as e:  # the card moved: the next pass drops the request (no PR matches)
            self.out(f"place: #{n} canceled, but the queue order was not written: {type(e).__name__}: {str(e)[:120]}")
        cols[board.STAGING] = [x for x in cols.get(board.STAGING) or [] if _n(x) != n]
        cols.setdefault(q, []).append(dict(p, col=q))
        self._save()  # the place is free and the PR waits: keep it if a later step of the pass fails
        self.out(f"place: #{n} canceled in Merging: it waits at the back of {q}; the next PR may start")
        return [(n, q)]

    def cancel_pending(self, p):
        """tangentswarm #781 (Codex P1 on PR #784): True when an open Cancel request names Merging
        card p on its head, read right before the step runs (class 1). Such a request was not
        done in this pass (its fresh read or its move failed, or it came during the pass): the
        PR must not take a step toward Ready or Human Review. It holds until the Cancel is done
        or the request is stale (dropped by cancel()). A failed read holds nothing."""
        from . import queueorder
        try:
            req = queueorder.cancel_of(self.repo)
        except Exception:
            return False
        return bool(req and req.get('pr') == p.get('number') and req.get('head') == p.get('head'))

    def unqueue(self, p, note, frm=board.MERGE_QUEUE):
        """tangentswarm #741: Merge Queue card p goes back to Auto Review; its waiting record
        goes only after the move went through. Returns Auto Review, or None (not moved).
        The card is read again first, but only its column is checked: its head moved.
        frm (tangentswarm #795): Pre-Merge too; there its Pre-Merge record tells whether it
        still waits on its head."""
        try:
            read = self.g.get('place_card') or (lambda r, n: board.pr_card(self.g['gql'], r, n, self.staging_board()))
            now = read(self.repo, p['number']) or {}
        except Exception as e:
            self.out(f"place: #{p['number']} not read before the {board.AUTO_REVIEW} move: "
                     f"{type(e).__name__}: {str(e)[:120]}")
            return None
        if now.get('state', 'OPEN') != 'OPEN' or now.get('col') != frm:
            self.out(f"place: #{p['number']} is in {now.get('col')} now, not {frm}: not moved")
            return None
        rec = self.d['waiting' if frm == board.MERGE_QUEUE else 'premerge'].get(str(p['number'])) or {}
        if now.get('head') and rec.get('head') == now.get('head') and not now.get('draft'):
            self.out(f"place: #{p['number']} waits on its head {now['head'][:8]} after all: stays in {frm}")
            return None
        try:
            self._move(dict(p, head=now.get('head') or p.get('head')), board.AUTO_REVIEW, frm, note)
        except Exception as e:
            self.out(f"place: #{p['number']} not moved to {board.AUTO_REVIEW}: {type(e).__name__}: {str(e)[:120]}")
            return None
        self.d['waiting'].pop(str(p['number']), None)
        self.d['premerge'].pop(str(p['number']), None)
        return board.AUTO_REVIEW

    # -- Pre-Merge (tangentswarm #795) ------------------------------------------------------
    def premerge(self, cols):
        """Check every Pre-Merge card (premerge_one), at most once per PREMERGE_EVERY s each,
        in one scratch repo. A card whose waiting record names its head passed already: its move
        to Merge Queue is queue_sync's. A card with no Pre-Merge record (a hand move, or a record
        that a concurrent writer lost) gets one: the checks themselves include the MinBot rows
        (3, 4), so nothing is skipped. A Pre-Merge record of an older head: the card goes back
        to Auto Review (Codex and the MinBot check must see the new head). An error on one card
        never stops the others; a rate limit stops the pass. Returns the moves [(n, to)]."""
        from . import gqlmeter
        moved, now = [], int(self.now())
        recs = self.d['premerge']
        todo = []
        for p in [x for x in cols.get(board.PRE_MERGE) or [] if isinstance(x, dict)]:
            k = str(p['number'])
            if p.get('draft') or not p.get('head'):
                continue
            if (self.d['waiting'].get(k) or {}).get('head') == p['head']:
                continue
            rec = recs.get(k)
            if rec and rec.get('head') != p['head']:
                to = self.unqueue(p, 'head moved in Pre-Merge: Codex and the MinBot check must see the new head',
                                  frm=board.PRE_MERGE)
                if to:
                    moved.append((p['number'], to))
                    cols[board.PRE_MERGE] = [x for x in cols.get(board.PRE_MERGE) or [] if _n(x) != p['number']]
                    cols.setdefault(to, []).append(dict(p, col=to))
                continue
            if not rec:
                rec = recs[k] = {'head': p['head'], 'since': now}
                self.out(f"place: #{p['number']} is in Pre-Merge with no record on {p['head'][:8]}: its checks start now")
            if now - int(rec.get('checked') or 0) < PREMERGE_EVERY:
                continue
            todo.append((p, rec))
        if not todo:
            return moved
        with self.g['ScratchRepo']() as scratch:
            for p, rec in todo:
                self.on = p
                try:
                    to = self.premerge_one(p, rec, scratch)
                except Exception as e:
                    if gqlmeter.limited(e):
                        raise
                    self.out(f"place: #{p['number']} Pre-Merge check stopped: {type(e).__name__}: {str(e)[:160]}")
                    continue
                if to:
                    moved.append((p['number'], to))
                    cols[board.PRE_MERGE] = [x for x in cols.get(board.PRE_MERGE) or [] if _n(x) != p['number']]
                    cols.setdefault(to, []).append(dict(p, col=to))
        self.on = None
        return moved

    def premerge_one(self, p, rec, scratch):
        """The Pre-Merge checks of card p on its head (tangentswarm #795): the PR is read again
        (AGENTS.md class 1); hr-gate's rows but PREMERGE_SKIP, row 8 as the place reads it, and
        the body status text (#130). Returns the column p left for, or None (it stays)."""
        from .flow import WORKER_JOB_ROWS, gate_verdict, worker_job_list
        n, head = p['number'], p['head']
        k, now = str(n), int(self.now())
        full = self.g['fetch'](n, refresh=True) or {}
        if full.get('state', 'OPEN') != 'OPEN':
            return None
        cur = full.get('headRefOid') or head
        if cur != head:
            return self.unqueue(dict(p, head=cur), f"head moved in Pre-Merge ({head[:8]} -> {cur[:8]}): Codex "
                                "and the MinBot check must see the new head", frm=board.PRE_MERGE)
        rec['checked'] = now
        why = self.closing_problem(full, n)  # tangentswarm #576: a failed author read raises
        if why:
            return self.premerge_fail(p, f"{why}; add a closing line (for example \"Closes #N\") to the PR body")
        rows, _ = self.g['evaluate'](full, hr_peers=[], scratch=scratch)
        rows = gatechecks.row8([premerge_row(r) for r in rows if not r[0].startswith(PREMERGE_SKIP)], full)
        verdict, why = gate_verdict(rows)
        held, status_job = self.f.status_hold(n, full, head) if verdict != 'fail' else (None, None)
        if held:
            verdict, why = 'wait', why + [held]
        if verdict == 'pass':
            return self.premerged(p)
        if verdict == 'fail':
            return self.premerge_fail(p, 'the Pre-Merge checks failed: ' + '; '.join(why)[:300])
        jobs_now = worker_job_list(n, why, status_job)
        if jobs_now and not self.fresh(p, board.PRE_MERGE):  # class 1 (Codex on PR #797): no relay to a moved card
            return None
        if jobs_now:
            self.f.worker_jobs(n, head, jobs_now, p)
            rec.update(jobs=[j for j, _ in jobs_now], pr=n, repo=self.repo, branch=p.get('branch') or '')
        else:
            for x in ('jobs', 'pr', 'branch'):
                rec.pop(x, None)
        jobs = [w for w in why if w.startswith(WORKER_JOB_ROWS)]
        age = now - int(rec.get('since') or now)
        if age > TIMEOUT and len(jobs) < len(why):
            return self.premerge_fail(p, f"the Pre-Merge checks still wait after {age // 60} min: "
                                      + '; '.join(why)[:300])
        if jobs_now and len(jobs) == len(why):
            seen = {}

            def state():
                if 'v' not in seen:
                    seen['v'] = (self.g.get('worker_state') or worker_state)(self.repo, n, p.get('branch') or '')
                return seen['v']
            res = self.job_progress(p, rec, full, jobs_now, why, state, pre=True)
            if res:
                return self.premerge_fail(p, res[1], text=res[2])
        else:
            for x in ('job_sig', 'job_since', 'job_resent', 'job_nudged', 'stall_told'):
                rec.pop(x, None)
        self.out(f"place: #{n} Pre-Merge waits: " + '; '.join(w[:120] for w in why))
        return None

    def premerged(self, p):
        """Pre-Merge card p passed on its head: it waits for the place in Merge Queue. The card is
        read again right before the move (class 1). The waiting record is written first (its
        since starts the queue clock), so a failed move is retried by queue_sync (class 3); the
        Pre-Merge record goes only after the move went through."""
        n, head = p['number'], p['head']
        if not self.fresh(p, board.PRE_MERGE):
            return None
        old = self.d['waiting'].get(str(n)) or {}
        if old.get('head') != head:
            self.d['waiting'][str(n)] = {'head': head, 'since': int(self.now())}
        try:
            self._move(p, board.MERGE_QUEUE, board.PRE_MERGE, f"passed the Pre-Merge checks on {head[:8]}: "
                       "waits for the place")
        except Exception as e:
            self.out(f"place: #{n} not moved to {board.MERGE_QUEUE}: {type(e).__name__}: {str(e)[:120]}; "
                     "the next pass moves it")
            return None
        if not self.dry:
            self.d['premerge'].pop(str(n), None)
        return board.MERGE_QUEUE

    def premerge_fail(self, p, reason, text=None):
        """Pre-Merge card p goes to In Progress (send_back). Its Pre-Merge record goes only after
        the move went through (class 3): a failed move raises first and keeps it, and the next
        pass checks again. The card is read again right before (AGENTS.md class 1, Codex on PR
        #797): a card that left Pre-Merge (a person moved it to Needs Input) or got a new head
        since the board read is not moved and gets no relay; the next pass sees it."""
        if not self.fresh(p, board.PRE_MERGE):
            return None
        to = self.send_back(p, reason, frm=board.PRE_MERGE, text=text)
        self.d['premerge'].pop(str(p['number']), None)
        return to

    def released(self, p):
        """tangentswarm #504: why Ready card p does not hold the place (the Ready sweep refuses
        it at this head: readysweep.released), or ''. Read from the refusal store at the time
        of the admission, by repo and PR. g may carry a fake: place_released."""
        fake = self.g.get('place_released')
        if fake:
            return fake(p)
        from . import readysweep
        return readysweep.released(p.get('repo') or self.repo, p['number'], p.get('head') or '', now=self.now())

    # -- moves ----------------------------------------------------------------------------
    def _move(self, p, to, frm, note):
        """frm: the column the card leaves, by its internal key: board.move_card refuses Human
        Review -> Ready, and its retry after a rate limit compares frm with the key it reads
        (tangentswarm #835: a shown name here never matches, so the retry gave up). The notes
        and the move log have the shown names (board.shown)."""
        from . import moves
        left, into = board.shown(frm), board.shown(to)
        n, head = p['number'], p.get('head') or ''
        if self.dry:
            self.out(f"place: would move #{n} {left} -> {into}: {note}")
            return
        board.move_card(self.g, p['item'], to, n=n, repo=self.repo, frm=frm)
        moves.log_move(n, left, into, head, note=f"Merging place: {note}"[:120])
        self.out(f"place: #{n} {left} -> {into}: {note}")

    def no_entry(self, p):
        """tangentswarm #467 (platform #783): why the admitted PR p may not take the place, on a
        fresh read of the PR, or None. No closing link: the swarm cannot merge it, so it goes
        back to its worker (a reason). A head that moved since the board read: SKIP (it waits
        no more; the MinBot check sees the new head). A failed read: None (the gate step reads
        the PR again and checks the closing link there). tangentswarm #520: when GraphQL is
        rate-limited the PR is read by REST (rest_pr): the head check runs, and the closing
        link waits for the gate step."""
        from . import gqlmeter, readymerge
        try:
            full = self.g['fetch'](p['number'], refresh=True) or {}
        except Exception as e:
            self.out(f"place: #{p['number']} not read before entry: {type(e).__name__}: {str(e)[:120]}")
            if not gqlmeter.limited(e):
                return None
            try:  # tangentswarm #520: the head by REST; the closing link waits for the gate step
                full = self.g.get('place_rest_pr', rest_pr)(self.repo, p['number']) or {}
                self.out(f"place: #{p['number']} read by REST before entry (GraphQL is rate-limited)")
            except Exception as err:
                self.out(f"place: #{p['number']} not read by REST: {type(err).__name__}: {str(err)[:120]}")
                return None
        now = full.get('headRefOid') or p.get('head')
        if now != p.get('head'):
            self.out(f"place: #{p['number']} head moved ({(p.get('head') or '')[:8]} -> {now[:8]}): "
                     "it waits no more; the MinBot check sees the new head")
            return SKIP
        try:
            why = self.closing_problem(full, p['number'])
        except Exception as e:  # the author was not read: the gate step reads the PR again
            self.out(f"place: #{p['number']} author not read before entry: {type(e).__name__}: {str(e)[:120]}")
            return None
        return f"{why}; add a closing line (for example \"Closes #N\") to the PR body" if why else None

    def closing_problem(self, full, n):
        """readymerge.closing_problem of PR read full, with the Dependabot exemption
        (tangentswarm #576). hr-gate's fetch has the closing links but not the author of the
        PR, so a PR with no closing link gets one REST read of its author before it is
        refused. A failed author read raises: no PR is refused on a read that cannot tell."""
        from . import noissue, readymerge
        why = readymerge.closing_problem(full)
        if not why or 'author' in full:
            return why
        who = (self.g.get('place_rest_pr', rest_pr)(self.repo, n) or {}).get('author')
        return None if noissue.exempt_author(who) else why

    def enter(self, p, frm=board.AUTO_REVIEW):
        """frm (tangentswarm #741): the column p waits in, Merge Queue or Auto Review."""
        n = p['number']
        self._move(p, board.STAGING, frm, 'the place is free')
        self.d['waiting'].pop(str(n), None)
        self.d['current'] = {'pr': n, 'head': p['head'], 'step': 'tests', 'started': int(self.now())}

    def leave(self, p, to, note):
        """The PR leaves the place for to (Human Review, Ready or Auto Review). A pass (Human
        Review or Ready) records the staged head and its route for swarm-ready-merge
        (readymerge.note_staged, tangentswarm #212; Codex on PR #389: the removed fast path
        wrote it, and with no record the owner bot's merge refuses "has no staged head"). It is
        written only after the move went through: a failed move raises first."""
        self._move(p, to, board.STAGING, note)
        self.d['current'] = None
        self.note_left(p, to)
        if to in (board.READY, board.HUMAN_REVIEW) and not self.dry:
            from . import readymerge
            readymerge.note_staged(self.repo, p['number'], p.get('head') or '', to)
        if to == board.READY and not self.dry:
            from . import readywake  # tangentswarm #208: the board owner bot reviews and merges
            self.out(readywake.wake(board.DEFAULT.number, self.repo, p['number'], p['head']))

    def note_left(self, p, to):
        """tangentswarm #733: the card of p left Merging for to (the move went through: class 3).
        The watchdog reads it (last_left). A dry run moved nothing, so it keeps nothing."""
        if not self.dry:
            self.d['left'] = {'pr': p['number'], 'repo': self.repo, 'to': to, 'at': int(self.now())}

    def send_back(self, p, reason, frm=board.STAGING, text=None, log=None):
        """Red tests, a conflict, a failed smoke test or a failed gate: one PR comment with the
        reason, the card to In Progress, the reason to its worker. The place is free. frm: the
        column the card leaves (tangentswarm #467: Auto Review for a PR refused at entry).
        text: the worker's relay, when the reason alone is not the job (tangentswarm #475).
        log (tangentswarm #531): the end of the failing log of a red test run. The comment
        has all of it (log_block); the relay has its last part on one line (log_relay); the
        one-line reason of the move log and the notes has none.
        tangentswarm #744: the worker gets a failure relay once per head and reason
        (relayed_before). The same failure on the same head moves the card and posts the
        comment, but its worker does not get the same report again."""
        n, head = p['number'], p.get('head') or ''
        left = ('left the Merging place' if frm == board.STAGING else
                'did not pass the Pre-Merge checks' if frm == board.PRE_MERGE else 'may not enter the Merging place')
        text = text or send_back_text(n, left, reason)
        mine = frm == board.STAGING  # tangentswarm #795: only a PR in the place frees it
        if log:
            text = f"{text} {log_relay(log)}".rstrip()
        if self.dry:
            self.out(f"place: would send #{n} back to In Progress: {reason[:200]}")
            if mine:
                self.d['current'] = None
            return board.IN_PROGRESS
        err = self.g.get('place_comment', comment)(self.repo, n, head,
                                                    f"{reason}.\n" + (f"{log_block(log)}\n" if log else '')
                                                    + "The card goes back to In Progress ("
                                                    + ('Pre-Merge' if frm == board.PRE_MERGE else 'Merging place')
                                                    + ", mechanical).")
        if err:
            self.out(f"place: #{n} comment not posted: {err}")
        sig = relay_sig(reason)
        again = self.relayed_before(n, head, sig)  # read right before the relay (class 1)
        if again:
            self.out(f"place: #{n}: its worker already got this failure on {head[:8]}: not sent again")
            moved = self.f.fail(dict(p, col=frm), reason, relay='staging', text=text, send=False)
        else:
            moved = self.f.fail(dict(p, col=frm), reason, relay='staging', text=text)
        if moved and frm == board.STAGING:
            self.note_left(p, board.IN_PROGRESS)
        if moved:  # tangentswarm #826: the pane watcher leaves this head to its worker
            self.note_sent_back(n, head)
        # class 3 (tangentswarm #826): only a relay its Claude got. A relay that was refused,
        # cleared from the input box or queued is not delivered: the next failure sends it again
        if moved and not again and getattr(self.f, 'relay_state', 'sent') == 'sent':
            self.note_relayed(n, head, sig)
        elif moved and not again:
            self.out(f"place: #{n}: the failure report on {head[:8]} did not reach its worker yet: "
                     "not recorded as delivered")
        for line in self.f.did[-1:]:
            self.out('place: ' + line)
        if mine:
            self.d['current'] = None
        if moved:
            self._save()  # the relay record must survive a later error in this pass
        return board.IN_PROGRESS

    def relayed_before(self, n, head, sig):
        """tangentswarm #744: True when the worker of PR n (this repo) already got the failure
        sig on head. A new head or a new reason is a new relay."""
        rec = (self.d.get('relayed') or {}).get(f"{self.repo}#{n}") or {}
        if not (bool(head) and rec.get('head') == head and sig in relayed_sigs(rec)):
            return False
        # tangentswarm #826 (class 3, legacy state): a record of an older version (no 'delivered')
        # was written also for a relay that only waited. While that relay still waits in the
        # revive queue, its worker never got it: it is sent again
        if not rec.get('delivered') and staging_relay_queued(self.repo, n):
            self.out(f"place: #{n}: the failure report on {head[:8]} still waits in the revive queue: "
                     "its worker never got it; sending it again")
            return False
        return True

    def note_sent_back(self, n, head):
        """tangentswarm #826: the place sent PR n (this repo) back to In Progress on head, keyed by
        repo and PR (class 4). The pane watcher reads it (sent_back_head): a worker idle on that
        head has a failure to fix, not a missed handoff. Records older than RELAY_KEEP s go."""
        now = int(self.now())
        recs = {k: v for k, v in (self.d.get('sent_back') or {}).items()
                if isinstance(v, dict) and now - int(v.get('at') or 0) < RELAY_KEEP}
        recs[f"{self.repo}#{n}"] = {'head': head, 'at': now}
        self.d['sent_back'] = recs

    def note_relayed(self, n, head, sig):
        """tangentswarm #744: record the failure relay of PR n on head, keyed by repo and PR
        (class 4). Every reason relayed on the head is kept (Codex on PR #748: failures A, B,
        then A again on one head relay A once); a new head starts a new list. Records older
        than RELAY_KEEP s go."""
        now = int(self.now())
        key = f"{self.repo}#{n}"
        recs = {k: v for k, v in (self.d.get('relayed') or {}).items()
                if isinstance(v, dict) and now - int(v.get('at') or 0) < RELAY_KEEP}
        old = recs.get(key) or {}
        sigs = relayed_sigs(old) if old.get('head') == head else []
        sigs = [x for x in sigs if x != sig] + [sig]
        # 'delivered' (tangentswarm #826): written only for a relay its Claude got
        recs[key] = {'head': head, 'sigs': sigs[-RELAY_SIGS:], 'at': now, 'delivered': True}
        self.d['relayed'] = recs

    # -- the steps ------------------------------------------------------------------------
    def work(self, p):
        """One check of the PR in Merging. Returns the column it left for, or None (it holds)."""
        n, head = p['number'], p.get('head') or ''
        self.last_line, self.no_result = '', False
        p = dict(p, branch=self.branch(p))  # Codex on PR #235: a board card has no branch
        rec = self.d.get('current')
        if not rec or rec.get('pr') != n:  # a card the place did not take in (old flow, a hand move)
            rec = self.d['current'] = {'pr': n, 'head': head, 'step': 'tests', 'started': int(self.now())}
        if rec.get('head') != head:
            self.d['waiting'].pop(str(n), None)
            self.leave(p, board.AUTO_REVIEW, f"head moved in Merging ({rec['head'][:8]} -> {head[:8]}): "
                                             "Codex and the MinBot check must see the new head")
            return board.AUTO_REVIEW
        for _ in range(4):
            step = rec.get('step', 'tests')
            res = getattr(self, 'step_' + step)(p, rec)
            if res == 'hold':
                self.checked(rec)
                return None
            if res == 'next':
                continue
            if isinstance(res, tuple) and res[0] == 'fail':
                return self.send_back(p, res[1], text=res[2] if len(res) > 2 else None,
                                      log=res[3] if len(res) > 3 else None)
            return res  # a column: it left
        self.checked(rec)
        return None

    def checked(self, rec):
        """tangentswarm #443: the promote result of this pass. A PR in Merging whose record
        has no recent 'checked' time had no promote pass (the lock was busy, a rate limit hit,
        a queued run was lost): the watchdog wakes the owner bot (watchdog.promote_stall)."""
        note = self.last_line[:200] if self.last_line else rec.get('note')
        # tangentswarm #477: the stall clock of the watchdog. A pass with no result (a failed
        # read) is no progress, even when its note differs (Codex on PR #482): it starts the
        # clock only when there is none.
        moved = rec.get('step') != rec.get('changed_step') or note != rec.get('note')
        if not rec.get('changed') or (moved and not self.no_result):
            rec['changed'], rec['changed_step'] = int(self.now()), rec.get('step')
        if not self.no_result:
            rec['checked'] = int(self.now())
        if note:
            rec['note'] = note

    def branch(self, p):
        """The head branch of PR p: its card, else GitHub (flow.pr_branch), else REST (rest_pr,
        only while the tests step may need it), else ''."""
        if p.get('branch'):
            return p['branch']
        from .flow import pr_branch
        try:
            name = self.g.get('place_branch', pr_branch)(p) or ''
        except Exception:
            name = ''
        if name or (self.d.get('current') or {}).get('step', 'tests') != 'tests':
            return name
        try:  # tangentswarm #520: gh pr view is GraphQL; the tests step needs the branch
            return (self.g.get('place_rest_pr', rest_pr)(self.repo, p['number']) or {}).get('headRefName') or ''
        except Exception:
            return ''

    def step_tests(self, p, rec):
        n, head = p['number'], p['head']
        if not TESTS:
            rec['step'] = 'deploy'
            return 'next'
        from . import localtests
        if localtests.is_local(self.repo) and not rec.get('dispatched'):
            return self.step_tests_local(p, rec)
        try:
            want = self.applying(n, head)
            runs = self.g.get('place_runs', head_runs)(self.repo, head, want)
        except Exception as e:
            from . import gqlmeter
            if gqlmeter.limited(e):  # tangentswarm #443: the cascade queues itself for the reset
                raise
            self.no_result = True  # a hold, but not a promote result: the stall clock runs on
            self.out(f"place: #{n} tests not read: {type(e).__name__}: {str(e)[:160]}")
            return 'hold'
        verdict, x = tests_verdict(want, runs)
        if verdict == 'green':
            self.out(f"place: #{n} tests green on {head[:8]}: {', '.join(want) or 'no workflow applies'}")
            rec['step'] = 'deploy'
            return 'next'
        if verdict == 'red':
            wf, run = x
            job = self.g.get('place_job', failed_job)(self.repo, run)
            why = (f"the test run {wf} on {head[:8]} ended {run.get('conclusion') or '?'}"
                   + (f" (job \"{job}\")" if job else '') + (f": {run['html_url']}" if run.get('html_url') else ''))
            try:  # tangentswarm #531: the worker gets the end of the failing log with the reason
                log = self.g.get('place_log', failed_log)(self.repo, run) if run.get('conclusion') in RED else ''
            except Exception as e:
                log = ''
                self.out(f"place: #{n} failing log of {wf} not read: {type(e).__name__}: {str(e)[:120]}")
            return 'fail', why, None, log
        if verdict == 'wait':
            self.out(f"place: #{n} {x}")
            return 'hold'
        # start: the workflows with no manual run on the head
        started = rec.get('dispatched') or {}
        late = [w for w in x if started.get(w) and self.now() - started[w] > START_LATE]
        if late:
            return 'fail', f"the test run {', '.join(late)} on {head[:8]} did not start in {START_LATE // 60} min"
        todo = [w for w in x if not started.get(w)]
        if not todo:
            self.out(f"place: #{n} tests started, not reported yet: {', '.join(x)}")
            return 'hold'
        if self.dry:
            self.out(f"place: would start {', '.join(todo)} on #{n} {head[:8]}")
            return 'hold'
        branch = p.get('branch') or ''
        errs = (self.g.get('place_dispatch', dispatch)(self.repo, branch, todo) if branch
                else [f"the head branch of #{n} cannot be read"])
        if errs:
            first = rec.setdefault('dispatch_failed', int(self.now()))
            if self.now() - first > START_LATE:  # Codex on PR #235: never hold the place for ever
                return 'fail', (f"the tests on {head[:8]} could not start for {START_LATE // 60} min: "
                                + '; '.join(errs)[:200])
            self.out(f"place: #{n} tests did not start: {'; '.join(errs)}; the next pass tries again")
            return 'hold'
        rec.pop('dispatch_failed', None)
        rec['dispatched'] = dict(started, **{w: int(self.now()) for w in todo})
        self.out(f"place: #{n} tests started on {head[:8]}: {', '.join(todo)}")
        return 'hold'

    def step_tests_local(self, p, rec):
        from . import localtests
        n, head = p['number'], p['head']
        kind, st = localtests.verdict(self.repo, head)
        entered = rec.get('started')
        if kind == 'fail' and localtests.stale_fail(st, entered):
            # tangentswarm #755: the PR entered again on the same head after this run failed
            # (a flaky host error leaves the worker nothing to push): run the tests again once
            # for this entry instead of sending it back with the old log. The run of this entry
            # finishes after rec['started'], so its own failure sends the PR back.
            if self.dry:
                self.out(f"place: would run the local tests again on #{n} {head[:8]}")
                return 'hold'
            new = localtests.start(self.repo, n, head, p.get('branch') or '', rerun_before=entered)
            if new.get('status') == 'running':
                rec['local_started'] = int(self.now())
                self.out(f"place: #{n} local tests run again on {head[:8]}: the failed run "
                         f"finished before this entry ({st.get('error') or '?'})")
                return 'hold'
            # Codex on PR #760: start() found a record that another caller wrote after our read
            # (a pass, a timeout, a failure or error of this entry). Read the verdict again and
            # take it through the same branches as a first read.
            kind, st = localtests.verdict(self.repo, head)
            if kind == 'fail' and localtests.stale_fail(st, entered):  # not expected: never replay it
                self.out(f"place: #{n} local tests on {head[:8]}: the rerun did not start; the next pass tries again")
                return 'hold'
        if kind == 'pass':
            self.out(f"place: #{n} local tests green on {head[:8]}: {localtests.summary(st)}")
            rec['step'] = 'deploy'
            return 'next'
        if kind == 'fail':  # a timeout too: never GitHub Actions (tangentswarm #837)
            why = f"local tests on {head[:8]} failed: {st.get('error') or st.get('failed_group') or 'failed'}"
            return 'fail', why, None, localtests.fail_log(st)
        if kind == 'error':  # tangentswarm #712, #752: the runner's setup failed or it died, not the PR: hold
            self.out(f"place: #{n} local test runner error on {head[:8]}, not the PR's fault "
                     f"(tried again {localtests.retry_after_s(st) // 60} min after it): {st.get('error') or '?'}")
            if not self.dry:
                localtests.start(self.repo, n, head, p.get('branch') or '')  # no-op until the retry time
            return 'hold'
        if kind == 'running':
            elapsed = max(0, int(self.now() - st.get('started', self.now())))
            done = [g['name'] for g in st.get('groups') or [] if g.get('status') == 'pass']
            cur = st.get('current_group') or ''
            prog = f" ({cur}, {len(done)} done, {elapsed}s)" if cur else f" ({elapsed}s)"
            self.out(f"place: #{n} local tests still running on {head[:8]}{prog}")
            return 'hold'
        if self.dry:
            self.out(f"place: would start local tests on #{n} {head[:8]}")
            return 'hold'
        branch = p.get('branch') or ''
        localtests.start(self.repo, n, head, branch)
        rec['local_started'] = int(self.now())
        self.out(f"place: #{n} local tests started on {head[:8]}")
        return 'hold'

    def applying(self, n, head):
        """The TESTS workflows whose path filters do not skip PR n's files (applies). The
        files come from hr-gate's fetch, or by REST when GraphQL is rate-limited (#520).
        tangentswarm #531: a file list that is empty or may be cut (the fetch gave FILES_READ
        files or more, or fewer than its totalCount) skips nothing: every workflow applies, as
        in hr-gate row 5 and the Ready merge (readymerge.ReadyMerge.applying). A file past
        the cut can need the tests. The REST read has every page, so it is never cut."""
        from . import gqlmeter
        try:
            full = self.g['fetch'](n)
            files = full.get('files') or {}
            paths = [f.get('path') or '' for f in files.get('nodes') or []]
            cut = len(paths) >= FILES_READ or (files.get('totalCount') or 0) > len(paths)
        except Exception as e:
            if not gqlmeter.limited(e):
                raise
            # tangentswarm #520: GraphQL is rate-limited; REST has its own quota
            paths, cut = self.g.get('place_rest_files', rest_files)(self.repo, n), False
            self.out(f"place: #{n} files read by REST (GraphQL is rate-limited)")
        if not paths or cut:
            return list(TESTS)
        doc = self.g.get('place_doc', workflow_doc)
        return [w for w in TESTS if applies(doc(self.repo, w, head), paths)]

    def peers(self, n):
        """[(n, head)] of the Human Review and Ready PRs (pick order): pre-staging holds them.
        tangentswarm #1032: a PR with the `blocked` label is left out, with one log line, so a held
        PR cannot refuse the PR it waits on. It is built into staging again when the label is off.
        Only the PR's own label counts, as in Flow.columns."""
        from . import blocked
        cols = getattr(self, 'cols', {})
        out = []
        for c in (board.HUMAN_REVIEW, board.READY):
            cards = [q for q in cols.get(c) or [] if isinstance(q, dict) and q.get('head') and q['number'] != n]
            for q in sorted(cards, key=lambda q: board.pick_key(q, self.active)):
                own = q.get('own_labels') if q.get('own_labels') is not None else q.get('labels')
                if blocked.is_blocked(own):
                    self.out(f"place: #{n} staging leaves out #{q['number']} ({board.shown(c)}): "
                             f"it has the {blocked.LABEL} label")
                    continue
                out.append((q['number'], q['head']))
        return out

    def gate_peers(self, scratch, n, head):
        """The Human Review PRs that hr-gate row 9 (stack-clean) judges head against, read again
        here (hr-gate keeps the labels of a PR for at most a minute).
        tangentswarm #1032: a PR with the `blocked` label is left out, as in peers(); else the gate
        refuses the head that the deploy step just took. A blocked PR whose commits are in head
        stays: row 9 is what stops held commits from going to main inside another PR. When that
        cannot be read, or the labels are not in the read, the PR stays too."""
        from . import blocked
        out = []
        for q in self.g['list_hr_prs'](refresh=True):
            names = [x.get('name') for x in ((q.get('pr') or {}).get('labels') or {}).get('nodes') or [] if x]
            if q['number'] == n or not blocked.is_blocked(names):
                out.append(q)
                continue
            try:
                shares = self.g['shares_commits'](scratch, head, q['head'])
            except Exception as e:
                shares = True
                self.out(f"place: #{n} commits shared with #{q['number']} not read: {type(e).__name__}: {str(e)[:120]}")
            if shares:
                out.append(q)
                continue
            self.out(f"place: #{n} gate leaves out #{q['number']} ({board.shown(board.HUMAN_REVIEW)}): "
                     f"it has the {blocked.LABEL} label")
        return out

    def prestage(self, scratch, p, peers):
        """Build the pre-staging tree (build_tree) and push it to work as one fast-forward
        commit (Flow.work_commit: work's old content is never kept). The push goes through
        Flow.push_work, the one push to work: with pre-staging on (#209) only a tree that
        passed its smoke test reaches staging. (work commit, None), (None, why) for a
        conflict of this PR, or (None, HOLD + why) when the push was refused (the smoke test
        failed or did not run: swarm-prestaging finds the PR that breaks it)."""
        from .flow import WORK, Flow
        n, head = p['number'], p['head']
        scratch.ensure_main()
        main = Flow.sha_of(scratch, scratch.main)
        scratch.ensure(head, *[h for _, h in peers])
        tree, skipped, why = build_tree(scratch, main, peers, n, head)
        if skipped:
            self.out(f"place: pre-staging skips {', '.join('#' + str(q) for q in skipped)}: "
                     "not clean onto main and the PRs ahead")
        if tree is None:
            return None, f"{head[:8]} conflicts with main + Human Review + Ready: {why}"
        work = self.f.fetch_work(scratch)
        merged = self.f.work_commit(scratch, work, tree, [head],
                                    f"Staging: {WORK} = main + Human Review + Ready + #{n}\n\n"
                                    f"Merging place (tangentswarm #211), head {head}.")
        if merged is None:
            return None, f"the pre-staging tree of {head[:8]} has a conflict marker"
        if not self.dry and not self.f.push_work(scratch, merged, f"#{n}"):  # Codex on PR #235
            return None, HOLD + (self.f.push_refused or f"{WORK} NOT pushed")
        return merged, None

    def step_deploy(self, p, rec):
        n, head = p['number'], p['head']
        with self.g['ScratchRepo']() as scratch:
            merged, why = self.g.get('place_prestage', self.prestage)(scratch, p, self.peers(n))
        if merged is None and str(why).startswith(HOLD):
            first = rec.setdefault('push_refused', int(self.now()))
            if self.now() - first > TIMEOUT:
                return 'fail', f"staging could not take {head[:8]} for {TIMEOUT // 60} min: {why[len(HOLD):]}"
            self.out(f"place: #{n} waits: {why[len(HOLD):]}")
            return 'hold'
        if merged is None:
            return 'fail', f"it does not merge into staging: {why}"
        rec.pop('push_refused', None)
        rec.update(step='served', work=merged, deployed=int(self.now()))
        self.out(f"place: #{n} {head[:8]} merged into staging ({merged[:8]}); staging redeploys")
        return 'next'

    def step_served(self, p, rec):
        n, head = p['number'], p['head']
        # Codex on PR #235: 'started' gives the new deploy its grace period (advance.lagging):
        # without it an older staging build that already holds the head counts as served
        lag = self.f.unserved({'pr': n, 'head': head, 'work': rec.get('work'),
                               'started': rec.get('deployed', self.now())})
        if lag:
            if self.now() - rec.get('deployed', self.now()) > TIMEOUT:
                return 'fail', f"staging does not serve {head[:8]} after {TIMEOUT // 60} min: {lag}"
            self.out(f"place: #{n} waits for staging to serve {head[:8]}: {lag}")
            return 'hold'
        why = self.g.get('place_smoke', lambda repo, n, head: None)(self.repo, n, head)
        if why:
            return 'fail', f"the smoke test failed: {why}"
        rec.update(step='gate', gate_at=int(self.now()))
        return 'next'

    def step_gate(self, p, rec):
        from .flow import BODY_ALERT_AFTER, BODY_ROW, WORKER_JOB_ROWS, gate_verdict, worker_job_list
        n, head = p['number'], p['head']
        full = self.g['fetch'](n, refresh=True)
        now = full.get('headRefOid') or head
        if now != rec['head']:  # Codex on PR #235: the card read can lag a push
            self.d['waiting'].pop(str(n), None)
            self.leave(dict(p, head=now), board.AUTO_REVIEW,
                       f"head moved in Merging ({rec['head'][:8]} -> {now[:8]}): Codex and the "
                       "MinBot check must see the new head")
            return board.AUTO_REVIEW
        why = self.closing_problem(full, n)  # tangentswarm #576: a failed author read raises
        if why:  # tangentswarm #467: no PR that the swarm cannot merge passes the place
            return 'fail', f"{why}; add a closing line (for example \"Closes #N\") to the PR body"
        with self.g['ScratchRepo']() as scratch:
            rows, _ = self.g['evaluate'](full, hr_peers=self.gate_peers(scratch, n, head), scratch=scratch)
        rows = gatechecks.row8(rows, full)  # tangentswarm #441: a swarm note is no request
        from . import localtests
        if localtests.is_local(self.repo):
            rows = localtests.gate_rows(rows, self.repo, head)
        verdict, why = gate_verdict(rows)
        held, status_job = self.f.status_hold(n, full, head) if verdict != 'fail' else (None, None)
        if held:  # tangentswarm #130 (Codex on PR #235): a body that says where the PR stands holds
            verdict, why = 'wait', why + [held]
        if verdict == 'pass':
            to = destination(p, self.g.get('gql'))
            if not self.dry:
                self.g['log']('apply', n, head[:8], 'PASS', [])
            self.leave(p, to, f"tests, staging and the gate pass on {head[:8]}"
                       + (f"; {LABEL} label" if to == board.HUMAN_REVIEW else ''))
            return to
        if verdict == 'fail':
            return 'fail', 'the gate failed: ' + '; '.join(why)[:300]
        rerunning = False
        if any(gatechecks.REDEPLOY_FAILED in w for w in why):  # tangentswarm #602
            res = self.redeploy(p, rec)
            if isinstance(res, tuple):
                return res
            rerunning = res == RERUNNING
        jobs_now = worker_job_list(n, why, status_job)  # every worker job row (Codex on PR #235)
        if jobs_now:  # every open job in one relay (Flow.worker_jobs)
            self.f.worker_jobs(n, head, jobs_now, p)
            # tangentswarm #475: the park rule (parking.hold_reason) keeps this worker running
            rec.update(jobs=[k for k, _ in jobs_now], repo=self.repo, branch=p.get('branch') or '')
        else:
            rec.pop('jobs', None)
        jobs = [w for w in why if w.startswith(WORKER_JOB_ROWS)]
        age = int(self.now() - rec.get('gate_at', self.now()))
        body = [w for w in why if w.startswith(BODY_ROW)]
        seen = {}

        def state():  # the worker's state, read at most once a pass
            if 'v' not in seen:
                seen['v'] = (self.g.get('worker_state') or worker_state)(self.repo, n, p.get('branch') or '')
            return seen['v']
        if body and age >= BODY_ALERT_AFTER:  # tangentswarm #149: the only slot waits on a body: tell Michal
            self.f.body_alert(n, head, age, body, worker=state())
        if age > TIMEOUT and len(jobs) < len(why) and not rerunning:  # Codex on PR #603
            return 'fail', f"the gate still waits after {age // 60} min: " + '; '.join(why)[:300]
        rec['jobs_only'] = bool(why) and len(jobs) == len(why)  # tangentswarm #477: wait_of reads it
        if jobs_now and len(jobs) == len(why):  # tangentswarm #475: worker jobs only
            res = self.job_progress(p, rec, full, jobs_now, why, state)
            if res:
                return res
        else:
            for k in ('job_sig', 'job_since', 'job_resent', 'job_nudged', 'stall_told'):
                rec.pop(k, None)
        self.out(f"place: #{n} gate waits: " + '; '.join(w[:120] for w in why))
        return 'hold'

    def redeploy(self, p, rec):
        """tangentswarm #602: the gate waits because the latest work Redeploy run failed. The run
        is read again here (AGENTS.md class 1). Its first attempt failed and the place did not
        rerun it on that work sha yet: rerun its failed jobs once and hold. The record
        (place.json 'redeploy_rerun', keyed by repo and work sha: class 4) is written only after
        the rerun started (class 3), and a second pass (or a duplicate) does not rerun again
        (class 5). A failed rerun (a later attempt) of the PR's own work sha sends the card back
        at once with the failed job and the end of its log. Returns None (the gate goes on),
        RERUNNING (the rerun that the place started is not done yet: for REDEPLOY_WAIT s from
        its start the gate TIMEOUT does not send the card back; Codex on PR #603), or
        ('fail', reason, None, log)."""
        n = p['number']
        try:
            run = self.g.get('place_redeploy', latest_redeploy)(self.repo)
        except Exception as e:
            from . import gqlmeter
            if gqlmeter.limited(e):
                raise
            self.out(f"place: #{n} the work Redeploy run not read: {type(e).__name__}: {str(e)[:120]}")
            return None
        if not run:
            return None
        sha, rid, attempt = run.get('head_sha') or '', run.get('id'), int(run.get('run_attempt') or 1)
        now = int(self.now())
        done = self.d.setdefault('redeploy_rerun', {})
        for k in [k for k, v in done.items() if now - int(v.get('at') or 0) >= REDEPLOY_KEEP]:
            del done[k]
        key = f"{self.repo}:{sha}"
        mine = done.get(key)
        pending = RERUNNING if mine and now - int(mine.get('at') or 0) < REDEPLOY_WAIT else None
        if run.get('status') != 'completed':  # the rerun (or a new run) runs
            if pending:
                self.out(f"place: #{n} waits for the rerun of the work Redeploy run {rid} on {sha[:8]}")
            return pending
        if (run.get('conclusion') or '').lower() not in gatechecks.REDEPLOY_RED:
            return None  # it passed since the gate read: the gate decides
        if attempt <= 1:
            if mine:  # the rerun started; GitHub may still show the first attempt
                self.out(f"place: #{n} waits for the rerun of the work Redeploy run {rid} on {sha[:8]}")
                return pending
            if self.dry:
                self.out(f"place: #{n} would rerun the failed work Redeploy run {rid} on {sha[:8]}")
                return None
            err = self.g.get('place_rerun', rerun_failed)(self.repo, rid)
            if err:  # nothing recorded: the next pass tries again
                self.out(f"place: #{n} the rerun of the work Redeploy run {rid} did not start: {err}")
                return None
            done[key] = {'run': rid, 'pr': n, 'at': now}
            self.out(f"place: #{n} reran the failed jobs of the work Redeploy run {rid} on {sha[:8]} (once)")
            return RERUNNING
        work = rec.get('work')
        if work and work != sha:  # not this PR's work commit: no send-back for it
            self.out(f"place: #{n} the work Redeploy run {rid} on {sha[:8]} failed again, but the place "
                     f"pushed {work[:8]}: the gate waits")
            return None
        job = ''
        try:
            job = self.g.get('place_job', failed_job)(self.repo, run)
        except Exception as e:
            self.out(f"place: #{n} failed job of the work Redeploy run not read: {type(e).__name__}")
        try:
            log = self.g.get('place_log', failed_log)(self.repo, run)
        except Exception as e:
            log = ''
            self.out(f"place: #{n} failing log of the work Redeploy run not read: {type(e).__name__}: {str(e)[:120]}")
        why = (f"the work Redeploy run on {sha[:8]} failed again after one rerun (attempt {attempt}"
               + (f", job \"{job}\"" if job else '') + ')'
               + (f": {run['html_url']}" if run.get('html_url') else ''))
        return 'fail', why, None, log

    def job_progress(self, p, rec, full, jobs_now, why, state, pre=False):
        """tangentswarm #475: the progress limit of a gate that waits on worker jobs only.
        Progress is a new head (the place lets the PR go) or a PR body change (the clock starts
        again). With no progress: a parked or gone worker is resumed with its jobs after
        JOB_RECHECK s (once per state and body); after JOB_WAIT s the worker is checked and
        resumed with its jobs once (not while it is busy); after JOB_TIMEOUT s the PR leaves
        the place for In Progress with its jobs, and Michal gets one stall notice. Returns
        None (hold) or ('fail', reason, the worker's relay). pre (tangentswarm #795): rec is a
        Pre-Merge record, not the place's."""
        n, head = p['number'], p['head']
        now = int(self.now())
        where = 'Pre-Merge' if pre else 'the place'
        sig = hashlib.sha256((full.get('body') or '').encode('utf-8', 'replace')).hexdigest()[:16]
        if rec.get('job_sig') != sig:
            if rec.get('job_sig'):
                self.out(f"place: #{n}: its PR body changed: the job wait starts again")
            for k in ('job_resent', 'job_nudged', 'stall_told'):
                rec.pop(k, None)
            rec.update(job_sig=sig, job_since=now)
        waited = now - int(rec.get('job_since', now))
        if waited >= JOB_TIMEOUT:
            return self.job_timeout(p, rec, jobs_now, why, waited, state(), sig, pre=pre)
        if waited < JOB_RECHECK:
            return None
        st = state()
        if st in ('parked', 'gone') and rec.get('job_resent') != f"{st}@{sig}":
            self.f.worker_jobs(n, head, jobs_now, p, again=True)
            rec['job_resent'] = f"{st}@{sig}"  # after the send: a raise sends it again next pass
            if waited >= JOB_WAIT:  # this resend is the JOB_WAIT one too: never two in a row
                rec['job_nudged'] = now
            self.out(f"place: #{n}: its worker is {st} while {where} waits on its jobs: "
                     "sent the jobs again (a resume)")
        elif waited >= JOB_WAIT and not rec.get('job_nudged'):
            if st != 'busy':
                self.f.worker_jobs(n, head, jobs_now, p, again=True)
            rec['job_nudged'] = now
            self.out(f"place: #{n}: {where} waited {waited // 60} min on its worker jobs with no progress; "
                     f"its worker is {st}" + ('' if st == 'busy' else ': sent the jobs again'))
        return None

    def send_stall(self, k, text, n):
        """One stall notice (stall.send). True once delivered; a failure is logged."""
        from . import stall
        try:
            ok, note = stall.send(text, k, pr=n)
        except Exception as e:  # a notice never keeps the place
            ok, note = False, f"{type(e).__name__}: {str(e)[:120]}"
        self.out(f"place: #{n} stall notice: {note}")
        return ok

    def retry_stalls(self):
        """Codex on PR #481: a stall notice that failed after its PR left the place is tried
        again each pass (place.json 'stall_retry', keyed by the stall key, which names the PR
        and head) until it is delivered, without holding the place."""
        if self.dry:
            return
        for k, v in list((self.d.get('stall_retry') or {}).items()):
            if self.send_stall(k, v.get('text') or '', v.get('pr')):
                self.d['stall_retry'].pop(k, None)
        if not self.d.get('stall_retry'):
            self.d.pop('stall_retry', None)

    def job_timeout(self, p, rec, jobs_now, why, waited, st, sig, pre=False):
        """The PR leaves the place (pre: Pre-Merge, tangentswarm #795) for In Progress with its
        jobs; one stall notice to Michal (tangentswarm #202 channel: stall.send). The notice is
        marked only once delivered."""
        from . import stall
        n, head = p['number'], p['head']
        held = int(self.now() - rec.get('since' if pre else 'started', self.now())) // 60
        waits = '; '.join(w[:120] for w in why)[:300]
        reason = (f"the gate waited {waited // 60} min on worker jobs only ({waits}) with no new head and "
                  f"no PR body change; its worker is {st}")
        text = (f"#{n} " + (f"was in Pre-Merge for {held} min" if pre else
                            f"held the one-at-a-time Merging place for {held} min")
                + f". It waited {waited // 60} min on "
                f"its worker's jobs only ({waits}), with no new head and no PR body change. Its worker is "
                f"{st}. The swarm sends #{n} back to In Progress with its jobs"
                + ("." if pre else ", and the next PR takes the place."))
        if rec.get('stall_told') != sig and not self.dry:
            k = stall.key(n, head, 'pre-merge job wait' if pre else 'place job wait')
            ok = self.send_stall(k, text, n)
            if ok:
                rec['stall_told'] = sig
            else:  # Codex on PR #481: the place lets the PR go, so the retry lives outside it
                self.d.setdefault('stall_retry', {})[k] = {'text': text, 'pr': n, 'repo': self.repo}
        relay = (f"Coordinator: #{n} " + ('did not pass the Pre-Merge checks' if pre else 'left the Merging place')
                 + f": {reason}. Do these jobs, edit the PR body "
                 "(and push if you change code), then report done.\n\n" + '\n\n'.join(t for _, t in jobs_now))
        return 'fail', reason, relay
